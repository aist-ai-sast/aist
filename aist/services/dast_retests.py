"""Re-testing DAST findings: a DAST run of the same target checks them against a running system."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aist.execution.dast import DAST_CONCURRENT_RUNS, dast_resource_key
from aist.execution.leases import taken_slots
from aist.models import AISTPipeline, PipelineLaunchRequest, PipelineLaunchRequestState, RetestOutcome
from aist.parser_overrides import DAST_SCAN_TYPE
from aist.pipeline_args import PipelineArguments
from aist.retest_contracts import RetestAnswer, RetestRequest, RetestSubject
from aist.services.dast_outcomes import RecordedDastOutcome
from aist.services.finding_retests import RetestSource, open_addresses
from aist.services.retest_answers import RetestRun

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet
    from dojo.models import Finding

    from aist.models import AISTProjectVersion
    from aist.services.finding_retests import RetestChoice


class DastRetestSource(RetestSource):

    """A DAST pipeline, whose findings are re-tested on the running system by the DAST that found them."""

    def supported(self, findings: QuerySet[Finding]) -> QuerySet[Finding]:
        return findings.filter(test__test_type__name=DAST_SCAN_TYPE)

    def request(self, choices: Iterable[RetestChoice], *, tier: str = "", stand: str = "") -> RetestRequest:
        return RetestRequest(tier=tier, stand=stand, subjects=tuple(
            RetestSubject(
                finding=finding.pk,
                finding_id=finding.unique_id_from_tool or finding.vuln_id_from_tool or str(finding.pk),
                addresses=tuple(choice.addresses), note=choice.note,
            )
            for choice, finding in ((choice, candidate.finding) for choice, candidate in self.chosen(choices))
        ))

    def found_at(self, finding: Finding) -> tuple[str, ...]:
        return open_addresses(finding)

    def pipelines(self) -> QuerySet[AISTPipeline]:
        """Those of the same target binding: a run prepares and tests one target."""
        return AISTPipeline.objects.filter(dast_binding=self.pipeline.dast_binding_id)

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
                finding_id=subject.finding_id, status=RetestOutcome.INCONCLUSIVE,
                reasoning=f"{said}\n\n**Needed:** {needed}. Re-test pipeline: {self.pipeline.pk}.",
            )
            for subject in self.unanswered()
        ]
