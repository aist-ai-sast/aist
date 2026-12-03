"""Task context for native pghistory events."""
from __future__ import annotations

from contextlib import contextmanager

import pghistory
from celery import current_task
from dojo.auditlog.helpers import get_serializable_pghistory_context


@contextmanager
def task_history_context():
    """Attribute AIST task writes using the actor propagated by the existing Celery base."""
    if not current_task or not current_task.name.startswith("aist."):
        yield
        return
    inherited = get_serializable_pghistory_context()
    metadata = inherited["metadata"] if inherited else {}
    actor = metadata.get("user", current_task.request.kwargs.get("async_user_id"))
    task_metadata = {"user": actor, "source": "celery", "task_name": current_task.name, "task_id": current_task.request.id}
    with pghistory.context(**task_metadata):
        try:
            yield
        finally:
            # Native nested contexts merge metadata; eager tasks must return it to the caller.
            if inherited:
                pghistory.context(**{key: metadata.get(key) for key in task_metadata})
