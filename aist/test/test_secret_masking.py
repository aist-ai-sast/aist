from __future__ import annotations

import json
from unittest.mock import patch

from django.http import JsonResponse
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from dojo.models import Engagement, Finding, Test, Test_Type

from aist.action_runs import ActionRun, ActionRunSource, ActionRunStatus
from aist.logging_transport import get_pipeline_log_path, scoped_pipeline_logging
from aist.models import AISTPipeline, AISTStatus, Organization, OrgIntegration, OrgIntegrationType
from aist.services.pipeline_actions import record_action_run
from aist.test.test_api import AISTApiBase
from aist.utils.secrets import MASKED_VALUE, mask_sensitive_data, mask_sensitive_text
from aist_site.middleware import AistResponseMaskingMiddleware

TEST_GITLAB_PAT = "xglpat-abcdef12345678".removeprefix("x")


class SecretsMaskingUtilsTests(AISTApiBase):
    def test_script_masking_preserves_line_endings_and_trailing_newlines(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                content = newline.join(["#!/bin/bash", "password=secret-value", "echo ready", "", ""])
                self.assertEqual(
                    mask_sensitive_data({"content": content})["content"],
                    content.replace("secret-value", MASKED_VALUE),
                )

    def test_mask_sensitive_text_masks_generic_secrets_and_url_credentials(self):
        text = "https://user:my-password@example.com/repo.git?api_key=secret-value\npassword=hunter2"

        masked = mask_sensitive_text(text)

        self.assertNotIn("my-password", masked)
        self.assertNotIn("secret-value", masked)
        self.assertNotIn("hunter2", masked)
        self.assertIn(f"https://user:{MASKED_VALUE}@", masked)
        self.assertIn(f"api_key={MASKED_VALUE}", masked)
        self.assertIn(f"password={MASKED_VALUE}", masked)

    def test_mask_sensitive_text_masks_one_field_and_the_token_after_its_scheme(self):
        self.assertEqual(
            mask_sensitive_text("_token=abc&roles[]=1&password=a&b"),
            f"_token={MASKED_VALUE}&roles[]=1&password={MASKED_VALUE}")
        self.assertEqual(
            mask_sensitive_text("Authorization: Bearer abc.def"), f"Authorization: Bearer {MASKED_VALUE}")

    def test_mask_sensitive_text_masks_bare_tokens(self):
        text = "gitlab token glpat-abcdef12345678 and github token ghp_0123456789abcdef0123"

        masked = mask_sensitive_text(text)

        self.assertNotIn("glpat-abcdef12345678", masked)
        self.assertNotIn("ghp_0123456789abcdef0123", masked)
        self.assertEqual(masked.count(MASKED_VALUE), 2)

    def test_mask_sensitive_data_masks_only_sensitive_keys(self):
        payload = {
            "title": "Mitigated",
            "cvss": "3.1",
            "line": 33,
            "created": "08/02/2026, 01:00:00",
            "key": "semgrep",
            "token": "plain-token",
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(masked["title"], "Mitigated")
        self.assertEqual(masked["cvss"], "3.1")
        self.assertEqual(masked["line"], 33)
        self.assertEqual(masked["created"], "08/02/2026, 01:00:00")
        self.assertEqual(masked["key"], "semgrep")
        self.assertEqual(masked["token"], MASKED_VALUE)

    def test_mask_sensitive_data_does_not_mask_work_item_fields(self):
        # external_key, external_id, external_url are issue tracker identifiers, not secrets
        payload = {
            "id": 1,
            "external_key": "PROJ-42",
            "external_id": "1234567",
            "external_url": "https://jira.example.com/browse/PROJ-42",
            "title": "Fix auth bypass",
            "status_category": "OPEN",
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(masked["external_key"], "PROJ-42")
        self.assertEqual(masked["external_id"], "1234567")
        self.assertEqual(masked["external_url"], "https://jira.example.com/browse/PROJ-42")
        self.assertEqual(masked["title"], "Fix auth bypass")
        self.assertEqual(masked["status_category"], "OPEN")

    def test_mask_sensitive_data_preserves_safe_vpn_secret_presence_flags(self):
        payload = {
            "vpn_secret": {
                "tls_key_type": "tls-auth",
                "has_ovpn_content": True,
                "has_client_cert": True,
                "has_client_key": True,
                "has_username": False,
            },
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(
            masked["vpn_secret"],
            {
                "tls_key_type": "tls-auth",
                "has_ovpn_content": True,
                "has_client_cert": True,
                "has_client_key": True,
                "has_username": False,
            },
        )

    def test_mask_sensitive_data_preserves_dast_binding_source_repo_key(self):
        payload = {
            "id": 5,
            "source_repo_key": "api-frontend",
            "enabled": True,
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(masked["source_repo_key"], "api-frontend")

    def test_mask_sensitive_data_masks_raw_vpn_secret_fields_if_they_appear(self):
        payload = {
            "vpn_secret": {
                "ovpn_content": "client\nremote vpn.example.com 1194",
                "ca_cert": "CA",
                "client_cert": "CERT",
                "client_key": "KEY",
                "tls_auth_key": "TLS",
                "vpn_password": "hunter2",
            },
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(masked["vpn_secret"]["ovpn_content"], MASKED_VALUE)
        self.assertEqual(masked["vpn_secret"]["ca_cert"], MASKED_VALUE)
        self.assertEqual(masked["vpn_secret"]["client_cert"], MASKED_VALUE)
        self.assertEqual(masked["vpn_secret"]["client_key"], MASKED_VALUE)
        self.assertEqual(masked["vpn_secret"]["tls_auth_key"], MASKED_VALUE)
        self.assertEqual(masked["vpn_secret"]["vpn_password"], MASKED_VALUE)

    def test_mask_sensitive_data_masks_repo_url_credentials_under_non_sensitive_key(self):
        payload = {
            "env": {
                "REPO_URL": "https://oauth2:glpat-example-token-1234567890@gitlab.example.com/dev/example_project.git",
                "PROJECT_NAME": "dev_example_project",
            },
        }

        masked = mask_sensitive_data(payload)
        masked_url = masked["env"]["REPO_URL"]

        self.assertNotIn("glpat-example-token-1234567890", masked_url)
        self.assertIn(f"https://oauth2:{MASKED_VALUE}@", masked_url)
        self.assertEqual(masked["env"]["PROJECT_NAME"], "dev_example_project")

    def test_mask_sensitive_data_masks_github_repo_url_credentials_under_non_sensitive_key(self):
        payload = {
            "env": {
                "REPO_URL": "https://x-access-token:ghp_exampletoken1234567890@github.com/example-org/example-repo.git",
                "PROJECT_NAME": "example-repo",
            },
        }

        masked = mask_sensitive_data(payload)
        masked_url = masked["env"]["REPO_URL"]

        self.assertNotIn("ghp_exampletoken1234567890", masked_url)
        self.assertIn(f"https://x-access-token:{MASKED_VALUE}@", masked_url)
        self.assertEqual(masked["env"]["PROJECT_NAME"], "example-repo")


class PipelineLogsMaskingAPITests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-mask-logs",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )

    def test_pipeline_logs_full_masks_secrets(self):
        get_pipeline_log_path(self.pipeline.id).write_text("", encoding="utf-8")
        with scoped_pipeline_logging(self.pipeline.id) as logger:
            logger.info("clone https://oauth2:glpat-abcdef12345678@gitlab.example.com/group/repo.git")
            logger.info("PRIVATE-TOKEN: glpat-abcdef12345678")

        resp = self.client.get(reverse("aist_api:pipeline_logs_full", kwargs={"pipeline_id": self.pipeline.id}))

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertNotIn("glpat-abcdef12345678", body)
        self.assertIn(f"https://oauth2:{MASKED_VALUE}@", body)
        self.assertIn(f"PRIVATE-TOKEN: {MASKED_VALUE}", body)

    def test_pipeline_logs_progressive_masks_secrets(self):
        get_pipeline_log_path(self.pipeline.id).write_text("", encoding="utf-8")
        with scoped_pipeline_logging(self.pipeline.id) as logger:
            logger.info("token=glpat-abcdef12345678")

        resp = self.client.get(
            reverse("aist_api:pipeline_logs_progressive", kwargs={"pipeline_id": self.pipeline.id}),
            data={"tail": 10},
        )

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertNotIn("glpat-abcdef12345678", body)
        self.assertIn(f"token={MASKED_VALUE}", body)

    @patch("aist.utils.secrets.mask_sensitive_text", wraps=mask_sensitive_text)
    def test_pipeline_logs_full_filters_once(self, wrapped_mask):
        log_path = get_pipeline_log_path(self.pipeline.id)
        log_path.write_text("token=plain-token\n", encoding="utf-8")

        resp = self.client.get(reverse("aist_api:pipeline_logs_full", kwargs={"pipeline_id": self.pipeline.id}))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(wrapped_mask.call_count, 0)

    @patch("aist.utils.secrets.mask_sensitive_text", wraps=mask_sensitive_text)
    def test_pipeline_logs_download_filters_once(self, wrapped_mask):
        log_path = get_pipeline_log_path(self.pipeline.id)
        log_path.write_text("token=plain-token\n", encoding="utf-8")

        resp = self.client.get(reverse("aist_api:pipeline_logs_download", kwargs={"pipeline_id": self.pipeline.id}))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(wrapped_mask.call_count, 0)

    def test_logging_transport_masks_secrets_before_write(self):
        get_pipeline_log_path(self.pipeline.id).write_text("", encoding="utf-8")
        with scoped_pipeline_logging(self.pipeline.id) as logger:
            logger.info("clone https://oauth2:glpat-abcdef12345678@gitlab.example.com/group/repo.git")

        content = get_pipeline_log_path(self.pipeline.id).read_text(encoding="utf-8")
        self.assertNotIn("glpat-abcdef12345678", content)
        self.assertIn(f"https://oauth2:{MASKED_VALUE}@", content)


class ActionRunMaskingTests(AISTApiBase):
    def test_update_action_run_masks_error_payload(self):
        pipeline = AISTPipeline.objects.create(
            id="pipe-mask-action",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.EXECUTING,
        )

        record_action_run(pipeline.id, ActionRun(
            base_key="k1",
            action_type="WRITE_LOG",
            trigger_status=AISTStatus.FINISHED,
            source=ActionRunSource.ONE_OFF,
            status=ActionRunStatus.FAILED,
            error="failed with PRIVATE-TOKEN: glpat-abcdef12345678",
        ))

        pipeline.refresh_from_db()
        runs = (pipeline.launch_data or {}).get("action_runs") or []
        self.assertEqual(len(runs), 1)
        error = runs[0].get("error", "")
        self.assertNotIn("glpat-abcdef12345678", error)
        self.assertIn(f"PRIVATE-TOKEN: {MASKED_VALUE}", error)


class AistViewsMaskingMiddlewareTests(AISTApiBase):
    def test_masks_json_responses_for_aist_views(self):
        factory = RequestFactory()
        request = factory.get("/aist-admin/aist/projects/gitlab/list/")
        middleware = AistResponseMaskingMiddleware(
            lambda _request: JsonResponse({"token": "plain-token", "ok": True}),
        )

        response = middleware(request)
        payload = json.loads(response.content.decode("utf-8"))

        self.assertEqual(payload.get("token"), MASKED_VALUE)
        self.assertTrue(payload.get("ok"))

    def test_does_not_modify_non_aist_paths(self):
        factory = RequestFactory()
        request = factory.get("/health/")
        middleware = AistResponseMaskingMiddleware(
            lambda _request: JsonResponse({"token": "plain-token", "ok": True}),
        )

        response = middleware(request)
        payload = json.loads(response.content.decode("utf-8"))

        self.assertEqual(payload.get("token"), "plain-token")

    @patch("aist.views.integrations.fetch_gitlab_projects")
    def test_masks_real_aist_view_json_response(self, mock_task):
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        client = Client()
        client.force_login(self.user)
        org = Organization.objects.create(name="Masking Org")
        OrgIntegration.objects.create(
            organization=org,
            integration_type=OrgIntegrationType.GITLAB,
            name="Masking GitLab",
            config={"base_url": "https://gitlab.example.com"},
            secret=TEST_GITLAB_PAT,
            is_active=True,
        )
        mock_task.delay.return_value.get.return_value = {
            "ok": False,
            "error": f"auth failed for https://oauth2:{TEST_GITLAB_PAT}@gitlab.example.com",
        }

        response = client.post(
            reverse("aist:gitlab_projects_list"),
            data={"organization_id": org.id},
        )

        self.assertEqual(response.status_code, 400)
        payload = json.loads(response.content.decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertNotIn(TEST_GITLAB_PAT, payload["error"])
        self.assertIn(MASKED_VALUE, payload["error"])


class PipelineLogsMaskingViewsTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        self.client = Client()
        self.client.force_login(self.user)
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-mask-views",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )

    def test_pipeline_logs_full_view_masks_secrets(self):
        get_pipeline_log_path(self.pipeline.id).write_text("", encoding="utf-8")
        with scoped_pipeline_logging(self.pipeline.id) as logger:
            logger.info("PRIVATE-TOKEN: secret-value")

        resp = self.client.get(reverse("aist:pipeline_logs_full", kwargs={"pipeline_id": self.pipeline.id}))

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertNotIn("secret-value", body)
        self.assertIn(f"PRIVATE-TOKEN: {MASKED_VALUE}", body)

    @patch("aist.utils.secrets.mask_sensitive_text", wraps=mask_sensitive_text)
    def test_pipeline_logs_full_view_filters_once(self, wrapped_mask):
        log_path = get_pipeline_log_path(self.pipeline.id)
        log_path.write_text("token=plain-token\n", encoding="utf-8")

        resp = self.client.get(reverse("aist:pipeline_logs_full", kwargs={"pipeline_id": self.pipeline.id}))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(wrapped_mask.call_count, 0)


class DastTokenAccountingMaskingTests(AISTApiBase):

    """
    DAST token *accounting* is model-usage arithmetic, not a credential.

    Django's heuristic masks any key containing "token", which would render the pipeline card's
    spend panel as a row of asterisks. These counters are allowlisted; anything that really is a
    credential must keep being masked, including inside the same payload.
    """

    def test_agent_token_counters_survive_the_response_masking(self):
        payload = {
            "dast_run": {
                "total_tokens": 93556484,
                "model_calls": 1117,
                "token_accounting_consistent": True,
                "economy": {"tokens_per_check": 498969, "total_tokens": 104284586},
                "tokens": {
                    "input_tokens": 2234,
                    "output_tokens": 951808,
                    "thinking_tokens": 331554,
                    "cache_creation_tokens": 2578204,
                    "cache_read_tokens": 90024238,
                },
                "token_by_phase": [
                    {"key": "6", "name": "depth: floor, explore, discovery", "total_tokens": 56824360},
                ],
                "token_by_agent_type": [
                    {"key": "dast-check-runner", "agents": 14, "total_tokens": 48659086},
                ],
                "token_by_job": [
                    {
                        "key": "job-check-authn",
                        "checks": ["authn"],
                        "accepted": {"output_tokens": 200, "total_tokens": 5512},
                        "discarded": {"output_tokens": 300, "total_tokens": 4510},
                    },
                ],
            },
        }

        masked = mask_sensitive_data(payload)

        self.assertEqual(masked, payload)

    def test_an_unreported_breakdown_stays_null_instead_of_becoming_the_mask_string(self):
        """The case each allowlist entry exists for: a scalar None must not turn into text."""
        payload = {
            "total_tokens": None,
            "model_calls": None,
            "token_by_phase": None,
            "token_by_agent_type": None,
            "token_by_job": None,
            "token_accounting_consistent": None,
            "tokens": {"input_tokens": None, "output_tokens": None},
        }

        self.assertEqual(mask_sensitive_data(payload), payload)

    def test_a_container_is_recursed_into_whatever_its_key_is_called(self):
        """
        Why "tokens" is deliberately not allowlisted.

        The container branch ignores the key name, so a dict or list never needs an entry — and
        leaving it out keeps the allowlist from covering a key that elsewhere carries a list of
        API token records (aist/api/tokens.py).
        """
        masked = mask_sensitive_data({"tokens": {"output_tokens": 951808, "api_token": "glpat-abcdefgh12345678"}})

        self.assertEqual(masked["tokens"]["output_tokens"], 951808)
        self.assertEqual(masked["tokens"]["api_token"], MASKED_VALUE)

    def test_a_real_credential_beside_the_counters_is_still_masked(self):
        masked = mask_sensitive_data({
            "total_tokens": 93556484,
            "api_token": "glpat-abcdefgh12345678",
            "vpn_password": "hunter2",
        })

        self.assertEqual(masked["total_tokens"], 93556484)
        self.assertEqual(masked["api_token"], MASKED_VALUE)
        self.assertEqual(masked["vpn_password"], MASKED_VALUE)


# Real scanner tag names from production whose *names* trip Django's API|TOKEN|KEY|SECRET|PASS|SIGNATURE
# heuristic ("SSLVerificationBypass" through the "Pass" in "Bypass").
SECRET_LOOKING_TAG_NAMES = (
    "HardcodedNonCryptoSecret",
    "HardcodedSecret",
    "NoHardcodedPasswords",
    "SSLVerificationBypass",
    "TooSmallKeySize",
)


class DataKeyedCountsMaskingTests(AISTApiBase):

    """Keys of "counts" are tag names (data), so they are not judged by the key-name heuristic."""

    def test_tag_names_really_trip_the_sensitive_key_heuristic(self):
        for name in (*SECRET_LOOKING_TAG_NAMES, *(n.lower() for n in SECRET_LOOKING_TAG_NAMES)):
            with self.subTest(tag=name):
                self.assertEqual(mask_sensitive_data({name: 42})[name], MASKED_VALUE)

    def test_production_tag_counts_reproduction(self):
        payload = {"tags": ["NoHardcodedPasswords", "XSS", "TooSmallKeySize"],
                   "counts": {"NoHardcodedPasswords": 42, "XSS": 7, "TooSmallKeySize": 3}}

        self.assertEqual(mask_sensitive_data(payload), payload)

    def test_anything_but_an_integer_count_inside_counts_is_masked_as_before(self):
        masked = mask_sensitive_data({
            "counts": {
                "note": "clone with glpat-abcdefgh12345678",
                "nested": {"api_token": "x"},
                "vpn_password": "hunter2",
                "client_key": "-----BEGIN PRIVATE KEY-----",
                "HardcodedSecret": "not-a-count",
                "api_token": None,
            },
        })["counts"]

        self.assertNotIn("glpat-abcdefgh12345678", masked["note"])
        self.assertEqual(masked["nested"]["api_token"], MASKED_VALUE)
        self.assertEqual(masked["vpn_password"], MASKED_VALUE)
        self.assertEqual(masked["client_key"], MASKED_VALUE)
        self.assertEqual(masked["HardcodedSecret"], MASKED_VALUE)
        self.assertEqual(masked["api_token"], MASKED_VALUE)

    def test_other_payloads_are_masked_exactly_as_before(self):
        """The exemption is limited to the "counts" mapping; nothing else changes."""
        self.assertEqual(mask_sensitive_data({"stats": {"NoHardcodedPasswords": 42}})["stats"]["NoHardcodedPasswords"], MASKED_VALUE)
        self.assertEqual(mask_sensitive_data({"NoHardcodedPasswords": 42})["NoHardcodedPasswords"], MASKED_VALUE)
        self.assertEqual(mask_sensitive_data({"tokens": {"api_token": "glpat-abcdefgh12345678"}})["tokens"]["api_token"], MASKED_VALUE)
        self.assertEqual(mask_sensitive_data({"counts": 5}), {"counts": 5})


class FindingTagFilterCountsMaskingTests(AISTApiBase):

    """The findings tag filter shows per-tag counts as numbers for secret-looking tag names."""

    def setUp(self):
        super().setUp()
        engagement = Engagement.objects.create(
            name="Engage", target_start=timezone.now(), target_end=timezone.now(), product=self.product,
        )
        test = Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=Test_Type.objects.create(name="Semgrep"),
        )
        # Tag i gets i+1 findings so every count is distinct; "XSS" is a harmless control.
        self.expected_counts = {name: index + 1 for index, name in enumerate(SECRET_LOOKING_TAG_NAMES)}
        self.expected_counts["XSS"] = 2
        for name, count in self.expected_counts.items():
            for n in range(count):
                finding = Finding.objects.create(
                    test=test, title=f"{name} #{n}", severity="High", date=timezone.now(), reporter=self.user,
                )
                finding.tags = name
                finding.save()

    def test_tag_filter_counts_arrive_as_numbers(self):
        resp = self.client.get(reverse("aist_api:finding_tags"), data={"project_id": self.project.id})

        self.assertEqual(resp.status_code, 200)
        # Parse the bytes the browser receives, after the response-masking layer ran.
        payload = json.loads(resp.content)
        # Tag storage may normalise case (tagulous force_lowercase); the heuristic is case-insensitive.
        expected = {name.lower(): count for name, count in self.expected_counts.items()}
        self.assertEqual({name.lower(): count for name, count in payload["counts"].items()}, expected)
        self.assertNotIn(MASKED_VALUE, resp.content.decode("utf-8"))
