"""Checking that a work-item provider can reach its tracker and, when it files tickets, file them as configured."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aist.work_items.backends.base import WorkItemSyncError
from aist.work_items.backends.registry import tracker_session
from aist.work_items.creation import read_ticket_options, ticket_filing_providers

if TYPE_CHECKING:
    from aist.models import WorkItemProvider

logger = logging.getLogger(__name__)


def validate_provider(provider: WorkItemProvider) -> tuple[bool, str]:
    """
    Check ``provider``'s credentials and, when it files tickets, that its project offers its issue type and priorities.

    The tracker is reached through the provider's VPN when one is bound, which needs a worker with Docker socket
    access. Returns (valid, detail) — never raises.
    """
    try:
        with tracker_session(provider, f"wip-validate-{provider.pk}") as tracker:
            if not tracker.validate_credentials():
                return False, "Credentials are invalid or connectivity check failed."
            if not ticket_filing_providers().filter(pk=provider.pk).exists():
                return True, ""
            settings = provider.ticket_creation
            options = read_ticket_options(tracker, settings.project_key, settings.issue_type)
            problem = options.problem_with(settings.issue_type, settings.priority_by_severity.values())
            return not problem, problem
    except NotImplementedError:
        return False, "This provider type does not support credential validation."
    except WorkItemSyncError as exc:
        return False, str(exc)
    except Exception as exc:
        logger.exception("WorkItemProvider[%s] validation error", provider.pk)
        return False, f"Validation failed ({type(exc).__name__}) — see server logs."
