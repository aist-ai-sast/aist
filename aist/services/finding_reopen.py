"""Making a settled finding open again."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils import timezone
from dojo.risk_acceptance.helper import risk_unaccept

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser
    from dojo.models import Finding


def reopen_finding(finding: Finding, *, user: AbstractBaseUser) -> None:
    """
    Clear everything that settled the finding, on the instances it affects too, and save it.

    One that is already open keeps the instances it was fixed on.
    """
    was_open = finding.active
    risk_unaccept(user, finding, perform_save=False)
    finding.active = True
    finding.is_mitigated = False
    finding.false_p = False
    finding.out_of_scope = False
    finding.duplicate = False
    finding.under_review = False
    finding.last_reviewed = timezone.now()
    finding.last_reviewed_by = user
    finding.save()
    if not was_open:
        # Closing a finding closes its affected instances with it.
        finding.status_finding.update(
            mitigated=False, mitigated_time=None, mitigated_by=None, last_modified=finding.last_reviewed)
