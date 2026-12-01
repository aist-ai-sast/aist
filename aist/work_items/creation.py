"""
Filing a ticket for each eligible finding through a provider's ticket-creation settings.

A ticket's description starts with the finding's marker line. Before filing, the tracker project is searched for
the marker, and a finding whose ticket it finds is not filed again; filings through one provider run one at a
time, so a later run finds an earlier run's ticket once the tracker's search has indexed it.
"""
from __future__ import annotations

import logging
import string
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import batched
from typing import TYPE_CHECKING

from django.db import connection
from pydantic import BaseModel, ConfigDict

from aist.dedupe.canonical import is_dast_finding
from aist.models import WorkItemLink, WorkItemProvider
from aist.utils.ai_response import ai_answered_finding_ids
from aist.utils.urls import public_finding_url
from aist.work_items.backends.base import IssueDraft, WorkItemSyncError
from aist.work_items.backends.registry import issue_creating_types, tracker_session
from aist.work_items.finding_state import DISMISSED_FINDING

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping

    from django.db.models import QuerySet
    from dojo.models import Finding

    from aist.models import TicketCreationSettings
    from aist.work_items.backends.base import IssueTypeFields, WorkItemBackend

logger = logging.getLogger("aist.work_items")

SOURCE_LABEL = "aist"
SUMMARY_MAX_LENGTH = 255
# How many findings one existence search covers.
MARKER_SEARCH_BATCH = 50


class FindingKind(StrEnum):

    """How a finding was found; filed as a ticket label."""

    SAST = "sast"
    DAST = "dast"


class FilingPolicy(StrEnum):

    """
    Which eligible findings a filing run files.

    ``VERDICT_REQUIRED`` files a SAST finding only once AI triage has given it a verdict; a DAST finding arrives
    triaged by the product that produced it. ``AS_IS`` files every eligible finding.
    """

    VERDICT_REQUIRED = "verdict_required"
    AS_IS = "as_is"


class TicketTemplate(string.Template):

    """Ticket text with ``${finding.<field>}`` placeholders; an unknown placeholder is left as written."""

    idpattern = r"finding\.[a-z_]+"


SUMMARY_TEMPLATE = TicketTemplate("[${finding.product}] ${finding.title}")
DESCRIPTION_TEMPLATE = TicketTemplate("${finding.url}")


def finding_marker(finding_id: int) -> str:
    """The description line that identifies the finding a ticket was filed for."""
    return f"AIST finding {finding_id}"


def ticket_filing_providers() -> QuerySet[WorkItemProvider]:
    """The active providers that file tickets: ticket creation is enabled and their tracker's backend can file."""
    return WorkItemProvider.objects.filter(
        is_active=True,
        ticket_creation__enabled=True,
        provider_type__in=issue_creating_types(),
    ).select_related("ticket_creation", "vpn_integration")


def finding_kind(finding: Finding) -> FindingKind:
    """Whether ``finding`` came from a dynamic scan of a running system or from source analysis."""
    return FindingKind.DAST if is_dast_finding(finding) else FindingKind.SAST


def eligible_findings(findings: QuerySet[Finding]) -> QuerySet[Finding]:
    """The findings a ticket is filed for: open, not a duplicate, not dismissed, and not linked to any work item."""
    return findings.filter(
        active=True,
        duplicate=False,
        is_mitigated=False,
        work_item_links__isnull=True,
    ).exclude(DISMISSED_FINDING)


@dataclass(frozen=True)
class FilingCandidates:

    """The findings a filing run files, each with its kind, and how many it leaves for want of an AI verdict."""

    to_file: list[tuple[Finding, FindingKind]]
    awaiting_verdict: int = 0


def filing_candidates(findings: QuerySet[Finding], policy: FilingPolicy) -> FilingCandidates:
    """The eligible ones among ``findings`` that ``policy`` files, oldest first."""
    eligible = eligible_findings(findings).select_related("test__engagement__product", "test__test_type").order_by("id")
    answered = set()
    if policy is FilingPolicy.VERDICT_REQUIRED:
        answered = set(ai_answered_finding_ids().filter(finding_id__in=eligible.values("id")))
    to_file: list[tuple[Finding, FindingKind]] = []
    awaiting_verdict = 0
    for finding in eligible:
        kind = finding_kind(finding)
        if policy is FilingPolicy.VERDICT_REQUIRED and kind is FindingKind.SAST and finding.id not in answered:
            awaiting_verdict += 1
            continue
        to_file.append((finding, kind))
    return FilingCandidates(to_file=to_file, awaiting_verdict=awaiting_verdict)


def issue_draft(finding: Finding, kind: FindingKind, settings: TicketCreationSettings) -> IssueDraft:
    """The ticket filed for ``finding`` under ``settings``: the marker line first, then the rendered description."""
    values = {
        "finding.id": str(finding.id),
        "finding.title": finding.title or "",
        "finding.severity": finding.severity or "",
        "finding.product": finding.test.engagement.product.name,
        "finding.url": public_finding_url(finding.id),
        "finding.kind": kind.value,
    }
    summary = " ".join(SUMMARY_TEMPLATE.safe_substitute(values).split())[:SUMMARY_MAX_LENGTH]
    description = f"{finding_marker(finding.id)}\n{DESCRIPTION_TEMPLATE.safe_substitute(values)}"
    return IssueDraft(
        summary=summary,
        description=description,
        priority=settings.priority_for(finding.severity),
        labels=(SOURCE_LABEL, kind.value),
    )


@dataclass
class FilingResult:

    """What one filing run did."""

    created: list[str] = field(default_factory=list)
    already_filed: int = 0
    failed: list[str] = field(default_factory=list)
    awaiting_verdict: int = 0

    def describe(self) -> str:
        parts = [f"created {len(self.created)}", f"already filed {self.already_filed}", f"failed {len(self.failed)}"]
        if self.awaiting_verdict:
            parts.append(f"left without an AI verdict {self.awaiting_verdict}")
        text = ", ".join(parts)
        if self.created:
            text += f" ({', '.join(self.created)})"
        if self.failed:
            text += "; " + "; ".join(self.failed)
        return text


class TicketOptions(BaseModel):

    """
    What a ticket in a tracker project may be: its issue types and, for one of them, its priorities.

    ``priorities_for`` names the issue type whose priorities were listed, empty when none was; ``priority_settable``
    is False when it cannot be given a priority. ``detail`` says why the listing is incomplete.
    """

    model_config = ConfigDict(frozen=True)

    issue_types: list[str] = []
    priorities_for: str = ""
    priorities: list[str] = []
    priority_settable: bool = False
    detail: str = ""

    def problem_with(self, issue_type: str, priorities: Iterable[str]) -> str:
        """Why a ticket of ``issue_type`` cannot be filed with ``priorities``; empty when it can."""
        if self.detail:
            return self.detail
        if self.priorities_for != issue_type:
            return f"Issue type '{issue_type}' was not checked."
        wanted = set(priorities)
        if wanted and not self.priority_settable:
            return f"Issue type '{issue_type}' cannot be given a priority."
        unknown = sorted(wanted - set(self.priorities))
        if unknown:
            return f"Issue type '{issue_type}' has no priority {', '.join(unknown)}."
        return ""


def _issue_type_fields(
    tracker: WorkItemBackend, project_key: str, issue_type: str, issue_types: Mapping[str, str],
) -> IssueTypeFields:
    """What a new ``issue_type`` may set; raises ``WorkItemSyncError`` when ``project_key`` does not offer it."""
    if issue_type not in issue_types:
        msg = f"Project '{project_key}' has no issue type '{issue_type}'."
        raise WorkItemSyncError(msg)
    return tracker.issue_type_fields(project_key, issue_types[issue_type])


def read_ticket_options(tracker: WorkItemBackend, project_key: str, issue_type: str) -> TicketOptions:
    """
    The issue types of ``project_key`` and, when ``issue_type`` is given, its priorities, read through ``tracker``.

    A tracker that refuses the project raises ``WorkItemSyncError``; one that refuses the issue type is described
    in the detail.
    """
    issue_types = tracker.issue_types(project_key)
    options = TicketOptions(issue_types=list(issue_types))
    if not issue_type:
        return options
    try:
        fields = _issue_type_fields(tracker, project_key, issue_type, issue_types)
    except WorkItemSyncError as exc:
        return options.model_copy(update={"detail": str(exc)})
    return options.model_copy(update={
        "priorities_for": issue_type,
        "priorities": list(fields.priorities or ()),
        "priority_settable": fields.priorities is not None,
    })


def ticket_options(provider: WorkItemProvider, project_key: str, issue_type: str) -> TicketOptions:
    """``read_ticket_options`` through ``provider``'s tracker; a refusal is returned as the detail."""
    try:
        with tracker_session(provider, f"wioptions-{provider.pk}") as tracker:
            return read_ticket_options(tracker, project_key, issue_type)
    except WorkItemSyncError as exc:
        return TicketOptions(detail=str(exc))


@contextmanager
def _filing_lock(provider_id: int) -> Generator[None]:
    """Hold the database session's lock on filing through ``provider_id``, waiting while another filing holds it."""
    key = f"aist-ticket-filing:{provider_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [key])


def file_tickets(provider: WorkItemProvider, candidates: FilingCandidates) -> FilingResult:
    """
    File one ticket per candidate through ``provider``'s ticket-creation settings, skipping findings already filed.

    A ticket the tracker refuses is recorded as failed and the others are still filed. A failed existence search
    records the findings it covered as failed without filing them, since filing them could duplicate tickets. A
    project that no longer offers the issue type raises ``WorkItemSyncError`` before anything is filed.
    """
    result = FilingResult(awaiting_verdict=candidates.awaiting_verdict)
    if not candidates.to_file:
        return result
    settings = provider.ticket_creation
    with _filing_lock(provider.pk), tracker_session(provider, f"wifile-{provider.pk}") as tracker:
        fields = _issue_type_fields(
            tracker, settings.project_key, settings.issue_type, tracker.issue_types(settings.project_key),
        )
        for batch in batched(candidates.to_file, MARKER_SEARCH_BATCH, strict=False):
            by_marker = {finding_marker(finding.id): (finding, kind) for finding, kind in batch}
            try:
                existing = tracker.find_issues_by_marker(settings.project_key, list(by_marker))
            except WorkItemSyncError as exc:
                result.failed.extend(f"finding {finding.id}: {exc}" for finding, _ in batch)
                continue
            for marker, (finding, kind) in by_marker.items():
                if marker in existing:
                    result.already_filed += 1
                    continue
                _file_one(provider, tracker, fields, finding, kind, result)
    return result


def _file_one(
    provider: WorkItemProvider,
    tracker: WorkItemBackend,
    fields: IssueTypeFields,
    finding: Finding,
    kind: FindingKind,
    result: FilingResult,
) -> None:
    settings = provider.ticket_creation
    draft = issue_draft(finding, kind, settings)
    try:
        issue = tracker.create_issue(settings.project_key, settings.issue_type, draft, fields)
    except WorkItemSyncError as exc:
        logger.warning("Ticket for finding %s was not filed: %s", finding.id, exc)
        result.failed.append(f"finding {finding.id}: {exc}")
        return
    result.created.append(issue.external_key)
    if settings.link_created_tickets:
        WorkItemLink.objects.get_or_create(
            finding=finding,
            provider=provider,
            external_key=issue.external_key,
            defaults={
                "external_id": issue.external_id,
                "external_url": issue.external_url,
                "title": draft.summary,
            },
        )
