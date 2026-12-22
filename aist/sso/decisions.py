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


class InvitationDecision(TextChoices):

    """What a signed-in visitor does with an invitation."""

    JOIN = "join"
    DECLINE = "decline"
    SIGN_OUT = "sign_out"


class InvitationPage(TextChoices):

    """The one state the invitation page shows."""

    OPENING = "opening"
    ERROR = "error"
    ACCEPTED = "accepted"
    JOINED = "joined"
    DECLINED = "declined"
    MEMBER_CHOICE = "member_choice"
    OTHER_ACCOUNT = "other_account"
    EXISTING_ACCOUNT = "existing_account"
    CHOOSE_METHOD = "choose_method"


class EditorMode(TextChoices):
    ACCESS = "access"
    REVIEW = "review"
    DIRECTORY = "directory"
    ADD = "add"
    INVITATIONS = "invitations"
