"""Re-testing DAST findings: what is asked, how the answers settle a finding, and who may ask."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from dojo.models import Dojo_User, Finding, Product, Product_Type, Product_Type_Member, Role

from aist.api.throttling import SharedScopedRateThrottle
from aist.execution.contracts import DastPipelineOutcomeCode
from aist.integrations.dast_gateway_client import DastQueueCommandResult
from aist.integrations.dast_readiness import DastReadinessCode, DastReadinessIssue, DastReadinessResult
from aist.integrations.dast_report import DastReportValidationError, validate_dast_report_bytes
from aist.launch_data import PipelineLaunchData
from aist.models import (
    AISTPipeline,
    AISTProject,
    AISTProjectVersion,
    AISTStatus,
    DastExecutionState,
    FindingRetest,
    Organization,
    PipelineExecutionType,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
    VersionType,
)
from aist.services.dast_finalization import finalize_dast_report
from aist.services.dast_outcomes import record_dast_pipeline_outcome
from aist.services.dast_retests import DastRetestSource
from aist.services.finding_retests import RetestChoice, RetestRequestError, open_addresses
from aist.tasks.dast_retests import preview_dast_retest
from aist.tasks.finding_retests import answer_retest
from aist.test.test_dast_finalization import DastFinalizationCase, _validated_report
from aist.utils.pipeline import finish_pipeline

LOGGER = logging.getLogger(__name__)
STAGE = "https://api.example.test"
SECOND = "https://api-2.example.test"
PROD = "https://api.example.com"
NOWHERE = {"": ""}


def _found(title="Cross-tenant object access", *, uid="dast-1", hosts=(STAGE,)):
    return {
        "title": title, "severity": "High", "description": "A tenant reads another tenant's object.",
        "unique_id_from_tool": uid, "vuln_id_from_tool": uid, "cwe": 639, "dynamic_finding": True,
        "endpoints": [f"{host}/v2/objects/42" for host in hosts],
    }


def _foreign_version():
    product_type = Product_Type.objects.create(name="Other organization")
    Organization.objects.create(name="Other organization", product_type=product_type)
    product = Product.objects.create(name="Other product", description="d", prod_type=product_type)
    project = AISTProject.objects.create(product=product, supported_languages=[], compilable=False, profile={})
    return AISTProjectVersion.objects.create(project=project, version_type=VersionType.GIT_HASH, version="c" * 40)


class RetestTestCase(DastFinalizationCase):

    """A finished DAST pipeline with findings, and a re-test of them."""

    def report(self, findings):
        return _validated_report(correlation_id=self.remote.id, findings=findings)

    def found(self, *findings):
        with self.captureOnCommitCallbacks(execute=False):
            finalize_dast_report(
                pipeline_id=self.remote.id, report=self.report(list(findings)), binding=self.binding,
                logger=LOGGER, lead=self.lead)
        self.remote.refresh_from_db()
        return list(Finding.objects.filter(test__aist_pipelines=self.remote).order_by("pk"))

    def found_later(self, finding, *, run_id):
        """The finding a second finished run of the same target reported."""
        pipeline = AISTPipeline.objects.create(
            id=f"pipeline-{run_id}", project=self.project, trigger_project_version=self.trigger,
            dast_binding=self.binding, execution_type=PipelineExecutionType.DAST, status=AISTStatus.EXECUTING)
        PipelineLaunchRequest.objects.create(
            project=self.project, execution_type=PipelineExecutionType.DAST, dast_binding=self.binding,
            trigger_project_version=self.trigger, requester=self.lead, pipeline=pipeline,
            state=PipelineLaunchRequestState.DISPATCHED)
        DastExecutionState.objects.create(pipeline=pipeline, run_id=run_id)
        with self.captureOnCommitCallbacks(execute=False):
            finalize_dast_report(
                pipeline_id=pipeline.id, report=_validated_report(
                    correlation_id=pipeline.id, findings=[finding], run_id=run_id),
                binding=self.binding, logger=LOGGER, lead=self.lead)
        return Finding.objects.get(unique_id_from_tool=finding["unique_id_from_tool"])

    def request(self, *choices, **place):
        return DastRetestSource(self.remote).request(choices, **place)

    def launched(self, request, pipeline_id):
        """The running pipeline of a re-test."""
        launch_data = PipelineLaunchData()
        launch_data.retest = request
        pipeline = AISTPipeline.objects.create(
            id=pipeline_id, project=self.project, trigger_project_version=self.trigger, dast_binding=self.binding,
            execution_type=PipelineExecutionType.DAST, status=AISTStatus.EXECUTING, launch_data=launch_data.as_dict())
        PipelineLaunchRequest.objects.create(
            project=self.project, execution_type=PipelineExecutionType.DAST, dast_binding=self.binding,
            trigger_project_version=self.trigger, requester=self.lead, pipeline=pipeline,
            initial_launch_data_snapshot=launch_data.as_dict(), state=PipelineLaunchRequestState.DISPATCHED)
        return pipeline

    def answered(self, request, *answers, run_id="retest-1", tier="qa"):
        """Finish a re-test pipeline of ``request`` with these answers, one per finding; fixed at STAGE by default."""
        pipeline = self.launched(request, f"pipeline-{run_id}")
        DastExecutionState.objects.create(pipeline=pipeline, run_id=run_id)
        rows = [{
            "finding_id": subject.finding_id, "status": "fixed", "reasoning": "The owner is checked now.",
            "fixed_part": "", **answer, "addresses": _seen(answer),
        } for subject, answer in zip(request.subjects, answers, strict=True)]
        report = _retest_report(rows, run_id=run_id, tier=tier)
        for _delivery in range(2):
            with self.captureOnCommitCallbacks(execute=False):
                finalize_dast_report(
                    pipeline_id=pipeline.id, report=report, binding=self.binding, logger=LOGGER, lead=self.lead)
        return pipeline


def _seen(answer):
    """What the answer saw at each address: at those of ``at``, else at STAGE what it says of the finding."""
    seen = answer.get("at") or {STAGE: answer.get("status", "fixed")}
    if seen is NOWHERE:
        return []
    return [{"address": address, "status": status} for address, status in seen.items()]


def _retest_report(rows, *, run_id, tier):
    empty = json.loads(_validated_report(
        correlation_id="", findings=[], run_id=run_id, run_metadata={"tier": tier, "run_type": "retest"},
    ).canonical_json)
    return validate_dast_report_bytes(
        json.dumps({**empty, "retests": rows}).encode(), target_id="cloud-app",
        allowed_repository_keys=frozenset({"backend"}))


class RetestAnswerTests(RetestTestCase):
    def test_a_fixed_finding_is_closed_with_the_reason_address_and_environment(self):
        [finding] = self.found(_found())

        pipeline = self.answered(self.request(RetestChoice(finding.pk)), {})

        finding.refresh_from_db()
        self.assertEqual((finding.active, finding.is_mitigated, finding.mitigated_by), (False, True, self.lead))
        [note] = finding.notes.all()
        for part in (STAGE, "qa", "a" * 40, "The owner is checked now."):
            self.assertIn(part, note.entry)
        [record] = FindingRetest.objects.filter(pipeline=pipeline)
        self.assertEqual(
            (record.finding, record.addresses, record.outcome, record.note),
            (finding, [{"address": STAGE, "status": "fixed"}], "fixed", note))

    def test_a_partly_fixed_finding_stays_open_with_a_tag_the_next_full_fix_removes(self):
        [finding] = self.found(_found())

        self.answered(self.request(RetestChoice(finding.pk)),
                      {"status": "partly-fixed", "reasoning": "The list route is still open."})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        self.assertIn("aist:partially-fixed", finding.tags.get_tag_list())
        self.assertIn("The list route is still open.", finding.notes.get().entry)

        self.answered(self.request(RetestChoice(finding.pk)), {"status": "inconclusive"}, run_id="retest-2")

        finding = Finding.objects.get(pk=finding.pk)
        self.assertIn("aist:partially-fixed", finding.tags.get_tag_list())

        self.answered(self.request(RetestChoice(finding.pk)), {}, run_id="retest-3")

        finding = Finding.objects.get(pk=finding.pk)
        self.assertFalse(finding.active)
        self.assertNotIn("aist:partially-fixed", finding.tags.get_tag_list())
        self.assertEqual(
            list(finding.aist_retests.values_list("outcome", flat=True)), ["fixed", "inconclusive", "partly-fixed"])

    def test_a_run_that_ended_without_answers_says_so_on_the_finding_once(self):
        finding = self.ended_without_answers(DastPipelineOutcomeCode.PROVIDER_FAILED)

        self.assertTrue(finding.active)
        self.assertIn("PROVIDER_FAILED", finding.notes.get().entry)
        self.assertEqual(finding.aist_retests.get().outcome, "inconclusive")

    def test_a_re_test_dast_refused_says_why_on_the_finding(self):
        finding = self.ended_without_answers(
            DastPipelineOutcomeCode.REQUEST_REFUSED, refusal="name the address to re-test it at")

        self.assertTrue(finding.active)
        note = finding.notes.get().entry
        self.assertTrue(note.startswith("**Re-test: could not be checked.**"), note)
        self.assertIn("name the address to re-test it at", note)
        self.assertEqual(finding.aist_retests.get().outcome, "inconclusive")

    def ended_without_answers(self, code, **said):
        [finding] = self.found(_found())
        pipeline = self.launched(self.request(RetestChoice(finding.pk)), "retest-failed")
        record_dast_pipeline_outcome(pipeline.pk, code, **said)

        with (patch("aist.celery_signals.answer_retest.delay", side_effect=answer_retest),
              self.captureOnCommitCallbacks(execute=True)):
            finish_pipeline(pipeline.pk, degraded=True)
        answer_retest(pipeline.pk)

        finding.refresh_from_db()
        return finding

    def test_an_answered_re_test_gets_no_second_answer_when_it_ends(self):
        findings = self.found(_found(), _found("Invoice of another tenant", uid="dast-2", hosts=()))
        for finding in findings:
            with self.subTest(finding=finding.title):
                request = self.request(RetestChoice(finding.pk))
                pipeline = self.answered(request, {}, run_id=f"answered-{finding.pk}")
                answer_retest(pipeline.pk)
                self.assertEqual((finding.notes.count(), finding.aist_retests.count()), (1, 1))

    def test_an_answer_that_settles_nothing_leaves_the_status_and_says_why(self):
        for number, (status, outcome) in enumerate((("open", "open"), ("not-tested", "inconclusive"))):
            with self.subTest(status=status):
                finding = Finding.objects.filter(test__aist_pipelines=self.remote).first() or self.found(_found())[0]
                self.answered(self.request(RetestChoice(finding.pk)), {"status": status, "reasoning": status},
                              run_id=f"retest-{number}")
                finding.refresh_from_db()
                self.assertTrue(finding.active)
                self.assertEqual(finding.aist_retests.first().outcome, outcome)

    def test_a_finding_on_two_instances_closes_only_when_both_are_fixed(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))

        self.answered(self.request(RetestChoice(finding.pk, addresses=[STAGE])), {})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        note = finding.notes.get().entry
        self.assertTrue(note.startswith("**Re-test: partly fixed (qa"), note)
        self.assertIn(f"- {STAGE}: fixed\n- {SECOND}: not checked", note)
        self.assertEqual(
            dict(finding.status_finding.values_list("endpoint__host", "mitigated")),
            {"api.example.test": True, "api-2.example.test": False})

        self.assertIn("aist:partially-fixed", finding.tags.get_tag_list())

        self.answered(self.request(RetestChoice(finding.pk)), {"at": {SECOND: "fixed"}}, run_id="retest-2")

        finding.refresh_from_db()
        self.assertFalse(finding.active)

    def test_a_check_that_failed_says_nothing_about_an_instance_fixed_before(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))
        finding.status_finding.filter(endpoint__host="api-2.example.test").update(mitigated=True)

        self.answered(self.request(RetestChoice(finding.pk)), {"status": "inconclusive"})

        self.assertEqual(finding.tags.get_tag_list(), [])

    def test_an_instance_a_person_dismissed_does_not_keep_the_finding_open(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))
        finding.status_finding.filter(endpoint__host="api-2.example.test").update(false_positive=True)

        self.answered(self.request(RetestChoice(finding.pk)), {})

        finding.refresh_from_db()
        self.assertFalse(finding.active)

    def test_one_open_instance_among_the_answers_keeps_the_finding_open(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))

        self.answered(
            self.request(RetestChoice(finding.pk)), {"status": "open", "at": {STAGE: "fixed", SECOND: "open"}})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        self.assertEqual(finding.aist_retests.get().outcome, "partly-fixed")

    def test_a_fix_does_not_close_a_finding_still_open_on_an_instance_it_was_not_reported_on(self):
        [finding] = self.found(_found())

        self.answered(self.request(RetestChoice(finding.pk)), {"at": {STAGE: "fixed", SECOND: "open"}})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        self.assertEqual(finding.aist_retests.get().outcome, "partly-fixed")

    def test_an_instance_is_recognised_however_its_address_is_written(self):
        written = ("HTTPS://API.Example.test:443/v2?id=1", f"{STAGE}/%c0%ae/?q=%ff")
        findings = self.found(*(_found(f"Finding {n}", uid=f"dast-{n}") for n in range(len(written))))

        for number, (finding, address) in enumerate(zip(findings, written, strict=True)):
            with self.subTest(address=address):
                self.answered(self.request(RetestChoice(finding.pk)), {"at": {address: "fixed"}},
                              run_id=f"retest-{number}")
                finding.refresh_from_db()
                self.assertFalse(finding.active)

    def test_a_partial_fix_names_the_open_instances_even_when_it_says_not_where_it_looked(self):
        [finding] = self.found(_found())

        self.answered(self.request(RetestChoice(finding.pk)), {"status": "partly-fixed", "at": NOWHERE})

        self.assertIn(f"- {STAGE}: not checked", finding.notes.get().entry)

    def test_an_instance_is_fixed_only_when_every_route_checked_on_it_is(self):
        [finding] = self.found(_found())

        self.answered(
            self.request(RetestChoice(finding.pk)),
            {"status": "open", "at": {f"{STAGE}/": "fixed", f"{STAGE}/v2/objects/42": "open"}})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        self.assertEqual(open_addresses(finding), (STAGE,))
        self.assertEqual(finding.aist_retests.get().outcome, "open")

    def test_a_fix_seen_only_on_another_instance_leaves_the_finding_open_where_it_was_found(self):
        [finding] = self.found(_found())

        self.answered(self.request(RetestChoice(finding.pk, addresses=[SECOND])), {"at": {SECOND: "fixed"}})

        finding.refresh_from_db()
        self.assertTrue(finding.active)
        self.assertIn("aist:partially-fixed", finding.tags.get_tag_list())
        self.assertIn(f"- {SECOND}: fixed\n- {STAGE}: not checked", finding.notes.get().entry)

    def test_a_decision_a_person_made_meanwhile_is_kept_and_the_answer_is_still_noted(self):
        [finding] = self.found(_found())
        request = self.request(RetestChoice(finding.pk))
        Finding.objects.filter(pk=finding.pk).update(active=False, false_p=True)

        self.answered(request, {})

        finding.refresh_from_db()
        self.assertEqual((finding.active, finding.false_p, finding.is_mitigated), (False, True, False))
        self.assertEqual(finding.notes.count(), 1)

    def test_an_unreadable_answer_refuses_the_report(self):
        for damage in ({"finding_id": ""}, {"status": None}, {"addresses": [STAGE]}, {"reasoning": 7}):
            with self.subTest(damage=damage), self.assertRaises(DastReportValidationError):
                _retest_report([{"finding_id": "f", "addresses": [], "status": "fixed", "reasoning": "r",
                                 "fixed_part": "", **damage}], run_id="r", tier="qa")


class RetestRequestTests(RetestTestCase):
    def test_only_findings_nobody_settled_can_be_asked_about(self):
        findings = self.found(*(_found(f"Finding {n}", uid=f"dast-{n}") for n in range(5)))
        settled = ({"false_p": True}, {"out_of_scope": True}, {"risk_accepted": True}, {"active": False})
        for finding, state in zip(findings[1:], settled, strict=True):
            Finding.objects.filter(pk=finding.pk).update(**state)

        self.assertEqual([row.finding for row in DastRetestSource(self.remote).candidates()], findings[:1])
        with self.assertRaisesRegex(RetestRequestError, "not an open finding"):
            self.request(RetestChoice(findings[1].pk))

    def test_a_finding_chosen_twice_is_refused_rather_than_losing_what_was_said_of_it(self):
        [finding] = self.found(_found())

        with self.assertRaisesRegex(RetestRequestError, "chosen twice"):
            self.request(RetestChoice(finding.pk, note="Fixed in 2.4"), RetestChoice(finding.pk, addresses=[PROD]))

    def test_dast_is_told_which_finding_and_what_the_requester_said_about_it(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))

        said = self.request(RetestChoice(finding.pk, addresses=[PROD], note="Fixed in 2.4"), tier="prod").as_wire()
        nothing = self.request(RetestChoice(finding.pk)).as_wire()

        self.assertEqual(said, {
            "findings": [{"finding_id": "dast-1", "addresses": [PROD], "note": "Fixed in 2.4"}],
            "tier": "prod", "stand": ""})
        self.assertEqual(nothing["findings"], [{"finding_id": "dast-1", "addresses": [], "note": ""}])


class RetestApiTests(RetestTestCase):
    def setUp(self):
        super().setUp()
        self.lead.is_superuser = self.lead.is_staff = True
        self.lead.save()
        self.client.force_login(self.lead)
        ready = patch("aist.execution.enqueue.check_dast_launch_readiness")
        ready.start().return_value.ready = True
        self.addCleanup(ready.stop)
        reachable = patch("aist.tasks.dast_retests.check_dast_binding_readiness")
        self.binding_ready = reachable.start()
        self.binding_ready.return_value.ready = True
        self.addCleanup(reachable.stop)
        rate = patch.object(SharedScopedRateThrottle, "allow_request", return_value=True)
        rate.start()
        self.addCleanup(rate.stop)

    def url(self, name="pipeline_retests", *extra):
        return reverse(f"aist_admin_api:{name}", args=[self.remote.id, *extra])

    def ask(self, *findings, **body):
        return self.client.post(
            reverse("aist_admin_api:findings_retest"),
            {"findings": [{"finding": finding.pk} for finding in findings], **body},
            content_type="application/json")

    def test_a_finding_being_re_tested_is_refused_and_the_waiting_re_tests_stay(self):
        first, second = self.found(_found("First", uid="dast-1"), _found("Second", uid="dast-2"))

        answers = [self.ask(first), self.ask(second), self.ask(second), self.ask(first, second)]

        self.assertEqual([answer.status_code for answer in answers], [202, 202, 400, 400])
        launches = PipelineLaunchRequest.objects.exclude(pipeline=self.remote)
        self.assertEqual(list(launches.values_list("state", flat=True)), ["PENDING", "PENDING"])

    def test_a_finding_can_be_re_tested_again_once_its_re_test_ended(self):
        [finding] = self.found(_found())
        self.launched(self.request(RetestChoice(finding.pk)), "retest-running")
        self.assertEqual(self.ask(finding).status_code, 400)

        AISTPipeline.objects.filter(pk="retest-running").update(status=AISTStatus.FINISHED)

        self.assertEqual(self.ask(finding).status_code, 202)

    def test_a_retried_request_returns_its_own_launch(self):
        [finding] = self.found(_found())

        answers = [
            self.client.post(
                reverse("aist_admin_api:findings_retest"), {"findings": [{"finding": finding.pk}]},
                content_type="application/json", headers={"Idempotency-Key": "click-1"})
            for _attempt in range(2)
        ]

        self.assertEqual([answer.status_code for answer in answers], [202, 202])
        self.assertEqual(answers[0].json()["id"], answers[1].json()["id"])

    def test_findings_of_two_runs_of_one_target_are_re_tested_by_one_launch(self):
        [first] = self.found(_found("First", uid="dast-1"))
        second = self.found_later(_found("Second", uid="dast-2"), run_id="run-later")

        answer = self.ask(first, second)

        self.assertEqual(answer.status_code, 202, answer.content)
        launch = PipelineLaunchRequest.objects.get(pk=answer.json()["id"])
        rows = PipelineLaunchData(launch.initial_launch_data_snapshot).retest.as_wire()["findings"]
        self.assertEqual({row["finding_id"] for row in rows}, {"dast-1", "dast-2"})

    def test_everyone_who_reads_a_finding_sees_that_it_is_being_re_tested(self):
        waiting, running, answered = self.found(*(_found(f"Finding {n}", uid=f"dast-{n}") for n in range(3)))
        self.answered(self.request(RetestChoice(answered.pk)), {"status": "open"})
        self.ask(waiting)
        self.launched(self.request(RetestChoice(running.pk)), "retest-running")
        reader = Dojo_User.objects.create_user(username="reader", password="not-used")  # noqa: S106
        Product_Type_Member.objects.create(
            user=reader, product_type=self.organization.product_type, role=Role.objects.get(name="Reader"))
        self.client.force_login(reader)

        def listed(**query):
            rows = self.client.get(reverse("aist_api:finding_list"), query).json()["results"]
            return {row["id"]: row["retest"] for row in rows}

        self.assertEqual(listed(), {waiting.pk: "queued", running.pk: "running", answered.pk: None})
        self.assertEqual(set(listed(retest="in_progress")), {waiting.pk, running.pk})
        self.assertEqual(set(listed(retest="done")), {answered.pk})

    def test_the_pipeline_page_offers_an_administrator_the_findings_that_can_be_re_tested(self):
        waiting, offered, closed = self.found(*(_found(f"Finding {n}", uid=f"dast-{n}") for n in range(3)))
        self.answered(self.request(RetestChoice(closed.pk)), {})
        self.ask(waiting)
        AISTPipeline.objects.filter(pk=self.remote.pk).update(status=AISTStatus.FINISHED)
        page = reverse("aist:pipeline_detail", args=[self.remote.pk])

        shown = self.client.get(page)

        self.assertEqual(shown.context["retest_open_findings"], [offered.pk])

    def test_the_page_of_a_re_test_shows_its_findings_with_their_answers(self):
        first, second = self.found(_found("First", uid="dast-1", hosts=(STAGE, SECOND)), _found("Second", uid="dast-2"))
        pipeline = self.answered(
            self.request(RetestChoice(first.pk), RetestChoice(second.pk)),
            {"status": "open", "at": {STAGE: "fixed", SECOND: "open"}}, {"status": "open"})
        AISTPipeline.objects.filter(pk=pipeline.pk).update(status=AISTStatus.FINISHED)

        shown = self.client.get(reverse("aist:pipeline_detail", args=[pipeline.pk]))

        self.assertEqual(
            {row["title"]: row["retest_outcome"] for row in shown.context["findings_rows"]},
            {"First": "Partly fixed", "Second": "Not fixed"})

    def test_the_preview_warns_when_the_organizations_dast_is_busy(self):
        first, second = self.found(_found("First", uid="dast-1"), _found("Second", uid="dast-2"))
        with patch("aist.api.finding_retests.preview_dast_retest.delay"):
            free = self.preview(second, request_id="free-1").json()
            self.ask(first)
            busy = self.preview(second, request_id="busy-1").json()

        self.assertEqual(free["queue_notice"], "")
        self.assertTrue(busy["queue_notice"])

    def preview(self, *findings, request_id):
        return self.client.post(
            reverse("aist_admin_api:findings_retest_preview"),
            {"findings": [{"finding": finding.pk} for finding in findings], "request_id": request_id},
            content_type="application/json")

    def test_the_launch_freezes_what_was_asked(self):
        [finding] = self.found(_found())

        launch = PipelineLaunchRequest.objects.get(pk=self.ask(finding, tier="prod").json()["id"])

        request = PipelineLaunchData(launch.initial_launch_data_snapshot).retest
        self.assertEqual(request.tier, "prod")
        self.assertEqual([subject.finding for subject in request.subjects], [finding.pk])
        self.assertEqual((launch.dast_binding, launch.trigger_project_version), (self.binding, self.trigger))

    def test_the_page_reads_candidates_and_a_findings_history(self):
        [finding] = self.found(_found())
        self.answered(self.request(RetestChoice(finding.pk)), {"status": "open", "reasoning": "curl -d 'password=<yours>'"})

        [candidate] = self.client.get(self.url()).json()["candidates"]
        history = self.client.get(reverse("aist_admin_api:finding_retests", args=[finding.pk])).json()

        self.assertEqual((candidate["finding"], candidate["addresses"]), (finding.pk, [STAGE]))
        self.assertTrue(history["available"])
        self.assertEqual([(row["outcome"], row["addresses"]) for row in history["history"]],
                         [("open", [{"address": STAGE, "status": "open"}])])
        self.assertIn("curl -d 'password=<yours>'", history["history"][0]["explanation"])

    def test_a_finding_reopened_after_its_fix_can_be_re_tested_where_it_was(self):
        [finding] = self.found(_found())
        self.answered(self.request(RetestChoice(finding.pk)), {})
        self.assertEqual(self.client.get(self.url()).json()["candidates"], [])

        history = reverse("aist_admin_api:finding_retests", args=[finding.pk])
        self.assertFalse(self.client.get(history).json()["available"])

        for run, reopen in enumerate((self.reopen_in_bulk, self.reopen_one)):
            with self.subTest(reopen.__name__):
                self.assertEqual(reopen(finding).status_code, 200)
                [candidate] = self.client.get(self.url()).json()["candidates"]
                self.assertEqual((candidate["finding"], candidate["addresses"]), (finding.pk, [STAGE]))
                self.answered(self.request(RetestChoice(finding.pk)), {}, run_id=f"again-{run}")

    def test_reopening_an_open_finding_keeps_the_instance_it_was_fixed_on(self):
        [finding] = self.found(_found(hosts=(STAGE, SECOND)))
        self.answered(self.request(RetestChoice(finding.pk)), {})

        self.reopen_in_bulk(finding)

        [candidate] = self.client.get(self.url()).json()["candidates"]
        self.assertEqual(candidate["addresses"], [SECOND])

    def test_a_finding_whose_accepted_risk_is_taken_back_can_be_re_tested(self):
        [finding] = self.found(_found())
        Finding.objects.filter(pk=finding.pk).update(active=False, risk_accepted=True)

        self.reopen_in_bulk(finding)

        [candidate] = self.client.get(self.url()).json()["candidates"]
        self.assertEqual(candidate["finding"], finding.pk)

    def reopen_in_bulk(self, finding):
        return self.client.post(
            reverse("aist_api:finding_bulk_status"),
            {"finding_ids": [finding.pk], "action": "reopen", "reason": "The fix was rolled back."},
            content_type="application/json")

    def reopen_one(self, finding):
        return self.client.patch(
            reverse("aist_api:finding_detail", args=[finding.pk]),
            {"active": True, "is_mitigated": False}, content_type="application/json")

    def test_a_version_of_another_organization_starts_nothing(self):
        [finding] = self.found(_found())
        foreign = _foreign_version()

        answer = self.ask(finding, trigger_project_version=foreign.pk)

        self.assertEqual(answer.status_code, 400)
        self.assertFalse(PipelineLaunchRequest.objects.exclude(pipeline=self.remote).exists())

    def test_a_preview_is_asked_by_a_worker_and_collected_by_its_request(self):
        [finding] = self.found(_found())
        preview = {"tier": "qa", "stand": "", "env_rules": "full", "refusal": "", "findings": []}
        with patch("aist.tasks.dast_retests.scoped_dast_gateway_client") as gateway:
            ask = gateway.return_value.__enter__.return_value.retest_preview
            ask.return_value = DastQueueCommandResult(accepted=True, payload=preview)
            with patch("aist.api.finding_retests.preview_dast_retest.delay") as delayed:
                sent = self.preview(finding, request_id="ask-1")
            delayed.assert_called_once()
            preview_dast_retest(*delayed.call_args.args, **delayed.call_args.kwargs)

        self.assertEqual(sent.status_code, 202)
        self.assertEqual([(row["finding"], row["addresses"]) for row in sent.json()["findings"]], [(finding.pk, [STAGE])])
        self.assertEqual(ask.call_args.kwargs["target_id"], "cloud-app")
        collected = self.client.get(sent.json()["outcome_url"]).json()
        self.assertEqual((collected["done"], collected["accepted"], collected["receipt"]), (True, True, preview))

    def test_the_answer_about_one_selection_is_never_shown_for_another(self):
        first, second = self.found(_found(), _found("Second defect", uid="dast-2"))
        with patch("aist.api.finding_retests.preview_dast_retest.delay") as delayed:
            answers = [
                self.preview(asked, request_id="ask-3").status_code
                for asked in (first, first, second)
            ]

        self.assertEqual(answers, [202, 202, 400])
        self.assertEqual({call.kwargs["retest"]["findings"][0]["finding_id"] for call in delayed.call_args_list},
                         {delayed.call_args_list[0].kwargs["retest"]["findings"][0]["finding_id"]})

    def test_a_disabled_binding_is_not_asked_for_a_preview(self):
        [finding] = self.found(_found())
        self.binding_ready.return_value = DastReadinessResult(ready=False, checked_at=timezone.now(), issues=(
            DastReadinessIssue(DastReadinessCode.BINDING_DISABLED, "This DAST target binding is disabled."),))
        with patch("aist.tasks.dast_retests.scoped_dast_gateway_client") as gateway:
            preview_dast_retest(
                self.remote.id, parameters={}, retest=self.request(RetestChoice(finding.pk)).as_wire(),
                request_id="ask-2", actor=self.lead.username)

        gateway.assert_not_called()
        collected = self.client.get(self.url("pipeline_dast_queue_command_outcome", "ask-2")).json()
        self.assertEqual((collected["accepted"], collected["refusal"]["code"]), (False, "BINDING_DISABLED"))

    def test_nobody_but_a_platform_administrator_reaches_a_re_test(self):
        [finding] = self.found(_found())
        self.lead.is_superuser = False
        self.lead.save()

        answers = [
            self.ask(finding), self.client.get(self.url()),
            self.client.get(reverse("aist_admin_api:finding_retests", args=[finding.pk])),
            self.preview(finding, request_id="ask-4"),
        ]

        self.assertTrue(all(answer.status_code in {403, 404} for answer in answers), answers)
        self.assertFalse(PipelineLaunchRequest.objects.exclude(pipeline=self.remote).exists())
