from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from dojo.models import Finding, Product_Type_Member, Role, System_Settings
from rest_framework.test import APIClient

from aist.integrations.dast_queue_contract import normalise_descriptor, normalise_page
from aist.launch_data import AIMode, AITriageType
from aist.management.commands.bootstrap_demo_access import (
    DEMO_PROJECTS,
    DEMO_USERS,
    LIVE_SCAN_PROJECT,
    ORG_NAMES,
)
from aist.models import (
    AISTPipeline,
    AISTProject,
    AISTProjectLaunchConfig,
    AISTProjectVersion,
    AISTStatus,
    DastProjectBinding,
    DastQueueSnapshot,
    DastRunMetadata,
    GoogleAccessRequest,
    GoogleRequestStatus,
    LaunchSchedule,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    PipelineExecutionType,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
)
from aist.profile import ProjectProfile
from aist.services.dast_outcomes import public_dast_outcome_code
from aist.services.dast_queue import queue_is_addressable
from aist.services.dast_queue_demo_run import DAST_DEMO_MEASURED_SEQUENCE
from aist.services.pipeline_lifecycle import TERMINAL_PIPELINE_STATUSES
from aist.test import PROJECT_ROOT
from aist.utils.pipeline import has_unfinished_pipeline


def _is_ip_address(token: str) -> bool:
    """Whether ``token`` is an address, alone or followed by a port."""
    for candidate in (token, token.rsplit(":", 1)[0]):
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        return True
    return False


def _small_queue_snapshot() -> DastQueueSnapshot:
    """The first demo DAST run's snapshot: the small queue with a pause, a cancel and a delay."""
    return DastQueueSnapshot.objects.filter(pipeline__id__endswith="-dast-run-01").order_by("pipeline__id").first()


def _measured_run_pipelines():
    return AISTPipeline.objects.filter(
        id__endswith=f"-dast-run-{DAST_DEMO_MEASURED_SEQUENCE:02d}",
        execution_type=PipelineExecutionType.DAST,
    )


class BootstrapDemoAccessBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = "DemoPassword123!"  # noqa: S105
        get_user_model().objects.create_superuser(
            username="admin-bootstrap",
            email="admin-bootstrap@example.local",
            password="InitialPassword123!",  # noqa: S106
        )
        for idx, spec in enumerate(DEMO_USERS, start=100):
            Role.objects.get_or_create(name=spec.role_name, defaults={"id": idx})


class BootstrapDemoAccessCommandTests(BootstrapDemoAccessBase):
    def test_command_help_in_fresh_process(self):
        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "manage.py"), "bootstrap_demo_access", "--help"],
            check=False, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--demo", result.stdout)

    def test_command_creates_demo_projects_findings_schedules_and_queue_history(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        self.assertFalse(Organization.objects.filter(name__in=ORG_NAMES, product_type__isnull=True).exists())
        application = GoogleAccessRequest.objects.get(uid="demo-google-access-applicant")
        self.assertEqual(application.status, GoogleRequestStatus.PENDING)
        self.assertIsNone(application.user_id)
        self.assertEqual(application.organization.name, ORG_NAMES[0])

        projects = AISTProject.objects.filter(
            product__name__in=[spec.product_name for spec in DEMO_PROJECTS],
        ).select_related("product__prod_type__aist_organization")
        self.assertEqual(projects.count(), len(DEMO_PROJECTS))

        org_project_counts = Counter(
            projects.values_list("product__prod_type__aist_organization__name", flat=True),
        )
        self.assertTrue(any(count > 1 for count in org_project_counts.values()))

        today = timezone.localdate()
        for spec in DEMO_PROJECTS:
            project = AISTProject.objects.get(product__name=spec.product_name)
            organization = Organization.objects.get(name=spec.organization_name)
            self.assertEqual(project.organization_id, organization.id)
            self.assertEqual(project.product.prod_type_id, organization.product_type_id)
            # main and release-v1, plus the commit of the running pipeline where the project has one.
            self.assertEqual(project.versions.count(), 3 if spec.has_running_pipeline else 2)

            findings_qs = Finding.objects.filter(
                test__engagement__product=project.product,
                title__contains=f"[{spec.slug.upper()}-",
            )
            self.assertEqual(findings_qs.count(), sum(spec.finding_distribution))
            self.assertEqual(findings_qs.values("date").distinct().count(), len(spec.finding_distribution))
            self.assertFalse(findings_qs.filter(cwe__isnull=True).exists())
            self.assertFalse(findings_qs.filter(cwe=0).exists())
            linked_findings_count = AISTProjectVersion.findings.through.objects.filter(
                aistprojectversion__project=project,
                finding_id__in=findings_qs.values("id"),
            ).values("finding_id").distinct().count()
            self.assertEqual(linked_findings_count, findings_qs.count())

            expected_by_day = Counter({
                today - timedelta(days=day_offset): count
                for day_offset, count in zip(spec.finding_day_offsets, spec.finding_distribution, strict=True)
            })
            actual_by_day = Counter(findings_qs.values_list("date", flat=True))
            self.assertEqual(actual_by_day, expected_by_day)

            dast_findings = Finding.objects.filter(
                test__engagement__product=project.product,
                title__contains=f"[DAST-{spec.slug.upper()}-",
            )
            self.assertEqual(dast_findings.count(), 3)
            dast_finding = dast_findings.order_by("id").first()
            self.assertTrue(dast_finding.dynamic_finding)
            self.assertEqual(
                dast_finding.references,
                "https://dast-triage.internal/demo/cross-tenant-bola.html",
            )
            self.assertEqual(dast_finding.endpoints.count(), 1)

            launch_config = AISTProjectLaunchConfig.objects.get(
                project=project,
                name=spec.launch_config_name,
            )
            self.assertEqual(launch_config.execution_type, PipelineExecutionType.SAST)
            self.assertIsNone(launch_config.dast_binding_id)
            self.assertIsNone(launch_config.trigger_project_version_id)
            self.assertEqual(launch_config.params.get("ai_mode"), "AUTO_DEFAULT")
            self.assertEqual(
                launch_config.params.get("ai_filter_snapshot"),
                {
                    "limit": 50,
                    "severity": [{"comparison": "EQUALS", "value": "HIGH"}],
                },
            )
            schedule = LaunchSchedule.objects.get(launch_config=launch_config)
            self.assertEqual(schedule.cron_expression, spec.cron_expression)
            self.assertIsNotNone(schedule.last_run_at)
            self.assertIsNotNone(schedule.next_run_at)
            self.assertGreater(schedule.next_run_at, timezone.now())

            queue_qs = PipelineLaunchRequest.objects.filter(
                project=project,
                launch_config=launch_config,
            )
            self.assertEqual(queue_qs.count(), len(spec.queue_day_offsets))
            self.assertFalse(queue_qs.exclude(execution_type=PipelineExecutionType.SAST).exists())
            self.assertFalse(queue_qs.exclude(state=PipelineLaunchRequestState.DISPATCHED).exists())
            self.assertTrue(queue_qs.filter(created__date__lt=today).exists())

            pipeline_qs = AISTPipeline.objects.filter(
                project=project,
                id__startswith=f"demo-{spec.slug}-run-",
            )
            self.assertEqual(pipeline_qs.count(), len(spec.queue_day_offsets))
            self.assertTrue(pipeline_qs.filter(project_version__version="main").exists())
            self.assertTrue(pipeline_qs.filter(project_version__version="release-v1").exists())
            self.assertTrue(pipeline_qs.filter(created__date__lt=today).exists())
            self.assertFalse(pipeline_qs.exclude(execution_type=PipelineExecutionType.SAST).exists())
            self.assertFalse(pipeline_qs.filter(started__isnull=True).exists())
            self.assertFalse(pipeline_qs.filter(finished_at__isnull=True).exists())
            durations = [
                int((pipeline.finished_at - pipeline.started).total_seconds())
                for pipeline in pipeline_qs
            ]
            self.assertTrue(all(duration >= 0 for duration in durations))
            self.assertIn(0, durations)
            self.assertIn(5 * 60, durations)
            self.assertIn(30 * 60, durations)

            dast_bindings = DastProjectBinding.objects.filter(project=project)
            self.assertGreaterEqual(dast_bindings.count(), 1)
            self.assertFalse(dast_bindings.filter(enabled=False).exists())
            # Demo target parameters must mirror the real DAST provider contract (a single
            # "depth" enum field, default "light") rather than inventing schema fields that
            # don't exist in the actual product.
            for binding in dast_bindings:
                self.assertEqual(
                    set(binding.target.parameter_schema["properties"]),
                    {"depth"},
                )
                self.assertEqual(binding.target.provider_defaults, {"depth": "light"})

            dast_configs = AISTProjectLaunchConfig.objects.filter(
                project=project,
                execution_type=PipelineExecutionType.DAST,
            )
            self.assertEqual(dast_configs.count(), dast_bindings.count())
            self.assertFalse(dast_configs.filter(dast_binding__isnull=True).exists())
            # Exactly the bindings whose target has no repository requirement (the demo
            # "perimeter" target) go without a trigger version; every other binding must have one.
            for config in dast_configs:
                self.assertEqual(
                    config.trigger_project_version_id is None,
                    not config.dast_binding.requires_source_repository,
                )
            self.assertTrue(dast_configs.filter(trigger_project_version__isnull=True).exists())
            self.assertTrue(dast_configs.filter(trigger_project_version__isnull=False).exists())

            dast_pipelines = AISTPipeline.objects.filter(
                project=project,
                id__startswith=f"demo-{spec.slug}-dast-run-",
            )
            self.assertEqual(dast_pipelines.count(), 3)
            self.assertFalse(dast_pipelines.exclude(execution_type=PipelineExecutionType.DAST).exists())
            self.assertTrue(all(pipeline.tests.exists() for pipeline in dast_pipelines))
            self.assertTrue(all(pipeline.launch_data.get("dast_binding_id") for pipeline in dast_pipelines))
            for pipeline in dast_pipelines:
                binding = DastProjectBinding.objects.get(pk=pipeline.launch_data["dast_binding_id"])
                self.assertEqual(
                    pipeline.trigger_project_version_id is None,
                    not binding.requires_source_repository,
                )
            self.assertTrue(dast_pipelines.filter(trigger_project_version__isnull=True).exists())
            self.assertTrue(dast_pipelines.filter(trigger_project_version__isnull=False).exists())

            manual_imports = AISTPipeline.objects.filter(
                project=project,
                id__startswith=f"demo-{spec.slug}-manual-import-",
            )
            self.assertEqual(manual_imports.count(), 3)
            self.assertFalse(manual_imports.exclude(execution_type=PipelineExecutionType.MANUAL_IMPORT).exists())
            self.assertTrue(all(pipeline.tests.exists() for pipeline in manual_imports))
            self.assertTrue(all(pipeline.launch_data.get("source") == "manual_import" for pipeline in manual_imports))

            self.assertTrue(
                Finding.objects.filter(
                    test__aist_pipelines__in=dast_pipelines,
                    title__contains=f"[DAST-{spec.slug.upper()}-",
                ).exists(),
            )
            self.assertTrue(
                Finding.objects.filter(
                    test__aist_pipelines__in=manual_imports,
                    title__contains=f"[MANUAL-{spec.slug.upper()}-",
                ).exists(),
            )

        self.assertTrue(
            any(
                project.dast_bindings.count() > 1
                for project in projects
            ),
        )
        for organization in Organization.objects.filter(name__in=ORG_NAMES):
            self.assertEqual(
                OrgIntegration.objects.filter(
                    organization=organization,
                    integration_type=OrgIntegrationType.DAST,
                ).count(),
                1,
            )

        counts_before_rerun = {
            "bindings": DastProjectBinding.objects.count(),
            "configs": AISTProjectLaunchConfig.objects.count(),
            "pipelines": AISTPipeline.objects.count(),
            "findings": Finding.objects.count(),
        }
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)
        self.assertEqual(
            counts_before_rerun,
            {
                "bindings": DastProjectBinding.objects.count(),
                "configs": AISTProjectLaunchConfig.objects.count(),
                "pipelines": AISTPipeline.objects.count(),
                "findings": Finding.objects.count(),
            },
        )

    def test_one_demo_pipeline_is_still_running_without_blocking_launches_on_the_project_versions(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        running = AISTPipeline.objects.filter(id__startswith="demo-").exclude(status__in=TERMINAL_PIPELINE_STATUSES)
        self.assertEqual(running.count(), 1)
        pipeline = running.get()
        self.assertEqual(pipeline.status, AISTStatus.EXECUTING)
        self.assertIsNone(pipeline.finished_at)
        self.assertGreater(timezone.now() - pipeline.created, timedelta(days=7))
        for name in ("main", "release-v1"):
            with self.subTest(version=name):
                version = AISTProjectVersion.objects.get(project=pipeline.project, version=name)
                self.assertFalse(has_unfinished_pipeline(version))

    def test_demo_projects_carry_tags_and_their_findings_inherit_them(self):
        """
        The demo is where this feature is shown, so it has to be visible there.

        A project tag is only useful because it reaches the project's findings —
        that is what makes it a finding filter. Both halves are asserted here:
        the card has the tag, and the findings under it carry the same tag.
        """
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        for spec in DEMO_PROJECTS:
            with self.subTest(project=spec.slug):
                self.assertTrue(spec.tags, "every demo project is expected to show tags")
                project = AISTProject.objects.get(product__name=spec.product_name)
                self.assertEqual(
                    sorted(tag.name for tag in project.product.tags.all()),
                    sorted(spec.tags),
                )

                findings = Finding.objects.filter(test__engagement__product=project.product)
                self.assertTrue(findings.exists(), "a demo project without findings shows nothing")
                for finding in findings:
                    carried = {tag.name for tag in finding.tags.all()}
                    self.assertTrue(
                        set(spec.tags) <= carried,
                        f"{finding.title} is missing project tags {set(spec.tags) - carried}",
                    )

    def test_a_demo_tag_shared_by_two_organizations_stays_separate_per_project(self):
        """``tier-1`` is deliberately reused across organizations in the demo data."""
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        sharing = [spec for spec in DEMO_PROJECTS if "tier-1" in spec.tags]
        self.assertGreater(len(sharing), 1, "the demo should show one tag name in several orgs")
        organizations = {spec.organization_name for spec in sharing}
        self.assertGreater(len(organizations), 1, "and in more than one organization")

        for spec in sharing:
            project = AISTProject.objects.get(product__name=spec.product_name)
            self.assertIn("tier-1", [tag.name for tag in project.product.tags.all()])

    def test_each_demo_user_belongs_to_exactly_their_assigned_organization(self):
        """
        Each demo user must have membership in exactly one org — the one from DEMO_USERS spec.
        Regression: users_by_role was keyed by role_name (non-unique), causing users with the
        same role name (e.g. multiple Maintainers) to overwrite each other and end up assigned
        to all organizations instead of only their own.
        """
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        User = get_user_model()
        org_by_name = {org.name: org for org in Organization.objects.filter(name__in=ORG_NAMES)}

        for spec in DEMO_USERS:
            user = User.objects.get(username=spec.username)
            expected_org = org_by_name[spec.organization_name]
            memberships = Product_Type_Member.objects.filter(
                user=user,
                product_type_id__in=[o.product_type_id for o in org_by_name.values() if o.product_type_id],
            ).select_related("product_type")

            self.assertEqual(
                memberships.count(),
                1,
                f"{spec.username} should have exactly 1 org membership, "
                f"got: {[m.product_type_id for m in memberships]}",
            )
            self.assertEqual(
                memberships.first().product_type_id,
                expected_org.product_type_id,
                f"{spec.username} should be in '{spec.organization_name}' only",
            )

    def test_a_platform_administrator_launches_a_real_scan_of_the_live_scan_project_and_its_maintainer_cannot(self):
        """The live scan project is the one a development stand can run end to end, local AI triage included."""
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        project = AISTProject.objects.get(product__name=LIVE_SCAN_PROJECT.product_name)
        self.assertEqual(project.organization.name, LIVE_SCAN_PROJECT.organization_name)
        self.assertEqual(project.repository.clone_url, "https://github.com/we45/Vulnerable-Flask-App.git")
        self.assertEqual(ProjectProfile.from_dict(project.profile).ai_triage.type, AITriageType.LOCAL)
        branch = AISTProjectVersion.objects.get(project=project, version=LIVE_SCAN_PROJECT.branch)
        self.assertIsNotNone(branch.script, "the branch is seeded as an import seeds it, with the project script")
        config = AISTProjectLaunchConfig.objects.get(project=project, name=LIVE_SCAN_PROJECT.launch_config_name)
        maintainer = next(
            spec.username for spec in DEMO_USERS
            if spec.organization_name == LIVE_SCAN_PROJECT.organization_name and spec.role_name == "Maintainer"
        )
        start_url = reverse(
            "aist_admin_api:project_launch_config_start", kwargs={"project_id": project.id, "config_id": config.id},
        )
        maintainer_client = APIClient()
        maintainer_client.force_login(get_user_model().objects.get(username=maintainer))
        seeded_requests = set(PipelineLaunchRequest.objects.values_list("pk", flat=True))
        self.assertEqual(maintainer_client.post(start_url, data={}, format="json").status_code, 403)
        self.assertEqual(set(PipelineLaunchRequest.objects.values_list("pk", flat=True)), seeded_requests)

        administrator = get_user_model().objects.create_superuser("platform-admin", "platform-admin@example.com")
        client = APIClient()
        client.force_login(administrator)

        response = client.post(start_url, data={}, format="json")

        self.assertEqual(response.status_code, 202, response.data)
        params = PipelineLaunchRequest.objects.get(pk=response.data["id"]).params_snapshot
        self.assertEqual(params["project_version"]["version"], LIVE_SCAN_PROJECT.branch)
        self.assertEqual(params["analyzers"], ["semgrep"])
        self.assertEqual(params["ai_mode"], AIMode.AUTO_DEFAULT)


class BootstrapDemoAccessDastRunMetadataTests(BootstrapDemoAccessBase):

    """
    Demo DAST runs must carry reported run metadata.

    The seeder writes pipelines directly instead of going through report finalization, so without
    this the coverage and spend panels are invisible on every demo run — the one place someone
    looks at them first.
    """

    def test_every_demo_dast_run_carries_coverage_and_spend(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        dast_pipelines = AISTPipeline.objects.filter(execution_type=PipelineExecutionType.DAST)
        self.assertGreater(dast_pipelines.count(), 0)
        for pipeline in dast_pipelines:
            with self.subTest(pipeline=pipeline.pk):
                row = DastRunMetadata.objects.get(pipeline_id=pipeline.pk)
                self.assertEqual(row.coverage_unit, "endpoint")
                self.assertIsNotNone(row.discovered)
                self.assertEqual(len(row.analysed_names), row.analysed)
                self.assertIsNotNone(row.model_calls)
                self.assertTrue(row.token_accounting_consistent)

    def test_the_breakdowns_add_back_up_to_the_reported_total(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        counters = ("input_tokens", "output_tokens", "thinking_tokens", "cache_creation_tokens",
                    "cache_read_tokens", "calls")
        for row in DastRunMetadata.objects.exclude(token_by_phase=None):
            for buckets in (row.token_by_phase, row.token_by_agent_type):
                for counter in counters:
                    column = "model_calls" if counter == "calls" else counter
                    with self.subTest(pipeline=row.pipeline_id, counter=counter):
                        self.assertEqual(
                            sum(bucket[counter] for bucket in buckets),
                            getattr(row, column),
                        )

    def test_the_beyond_plan_chip_is_conditional_across_the_demo_runs(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        # One demo run stays inside its plan, so the amber chip must not be on every row.
        overshoots = {
            len(row.beyond_plan_names) > 0
            for row in DastRunMetadata.objects.exclude(beyond_plan_names=None)
        }
        self.assertEqual(overshoots, {True, False})

    def test_rerunning_the_command_leaves_one_metadata_row_per_run(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)
        before = DastRunMetadata.objects.count()

        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        self.assertEqual(DastRunMetadata.objects.count(), before)


class BootstrapDemoAccessPlatformSettingsTests(BootstrapDemoAccessBase):

    """What a bootstrapped install is set up to do with the findings it holds."""

    def test_deduplication_is_on_and_keeps_no_duplicates(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        settings_row = System_Settings.objects.first()
        self.assertTrue(settings_row.enable_deduplication)
        self.assertTrue(settings_row.delete_duplicates)
        self.assertEqual(settings_row.max_dupes, 0)

    def test_the_command_refuses_to_run_without_an_explicit_demo_confirmation(self):
        """It writes global settings and known passwords, so it may not run by accident."""
        with self.assertRaises(CommandError):
            call_command("bootstrap_demo_access", "--skip-admin", "--password", self.password)

        self.assertFalse(Organization.objects.filter(name__in=ORG_NAMES).exists())

    def test_the_bootstrap_turns_project_tag_inheritance_on_itself(self):
        """
        A demo install must not rely on the migration's value still being set.

        With the switch off the demo would show tags on the project cards and
        nothing on the findings underneath, which is the one thing the feature
        is for — so the bootstrap pins it the way it pins deduplication.
        """
        settings_row = System_Settings.objects.first()
        if settings_row is None:
            settings_row = System_Settings.objects.create()
        settings_row.enable_product_tag_inheritance = False
        settings_row.save(update_fields=["enable_product_tag_inheritance"])

        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        settings_row.refresh_from_db()
        self.assertTrue(settings_row.enable_product_tag_inheritance)


class BootstrapDemoAccessQueueSnapshotTests(BootstrapDemoAccessBase):

    """
    The run-queue block on a machine with no gateway.

    A development install cannot reach a DAST gateway, and the page never talks to one anyway: it
    renders the snapshot a worker leaves behind. The bootstrap leaves one of its own, so the whole
    surface is visible locally -- and it has to be shaped like a real payload, or the page would
    render something no gateway would ever send.
    """

    def test_every_finished_demo_dast_run_has_a_queue_to_show(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        pipelines = AISTPipeline.objects.filter(execution_type=PipelineExecutionType.DAST)
        self.assertGreater(pipelines.count(), 0)
        for pipeline in pipelines:
            snapshot = DastQueueSnapshot.objects.filter(pipeline=pipeline).first()
            self.assertIsNotNone(snapshot, pipeline.id)
            self.assertEqual(snapshot.source, DastQueueSnapshot.SOURCE_BOOTSTRAP)
            self.assertEqual(snapshot.run_id, pipeline.dast_execution_state.run_id)
            self.assertTrue(queue_is_addressable(pipeline))

    def test_the_demo_payload_is_the_shape_a_gateway_would_send(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        snapshot = _small_queue_snapshot()
        # Read exactly as stored: the page is served this row and normalises nothing of its own, so
        # a test that normalised it here would be checking a payload nobody is ever shown.
        descriptor = snapshot.descriptor
        page = snapshot.page
        self.assertEqual(descriptor, normalise_descriptor(descriptor))
        self.assertEqual(page, normalise_page(page))
        self.assertEqual(page["dropped_rows"], 0)
        self.assertTrue(page["mutations_frozen"])
        self.assertEqual(page["run_state"], "succeeded")
        self.assertEqual(
            sum(page["counts"]["by_status"].values()),
            len(page["items"]),
        )
        declared = {entry["id"] for entry in descriptor["vocabulary"]["status"]}
        self.assertTrue({item["status"] for item in page["items"]} <= declared)

    def test_a_finished_run_offers_only_the_pause_it_still_holds(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        page = _small_queue_snapshot().page
        offered = [action["name"] for item in page["items"] for action in item["actions"]]
        self.assertEqual(offered, ["resume"])

    def test_the_one_control_a_finished_demo_run_offers_can_actually_be_filled_in(self):
        # Whether a form field can be rendered is decided when the payload is stored. A demo
        # written straight to the row carries no such verdict, and the page then shows its only
        # control read-only -- the whole surface, demonstrably unusable.
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        page = _small_queue_snapshot().page
        fields = [field for item in page["items"]
                  for action in item["actions"] for field in action["fields"]]
        self.assertTrue(fields)
        for field in fields:
            self.assertTrue(field["renderable"], field["name"])
            self.assertFalse(field["read_only"], field["name"])

    def test_rerunning_the_command_leaves_one_snapshot_per_pipeline(self):
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", self.password)

        for pipeline in AISTPipeline.objects.filter(execution_type=PipelineExecutionType.DAST):
            self.assertEqual(DastQueueSnapshot.objects.filter(pipeline=pipeline).count(), 1)


class BootstrapDemoAccessMeasuredRunTests(BootstrapDemoAccessBase):

    """
    The newest demo DAST run shows a whole measured run: every phase, every job, every attempt.

    Its queue and its run metadata are two views of one run, so a demo is only believable when they
    agree: the per-phase token strip must read what the metadata reports, and every job the metadata
    names must be a queue row with one session per attempt.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command("bootstrap_demo_access", "--demo", "--skip-admin", "--password", cls.password)
        cls.pipelines = list(_measured_run_pipelines())

    def setUp(self):
        self.assertTrue(self.pipelines)

    def test_every_phase_the_metadata_reports_shows_the_same_tokens_on_the_strip(self):
        for pipeline in self.pipelines:
            page = DastQueueSnapshot.objects.get(pipeline=pipeline).page
            shown = {
                phase["id"]: {value["id"]: value["value"] for metric in phase["metrics"] for value in metric["values"]}
                for phase in page["presentation"]["phases"]
            }
            reported = DastRunMetadata.objects.get(pipeline_id=pipeline.pk).token_by_phase
            self.assertTrue(reported)
            for bucket in reported:
                with self.subTest(pipeline=pipeline.pk, phase=bucket["key"]):
                    self.assertEqual(shown.get(bucket["key"]), {
                        "input": bucket["input_tokens"],
                        "output": bucket["output_tokens"],
                        "cache_creation": bucket["cache_creation_tokens"],
                        "cache_read": bucket["cache_read_tokens"],
                    })
            # A phase the metadata does not report shows no figure rather than a zero.
            unreported = set(shown) - {bucket["key"] for bucket in reported}
            for phase_id in unreported:
                self.assertEqual(set(shown[phase_id].values()), {None}, phase_id)

    def test_each_phase_counts_the_work_listed_under_it(self):
        for pipeline in self.pipelines:
            page = DastQueueSnapshot.objects.get(pipeline=pipeline).page
            self.assertEqual(page, normalise_page(page))
            self.assertEqual(page["dropped_rows"], 0)
            # A phase counts its jobs and planned work; leads the run did not admit are their own collection.
            listed = Counter(item["phase"] for item in page["items"] if item["type"] in {"job", "planned"})
            for phase in page["presentation"]["phases"]:
                with self.subTest(pipeline=pipeline.pk, phase=phase["id"]):
                    self.assertEqual(sum(count["value"] for count in phase["counts"]), listed[phase["id"]])

    def test_a_run_that_failed_with_partial_results_finishes_with_warnings_and_says_so(self):
        for pipeline in self.pipelines:
            snapshot = DastQueueSnapshot.objects.get(pipeline=pipeline)
            metadata = DastRunMetadata.objects.get(pipeline_id=pipeline.pk)
            with self.subTest(pipeline=pipeline.pk):
                # The measured run ended with partial results and delivered part of what it owed.
                self.assertEqual(snapshot.page["run_state"], "failed_with_partial_results")
                self.assertEqual(snapshot.descriptor["run_state"], "failed_with_partial_results")
                self.assertEqual(metadata.delivery_quality, "partial")
                self.assertEqual(public_dast_outcome_code(pipeline), "FAILED_WITH_PARTIAL_RESULTS")
                self.assertEqual(pipeline.status, AISTStatus.FINISHED_WITH_WARNINGS)

    def test_rows_keep_what_the_engine_sent_and_nothing_more(self):
        for pipeline in self.pipelines:
            items = DastQueueSnapshot.objects.get(pipeline=pipeline).page["items"]
            engine_work = [item for item in items if item["executor"] == "engine"]
            leads = [item for item in items if item["type"] == "proposal"]
            self.assertTrue(engine_work)
            self.assertTrue(leads)
            for item in engine_work:
                with self.subTest(pipeline=pipeline.pk, item=item["item_id"]):
                    self.assertEqual(item["agent_contract"], "")
            for item in leads:
                with self.subTest(pipeline=pipeline.pk, item=item["item_id"]):
                    self.assertEqual((item["phase"], item["session_count"], item["sessions"]), ("", 0, []))

    def test_every_session_falls_inside_the_runs_window(self):
        for pipeline in self.pipelines:
            page = DastQueueSnapshot.objects.get(pipeline=pipeline).page
            sessions = [session for item in page["items"] for session in item["sessions"]]
            self.assertTrue(sessions)
            self.assertGreater(pipeline.finished_at, pipeline.created)
            # Session times are published to the second.
            run_started = pipeline.created.replace(microsecond=0)
            for session in sessions:
                with self.subTest(pipeline=pipeline.pk, session=session["session_id"]):
                    self.assertGreaterEqual(datetime.fromisoformat(session["registered_at"]), run_started)
                    self.assertLessEqual(datetime.fromisoformat(session["updated_at"]), pipeline.finished_at)

    def test_every_job_the_metadata_names_is_a_queue_row_with_one_session_per_attempt(self):
        for pipeline in self.pipelines:
            items = {item["item_id"]: item for item in DastQueueSnapshot.objects.get(pipeline=pipeline).page["items"]}
            jobs = DastRunMetadata.objects.get(pipeline_id=pipeline.pk).token_by_job
            self.assertTrue(jobs)
            for job in jobs:
                item = items[job["key"]]
                with self.subTest(pipeline=pipeline.pk, job=job["key"]):
                    self.assertEqual(len(item["sessions"]), job["attempts"])
                    self.assertEqual((item["phase"], item["status"]), (job["phase"], job["status"]))
            # A demo of spend has to show what a retry costs, not only runs that never retried.
            self.assertTrue(any(job["discarded_attempts"] for job in jobs))

    def test_the_payload_names_no_host_but_the_demo_target(self):
        for pipeline in self.pipelines:
            snapshot = DastQueueSnapshot.objects.get(pipeline=pipeline)
            target_host = f"{pipeline.dast_binding.target.provider_id}.demo.invalid"
            payload = json.dumps([snapshot.descriptor, snapshot.page]).lower()
            # Any dotted DNS name, with or without a scheme: a bare host leaks a target as much as a URL.
            names = set(re.findall(r"(?<![\w.-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?![\w-])", payload))
            # An address leaks a target as much as a name does, in either family and with or without a port.
            addresses = {
                token for token in re.findall(r"[0-9a-f:.]{3,}", payload)
                if _is_ip_address(token.strip(":."))
            }
            # A single-label host only appears as a URL's authority.
            single_labels = set(re.findall(r"https?://([a-z0-9-]+)(?=[:/\"])", payload))
            with self.subTest(pipeline=pipeline.pk):
                self.assertEqual(names, {target_host})
                self.assertEqual(addresses, set())
                self.assertEqual(single_labels, set())
