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

    def test_where_dast_places_blocks_and_actions_survives(self):
        payload = document()
        payload["blocks"] = [{"id": "facts", "kind": "facts", "title": "", "data_key": "facts", "tab": "Overview",
                              "count": 3}]
        payload["actions"][0]["prominent"] = True
        normalized = normalise_document(payload)
        self.assertEqual((normalized.blocks[0].tab, normalized.blocks[0].count), ("Overview", 3))
        self.assertTrue(normalized.actions[0].prominent)
        # Documents stored before these fields existed still open.
        older = normalise_document(document())
        self.assertFalse(older.actions[0].prominent)

    def test_columns_keep_the_order_dast_sent_them_in(self):
        payload = document()
        payload["blocks"] = [{"id": "checks", "kind": "checks", "title": "", "data_key": "checks",
                              "columns": [{"key": "purpose", "label": "What is checked and why"},
                                          {"key": "id", "label": "Check"}]}]
        stored = asdict(normalise_document(payload))
        self.assertEqual([column["key"] for column in stored["blocks"][0]["columns"]], ["purpose", "id"])
        # An earlier DAST names them in an object.
        payload["blocks"][0]["columns"] = {"purpose": "What is checked and why", "id": "Check"}
        self.assertEqual(asdict(normalise_document(payload)), stored)

    def test_a_required_block_without_its_data_is_refused(self):
        payload = document()
        payload["blocks"] = [{"id": "limitations", "kind": "points", "title": "", "data_key": "limitations", "required": True}]
        with self.assertRaises(TargetOnboardingContractError):
            normalise_document(payload)
        payload["data"] = {"limitations": []}
        self.assertEqual(normalise_document(payload).blocks[0].id, "limitations")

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
