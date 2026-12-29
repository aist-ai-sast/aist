"""
Queries against dojo_findingevent, the pghistory table of full-row Finding snapshots.

A field change is found by comparing consecutive snapshots of one finding.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.apps import apps
from django.db.models import F, OuterRef, Q, Subquery
from pghistory.models import Context

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime

    from django.db.models import QuerySet


@dataclass(frozen=True, slots=True)
class HistoryEvent:

    """One stored change of a finding and the user who made it, when a user did."""

    finding_id: int
    label: str
    created_at: datetime
    last_status_update: datetime | None
    user_id: int | None


def severity_changed_events(finding_ids: QuerySet, start: datetime, end: datetime) -> QuerySet:
    """
    Return FindingEvent rows (pgh_label='update') where severity changed, within [start, end).

    Uses a correlated subquery to fetch the immediately preceding snapshot for the
    same finding and compares severity values.  The outer filter is applied first
    (date range + finding scope), so only candidate rows execute the subquery.

    finding_ids: a values("id") QuerySet of authorized Finding PKs.
    """
    FindingEvent = apps.get_model("dojo", "FindingEvent")

    # Correlated subquery: previous snapshot for the same finding (by pgh_id ordering)
    prev_severity_sq = (
        FindingEvent.objects.filter(
            pgh_obj_id=OuterRef("pgh_obj_id"),
            pgh_id__lt=OuterRef("pgh_id"),
        )
        .order_by("-pgh_id")
        .values("severity")[:1]
    )

    return (
        FindingEvent.objects.filter(
            pgh_label="update",
            pgh_obj_id__in=finding_ids,
            pgh_created_at__gte=start,
            pgh_created_at__lt=end,
        )
        .annotate(prev_severity=Subquery(prev_severity_sq))
        .exclude(Q(prev_severity__isnull=True) | Q(prev_severity=F("severity")))
        .order_by("-pgh_created_at", "-pgh_id")
    )


def repeats_reported_by(test_ids: Collection[int], *, since: datetime) -> list:
    """
    The latest snapshot of each finding of ``test_ids`` that deduplication marked a repeat of another one.

    Such a finding is deleted soon after; its history stays. No index covers this filter; call it once per run.
    """
    FindingEvent = apps.get_model("dojo", "FindingEvent")
    events = FindingEvent.objects.filter(
        pgh_created_at__gte=since, test_id__in=test_ids, duplicate=True, duplicate_finding_id__isnull=False,
    ).order_by("pgh_id")
    return list({event.pgh_obj_id: event for event in events}.values())


def history_events_with_users(
    finding_ids: QuerySet,
    start: datetime,
    end: datetime,
) -> list[HistoryEvent]:
    """
    Return all insert/update events for the given findings within [start, end), newest first.

    Used by the timeline owner-index builder.
    """
    FindingEvent = apps.get_model("dojo", "FindingEvent")

    event_rows = list(
        FindingEvent.objects.filter(
            pgh_obj_id__in=finding_ids,
            pgh_created_at__gte=start,
            pgh_created_at__lt=end,
        )
        .values("pgh_obj_id", "pgh_label", "pgh_created_at", "pgh_context_id", "last_status_update")
        .order_by("-pgh_created_at", "-pgh_id"),
    )

    if not event_rows:
        return []

    context_ids = {row["pgh_context_id"] for row in event_rows if row.get("pgh_context_id")}
    context_user_map: dict = {}
    if context_ids:
        context_user_map = {
            ctx["id"]: ctx["metadata"].get("user")
            for ctx in Context.objects.filter(id__in=context_ids).values("id", "metadata")
            if ctx.get("metadata")
        }

    return [
        HistoryEvent(
            finding_id=row["pgh_obj_id"],
            label=row["pgh_label"],
            created_at=row["pgh_created_at"],
            last_status_update=row["last_status_update"],
            user_id=context_user_map.get(row["pgh_context_id"]),
        )
        for row in event_rows
    ]
