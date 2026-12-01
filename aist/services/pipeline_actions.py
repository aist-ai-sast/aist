"""
Pipeline actions: which actions a status change claims, the record of every run, its execution, and running one again.

Each run is recorded in the pipeline's ``launch_data.action_runs`` under its key. A key is claimed atomically and
never claimed twice, so a repeated status delivery does not run an action again; an operator's request to run an
action again claims the action's next attempt.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from aist.action_runs import ActionRun, ActionRunSource, ActionRunStatus, ActionSpec, base_run_key
from aist.actions import ActionSkippedError, IntegrationActionType, get_action_handler
from aist.authz.background import project_operation_actor
from aist.launch_data import PipelineLaunchData
from aist.models import AISTLaunchConfigAction, AISTPipeline, PipelineLaunchRequest
from aist.services.pipeline_lifecycle import TERMINAL_PIPELINE_STATUSES, LaunchDataEdit, lock_pipeline
from aist.utils.secrets import mask_sensitive_text
from aist.work_items.creation import ticket_filing_providers

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser

logger = logging.getLogger("aist")


class ActionRunRefusedError(Exception):

    """An operator's request to run an action cannot be accepted now."""


@dataclass(frozen=True)
class RerunnableAction:

    """An action an operator may run again: the key to request, and whether a run of it is still in progress."""

    key: str
    action_type: str
    source: ActionRunSource
    active: bool


def _store_run(launch_data: PipelineLaunchData, run: ActionRun) -> None:
    """Put ``run`` in place of the earlier state of the run with its key, or after the other runs."""
    runs = launch_data.action_runs
    index = next((i for i, stored in enumerate(runs) if stored.key == run.key), None)
    if index is None:
        runs.append(run)
    else:
        runs[index] = run
    launch_data.action_runs = runs


def record_action_run(pipeline_id: str, run: ActionRun) -> None:
    """Record ``run``, replacing the earlier state of the run with its key; its error and detail are masked."""
    recorded = run.model_copy(update={
        "error": mask_sensitive_text(run.error),
        "detail": mask_sensitive_text(run.detail),
        "updated_at": timezone.now(),
    })
    with transaction.atomic():
        pipeline = lock_pipeline(pipeline_id)
        if pipeline is None:
            return
        with LaunchDataEdit(pipeline) as launch_data:
            _store_run(launch_data, recorded)


def _claim_action_run(pipeline_id: str, run: ActionRun) -> bool:
    """Atomically record a pending ``run``; a key already recorded is never claimed again."""
    with transaction.atomic():
        pipeline = lock_pipeline(pipeline_id)
        if pipeline is None:
            return False
        with LaunchDataEdit(pipeline) as launch_data:
            if any(stored.key == run.key for stored in launch_data.action_runs):
                return False
            launch_data.action_runs = [*launch_data.action_runs, run]
            if run.source is ActionRunSource.ONE_OFF:
                launch_data.one_off_actions_done = sorted({*launch_data.one_off_actions_done, run.action.id})
            return True


def _launch_config_id(pipeline: AISTPipeline) -> int | None:
    launch_config_id = PipelineLaunchData(pipeline.launch_data).launch_config_id
    if launch_config_id:
        return int(launch_config_id)
    queue_item = PipelineLaunchRequest.objects.filter(pipeline_id=pipeline.id).order_by("-created").first()
    return queue_item.launch_config_id if queue_item else None


def _launch_config_payloads(pipeline: AISTPipeline, trigger_status: str) -> list[dict]:
    """The launch configuration's actions for ``trigger_status``: as snapshotted at launch, else as configured now."""
    launch_config_id = _launch_config_id(pipeline)
    if not launch_config_id:
        return []
    snapshot = PipelineLaunchData(pipeline.launch_data).launch_config_actions
    if snapshot is None:
        snapshot = [
            action.as_action_payload()
            for action in AISTLaunchConfigAction.objects.filter(launch_config_id=launch_config_id).order_by("pk")
        ]
    return [payload for payload in snapshot if isinstance(payload, dict) and payload.get("trigger_status") == trigger_status]


def integration_actions(pipeline: AISTPipeline) -> list[ActionSpec]:
    """The actions the pipeline's organization integrations run once it finishes: one per ticket-filing provider."""
    organization_id = pipeline.project.organization_id
    if organization_id is None:
        return []
    providers = ticket_filing_providers().filter(organization_id=organization_id).order_by("pk")
    return [
        ActionSpec(
            id=f"work-item-provider-{provider.pk}",
            action_type=IntegrationActionType.CREATE_WORK_ITEMS,
            config={"provider_id": provider.pk},
        )
        for provider in providers
    ]


def _status_candidates(pipeline: AISTPipeline, new_status: str) -> list[tuple[ActionRunSource, dict]]:
    """The action payloads a pipeline's arrival at ``new_status`` triggers, each with its source."""
    candidates = [(ActionRunSource.LAUNCH_CONFIG, raw) for raw in _launch_config_payloads(pipeline, new_status)]
    launch_data = PipelineLaunchData(pipeline.launch_data)
    one_off_done = set(launch_data.one_off_actions_done)
    candidates.extend(
        (ActionRunSource.ONE_OFF, raw)
        for raw in launch_data.one_off_actions
        if isinstance(raw, dict) and raw.get("trigger_status") == new_status and raw.get("id") not in one_off_done
    )
    if new_status in TERMINAL_PIPELINE_STATUSES:
        candidates.extend(
            (ActionRunSource.INTEGRATION, action.model_dump()) for action in integration_actions(pipeline)
        )
    return candidates


def claim_status_actions(pipeline_id: str, new_status: str) -> list[str]:
    """Claim every action the pipeline runs when it reaches ``new_status``; return the keys to execute."""
    pipeline = AISTPipeline.objects.select_related("project__product").filter(id=pipeline_id).first()
    if not pipeline:
        return []
    claimed: list[str] = []
    for source, raw in _status_candidates(pipeline, new_status):
        action = ActionSpec.from_payload(raw)
        if action is None:
            record_action_run(pipeline_id, ActionRun(
                base_key=base_run_key(source, str(raw.get("id") or ""), new_status),
                action_type=str(raw.get("action_type") or ""),
                trigger_status=new_status,
                source=source,
                status=ActionRunStatus.FAILED,
                error="Invalid action payload",
            ))
            continue
        run = ActionRun(
            base_key=base_run_key(source, action.id, new_status),
            action_type=action.action_type,
            trigger_status=new_status,
            source=source,
            status=ActionRunStatus.PENDING,
            action=action,
            updated_at=timezone.now(),
        )
        if _claim_action_run(pipeline_id, run):
            claimed.append(run.key)
    return claimed


def _start_action_run(pipeline_id: str, key: str) -> ActionRun | None:
    """Move a pending run to started and return it; None when it is not pending, so it runs at most once."""
    with transaction.atomic():
        pipeline = lock_pipeline(pipeline_id)
        if pipeline is None:
            return None
        with LaunchDataEdit(pipeline) as launch_data:
            run = next((stored for stored in launch_data.action_runs if stored.key == key), None)
            if run is None or run.status is not ActionRunStatus.PENDING or run.action is None:
                return None
            started = run.model_copy(update={"status": ActionRunStatus.STARTED, "updated_at": timezone.now()})
            _store_run(launch_data, started)
            return started


def _requester(run: ActionRun, pipeline: AISTPipeline) -> AbstractBaseUser | None:
    """The operator who requested ``run``, if they still may run the pipeline's administrative actions."""
    requester = get_user_model().objects.filter(pk=run.requested_by).first()
    return project_operation_actor(project=pipeline.project, requester=requester, administrative=True)


def execute_action_run(pipeline_id: str, key: str) -> None:
    """Run the pending action recorded under ``key`` and record its outcome."""
    run = _start_action_run(pipeline_id, key)
    if run is None:
        return
    handler = get_action_handler(run.action)
    if handler is None:
        record_action_run(pipeline_id, run.model_copy(update={"status": ActionRunStatus.FAILED, "error": "Handler not found"}))
        return
    pipeline = AISTPipeline.objects.select_related("project__product").get(id=pipeline_id)
    requested_by = None
    if run.requested_by is not None:
        requested_by = _requester(run, pipeline)
        if requested_by is None:
            record_action_run(pipeline_id, run.model_copy(update={
                "status": ActionRunStatus.SKIPPED,
                "detail": "The operator who requested this run may no longer run it.",
            }))
            return
    try:
        detail = handler.run(pipeline=pipeline, new_status=run.trigger_status, requested_by=requested_by)
    except ActionSkippedError as skipped:
        outcome = {"status": ActionRunStatus.SKIPPED, "detail": str(skipped)}
    except Exception as exc:
        logger.exception("Pipeline action %s failed (pipeline_id=%s)", key, pipeline_id)
        outcome = {"status": ActionRunStatus.FAILED, "error": str(exc)}
    else:
        outcome = {"status": ActionRunStatus.PERFORMED, "detail": detail or ""}
    record_action_run(pipeline_id, run.model_copy(update=outcome))


def rerunnable_actions(pipeline: AISTPipeline) -> list[RerunnableAction]:
    """
    The actions an operator may run again on this pipeline, in the order each was first run.

    A finished pipeline also offers each integration action that has not run on it yet, after the others.
    """
    now = timezone.now()
    latest: dict[str, ActionRun] = {}
    for run in PipelineLaunchData(pipeline.launch_data).action_runs:
        if run.action is not None:
            latest[run.base_key] = run
    offered = [
        RerunnableAction(key=base_key, action_type=run.action_type, source=run.source, active=run.in_progress(now))
        for base_key, run in latest.items()
    ]
    if pipeline.status in TERMINAL_PIPELINE_STATUSES:
        for action in integration_actions(pipeline):
            base_key = base_run_key(ActionRunSource.INTEGRATION, action.id, pipeline.status)
            if base_key not in latest:
                offered.append(RerunnableAction(
                    key=base_key, action_type=action.action_type, source=ActionRunSource.INTEGRATION, active=False,
                ))
    return offered


def _next_attempt(pipeline: AISTPipeline, base_key: str, runs: list[ActionRun]) -> ActionRun:
    """
    The pending next attempt of the action whose first run has ``base_key``, from its latest recorded run.

    An integration action a finished pipeline has not run yet gets its first attempt. Raises
    ``ActionRunRefusedError`` when the action is unknown or a run of it is still in progress.
    """
    same = [run for run in runs if run.base_key == base_key]
    if any(run.in_progress(timezone.now()) for run in same):
        msg = "A run of this action is still in progress."
        raise ActionRunRefusedError(msg)
    template = next((run for run in reversed(same) if run.action is not None), None)
    if template is not None:
        return template.model_copy(update={"attempt": max(run.attempt for run in same) + 1})
    action = next(
        (
            candidate for candidate in integration_actions(pipeline)
            if base_run_key(ActionRunSource.INTEGRATION, candidate.id, pipeline.status) == base_key
        ),
        None,
    )
    if action is None or pipeline.status not in TERMINAL_PIPELINE_STATUSES:
        msg = "This action cannot be run on this pipeline."
        raise ActionRunRefusedError(msg)
    return ActionRun(
        base_key=base_key,
        action_type=action.action_type,
        trigger_status=pipeline.status,
        source=ActionRunSource.INTEGRATION,
        status=ActionRunStatus.PENDING,
        action=action,
    )


def request_action_run(pipeline_id: str, key: str, user: AbstractBaseUser) -> str:
    """
    Claim a new run of the action an operator may run again under ``key``, requested by ``user``; return its key.

    Raises ``ActionRunRefusedError`` when the action is unknown or a run of it is still in progress.
    """
    with transaction.atomic():
        pipeline = lock_pipeline(pipeline_id, related=("project",))
        if pipeline is None:
            msg = "The pipeline does not exist."
            raise ActionRunRefusedError(msg)
        with LaunchDataEdit(pipeline) as launch_data:
            runs = launch_data.action_runs
            run = _next_attempt(pipeline, key, runs).model_copy(update={
                "status": ActionRunStatus.PENDING,
                "requested_by": user.pk,
                "error": "",
                "detail": "",
                "updated_at": timezone.now(),
            })
            launch_data.action_runs = [*runs, run]
            return run.key
