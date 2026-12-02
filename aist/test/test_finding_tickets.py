"""
Filing a ticket for each eligible finding when a pipeline finishes, through an organization's ticket-creating provider.

The tracker is a double that keeps filed issues in memory and finds an issue by an exact description line, which is
the contract the Jira backend implements with a phrase search plus a line check.
"""
from __future__ import annotations

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from dojo.models import Engagement, Finding, Product, Product_Type, SLA_Configuration, Test, Test_Type
from jira import JIRAError

from aist.dedupe.canonical import DAST_SCAN_TYPE
from aist.models import (
    AISTAIFindingResponse,
    AISTPipeline,
    AISTStatus,
    Organization,
    TicketCreationSettings,
    WorkItemLink,
    WorkItemProvider,
    WorkItemProviderType,
)
from aist.services.pipeline_lifecycle import transition_pipeline_status
from aist.tasks.actions import run_pipeline_action
from aist.tasks.validate import list_work_item_provider_ticket_options
from aist.test.pipeline_execution_helpers import make_ai_finding_response
from aist.test.test_api import AISTApiBase
from aist.work_items.backends.base import IssueDraft, IssueTypeFields, RemoteIssueRef, WorkItemSyncError
from aist.work_items.backends.jira import JiraBackend
from aist.work_items.creation import FilingPolicy, file_tickets, filing_candidates, ticket_filing_providers
from aist.work_items.validation import validate_provider

PUBLIC_BASE_URL = "https://aist.example"
PROJECT_KEY = "APPSEC"
ISSUE_TYPE = "Security Finding"


class InMemoryTracker:

    """
    Files issues in memory and finds them by a description line equal to a marker.

    It offers ``ISSUE_TYPE`` with the priorities Blocker, Major and Minor. ``failing_markers`` are markers whose
    existence search the tracker refuses.
    """

    def __init__(self) -> None:
        self.issues: list[dict] = []
        self.failing_markers: set[str] = set()

    @contextmanager
    def scoped_context(self, execution_id: str):
        yield self

    def issue_types(self, project_key):
        return {ISSUE_TYPE: "10010"}

    def issue_type_fields(self, project_key, issue_type_id):
        return IssueTypeFields(settable=frozenset({"priority", "labels"}), priorities=("Blocker", "Major", "Minor"))

    def find_issues_by_marker(self, project_key, markers):
        if self.failing_markers & set(markers):
            msg = f"Jira search in '{project_key}' failed (HTTP 503)."
            raise WorkItemSyncError(msg)
        found = {}
        for issue in self.issues:
            lines = [line.strip() for line in issue["draft"].description.splitlines()]
            for marker in markers:
                if issue["project_key"] == project_key and marker in lines:
                    found.setdefault(marker, issue["ref"])
        return found

    def create_issue(self, project_key, issue_type, draft, fields):
        key = f"{project_key}-{len(self.issues) + 1}"
        ref = RemoteIssueRef(external_id=str(len(self.issues) + 1), external_key=key, external_url=f"https://tracker.example/browse/{key}")
        self.issues.append({"project_key": project_key, "issue_type": issue_type, "draft": draft, "ref": ref})
        return ref


@override_settings(PUBLIC_BASE_URL=PUBLIC_BASE_URL)
class FindingTicketsTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.organization = Organization.objects.create(name="Tickets Org", product_type=self.prod_type)
        self.provider = WorkItemProvider.objects.create(
            organization=self.organization,
            provider_type=WorkItemProviderType.JIRA,
            name="AppSec Jira",
            base_url="https://tracker.example",
        )
        self.settings = TicketCreationSettings.objects.create(
            provider=self.provider,
            enabled=True,
            project_key=PROJECT_KEY,
            issue_type=ISSUE_TYPE,
            priority_by_severity={"Critical": "Blocker", "High": "Major"},
        )
        self.engagement = Engagement.objects.create(
            name="scan", target_start=timezone.now(), target_end=timezone.now(), product=self.product,
        )
        self.test = self._scan("Semgrep JSON Report")
        self.tracker = InMemoryTracker()
        self.integration_key = f"integration:work-item-provider-{self.provider.pk}"
        patches = (
            patch("aist.work_items.backends.registry.get_backend", return_value=self.tracker),
            patch.object(run_pipeline_action, "delay", side_effect=run_pipeline_action.run),
        )
        for active in patches:
            active.start()
            self.addCleanup(active.stop)

    def _scan(self, scan_type: str, engagement: Engagement | None = None) -> Test:
        return Test.objects.create(
            engagement=engagement or self.engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=Test_Type.objects.get_or_create(name=scan_type)[0],
        )

    def _pipeline(self, pipeline_id: str, *, status: str = AISTStatus.WAITING_RESULT_FROM_AI, test: Test | None = None) -> AISTPipeline:
        pipeline = self.make_pipeline(pipeline_id, status=status)
        pipeline.tests.add(test or self.test)
        return pipeline

    def _finding(self, title: str, *, severity: str = "High", test: Test | None = None, **status) -> Finding:
        return Finding.objects.create(
            test=test or self.test, title=title, severity=severity, date=timezone.now(), reporter=self.user, **status,
        )

    def _finish(self, pipeline: AISTPipeline) -> AISTPipeline:
        with self.captureOnCommitCallbacks(execute=True):
            transition_pipeline_status(pipeline.id, AISTStatus.FINISHED)
        pipeline.refresh_from_db()
        return pipeline

    def _run_again(self, pipeline: AISTPipeline, key: str):
        self.login_as_superuser()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("aist:pipeline_action_run", kwargs={"pipeline_id": pipeline.id}), {"key": key},
            )
        pipeline.refresh_from_db()
        return response

    @staticmethod
    def _runs(pipeline: AISTPipeline) -> list[dict]:
        return pipeline.launch_data.get("action_runs") or []

    def test_a_finished_pipeline_files_one_ticket_per_open_triaged_finding(self):
        pipeline = self._pipeline("pipe-tickets")
        confirmed = self._finding("SQL Injection")
        make_ai_finding_response(pipeline, confirmed)
        dismissed = self._finding("Weak hash", active=False, false_p=True, is_mitigated=True, mitigated=timezone.now())
        make_ai_finding_response(pipeline, dismissed, verdict=AISTAIFindingResponse.Verdict.FALSE_POSITIVE)
        self._finding("SQL Injection", active=False, duplicate=True, duplicate_finding=confirmed)

        pipeline = self._finish(pipeline)

        self.assertEqual(len(self.tracker.issues), 1)
        issue = self.tracker.issues[0]
        self.assertEqual((issue["project_key"], issue["issue_type"]), (PROJECT_KEY, ISSUE_TYPE))
        self.assertEqual(issue["draft"].summary, "[Test Product] SQL Injection")
        self.assertEqual(
            issue["draft"].description.splitlines(),
            [f"AIST finding {confirmed.id}", f"{PUBLIC_BASE_URL}/findings/{confirmed.id}"],
        )
        self.assertEqual(issue["draft"].labels, ("aist", "sast"))
        self.assertEqual(issue["draft"].priority, "Major")
        [run] = self._runs(pipeline)
        self.assertEqual((run["key"], run["source"], run["status"]), (self.integration_key, "integration", "performed"))
        self.assertEqual(run["detail"], "created 1, already filed 0, failed 0 (APPSEC-1)")
        self.assertFalse(WorkItemLink.objects.exists())

    def test_the_finding_link_a_ticket_carries_opens_the_finding_page(self):
        pipeline = self._pipeline("pipe-link")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))
        self._finish(pipeline)
        link = self.tracker.issues[0]["draft"].description.splitlines()[1]

        response = self.client.get(urlsplit(link).path)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "aist/client_portal.html")

    def test_the_automatic_run_files_findings_with_a_verdict_and_counts_the_rest(self):
        pipeline = self._pipeline("pipe-partly-triaged")
        triaged = self._finding("SQL Injection")
        make_ai_finding_response(pipeline, triaged)
        self._finding("Path traversal")

        pipeline = self._finish(pipeline)

        self.assertEqual(
            [issue["draft"].description.splitlines()[0] for issue in self.tracker.issues], [f"AIST finding {triaged.id}"],
        )
        [run] = self._runs(pipeline)
        self.assertEqual(
            (run["status"], run["detail"]),
            ("performed", "created 1, already filed 0, failed 0, left without an AI verdict 1 (APPSEC-1)"),
        )

    def test_an_automatic_run_with_no_verdict_yet_is_skipped_and_an_operator_run_files_the_findings(self):
        pipeline = self._pipeline("pipe-untriaged")
        finding = self._finding("Path traversal")

        pipeline = self._finish(pipeline)

        self.assertEqual(self.tracker.issues, [])
        [run] = self._runs(pipeline)
        self.assertEqual(
            (run["status"], run["detail"]), ("skipped", "None of the 1 eligible findings has an AI verdict yet."),
        )

        response = self._run_again(pipeline, self.integration_key)

        self.assertEqual(response.status_code, 302)
        self.assertEqual([issue["draft"].description.splitlines()[0] for issue in self.tracker.issues],
                         [f"AIST finding {finding.id}"])
        rerun = self._runs(pipeline)[-1]
        self.assertEqual((rerun["key"], rerun["status"], rerun["requested_by"]),
                         (f"{self.integration_key}#2", "performed", self.user.pk))

    def test_findings_of_a_dynamic_scan_are_filed_without_waiting_for_aist_triage(self):
        dast_scan = self._scan(DAST_SCAN_TYPE)
        pipeline = self._pipeline("pipe-dast", status=AISTStatus.WAITING_DEDUPLICATION_TO_FINISH, test=dast_scan)
        self._finding("Reflected XSS", severity="Medium", test=dast_scan)

        self._finish(pipeline)

        [issue] = self.tracker.issues
        self.assertEqual(issue["draft"].labels, ("aist", "dast"))
        self.assertIsNone(issue["draft"].priority)

    def test_running_the_action_again_does_not_file_a_finding_twice(self):
        pipeline = self._pipeline("pipe-again")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))
        pipeline = self._finish(pipeline)

        self._run_again(pipeline, self.integration_key)

        self.assertEqual(len(self.tracker.issues), 1)
        self.assertEqual(self._runs(pipeline)[-1]["detail"], "created 0, already filed 1, failed 0")

    def test_a_failed_search_files_none_of_the_findings_it_covered_and_still_files_the_rest(self):
        pipeline = self._pipeline("pipe-search-fails")
        unsearchable = self._finding("SQL Injection")
        searchable = self._finding("Path traversal")
        make_ai_finding_response(pipeline, unsearchable)
        make_ai_finding_response(pipeline, searchable)
        self.tracker.failing_markers = {f"AIST finding {unsearchable.id}"}

        with patch("aist.work_items.creation.MARKER_SEARCH_BATCH", 1):
            pipeline = self._finish(pipeline)

        self.assertEqual(
            [issue["draft"].description.splitlines()[0] for issue in self.tracker.issues],
            [f"AIST finding {searchable.id}"],
        )
        [run] = self._runs(pipeline)
        self.assertEqual(run["status"], "failed")
        self.assertIn(f"finding {unsearchable.id}: Jira search in '{PROJECT_KEY}' failed (HTTP 503).", run["error"])

    def test_created_tickets_are_linked_to_their_findings_only_when_the_provider_says_so(self):
        self.settings.link_created_tickets = True
        self.settings.save()
        pipeline = self._pipeline("pipe-linked")
        finding = self._finding("SQL Injection")
        make_ai_finding_response(pipeline, finding)

        self._finish(pipeline)

        link = WorkItemLink.objects.get(finding=finding)
        self.assertEqual(
            (link.provider_id, link.external_key, link.title), (self.provider.pk, "APPSEC-1", "[Test Product] SQL Injection"),
        )

    def test_a_finding_already_linked_to_a_work_item_is_not_filed(self):
        pipeline = self._pipeline("pipe-handled")
        finding = self._finding("SQL Injection")
        make_ai_finding_response(pipeline, finding)
        WorkItemLink.objects.create(finding=finding, external_url="https://tracker.example/browse/SEC-7", external_key="SEC-7")

        self._finish(pipeline)

        self.assertEqual(self.tracker.issues, [])

    def test_a_provider_of_another_organization_files_nothing_for_this_pipeline(self):
        self.settings.enabled = False
        self.settings.save()
        other_organization = Organization.objects.create(name="Other Org", product_type=self.other_prod_type)
        other_provider = WorkItemProvider.objects.create(
            organization=other_organization, provider_type=WorkItemProviderType.JIRA, name="Other Jira",
        )
        TicketCreationSettings.objects.create(
            provider=other_provider, enabled=True, project_key="OT", issue_type="Bug",
        )
        pipeline = self._pipeline("pipe-isolated")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))

        pipeline = self._finish(pipeline)

        self.assertEqual(self.tracker.issues, [])
        self.assertEqual(self._runs(pipeline), [])

    def test_an_action_still_running_cannot_be_requested_again(self):
        pipeline = self._pipeline("pipe-busy")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))
        with patch.object(run_pipeline_action, "delay"):
            pipeline = self._finish(pipeline)
        self.assertEqual(self._runs(pipeline)[0]["status"], "pending")

        with patch.object(run_pipeline_action, "delay") as queued:
            self._run_again(pipeline, self.integration_key)

        queued.assert_not_called()
        self.assertEqual(len(self._runs(pipeline)), 1)

    def test_a_run_whose_worker_was_lost_does_not_block_running_it_again(self):
        pipeline = self._pipeline("pipe-abandoned")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))
        with patch.object(run_pipeline_action, "delay"):
            pipeline = self._finish(pipeline)
        launch_data = pipeline.launch_data
        launch_data["action_runs"][0].update(status="started", updated_at=(timezone.now() - timedelta(hours=2)).isoformat())
        AISTPipeline.objects.filter(pk=pipeline.pk).update(launch_data=launch_data)

        self._run_again(pipeline, self.integration_key)

        self.assertEqual(len(self.tracker.issues), 1)
        self.assertEqual(self._runs(pipeline)[-1]["status"], "performed")

    def test_a_run_requested_by_an_operator_who_lost_the_right_to_run_it_is_skipped(self):
        pipeline = self._pipeline("pipe-demoted")
        self._finding("Path traversal")
        pipeline = self._finish(pipeline)
        with patch.object(run_pipeline_action, "delay"):
            self._run_again(pipeline, self.integration_key)
        self.user.is_superuser = False
        self.user.save(update_fields=["is_superuser"])

        run_pipeline_action.run(pipeline.id, f"{self.integration_key}#2")

        pipeline.refresh_from_db()
        self.assertEqual(self.tracker.issues, [])
        self.assertEqual(
            (self._runs(pipeline)[-1]["status"], self._runs(pipeline)[-1]["detail"]),
            ("skipped", "The operator who requested this run may no longer run it."),
        )

    def test_a_provider_enabled_after_the_pipeline_finished_can_be_run_on_it(self):
        self.settings.enabled = False
        self.settings.save()
        pipeline = self._pipeline("pipe-late")
        make_ai_finding_response(pipeline, self._finding("SQL Injection"))
        pipeline = self._finish(pipeline)
        self.settings.enabled = True
        self.settings.save()

        self._run_again(pipeline, self.integration_key)

        self.assertEqual(len(self.tracker.issues), 1)
        self.assertEqual(self._runs(pipeline)[0]["key"], self.integration_key)

    def test_the_pipeline_page_offers_to_run_the_ticket_action_again(self):
        pipeline = self._pipeline("pipe-page")
        self._finding("Path traversal")
        pipeline = self._finish(pipeline)
        self.login_as_superuser()

        response = self.client.get(reverse("aist:pipeline_detail", kwargs={"pipeline_id": pipeline.id}))

        self.assertContains(response, "None of the 1 eligible findings has an AI verdict yet.")
        self.assertContains(response, f'name="key" value="{self.integration_key}"')

    def test_the_backlog_command_files_the_organizations_triaged_and_dynamic_findings_only(self):
        sast_pipeline = self._pipeline("pipe-backlog-sast", status=AISTStatus.FINISHED)
        confirmed = self._finding("SQL Injection")
        make_ai_finding_response(sast_pipeline, confirmed)
        self._finding("Untriaged")
        dynamic = self._finding("Reflected XSS", severity="Medium", test=self._scan(DAST_SCAN_TYPE))
        other_engagement = Engagement.objects.create(
            name="other scan", target_start=timezone.now(), target_end=timezone.now(), product=self.other_product,
        )
        self._finding("Reflected XSS", test=self._scan(DAST_SCAN_TYPE, other_engagement))

        dry_run = StringIO()
        call_command("file_finding_tickets", str(self.provider.pk), "--dry-run", stdout=dry_run)

        self.assertIn("2 findings to file; left out without an AI verdict: 1.", dry_run.getvalue())
        self.assertIn(f"finding {confirmed.id} [sast, priority Major] [Test Product] SQL Injection", dry_run.getvalue())
        self.assertIn(
            f"finding {dynamic.id} [dast, priority tracker default] [Test Product] Reflected XSS", dry_run.getvalue(),
        )
        self.assertEqual(self.tracker.issues, [])

        call_command("file_finding_tickets", str(self.provider.pk), stdout=StringIO())

        filed = {issue["draft"].description.splitlines()[0]: issue["draft"].labels for issue in self.tracker.issues}
        self.assertEqual(
            filed,
            {f"AIST finding {confirmed.id}": ("aist", "sast"), f"AIST finding {dynamic.id}": ("aist", "dast")},
        )


class FilingLockTests(TransactionTestCase):

    """Two filings through one provider at once: the second waits for the first and finds the ticket it filed."""

    def setUp(self):
        product_type = Product_Type.objects.create(name="Filing lock")
        sla = SLA_Configuration.objects.create(name="Filing lock SLA")
        product = Product.objects.create(
            name="Lock Product", description="desc", prod_type=product_type, sla_configuration_id=sla.id,
        )
        organization = Organization.objects.create(name="Lock Org", product_type=product_type)
        self.provider = WorkItemProvider.objects.create(
            organization=organization, provider_type=WorkItemProviderType.JIRA, name="Jira", base_url="https://tracker.example",
        )
        TicketCreationSettings.objects.create(
            provider=self.provider, enabled=True, project_key=PROJECT_KEY, issue_type=ISSUE_TYPE,
        )
        engagement = Engagement.objects.create(
            name="scan", target_start=timezone.now(), target_end=timezone.now(), product=product,
        )
        test = Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=Test_Type.objects.get_or_create(name="Semgrep JSON Report")[0],
        )
        reporter = get_user_model().objects.create_user(username="lock-reporter", email="lock@example.test")
        self.finding = Finding.objects.create(
            test=test, title="SQL Injection", severity="High", date=timezone.now(), reporter=reporter,
        )
        self.tracker = InMemoryTracker()
        self.first_create_started = Event()
        self.release_first_create = Event()
        create_issue = self.tracker.create_issue

        def create_issue_held_open(*args):
            if not self.first_create_started.is_set():
                self.first_create_started.set()
                self.release_first_create.wait(timeout=10)
            return create_issue(*args)

        self.tracker.create_issue = create_issue_held_open
        backend = patch("aist.work_items.backends.registry.get_backend", return_value=self.tracker)
        backend.start()
        self.addCleanup(backend.stop)

    def _file(self):
        close_old_connections()
        try:
            provider = ticket_filing_providers().get(pk=self.provider.pk)
            return file_tickets(provider, filing_candidates(Finding.objects.filter(pk=self.finding.pk), FilingPolicy.AS_IS))
        finally:
            close_old_connections()

    def _second_filing_waits_for_the_lock(self) -> bool:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
                if cursor.fetchone()[0]:
                    return True
            time.sleep(0.05)
        return False

    def test_a_filing_that_starts_while_another_is_filing_finds_its_ticket_instead_of_filing_again(self):
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self._file)
            while not self.first_create_started.wait(timeout=0.05):
                if first.done():
                    first.result()
                    self.fail("The first filing ended without filing a ticket.")
            second = pool.submit(self._file)
            self.assertTrue(self._second_filing_waits_for_the_lock())
            self.release_first_create.set()
            results = [first.result(timeout=20), second.result(timeout=20)]

        self.assertEqual(len(self.tracker.issues), 1)
        self.assertEqual([(len(result.created), result.already_filed) for result in results], [(1, 0), (0, 1)])


class TicketCreationSettingsApiTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.organization = Organization.objects.create(name="Settings Org", product_type=self.prod_type)
        self.jira = WorkItemProvider.objects.create(
            organization=self.organization, provider_type=WorkItemProviderType.JIRA, name="Jira",
        )

    def _patch(self, provider: WorkItemProvider, payload: dict):
        return self.client.patch(
            reverse("aist_api:work_item_provider_detail", kwargs={"provider_id": provider.pk}), payload, format="json",
        )

    def test_a_provider_creates_no_tickets_until_it_is_told_to(self):
        response = self.client.get(reverse("aist_api:work_item_provider_detail", kwargs={"provider_id": self.jira.pk}))

        self.assertTrue(response.data["can_create_tickets"])
        self.assertEqual(
            response.data["ticket_creation"],
            {
                "enabled": False,
                "project_key": "",
                "issue_type": "",
                "priority_by_severity": {},
                "link_created_tickets": False,
            },
        )

    def test_ticket_creation_is_saved_with_its_project_issue_type_and_priorities(self):
        response = self._patch(
            self.jira,
            {"ticket_creation": {
                "enabled": True,
                "project_key": PROJECT_KEY,
                "issue_type": ISSUE_TYPE,
                "priority_by_severity": {"Critical": "Highest", "Info": ""},
            }},
        )

        self.assertEqual(response.status_code, 200, response.data)
        stored = TicketCreationSettings.objects.get(provider=self.jira)
        self.assertEqual(
            (stored.enabled, stored.project_key, stored.issue_type, stored.link_created_tickets),
            (True, PROJECT_KEY, ISSUE_TYPE, False),
        )
        self.assertEqual(stored.priority_by_severity, {"Critical": "Highest"})

    def test_a_priority_can_be_set_only_for_a_finding_severity(self):
        response = self._patch(
            self.jira,
            {"ticket_creation": {
                "enabled": True, "project_key": PROJECT_KEY, "issue_type": "Bug", "priority_by_severity": {"Urgent": "Highest"},
            }},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TicketCreationSettings.objects.filter(provider=self.jira).exists())

    def test_ticket_creation_needs_a_project_and_an_issue_type(self):
        response = self._patch(self.jira, {"ticket_creation": {"enabled": True, "project_key": PROJECT_KEY}})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TicketCreationSettings.objects.filter(provider=self.jira, enabled=True).exists())

    def test_a_project_key_must_look_like_one(self):
        response = self._patch(
            self.jira, {"ticket_creation": {"enabled": True, "project_key": 'SEC" OR project = X', "issue_type": "Bug"}},
        )

        self.assertEqual(response.status_code, 400)

    def test_a_provider_type_that_cannot_create_issues_cannot_enable_it(self):
        github = WorkItemProvider.objects.create(
            organization=self.organization, provider_type=WorkItemProviderType.GITHUB, name="GitHub",
        )

        response = self._patch(github, {"ticket_creation": {"enabled": True, "project_key": PROJECT_KEY, "issue_type": "Bug"}})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.client.get(
            reverse("aist_api:work_item_provider_detail", kwargs={"provider_id": github.pk}),
        ).data["can_create_tickets"])

    def test_a_provider_filing_tickets_cannot_change_to_a_type_that_cannot(self):
        TicketCreationSettings.objects.create(provider=self.jira, enabled=True, project_key=PROJECT_KEY, issue_type="Bug")

        response = self._patch(self.jira, {"provider_type": WorkItemProviderType.GITHUB})

        self.assertEqual(response.status_code, 400)
        self.jira.refresh_from_db()
        self.assertEqual(self.jira.provider_type, WorkItemProviderType.JIRA)

    def test_a_provider_of_another_organization_cannot_be_configured(self):
        other_organization = Organization.objects.create(name="Foreign Org", product_type=Product_Type.objects.create(name="Foreign PT"))
        foreign = WorkItemProvider.objects.create(
            organization=other_organization, provider_type=WorkItemProviderType.JIRA, name="Foreign Jira",
        )

        response = self._patch(foreign, {"ticket_creation": {"enabled": True, "project_key": PROJECT_KEY, "issue_type": "Bug"}})

        self.assertIn(response.status_code, {403, 404})
        self.assertFalse(TicketCreationSettings.objects.filter(provider=foreign).exists())


class JiraBackendTestCase(AISTApiBase):

    """A Jira provider whose client is a double, so tests state what Jira answers."""

    def setUp(self):
        super().setUp()
        self.organization = Organization.objects.create(name="Jira Org", product_type=self.prod_type)
        self.provider = WorkItemProvider.objects.create(
            organization=self.organization,
            provider_type=WorkItemProviderType.JIRA,
            name="Jira",
            base_url="https://jira.example",
            api_token=secrets.token_urlsafe(),
        )
        self.jira_client = MagicMock()
        patcher = patch.object(JiraBackend, "_build_client", return_value=self.jira_client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def jira_offers(self, issue_types: dict[str, str], create_fields: list[dict]):
        """Jira lists ``issue_types`` (name → id) for the project, each with the create-screen ``create_fields``."""
        self.jira_client.issue_types_for_project.return_value = [
            SimpleNamespace(name=name, id=type_id) for name, type_id in issue_types.items()
        ]
        self.jira_client.find.return_value = MagicMock(raw={"total": len(create_fields), "fields": create_fields})


class JiraIssueFilingTests(JiraBackendTestCase):

    """The Jira backend's side of filing: the fields a ticket is filed with and exact marker matching."""

    def setUp(self):
        super().setUp()
        self.backend = JiraBackend(self.provider)

    @staticmethod
    def _issue(key: str, description):
        issue = MagicMock(id=key.split("-")[1], key=key, fields=MagicMock(description=description))
        issue.permalink.return_value = f"https://jira.example/browse/{key}"
        return issue

    def test_only_an_exact_marker_line_counts_as_an_existing_ticket(self):
        self.jira_client.search_issues.return_value = [
            self._issue("APPSEC-1", "AIST finding 123\nhttps://aist.example/findings/123"),
            self._issue("APPSEC-2", "AIST finding 12\nhttps://aist.example/findings/12"),
        ]

        found = self.backend.find_issues_by_marker(PROJECT_KEY, ["AIST finding 12", "AIST finding 99"])

        self.assertEqual({marker: ref.external_key for marker, ref in found.items()}, {"AIST finding 12": "APPSEC-2"})
        jql = self.jira_client.search_issues.call_args.args[0]
        self.assertEqual(jql, 'project = "APPSEC" AND (text ~ "\\"AIST finding 12\\"" OR text ~ "\\"AIST finding 99\\"")')

    def test_the_chosen_priority_and_labels_are_filed_when_the_create_screen_has_them(self):
        self.jira_client.create_issue.return_value = self._issue("APPSEC-1", "")
        with_both = IssueTypeFields(settable=frozenset({"priority", "labels"}), priorities=("Blocker", "Major"))

        ref = self.backend.create_issue(
            PROJECT_KEY, ISSUE_TYPE, IssueDraft(summary="s", description="d", priority="Blocker", labels=("aist", "sast")), with_both,
        )
        self.backend.create_issue(
            PROJECT_KEY, ISSUE_TYPE, IssueDraft(summary="s", description="d", priority=None, labels=("aist", "dast")), with_both,
        )

        prioritised, defaulted = (call.kwargs["fields"] for call in self.jira_client.create_issue.call_args_list)
        self.assertEqual(prioritised["priority"], {"name": "Blocker"})
        self.assertEqual(prioritised["issuetype"], {"name": ISSUE_TYPE})
        self.assertEqual(prioritised["labels"], ["aist", "sast"])
        self.assertNotIn("priority", defaulted)
        self.assertEqual((ref.external_key, ref.external_url), ("APPSEC-1", "https://jira.example/browse/APPSEC-1"))

    def test_fields_the_create_screen_lacks_are_not_sent(self):
        self.jira_client.create_issue.return_value = self._issue("APPSEC-1", "")

        self.backend.create_issue(
            PROJECT_KEY,
            ISSUE_TYPE,
            IssueDraft(summary="s", description="d", priority="Blocker", labels=("aist", "sast")),
            IssueTypeFields(settable=frozenset({"summary", "description"}), priorities=None),
        )

        fields = self.jira_client.create_issue.call_args.kwargs["fields"]
        self.assertNotIn("priority", fields)
        self.assertNotIn("labels", fields)

    def test_the_fields_of_an_issue_type_are_read_from_its_create_metadata(self):
        self.jira_offers(
            {"Bug": "10011", ISSUE_TYPE: "10010"},
            [{"fieldId": "summary"}, {"fieldId": "priority", "allowedValues": [{"name": "Highest"}, {"name": "Medium"}]}],
        )

        fields = self.backend.issue_type_fields(PROJECT_KEY, "10010")

        self.assertEqual(fields, IssueTypeFields(settable=frozenset({"summary", "priority"}), priorities=("Highest", "Medium")))
        resource, ids = self.jira_client.find.call_args.args
        self.assertEqual(resource.format(*ids), "issue/createmeta/APPSEC/issuetypes/10010?startAt=0&maxResults=100")

    def test_an_issue_type_whose_create_screen_has_no_priority_takes_none(self):
        self.jira_client.find.return_value = MagicMock(raw={"total": 1, "values": [{"fieldId": "summary"}]})

        self.assertIsNone(self.backend.issue_type_fields(PROJECT_KEY, "10003").priorities)


class ProviderValidationTests(JiraBackendTestCase):

    """Validating a ticket-filing provider checks its project, issue type and priorities against what Jira offers."""

    def setUp(self):
        super().setUp()
        TicketCreationSettings.objects.create(
            provider=self.provider,
            enabled=True,
            project_key=PROJECT_KEY,
            issue_type=ISSUE_TYPE,
            priority_by_severity={"Critical": "Blocker", "High": "Major"},
        )

    def test_a_provider_whose_project_offers_its_issue_type_and_priorities_is_valid(self):
        self.jira_offers(
            {ISSUE_TYPE: "10010"},
            [{"fieldId": "priority", "allowedValues": [{"name": "Blocker"}, {"name": "Major"}, {"name": "Minor"}]}],
        )

        self.assertEqual(validate_provider(self.provider), (True, ""))

    def test_validation_names_a_priority_the_issue_type_does_not_offer(self):
        self.jira_offers({ISSUE_TYPE: "10010"}, [{"fieldId": "priority", "allowedValues": [{"name": "Blocker"}]}])

        self.assertEqual(validate_provider(self.provider), (False, f"Issue type '{ISSUE_TYPE}' has no priority Major."))

    def test_validation_names_an_issue_type_whose_create_screen_has_no_priority(self):
        self.jira_offers({ISSUE_TYPE: "10010"}, [{"fieldId": "summary"}])

        self.assertEqual(
            validate_provider(self.provider), (False, f"Issue type '{ISSUE_TYPE}' cannot be given a priority."),
        )

    def test_validation_names_an_issue_type_the_project_does_not_have(self):
        self.jira_offers({"Bug": "10011"}, [])

        self.assertEqual(
            validate_provider(self.provider), (False, f"Project '{PROJECT_KEY}' has no issue type '{ISSUE_TYPE}'."),
        )


class TicketOptionsListingTests(JiraBackendTestCase):

    """An organization manager picks the ticket issue type and priorities from the ones the tracker offers."""

    def _request(self, provider: WorkItemProvider, project_key: str, issue_type: str = ""):
        """POST the listing request; its task runs inline. Returns the response and the task's result, if it ran."""
        task = list_work_item_provider_ticket_options
        ran = []

        def run_inline(*args):
            ran.append(task.apply(args=args))
            return ran[-1]

        with patch.object(task, "delay", side_effect=run_inline):
            response = self.client.post(
                reverse("aist_api:work_item_provider_ticket_options", kwargs={"provider_id": provider.pk}),
                {"project_key": project_key, "issue_type": issue_type},
                format="json",
            )
        return response, (ran[0] if ran else None)

    def _list(self, provider: WorkItemProvider, project_key: str, issue_type: str = "") -> dict:
        """Request the listing and poll it until done, as the integration form does."""
        response, result = self._request(provider, project_key, issue_type)
        self.assertEqual(response.status_code, 202, response.data)
        with patch("aist.task_reports.AsyncResult", return_value=result):
            polled = self.client.get(
                reverse(
                    "aist_api:work_item_provider_ticket_options_status",
                    kwargs={"provider_id": provider.pk, "task_id": response.data["task_id"]},
                ),
            )
        return polled.data

    def test_the_issue_types_jira_lists_for_the_project_are_offered(self):
        self.jira_offers({"Bug": "10011", ISSUE_TYPE: "10010"}, [])

        listing = self._list(self.provider, PROJECT_KEY)

        self.assertEqual(
            listing,
            {
                "state": "SUCCESS",
                "done": True,
                "issue_types": ["Bug", ISSUE_TYPE],
                "priorities_for": "",
                "priorities": [],
                "priority_settable": False,
                "detail": "",
            },
        )
        self.jira_client.issue_types_for_project.assert_called_once_with(PROJECT_KEY)

    def test_the_priorities_jira_offers_for_the_chosen_issue_type_are_offered(self):
        self.jira_offers(
            {"Bug": "10011", ISSUE_TYPE: "10010"},
            [{"fieldId": "priority", "allowedValues": [{"name": "Blocker"}, {"name": "Major"}]}],
        )

        listing = self._list(self.provider, PROJECT_KEY, ISSUE_TYPE)

        self.assertEqual(
            (listing["priorities_for"], listing["priorities"], listing["priority_settable"]),
            (ISSUE_TYPE, ["Blocker", "Major"], True),
        )

    def test_a_project_jira_does_not_know_is_reported_without_jiras_response(self):
        self.jira_client.issue_types_for_project.side_effect = JIRAError(
            status_code=404, text="No project could be found with key 'NOPE'.",
        )

        listing = self._list(self.provider, "NOPE")

        self.assertEqual(
            (listing["state"], listing["issue_types"], listing["detail"]),
            ("SUCCESS", [], "Jira project 'NOPE' is not available (HTTP 404)."),
        )

    def test_a_value_that_is_not_a_project_key_is_never_sent_to_jira(self):
        response, ran = self._request(self.provider, 'SEC" OR project = X')

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(ran)
        self.jira_client.issue_types_for_project.assert_not_called()

    def test_a_provider_that_files_no_tickets_lists_no_issue_types(self):
        github = WorkItemProvider.objects.create(
            organization=self.organization, provider_type=WorkItemProviderType.GITHUB, name="GitHub",
        )

        response, ran = self._request(github, PROJECT_KEY)

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(ran)

    def test_the_issue_types_of_another_organizations_provider_cannot_be_listed(self):
        other_organization = Organization.objects.create(
            name="Foreign Listing Org", product_type=Product_Type.objects.create(name="Foreign Listing PT"),
        )
        foreign = WorkItemProvider.objects.create(
            organization=other_organization,
            provider_type=WorkItemProviderType.JIRA,
            name="Foreign Jira",
            base_url="https://jira.example",
            api_token=secrets.token_urlsafe(),
        )

        response, ran = self._request(foreign, PROJECT_KEY)

        self.assertIn(response.status_code, {403, 404})
        self.assertIsNone(ran)
        self.jira_client.issue_types_for_project.assert_not_called()
