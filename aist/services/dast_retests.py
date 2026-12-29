"""Re-testing DAST findings: a DAST run of the same target checks them against a running system."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aist.execution.dast import DAST_CONCURRENT_RUNS, dast_resource_key
from aist.execution.leases import taken_slots
from aist.models import AISTPipeline, PipelineLaunchRequest, PipelineLaunchRequestState, RetestOutcome
from aist.parser_overrides import DAST_SCAN_TYPE
from aist.pipeline_args import PipelineArguments
from aist.retest_contracts import RetestAnswer, RetestRequest
from aist.services.dast_outcomes import RecordedDastOutcome
from aist.services.finding_retests import RetestCandidate, RetestChoice, RetestRequestError, RetestSource
from aist.services.retest_answers import RetestRun

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet
    from dojo.models import Finding

    from aist.models import AISTProjectVersion


class DastRetestSource(RetestSource):

    """A DAST pipeline, whose findings are re-tested on the instances they affect or where the fix was rolled out."""

    def supported(self, findings: QuerySet[Finding]) -> QuerySet[Finding]:
        return findings.filter(test__test_type__name=DAST_SCAN_TYPE)

    def request(self, choices: Iterable[RetestChoice], *, tier: str = "", stand: str = "") -> RetestRequest:
        """One subject per affected instance, unless a choice names one."""
        chosen = self.chosen(choices)
        runs = self._runs_that_found([candidate.finding.pk for _choice, candidate in chosen])
        subjects = {
            (choice.finding, found_at): candidate.subject(
                found_at=found_at, address=choice.address, note=choice.note,
                source_run=runs.get(choice.finding) or "")
            for choice, candidate in chosen
            for found_at in self._instances(choice, candidate)
        }
        return RetestRequest(subjects=tuple(subjects.values()), tier=tier, stand=stand)

    def pipelines(self) -> QuerySet[AISTPipeline]:
        """Those of the same target binding: a run prepares and tests one target."""
        return AISTPipeline.objects.filter(dast_binding=self.pipeline.dast_binding_id)

    def _runs_that_found(self, findings: list[int]) -> dict[int, str]:
        """The latest run that reported each finding."""
        return dict(
            self.pipelines().filter(tests__finding__in=findings).order_by("created")
            .values_list("tests__finding", "dast_run_metadata__run_id"))

    def queue_notice(self) -> str:
        integration = self.pipeline.dast_binding.target.integration_id
        waiting = PipelineLaunchRequest.objects.filter(
            dast_binding__target__integration=integration, state=PipelineLaunchRequestState.PENDING).count()
        running = taken_slots(dast_resource_key(integration))
        if not waiting and running < DAST_CONCURRENT_RUNS:
            return ""
        ahead = f" {waiting} more {'launch is' if waiting == 1 else 'launches are'} already waiting." if waiting else ""
        return (
            f"This organization's DAST is busy and takes {DAST_CONCURRENT_RUNS} run at a time.{ahead} "
            "The re-test will wait in the queue."
        )

    @staticmethod
    def _instances(choice: RetestChoice, candidate: RetestCandidate) -> tuple[str, ...]:
        """The affected instances a choice is about; blank for a finding that names none."""
        affected = candidate.addresses
        if choice.found_at:
            if choice.found_at not in affected:
                msg = f"Finding {choice.finding} is not open on {choice.found_at}."
                raise RetestRequestError(msg)
            return (choice.found_at,)
        if choice.address and len(affected) > 1:
            msg = (
                f"Finding {choice.finding} is open on {', '.join(affected)}. Name in `found_at` which of them "
                f"{choice.address} is checked for."
            )
            raise RetestRequestError(msg)
        return affected or ("",)

    def parameters(self) -> dict:
        """The parameters the findings were found with."""
        launch = getattr(self.pipeline, "launch_request", None)
        return dict(launch.params_snapshot if launch else self.pipeline.dast_binding.parameter_snapshot)

    def arguments(self, request: RetestRequest, version: AISTProjectVersion | None = None) -> PipelineArguments:
        del request  # the run learns its subjects from the launch data
        return PipelineArguments.for_dast(
            project=self.pipeline.project,
            binding=self.pipeline.dast_binding,
            trigger_project_version=version or self.pipeline.trigger_project_version,
            raw_params=self.parameters(),
        )


class DastRetestRun(RetestRun):

    """DAST answers in its report, applied when that is imported; a run that ended without one checked nothing."""

    def answers(self) -> list[RetestAnswer]:
        outcome = RecordedDastOutcome.of(self.pipeline)
        ended = f" Outcome: `{outcome.code}`." if outcome else ""
        said, needed = (
            (f"DAST refused to start this re-test: {outcome.refusal}", "correct this and start the re-test again")
            if outcome and outcome.refusal
            else (f"The DAST run ended without an answer about this finding.{ended}", "start the re-test again")
        )
        return [
            RetestAnswer(
                finding_id=subject.finding_id, address=subject.address, status=RetestOutcome.INCONCLUSIVE,
                reasoning=f"{said}\n\n**Needed:** {needed}. Re-test pipeline: {self.pipeline.pk}.",
            )
            for subject in self.unanswered()
        ]
