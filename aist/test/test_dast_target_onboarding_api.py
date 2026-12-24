"""Conversation delivery preserves tenant scope, approval identity and retries."""

import copy
import json
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.cache import caches
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Type_Member, Role
from requests_toolbelt.multipart.decoder import MultipartDecoder
from rest_framework.test import APIClient

from aist.api.throttling import SharedScopedRateThrottle
from aist.integrations.dast_gateway_client import DastGatewayClientError, DastTargetCatalog
from aist.integrations.dast_target_onboarding_contract import normalise_document
from aist.models import (
    AISTApiToken,
    ApiTokenScope,
    DastIntegrationState,
    DastIntegrationValidationState,
    DastOnboardingCommandState,
    DastProjectBinding,
    DastTargetOnboarding,
    DastTargetOnboardingCommand,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    PipelineLaunchRequest,
)
from aist.services.dast_target_onboarding import cleanup_delivered_attachments, due_tasks, process_task
from aist.services.dast_targets import refresh_dast_targets
from aist.test.test_api import AISTApiBase
from aist.test.test_dast_target_binding_api import _target
from aist.test.test_dast_target_onboarding_contract import document
from aist.utils.cache import QUEUE_CACHE_ALIAS
from aist.utils.secrets import MASKED_VALUE


class TargetOnboardingAPITests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        self.client.force_authenticate(user=None)
        self.client.force_login(self.user)
        owner, _created = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        Product_Type_Member.objects.filter(product_type=self.prod_type, user=self.user).update(role=owner)
        self.organization = Organization.objects.create(name="Onboarding organization", product_type=self.prod_type)
        self.integration = OrgIntegration.objects.create(
            organization=self.organization, integration_type=OrgIntegrationType.DAST, name="DAST", is_active=True,
            config={"gateway_url": "https://gateway.example", "contract_major": 2, "integrator_public_id": "public",
                    "ca_bundle": "", "server_fingerprint": "sha256:test"},
        )
        self.list_url = reverse("aist_admin_api:project_dast_target_onboarding", kwargs={"project_id": self.project.pk})
        self.task = DastTargetOnboarding.objects.create(
            project=self.project, integration=self.integration, document=asdict(normalise_document(document())),
        )
        self.task_url = reverse("aist_admin_api:dast_target_onboarding", kwargs={"task_id": self.task.pk})
        self.dispatch = patch("aist.api.dast_target_onboarding.process_dast_target_onboarding.delay").start()
        self.addCleanup(patch.stopall)
        self.remote = MagicMock()

    @contextmanager
    def client_context(self, integration, **kwargs):
        self.assertEqual(integration.pk, self.integration.pk)
        yield self.remote

    def send(self, **changes):
        payload = {"request_id": str(uuid.uuid4()), "action": "create",
                   "descriptor_digest": self.task.document["descriptor_digest"],
                   "values": {"auto_register": False}, "context": {}}
        payload.update(changes)
        return self.client.post(self.task_url, payload, format="json"), payload

    def remote_view(self, *, revision=1):
        payload = document()
        payload["actions"][0].update(id="message", href="onboarding/tasks/provider_task/messages",
                                     context={"expected_revision": revision})
        return {"task_id": "provider_task", "revision": revision, "state": "queued", "document": payload}

    def test_creating_local_task_is_idempotent_and_does_not_contact_gateway(self):
        identity = str(uuid.uuid4())
        for _attempt in range(2):
            response = self.client.post(self.list_url, {"id": identity, "integration_id": self.integration.pk},
                                        format="json")
            self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(DastTargetOnboarding.objects.filter(pk=identity).count(), 1)
        self.assertFalse(self.remote.mock_calls)

    def test_the_list_names_each_document_and_its_version_changes_only_with_the_document(self):
        def listed():
            response = self.client.get(self.list_url)
            self.assertEqual(response.status_code, 200, response.data)
            return response.data[0]

        self.task.document["status"] = "Your decision is needed"
        self.task.save()
        first = listed()
        self.assertEqual((first["title"], first["status"]), (self.task.document["title"], "Your decision is needed"))
        self.assertNotIn("document", first)
        self.task.fetched_at = timezone.now()
        self.task.save()
        self.assertEqual(listed()["document_version"], first["document_version"])
        self.task.document["data"]["messages"] = [{"id": "new"}]
        self.task.save()
        self.assertNotEqual(listed()["document_version"], first["document_version"])
        self.assertEqual(self.client.get(self.task_url).data["document"], self.task.document)

    def test_the_list_names_a_task_whose_document_does_not_say_its_title_or_status(self):
        self.task.document = {}
        self.task.save()
        listed = self.client.get(self.list_url).data[0]
        self.assertIsNone(listed["title"])
        self.assertIsNone(listed["status"])
        self.assertTrue(listed["document_version"])

    def deletion_view(self, *, state="researching", revision=2):
        view = self.remote_view(revision=revision)
        view["state"] = state
        view["document"]["poll_after_seconds"] = 1 if state != "deleted" else None
        view["document"]["actions"] = [{
            "id": "delete", "label": "Delete task", "method": "DELETE",
            "href": "onboarding/tasks/provider_task", "input_key": "",
            "context": {"expected_revision": revision}, "form_schema": {"type": "object"}, "ui_schema": {},
        }]
        return view

    def test_delete_waits_for_dast_confirmation_and_retries_the_same_request(self):
        target = refresh_dast_targets(self.integration, (_target("published"),))[0]
        binding = DastProjectBinding.objects.create(project=self.project, target=target, source_repo_key="source")
        view = self.deletion_view()
        self.task.provider_task_id = view["task_id"]
        self.task.provider_revision = view["revision"]
        self.task.document = asdict(normalise_document(view["document"], task_id=view["task_id"]))
        self.task.save()
        payload = {"request_id": str(uuid.uuid4()), "action": "delete", "values": {},
                   "descriptor_digest": self.task.document["descriptor_digest"],
                   "context": {"expected_revision": 2}}
        response = self.client.delete(self.task_url, payload, format="json")
        self.assertEqual(response.status_code, 202, response.data)
        self.assertTrue(self.client.get(self.task_url).data["deleting"])
        self.remote.onboarding_command.side_effect = DastGatewayClientError("TIMEOUT", retryable=True)
        process_task(self.task.pk, client_context_factory=self.client_context)
        original = self.remote.onboarding_command.call_args
        self.assertTrue(DastTargetOnboarding.objects.filter(pk=self.task.pk).exists())
        self.remote.onboarding_command.side_effect = None
        self.remote.onboarding_command.return_value = self.deletion_view(state="deleting", revision=3)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.remote.onboarding_command.call_args, original)
        self.assertEqual(original.kwargs["method"], "DELETE")
        self.task.refresh_from_db()
        self.assertEqual(self.task.provider_state, "deleting")
        self.remote.onboarding_read.return_value = self.deletion_view(state="deleted", revision=4)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(DastTargetOnboarding.objects.filter(pk=self.task.pk).exists())
        self.assertFalse(DastTargetOnboardingCommand.objects.filter(task_id=self.task.pk).exists())
        self.assertTrue(OrgIntegration.objects.filter(pk=self.integration.pk).exists())
        self.assertTrue(DastProjectBinding.objects.filter(pk=binding.pk, target=target).exists())

    def test_delete_local_form_needs_no_provider_connection(self):
        self.integration.is_active = False
        self.integration.save(update_fields=["is_active"])
        response = self.client.delete(self.task_url, {"request_id": str(uuid.uuid4())}, format="json")
        self.assertEqual(response.status_code, 202, response.data)
        self.assertIn(self.task.pk, due_tasks())
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(DastTargetOnboarding.objects.filter(pk=self.task.pk).exists())
        self.assertFalse(self.remote.mock_calls)

    def test_delete_rejects_a_conversation_with_a_foreign_integration(self):
        other = DastTargetOnboarding.objects.create(project=self.other_project, integration=self.integration)
        url = reverse("aist_admin_api:dast_target_onboarding", kwargs={"task_id": other.pk})
        response = self.client.delete(url, {"request_id": str(uuid.uuid4())}, format="json")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(DastTargetOnboarding.objects.filter(pk=other.pk).exists())
        self.assertFalse(other.commands.exists())

    def test_delete_queued_creation_waits_for_its_remote_identity(self):
        response, _payload = self.send()
        self.assertEqual(response.status_code, 202)
        deleted = self.client.delete(self.task_url, {"request_id": str(uuid.uuid4())}, format="json")
        self.assertEqual(deleted.status_code, 202, deleted.data)
        self.integration.is_active = False
        self.integration.save(update_fields=["is_active"])
        self.assertNotIn(self.task.pk, due_tasks())
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(self.remote.mock_calls)
        self.assertTrue(DastTargetOnboarding.objects.filter(pk=self.task.pk).exists())
        self.integration.is_active = True
        self.integration.save(update_fields=["is_active"])
        self.remote.onboarding_command.return_value = self.deletion_view()
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.task.refresh_from_db()
        self.assertEqual(self.task.provider_task_id, "provider_task")
        self.remote.onboarding_read.return_value = self.deletion_view()
        self.remote.onboarding_command.return_value = self.deletion_view(state="deleting", revision=3)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.remote.onboarding_command.call_args.kwargs["method"], "DELETE")

    def test_progress_refresh_at_same_revision_reaches_the_conversation(self):
        view = self.remote_view()
        self.task.provider_task_id = view["task_id"]
        self.task.provider_revision = view["revision"]
        self.task.save()
        view["document"]["data"]["messages"] = [{
            "id": "turn", "author": "dast", "body": "", "created_at": "2026-01-01T00:00:00Z",
            "progress": {"text": "Inspecting available source repositories", "completed_at": None},
        }]
        self.remote.onboarding_read.return_value = view
        process_task(self.task.pk, client_context_factory=self.client_context)
        response = self.client.get(self.task_url)
        self.assertEqual(response.data["document"]["data"]["messages"][0]["progress"]["text"],
                         "Inspecting available source repositories")

    def test_admin_session_requires_csrf_and_conversation_responses_are_not_cached(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.get(self.task_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        response = client.post(self.list_url, {"id": str(uuid.uuid4()), "integration_id": self.integration.pk},
                               format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(DastTargetOnboarding.objects.count(), 1)

    def test_http_document_keeps_display_references_and_masks_secret_values(self):
        payload = document()
        payload["blocks"] = [{"id": "conversation", "kind": "conversation", "title": "Conversation",
                              "data_key": "messages"}]
        payload["actions"][0]["input_key"] = "values"
        payload["data"] = {"messages": [{"author": "operator", "body": "Use the reader role"}],
                           "password": "private-application-value"}
        self.task.document = asdict(normalise_document(payload))
        self.task.save(update_fields=["document"])
        response = self.client.get(self.task_url)
        self.assertEqual(response.status_code, 200)
        rendered = response.data["document"]
        key = rendered["blocks"][0]["data_key"]
        self.assertEqual(rendered["data"][key][0]["body"], "Use the reader role")
        self.assertEqual(rendered["data"][key][0]["author"], "operator")
        self.assertEqual(rendered["actions"][0]["input_key"], "values")
        self.assertEqual(rendered["data"]["password"], MASKED_VALUE)
        self.assertNotIn("private-application-value", response.content.decode())

    def test_command_retries_forward_provider_fields_once_and_preserve_false(self):
        response, payload = self.send()
        self.assertEqual(response.status_code, 202, response.data)
        repeated = self.client.post(self.task_url, payload, format="json")
        self.assertEqual(repeated.status_code, 202, repeated.data)
        self.assertEqual(DastTargetOnboardingCommand.objects.count(), 1)
        self.remote.onboarding_read.return_value = document()
        self.remote.onboarding_command.return_value = self.remote_view()
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.remote.onboarding_command.assert_called_once_with(
            task_id="", method="POST", href="onboarding/tasks",
            body={"request_id": payload["request_id"], "values": {"auto_register": False}},
        )
        self.task.refresh_from_db()
        self.assertEqual(self.task.provider_task_id, "provider_task")
        receipt = self.client.get(reverse("aist_admin_api:dast_target_onboarding_command",
                                         kwargs={"task_id": self.task.pk, "request_id": payload["request_id"]}))
        self.assertEqual(receipt.data["state"], DastOnboardingCommandState.ACCEPTED)
        self.assertNotIn("values", receipt.data)

    def test_attachment_uses_the_same_outbox_and_is_removed_after_provider_acceptance(self):
        view = self.remote_view()
        view["document"]["actions"][0].update(
            id="attach", href="onboarding/tasks/provider_task/resources", transport="file",
            form_schema={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        )
        self.task.provider_task_id = "provider_task"
        self.task.document = asdict(normalise_document(view["document"], task_id="provider_task"))
        self.task.save()
        decision = {"request_id": str(uuid.uuid4()), "action": "attach",
                    "descriptor_digest": self.task.document["descriptor_digest"],
                    "values": {"name": "source.zip"}, "context": {"expected_revision": 1}}
        content = b"private-source-archive"
        with tempfile.TemporaryDirectory() as directory, self.settings(MEDIA_ROOT=directory):
            def submit():
                return self.client.post(self.task_url, {
                    "command": json.dumps(decision), "attachment": SimpleUploadedFile("source.zip", content),
                }, format="multipart")

            accepted = submit()
            self.assertEqual(accepted.status_code, 202, accepted.data)
            self.assertEqual(submit().status_code, 202)
            command = DastTargetOnboardingCommand.objects.get(pk=decision["request_id"])
            path, storage = command.attachment.name, command.attachment.storage
            self.assertTrue(storage.exists(path))
            media_client = Client()
            media_client.force_login(self.user)
            media_response = media_client.get(storage.url(path))
            self.assertFalse(media_response.streaming)
            self.assertNotIn(content, media_response.content)
            with patch.object(DastTargetOnboarding, "save", side_effect=RuntimeError("task write failed")):
                failed_write = self.client.post(self.task_url, {
                    "command": json.dumps({**decision, "request_id": str(uuid.uuid4())}),
                    "attachment": SimpleUploadedFile("source.zip", content),
                }, format="multipart")
                self.assertEqual(failed_write.status_code, 500, failed_write.data)
            self.assertEqual(DastTargetOnboardingCommand.objects.count(), 1)
            self.assertEqual(len([entry for entry in Path(directory).rglob("*") if entry.is_file()]), 1)

            def receive(**kwargs):
                with kwargs["attachment"].open("rb") as source:
                    self.assertEqual(source.read(), content)
                self.assertNotIn("private-source", json.dumps(kwargs["body"]))
                return self.remote_view(revision=2)

            self.remote.onboarding_read.return_value = view
            self.remote.onboarding_command.side_effect = receive
            with self.captureOnCommitCallbacks(execute=True):
                process_task(self.task.pk, client_context_factory=self.client_context)
            self.assertFalse(storage.exists(path))
            command.refresh_from_db()
            self.assertEqual(command.state, DastOnboardingCommandState.ACCEPTED)
            self.assertEqual(submit().status_code, 202)
            self.assertEqual(DastTargetOnboardingCommand.objects.count(), 1)

    def test_initial_attachments_share_one_durable_request_and_survive_delivery_retry(self):
        payload = document()
        payload["actions"][0].update(
            transport="multipart", file_input={"field": "materials", "label": "Add material", "file_name_field": "name"},
            form_schema={"type": "object", "properties": {
                "materials": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}},
            }},
        )
        self.task.document = asdict(normalise_document(payload))
        self.task.save()
        decision = {"request_id": str(uuid.uuid4()), "action": "create",
                    "descriptor_digest": self.task.document["descriptor_digest"], "context": {},
                    "values": {"materials": [{"name": "guide.txt"}, {"name": "access.json"}]}}
        contents = [b"public guide", b'{"reader":{"password":"test-only-value"}}']
        with tempfile.TemporaryDirectory() as directory, self.settings(MEDIA_ROOT=directory):
            def submit(values=contents):
                return self.client.post(self.task_url, {
                    "command": json.dumps(decision),
                    "attachments": [SimpleUploadedFile(str(index), value) for index, value in enumerate(values)],
                }, format="multipart")

            self.assertEqual(submit().status_code, 202)
            self.assertEqual(submit().status_code, 202)
            self.assertEqual(submit([b"changed", contents[1]]).status_code, 409)
            command = self.task.commands.get()
            stored_path = command.attachment.name
            sent = []

            def receive(**kwargs):
                with kwargs["attachment"].open("rb") as source:
                    encoded = source.read()
                sent.append(encoded)
                parts = MultipartDecoder(encoded, kwargs["attachment_content_type"]).parts
                self.assertEqual(json.loads(parts[0].content)["values"], decision["values"])
                self.assertEqual([part.content for part in parts[1:]], contents)
                if len(sent) == 1:
                    msg = "NETWORK_ERROR"
                    raise DastGatewayClientError(msg, retryable=True)
                return self.remote_view()

            self.remote.onboarding_command.side_effect = receive
            process_task(self.task.pk, client_context_factory=self.client_context)
            command.refresh_from_db()
            self.assertEqual(command.state, DastOnboardingCommandState.PENDING)
            self.assertTrue(command.attachment.storage.exists(stored_path))
            with self.captureOnCommitCallbacks(execute=True):
                process_task(self.task.pk, client_context_factory=self.client_context)
            self.assertEqual(sent[0], sent[1])
            self.assertFalse(command.attachment.storage.exists(stored_path))
            self.assertEqual(self.task.commands.count(), 1)

    def test_cleanup_recovers_lost_callback_without_removing_pending_uploads(self):
        with tempfile.TemporaryDirectory() as directory, self.settings(MEDIA_ROOT=directory):
            commands = []
            for state in DastOnboardingCommandState.values:
                command = DastTargetOnboardingCommand.objects.create(
                    task=self.task, requester=self.user, action="attach", descriptor_digest="descriptor", state=state,
                    attachment=SimpleUploadedFile("accounts.json", b'{"member":{"password":"test-only-value"}}'),
                )
                commands.append((command, command.attachment.name))
            cleanup_delivered_attachments()
            cleanup_delivered_attachments()
            for command, path in commands:
                command.refresh_from_db()
                self.assertEqual(command.attachment.storage.exists(path), command.state == DastOnboardingCommandState.PENDING)

    def test_changed_request_identity_and_cross_project_access_are_refused(self):
        response, payload = self.send()
        self.assertEqual(response.status_code, 202)
        payload["values"] = {"auto_register": True}
        self.assertEqual(self.client.post(self.task_url, payload, format="json").status_code, 409)
        cross_project = self.client.post(
            reverse("aist_admin_api:project_dast_target_onboarding", kwargs={"project_id": self.other_project.pk}),
            {"id": str(uuid.uuid4()), "integration_id": self.integration.pk}, format="json",
        )
        self.assertEqual(cross_project.status_code, 404)

    def test_permission_revocation_after_enqueue_prevents_delivery(self):
        self.assertEqual(self.send()[0].status_code, 202)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(self.remote.mock_calls)
        command = self.task.commands.get()
        self.assertEqual(command.state, DastOnboardingCommandState.REFUSED)
        self.assertEqual(command.error_code, "AUTHORITY_REVOKED")

    def test_disabled_integration_preserves_pending_delivery_without_contacting_dast(self):
        self.assertEqual(self.send()[0].status_code, 202)
        self.integration.is_active = False
        self.integration.save(update_fields=["is_active"])
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(self.remote.mock_calls)
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.PENDING)
        self.assertNotIn(self.task.pk, due_tasks())
        self.integration.is_active = True
        self.integration.save(update_fields=["is_active"])
        self.assertIn(self.task.pk, due_tasks())

    def test_project_deletion_removes_local_conversations_without_deleting_integration(self):
        self.assertEqual(self.send()[0].status_code, 202)
        self.project.delete()
        self.assertFalse(DastTargetOnboarding.objects.filter(pk=self.task.pk).exists())
        self.assertFalse(DastTargetOnboardingCommand.objects.exists())
        self.assertTrue(OrgIntegration.objects.filter(pk=self.integration.pk).exists())

    def test_stale_provider_form_never_rewrites_operator_approval(self):
        proposed = self.remote_view(revision=3)
        action = proposed["document"]["actions"][0]
        action.update(id="approve", href="onboarding/tasks/provider_task/approve",
                      input_key="", context={"expected_revision": 3, "proposal_digest": "approved-digest"},
                      form_schema={"type": "object", "additionalProperties": False})
        self.task.provider_task_id = "provider_task"
        self.task.provider_revision = 3
        self.task.document = asdict(normalise_document(proposed["document"], task_id="provider_task"))
        self.task.save()
        response, _payload = self.send(action="approve", values={}, context=action["context"])
        self.assertEqual(response.status_code, 202, response.data)
        changed = copy.deepcopy(proposed)
        changed["revision"] = 4
        changed["document"]["actions"][0]["context"]["expected_revision"] = 4
        DastTargetOnboarding.objects.filter(pk=self.task.pk).update(
            provider_revision=4, document=asdict(normalise_document(changed["document"], task_id="provider_task")),
        )
        self.remote.onboarding_command.return_value = {"code": "ONBOARDING_CONFLICT"}
        process_task(self.task.pk, client_context_factory=self.client_context)
        sent = self.remote.onboarding_command.call_args.kwargs["body"]
        self.assertEqual(sent["expected_revision"], 3)
        self.assertEqual(sent["proposal_digest"], "approved-digest")
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.REFUSED)

    def test_queued_reply_survives_provider_progress_without_rewriting_operator_input(self):
        view = self.remote_view(revision=3)
        self.task.provider_task_id = "provider_task"
        self.task.provider_revision = 3
        self.task.document = asdict(normalise_document(view["document"], task_id="provider_task"))
        self.task.save()
        response, payload = self.send(action="message", context={"expected_revision": 3})
        self.assertEqual(response.status_code, 202, response.data)
        newer = self.remote_view(revision=4)
        DastTargetOnboarding.objects.filter(pk=self.task.pk).update(
            provider_revision=4, document=asdict(normalise_document(newer["document"], task_id="provider_task")),
        )
        self.remote.onboarding_command.return_value = self.remote_view(revision=5)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.remote.onboarding_command.call_args.kwargs["body"], {
            "expected_revision": 3, "request_id": payload["request_id"], "values": payload["values"],
        })
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.ACCEPTED)

    def test_lost_provider_answer_retries_the_frozen_request(self):
        self.assertEqual(self.send()[0].status_code, 202)
        self.remote.onboarding_read.return_value = document()
        self.remote.onboarding_command.side_effect = RuntimeError("simulate loss after provider accepted")
        with self.assertRaises(RuntimeError):
            process_task(self.task.pk, client_context_factory=self.client_context)
        first_call = self.remote.onboarding_command.call_args
        command = self.task.commands.get()
        self.assertEqual(command.state, DastOnboardingCommandState.PENDING)
        self.assertEqual(command.wire_body["values"], {"auto_register": False})
        self.remote.onboarding_read.side_effect = AssertionError("retry must not reconstruct the request")
        self.remote.onboarding_command.side_effect = None
        self.remote.onboarding_command.return_value = self.remote_view()
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.remote.onboarding_command.call_args, first_call)
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.ACCEPTED)

    def published_view(self):
        DastIntegrationState.objects.get_or_create(
            integration=self.integration, defaults={"validation_state": DastIntegrationValidationState.READY},
        )
        self.task.provider_task_id = "provider_task"
        self.task.save(update_fields=["provider_task_id"])
        command = DastTargetOnboardingCommand.objects.create(
            task=self.task, requester=self.user, action="approve", descriptor_digest="display-digest",
            state=DastOnboardingCommandState.ACCEPTED,
            wire_method="POST", wire_href="onboarding/tasks/provider_task/approve",
            wire_body={"proposal_digest": "approved-digest"},
        )
        target = _target()
        view = self.remote_view(revision=5)
        view["state"] = "published"
        view["document"]["poll_after_seconds"] = None
        view["published_bindings"] = [{
            "target": target.provider_id, "revision": "a" * 64, "request_id": str(command.pk),
            "proposal_digest": "approved-digest", "binding": {
                "capability_revision": target.capability_revision, "schema_digest": target.schema_digest,
                "source_repo_key": "source", "parameter_snapshot": {},
            },
        }]
        self.remote.onboarding_read.return_value = view
        self.remote.catalog.return_value = DastTargetCatalog(
            contract_version="2.0", etag="published-catalog", targets=(target,),
        )
        return view

    def test_publication_uses_catalog_sync_and_ordinary_binding_without_launching_a_scan(self):
        self.published_view()
        launch_count = PipelineLaunchRequest.objects.count()

        process_task(self.task.pk, client_context_factory=self.client_context)

        binding = DastProjectBinding.objects.get(project=self.project)
        self.assertEqual(binding.target.integration, self.integration)
        self.assertEqual(binding.target.provider_id, "app")
        self.assertEqual(binding.source_repo_key, "source")
        self.integration.dast_state.refresh_from_db()
        self.assertEqual(self.integration.dast_state.capabilities_etag, "published-catalog")
        self.task.refresh_from_db()
        self.assertEqual(next(iter(self.task.binding_results.values()))["binding_id"], binding.pk)
        self.assertIsNone(self.task.next_refresh_at)
        self.assertEqual(PipelineLaunchRequest.objects.count(), launch_count)
        self.remote.onboarding_command.assert_not_called()

        # Completed recovery must not recreate a binding an operator later removes deliberately.
        binding.delete()
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.remote.catalog.assert_called_once()

    def test_catalog_outage_after_publication_recovers_without_republishing_the_target(self):
        self.published_view()
        self.remote.catalog.side_effect = DastGatewayClientError("GATEWAY_UNREACHABLE")
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.task.refresh_from_db()
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.assertIsNotNone(self.task.next_refresh_at)
        self.assertEqual(next(iter(self.task.binding_results.values()))["error_code"], "GATEWAY_UNREACHABLE")

        self.remote.catalog.side_effect = None
        process_task(self.task.pk, client_context_factory=self.client_context)

        self.assertEqual(DastProjectBinding.objects.filter(project=self.project).count(), 1)
        self.remote.onboarding_command.assert_not_called()

    def test_changed_catalog_requires_review_instead_of_binding_an_unapproved_revision(self):
        view = self.published_view()
        view["published_bindings"][0]["binding"]["capability_revision"] = "sha256:" + "b" * 64

        process_task(self.task.pk, client_context_factory=self.client_context)

        self.task.refresh_from_db()
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.assertEqual(next(iter(self.task.binding_results.values()))["error_code"], "BINDING_REVIEW_REQUIRED")
        self.remote.catalog.assert_called_once()
        self.remote.onboarding_command.assert_not_called()

    def test_binding_recovery_revalidates_the_approvers_current_authority(self):
        self.published_view()
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        process_task(self.task.pk, client_context_factory=self.client_context)

        self.remote.catalog.assert_not_called()
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.task.refresh_from_db()
        self.assertEqual(next(iter(self.task.binding_results.values()))["error_code"], "BINDING_AUTHORITY_REVOKED")

    def test_publication_cannot_use_an_approval_from_another_conversation(self):
        view = self.published_view()
        other = DastTargetOnboarding.objects.create(project=self.project, integration=self.integration)
        self.task.commands.update(task=other)

        process_task(self.task.pk, client_context_factory=self.client_context)

        self.remote.catalog.assert_not_called()
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.assertTrue(other.commands.filter(pk=view["published_bindings"][0]["request_id"]).exists())

    def test_new_publication_preserves_operator_changes_to_an_existing_binding(self):
        self.published_view()
        process_task(self.task.pk, client_context_factory=self.client_context)
        binding = DastProjectBinding.objects.get(project=self.project)
        binding.enabled = False
        binding.save(update_fields=["enabled"])
        self.task.refresh_from_db()
        self.published_view()

        process_task(self.task.pk, client_context_factory=self.client_context)

        binding.refresh_from_db()
        self.assertFalse(binding.enabled)
        self.assertEqual(DastProjectBinding.objects.filter(project=self.project).count(), 1)

    def test_initial_creation_serializes_independent_submissions_and_preserves_retries(self):
        first, payload = self.send()
        self.assertEqual(first.status_code, 202)
        self.assertEqual(self.send()[0].status_code, 409)
        self.assertEqual(self.client.post(self.task_url, payload, format="json").status_code, 202)
        self.remote.onboarding_command.return_value = self.remote_view()
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.task.commands.count(), 1)
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.ACCEPTED)

    def test_invalid_saved_creation_is_refused_and_conversation_can_refresh(self):
        self.send()
        self.task.provider_task_id = "provider_task"
        self.task.save(update_fields=["provider_task_id"])
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.REFUSED)
        self.remote.onboarding_command.assert_not_called()
        self.remote.onboarding_read.return_value = self.remote_view(revision=2)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.task.refresh_from_db()
        self.assertEqual(self.task.provider_revision, 2)

    def test_authority_revoked_during_connection_acquisition_prevents_delivery(self):
        self.assertEqual(self.send()[0].status_code, 202)

        @contextmanager
        def acquired_connection(integration, **kwargs):
            type(self.user).objects.filter(pk=self.user.pk).update(is_active=False)
            yield self.remote

        process_task(self.task.pk, client_context_factory=acquired_connection)
        self.remote.onboarding_command.assert_not_called()
        self.assertEqual(self.task.commands.get().error_code, "AUTHORITY_REVOKED")
        self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.REFUSED)

    def _pat_client(self):
        token, raw = AISTApiToken.issue(user=self.user, organization=self.organization,
                                      name=f"onboarding-{uuid.uuid4()}", scope=ApiTokenScope.READ_WRITE)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        return token

    def test_scoped_token_cannot_read_or_submit_admin_onboarding_even_for_superuser(self):
        self._pat_client()
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.get(self.task_url).status_code, 403)
        self.assertEqual(self.send()[0].status_code, 403)
        self.assertEqual(self.client.delete(self.task_url, {"request_id": str(uuid.uuid4())}, format="json").status_code, 403)
        self.assertFalse(self.task.commands.exists())

    def test_previous_scoped_token_approval_cannot_publish_a_binding(self):
        token = self._pat_client()
        self.published_view()
        self.task.commands.filter(action="approve").update(api_token=token, token_bound=True)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.assertFalse(DastProjectBinding.objects.filter(project=self.project).exists())
        self.remote.catalog.assert_not_called()

    def test_admin_role_revocation_before_delivery_prevents_provider_mutation(self):
        self.assertEqual(self.send()[0].status_code, 202)
        type(self.user).objects.filter(pk=self.user.pk).update(is_superuser=False)
        process_task(self.task.pk, client_context_factory=self.client_context)
        self.remote.onboarding_command.assert_not_called()
        self.assertEqual(self.task.commands.get().error_code, "AUTHORITY_REVOKED")

    def test_owner_session_and_legacy_public_routes_cannot_reach_onboarding(self):
        self.user.is_superuser = False
        self.user.save(update_fields=["is_superuser"])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.send()[0].status_code, 403)
        for url in (self.list_url, self.task_url):
            self.assertEqual(self.client.get(url.removeprefix("/aist-admin")).status_code, 404)
        self.assertFalse(self.task.commands.exists())

    def test_pat_changes_before_or_during_connection_prevent_deferred_delivery(self):
        for during_connection in (False, True):
            for change in ("revoke", "expire", "downgrade", "delete"):
                with self.subTest(change=change, during_connection=during_connection):
                    self.task = DastTargetOnboarding.objects.create(
                        project=self.project, integration=self.integration,
                        document=asdict(normalise_document(document())),
                    )
                    self.task_url = reverse("aist_admin_api:dast_target_onboarding", kwargs={"task_id": self.task.pk})
                    token = self._pat_client()
                    self.client = APIClient()
                    self.client.force_login(self.user)
                    response, _payload = self.send()
                    self.assertEqual(response.status_code, 202, response.data)

                    self.task.commands.update(api_token=token, token_bound=True)

                    def revoke(token=token, change=change):
                        if change == "delete":
                            token.delete()
                        else:
                            updates = {"revoke": {"revoked_at": timezone.now()},
                                       "expire": {"expires_at": timezone.now() - timedelta(seconds=1)},
                                       "downgrade": {"scope": ApiTokenScope.READ_ONLY}}
                            AISTApiToken.objects.filter(pk=token.pk).update(**updates[change])

                    @contextmanager
                    def connection(integration, during_connection=during_connection, revoke=revoke, **kwargs):
                        if during_connection:
                            revoke()
                        yield self.remote

                    if not during_connection:
                        revoke()
                    self.remote.reset_mock()
                    process_task(self.task.pk, client_context_factory=connection)
                    self.remote.onboarding_command.assert_not_called()
                    self.assertEqual(self.task.commands.get().state, DastOnboardingCommandState.REFUSED)
                    self.assertEqual(self.task.commands.get().error_code, "AUTHORITY_REVOKED")

    def test_late_delivery_after_deletion_records_why_it_was_skipped(self):
        identity = self.task.pk
        self.task.delete()
        with self.assertLogs("aist.services.dast_target_onboarding", level="INFO") as logs:
            process_task(identity, client_context_factory=self.client_context)
        self.assertIn(str(identity), logs.output[0])
        self.assertIn("missing", logs.output[0])
        self.remote.onboarding_command.assert_not_called()

    def test_write_admission_budget_does_not_charge_conversation_or_receipt_polling(self):
        caches[QUEUE_CACHE_ALIAS].clear()
        rates = dict(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], aist_dast_onboarding_write="2/hour")
        with patch.object(SharedScopedRateThrottle, "THROTTLE_RATES", rates):
            response, payload = self.send()
            self.assertEqual(response.status_code, 202)
            receipt_url = reverse("aist_admin_api:dast_target_onboarding_command",
                                  kwargs={"task_id": self.task.pk, "request_id": payload["request_id"]})
            for _poll in range(5):
                self.assertEqual(self.client.get(receipt_url).status_code, 200)
                self.assertEqual(self.client.get(self.task_url).status_code, 200)
            self.assertEqual(self.client.post(self.task_url, payload, format="json").status_code, 202)
            self.assertEqual(self.client.post(self.task_url, payload, format="json").status_code, 429)
            self.assertEqual(self.task.commands.count(), 1)
        caches[QUEUE_CACHE_ALIAS].clear()
