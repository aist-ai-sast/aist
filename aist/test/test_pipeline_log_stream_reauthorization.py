"""An open pipeline log stream stops sending once the credential it was opened with, or its reader's access, ends."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Type, Product_Type_Member, Role
from rest_framework.test import APIClient

from aist.logging_transport import get_pipeline_log_path
from aist.members.accounts import end_credentials
from aist.models import AISTApiToken, AISTPipeline, AISTStatus, ApiTokenScope, Organization
from aist.test.test_api import AISTApiBase, session_client
from aist.utils.http import SSE_REVOKED_EVENT

User = get_user_model()


class _FakePubSub:
    def __init__(self, messages):
        self._messages = messages

    def subscribe(self, channel):
        pass

    def unsubscribe(self, channel):
        pass

    def close(self):
        pass

    def listen(self):
        yield from ({"type": "message", "data": json.dumps({"message": text})} for text in self._messages)


class _FakeRedis:
    def __init__(self, messages):
        self._messages = messages

    def xrevrange(self, *args, **kwargs):
        return []

    def pubsub(self):
        return _FakePubSub(self._messages)


def _rest(events) -> bytes:
    return b"".join(chunk if isinstance(chunk, bytes) else chunk.encode() for chunk in events)


class PipelineLogStreamReauthorizationTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self._log_dir = tempfile.TemporaryDirectory(prefix="aist-log-stream-")
        self._env = patch.dict(os.environ, {"AIST_LOG_DIR": self._log_dir.name})
        self._env.start()
        self.org = Organization.objects.create(name="Stream Org", product_type=self.prod_type)
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-stream", project=self.project, project_version=self.pv, status=AISTStatus.EXECUTING,
        )
        self.log_path = get_pipeline_log_path(self.pipeline.id)

    def tearDown(self):
        self._env.stop()
        self._log_dir.cleanup()
        super().tearDown()

    def _append(self, line: str):
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def _open(self, client, url_name: str):
        self._append("first line")
        with patch("aist.utils.http.SSE_REAUTHORIZE_SECONDS", 0):
            response = client.get(reverse(url_name, kwargs={"pipeline_id": self.pipeline.id}))
        self.assertEqual(response.status_code, 200, getattr(response, "content", b"")[:300])
        events = iter(response.streaming_content)
        self.assertIn(b"first line", next(events))
        return events

    def _after_change(self, events) -> bytes:
        """What the stream sends once the change happened, with the pipeline finishing so a missing check ends."""
        self._append("written after the change")
        AISTPipeline.objects.filter(pk=self.pipeline.pk).update(status=AISTStatus.FINISHED)
        return _rest(events)

    def _reader(self, username: str) -> User:
        user = User.objects.create_user(username=username, email=f"{username}@example.com")
        reader, _ = Role.objects.get_or_create(id=Roles.Reader, defaults={"name": "Reader"})
        Product_Type_Member.objects.create(product_type=self.prod_type, user=user, role=reader)
        return user

    def _token_client(self, user) -> tuple[APIClient, AISTApiToken]:
        token, raw = AISTApiToken.issue(user=user, organization=self.org, name="stream", scope=ApiTokenScope.READ_ONLY)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        return client, token

    def test_a_reader_removed_from_the_organization_receives_no_further_log_lines(self):
        user = self._reader("stream-reader")
        events = self._open(session_client(user), "aist_api:pipeline_logs_stream")

        Product_Type_Member.objects.filter(user=user).delete()

        self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_a_reader_who_keeps_access_sees_the_stream_to_its_end(self):
        user = self._reader("stream-keeper")
        events = self._open(session_client(user), "aist_api:pipeline_logs_stream")

        rest = self._after_change(events)

        self.assertIn(b"written after the change", rest)
        self.assertIn(b"event: done", rest)

    def test_a_revoked_token_receives_no_further_log_lines(self):
        client, token = self._token_client(self._reader("token-reader"))
        events = self._open(client, "aist_api:pipeline_logs_stream")

        AISTApiToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())

        self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_an_expired_token_receives_no_further_log_lines(self):
        client, token = self._token_client(self._reader("expiring-reader"))
        events = self._open(client, "aist_api:pipeline_logs_stream")

        AISTApiToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() - timedelta(seconds=1))

        self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_a_deactivated_account_receives_no_further_log_lines(self):
        user = self._reader("deactivated-reader")
        events = self._open(session_client(user), "aist_api:pipeline_logs_stream")

        User.objects.filter(pk=user.pk).update(is_active=False)

        self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_signing_out_everywhere_ends_an_open_stream(self):
        user = self._reader("signed-out-reader")
        events = self._open(session_client(user), "aist_api:pipeline_logs_stream")

        end_credentials(user)

        self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_a_demoted_administrator_stops_receiving_another_organizations_logs(self):
        other_type = Product_Type.objects.create(name="Unrelated Org PT")
        Organization.objects.create(name="Unrelated Org", product_type=other_type)
        admin = User.objects.create_superuser(username="stream-admin", email="stream-admin@example.com")
        for url_name in ("aist_api:pipeline_logs_stream", "aist:pipeline_logs_stream"):
            with self.subTest(stream=url_name):
                User.objects.filter(pk=admin.pk).update(is_superuser=True, is_staff=True)
                admin.refresh_from_db()
                AISTPipeline.objects.filter(pk=self.pipeline.pk).update(status=AISTStatus.EXECUTING)
                self.log_path.write_text("", encoding="utf-8")
                events = self._open(session_client(admin), url_name)

                User.objects.filter(pk=admin.pk).update(is_superuser=False, is_staff=False)

                self.assertEqual(self._after_change(events), SSE_REVOKED_EVENT.encode())

    def test_the_live_stream_ends_when_its_token_is_revoked(self):
        client, token = self._token_client(self._reader("live-reader"))
        with patch("aist.services.pipeline_logs.get_redis", return_value=_FakeRedis(["live one", "live two"])), \
                patch("aist.utils.http.SSE_REAUTHORIZE_SECONDS", 0):
            response = client.get(reverse("aist_api:pipeline_logs_stream_redis", kwargs={"pipeline_id": self.pipeline.id}))
            events = iter(response.streaming_content)
            self.assertIn(b"connected", next(events))

            AISTApiToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())

            self.assertEqual(_rest(events), SSE_REVOKED_EVENT.encode())

    def test_the_live_stream_reaches_a_reader_who_keeps_access(self):
        client, _token = self._token_client(self._reader("live-keeper"))
        with patch("aist.services.pipeline_logs.get_redis", return_value=_FakeRedis(["live one"])), \
                patch("aist.utils.http.SSE_REAUTHORIZE_SECONDS", 0):
            response = client.get(reverse("aist_api:pipeline_logs_stream_redis", kwargs={"pipeline_id": self.pipeline.id}))
            rest = _rest(response.streaming_content)

        self.assertIn(b"live one", rest)
        self.assertNotIn(b"event: revoked", rest)
