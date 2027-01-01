"""Re-testing SAST findings: the analyzers that found them run again, and deduplication says what they repeated."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING

from django.db import transaction
from dojo.models import Finding

from aist.dedupe.evolution import normalize_rule_id
from aist.internal_upload import analyzer_test_title
from aist.launch_data import PipelineLaunchData
from aist.models import AISTPipeline, PipelineExecutionType, PipelineLaunchRequest, RetestOutcome
from aist.pipeline_args import PipelineArguments
from aist.profile import ProjectProfile
from aist.retest_contracts import AddressAnswer, RetestAnswer, RetestRequest, RetestSubject
from aist.services.finding_history import repeats_reported_by
from aist.services.finding_retests import RetestRequestError, RetestSource
from aist.services.pipeline_lifecycle import lock_existing_pipeline
from aist.services.retest_answers import RetestRun, apply_retest_answers
from aist.utils.analyzer_outcomes import analyzer_failures, analyzer_gave_up_on
from aist.utils.pipeline_imports import _load_analyzers_config

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet
    from pipeline.config_utils import AnalyzerReport  # type: ignore[import-not-found]

    from aist.models import AISTProjectVersion
    from aist.services.agent_retests import AgentRetest
    from aist.services.finding_retests import RetestChoice


def _analyzers_by_test_title() -> dict[str, AnalyzerReport]:
    """The configured analyzers, by the title of the Test their report is imported into."""
    return {
        analyzer_test_title(report.analyzer_name, report.scan_type): report
        for report in _load_analyzers_config().get_analyzer_reports()
    }


def _location(row) -> str:
    """Where a finding, or a snapshot of one, is in the source."""
    return f"{row.file_path}:{row.line}" if row.line else row.file_path or ""


class SastRetestSource(RetestSource):

    """A SAST pipeline: its findings are re-tested by the analyzers that found them, on the project's source."""

    def supported(self, findings: QuerySet[Finding]) -> QuerySet[Finding]:
        return findings.filter(test__title__in=_analyzers_by_test_title())

    def pipelines(self) -> QuerySet[AISTPipeline]:
        return AISTPipeline.objects.filter(
            project=self.pipeline.project_id, execution_type=PipelineExecutionType.SAST)

    def request(self, choices: Iterable[RetestChoice], *, tier: str = "", stand: str = "") -> RetestRequest:
        chosen = self.chosen(choices)
        if tier or stand or any(choice.addresses for choice, _candidate in chosen):
            msg = "A SAST finding is re-tested in the source; it has no address or environment."
            raise RetestRequestError(msg)
        return RetestRequest(
            subjects=tuple(RetestSubject(
                finding=candidate.finding.pk, finding_id=str(candidate.finding.pk),
                addresses=(), note=choice.note, location=_location(candidate.finding),
            ) for choice, candidate in chosen),
        )

    def found_at(self, finding: Finding) -> tuple[str, ...]:
        return (_location(finding),)

    def source_version(self, request: RetestRequest) -> str:
        """The version every one of these findings was last found on; a scan of another could not tell them fixed."""
        launched = PipelineLaunchRequest.objects.filter(
            pipeline__in=self.pipelines(), pipeline__tests__finding__in=[row.finding for row in request.subjects],
        ).order_by("pipeline__created").values_list("pipeline__tests__finding", "params_snapshot")
        versions = {params["project_version"].get("version", "") for params in dict(launched).values()}
        if len(versions) > 1:
            msg = (
                f"These findings were found on different versions: {', '.join(sorted(versions))}. "
                "Re-test the findings of each version separately."
            )
            raise RetestRequestError(msg)
        return next(iter(versions), "")

    def arguments(self, request: RetestRequest, version: AISTProjectVersion | None = None) -> PipelineArguments:
        if version is None:
            self.source_version(request)
        launch = getattr(self.pipeline, "launch_request", None)
        if launch is None:
            msg = "This pipeline has no recorded launch to repeat."
            raise RetestRequestError(msg)
        analyzers = _analyzers_by_test_title()
        titles = Finding.objects.filter(
            pk__in=[subject.finding for subject in request.subjects]).values_list("test__title", flat=True)
        return PipelineArguments.for_sast(project=self.pipeline.project, raw_params={
            **launch.params_snapshot,
            "analyzers": sorted({analyzers[title].analyzer_name for title in titles}),
            **({"project_version": version.pk} if version else {}),
        })


class _RunReports:

    """What the analyzers of one run reported: the findings that are new, and the snapshots of those that repeated one."""

    def __init__(self, pipeline: AISTPipeline):
        self.titles: dict[int, str] = dict(pipeline.tests.values_list("pk", "title"))
        # In this order: a finding marked a repeat between the two reads is then in both, never in neither.
        self.new = list(Finding.objects.filter(test_id__in=self.titles, duplicate=False).order_by("pk"))
        self.repeats = repeats_reported_by(self.titles, since=pipeline.created)
        #: The known findings a repeat was credited to that someone still has to act on.
        self.open = set(Finding.objects.filter(
            pk__in={row.duplicate_finding_id for row in self.repeats}, active=True).values_list("pk", flat=True))

    def repeat_of(self, finding: Finding):
        """The latest place this finding was reported at again; None when it was not."""
        return next((row for row in reversed(self.repeats) if row.duplicate_finding_id == finding.pk), None)

    def possible_repeat_of(self, finding: Finding):
        """
        A report of the same analyzer, rule and file that no open finding accounts for; None when there is none.

        Deduplication matches one line of code to the oldest finding on it, dismissed ones included, and not at all
        once that line was both edited and moved. So this is a new finding, a second repeat of a known one, or a
        repeat credited to a finding nobody will act on.
        """
        accounted = set()
        for row in self.repeats:
            if self._is_alike(row, finding):
                if row.duplicate_finding_id in accounted or row.duplicate_finding_id not in self.open:
                    return row
                accounted.add(row.duplicate_finding_id)
        return next((row for row in self.new if self._is_alike(row, finding)), None)

    def _is_alike(self, row, finding: Finding) -> bool:
        return (
            self.titles.get(row.test_id) == finding.test.title
            and row.file_path == finding.file_path
            and normalize_rule_id(row.vuln_id_from_tool or "") == normalize_rule_id(finding.vuln_id_from_tool or "")
        )


class SastRetestRun(RetestRun):

    """
    What the analyzers of a SAST re-test found, once their results are deduplicated or the run ended before that.

    The findings of agent analyzers are answered while the run still has its sources, by :func:`ask_agent`.
    """

    def answers(self) -> list[RetestAnswer]:
        subjects = self.unanswered()
        findings = Finding.objects.select_related("test").in_bulk([subject.finding for subject in subjects])
        return [
            self._answer(subject, findings[subject.finding]) for subject in subjects if subject.finding in findings
        ]

    def _answer(self, subject: RetestSubject, finding: Finding) -> RetestAnswer:
        analyzer = self._analyzers.get(finding.test.title)
        name = analyzer.analyzer_name if analyzer else finding.test.title
        rule = f", rule `{finding.vuln_id_from_tool}`" if finding.vuln_id_from_tool else ""
        address = subject.location
        repeat = self._reports.repeat_of(finding)
        if repeat is not None:
            outcome = RetestOutcome.STILL_OPEN
            why = f"`{name}` reported this defect again."
            place, found = _location(repeat), f"`{name}` reports the defect here. **Not fixed.**"
        elif obstacle := self._obstacle(finding, analyzer, name):
            outcome = RetestOutcome.INCONCLUSIVE
            why = obstacle
            place, found = address, "not established by this re-test."
        elif similar := self._reports.possible_repeat_of(finding):
            outcome = RetestOutcome.INCONCLUSIVE
            why = (
                f"`{name}` no longer reports the defect at `{address}`, but reports the same rule at "
                f"`{_location(similar)}`. This may be the same defect after its code was edited and moved."
            )
            place, found = _location(similar), f"`{name}` reports the same rule here."
        else:
            outcome = RetestOutcome.FIXED
            why = f"`{name}` ran on this version and no longer reports the defect in this file."
            place, found = address, f"`{name}` reports nothing here. **Fixed.**"
        return RetestAnswer(
            finding_id=subject.finding_id, status=outcome, addresses=(AddressAnswer(address, outcome),),
            reasoning=(
                f"{why}\n\n"
                "**Steps to verify:**\n"
                f"1. Open `{place}`{rule}, and compare the code with the description of this finding.\n"
                "   **If fixed:** the described code is gone, or a check now stops it.\n"
                "   **If not fixed:** the code still does what the description says.\n"
                f"   **Found:** {found}\n\n"
                f"Re-test pipeline: {self.pipeline.pk}."
            ),
        )

    def _obstacle(self, finding: Finding, analyzer: AnalyzerReport | None, name: str) -> str:
        """Why the analyzer's silence says nothing about the defect; blank when it was looked for."""
        if analyzer is None:
            return f"`{name}` is no longer configured."
        if analyzer.by_agent:
            return "The run ended before the agent answered about this finding."
        if finding.test.title not in self._reports.titles.values():
            return f"`{name}` left no report."
        launch_data = PipelineLaunchData(self.pipeline.launch_data)
        if failures := analyzer_failures(launch_data, name):
            return f"`{name}` did not finish cleanly: {'; '.join(failures)}."
        if analyzer_gave_up_on(launch_data, name, finding.file_path or ""):
            return f"`{name}` could not fully analyse this file, so it may have missed the defect."
        profile = ProjectProfile.from_dict(self.pipeline.project.profile)
        if profile.excludes_finding("/" + (finding.file_path or "").lstrip("/"), finding.severity):
            return "The project's profile now excludes this file or severity, so the defect would not be reported."
        return ""

    @cached_property
    def _analyzers(self) -> dict[str, AnalyzerReport]:
        return _analyzers_by_test_title()

    @cached_property
    def _reports(self) -> _RunReports:
        return _RunReports(self.pipeline)


def ask_agent(launch: PipelineLaunchRequest, agent: AgentRetest) -> None:
    """Settle the re-tested findings that agent analyzers reported by asking about each of them."""
    request = PipelineLaunchData(launch.get_initial_launch_data_snapshot()).retest
    titles = dict(Finding.objects.filter(
        pk__in=[subject.finding for subject in request.subjects]).values_list("pk", "test__title"))
    answers = [
        answer
        for title, analyzer in _analyzers_by_test_title().items() if analyzer.by_agent
        for answer in agent.answers(
            analyzer, [subject for subject in request.subjects if titles.get(subject.finding) == title])
    ]
    with transaction.atomic():
        pipeline = lock_existing_pipeline(launch.pipeline_id, related=("project_version",))
        apply_retest_answers(
            pipeline=pipeline, request=request, answers=answers,
            environment=SastRetestRun(pipeline, request).environment, user=launch.requester,
        )
