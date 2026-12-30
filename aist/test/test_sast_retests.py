"""Re-testing SAST findings: the same analyzer runs again, and the finding history says what it repeated."""

from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.db import transaction
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from dojo.models import DojoMeta, Finding, Test, Test_Type

from aist.dedupe.evolution import AIST_LHASH_META_NAME, run_evolution_dedup
from aist.dedupe.marking import mark_duplicate
from aist.launch_data import PipelineLaunchData
from aist.models import (
    AISTPipeline,
    AISTProjectVersion,
    AISTStatus,
    AISTTestMeta,
    Organization,
    PipelineExecutionType,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
    VersionType,
)
from aist.pipeline_args import PipelineArguments
from aist.services.finding_retests import RetestChoice, RetestRequestError
from aist.services.retest_sources import retest_source
from aist.tasks.finding_retests import answer_retest
from aist.test.pipeline_execution_helpers import SastWorkerTestMixin
from aist.test.test_api import AISTApiBase
from aist.utils.bridge_client_factory import BridgeSessionResult
from aist.utils.pipeline import set_pipeline_status

SEMGREP = "semgrep Semgrep JSON Report"
SNYK = "snyk Snyk Code Scan"
MODEL = "claude-full-security Claude Full Security"
FIXED_IN = "b" * 40


class SastRetestTestCase(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.user.is_superuser = self.user.is_staff = True
        self.user.save()
        Organization.objects.create(name="Owner", product_type=self.prod_type)
        self.browser = Client()
        self.browser.force_login(self.user)
        self.fixed = AISTProjectVersion.objects.create(
            project=self.project, version_type=VersionType.GIT_HASH, version=FIXED_IN)
        answer = patch("aist.celery_signals.answer_retest.delay", side_effect=answer_retest)
        self.answered = answer.start()
        self.addCleanup(answer.stop)
        self.source = self.pipeline("scan", {
            "project_version": self.pv.pk, "analyzers": ["semgrep", "snyk"], "selected_languages": ["python"],
        })

    def pipeline(self, pipeline_id, params, *, version=None, retest=None):
        launch_data = PipelineLaunchData({"analyzer_outcomes": [
            {"name": name, "status": "success"} for name in ("semgrep", "snyk")]})
        if retest is not None:
            launch_data.retest = retest
        pipeline = AISTPipeline.objects.create(
            id=pipeline_id, project=self.project, project_version=version or self.pv,
            execution_type=PipelineExecutionType.SAST, status=AISTStatus.UPLOADING_RESULTS,
            launch_data=launch_data.as_dict())
        # The history dates an event by its transaction, which here is the whole test's.
        AISTPipeline.objects.filter(pk=pipeline.pk).update(created=timezone.now() - timedelta(hours=1))
        PipelineLaunchRequest.objects.create(
            project=self.project, pipeline=pipeline, requester=self.user, execution_type=PipelineExecutionType.SAST,
            state=PipelineLaunchRequestState.DISPATCHED,
            params_snapshot=PipelineArguments.normalize_params(project=self.project, raw_params=params),
            initial_launch_data_snapshot=launch_data.as_dict())
        return pipeline

    def imported(self, pipeline, title, *, line=None, deduplicated=True, rule="sql-injection", path="src/orders.py"):
        """The Test an analyzer's report was imported into, with one finding on ``line``."""
        engagement = self.product.engagement_set.first() or self.product.engagement_set.create(
            name="SAST", target_start=timezone.now(), target_end=timezone.now())
        test = Test.objects.create(
            engagement=engagement, title=title, target_start=timezone.now(), target_end=timezone.now(),
            test_type=Test_Type.objects.get_or_create(name="Semgrep JSON Report")[0])
        AISTTestMeta.objects.update_or_create(test=test, defaults={"deduplication_complete": deduplicated})
        pipeline.tests.add(test)
        return None if line is None else Finding.objects.create(
            test=test, title="SQL injection", severity="High", reporter=self.user, active=True,
            file_path=path, line=line, vuln_id_from_tool=rule)

    def retest(self, *findings, pipeline_id="retest"):
        source = retest_source(self.source)
        request = source.request([RetestChoice(finding.pk) for finding in findings])
        arguments = source.arguments(request, self.fixed)
        return self.pipeline(
            pipeline_id, arguments.payload.normalize_params(
                project=self.project, raw_params={
                    "project_id": self.project.pk, "project_version": self.fixed.pk, "selected_languages": ["python"],
                    "analyzers": arguments.payload.selected_analyzers,
                }),
            version=self.fixed, retest=request)

    def reach(self, pipeline, *statuses):
        for status in statuses:
            with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
                set_pipeline_status(pipeline, status)

    def deduplicated(self, pipeline):
        self.reach(pipeline, AISTStatus.WAITING_DEDUPLICATION_TO_FINISH, AISTStatus.FINDING_POSTPROCESSING)

    def settled(self, finding):
        finding = Finding.objects.get(pk=finding.pk)
        [record] = finding.aist_retests.all()
        return finding, record.outcome, record.note.entry


class SastRetestAnswerTests(SastRetestTestCase):
    def test_a_defect_the_analyzer_reports_again_stays_open_after_its_repeat_is_deleted(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        repeat = self.imported(run, SEMGREP, line=14)
        mark_duplicate(repeat, found)
        repeat.delete()

        self.deduplicated(run)

        finding, outcome, note = self.settled(found)
        self.assertEqual((finding.active, outcome), (True, "open"))
        for part in ("semgrep", "src/orders.py:14", "sql-injection", FIXED_IN, run.pk):
            self.assertIn(part, note)

    def test_a_defect_the_analyzer_no_longer_reports_is_closed_and_a_new_one_is_kept(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        new = self.imported(run, SEMGREP, line=99, rule="hardcoded-secret")

        self.deduplicated(run)

        finding, outcome, note = self.settled(found)
        self.assertEqual((finding.active, finding.is_mitigated, outcome), (False, True, "fixed"))
        self.assertIn("src/orders.py:10", note)
        self.assertTrue(Finding.objects.get(pk=new.pk).active)

    def test_a_defect_in_any_file_name_is_answered_where_it_was_found(self):
        paths = ("setup_env.py", "my file.py", "[id].tsx", "Main.java")
        found = [self.imported(self.source, SEMGREP, line=3, path=path) for path in paths]
        run = self.retest(*found)
        self.imported(run, SEMGREP)

        self.deduplicated(run)

        for path, defect in zip(paths, found, strict=True):
            with self.subTest(path=path):
                _finding, outcome, note = self.settled(defect)
                self.assertEqual(outcome, "fixed")
                self.assertIn(f" on {path}:3 ", note)

    def test_the_same_rule_elsewhere_in_the_file_leaves_the_defect_open_and_is_named(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        moved = self.imported(run, SEMGREP, line=99)

        self.deduplicated(run)

        finding, outcome, note = self.settled(found)
        self.assertEqual((finding.active, outcome), (True, "inconclusive"))
        self.assertIn("src/orders.py:99", note)
        self.assertTrue(Finding.objects.get(pk=moved.pk).active)

    def test_two_defects_on_identical_lines_both_stay_open_when_both_lines_moved(self):
        found = [self.imported(self.source, SEMGREP, line=line) for line in (10, 20)]
        run = self.retest(*found)
        repeats = [self.imported(run, SEMGREP, line=line) for line in (14, 24)]
        for finding in (*found, *repeats):
            DojoMeta.objects.create(finding=finding, name=AIST_LHASH_META_NAME, value="cursor.execute(query)"[:16])
        run_evolution_dedup(pipeline_id=run.pk, test_ids=[repeat.test_id for repeat in repeats])
        Finding.objects.filter(pk__in=[repeat.pk for repeat in repeats], duplicate=True).delete()

        self.deduplicated(run)

        settled = [self.settled(finding) for finding in found]
        self.assertEqual([finding.active for finding, _outcome, _note in settled], [True, True])
        self.assertEqual([outcome for _finding, outcome, _note in settled], ["open", "inconclusive"])

    def test_a_defect_whose_repeat_was_credited_to_a_dismissed_one_stays_open(self):
        dismissed, found = (self.imported(self.source, SEMGREP, line=line) for line in (10, 20))
        Finding.objects.filter(pk=dismissed.pk).update(active=False, false_p=True)
        run = self.retest(found)
        repeat = self.imported(run, SEMGREP, line=14)
        for finding in (dismissed, found, repeat):
            DojoMeta.objects.create(finding=finding, name=AIST_LHASH_META_NAME, value="cursor.execute(query)"[:16])
        run_evolution_dedup(pipeline_id=run.pk, test_ids=[repeat.test_id])
        self.assertEqual(Finding.objects.get(pk=repeat.pk).duplicate_finding_id, dismissed.pk)

        self.deduplicated(run)

        finding, outcome, note = self.settled(found)
        self.assertEqual((finding.active, outcome), (True, "inconclusive"))
        self.assertIn("src/orders.py:14", note)

    def test_a_clean_report_without_findings_closes_the_defect_when_the_run_ends(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        self.imported(run, SEMGREP, deduplicated=False)

        self.reach(run, AISTStatus.FINISHED)

        self.assertEqual(self.settled(found)[1], "fixed")

    def test_another_file_semgrep_gave_up_on_does_not_cast_doubt_on_a_fix(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        self.imported(run, SEMGREP)
        AISTPipeline.objects.filter(pk=run.pk).update(launch_data={"analyzer_outcomes": [
            {"name": "semgrep", "status": "success", "files_given_up_on": ["src/invoices.py"]}]})

        self.reach(run, AISTStatus.FINISHED)

        self.assertEqual(self.settled(found)[1], "fixed")

    def test_a_run_that_proves_nothing_leaves_the_defect_open_and_says_why(self):
        def failed(run):
            self.imported(run, SEMGREP, line=99)
            data = PipelineLaunchData(run.launch_data)
            data.add_analyzer_degraded_reasons([
                {"source": "analyzer:semgrep", "code": "timeout", "message": "ran out of time"}])
            AISTPipeline.objects.filter(pk=run.pk).update(launch_data=data.as_dict())

        def crashed(run):
            self.imported(run, SEMGREP)
            AISTPipeline.objects.filter(pk=run.pk).update(launch_data={
                "analyzer_outcomes": [{"name": "semgrep", "status": "failed", "degraded": False}]})

        def stopped(run):
            self.imported(run, SEMGREP, line=99, deduplicated=False)

        def excluded(run):
            self.imported(run, SEMGREP)
            self.project.profile = {"paths": {"exclude": ["/src/"]}}
            self.project.save()

        def gave_up(run):
            self.imported(run, SEMGREP)
            AISTPipeline.objects.filter(pk=run.pk).update(launch_data={"analyzer_outcomes": [
                {"name": "semgrep", "status": "success", "files_given_up_on": ["src/orders.py"]}]})

        cases = {
            "could not fully analyse": (gave_up, AISTStatus.FINISHED),
            "ran out of time": (failed, AISTStatus.FINISHED),
            "left no report": (lambda _run: None, AISTStatus.FINISHED),
            "ended as failed": (crashed, AISTStatus.FINISHED),
            "src/orders.py:99": (stopped, AISTStatus.FINISHED),
            "excludes this file": (excluded, AISTStatus.FINISHED),
        }
        for number, (reason, (happens, ends)) in enumerate(cases.items()):
            with self.subTest(reason):
                found = self.imported(self.source, SEMGREP, line=10 + number)
                run = self.retest(found, pipeline_id=f"retest-{number}")
                happens(run)
                self.reach(run, ends)
                finding, outcome, note = self.settled(found)
                self.assertEqual((finding.active, outcome), (True, "inconclusive"))
                self.assertIn(reason, note)

    def test_the_answer_is_given_once_when_the_run_goes_on_after_deduplication(self):
        found = self.imported(self.source, SEMGREP, line=10)
        run = self.retest(found)
        self.imported(run, SEMGREP, line=99, rule="hardcoded-secret")

        self.deduplicated(run)
        self.reach(run, AISTStatus.FINISHED)

        self.assertEqual(self.settled(found)[1], "fixed")

    def test_an_ordinary_scan_settles_nothing(self):
        found = self.imported(self.source, SEMGREP, line=10)
        scan = self.pipeline("next-scan", {"project_version": self.fixed.pk, "analyzers": ["semgrep"]})
        self.imported(scan, SEMGREP)

        self.reach(scan, AISTStatus.FINISHED)

        self.answered.assert_not_called()
        found.refresh_from_db()
        self.assertTrue(found.active)
        self.assertFalse(found.notes.exists())


class SastRetestLaunchTests(SastRetestTestCase):
    def test_only_the_analyzers_that_found_the_chosen_defects_run_on_the_version_with_the_fix(self):
        found = self.imported(self.source, SNYK, line=10)
        self.imported(self.source, SEMGREP, line=20)

        response = self.browser.post(
            reverse("aist_admin_api:findings_retest"),
            {"findings": [{"finding": found.pk}], "trigger_project_version": self.fixed.pk},
            content_type="application/json")

        self.assertEqual(response.status_code, 202, response.content)
        launch = PipelineLaunchRequest.objects.get(pk=response.json()["id"])
        self.assertEqual(launch.execution_type, PipelineExecutionType.SAST)
        self.assertEqual(launch.params_snapshot["analyzers"], ["snyk"])
        self.assertEqual(launch.params_snapshot["project_version"]["id"], self.fixed.pk)
        self.assertEqual(
            [row.finding for row in PipelineLaunchData(launch.initial_launch_data_snapshot).retest.subjects],
            [found.pk])

    def test_defects_of_different_versions_are_not_checked_on_one_of_them(self):
        old = self.imported(self.source, SEMGREP, line=10)
        later = self.pipeline("later-scan", {
            "project_version": self.fixed.pk, "analyzers": ["semgrep"], "selected_languages": ["python"],
        }, version=self.fixed)
        new = self.imported(later, SEMGREP, line=30)
        source = retest_source(later)

        with self.assertRaises(RetestRequestError):
            source.arguments(source.request([RetestChoice(old.pk), RetestChoice(new.pk)]))

        self.assertEqual(source.source_version(source.request([RetestChoice(new.pk)])), FIXED_IN)

    def test_an_address_means_nothing_in_the_source(self):
        found = self.imported(self.source, SEMGREP, line=10)
        with self.assertRaisesRegex(RetestRequestError, "no address"):
            retest_source(self.source).request([RetestChoice(found.pk, addresses=["https://a.example.test"])])


class _FakeAgent:

    """A bridge whose agent answers from ``statuses``; a finding it lacks is left out of the answer file."""

    def __init__(self, statuses, *, fails=False, unusable=()):
        self.statuses, self.fails, self.unusable = statuses, fails, list(unusable)
        self.sessions, self.models = [], []

    def analyze_sync(self, *, skill_name, project_id, source_path, extra_args, model=""):
        args = dict(part.split("=", 1) for part in extra_args.split(" "))
        directory = Path(args["output_path"])
        asked = json.loads((directory / args["findings_filename"]).read_text())
        self.sessions.append((skill_name, asked))
        self.models.append(model)
        if self.fails:
            return BridgeSessionResult(status="error", detail="401: rejected token sk-ant-not-for-readers")
        (directory / args["result_filename"]).write_text(json.dumps({"answers": [
            *self.unusable,
            *({"finding": row["finding"], "status": self.statuses[row["finding"]],
             "explanation": f"How to check: open {row['file_path']}:{row['line']}."}
              for row in asked if row["finding"] in self.statuses),
        ]}))
        return BridgeSessionResult(status="success")


class AgentRetestTests(SastWorkerTestMixin, SastRetestTestCase):
    def run_with(self, agent, *findings, pipeline_id="retest"):
        output = tempfile.TemporaryDirectory()
        self.addCleanup(output.cleanup)
        run = self.retest(*findings, pipeline_id=pipeline_id)
        with self.captureOnCommitCallbacks(execute=True):
            return self.run_sast(
                run, project_version=self.fixed, launch_data={"output_dir": output.name}, upload_results=[],
                extra_patches=[patch("aist.tasks.sast_execution.build_bridge_client_from_settings", return_value=agent)],
                async_user=self.user, launch_params={"analyzers": ["claude-full-security"]})

    def test_the_agent_is_asked_about_the_finding_and_its_search_is_not_repeated(self):
        gone, left = (self.imported(self.source, MODEL, line=line) for line in (10, 20))
        agent = _FakeAgent({gone.pk: "fixed", left.pk: "open"})

        ran = self.run_with(agent, gone, left)

        [(skill, asked)] = agent.sessions
        self.assertEqual((skill, [row["finding"] for row in asked]), ("aist-finding-retest", [gone.pk, left.pk]))
        self.assertEqual(agent.models, ["opus"])
        self.assertIsNone(ran.execute.call_args.args[1].runtime_arguments.bridge_client)
        finding, outcome, note = self.settled(gone)
        self.assertEqual((finding.active, outcome), (False, "fixed"))
        self.assertIn("src/orders.py:10", note)
        finding, outcome, _note = self.settled(left)
        self.assertEqual((finding.active, outcome), (True, "open"))

    @override_settings(AIST_LOCAL_TRIAGE_BATCH_SIZE=2)
    def test_many_findings_are_asked_about_in_triage_sized_sessions(self):
        findings = [self.imported(self.source, MODEL, line=line) for line in range(1, 6)]
        agent = _FakeAgent({finding.pk: "fixed" for finding in findings})

        self.run_with(agent, *findings)

        self.assertEqual([len(asked) for _skill, asked in agent.sessions], [2, 2, 1])
        self.assertEqual([self.settled(finding)[1] for finding in findings], ["fixed"] * 5)

    def test_a_finding_the_agent_did_not_answer_stays_open_with_the_reason(self):
        agents = {"error": _FakeAgent({}, fails=True), "success": _FakeAgent({})}
        for name, agent in agents.items():
            with self.subTest(name):
                found = self.imported(self.source, MODEL, line=10)
                self.run_with(agent, found, pipeline_id=name)
                finding, outcome, note = self.settled(found)
                self.assertEqual((finding.active, outcome), (True, "inconclusive"))
                self.assertIn(f"ended as `{name}`", note)
                self.assertNotIn("sk-ant", note)

    def test_an_unusable_answer_costs_only_its_own_finding(self):
        listed, blank, answered = (self.imported(self.source, MODEL, line=line) for line in (10, 20, 30))
        agent = _FakeAgent({answered.pk: "fixed"}, unusable=[
            {"finding": listed.pk, "status": "fixed", "explanation": ["step 1", "step 2"]},
            {"finding": blank.pk, "status": "fixed"},
        ])

        self.run_with(agent, listed, blank, answered)

        self.assertEqual(
            [self.settled(finding)[1] for finding in (listed, blank, answered)],
            ["inconclusive", "inconclusive", "fixed"])

    def test_an_ordinary_scan_still_runs_its_agent_analyzers(self):
        agent = _FakeAgent({})
        scan = AISTPipeline.objects.create(
            id="next-scan", project=self.project, project_version=self.fixed, execution_type=PipelineExecutionType.SAST)

        with tempfile.TemporaryDirectory() as output:
            ran = self.run_sast(
                scan, project_version=self.fixed, launch_data={"output_dir": output}, upload_results=[],
                extra_patches=[patch("aist.tasks.sast_execution.build_bridge_client_from_settings", return_value=agent)],
                async_user=self.user, launch_params={"analyzers": ["claude-full-security"]})

        self.assertIs(ran.execute.call_args.args[1].runtime_arguments.bridge_client, agent)
        self.assertEqual(agent.sessions, [])
