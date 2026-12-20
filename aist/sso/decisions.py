from dataclasses import dataclass

from django.db.models import TextChoices

from aist.models import Organization
from aist.models.invitations import ProposedAccess


class GoogleAccessMode(TextChoices):
    FULL = "full", "Organization member"
    RESTRICTED = "restricted", "Selected projects only"
    KEEP = "keep", "Keep existing account permissions"


class GoogleDecision(TextChoices):
    APPROVE = "approve", "Approve"
    REJECT = "reject", "Reject"


@dataclass(frozen=True, slots=True)
class GoogleApproval(ProposedAccess):
    organization: Organization
    access: GoogleAccessMode
    link_existing: bool = False


class InvitationMethod(TextChoices):
    GOOGLE = "google"
    PASSWORD = "password"  # noqa: S105


class EditorMode(TextChoices):
    ACCESS = "access"
    REVIEW = "review"
    DIRECTORY = "directory"
    ADD = "add"
    INVITATIONS = "invitations"
