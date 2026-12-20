"""Reading the DAST run metadata: derivations, mixed-type lists, and tenant scoping."""

from __future__ import annotations

from datetime import UTC, datetime

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Type_Member, Role
from rest_framework.test import APIClient

from aist.integrations.dast_report import (
    DastCoverage,
    DastRunEconomy,
    DastTokenBucket,
    DastTokenJob,
    DastTokenUsage,
    ValidatedDastReport,
    ValidatedDastRunMetadata,
)
from aist.models import (
    AISTApiToken,
    AISTPipeline,
    AISTStatus,
    ApiTokenScope,
    DastRunMetadata,
    Organization,
    PipelineExecutionType,
)
from aist.services.dast_run_metadata import dast_run_detail, dast_run_summary, reported_dast_run_preview
from aist.test.test_api import AISTApiBase

# A run past its plan, in the proportions an agent run reports; every name is invented.
COVERAGE = DastCoverage(
    unit="endpoint",
    discovered=784,
    reachable=176,
    analysed=38,
    planned=10,
    analysed_names=("shop-stage-example", "auth-stage-example", "billing-prod-example"),
    beyond_plan_names=("billing-prod-example",),
)
TOTAL = DastTokenBucket(
    input_tokens=2234,
    output_tokens=951808,
    thinking_tokens=331554,
    cache_creation_tokens=2578204,
    cache_read_tokens=90024238,
    calls=1117,
)
BY_PHASE = (
    DastTokenBucket(
        key="6",
        name="depth: floor, explore, discovery",
        input_tokens=1320,
        output_tokens=584186,
        thinking_tokens=199539,
        cache_creation_tokens=1647095,
        cache_read_tokens=54591759,
        calls=660,
    ),
    DastTokenBucket(
        key="4",
        input_tokens=28,
        output_tokens=6819,
        thinking_tokens=2564,
        cache_creation_tokens=40321,
        cache_read_tokens=2186768,
        calls=14,
    ),
)
BY_AGENT = (
    DastTokenBucket(
        key="dast-check-runner",
        agents=14,
        input_tokens=1450,
        output_tokens=549193,
        thinking_tokens=194712,
        cache_creation_tokens=1626800,
        cache_read_tokens=46481643,
        calls=725,
    ),
    DastTokenBucket(
        key="orchestrator",
        agents=8,
        input_tokens=216,
        output_tokens=109099,
        thinking_tokens=23438,
        cache_creation_tokens=236421,
        cache_read_tokens=22374724,
        calls=108,
    ),
)
BY_JOB = (
    DastTokenJob(
        key="job-check-authn",
        purpose="check",
        phase="6",
        status="completed",
        checks=("authn",),
        attempts=2,
        accepted_attempt=2,
        discarded_attempts=1,
        accepted=DastTokenBucket(input_tokens=12, output_tokens=200, cache_creation_tokens=300, cache_read_tokens=5000),
        discarded=DastTokenBucket(input_tokens=10, output_tokens=300, cache_creation_tokens=200, cache_read_tokens=4000),
    ),
    DastTokenJob(key="job-unsettled", attempts=1, accepted_attempt=0, discarded_attempts=1),
    DastTokenJob(
        key="job-interrupted",
        attempts=1,
        accepted_attempt=0,
        discarded_attempts=0,
        running=DastTokenBucket(input_tokens=3, output_tokens=40, cache_creation_tokens=50, cache_read_tokens=700),
    ),
)
GRAND_TOTAL = 2234 + 951808 + 2578204 + 90024238
ECONOMY = DastRunEconomy(
    tokens_per_check=498969,
    tokens=104284586,
    checks=209,
    commands=5629,
    waits=55,
    artifact_reads=995,
    contract_reads=0,
)


def _metadata(**overrides) -> ValidatedDastRunMetadata:
    values = {
        "run_id": "run-0000000000000000000000000000a1",
        "target_id": "perimeter",
        "stand_id": "external-stand-a",
        "product_family": "perimeter",
        "tier": "external",
        "run_type": "deep",
        "target_host": "shop.stage.example",
        "scan_started": datetime(2026, 8, 17, 17, 37, 46, tzinfo=UTC),
        "scan_finished": datetime(2026, 8, 17, 19, 56, 35, tzinfo=UTC),
        "coverage": COVERAGE,
        "token_usage": DastTokenUsage(
            total=TOTAL,
            by_phase=BY_PHASE,
            by_agent_type=BY_AGENT,
            by_job=BY_JOB,
            economy=ECONOMY,
            accounting_consistent=True,
        ),
    }
    values.update(overrides)
    return ValidatedDastRunMetadata(**values)


def _report(metadata: ValidatedDastRunMetadata | None = None) -> ValidatedDastReport:
    metadata = metadata or _metadata()
    return ValidatedDastReport(
        run_id=metadata.run_id,
        target_id=metadata.target_id,
        source_commits=(),
        findings_count=0,
        canonical_json=b"{}",
        sections=(),
        run_metadata=metadata,
    )


class _Carrier:

    """Stands in for a pipeline that carries a row, without needing the database."""

    def __init__(self, metadata: ValidatedDastRunMetadata) -> None:
        self.dast_run_metadata = DastRunMetadata.objects.build_from_report(metadata)


class _Bare:

    """Stands in for a pipeline with no accepted DAST report."""

    @property
    def dast_run_metadata(self):
        raise DastRunMetadata.DoesNotExist


class DastRunMetadataDerivationTests(AISTApiBase):

    """Everything the panel shows that is not a raw column."""

    def test_the_display_numbers_come_out_of_the_reported_counters(self):
        detail = dast_run_detail(_Carrier(_metadata()))

        # thinking is already counted inside output, so the headline must not add it again.
        self.assertEqual(detail["total_tokens"], GRAND_TOTAL)
        self.assertNotEqual(detail["total_tokens"], GRAND_TOTAL + TOTAL.thinking_tokens)
        self.assertEqual(detail["duration_seconds"], 8329)
        self.assertEqual(detail["beyond_plan"], 1)
        self.assertEqual(detail["agents"], 22)
        self.assertEqual(detail["tokens"]["thinking_tokens"], 331554)

    def test_each_bucket_carries_the_total_its_segment_is_sized_by(self):
        detail = dast_run_detail(_Carrier(_metadata()))

        phases = {bucket["key"]: bucket["total_tokens"] for bucket in detail["token_by_phase"]}
        self.assertEqual(phases["6"], 1320 + 584186 + 1647095 + 54591759)
        self.assertEqual(phases["4"], 28 + 6819 + 40321 + 2186768)

    def test_each_job_attempt_bucket_carries_its_total_too(self):
        jobs = {job["key"]: job for job in dast_run_detail(_Carrier(_metadata()))["token_by_job"]}

        self.assertEqual(jobs["job-check-authn"]["accepted"]["total_tokens"], 12 + 200 + 300 + 5000)
        self.assertEqual(jobs["job-check-authn"]["discarded"]["total_tokens"], 10 + 300 + 200 + 4000)
        self.assertEqual(jobs["job-check-authn"]["checks"], ["authn"])
        self.assertEqual(jobs["job-interrupted"]["running"]["total_tokens"], 3 + 40 + 50 + 700)
        # A job that never settled reports no attempt buckets, and none are invented for it.
        self.assertEqual(
            jobs["job-unsettled"],
            {"key": "job-unsettled", "attempts": 1, "accepted_attempt": 0, "discarded_attempts": 1},
        )

    def test_a_total_is_withheld_when_one_of_its_components_went_unreported(self):
        partial = _metadata(
            token_usage=DastTokenUsage(total=DastTokenBucket(input_tokens=10, output_tokens=20), by_phase=None),
        )

        detail = dast_run_detail(_Carrier(partial))

        # A partial sum would read as authoritative while being wrong.
        self.assertIsNone(detail["total_tokens"])
        self.assertEqual(detail["tokens"]["output_tokens"], 20)

    def test_beyond_plan_falls_back_to_the_counts_when_the_names_are_absent(self):
        counts_only = _metadata(
            coverage=DastCoverage(unit="endpoint", analysed=38, planned=10),
        )

        self.assertEqual(dast_run_detail(_Carrier(counts_only))["beyond_plan"], 28)

    def test_a_run_inside_its_plan_reports_no_overshoot(self):
        inside = _metadata(coverage=DastCoverage(analysed=8, planned=10))

        self.assertEqual(dast_run_detail(_Carrier(inside))["beyond_plan"], 0)

    def test_an_impossible_duration_is_not_shown(self):
        reversed_clock = _metadata(
            scan_started=datetime(2026, 8, 17, 19, 56, 35, tzinfo=UTC),
            scan_finished=datetime(2026, 8, 17, 17, 37, 46, tzinfo=UTC),
        )

        self.assertIsNone(dast_run_detail(_Carrier(reversed_clock))["duration_seconds"])

    def test_agent_count_is_withheld_when_a_bucket_did_not_report_one(self):
        missing_agents = _metadata(
            token_usage=DastTokenUsage(total=TOTAL, by_agent_type=(DastTokenBucket(key="orchestrator"),)),
        )

        self.assertIsNone(dast_run_detail(_Carrier(missing_agents))["agents"])

    def test_a_pipeline_with_no_accepted_report_reads_as_absent_rather_than_raising(self):
        self.assertIsNone(dast_run_summary(_Bare()))
        self.assertIsNone(dast_run_detail(_Bare()))

    def test_the_import_preview_shows_exactly_what_the_list_will_show(self):
        metadata = _metadata()

        self.assertEqual(reported_dast_run_preview(metadata), dast_run_summary(_Carrier(metadata)))
        self.assertIsNone(reported_dast_run_preview(None))


class DastRunMetadataReadPathTests(AISTApiBase):

    """The pipeline list and the detail endpoint, across execution types and tenants."""

    def setUp(self):
        super().setUp()
        # The pipeline list is a session-authenticated portal view, unlike the DRF endpoints.
        self.client.force_login(self.user)
        self.sast = AISTPipeline.objects.create(
            id="run-meta-sast",
            project=self.project,
            project_version=self.pv,
            execution_type=PipelineExecutionType.SAST,
            status=AISTStatus.FINISHED,
        )
        self.imported = AISTPipeline.objects.create(
            id="run-meta-import",
            project=self.project,
            execution_type=PipelineExecutionType.MANUAL_IMPORT,
            status=AISTStatus.FINISHED,
        )
        DastRunMetadata.objects.upsert_from_report(pipeline_id=self.imported.id, report=_report())
        self.foreign = AISTPipeline.objects.create(
            id="run-meta-foreign",
            project=self.other_project,
            execution_type=PipelineExecutionType.MANUAL_IMPORT,
            status=AISTStatus.FINISHED,
        )
        DastRunMetadata.objects.upsert_from_report(pipeline_id=self.foreign.id, report=_report())

    def _summary_rows(self):
        response = self.client.get(reverse("client_pipeline_summary"))
        self.assertEqual(response.status_code, 200)
        return {row["id"]: row for row in response.json().get("results", [])}

    def test_the_list_serves_both_execution_types_and_only_the_dast_one_carries_a_run(self):
        rows = self._summary_rows()

        self.assertIsNone(rows[self.sast.id]["dast_run"])
        run = rows[self.imported.id]["dast_run"]
        self.assertEqual(run["analysed"], 38)
        self.assertEqual(run["reachable"], 176)
        self.assertEqual(run["beyond_plan"], 1)
        self.assertNotIn("total_tokens", run)
        self.assertNotIn("model_calls", run)
        # The list stays counters-only: the inventory belongs to the detail endpoint.
        self.assertNotIn("analysed_names", run)

    def test_the_list_does_not_pay_an_extra_query_per_pipeline_carrying_a_run(self):
        """The reverse one-to-one is joined, so adding DAST rows must not add queries."""
        with CaptureQueriesContext(connection) as before:
            self._summary_rows()

        for index in range(3):
            extra = AISTPipeline.objects.create(
                id=f"run-meta-extra-{index}",
                project=self.project,
                execution_type=PipelineExecutionType.MANUAL_IMPORT,
                status=AISTStatus.FINISHED,
            )
            DastRunMetadata.objects.upsert_from_report(pipeline_id=extra.id, report=_report())

        with CaptureQueriesContext(connection) as after:
            rows = self._summary_rows()

        self.assertEqual(len(after), len(before))
        self.assertEqual(sum(1 for row in rows.values() if row["dast_run"]), 4)

    def test_the_admin_detail_endpoint_preserves_accounting_and_diagnostics(self):
        self.login_as_superuser()
        response = self.client.get(reverse("aist_admin_api:pipeline_dast_run", kwargs={"pipeline_id": self.imported.id}))

        self.assertEqual(response.status_code, 200)
        payload = response.json()["dast_run"]
        self.assertEqual(payload["stand_id"], "external-stand-a")
        self.assertEqual(payload["target_host"], "shop.stage.example")
        self.assertEqual(len(payload["analysed_names"]), 3)
        self.assertEqual(payload["beyond_plan_names"], ["billing-prod-example"])
        self.assertEqual(payload["agents"], 22)
        self.assertEqual(payload["total_tokens"], GRAND_TOTAL)
        self.assertEqual(payload["tokens"]["input_tokens"], TOTAL.input_tokens)
        self.assertEqual(payload["tokens"]["output_tokens"], TOTAL.output_tokens)
        self.assertEqual({bucket["key"] for bucket in payload["token_by_phase"]}, {"6", "4"})
        self.assertEqual(
            [job["key"] for job in payload["token_by_job"]], ["job-check-authn", "job-unsettled", "job-interrupted"],
        )
        self.assertEqual(payload["token_by_job"][0]["accepted"]["output_tokens"], 200)
        self.assertEqual(payload["economy"], {
            **{key: value for key, value in ECONOMY.as_wire().items() if key != "tokens"},
            "total_tokens": ECONOMY.tokens,
        })

    def test_the_detail_endpoint_returns_null_for_a_pipeline_without_an_accepted_report(self):
        response = self.client.get(reverse("aist_api:pipeline_dast_coverage", kwargs={"pipeline_id": self.sast.id}))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["dast_run"])

    def test_the_detail_endpoint_refuses_a_pipeline_from_another_organization(self):
        response = self.client.get(reverse("aist_api:pipeline_dast_coverage", kwargs={"pipeline_id": self.foreign.id}))

        self.assertEqual(response.status_code, 404)

    def test_client_coverage_has_no_accounting_or_operator_diagnostics_even_for_superusers(self):
        url = reverse("aist_api:pipeline_dast_coverage", kwargs={"pipeline_id": self.imported.id})
        expected = {
            "run_id", "run_type", "coverage_unit", "discovered", "reachable", "analysed", "planned",
            "beyond_plan", "delivery_quality", "audit_state", "findings_complete", "source_verified",
            "target_id", "stand_id", "product_family", "tier", "target_host", "scan_started", "scan_finished",
            "duration_seconds", "analysed_names", "beyond_plan_names",
        }
        for superuser in (False, True):
            with self.subTest(superuser=superuser):
                if superuser:
                    self.login_as_superuser()
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                run = response.json()["dast_run"]
                self.assertEqual(set(run), expected)
                self.assertEqual(run["analysed"], 38)
                self.assertEqual(run["duration_seconds"], 8329)
                self.assertEqual(run["scan_started"], "2026-08-17T17:37:46Z")
                self.assertEqual(len(run["analysed_names"]), 3)
                summary = self._summary_rows()[self.imported.id]["dast_run"]
                self.assertNotIn("total_tokens", summary)
                self.assertNotIn("model_calls", summary)

    def _admin_urls(self):
        return [
            reverse("aist_admin_api:pipeline_dast_run", args=[self.imported.id]),
            reverse("aist_admin_api:pipeline_dast_queue", args=[self.imported.id]),
            reverse("aist_admin_api:pipeline_dast_queue_command", args=[self.imported.id]),
            reverse("aist_admin_api:pipeline_dast_queue_command_outcome", args=[self.imported.id, "receipt"]),
            reverse("aist_admin_api:project_dast_binding_list_create", args=[self.project.id]),
        ]

    def test_org_roles_cannot_read_or_operate_administrative_pipeline_surfaces(self):
        membership = Product_Type_Member.objects.get(product_type=self.prod_type, user=self.user)
        for role_id in (Roles.Reader, Roles.Writer, Roles.Maintainer, Roles.Owner):
            membership.role, _ = Role.objects.get_or_create(id=role_id, defaults={"name": f"Role {role_id}"})
            membership.save(update_fields=["role"])
            for url in self._admin_urls():
                with self.subTest(role=role_id, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
                    self.assertEqual(self.client.post(url, {}, format="json").status_code, 403)

    def test_administrative_routes_reject_anonymous_and_superuser_scoped_tokens(self):
        self.login_as_superuser()
        org, _ = Organization.objects.get_or_create(product_type=self.prod_type, defaults={"name": "Run org"})
        _, raw = AISTApiToken.issue(user=self.user, organization=org, name="run stats", scope=ApiTokenScope.READ_ONLY)
        anonymous = APIClient()
        scoped = APIClient()
        scoped.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        for client in (anonymous, scoped):
            for url in self._admin_urls():
                with self.subTest(auth=client is scoped, url=url):
                    self.assertEqual(client.get(url).status_code, 403)

    def test_administrative_surfaces_have_no_public_aliases(self):
        self.login_as_superuser()
        for admin_url in self._admin_urls():
            with self.subTest(url=admin_url):
                self.assertEqual(self.client.get(admin_url.removeprefix("/aist-admin")).status_code, 404)

    def test_imported_run_token_usage_is_visible_on_the_admin_pipeline_page(self):
        self.login_as_superuser()
        response = self.client.get(reverse("aist:pipeline_detail", args=[self.imported.id]))
        self.assertContains(response, "Agent token usage")
        self.assertContains(response, f"{GRAND_TOTAL:,}")
        self.assertContains(response, "Tokens by phase")
        self.assertContains(response, "dast-check-runner")
        self.assertContains(response, reverse("aist_admin_api:pipeline_dast_run", args=[self.imported.id]))
