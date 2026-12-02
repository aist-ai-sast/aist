"""Marking a finding a duplicate of another as one change."""
from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import transaction
from dojo.finding.deduplication import set_duplicate

if TYPE_CHECKING:
    from dojo.models import Finding


def mark_duplicate(new_finding: Finding, existing_finding: Finding) -> None:
    """
    Mark ``new_finding`` a duplicate of ``existing_finding`` with the platform's ``set_duplicate``, all or nothing.

    ``set_duplicate`` also re-points the findings that duplicate ``new_finding``, unlinking each before marking it,
    and can refuse one part-way; a refusal keeps none of the change, so no finding is left a duplicate of nothing.
    On refusal ``new_finding`` is reloaded and the error is raised.
    """
    try:
        with transaction.atomic():
            set_duplicate(new_finding, existing_finding)
    except Exception:
        new_finding.refresh_from_db()
        raise
