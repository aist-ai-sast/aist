"""
What the web side and the worker side of a DAST run's queue share.

A web process serves the queue (:mod:`aist.services.dast_queue`) and a worker reaches the gateway for
it (:mod:`aist.services.dast_queue_gateway`). They meet here: which run a pipeline names, the
snapshot a worker stored for it, and the short-lived answers one side leaves in the shared cache for
the other.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from django.core.cache import caches
from django.utils import timezone

from aist.models import DastExecutionState, DastQueueSnapshot, PipelineExecutionType
from aist.services.pipeline_lifecycle import is_terminal_pipeline_status
from aist.utils.cache import QUEUE_CACHE_ALIAS

if TYPE_CHECKING:
    from datetime import datetime

    from aist.models import AISTPipeline, OrgIntegration

logger = logging.getLogger(__name__)

#: How long one command's receipt or refusal stays collectable by the page that sent it.
COMMAND_OUTCOME_SECONDS = 600

#: How long a queue stored before a command's answer is known to be out of date because of it.
COMMAND_ANSWERED_SECONDS = 24 * 60 * 60


class QueueErrorCode(StrEnum):

    """Why AIST itself, rather than the gateway, has no queue to address."""

    NO_RUN = "NO_RUN"
    RUN_NOT_REPORTED = "RUN_NOT_REPORTED"


class DastQueueError(RuntimeError):

    """A failure the operator should see as a failure, with a stable code."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class QueueUnavailable:

    """Why there is nothing to show, in words a page can print without alarming anyone."""

    code: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class QueueCommand:

    """One operator decision: the action and item it names, never an address."""

    action: str
    item_id: str
    values: dict[str, Any]
    #: Minted by the browser per decision, so an identical retry is the same decision.
    request_id: str
    expected_revision: int
    actor: str


class CommandState(StrEnum):
    QUEUED = "queued"
    DONE = "done"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CommandOutcome:

    """What one operator command produced, as the page needs to read it."""

    state: CommandState
    accepted: bool = False
    receipt: dict[str, Any] = field(default_factory=dict)
    refusal: dict[str, Any] = field(default_factory=dict)
    #: When the answer was stored; a queue read from then on shows what the command did.
    answered_at: datetime | None = None

    @property
    def done(self) -> bool:
        return self.state == CommandState.DONE


# ---------------------------------------------------------------------------
# The run and its snapshot.
# ---------------------------------------------------------------------------


def run_id_of(pipeline: AISTPipeline) -> str:
    """The provider's run id for this pipeline; "" while it names none."""
    if pipeline.execution_type != PipelineExecutionType.DAST:
        return ""
    try:
        state = pipeline.dast_execution_state
    except DastExecutionState.DoesNotExist:
        return ""
    return (state.run_id or "").strip()


def integration_of(pipeline: AISTPipeline) -> OrgIntegration | None:
    binding = pipeline.dast_binding
    if binding is None:
        return None
    return binding.target.integration


def snapshot_of(pipeline: AISTPipeline) -> DastQueueSnapshot | None:
    return DastQueueSnapshot.objects.filter(pipeline=pipeline).first()


def no_run(pipeline: AISTPipeline) -> QueueUnavailable:
    """Why there is no run to read: not yet reported, or never recorded at all."""
    if pipeline.execution_type == PipelineExecutionType.DAST and not is_terminal_pipeline_status(pipeline.status):
        return QueueUnavailable(
            QueueErrorCode.RUN_NOT_REPORTED,
            "The provider has not reported a run id to AIST yet, so its queue cannot be addressed.",
        )
    return QueueUnavailable(QueueErrorCode.NO_RUN, "This pipeline has no DAST run to read.")


# ---------------------------------------------------------------------------
# The shared cache.
# ---------------------------------------------------------------------------


def cache_get(key: str) -> Any:
    """
    Read one key, treating an unreachable cache as an empty one.

    Nothing kept here is authoritative, so a cache that is down costs another read or another wait,
    and never the request that was asking.
    """
    try:
        return caches[QUEUE_CACHE_ALIAS].get(key)
    except Exception:
        logger.warning("DAST queue cache could not be read", exc_info=True)
        return None


def cache_set(key: str, value: Any, *, timeout: int) -> bool:
    """Write one key; False when the cache is unreachable."""
    try:
        caches[QUEUE_CACHE_ALIAS].set(key, value, timeout=timeout)
    except Exception:
        logger.warning("DAST queue cache could not be written", exc_info=True)
        return False
    return True


def cache_add(key: str, value: Any, *, timeout: int) -> bool:
    """Write one key nobody holds; False when it is already held or the cache is unreachable."""
    try:
        return bool(caches[QUEUE_CACHE_ALIAS].add(key, value, timeout=timeout))
    except Exception:
        logger.warning("DAST queue cache could not be written", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Commands: the worker's answers, left where the web side collects them.
# ---------------------------------------------------------------------------


def _outcome_key(pipeline_id: str, actor: str, request_id: str) -> str:
    """
    Where one command's answer waits for the page that sent it.

    The operator is part of the key: ``request_id`` is minted by the browser, so without it one
    reader of this pipeline could collect -- or overwrite -- a receipt another operator is waiting
    for, with the reason they typed in it. Both travel as one digest: the store is shared by every
    process, and a digest keeps an operator's name out of it while making the two fields impossible
    to spell into one another.
    """
    identity = hashlib.sha256(f"{actor}\0{request_id}".encode()).hexdigest()
    return f"aist:dast-queue:outcome:{pipeline_id}:{identity}"


def _answered_key(pipeline_id: str) -> str:
    return f"aist:dast-queue:answered:{pipeline_id}"


def names_one_question(pipeline_id: str, *, actor: str, request_id: str, question: dict[str, Any]) -> bool:
    """
    Whether this ``request_id`` still stands for ``question``: false once it was used for another one, whose
    answer would otherwise be collected as this one's.
    """
    key = f"{_outcome_key(pipeline_id, actor, request_id)}:question"
    digest = hashlib.sha256(json.dumps(question, sort_keys=True).encode()).hexdigest()
    return cache_add(key, digest, timeout=COMMAND_OUTCOME_SECONDS) or cache_get(key) in {None, digest}


def mark_queued(pipeline_id: str, *, actor: str, request_id: str) -> None:
    """
    Say this request is on its way, without overwriting an answer it already has: a reloaded page or a
    retried click may send the same ``request_id`` twice.
    """
    cache_add(
        _outcome_key(pipeline_id, actor, request_id),
        asdict(CommandOutcome(state=CommandState.QUEUED)),
        timeout=COMMAND_OUTCOME_SECONDS,
    )


def store_outcome(pipeline_id: str, *, actor: str, request_id: str, outcome: CommandOutcome) -> bool:
    """Leave one answer where the page that asked for it can collect it; False when it could not be stored."""
    return cache_set(
        _outcome_key(pipeline_id, actor, request_id),
        asdict(replace(outcome, answered_at=outcome.answered_at or timezone.now())),
        timeout=COMMAND_OUTCOME_SECONDS,
    )


def store_command_outcome(pipeline_id: str, command: QueueCommand, outcome: CommandOutcome) -> None:
    """Date one command's answer and leave it where the page that sent it can collect it."""
    answered_at = timezone.now()
    cache_set(_answered_key(pipeline_id), answered_at, timeout=COMMAND_ANSWERED_SECONDS)
    stored = store_outcome(
        pipeline_id, actor=command.actor, request_id=command.request_id,
        outcome=replace(outcome, answered_at=answered_at),
    )
    if not stored:
        # The command was sent and the gateway answered; only the answer was lost. The operator is
        # left to read the result off the queue itself, and may well send the command again, so the
        # answer goes to the log loudly enough to reconstruct what was applied.
        logger.error(
            "DAST queue command answer not stored for pipeline %s request %r: accepted=%s %r",
            pipeline_id, command.request_id, outcome.accepted, outcome.refusal or outcome.receipt,
        )


def command_outcome(pipeline: AISTPipeline, actor: str, request_id: str) -> CommandOutcome:
    """What became of one command this operator sent."""
    stored = cache_get(_outcome_key(str(pipeline.id), actor, request_id))
    return CommandOutcome(**stored) if stored else CommandOutcome(state=CommandState.UNKNOWN)


def last_command_answered_at(pipeline: AISTPipeline) -> datetime | None:
    """When the latest command on this run's queue was answered; None once that is forgotten."""
    return cache_get(_answered_key(str(pipeline.id)))
