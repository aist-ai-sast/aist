"""
The report a task returns about the object it was dispatched for, and the status endpoints' reading of it.

A report names its subject: the kind of task and the object's id. A status endpoint reads a task's outcome only
from a report naming the subject it answers for, so a task id never discloses another object's result; whether a
task is still running or has failed is reported whatever its subject.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from celery import states
from celery.result import AsyncResult
from pydantic import BaseModel, ConfigDict, ValidationError

TASK_FAILED_DETAIL = "The task failed — see server logs."


class TaskPurpose(StrEnum):
    PROVIDER_VALIDATION = "provider_validation"
    PROVIDER_TICKET_OPTIONS = "provider_ticket_options"
    INTEGRATION_VALIDATION = "integration_validation"


class TaskSubject(BaseModel):

    """What a task was dispatched for: the kind of task and the id of the object it works on."""

    model_config = ConfigDict(frozen=True)

    purpose: TaskPurpose
    object_id: int


class ValidationOutcome(BaseModel):

    """Whether a validation found the object's settings working; ``valid`` is None until it has run."""

    valid: bool | None = None
    detail: str = ""


VALIDATION_FAILED = ValidationOutcome(valid=False, detail=TASK_FAILED_DETAIL)


class TaskReport[OutcomeT: BaseModel](BaseModel):

    """A task's result: its subject and its outcome."""

    subject: TaskSubject
    outcome: OutcomeT

    def as_result(self) -> dict[str, Any]:
        """The report as the task returns it to the result backend."""
        return self.model_dump(mode="json")


@dataclass(frozen=True)
class TaskStatus[OutcomeT: BaseModel]:

    """A task's state and its outcome as a status endpoint returns them; ``done`` once the outcome is final."""

    state: str
    outcome: OutcomeT
    done: bool = False

    def body(self) -> dict[str, Any]:
        return {"state": self.state, "done": self.done, **self.outcome.model_dump(mode="json")}


def read_task_report[OutcomeT: BaseModel](task_id: str, subject: TaskSubject, failed: OutcomeT) -> TaskStatus[OutcomeT]:
    """
    The state of the task ``task_id`` and the outcome its report gives for ``subject``.

    Until the task ends, its own state with the outcome type's empty outcome; a task that failed, FAILURE with
    ``failed``; a finished result that is not a report on ``subject``, PENDING with the empty outcome.
    """
    outcome_type = type(failed)
    result = AsyncResult(task_id)
    if result.state not in states.READY_STATES:
        return TaskStatus(result.state, outcome_type())
    if result.state != states.SUCCESS:
        return TaskStatus(states.FAILURE, failed, done=True)
    try:
        report = TaskReport[outcome_type].model_validate(result.result)
    except ValidationError:
        report = None
    if report is None or report.subject != subject:
        return TaskStatus(states.PENDING, outcome_type())
    return TaskStatus(states.SUCCESS, report.outcome, done=True)
