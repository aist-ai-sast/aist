"""
Serving and steering one DAST run's work queue from a web process.

AIST owns none of the queue's meaning. The gateway sends the vocabulary, the per-row affordances and
the form fields; this service serves the last payload a worker read, its rows titled and in the
column order a page asks for, and hands one authorized operator decision to a worker.

Two boundaries decide the shape of everything here:

- **Only a worker may reach the gateway.** The route runs through the integration's VPN sidecar,
  which needs the Docker socket; a web process has neither. So nothing on a request path calls the
  gateway. A read serves the stored snapshot and asks a worker to refresh it when it is old; a
  command is handed to a worker and its answer collected afterwards.
- **A command never carries an address from the browser.** The browser names an action and an item;
  the worker re-reads that item, takes the method and href the gateway published for it, and drops
  every field that action did not declare writable.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from django.utils import timezone

from aist.integrations.dast_queue_contract import token_split
from aist.models import PipelineExecutionType
from aist.services.dast_queue_state import (
    DastQueueError,
    QueueCommand,
    QueueErrorCode,
    QueueUnavailable,
    cache_add,
    cache_get,
    cache_set,
    integration_of,
    last_command_answered_at,
    mark_queued,
    no_run,
    run_id_of,
    snapshot_of,
)
from aist.services.pipeline_lifecycle import is_terminal_pipeline_status
from aist.tasks.dast_queue import apply_dast_queue_command, refresh_dast_queue
from aist.utils.ordering import RequestedOrdering, ordering_choices, sorted_missing_last

if TYPE_CHECKING:
    from datetime import datetime

    from aist.models import AISTPipeline, DastQueueSnapshot

logger = logging.getLogger(__name__)

#: How old a snapshot may be before a read asks for a fresh one. The gateway states its own cadence
#: in the descriptor; this is the fallback for a pipeline whose descriptor has never been read.
DEFAULT_REFRESH_SECONDS = 60

#: Bounds how often a stale snapshot asks for a refresh, so a page open in ten tabs still asks the
#: worker once.
REFRESH_DEBOUNCE_SECONDS = 20

#: How long pages may go on asking without a newer snapshot before they say nothing is reading the
#: gateway, and how long after the last of them asked that wait is forgotten.
REFRESH_OVERDUE_SECONDS = 60
REFRESH_WAIT_MEMORY_SECONDS = 120


@dataclass(frozen=True, slots=True)
class QueueView:

    """What a page can render right now, and how fresh it is."""

    run_id: str
    page: dict[str, Any]
    descriptor: dict[str, Any]
    fetched_at: datetime | None = None
    #: The interval at which this queue is due to be re-read.
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    #: A newer snapshot is due, and a worker is asked for it.
    stale: bool = False
    #: The snapshot asked for has not come: nothing is reading the gateway.
    overdue: bool = False
    #: Nothing has been stored yet, and a worker is asked for the first snapshot.
    reading: bool = False
    unavailable: QueueUnavailable | None = None

    @property
    def available(self) -> bool:
        return self.unavailable is None and bool(self.page)


def queue_is_addressable(pipeline: AISTPipeline) -> bool:
    """
    Whether this pipeline's queue is worth a block on the page.

    A run id is what addresses the queue, and AIST records one as soon as its connector reports that
    the provider accepted the run. A pipeline still going may not have one yet, and silence would
    read as "this build has no such feature" -- so the block is offered and says what it waits for.
    A finished pipeline that never recorded one has nothing to say and gets no block.
    """
    if pipeline.execution_type != PipelineExecutionType.DAST or integration_of(pipeline) is None:
        return False
    if snapshot_of(pipeline) is not None:
        return True
    return bool(run_id_of(pipeline)) or not is_terminal_pipeline_status(pipeline.status)


def _refresh_interval(snapshot: DastQueueSnapshot) -> int:
    hints = (snapshot.descriptor or {}).get("client_hints") or {}
    return int(hints.get("poll_interval_seconds") or DEFAULT_REFRESH_SECONDS)


def read_queue(pipeline: AISTPipeline) -> QueueView:
    """
    What a page can render, from the snapshot a worker last stored.

    Nothing here reaches the gateway: a stale or missing snapshot asks a worker for a fresh one and
    the page shows what it has meanwhile.
    """
    snapshot = snapshot_of(pipeline)
    if snapshot is None:
        run_id = run_id_of(pipeline)
        if not run_id:
            return QueueView(run_id="", page={}, descriptor={}, unavailable=no_run(pipeline))
        return QueueView(
            run_id=run_id, page={}, descriptor={}, reading=True, overdue=_await_refresh(pipeline, None),
        )

    stale = _is_stale(pipeline, snapshot)
    unavailable = None
    if snapshot.unavailable_code:
        unavailable = QueueUnavailable(snapshot.unavailable_code, snapshot.unavailable_detail)
    return QueueView(
        run_id=snapshot.run_id,
        page={} if unavailable else snapshot.page or {},
        descriptor={} if unavailable else snapshot.descriptor or {},
        fetched_at=snapshot.fetched_at,
        refresh_seconds=_refresh_interval(snapshot),
        stale=stale,
        overdue=stale and _await_refresh(pipeline, snapshot.fetched_at),
        unavailable=unavailable,
    )


def _is_stale(pipeline: AISTPipeline, snapshot: DastQueueSnapshot) -> bool:
    """Whether a newer snapshot is due, by a command, by the run it describes or by its age."""
    if snapshot.fetched_at is None:
        return True
    answered_at = last_command_answered_at(pipeline)
    if answered_at is not None and snapshot.fetched_at < answered_at:
        return True
    if _is_frozen(snapshot):
        return False
    run_id = run_id_of(pipeline)
    if run_id and snapshot.run_id != run_id:
        return True
    return (timezone.now() - snapshot.fetched_at).total_seconds() > _refresh_interval(snapshot)


def _is_frozen(snapshot: DastQueueSnapshot) -> bool:
    """Whether the run has finished: only an operator's command still changes its queue."""
    return bool((snapshot.page or {}).get("mutations_frozen"))


def _refresh_debounce_key(pipeline: AISTPipeline) -> str:
    return f"aist:dast-queue:refreshing:{pipeline.id}"


def _refresh_wait_key(pipeline: AISTPipeline) -> str:
    return f"aist:dast-queue:awaited-since:{pipeline.id}"


def _await_refresh(pipeline: AISTPipeline, fetched_at: datetime | None) -> bool:
    """
    Ask a worker for a snapshot newer than ``fetched_at``, at most once per debounce window.

    True when pages have been asking for it too long, or when the shared cache is unreachable: with
    nothing to bound the asking, no worker is asked.
    """
    now = timezone.now()
    waiting_since = cache_get(_refresh_wait_key(pipeline))
    if waiting_since is None or (fetched_at is not None and waiting_since <= fetched_at):
        waiting_since = now
    if not cache_set(_refresh_wait_key(pipeline), waiting_since, timeout=REFRESH_WAIT_MEMORY_SECONDS):
        return True
    if cache_add(_refresh_debounce_key(pipeline), value=True, timeout=REFRESH_DEBOUNCE_SECONDS):
        try:
            refresh_dast_queue.delay(str(pipeline.id))
        except Exception:
            # The queue is read on the way to rendering a page. A broker that will not take the read
            # costs the operator freshness, and they keep the snapshot they had, with its age on it,
            # instead of losing the page.
            logger.warning("DAST queue refresh could not be dispatched for %s", pipeline.id, exc_info=True)
    return (now - waiting_since).total_seconds() > REFRESH_OVERDUE_SECONDS


def request_refresh(pipeline: AISTPipeline) -> datetime | None:
    """
    Ask a worker to read the gateway now, whatever the snapshot's age; raises if none can be asked.

    Returns when it was asked, which the snapshot it brings is dated after. None when Refresh reads
    nothing: the pipeline names no run, or its run has finished and no command is waiting to show.
    """
    snapshot = snapshot_of(pipeline)
    if not run_id_of(pipeline):
        return None
    if snapshot is not None and _is_frozen(snapshot) and not _is_stale(pipeline, snapshot):
        return None
    asked_at = timezone.now()
    refresh_dast_queue.delay(str(pipeline.id))
    cache_set(_refresh_debounce_key(pipeline), value=True, timeout=REFRESH_DEBOUNCE_SECONDS)
    return asked_at


def enqueue_command(pipeline: AISTPipeline, command: QueueCommand) -> None:
    """
    Hand one named command to a worker, which is the only process that may send it.

    The answer is collected afterwards with :func:`aist.services.dast_queue_state.command_outcome`,
    by the operator who sent it and under their own ``request_id`` -- the same id that makes an
    identical retry idempotent at the gateway.
    """
    if not run_id_of(pipeline):
        # Said the same way the read path says it: a run that has not been reported yet is a
        # different answer from a pipeline that will never name one.
        reason = no_run(pipeline)
        raise DastQueueError(reason.code, reason.detail)
    if integration_of(pipeline) is None:
        raise DastQueueError(QueueErrorCode.NO_RUN, "This pipeline's DAST connection is gone.")
    apply_dast_queue_command.delay(str(pipeline.id), **asdict(command))
    # Marked only once the broker has the command: a command that was never published must not
    # leave its page waiting on an answer no worker will ever write.
    mark_queued(str(pipeline.id), actor=command.actor, request_id=command.request_id)


# ---------------------------------------------------------------------------
# The stored rows as a page shows them.
# ---------------------------------------------------------------------------


class QueueRowOrder(StrEnum):

    """The queue columns a page can ask the rows to be ordered by."""

    JOB = "job"
    STATUS = "status"
    PHASE = "phase"
    ATTEMPT = "attempt"
    TOKENS = "tokens"


QUEUE_ORDERING_CHOICES = ordering_choices(QueueRowOrder)


def queue_row_title(row: dict[str, Any]) -> str:
    """The title a row is shown and ordered under: its queue item, else its objective, else its id."""
    return row.get("queue_item") or row.get("objective") or row.get("item_id") or ""


def _vocabulary_rank(descriptor: dict[str, Any], dimension: str) -> dict[str, int]:
    """Where each id sits in the gateway's own list for ``dimension``: the order the gateway declares."""
    entries = (descriptor.get("vocabulary") or {}).get(dimension) or []
    return {entry.get("id"): index for index, entry in enumerate(entries)}


def _row_order_key(column: QueueRowOrder, descriptor: dict[str, Any]):
    """How a row reads for ``column``; ``None`` when the row carries no value for it."""
    if column is QueueRowOrder.JOB:
        return lambda row: row["title"].casefold() or None
    if column is QueueRowOrder.ATTEMPT:
        return lambda row: row.get("attempt")
    if column is QueueRowOrder.TOKENS:
        return lambda row: (row.get("tokens") or {}).get("total")
    # Status and phase are both a row field named after the vocabulary dimension that lists its ids;
    # an id the vocabulary does not list has no place in its order.
    rank = _vocabulary_rank(descriptor, column.value)
    return lambda row: rank.get(row.get(column.value))


def _presented_row(row: dict[str, Any]) -> dict[str, Any]:
    """
    A stored row titled, its token split read by the contract's rule.

    A snapshot stored before the contract declared the split keeps the gateway's value as it was
    sent, and a finished run's snapshot is never read again, so the rule applies here as well.
    """
    presented = {**row, "title": queue_row_title(row)}
    split = token_split(row.get("tokens"))
    if split is None:
        presented.pop("tokens", None)
    else:
        presented["tokens"] = split
    return presented


def presented_page(page: dict[str, Any], descriptor: dict[str, Any], ordering: str) -> dict[str, Any]:
    """
    The stored page as the queue block shows it: every row titled, in one column's order if asked.

    ``ordering`` is a ``QUEUE_ORDERING_CHOICES`` value, or empty for the gateway's own order.
    Statuses and phases follow the order the gateway's vocabulary lists them in, never an alphabet
    AIST would impose. A row without a value for the column, or whose id the vocabulary does not
    list, comes after every row that has one in either direction, and rows that tie keep the
    gateway's order.
    """
    rows = [_presented_row(row) for row in page.get("items") or []]
    requested = RequestedOrdering.parse(ordering)
    if requested is not None:
        key = _row_order_key(QueueRowOrder(requested.key), descriptor)
        rows = sorted_missing_last(rows, key, descending=requested.descending)
    return {**page, "items": rows}
