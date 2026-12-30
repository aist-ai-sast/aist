from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

from django.test import SimpleTestCase
from dojo.models import Finding, Test

from aist.integrations.dast_report import (
    REPORTED_FIELD_VIOLATIONS,
    DastReportValidationError,
    ValidatedDastReport,
    validate_dast_report_bytes,
)
from aist.parser_overrides import DAST_SCAN_TYPE, DastReportParser

SHA = "a" * 40


def _report(**overrides) -> dict:
    report = {
        "name": "DAST",
        "type": DAST_SCAN_TYPE,
        "version": "backend@aaaaaaaaaaaa",
        "findings": [],
        "dast_run_metadata": {
            "run_id": "run-123",
            "target": "cloud-backend",
            "stand": "qa-1",
            "source_commits": {"backend": SHA},
            "delivery_quality": "complete",
            "audit_state": "complete",
            "findings_complete": True,
        },
    }
    report.update(overrides)
    return report


def _bytes(payload: object) -> bytes:
    return json.dumps(payload).encode()


def _validate(report: dict | None = None, **overrides):
    options = {
        "target_id": "cloud-backend",
        "allowed_repository_keys": frozenset({"backend", "frontend"}),
    }
    options.update(overrides)
    return validate_dast_report_bytes(_bytes(report or _report()), **options)


class DastReportValidationTests(SimpleTestCase):

    def test_flat_report_preserves_parser_metadata_when_opened_as_a_section(self):
        payload = _report(
            description="Authenticated application scan",
            dynamic_tool=True,
            static_tool=False,
            soc=True,
            findings=[{"title": "API", "severity": "High", "description": "API finding"}],
        )
        report = _validate(payload)
        envelopes = list(report.open_sections())
        self.assertEqual(len(envelopes), 1)
        self.assertEqual(json.load(envelopes[0]), payload)
        parsed = DastReportParser().get_tests(DAST_SCAN_TYPE, report.open_section(None))[0]
        self.assertEqual(parsed.description, payload["description"])
        self.assertTrue(parsed.dynamic_tool)
        self.assertFalse(parsed.static_tool)
        self.assertEqual([finding.title for finding in parsed.findings], ["API"])

    def test_a_step_no_column_stores_is_refused_with_its_place_named(self):
        payload = _report(findings=[{
            "title": "API", "severity": "High", "description": "d",
            "steps_to_reproduce": [{"action": "Send it.", "request": "curl \x00"}],
        }])

        with self.assertRaisesRegex(DastReportValidationError, r"finding 1 .*steps\.0\.request.*NUL"):
            _validate(payload)

    def test_sections_are_validated_counted_and_opened_individually(self):
        payload = _report()
        del payload["findings"]
        payload["results"] = [
            {"repository": "backend", "version": "backend-v1", "findings": [{"title": "API"}]},
            {"repository": "frontend", "version": "frontend-v2", "findings": [{"title": "UI"}]},
        ]
        report = _validate(payload)
        self.assertEqual(report.findings_count, 2)
        self.assertEqual([section.repository for section in report.sections], ["backend", "frontend"])
        envelope = json.load(report.open_section("frontend"))
        self.assertEqual(envelope, {
            "name": "DAST", "type": DAST_SCAN_TYPE, "version": "frontend-v2", "findings": [{"title": "UI"}],
        })
        self.assertEqual(_validate().sections[0].repository, None)

    def test_malformed_or_ambiguous_sections_are_rejected(self):
        for sections in (None, [], {}, [42], [{"repository": " "}],
                         [{"repository": "backend", "findings": {}}],
                         [{"repository": "backend", "findings": []}] * 2):
            with self.subTest(sections=sections):
                payload = _report(results=sections)
                del payload["findings"]
                with self.assertRaises(DastReportValidationError):
                    _validate(payload)
        with self.assertRaises(DastReportValidationError):
            _validate(_report(results=[{"repository": "backend", "findings": []}]))

    def test_unstorable_finding_in_second_section_names_its_repository(self):
        payload = _report(results=[
            {"repository": "backend", "findings": []},
            {"repository": "frontend", "findings": [{"title": "UI", "component_version": "x" * 1000}]},
        ])
        del payload["findings"]
        with self.assertRaisesRegex(DastReportValidationError, "frontend.*finding 1.*component_version"):
            _validate(payload)

    def test_valid_report_returns_frozen_boundary_object(self):
        result = _validate()

        self.assertIsInstance(result, ValidatedDastReport)
        self.assertEqual(result.findings_count, 0)
        self.assertEqual(result.source_commit_for("backend"), SHA)
        self.assertEqual(json.loads(result.open_report().read()), _report())
        with self.assertRaises(FrozenInstanceError):
            result.run_id = "changed"

    def test_only_import_and_tenant_binding_invariants_reject_a_report(self):
        cases = (
            ({"type": "Generic Findings Import"}, {}, "scan type"),
            ({"findings": {}}, {}, "findings does not match the report schema"),
            ({"dast_run_metadata": {"run_id": "", "target": "cloud-backend", "source_commits": {}}}, {}, "non-empty"),
            ({}, {"expected_run_id": "another-run"}, "provider run being finalized"),
            ({}, {"target_id": "another-target"}, "selected binding is for target"),
            (
                {"dast_run_metadata": {
                    "run_id": "run-123",
                    "target": "cloud-backend",
                    "source_commits": {"unadvertised": SHA},
                }},
                {},
                "'unadvertised', a repository the selected DAST target does not advertise",
            ),
        )
        for report_overrides, call_overrides, message in cases:
            with self.subTest(message=message):
                report = _report(**report_overrides)
                with self.assertRaisesRegex(DastReportValidationError, message):
                    _validate(report, **call_overrides)

    def test_source_commit_value_is_not_a_tenant_boundary_check(self):
        report = _report()
        report["dast_run_metadata"]["source_commits"] = {"backend": "not-a-commit"}

        result = _validate(report)

        self.assertEqual(result.source_commit_for("backend"), "not-a-commit")

    def test_source_commit_keys_are_a_subset_not_a_required_complete_set(self):
        report = _report()
        report["dast_run_metadata"]["source_commits"] = {}

        result = _validate(report)

        self.assertEqual(result.source_commits, ())

    def test_perimeter_binding_accepts_only_an_empty_source_map(self):
        report = _report()
        report["dast_run_metadata"].update({"target": "perimeter", "source_commits": {}})

        result = _validate(report, target_id="perimeter", allowed_repository_keys=frozenset())

        self.assertEqual(result.source_commits, ())

    def test_file_size_duplicate_keys_and_non_json_are_rejected(self):
        with self.assertRaisesRegex(DastReportValidationError, "size limit"):
            validate_dast_report_bytes(
                _bytes(_report()),
                target_id="cloud-backend",
                allowed_repository_keys=frozenset({"backend"}),
                maximum_report_bytes=8,
            )
        with self.assertRaisesRegex(DastReportValidationError, "Duplicate JSON field"):
            validate_dast_report_bytes(
                b'{"type":"DAST Autonomous Scan","type":"DAST Autonomous Scan"}',
                target_id="cloud-backend",
                allowed_repository_keys=frozenset(),
            )
        with self.assertRaisesRegex(DastReportValidationError, "UTF-8 JSON"):
            validate_dast_report_bytes(
                b"PK\x03\x04not-json",
                target_id="cloud-backend",
                allowed_repository_keys=frozenset(),
            )

    def test_envelope_extensions_and_finding_contents_are_left_to_the_importer(self):
        report = _report(
            report_path="provider-report.json",
            findings=[{"title": "the importer will report missing required fields"}],
        )

        result = _validate(report)

        self.assertEqual(result.findings_count, 1)
        self.assertEqual(json.loads(result.canonical_json)["report_path"], "provider-report.json")


COMPONENT_VERSION_LIMIT = Finding._meta.get_field("component_version").max_length
TITLE_LIMIT = Finding._meta.get_field("title").max_length


def _finding(**overrides) -> dict:
    finding = {
        "title": "Stale identity representation is restored on login",
        "severity": "High",
        "description": "A login replaces the stored representation wholesale.",
        "unique_id_from_tool": "IDP-restore-1",
    }
    finding.update(overrides)
    return finding


class DastReportStorabilityTests(SimpleTestCase):

    """
    A value longer than its column used to surface as a database error halfway through
    writing the findings: the operator saw a traceback, the pipeline was already running,
    and none of the report was imported. The report is refused up front instead, with the
    field named, so one upload tells the provider everything it has to shorten.
    """

    def test_an_over_long_value_is_refused_with_the_field_and_both_lengths(self):
        annotation = "x" * (COMPONENT_VERSION_LIMIT + 18)

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(_report(findings=[_finding(component_version=annotation)]))

        message = str(refused.exception)
        self.assertIn("component_version", message)
        self.assertIn(f"{COMPONENT_VERSION_LIMIT + 18} characters", message)
        self.assertIn(f"at most {COMPONENT_VERSION_LIMIT} are stored", message)
        self.assertIn("IDP-restore-1", message)
        self.assertIn("finding 1", message)

    def test_a_value_that_exactly_fills_its_column_is_accepted(self):
        report = _report(findings=[_finding(component_version="v" * COMPONENT_VERSION_LIMIT)])

        self.assertEqual(_validate(report).findings_count, 1)

    def test_values_that_are_not_column_bound_strings_are_not_length_checked(self):
        # ``description`` is a TEXT column and ``tags`` is not a stored string at all, so
        # neither may be measured against a column width.
        report = _report(findings=[_finding(
            description="d" * (TITLE_LIMIT * 4),
            tags=["dast", "sso"],
            cvssv3_score=7.5,
        )])

        self.assertEqual(_validate(report).findings_count, 1)

    def test_every_offending_field_in_the_report_is_named_at_once(self):
        report = _report(findings=[
            _finding(component_version="c" * (COMPONENT_VERSION_LIMIT + 1)),
            _finding(title="t" * (TITLE_LIMIT + 1), unique_id_from_tool="IDP-restore-2"),
        ])

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(report)

        message = str(refused.exception)
        self.assertIn("finding 1", message)
        self.assertIn("component_version", message)
        self.assertIn("finding 2", message)
        self.assertIn("'title'", message)

    def test_the_report_version_is_measured_against_the_test_column_that_stores_it(self):
        # The envelope's version lands on the imported Test, not on a finding, and that column
        # is narrower than most finding columns.
        version_limit = Test._meta.get_field("version").max_length

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(_report(version="v" * (version_limit + 1), findings=[_finding()]))

        self.assertIn("the report's 'version'", str(refused.exception))
        self.assertIn(f"at most {version_limit} are stored", str(refused.exception))

    def test_a_nul_character_is_refused_in_an_unbounded_column_too(self):
        # PostgreSQL stores no NUL in a text column of any width, so a description carrying
        # one aborts the import exactly like an over-long varchar.
        report = _report(findings=[_finding(description="before\x00after")])

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(report)

        self.assertIn("'description' contains a NUL character", str(refused.exception))

    def test_the_quoted_finding_label_cannot_forge_lines_in_the_message(self):
        report = _report(findings=[_finding(
            unique_id_from_tool="IDP\n  finding 9: forged",
            component_version="c" * (COMPONENT_VERSION_LIMIT + 1),
        )])

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(report)

        message = str(refused.exception)
        self.assertNotIn("\n", message)
        self.assertIn("IDP   finding 9: forged", message)

    def test_a_report_that_violates_every_finding_reports_a_bounded_list(self):
        offenders = REPORTED_FIELD_VIOLATIONS + 3
        report = _report(findings=[
            _finding(
                unique_id_from_tool=f"IDP-restore-{position}",
                component_version="c" * (COMPONENT_VERSION_LIMIT + 1),
            )
            for position in range(offenders)
        ])

        with self.assertRaises(DastReportValidationError) as refused:
            _validate(report)

        message = str(refused.exception)
        self.assertIn(f"finding {REPORTED_FIELD_VIOLATIONS}", message)
        self.assertNotIn(f"finding {REPORTED_FIELD_VIOLATIONS + 1}", message)
        self.assertIn("and 3 more", message)


class DastRunMetadataBestEffortTests(SimpleTestCase):

    def test_empty_stand_is_absence_without_a_selection_special_case(self):
        report = _report()
        report["dast_run_metadata"]["stand"] = ""

        result = _validate(report)

        self.assertIsNone(result.run_metadata.stand_id)

    def test_malformed_description_becomes_null_without_rejecting_findings(self):
        report = _report()
        report["dast_run_metadata"].update({
            "tier": 7,
            "product_family": "",
            "run_type": [],
            "target_host": "\n",
            "scan_started": "not-a-date",
            "coverage": {"analysed": -1, "reachable": 4},
            "token_usage": {"total": {"output": "unknown", "calls": 3}},
            "delivery_quality": "future-quality",
            "audit_state": {},
            "findings_complete": "yes",
            "operator_actions": "unknown",
            "excluded_findings": "unknown",
            "provider_extension": {"kept": True},
        })

        metadata = _validate(report).run_metadata

        self.assertIsNone(metadata.tier)
        self.assertIsNone(metadata.product_family)
        self.assertIsNone(metadata.run_type)
        self.assertIsNone(metadata.target_host)
        self.assertIsNone(metadata.scan_started)
        self.assertIsNone(metadata.coverage.analysed)
        self.assertEqual(metadata.coverage.reachable, 4)
        self.assertIsNone(metadata.token_usage.total.output_tokens)
        self.assertEqual(metadata.token_usage.total.calls, 3)
        self.assertIsNone(metadata.delivery_quality)
        self.assertIsNone(metadata.audit_state)
        self.assertIsNone(metadata.findings_complete)
        self.assertIsNone(metadata.operator_actions)
        self.assertIsNone(metadata.excluded_findings)

    def test_valid_coverage_and_token_usage_are_still_parsed_for_ui_storage(self):
        report = _report()
        report["dast_run_metadata"].update({
            "coverage": {
                "unit": "endpoint",
                "analysed": 8,
                "analysed_names": ["synthetic.example/api"],
            },
            "token_usage": {
                "total": {"input": 5, "output": 7, "calls": 2},
                "by_phase": {"verify": {"input": 5, "output": 7, "calls": 2}},
                "economy": {
                    "tokens_per_check": 498969,
                    "tokens": 104284586,
                    "checks": 209,
                    "commands": 5629,
                    "waits": 55,
                    "artifact_reads": 995,
                    "contract_reads": 0,
                },
            },
        })

        metadata = _validate(report).run_metadata

        self.assertEqual(metadata.coverage.analysed, 8)
        self.assertEqual(metadata.coverage.analysed_names, ("synthetic.example/api",))
        self.assertEqual(metadata.token_usage.total.output_tokens, 7)
        self.assertTrue(metadata.token_usage.accounting_consistent)
        self.assertEqual(metadata.token_usage.economy.tokens_per_check, 498969)

    def test_an_absent_or_empty_per_job_breakdown_is_null(self):
        for by_job in ({}, None):
            with self.subTest(by_job=by_job):
                usage = {"total": {"input": 5, "output": 7, "calls": 2}}
                if by_job is not None:
                    usage["by_job"] = by_job
                report = _report()
                report["dast_run_metadata"]["token_usage"] = usage

                token_usage = _validate(report).run_metadata.token_usage

                self.assertIsNone(token_usage.by_job)
                self.assertEqual(token_usage.total.output_tokens, 7)

    def test_a_job_interrupted_mid_attempt_keeps_the_spend_dast_charged_to_its_running_attempt(self):
        report = _report()
        report["dast_run_metadata"]["token_usage"] = {
            "total": {"input": 9, "output": 60, "cache_read": 900, "calls": 5},
            "by_job": {
                "job-upload": {
                    "purpose": "check", "phase": "6", "status": "running", "attempts": 2,
                    "accepted_attempt": 0, "discarded_attempts": 1,
                    "accepted": {},
                    "discarded": {"input": 4, "output": 20, "cache_read": 300, "calls": 2},
                    "running": {"input": 5, "output": 40, "cache_read": 600, "calls": 3},
                },
            },
        }

        (job,) = _validate(report).run_metadata.token_usage.by_job

        self.assertEqual(job.running.output_tokens, 40)
        self.assertEqual(job.running.cache_read_tokens, 600)
        self.assertEqual(job.as_wire()["running"]["calls"], 3)
        self.assertEqual(job.discarded.output_tokens, 20)

    def test_check_provenance_exclusion_survives_without_an_untrusted_identity(self):
        report = _report()
        report["dast_run_metadata"].update({
            "excluded_findings": [{"validation_codes": ["CHECK_PROVENANCE_INVALID"]}],
            "excluded_findings_total": 1,
            "excluded_findings_truncated": False,
        })

        metadata = _validate(report).run_metadata

        self.assertEqual(metadata.excluded_findings[0].validation_codes, ("CHECK_PROVENANCE_INVALID",))
        self.assertIsNone(metadata.excluded_findings[0].finding_ref)
        self.assertIsNone(metadata.excluded_findings[0].check_id)

    def test_descriptive_columns_are_read_independently_and_empty_values_are_null(self):
        report = _report()
        report["dast_run_metadata"].update({
            "coverage": {"analysed_names": []},
            "operator_actions": [],
            "operator_actions_persisted": True,
            "operator_actions_total": 3,
            "operator_actions_truncated": "unknown",
            "excluded_findings": [],
            "excluded_findings_total": 0,
            "excluded_findings_truncated": False,
        })

        metadata = _validate(report).run_metadata

        self.assertIsNone(metadata.coverage.analysed_names)
        self.assertIsNone(metadata.operator_actions)
        self.assertTrue(metadata.operator_actions_persisted)
        self.assertEqual(metadata.operator_actions_total, 3)
        self.assertIsNone(metadata.operator_actions_truncated)
        self.assertIsNone(metadata.excluded_findings)
        self.assertEqual(metadata.excluded_findings_total, 0)
        self.assertFalse(metadata.excluded_findings_truncated)
