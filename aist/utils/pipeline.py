from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from celery import states
from celery.result import AsyncResult
from django.db import transaction
from django.utils import timezone

from aist.execution.contracts import ExecutionCancellationMode
from aist.execution.observability import AuditContext, audit_event
from aist.execution.registry import execution_driver_registry
from aist.integrations.dast_report import DEGRADED_DELIVERY, DeliveryQuality, optional_member
from aist.launch_data import PipelineLaunchData
from aist.logging_transport import uninstall_pipeline_file_logging
from aist.models import (
    AISTPipeline,
    AISTStatus,
    DastExecutionOutcome,
    DastExecutionState,
    DastRunMetadata,
    PipelineExecutionType,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
)
from aist.services.local_triage import cancel_open_batches
from aist.services.pipeline_lifecycle import (
    TERMINAL_PIPELINE_STATUSES,
    is_terminal_pipeline_status,
    lock_existing_pipeline,
    transition_pipeline_status,
)
from aist.signals import pipeline_finished
from aist.utils.pipeline_imports import cleanup_pipeline_containers
from aist.utils.reconciliation import reconcile_pipeline_orphans

if TYPE_CHECKING:
    from collections.abc import Callable

_logger = logging.getLogger(__name__)


def get_terminal_pipeline_statuses() -> set[str]:
    return set(TERMINAL_PIPELINE_STATUSES)


def has_unfinished_pipeline(project_version) -> bool:
    return (
        AISTPipeline.objects.filter(project_version=project_version)
        .exclude(status__in=get_terminal_pipeline_statuses())
        .exists()
    )


def set_pipeline_status(
    pipeline: AISTPipeline,
    new_status: str,
    *,
    update_fields_extra: list[str] | None = None,
) -> bool:
    extras = update_fields_extra or []
    result = transition_pipeline_status(
        pipeline.pk,
        new_status,
        field_updates={field: getattr(pipeline, field) for field in extras},
        update_fields=extras,
    )
    pipeline.status = result.pipeline.status
    pipeline.started = result.pipeline.started
    pipeline.finished_at = result.pipeline.finished_at
    pipeline.run_task_id = result.pipeline.run_task_id
    return result.changed


def send_or_finish_degraded(pipeline_id: str, send: Callable[[], object], log) -> None:
    """Call ``send``, which queues the pipeline's next task; when the broker refuses it, finish with warnings."""
    try:
        send()
    except Exception:
        log.exception("The next task of pipeline %s could not be queued", pipeline_id)
        finish_pipeline(pipeline_id, degraded=True)


def finish_pipeline(pipeline_id: str, *, degraded: bool = False) -> None:
    """
    Repair the pipeline's links, then set FINISHED, or FINISHED_WITH_WARNINGS when `degraded` or links stay broken;
    never raises.
    """
    try:
        remaining_violations = reconcile_pipeline_orphans(
            pipeline_id=pipeline_id, dry_run=False, logger=_logger,
        ).remaining_violations
    except Exception:
        _logger.exception("Pipeline reconciliation failed (pipeline_id=%s)", pipeline_id)
        remaining_violations = 1

    try:
        _finalize_pipeline_status(pipeline_id, degraded=degraded, remaining_violations=remaining_violations)
    except Exception:
        _logger.exception("Failed to set terminal status (pipeline_id=%s)", pipeline_id)


def finished_pipeline_status(
    *, degraded: bool, dast_delivery_quality: DeliveryQuality | None = None, remaining_violations: int = 0,
) -> AISTStatus:
    """The terminal status of a pipeline: with warnings when anything degraded what it delivered."""
    if degraded or dast_delivery_quality in DEGRADED_DELIVERY or remaining_violations > 0:
        return AISTStatus.FINISHED_WITH_WARNINGS
    return AISTStatus.FINISHED


def _finalize_pipeline_status(pipeline_id: str, *, degraded: bool, remaining_violations: int) -> None:
    with transaction.atomic():
        pipeline = lock_existing_pipeline(pipeline_id)
        if is_terminal_pipeline_status(pipeline.status):
            # Already finished - skip to avoid overwriting a terminal status
            # (e.g. FINISHED -> FINISHED_WITH_WARNINGS on a stale degraded=True call).
            return
        launch_data_degraded = PipelineLaunchData(pipeline.launch_data).has_analyzer_degraded_reasons
        try:
            stored_delivery_quality = pipeline.dast_run_metadata.delivery_quality
        except DastRunMetadata.DoesNotExist:
            stored_delivery_quality = None
        dast_delivery_quality = optional_member(stored_delivery_quality, DeliveryQuality)
        target_status = finished_pipeline_status(
            degraded=degraded or launch_data_degraded,
            dast_delivery_quality=dast_delivery_quality,
            remaining_violations=remaining_violations,
        )
        set_pipeline_status(pipeline, target_status)
        transaction.on_commit(lambda: pipeline_finished.send(
            sender=AISTPipeline, pipeline_id=pipeline_id,
        ))
    uninstall_pipeline_file_logging(pipeline_id)


def create_pipeline_object(
    aist_project,
    project_version,
    pull_request,
    *,
    status: str = AISTStatus.ADMITTED,
    execution_type: str = PipelineExecutionType.SAST,
    trigger_project_version=None,
    dast_binding=None,
):
    return AISTPipeline.objects.create(
        id=uuid.uuid4().hex[:8],
        project=aist_project,
        project_version=project_version,
        trigger_project_version=trigger_project_version,
        dast_binding=dast_binding,
        execution_type=execution_type,
        pull_request=pull_request,
        status=status,
    )


def _revoke_task(task_id: str | None, *, terminate: bool = True) -> None:
    """Safely revoke a Celery task by its ID if it is still running."""
    if not task_id:
        return
    try:
        result = AsyncResult(task_id)
        if result.state not in states.READY_STATES:
            result.revoke(terminate=terminate)
    except Exception:
        _logger.exception("Failed to revoke Celery task: %s", task_id)


def stop_pipeline(pipeline: AISTPipeline) -> None:
    """
    Stop the pipeline.

    A cooperatively cancelled (DAST) run is asked to stop. Any other has its run and dedup-watcher tasks revoked,
    its containers torn down, its terminal status set and its open local triage batches cancelled.
    """
    driver = execution_driver_registry.resolve(pipeline.execution_type)
    if driver.cancellation_mode == ExecutionCancellationMode.COOPERATIVE:
        _request_dast_pipeline_stop(pipeline.id)
        return

    with transaction.atomic():
        cleanup_pipeline_containers(pipeline.id)

        run_id = getattr(pipeline, "run_task_id", None)
        watch_id = getattr(pipeline, "watch_dedup_task_id", None)
        _revoke_task(run_id)
        _revoke_task(watch_id)

        pipeline.run_task_id = None
        pipeline.watch_dedup_task_id = None
    finish_pipeline(pipeline.id)
    # The terminal transition cancels open batches; a pipeline finished already, e.g. one being retriaged, has none.
    cancel_open_batches(pipeline.id)


def _signal_execution_containers(pipeline_id: str) -> None:
    """
    Ask the worker to signal this pipeline's execution containers.

    The Docker socket belongs to the worker alone, so the signal is dispatched rather than sent
    from here: a stop requested in the web process and swept in the web process reaches nothing.
    Imported inside the call because the task module imports this one.
    """
    from aist.tasks.pipeline import stop_pipeline_execution  # noqa: PLC0415 -- breaks an import cycle

    stop_pipeline_execution.delay(pipeline_id)


def _request_dast_pipeline_stop(pipeline_id: str) -> None:
    """Persist DAST cancellation before signalling its connector container."""
    finish_without_provider = False
    task_id = None
    with transaction.atomic():
        launch_request = (
            PipelineLaunchRequest.objects
            .select_for_update()
            .filter(pipeline_id=pipeline_id)
            .first()
        )
        pipeline = lock_existing_pipeline(pipeline_id)
        if is_terminal_pipeline_status(pipeline.status):
            return
        execution_state = DastExecutionState.objects.select_for_update().get(pipeline=pipeline)
        if execution_state.cancel_requested_at is None:
            execution_state.cancel_requested_at = timezone.now()
        execution_state.outcome = DastExecutionOutcome.STOP_PENDING
        execution_state.save(update_fields=["cancel_requested_at", "outcome", "updated"])
        task_id = pipeline.run_task_id
        # A recovery outbox is PUBLISHED too: only an absent provider identity permits
        # cancellation before dispatch to finish locally instead of reaching a connector.
        cancelled_before_dispatch = (
            launch_request is not None
            and launch_request.state != PipelineLaunchRequestState.DISPATCHED
            and not execution_state.run_id
        )
        nothing_to_cancel_remotely = not execution_state.run_id and not pipeline.run_task_id
        if cancelled_before_dispatch or nothing_to_cancel_remotely:
            if launch_request is not None:
                launch_request.state = PipelineLaunchRequestState.CANCELLED
                launch_request.save(update_fields=["state", "updated"])
            execution_state.outcome = DastExecutionOutcome.CANCELLED_BEFORE_START
            execution_state.save(update_fields=["outcome", "updated"])
            finish_without_provider = True
        transaction.on_commit(lambda: _signal_execution_containers(pipeline_id))
        transaction.on_commit(
            lambda: audit_event(
                "dast_cancel_requested",
                context=AuditContext(
                    organization_id=pipeline.project.organization_id,
                    project_id=pipeline.project_id,
                    integration_id=(
                        launch_request.dast_binding.target.integration_id
                        if launch_request is not None and launch_request.dast_binding_id is not None
                        else None
                    ),
                    binding_id=launch_request.dast_binding_id if launch_request is not None else None,
                    request_id=launch_request.pk if launch_request is not None else None,
                    pipeline_id=pipeline.id,
                ),
            ),
        )

    if finish_without_provider:
        _revoke_task(task_id)
        finish_pipeline(pipeline_id, degraded=True)
