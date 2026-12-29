"""Which findings are being re-tested now, read from the launches that were asked to."""

from __future__ import annotations

from django.db.models import Exists, OuterRef, Q, QuerySet, TextChoices

from aist.execution.cancellation import UNFINISHED_LAUNCH
from aist.launch_data import PipelineLaunchData
from aist.models import FindingRetest, PipelineLaunchRequest, PipelineLaunchRequestState


class RetestStage(TextChoices):

    """How far the re-test a finding is in has got."""

    QUEUED = "queued", "Re-test queued"
    RUNNING = "running", "Re-testing now"


class RetestFilter(TextChoices):

    """What a finding list can be narrowed to by re-tests."""

    IN_PROGRESS = "in_progress", "In progress"
    DONE = "done", "Re-tested"


#: A launch whose pipeline was deleted answers for nothing any more.
_UNDER_WAY = UNFINISHED_LAUNCH & ~Q(state=PipelineLaunchRequestState.DISPATCHED, pipeline=None)


def _stages(launches: QuerySet[PipelineLaunchRequest]) -> dict[int, RetestStage]:
    """The findings of these launches that have no answer yet."""
    launches = list(launches.filter(initial_launch_data_snapshot__has_key=PipelineLaunchData.RETEST_KEY))
    answered = set(FindingRetest.objects.filter(
        pipeline__in=[launch.pipeline_id for launch in launches]).values_list("pipeline", "finding"))
    return {
        subject.finding: (
            RetestStage.RUNNING if launch.state == PipelineLaunchRequestState.DISPATCHED else RetestStage.QUEUED)
        for launch in launches
        for subject in PipelineLaunchData(launch.get_initial_launch_data_snapshot()).retest.subjects
        if (launch.pipeline_id, subject.finding) not in answered
    }


def open_retests() -> dict[int, RetestStage]:
    """Every finding a re-test that has not ended covers. Spans organizations: narrow it to what the caller may read."""
    return _stages(PipelineLaunchRequest.objects.filter(_UNDER_WAY))


def open_retests_besides(launch: PipelineLaunchRequest) -> dict[int, RetestStage]:
    """The findings ``launch`` would re-test a second time, one it has just replaced in the queue included."""
    return _stages(
        PipelineLaunchRequest.objects.filter(_UNDER_WAY | Q(superseded_by=launch)).exclude(pk=launch.pk))


def filter_by_retest(findings: QuerySet, value: str) -> QuerySet:
    if value == RetestFilter.IN_PROGRESS:
        return findings.filter(pk__in=list(open_retests()))
    return findings.filter(Exists(FindingRetest.objects.filter(finding=OuterRef("pk"))))
