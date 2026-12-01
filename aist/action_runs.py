"""
The record of each pipeline action run, kept in the pipeline's ``launch_data.action_runs``, and the action it runs.

A run is identified by its key: the key of the action's first run, followed by the attempt number from the second
attempt on.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, field_validator, model_validator

RERUN_SEPARATOR = "#"
# A pending or started run not updated for this long is taken as abandoned (its worker was lost), so it no longer
# blocks running the action again.
ABANDONED_ACTION_RUN_AFTER = timedelta(hours=1)


class ActionRunStatus(StrEnum):
    PENDING = "pending"
    STARTED = "started"
    PERFORMED = "performed"
    FAILED = "failed"
    SKIPPED = "skipped"


class ActionRunSource(StrEnum):
    RUNNER = "runner"
    LAUNCH_CONFIG = "launch_config"
    ONE_OFF = "one_off"
    INTEGRATION = "integration"


ACTIVE_ACTION_RUN_STATUSES = frozenset({ActionRunStatus.PENDING, ActionRunStatus.STARTED})

_KEY_PREFIXES = {
    ActionRunSource.LAUNCH_CONFIG: "lc",
    ActionRunSource.ONE_OFF: "one_off",
    ActionRunSource.INTEGRATION: "integration",
}


class ActionSpec(BaseModel):

    """An action a run executes: its id within its source, its type, and its configuration."""

    model_config = ConfigDict(frozen=True, coerce_numbers_to_str=True)

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    action_type: str = Field(min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id", mode="before")
    @classmethod
    def _id_or_new(cls, value: object) -> object:
        return value or uuid.uuid4().hex

    @field_validator("config", mode="before")
    @classmethod
    def _config_or_empty(cls, value: object) -> object:
        return value or {}

    @classmethod
    def from_payload(cls, raw: object) -> ActionSpec | None:
        """The action a stored or posted payload describes; None when the payload describes none."""
        try:
            return cls.model_validate(raw)
        except ValidationError:
            return None


def base_run_key(source: ActionRunSource, action_id: str, trigger_status: str) -> str:
    """
    The key of the first run of the action ``action_id`` from ``source``.

    A launch-configuration or one-off action runs once per status it is triggered by; an integration action runs
    once per pipeline, whichever finished status it reaches.
    """
    if source is ActionRunSource.INTEGRATION:
        return f"{_KEY_PREFIXES[source]}:{action_id}"
    return f"{_KEY_PREFIXES[source]}:{action_id}:{trigger_status}"


class ActionRun(BaseModel):

    """
    One run of a pipeline action.

    ``action`` is what the run executes; a record the runner writes about its own work has none and cannot be run
    again. ``requested_by`` is the id of the operator who asked for the run, None for a run a status change claimed.
    """

    model_config = ConfigDict(extra="ignore")

    base_key: str
    attempt: int = 1
    action_type: str = ""
    trigger_status: str = ""
    source: ActionRunSource
    status: ActionRunStatus
    action: ActionSpec | None = None
    requested_by: int | None = None
    error: str = ""
    detail: str = ""
    updated_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _first_attempt_of_key(cls, data: object) -> object:
        # A record stored before reruns existed has only its key, which is the key of a first attempt.
        if isinstance(data, dict) and "base_key" not in data and "key" in data:
            return {**data, "base_key": data["key"]}
        return data

    @computed_field
    @property
    def key(self) -> str:
        return self.base_key if self.attempt == 1 else f"{self.base_key}{RERUN_SEPARATOR}{self.attempt}"

    def in_progress(self, now: datetime) -> bool:
        """Whether the run is pending or started and has not been abandoned."""
        if self.status not in ACTIVE_ACTION_RUN_STATUSES or self.updated_at is None:
            return False
        return now - self.updated_at < ABANDONED_ACTION_RUN_AFTER
