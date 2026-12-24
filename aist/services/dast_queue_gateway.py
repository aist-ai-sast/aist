"""
Reading and commanding one DAST run's queue at its gateway. Runs on a worker.

The route to a gateway runs through the integration's VPN sidecar, which needs the Docker socket a
web process does not have, so only the tasks in :mod:`aist.tasks.dast_queue` call this module.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from django.db.models import Q
from django.utils import timezone

from aist.integrations.dast_gateway_client import (
    DastGatewayClientError,
    scoped_dast_gateway_client,
)
from aist.integrations.dast_queue_contract import (
    MUTATION_TOP_LEVEL_FIELDS,
    DastQueueContractError,
    find_affordance,
    href_addresses_run,
    normalise_descriptor,
    normalise_page,
    normalise_receipt,
    normalise_refusal,
    submitted_values,
)
from aist.models import DastQueueSnapshot
from aist.services.dast_queue_state import (
    CommandOutcome,
    CommandState,
    DastQueueError,
    QueueCommand,
    QueueErrorCode,
    QueueUnavailable,
    integration_of,
    no_run,
    run_id_of,
    snapshot_of,
)

if TYPE_CHECKING:
    from datetime import datetime

    from aist.models import AISTPipeline, OrgIntegration

logger = logging.getLogger(__name__)

#: Fetch bounded pages through the existing gateway transport. Snapshot aggregation preserves
#: provider counts and presentation; it does not derive workflow facts from the rows.
SNAPSHOT_PAGE_LIMIT = 100

#: Gateway codes that mean "this run's queue is simply not available to us any more" rather than
#: "something is broken". An old run whose target left the token's allowlist answers one of these,
#: and a finished pipeline showing a quiet line is the correct rendering.
UNAVAILABLE_CODES = frozenset({"UNKNOWN_RUN", "POLICY_DENIED", "TOKEN_REJECTED", "AUTHENTICATION_FAILED"})


def refresh_snapshot(pipeline: AISTPipeline) -> DastQueueSnapshot:
    """
    Read the run's queue and store what it said, dated by when the read began.

    The provider's opaque continuations deliver one captured read while its live queue keeps
    changing. The next refresh starts a fresh read, including work discovered in the meantime.
    """
    started_at = timezone.now()
    run_id = run_id_of(pipeline)
    integration = integration_of(pipeline)
    if not run_id or integration is None:
        return _store_unavailable(pipeline, run_id, no_run(pipeline), started_at)
    snapshot = snapshot_of(pipeline)
    known_etag = snapshot.etag if snapshot is not None and snapshot.run_id == run_id else ""
    try:
        read = _read_from_gateway(integration, pipeline, run_id, known_etag, snapshot)
    except DastGatewayClientError as exc:
        if exc.code in UNAVAILABLE_CODES:
            return _store_unavailable(pipeline, run_id, QueueUnavailable(
                exc.code, "This run's queue is no longer available to AIST.",
            ), started_at)
        logger.warning("DAST queue refresh failed for pipeline %s: %s", pipeline.id, exc.code)
        raise DastQueueError(exc.code) from exc
    except DastQueueContractError as exc:
        logger.warning("DAST queue payload refused for pipeline %s: %s", pipeline.id, exc.code)
        return _store_unavailable(
            pipeline, run_id,
            QueueUnavailable(exc.code, "The gateway sent a queue this build will not render."), started_at,
        )

    if read is None:
        # Unchanged since the stored entity-tag: the snapshot holding it is still what the queue says.
        _read_before(pipeline, started_at).filter(etag=known_etag).update(
            fetched_at=started_at, updated=timezone.now(),
        )
        return snapshot_of(pipeline)
    page, descriptor, etag = read
    return _publish_snapshot(pipeline, started_at, {
        "run_id": run_id,
        "descriptor": descriptor,
        "page": page,
        "etag": etag,
        "descriptor_digest": page.get("descriptor_digest", ""),
        "unavailable_code": "",
        "unavailable_detail": "",
    })


def _read_before(pipeline: AISTPipeline, started_at: datetime):
    """This pipeline's snapshot, if the read it came from began before ``started_at``."""
    return DastQueueSnapshot.objects.filter(pipeline=pipeline).filter(
        Q(fetched_at__isnull=True) | Q(fetched_at__lt=started_at),
    )


def _publish_snapshot(pipeline: AISTPipeline, started_at: datetime, values: dict[str, Any]) -> DastQueueSnapshot:
    """Store one read unless a read that began later is already stored."""
    values = {**values, "source": DastQueueSnapshot.SOURCE_GATEWAY, "fetched_at": started_at}
    stored, created = DastQueueSnapshot.objects.get_or_create(pipeline=pipeline, defaults=values)
    if created:
        return stored
    _read_before(pipeline, started_at).update(**values, updated=timezone.now())
    return snapshot_of(pipeline)


def _store_unavailable(
    pipeline: AISTPipeline, run_id: str, reason: QueueUnavailable, started_at: datetime,
) -> DastQueueSnapshot:
    return _publish_snapshot(pipeline, started_at, {
        "run_id": run_id,
        "descriptor": {},
        "page": {},
        "etag": "",
        "descriptor_digest": "",
        "unavailable_code": reason.code,
        "unavailable_detail": reason.detail,
    })


def _read_from_gateway(integration, pipeline, run_id, known_etag, snapshot):
    """The queue's pages and their descriptor, or nothing when the stored representation is current."""
    with scoped_dast_gateway_client(integration, execution_id=f"queue-{pipeline.id}") as client:
        document = client.queue_page(
            run_id, offset=0, limit=SNAPSHOT_PAGE_LIMIT, include_planned=True, etag=known_etag,
        )
        if document.not_modified and snapshot is not None:
            return None
        page = normalise_page(document.payload)
        descriptor = _descriptor(client, run_id, page.get("descriptor_digest", ""), snapshot)
        paginated = bool(page.get("next_page"))
        _append_pages(client, run_id, page)
        # A first-page ETag cannot validate the other pages: sessions can change without a new
        # ledger revision, and the provider correctly hashes only the representation it served.
        return page, descriptor, "" if paginated else document.etag


def _append_pages(client, run_id: str, page: dict[str, Any]) -> None:
    """Follow a provider-owned read; do not combine independently sampled offset pages."""
    previous_offset = 0
    while page.get("next_page"):
        offset = page["next_offset"]
        if offset is None or not previous_offset < offset < page["total"]:
            code = "QUEUE_PAGE_INVALID"
            raise DastQueueError(code, "The gateway returned a non-advancing page offset.")
        document = client.queue_continuation(run_id, page["next_page"])
        following = normalise_page(document.payload)
        if any(following[key] != page[key] for key in ("run_id", "revision", "descriptor_digest", "total")):
            code = "QUEUE_READ_INVALID"
            raise DastQueueError(code, "The provider continuation does not belong to this read.")
        page["items"].extend(following["items"])
        page["history"].extend(following["history"])
        page["dropped_rows"] += following["dropped_rows"]
        page["dropped_ids"].extend(following["dropped_ids"])
        page["next_offset"] = following["next_offset"]
        page["next_page"] = following.get("next_page")
        previous_offset = offset


def _descriptor(client, run_id: str, digest: str, snapshot: DastQueueSnapshot | None) -> dict[str, Any]:
    """The descriptor for this digest, re-read only when the page reports a different one."""
    if snapshot is not None and snapshot.descriptor and snapshot.descriptor_digest == digest:
        return snapshot.descriptor
    return normalise_descriptor(client.queue_descriptor(run_id).payload)


def apply_command(pipeline: AISTPipeline, command: QueueCommand) -> CommandOutcome:
    """
    Send one named command to the address the gateway published for it.

    The browser named the action and the item; everything else about the request -- its method, its
    address, which fields may travel -- comes from the affordance the gateway itself published, read
    fresh for this command.
    """
    run_id = run_id_of(pipeline)
    integration = integration_of(pipeline)
    if not run_id or integration is None:
        raise DastQueueError(QueueErrorCode.NO_RUN)
    try:
        return _send_command(pipeline, integration, run_id, command)
    except DastGatewayClientError as exc:
        raise DastQueueError(exc.code) from exc
    except DastQueueContractError as exc:
        logger.warning("DAST queue command refused for pipeline %s: %s", pipeline.id, exc.code)
        raise DastQueueError(exc.code, exc.detail) from exc


def _send_command(
    pipeline: AISTPipeline, integration: OrgIntegration, run_id: str, command: QueueCommand,
) -> CommandOutcome:
    with scoped_dast_gateway_client(integration, execution_id=f"queue-cmd-{pipeline.id}") as client:
        descriptor = normalise_descriptor(client.queue_descriptor(run_id).payload)
        if command.item_id:
            document = client.queue_item(run_id, command.item_id)
            items = normalise_page(document.payload).get("items", [])
            affordance = next(
                (find_affordance(actions=row.get("actions", []), name=command.action)
                 for row in items if row.get("item_id") == command.item_id),
                None,
            )
        else:
            affordance = find_affordance(actions=descriptor.get("run_actions", []), name=command.action)

        if affordance is not None and not href_addresses_run(affordance["href"], run_id):
            # A payload for this pipeline advertising another run's address is not something to
            # forward: the caller was authorized for this pipeline alone.
            logger.warning(
                "DAST queue affordance for pipeline %s addresses another run: %s",
                pipeline.id, affordance["href"],
            )
            affordance = None
        if affordance is None:
            # Either the run never offered it, this caller's capabilities do not cover it, or the
            # queue moved on. All three are the same answer: not something we may send.
            code = "QUEUE_ACTION_NOT_OFFERED"
            raise DastQueueError(code, f"{command.action!r} is not offered for this item")

        submitted = submitted_values(affordance, command.values, enums=descriptor.get("enums", {}))
        body: dict[str, Any] = {
            "request_id": command.request_id, "expected_revision": command.expected_revision,
        }
        changes: dict[str, Any] = {}
        for name, value in submitted.items():
            if name in MUTATION_TOP_LEVEL_FIELDS:
                body[name] = value
            else:
                changes[name] = value
        if changes:
            body["changes"] = changes

        result = client.queue_command(
            run_id=run_id, method=affordance["method"], href=affordance["href"], body=body,
        )

    if result.accepted:
        logger.info(
            # %r on the browser-supplied action: a newline in it would otherwise forge a log line.
            "DAST queue command %r applied on pipeline %s item %s by %s",
            command.action, pipeline.id, command.item_id or "-", command.actor,
        )
        return CommandOutcome(state=CommandState.DONE, accepted=True, receipt=normalise_receipt(result.payload))
    return CommandOutcome(state=CommandState.DONE, accepted=False, refusal=normalise_refusal(result.payload))
