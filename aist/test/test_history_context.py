"""History actors at real HTTP and Celery boundaries."""
from __future__ import annotations

import json
from unittest.mock import patch

import crum
import pghistory
from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from aist.models import AISTApiToken, AISTProject, ApiTokenScope, Organization, OrgIntegration, WorkItemLink
from aist.tasks.work_items import sync_work_item_link
from aist.test.history_fixtures import HistoryFixtureBase
from aist.test.test_api import AISTApiBase
from aist.work_items.sync import LinkSyncResult


class HistoryHTTPTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="History", product_type=self.prod_type)
        self.integration = OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="GitLab")
        self.url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": self.integration.pk})

    def test_session_and_pat_requests_record_authenticated_actor(self):
        session_client = APIClient()
        session_client.force_login(self.user)
        response = session_client.patch(self.url, {"name": "Session change"}, format="json")
        self.assertEqual(response.status_code, 200)
        event_model = apps.get_model("aist", "OrgIntegrationEvent")
        event = event_model.objects.filter(pgh_obj_id=self.integration.pk, pgh_label="update").latest("pgh_id")
        self.assertEqual(event.pgh_context["user"], self.user.pk)
        self.assertEqual(event.pgh_context["url"], self.url)

        _, raw = AISTApiToken.issue(user=self.user, organization=self.org, name="History test", scope=ApiTokenScope.READ_WRITE)
        token_client = APIClient()
        token_client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        response = token_client.patch(self.url, {"name": "Token change"}, format="json")
        self.assertEqual(response.status_code, 200)
        token_event = event_model.objects.filter(pgh_obj_id=self.integration.pk, pgh_label="update").latest("pgh_id")
        self.assertEqual(token_event.pgh_context["user"], self.user.pk)
        self.assertNotEqual(event.pgh_context_id, token_event.pgh_context_id)

    def test_other_actor_does_not_rewrite_prior_context_and_denial_has_no_mutation(self):
        self.assertEqual(self.client.patch(self.url, {"name": "First"}, format="json").status_code, 200)
        admin = get_user_model().objects.create_superuser("history_admin", "history@example.com", "fixture-password")
        second = APIClient()
        second.force_login(admin)
        self.assertEqual(second.patch(self.url, {"name": "Second"}, format="json").status_code, 200)
        events = apps.get_model("aist", "OrgIntegrationEvent").objects.filter(
            pgh_obj_id=self.integration.pk, pgh_label="update",
        ).order_by("pgh_id")
        self.assertEqual([event.pgh_context["user"] for event in events], [self.user.pk, admin.pk])
        foreign_org = Organization.objects.create(name="Other", product_type=self.other_prod_type)
        foreign = OrgIntegration.objects.create(organization=foreign_org, integration_type="GITLAB", name="Other")
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": foreign.pk})
        count = apps.get_model("aist", "OrgIntegrationEvent").objects.count()
        self.assertEqual(self.client.patch(url, {"name": "Denied"}, format="json").status_code, 404)
        self.assertEqual(apps.get_model("aist", "OrgIntegrationEvent").objects.count(), count)


class HistoryTaskTests(HistoryFixtureBase):
    def setUp(self):
        super().setUp()
        self.link = WorkItemLink.objects.create(finding=self.finding, external_url="https://issues.example.com/SEC-1")

    def _sync(self, link):
        WorkItemLink.objects.filter(pk=link.pk).update(raw_status="Done")
        return LinkSyncResult(link_id=link.pk, success=True)

    def test_direct_delay_preserves_actor_and_scheduled_task_has_none(self):
        with patch("aist.work_items.sync.sync_link", side_effect=self._sync), \
                override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True), \
                crum.impersonate(self.user):
            sync_work_item_link.delay(self.link.pk).get()
        events = apps.get_model("aist", "WorkItemLinkEvent").objects.filter(pgh_obj_id=self.link.pk, pgh_label="update")
        first = events.latest("pgh_id")
        self.assertEqual(first.pgh_context["user"], self.user.pk)
        self.assertEqual(first.pgh_context["task_name"], sync_work_item_link.name)
        self.assertEqual(first.pgh_context["source"], "celery")
        WorkItemLink.objects.filter(pk=self.link.pk).update(raw_status="Reopened")
        with patch("aist.work_items.sync.sync_link", side_effect=self._sync):
            sync_work_item_link.apply(args=(self.link.pk,), throw=True)
        last = events.latest("pgh_id")
        self.assertIsNone(last.pgh_context["user"])
        self.assertNotEqual(first.pgh_context_id, last.pgh_context_id)

    def test_failed_task_context_does_not_leak_to_next_task(self):
        with patch("aist.work_items.sync.sync_link", side_effect=RuntimeError("fixture failure")), self.assertRaises(RuntimeError):
            sync_work_item_link.apply(args=(self.link.pk,), kwargs={"async_user_id": self.user.pk}, throw=True)
        with patch("aist.work_items.sync.sync_link", side_effect=self._sync):
            sync_work_item_link.apply(args=(self.link.pk,), throw=True)
        event = apps.get_model("aist", "WorkItemLinkEvent").objects.filter(pgh_obj_id=self.link.pk).latest("pgh_id")
        self.assertIsNone(event.pgh_context["user"])

    def test_serialized_dispatch_keeps_actor_after_producer_context_ends(self):
        with crum.impersonate(self.user), patch("celery.app.task.Task.apply_async") as publish:
            sync_work_item_link.delay(self.link.pk)
        message = json.loads(json.dumps(publish.call_args.kwargs))
        with patch("aist.work_items.sync.sync_link", side_effect=self._sync):
            sync_work_item_link.apply(args=message["args"], kwargs=message["kwargs"], throw=True)
        event = apps.get_model("aist", "WorkItemLinkEvent").objects.filter(pgh_obj_id=self.link.pk).latest("pgh_id")
        self.assertEqual(event.pgh_context["user"], self.user.pk)

    def test_eager_task_restores_outer_request_context(self):
        with pghistory.context(user=self.user.pk, source="http"), patch("aist.work_items.sync.sync_link", side_effect=self._sync):
            sync_work_item_link.apply(args=(self.link.pk,), throw=True)
            AISTProject.objects.filter(pk=self.project.pk).update(compilable=True)
        event = apps.get_model("aist", "AISTProjectEvent").objects.filter(pgh_obj_id=self.project.pk).latest("pgh_id")
        self.assertEqual(event.pgh_context["source"], "http")
        self.assertIsNone(event.pgh_context.get("task_name"))
