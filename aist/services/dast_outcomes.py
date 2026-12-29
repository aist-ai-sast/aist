"""Standalone DAST pipeline outcome classification and durable public narrative."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from django.db import transaction

from aist.execution.contracts import DastPipelineOutcomeCode
from aist.models import AISTPipeline, PipelineExecutionType
from aist.services.pipeline_lifecycle import LaunchDataEdit, lock_existing_pipeline
from aist.utils.pipeline_imports import _import_sast_pipeline_package

_import_sast_pipeline_package()

from pipeline.dast.contracts import (  # type: ignore[import-not-found]  # noqa: E402
    DastConnectorOutcomeState,
    DastRunState,
)


@dataclass(frozen=True, slots=True)
class ClassifiedDastOutcome:
    code: DastPipelineOutcomeCode
    degraded: bool
    #: What the provider said when it refused the launch; blank for every other outcome.
    refusal: str = ""


_PROVIDER_REASON_CODES = {
    "NO_ELIGIBLE_STAND": DastPipelineOutcomeCode.POLICY_NO_ELIGIBLE_STAND,
    "SOURCE_DRIFT": DastPipelineOutcomeCode.SOURCE_DRIFT,
    "REPORT_MISSING": DastPipelineOutcomeCode.INVALID_RESULT,
    "REPORT_INVALID": DastPipelineOutcomeCode.INVALID_RESULT,
    "AUDIT_INCOMPLETE": DastPipelineOutcomeCode.INVALID_RESULT,
    "PROVIDER_CREDENTIALS_EXPIRED": DastPipelineOutcomeCode.PROVIDER_CREDENTIALS_EXPIRED,
}

_DEGRADED_STATUS_CODES = {
    DastRunState.COMPLETED_WITH_DEGRADATION: DastPipelineOutcomeCode.COMPLETED_WITH_DEGRADATION,
    DastRunState.FAILED_WITH_PARTIAL_RESULTS: DastPipelineOutcomeCode.FAILED_WITH_PARTIAL_RESULTS,
    DastRunState.STOPPED: DastPipelineOutcomeCode.CANCELLED,
}


def classify_dast_execution_result(result) -> ClassifiedDastOutcome | None:
    """
    Map a typed connector result to a public outcome code; only a refused launch also carries the provider's own
    text, in ``refusal``.

    Returns None while the provider run is not settled, which the caller retries.
    """
    state = result.outcome.state
    provider_reason = getattr(result.outcome, "reason_code", None)
    if state in {DastConnectorOutcomeState.STOP_PENDING, DastConnectorOutcomeState.UNREACHABLE}:
        return None
    if state is DastConnectorOutcomeState.CANCELLED_BEFORE_START:
        return ClassifiedDastOutcome(code=DastPipelineOutcomeCode.CANCELLED, degraded=True)
    if state is DastConnectorOutcomeState.REFUSED:
        return ClassifiedDastOutcome(
            code=_PROVIDER_REASON_CODES.get(provider_reason, DastPipelineOutcomeCode.REQUEST_REFUSED),
            degraded=True,
            refusal=result.outcome.refusal,
        )

    terminal_result = result.terminal_result
    if state is not DastConnectorOutcomeState.TERMINAL or terminal_result is None:
        return ClassifiedDastOutcome(code=DastPipelineOutcomeCode.INVALID_RESULT, degraded=True)
    report = getattr(terminal_result, "report", None)
    findings = report.get("findings") if isinstance(report, dict) else None
    return classify_terminal_run(
        terminal_result.status,
        has_findings=isinstance(findings, list) and bool(findings),
        provider_reason=provider_reason,
    )


def classify_terminal_run(
    status: DastRunState, *, has_findings: bool, provider_reason: str | None = None,
) -> ClassifiedDastOutcome:
    """The pipeline outcome of a provider run that ended in ``status``."""
    if status in _DEGRADED_STATUS_CODES:
        return ClassifiedDastOutcome(code=_DEGRADED_STATUS_CODES[status], degraded=True)
    if status is DastRunState.SUCCEEDED:
        code = DastPipelineOutcomeCode.SUCCESS_WITH_FINDINGS if has_findings else DastPipelineOutcomeCode.SUCCESS_CLEAN
        return ClassifiedDastOutcome(code=code, degraded=False)
    if status is DastRunState.FAILED:
        return ClassifiedDastOutcome(
            code=_PROVIDER_REASON_CODES.get(provider_reason, DastPipelineOutcomeCode.PROVIDER_FAILED),
            degraded=True,
        )
    return ClassifiedDastOutcome(code=DastPipelineOutcomeCode.INVALID_RESULT, degraded=True)


def record_dast_pipeline_outcome(pipeline_id: str, code: DastPipelineOutcomeCode, *, refusal: str = "") -> None:
    """Persist one normalized outcome on exactly one standalone DAST pipeline."""
    code = DastPipelineOutcomeCode(code)
    with transaction.atomic():
        pipeline = lock_existing_pipeline(pipeline_id)
        if pipeline.execution_type != PipelineExecutionType.DAST:
            msg = "DAST outcomes can be recorded only on standalone DAST pipelines."
            raise ValueError(msg)
        with LaunchDataEdit(pipeline) as launch_data:
            launch_data.merge({"dast_outcome": RecordedDastOutcome(code, refusal).as_dict()})


@dataclass(frozen=True, slots=True)
class RecordedDastOutcome:

    """The outcome a DAST pipeline ended with, as its launch data stores it."""

    VERSION: ClassVar[str] = "1"

    code: DastPipelineOutcomeCode
    #: What the provider said when it refused the launch; blank for every other outcome.
    refusal: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "version": self.VERSION, "code": self.code.value, **({"refusal": self.refusal} if self.refusal else {}),
        }

    @classmethod
    def of(cls, pipeline: AISTPipeline) -> RecordedDastOutcome | None:
        """The pipeline's recorded outcome; None when it has none, or one this version does not read."""
        stored = (pipeline.launch_data or {}).get("dast_outcome")
        if pipeline.execution_type != PipelineExecutionType.DAST or not isinstance(stored, dict):
            return None
        match stored:
            case {"version": cls.VERSION, "code": str(code), **rest} if (
                code in DastPipelineOutcomeCode and set(rest) <= {"refusal"}
            ):
                return cls(DastPipelineOutcomeCode(code), rest.get("refusal", ""))
            case _:
                return None


def public_dast_outcome_code(pipeline: AISTPipeline) -> str | None:
    """Return a validated public code from persisted pipeline data."""
    outcome = RecordedDastOutcome.of(pipeline)
    return outcome.code.value if outcome else None
