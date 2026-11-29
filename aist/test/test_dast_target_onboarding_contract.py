from dataclasses import asdict

from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError

from aist.integrations.dast_queue_contract import validate_relative_href
from aist.integrations.dast_target_onboarding_contract import TargetOnboardingContractError, normalise_document


def document():
    return {
        "contract_version": 1, "descriptor_digest": "sha256:example", "title": "Add target",
        "required_renderers": ["form"], "blocks": [], "data": {},
        "actions": [{
            "id": "create", "label": "Investigate", "method": "POST", "href": "onboarding/tasks",
            "form_schema": {"type": "object", "properties": {"auto_register": {"type": "boolean", "default": True}}},
            "ui_schema": {},
        }],
    }


class TargetOnboardingContractTests(SimpleTestCase):
    def test_provider_added_fields_and_unknown_display_blocks_survive(self):
        payload = document()
        payload["actions"][0]["form_schema"]["properties"]["region"] = {"type": "string", "title": "Region"}
        payload["blocks"] = [{"id": "new", "kind": "future-renderer", "title": "Evidence", "data_key": "evidence"}]
        payload["data"] = {"evidence": "Must remain readable"}
        normalized = asdict(normalise_document(payload))
        self.assertIn("region", normalized["actions"][0]["form_schema"]["properties"])
        self.assertEqual(normalized["blocks"][0]["kind"], "future-renderer")
        self.assertEqual(normalized["data"], payload["data"])

    def test_actions_cannot_escape_the_current_task_or_gateway(self):
        invalid = (
            "https://elsewhere.test", "/onboarding/tasks/a", "onboarding/tasks/b/messages",
            "onboarding/tasks/a/../b", "onboarding/tasks/a/%2e%2e/b", "runs/a/queue",
            "onboarding/tasks/a\\..\\b", "onboarding/tasks/a/messages?token=value",
        )
        for href in invalid:
            with self.subTest(href=href):
                payload = document()
                payload["actions"][0]["href"] = href
                with self.assertRaises(TargetOnboardingContractError):
                    normalise_document(payload, task_id="a")
        payload = document()
        payload["actions"][0]["href"] = "onboarding/tasks/a/messages"
        self.assertEqual(normalise_document(payload, task_id="a").actions[0].href, payload["actions"][0]["href"])
        with self.assertRaises(TargetOnboardingContractError):
            normalise_document(payload)

    def test_remote_schema_references_cannot_make_aist_fetch_another_resource(self):
        for schema in ({"$ref": "https://internal.test/schema"}, {"$id": "https://elsewhere.test", "type": "object"}):
            payload = document()
            payload["actions"][0]["form_schema"] = schema
            with self.assertRaises(TargetOnboardingContractError):
                normalise_document(payload)

    def test_queue_addresses_still_reject_onboarding_routes(self):
        with self.assertRaises(ValidationError):
            validate_relative_href("onboarding/tasks/a/messages")
        with self.assertRaises(ValidationError):
            validate_relative_href("runs")

    def test_custom_code_directives_are_refused_and_unknown_widgets_require_a_renderer(self):
        payload = document()
        payload["actions"][0]["ui_schema"] = {"prompt": {"ui:field": "custom-provider-code"}}
        with self.assertRaises(TargetOnboardingContractError):
            normalise_document(payload)
        payload["actions"][0]["ui_schema"] = {"prompt": {"ui:widget": "remote-browser"}}
        self.assertIn("widget:remote-browser", normalise_document(payload).required_renderers)
