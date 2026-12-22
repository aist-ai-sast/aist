"""Propose initial access, then apply it exactly once on proof of identity."""
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, CharField, F, Value, When
from django.urls import reverse
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from rest_framework.exceptions import ValidationError

from aist.authz.members import InvitationAccess, InvitationAction, managed_organizations
from aist.authz.permissions import require_administrator
from aist.members.accounts import account_for, allocate_account, lock_address
from aist.members.email import send_action_email
from aist.members.service import ALREADY_MEMBER, OrganizationMembershipService
from aist.models import Invitation
from aist.roles import ASSIGNABLE_ROLES
from aist.utils.ordering import RequestedOrdering
from aist.utils.urls import public_url

User = get_user_model()

SALT = "aist.invitation"
UNAVAILABLE = "This invitation is unavailable. Sign in or ask the sender for a new invitation."


INVITE_COLUMNS = {"email": "email", "invited": "created", "expires": "expires_at", "delivery": "delivery",
                  "status": "state", "scope": "scope_name", "access": "access"}
EXPIRED = "expired"


class InvitationScope(StrEnum):
    PLATFORM = "platform"
    ORGANIZATION = "organization"


def role_label(role_id):
    return Roles(role_id).name


def access_label(invite):
    if not invite.organization_id:
        return "Superuser"
    return role_label(invite.role_id) if invite.role_id else "Selected projects"


def scope_label(invite):
    return invite.organization.name if invite.organization_id else "Platform"


def active_invitations(email=None):
    active = Invitation.objects.filter(status=Invitation.Status.PENDING, expires_at__gt=timezone.now())
    return active if email is None else active.filter(email=email)


def list_invitations(queryset, *, q="", status="", scope="", ordering="-invited"):
    records = queryset.select_related("organization", "invited_by", "decided_by").annotate(
        state=Case(When(status=Invitation.Status.PENDING, expires_at__lte=timezone.now(), then=Value(EXPIRED)), default=F("status")),
        scope_name=Case(When(organization=None, then=Value("Platform")), default=F("organization__name"), output_field=CharField()),
        access=Case(When(organization=None, then=Value("Superuser")),
                    *[When(role_id=pk, then=Value(Roles(pk).name)) for pk in ASSIGNABLE_ROLES],
                    default=Value("Selected projects")),
    )
    if q:
        records = records.filter(email__icontains=q)
    if status:
        records = records.filter(state=status)
    if scope:
        records = records.filter(organization__isnull=scope == InvitationScope.PLATFORM)
    order = RequestedOrdering.parse(ordering)
    column = INVITE_COLUMNS[order.key]
    return records.order_by(("-" if order.descending else "") + column, "-pk")


def invitation_projects(records, *, actor):
    return InvitationAccess(actor, records).projects if actor and actor.is_active else {}


def has_account(email):
    return User.objects.filter(email__iexact=email).exists()


def _deliver(invite):
    token = signing.dumps([invite.pk, invite.revision], salt=SALT)
    access = f"{scope_label(invite)} · {access_label(invite)}"
    intro = f"You have been invited to AIST as {invite.email}. Access: {access}. "
    if not invite.organization_id:
        intro += "Superusers can manage every organization and platform setting. "
    if invite.revision > 1:
        intro += "This invitation replaces the previous link. "
    deadline = f"{invite.expires_at:%d %b %Y, %H:%M UTC}"
    if has_account(invite.email):
        intro += f"Sign in with your AIST account and accept by {deadline}. "
    else:
        intro += f"Choose your sign-in method by {deadline}. "
    intro += "If you did not expect this invitation, ignore this email."
    delivery = Invitation.Delivery.FAILED
    try:
        send_action_email(
            invite.email, "You have been invited to AIST", heading="Welcome to AIST",
            recipient_name=invite.first_name, intro=intro, cta="Accept invitation",
            action_url=public_url(reverse("accept_invitation") + "#" + token),
        )
        delivery = Invitation.Delivery.SENT
    finally:
        Invitation.objects.filter(pk=invite.pk, revision=invite.revision).update(delivery=delivery)


def _issue(invite):
    invite.expires_at = timezone.now() + timedelta(days=settings.AIST_INVITATION_DAYS)
    invite.delivery = Invitation.Delivery.QUEUED
    invite.save()
    transaction.on_commit(lambda: _deliver(invite), robust=True)


def _membership(invite):
    actor = invite.invited_by
    if not actor or not actor.is_active:
        raise PermissionDenied(UNAVAILABLE)
    if not invite.organization_id:
        require_administrator(actor)
        return None, None
    organization = managed_organizations(actor).select_for_update(no_key=True).filter(pk=invite.organization_id).first()
    if organization is None:
        raise PermissionDenied(UNAVAILABLE)
    return OrganizationMembershipService(organization, actor), invite.access_proposal


@dataclass(frozen=True, slots=True)
class InvitationIssued:

    """The invitation an add-user request issued."""

    invitation_id: int
    email: str


def _require_invitable(service, access, email) -> None:
    """Refuse an invitation the address cannot accept: an existing account for a platform invitation, or a member."""
    user = account_for(email)
    if service is None:
        if user:
            raise ValidationError({"email": "An account already uses this address. Manage its platform access in the user profile."})
        return
    if user and service.has_member(user):
        raise ValidationError({"email": ALREADY_MEMBER})
    service.validate_access(access.role_id, access.project_grants)


@transaction.atomic
def add_user(*, actor, organization, proposal: Invitation) -> InvitationIssued:
    """
    Issue an invitation; access is granted only when the invitee accepts.

    For an organization invitation the answer is the same whether or not an account exists; only an
    existing member is refused, which the actor already sees in the member list. A platform
    invitation is refused for an existing account.
    """
    email = lock_address(proposal.email)
    proposal.email = email
    proposal.organization = organization
    proposal.invited_by = actor
    service, access = _membership(proposal)
    _require_invitable(service, access, email)
    pending = Invitation.objects.filter(email=email, organization=organization, status=Invitation.Status.PENDING)
    if active_invitations(email).filter(organization=organization).exists():
        raise ValidationError({"email": "Invitation already pending. Open Invitations to resend or revoke it."})
    revoke_pending(pending)
    _issue(proposal)
    return InvitationIssued(invitation_id=proposal.pk, email=email)


def revoke_pending(queryset, *, actor=None):
    queryset.filter(status=Invitation.Status.PENDING).update(
        status=Invitation.Status.REVOKED, decided_at=timezone.now(), decided_by=actor,
    )


@transaction.atomic
def manage_invitation(queryset, *, actor, invitation_id, revision, action):
    records = queryset.filter(pk=invitation_id, revision=revision, status=Invitation.Status.PENDING)
    email = records.values_list("email", flat=True).first()
    if not email:
        raise ValidationError(UNAVAILABLE)
    lock_address(email)
    invite = records.select_for_update().first()
    if not invite:
        raise ValidationError(UNAVAILABLE)
    if action not in InvitationAccess(actor, [invite]).allowed_actions(invite):
        raise PermissionDenied(UNAVAILABLE)
    invite.invited_by = actor
    service, access = _membership(invite)
    if action == InvitationAction.REVOKE:
        revoke_pending(records, actor=actor)
        return
    _require_invitable(service, access, email)
    invite.revision += 1
    _issue(invite)


def from_token(token):
    try:
        pk, revision = signing.loads(token, salt=SALT)
    except signing.BadSignature as exc:
        raise PermissionDenied(UNAVAILABLE) from exc
    invite = Invitation.objects.select_related("organization").filter(pk=pk).first()
    if not invite or invite.status in {Invitation.Status.REVOKED, Invitation.Status.DECLINED}:
        raise PermissionDenied(UNAVAILABLE)
    if invite.status == Invitation.Status.ACCEPTED:
        msg = "Invitation already accepted. Sign in to continue."
        raise PermissionDenied(msg)
    if invite.revision != revision:
        msg = "This link was replaced. Open the latest invitation email."
        raise PermissionDenied(msg)
    if invite.expires_at <= timezone.now():
        msg = "Invitation expired. Ask the sender to resend it."
        raise PermissionDenied(msg)
    return invite


@transaction.atomic
def accept(*, email, invitation_id, revision, establish_identity):
    email = lock_address(email)
    invite = _open_invitation(email, invitation_id, revision)
    service, access = _membership(invite)
    if account_for(email) or invite.expires_at <= timezone.now():
        raise PermissionDenied(UNAVAILABLE)
    user = allocate_account(invite, superuser=service is None)
    if service:
        service.assign_member(user, role_id=access.role_id, project_grants=access.project_grants)
    establish_identity(user, invite)
    _decide(invite, user, Invitation.Status.ACCEPTED)
    # A platform invitation creates an account, which now exists; organization invitations stay
    # open for the new account to accept.
    revoke_pending(Invitation.objects.filter(email=email, organization__isnull=True))
    return user


def _decide(invite, user, status):
    invite.status = status
    invite.decided_by = user
    invite.decided_at = timezone.now()
    invite.save(update_fields=["status", "decided_by", "decided_at"])


def _open_invitation(email, invitation_id, revision, *, organization_only=False):
    """The open invitation to ``email`` with this id and revision, locked; the caller holds the address lock."""
    invite = active_invitations(email).select_for_update().filter(pk=invitation_id, revision=revision)
    if organization_only:
        invite = invite.filter(organization__isnull=False)
    invite = invite.first()
    if invite is None:
        raise PermissionDenied(UNAVAILABLE)
    return invite


def is_addressed_to(invite, user) -> bool:
    """Whether ``user`` is the account an organization invitation is addressed to."""
    email = (user.email or "").strip().lower()
    return bool(invite.organization_id and email and email == invite.email)


def _invitation_for(user, invitation_id, revision):
    """The open organization invitation addressed to ``user``, locked under the address lock."""
    if not (user.email or "").strip():
        raise PermissionDenied(UNAVAILABLE)
    return _open_invitation(lock_address(user.email), invitation_id, revision, organization_only=True)


@transaction.atomic
def accept_existing(user, invitation_id, revision):
    """Join the invitation's organization with the access it proposes, as the signed-in invitee."""
    invite = _invitation_for(user, invitation_id, revision)
    service, access = _membership(invite)
    service.assign_member(user, role_id=access.role_id, project_grants=access.project_grants)
    _decide(invite, user, Invitation.Status.ACCEPTED)
    return invite.organization


@transaction.atomic
def decline(user, invitation_id, revision):
    """Close the invitation addressed to the signed-in invitee without joining."""
    _decide(_invitation_for(user, invitation_id, revision), user, Invitation.Status.DECLINED)
