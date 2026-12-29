from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from aist.models import AISTStatus, PipelineExecutionLease, PipelineLaunchRequest, PipelineLaunchRequestState
from aist.services.pipeline_lifecycle import TERMINAL_PIPELINE_STATUSES, transition_pipeline_status

# Requests in these states have not yet been handed to a worker; cancelling here only
# needs to flip the state and release any lease it already holds. DISPATCHED requests
# are out of scope on purpose: the caller must go through stop_pipeline() instead,
# because a worker may already be executing against the pipeline.
CANCELLABLE_STATES = frozenset({
    PipelineLaunchRequestState.PENDING,
    PipelineLaunchRequestState.CLAIMED,
    PipelineLaunchRequestState.PLANNED,
    PipelineLaunchRequestState.PUBLISHED,
})
#: A launch request that still waits for its run, or whose run has not ended.
UNFINISHED_LAUNCH = Q(state__in=CANCELLABLE_STATES) | (
    Q(state=PipelineLaunchRequestState.DISPATCHED) & ~Q(pipeline__status__in=TERMINAL_PIPELINE_STATUSES))


def cancel_launch_request(*, request_id: int, now=None) -> bool:
    """
    Atomically cancel a not-yet-dispatched request and release any lease it holds.

    Returns False when the request does not exist or has already left a cancellable
    state (raced with a claim/dispatch/expiry, or already terminal) — callers should
    treat that as a 409, not retry.
    """
    cancel_time = now or timezone.now()
    with transaction.atomic():
        launch_request = (
            PipelineLaunchRequest.objects
            .select_for_update()
            .filter(pk=request_id, state__in=CANCELLABLE_STATES)
            .first()
        )
        if launch_request is None:
            return False
        PipelineExecutionLease.objects.select_for_update().filter(
            request_id=request_id,
            released_at__isnull=True,
        ).update(released_at=cancel_time)
        updated = PipelineLaunchRequest.objects.filter(
            pk=request_id,
            state__in=CANCELLABLE_STATES,
        ).update(state=PipelineLaunchRequestState.CANCELLED, updated=cancel_time)
        if launch_request.pipeline_id is not None:
            transition_pipeline_status(
                launch_request.pipeline_id,
                AISTStatus.FINISHED_WITH_WARNINGS,
            )
        return bool(updated)
