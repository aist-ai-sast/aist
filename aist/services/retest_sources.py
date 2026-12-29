"""Which kind of re-test a pipeline's findings take, and settling the pipelines that are one."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import transaction

from aist.launch_data import PipelineLaunchData
from aist.models import AISTPipeline, PipelineExecutionType, PipelineLaunchRequest
from aist.services.dast_retests import DastRetestRun, DastRetestSource
from aist.services.finding_retests import RetestRequestError, RetestSource
from aist.services.pipeline_lifecycle import lock_pipeline
from aist.services.retest_answers import apply_retest_answers
from aist.services.sast_retests import SastRetestRun, SastRetestSource

if TYPE_CHECKING:
    from collections.abc import Iterable

    from dojo.models import Finding


def retest_source(pipeline: AISTPipeline) -> RetestSource:
    """The re-tests of the pipeline's findings; raises :class:`RetestRequestError` for one that has none."""
    if pipeline.dast_binding_id is not None:
        return DastRetestSource(pipeline)
    if pipeline.execution_type == PipelineExecutionType.SAST:
        return SastRetestSource(pipeline)
    msg = "The findings of this pipeline cannot be re-tested."
    raise RetestRequestError(msg)


def retest_source_of(findings: Iterable[Finding]) -> RetestSource:
    """The latest pipeline that reported any of the findings; whether it can take all of them is its own answer."""
    pipeline = AISTPipeline.objects.filter(tests__finding__in=findings).order_by("-created").first()
    if pipeline is None:
        msg = "No pipeline reported these findings."
        raise RetestRequestError(msg)
    return retest_source(pipeline)


def retest_launch(pipeline_id: str) -> PipelineLaunchRequest | None:
    """The launch request of a pipeline that re-tests findings; None for any other pipeline."""
    return PipelineLaunchRequest.objects.select_related("requester").filter(
        pipeline_id=pipeline_id, initial_launch_data_snapshot__has_key=PipelineLaunchData.RETEST_KEY,
    ).first()


def settle_retest(pipeline_id: str) -> None:
    """Answer for the findings a re-test pipeline has not answered for yet; one with its answer keeps it."""
    launch = retest_launch(pipeline_id)
    if launch is None:
        return
    with transaction.atomic():
        pipeline = lock_pipeline(pipeline_id, related=("project_version",))
        if pipeline is None:
            return
        request = PipelineLaunchData(launch.get_initial_launch_data_snapshot()).retest
        kind = DastRetestRun if launch.execution_type == PipelineExecutionType.DAST else SastRetestRun
        run = kind(pipeline, request)
        apply_retest_answers(
            pipeline=pipeline, request=request, answers=run.answers(), environment=run.environment,
            user=launch.requester,
        )
