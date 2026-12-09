"""
The demo DAST run history, ending in one finished run's whole work queue and token spend measured from a real run.

``dast_queue_demo_run.json`` holds what the DAST engine itself produced for one real run: its queue
page (rows, per-attempt sessions and the ``presentation`` block), the ``token_usage`` it published,
and how the run ended. It carries synthetic row ids and no free text, scope, verdicts or history;
session times are minute offsets from the run's start. This module puts that page into the demo
run's own window and target, building nothing the engine owns, and lists the demo runs in the
order they ran.
"""

from __future__ import annotations

import functools
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aist.integrations.dast_report import parse_run_metadata
from aist.services.dast_outcomes import DastRunState
from aist.services.dast_queue_demo import (
    DemoDastRun,
    DemoRunOutcome,
    demo_descriptor,
    demo_queue_page,
    queue_vocabulary,
    synthetic_demo_run,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_DATA_FILE = Path(__file__).with_name("dast_queue_demo_run.json")


@dataclass(frozen=True, slots=True)
class MeasuredRun:

    """The measured run as recorded: its outcome, how long it ran, and the engine's page of its queue."""

    outcome: DemoRunOutcome
    duration: timedelta
    queue_state: str
    revision: int
    presentation: dict[str, Any]
    rows: tuple[dict[str, Any], ...]


@functools.cache
def measured_run() -> MeasuredRun:
    data = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
    run, page = data["run"], data["page"]
    # The run block carries the report's own metadata fields; the parser reads them as an accepted report's are.
    report = parse_run_metadata({**run, "token_usage": data["token_usage"]}, run_id="", target_id="", stand_id=None)
    if report.token_usage is None:
        msg = f"{_DATA_FILE.name} carries no readable token_usage"
        raise ValueError(msg)
    return MeasuredRun(
        outcome=DemoRunOutcome(run_state=DastRunState(run["run_state"]), report=report),
        duration=timedelta(minutes=run["duration_minutes"]),
        queue_state=page["state"],
        revision=page["revision"],
        presentation=page["presentation"],
        rows=tuple(page["items"]),
    )


def _objective(row: dict[str, Any], labels: dict[str, str]) -> str:
    """A neutral title from the row's own vocabulary: its contract or kind, then its skill, or its phase when it ran none."""
    label = labels.get(row.get("agent_contract", "")) or labels.get(row["type"], row["type"])
    return f"{label} · {row['skill']}" if row.get("skill") else f"{label} · phase {row.get('phase', '')}"


def _sessions(item_id: str, sessions: list[dict[str, Any]], started: datetime) -> list[dict[str, Any]]:
    """The row's recorded sessions, placed at their recorded offsets from the run's start."""
    placed = []
    for session in sessions:
        opened = started + timedelta(minutes=session["start_minute"])
        placed.append({
            "session_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"demo-session:{item_id}#{session['attempt']}")),
            "agent_id": "",
            "attempt": session["attempt"],
            "session_attempt": session["session_attempt"],
            "agent_type": session["agent_type"],
            "process_state": session["process_state"],
            "registered_at": opened.isoformat(timespec="seconds"),
            "updated_at": (opened + timedelta(minutes=session["minutes"])).isoformat(timespec="seconds"),
            "usage": session["usage"],
            "outcome": session.get("outcome"),
        })
    return placed


def measured_demo_run(*, run_id: str, digest: str, target_host: str, started: datetime) -> DemoDastRun:
    """The measured run, started at ``started`` against the demo target."""
    run = measured_run()
    finished_at = started + run.duration
    stamp = finished_at.isoformat(timespec="seconds")
    vocabulary = queue_vocabulary()
    labels = {entry["id"]: entry["label"] for entry in (*vocabulary["contract"], *vocabulary["kind"])}
    # Each row is the engine's row plus only what places it in the demo; a field the engine left out
    # stays out, and the page contract reads it as empty, as it would for a gateway's page.
    rows = [
        {
            **{field: value for field, value in row.items() if field != "sessions"},
            "objective": _objective(row, labels),
            "scope": [target_host],
            "updated_at": stamp,
            "sessions": _sessions(row["item_id"], row["sessions"], started),
        }
        for row in run.rows
    ]
    return DemoDastRun(
        finished_at=finished_at,
        descriptor=demo_descriptor(digest=digest, target_host=target_host, run_state=run.outcome.run_state),
        page=demo_queue_page(
            run_id=run_id, digest=digest, run_state=run.outcome.run_state, state=run.queue_state,
            revision=run.revision, rows=rows, presentation=run.presentation,
        ),
        outcome=run.outcome,
    )


@dataclass(frozen=True, slots=True)
class DemoRunSlot:

    """One demo DAST run in the demo history: how many days ago it started, and what builds it."""

    days_ago: int
    build: Callable[..., DemoDastRun]


#: The demo DAST runs in the order they ran: the small synthetic runs that show a pause, a cancel, a
#: delay and a rejected lead, then the most recent one, carrying the queue and spend measured from a
#: real run.
DEMO_DAST_RUNS = (
    *(
        DemoRunSlot(days_ago=days_ago, build=functools.partial(synthetic_demo_run, sequence=sequence))
        for sequence, days_ago in enumerate((12, 7), start=1)
    ),
    DemoRunSlot(days_ago=2, build=measured_demo_run),
)
#: The demo run, numbered from 1, that carries the measured run.
DAST_DEMO_MEASURED_SEQUENCE = next(
    sequence for sequence, slot in enumerate(DEMO_DAST_RUNS, start=1) if slot.build is measured_demo_run
)
