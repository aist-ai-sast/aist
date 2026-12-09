"""
A demo snapshot of a finished run's work queue.

A development install has no DAST gateway, and the route to one is not something a laptop can
stand up: the policy that guards it refuses loopback outright and admits a private address only
behind a trusted VPN route. So the demo gets what a worker would otherwise have stored -- a
snapshot -- and the page renders it exactly as it renders a real one, without knowing who wrote it.

The small synthetic run here is shaped like the published worked examples
(`contracts/examples/queue/*.json` in the DAST repository). It carries no real host, run id or
verdict: everything here is invented for the demo organisations this installation bootstraps. Its
vocabulary is the engine's own, so every demo run on one install labels a status the same way.
"""

from __future__ import annotations

import functools
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from aist.integrations.dast_report import (
    AuditState,
    DastCoverage,
    DastTokenBucket,
    DastTokenUsage,
    DeliveryQuality,
    ValidatedDastRunMetadata,
)
from aist.services.dast_outcomes import DastRunState

_VOCABULARY_FILE = Path(__file__).with_name("dast_queue_vocabulary.json")


class _ItemStatus(StrEnum):

    """The queue item statuses this module writes or counts."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DELAYED = "delayed"
    PENDING = "pending"
    ADMISSION_REJECTED = "admission-rejected"
    ACTIVE = "active"


class _ItemType(StrEnum):

    """The queue item types this module writes or counts."""

    JOB = "job"
    PLANNED = "planned"
    PROPOSAL = "proposal"
    HOLD = "hold"


# Statuses the run counts as not covered: an operator withdrew the work or offered it to a later run.
_UNCOVERED_STATUSES = (_ItemStatus.CANCELLED, _ItemStatus.DELAYED)

# One row per synthetic demo run, in run order: (discovered, reachable, analysed, planned). Run 1
# overshot its plan and run 2 stayed inside it, so the "beyond plan" chip is not always on.
DAST_DEMO_COVERAGE = (
    (784, 176, 38, 10),
    (312, 96, 24, 30),
)
# (input, output, thinking, cache_creation, cache_read, calls) for each synthetic run, in the
# proportions a real agent run produces: cache reads dominate, direct input is negligible.
DAST_DEMO_TOKEN_TOTALS = (
    (2234, 951808, 331554, 2578204, 90024238, 1117),
    (874, 372615, 129804, 1009436, 35240117, 437),
)
# Phase and agent-type shares. Each split adds back up to the run total exactly, so the demo data
# is internally consistent and never trips the accounting-mismatch note.
DAST_DEMO_PHASE_WEIGHTS = (("5", 13), ("6", 61), ("7", 18), ("8", 8))
DAST_DEMO_AGENT_TYPES = (
    ("orchestrator", 1, 24),
    ("dast-discovery", 1, 10),
    ("dast-check-runner", 9, 52),
    ("dast-verify", 4, 14),
)


@dataclass(frozen=True, slots=True)
class DemoRunOutcome:

    """
    How a demo run ended, and the report it delivered.

    ``report`` is the run's report before it is placed on a target: its run id, target, stand, window
    and analysed names are empty until then.
    """

    run_state: DastRunState
    report: ValidatedDastRunMetadata


@dataclass(frozen=True, slots=True)
class DemoDastRun:

    """One finished demo DAST run placed in its window: its queue as stored, and its outcome."""

    finished_at: datetime
    descriptor: dict[str, Any]
    page: dict[str, Any]
    outcome: DemoRunOutcome


def _field(name: str, **overrides: Any) -> dict[str, Any]:
    field = {
        "name": name, "type": "text", "required": False, "read_only": False,
        "max_length": 4000, "value": "", "values_from": "", "help": "",
    }
    field.update(overrides)
    return field


@functools.cache
def queue_vocabulary() -> dict[str, Any]:
    """The engine's queue vocabulary, as its queue projection publishes it."""
    return json.loads(_VOCABULARY_FILE.read_text(encoding="utf-8"))


def demo_descriptor(*, digest: str, target_host: str, run_state: DastRunState) -> dict[str, Any]:
    """The descriptor a finished demo run would have published."""
    return {
        "contract_version": "2.0",
        "descriptor_digest": digest,
        "run_state": run_state,
        "capabilities": ["queue:read", "queue:control", "run:annotate"],
        "client_hints": {"poll_interval_seconds": 60, "max_items_per_page": 500},
        "mutation_envelope": {
            "fields": [
                _field("request_id", required=True, max_length=128,
                       help="Minted by the caller. An identical retry returns the first receipt."),
                _field("expected_revision", type="int", required=True, max_length=0,
                       help="The revision of the queue page this command was decided against."),
            ],
        },
        "execution": {
            "claim_statuses": ["running", "waiting", "publication_pending"],
            "parallel_contracts": ["report", "repair"],
            "serial_note": "One investigating job runs at a time: two at once make either one's evidence impossible to attribute.",
            "parallel_note": "Work that only reads what the run already recorded runs alongside it.",
            "session_capacity": 1,
        },
        "vocabulary": queue_vocabulary(),
        "enums": {
            "scope": [{"id": target_host, "title": target_host}],
            "skill": [{"id": name, "title": name} for name in ("idor", "sqli", "xss", "session-management")],
        },
        "run_actions": [],
        "action_catalog": {
            "resume": {"title": "Release pause", "verb": "Release this pause", "short_verb": "Release…",
                       "icon": "play", "danger": False,
                       "effect": "Each pause is released on its own. On a finished run this releases it without restarting anything."},
            "cancel": {"title": "Cancel", "verb": "Cancel this work", "short_verb": "Cancel…",
                       "icon": "ban", "danger": True,
                       "effect": "The work is dropped from this run and counted as not covered."},
            "delay": {"title": "Delay", "verb": "Delay this work", "short_verb": "Delay…",
                      "icon": "forward", "danger": False,
                      "effect": "The work is offered to the next run that matches this one."},
            "edit": {"title": "Edit", "verb": "Apply edit", "short_verb": "Edit…",
                     "icon": "pencil", "danger": False,
                     "effect": "An edit reaches only unclaimed pending work and never widens the run's authority."},
        },
    }


def demo_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "item_id": "", "type": _ItemType.JOB, "status": _ItemStatus.COMPLETED, "wait_reason": "", "phase": "6",
        "purpose": "check", "agent_contract": "check", "origin": "engine", "executor": "agent",
        "queue_name": "", "queue_item": "", "objective": "", "operator_note": "", "skill": "",
        "scope": [], "inputs": [], "plan_rows": [], "required_outputs": [], "concurrency_key": "",
        "parent_job_id": "", "dependent_jobs": [], "lead_depth": 0, "deferred_from_run": "",
        "disposition": "", "disposition_reason": "", "attempt": 1, "futile_attempts": 0,
        "publication_failures": 0, "session_count": 1, "not_before": "", "updated_at": "",
        "created_at": "", "released_at": "", "actor": "", "reason": "", "work_subjects": [],
        "actions": [],
    }
    row.update(overrides)
    return row


def demo_page(*, run_id: str, digest: str, target_host: str, finished_at: str) -> dict[str, Any]:
    """One finished run's queue: what it covered, what it did not, and the pause still on record."""
    scope = [target_host]
    rows = [
        demo_row(item_id="row-floor-AUTH-MATRIX", status=_ItemStatus.COMPLETED, scope=scope, phase="6",
             objective="Execute plan row AUTH-MATRIX of the floor section.",
             inputs=["AUTH-MATRIX"], plan_rows=["AUTH-MATRIX"], updated_at=finished_at,
             work_subjects=[{"role": "outcome", "verdict_id": "demo-verdict-1",
                             "item": "Role matrix holds across the tenant boundary",
                             "target": target_host, "status": "safe",
                             "conclusion": "Every demoted role lost its permissions on the next request."}]),
        demo_row(item_id="row-floor-IDOR-EXPORT", status=_ItemStatus.COMPLETED, scope=scope, phase="6", skill="idor",
             objective="Execute plan row IDOR-EXPORT of the floor section.",
             inputs=["IDOR-EXPORT"], plan_rows=["IDOR-EXPORT"], updated_at=finished_at,
             work_subjects=[{"role": "outcome", "verdict_id": "demo-verdict-2",
                             "item": "Cross-tenant read through the export endpoint",
                             "target": target_host, "status": "vuln",
                             "conclusion": "One tenant read another tenant's export in full."}]),
        demo_row(item_id="queue-verify-demo-1", status=_ItemStatus.COMPLETED, agent_contract="verify",
             purpose="validate", queue_name="verify", queue_item="Cross-tenant read through the export endpoint",
             phase="7", scope=scope, updated_at=finished_at,
             objective="Independently validate the queued check."),
        demo_row(item_id="queue-report-demo-1", status=_ItemStatus.COMPLETED, agent_contract="report",
             purpose="report", queue_name="report", phase="8", scope=scope, updated_at=finished_at,
             objective="Write up the confirmed finding and attach its evidence."),
        demo_row(item_id="agent-lead-demo-session", status=_ItemStatus.FAILED, origin="agent", skill="session-management",
             scope=scope, phase="6", attempt=4, futile_attempts=3, wait_reason="retry-backoff",
             objective="Prove or disprove that a revoked session keeps answering inside the token cache window.",
             updated_at=finished_at),
        demo_row(item_id="row-explore-XSS-SEARCH", status=_ItemStatus.CANCELLED, scope=scope, phase="6",
             disposition="cancel", disposition_reason="Out of scope for this engagement window.",
             objective="Execute plan row XSS-SEARCH of the explore section.",
             inputs=["XSS-SEARCH"], plan_rows=["XSS-SEARCH"], attempt=0, session_count=0,
             updated_at=finished_at),
        demo_row(item_id="row-explore-SQLI-REPORTS", status=_ItemStatus.DELAYED, scope=scope, phase="6",
             disposition="delay", disposition_reason="Carried to the next run against this target.",
             objective="Execute plan row SQLI-REPORTS of the explore section.",
             inputs=["SQLI-REPORTS"], plan_rows=["SQLI-REPORTS"], attempt=0, session_count=0,
             updated_at=finished_at),
        demo_row(item_id="queue-prodval-demo-1", type=_ItemType.PLANNED, status=_ItemStatus.PENDING, agent_contract="verify",
             purpose="validate", queue_name="prodval", phase="7", scope=scope, attempt=0,
             session_count=0, wait_reason="session-capacity",
             queue_item="Cross-tenant read through the export endpoint",
             objective="Re-test the confirmed finding against production and return a prod verdict.",
             updated_at=finished_at),
        demo_row(item_id="agent-lead-demo-invite", type=_ItemType.PROPOSAL, status=_ItemStatus.ADMISSION_REJECTED,
             origin="agent", skill="idor", scope=scope, attempt=0, session_count=0,
             objective="Chain the invite flow into an account takeover after the invite is withdrawn.",
             reason="The run's check budget was already spent when this lead arrived.",
             updated_at=finished_at),
        demo_row(item_id="hold-demo-1", type=_ItemType.HOLD, status=_ItemStatus.ACTIVE, agent_contract="", purpose="",
             origin="operator", actor="operator:on-call", attempt=0, session_count=0,
             reason="Held the queue while the demo stand was redeployed.", created_at=finished_at,
             updated_at=finished_at,
             actions=[{"name": "resume", "method": "DELETE",
                       "href": f"runs/{run_id}/queue/holds/hold-demo-1",
                       "fields": [_field("reason", required=True,
                                         help="Kept in the queue history against the actor who sent it.")]}]),
    ]
    history = [
        {"request_id": "demo-cancel-1", "actor": "operator:on-call", "action": "cancel",
         "item_id": "row-explore-XSS-SEARCH", "reason": "Out of scope for this engagement window.",
         "created_at": finished_at, "before_revision": 39, "revision": 40, "status": "applied"},
        {"request_id": "demo-delay-1", "actor": "operator:on-call", "action": "delay",
         "item_id": "row-explore-SQLI-REPORTS", "reason": "Carried to the next run against this target.",
         "created_at": finished_at, "before_revision": 40, "revision": 41, "status": "handoff-pending"},
    ]
    return demo_queue_page(
        run_id=run_id, digest=digest, run_state=DastRunState.SUCCEEDED, state="paused", revision=42,
        rows=rows, history=history,
    )


def demo_queue_page(
    *,
    run_id: str,
    digest: str,
    run_state: DastRunState,
    state: str,
    revision: int,
    rows: list[dict[str, Any]],
    history: list[dict[str, Any]] | None = None,
    presentation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A finished run's page around ``rows``: totals and status counts are read off the rows themselves."""
    by_status = Counter(row["status"] for row in rows)
    page = {
        "run_id": run_id,
        "revision": revision,
        "state": state,
        "run_state": run_state,
        "mutations_frozen": True,
        "descriptor_digest": digest,
        "total": len(rows),
        "uncovered": sum(by_status[status] for status in _UNCOVERED_STATUSES),
        "context_revision": 0,
        "next_offset": None,
        "counts": {
            "by_status": dict(sorted(by_status.items())),
            "planned": sum(row["type"] == _ItemType.PLANNED for row in rows),
            "total": len(rows),
        },
        "items": rows,
        "history": history or [],
        "handoffs": [],
    }
    if presentation is not None:
        page["presentation"] = presentation
    return page


def _split_exactly(total: int, weights: tuple[int, ...]) -> list[int]:
    """Split an integer into weighted shares that always add back up to it."""
    denominator = sum(weights)
    shares = [total * weight // denominator for weight in weights[:-1]]
    return [*shares, total - sum(shares)]


def _synthetic_token_usage(index: int) -> DastTokenUsage:
    """A synthetic run's spend split across phases and agent types so both breakdowns add back up."""
    totals = DAST_DEMO_TOKEN_TOTALS[index]
    phase_names = {entry["id"]: entry["label"] for entry in queue_vocabulary()["phase"]}
    total = DastTokenBucket(
        input_tokens=totals[0],
        output_tokens=totals[1],
        thinking_tokens=totals[2],
        cache_creation_tokens=totals[3],
        cache_read_tokens=totals[4],
        calls=totals[5],
    )
    phase_splits = [
        _split_exactly(counter, tuple(weight for _key, weight in DAST_DEMO_PHASE_WEIGHTS)) for counter in totals
    ]
    by_phase = tuple(
        DastTokenBucket(
            key=key,
            name=phase_names[key],
            input_tokens=phase_splits[0][position],
            output_tokens=phase_splits[1][position],
            thinking_tokens=phase_splits[2][position],
            cache_creation_tokens=phase_splits[3][position],
            cache_read_tokens=phase_splits[4][position],
            calls=phase_splits[5][position],
        )
        for position, (key, _weight) in enumerate(DAST_DEMO_PHASE_WEIGHTS)
    )
    agent_splits = [
        _split_exactly(counter, tuple(weight for _key, _agents, weight in DAST_DEMO_AGENT_TYPES))
        for counter in totals
    ]
    by_agent_type = tuple(
        DastTokenBucket(
            key=key,
            agents=agents,
            input_tokens=agent_splits[0][position],
            output_tokens=agent_splits[1][position],
            thinking_tokens=agent_splits[2][position],
            cache_creation_tokens=agent_splits[3][position],
            cache_read_tokens=agent_splits[4][position],
            calls=agent_splits[5][position],
        )
        for position, (key, agents, _weight) in enumerate(DAST_DEMO_AGENT_TYPES)
    )
    return DastTokenUsage(
        total=total,
        by_phase=by_phase,
        by_agent_type=by_agent_type,
        # True by construction: _split_exactly guarantees both breakdowns add back up.
        accounting_consistent=True,
    )


def synthetic_demo_run(*, sequence: int, run_id: str, digest: str, target_host: str, started: datetime) -> DemoDastRun:
    """One of the small synthetic runs, numbered from 1, that show a pause, a cancel, a delay and a rejected lead."""
    index = sequence - 1
    discovered, reachable, analysed, planned = DAST_DEMO_COVERAGE[index]
    finished_at = started + timedelta(minutes=18 + sequence * 4)
    return DemoDastRun(
        finished_at=finished_at,
        descriptor=demo_descriptor(digest=digest, target_host=target_host, run_state=DastRunState.SUCCEEDED),
        page=demo_page(
            run_id=run_id, digest=digest, target_host=target_host,
            finished_at=finished_at.isoformat(timespec="seconds"),
        ),
        outcome=DemoRunOutcome(
            run_state=DastRunState.SUCCEEDED,
            report=ValidatedDastRunMetadata(
                run_id="",
                target_id="",
                stand_id=None,
                token_usage=_synthetic_token_usage(index),
                coverage=DastCoverage(
                    unit="endpoint", discovered=discovered, reachable=reachable, analysed=analysed, planned=planned,
                ),
                run_type="deep" if analysed > planned else "baseline",
                delivery_quality=DeliveryQuality.COMPLETE,
                audit_state=AuditState.COMPLETE,
                findings_complete=True,
            ),
        ),
    )
