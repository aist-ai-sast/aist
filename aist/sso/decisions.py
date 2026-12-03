from dataclasses import dataclass

from django.db.models import TextChoices

from aist.models import Organization


class GoogleAccessMode(TextChoices):
    FULL = "full", "Organization member"
    RESTRICTED = "restricted", "Selected projects only"
    SUPERUSER = "superuser", "Platform administrator — all organizations and all administration"
    KEEP = "keep", "Keep existing account permissions"


class GoogleDecision(TextChoices):
    APPROVE = "approve", "Approve"
    REJECT = "reject", "Reject"
    PROJECTS = "projects", "Load projects"


@dataclass(frozen=True, slots=True)
class GoogleApproval:
    organization: Organization
    access: GoogleAccessMode
    role_id: int | None = None
    project_ids: tuple[int, ...] = ()
    link_existing: bool = False
