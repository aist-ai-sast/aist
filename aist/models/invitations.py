"""A proposal is never a membership. A null organization denotes platform access."""
from dataclasses import dataclass
from functools import cached_property

from django.conf import settings
from django.db import models
from django.db.models import Q


@dataclass(frozen=True, slots=True)
class ProjectAccessGrant:
    project_id: int
    role_id: int

    @classmethod
    def from_rows(cls, rows):
        return tuple(cls(**row) for row in rows)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProposedAccess:
    role_id: int | None = None
    project_grants: tuple[ProjectAccessGrant, ...] = ()

    @classmethod
    def from_grants(cls, role_id, grants):
        return cls(role_id=role_id, project_grants=ProjectAccessGrant.from_rows(grants or ()))


class Invitation(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        ACCEPTED = "accepted"
        REVOKED = "revoked"
        DECLINED = "declined"

    class Delivery(models.TextChoices):
        QUEUED = "queued"
        SENT = "sent"
        FAILED = "failed"

    email = models.EmailField(db_index=True)
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    organization = models.ForeignKey("aist.Organization", null=True, on_delete=models.CASCADE, related_name="invitations")
    role_id = models.PositiveIntegerField(null=True)
    project_grants = models.JSONField(default=list)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    delivery = models.CharField(max_length=12, choices=Delivery.choices, default=Delivery.QUEUED)
    decided_at = models.DateTimeField(null=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "email"], condition=Q(status="pending"), name="pending_org_invite"),
            models.UniqueConstraint(fields=["email"], condition=Q(status="pending", organization=None), name="pending_platform_invite"),
            models.CheckConstraint(condition=(
                Q(organization=None, role_id=None, project_grants=[]) |
                Q(organization__isnull=False, role_id__isnull=False, project_grants=[]) |
                (Q(organization__isnull=False, role_id=None) & ~Q(project_grants=[]))
            ), name="invitation_exactly_one_scope"),
        ]

    @cached_property
    def access_proposal(self):
        return ProposedAccess.from_grants(self.role_id, self.project_grants)
