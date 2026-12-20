"""
Organization membership & per-project access management.

Invitation and Google admission delegate initial grants to this service.
Project edits and initial assignments lock the selected projects.

Membership model (org membership REQUIRED, per-project overrides are LOCAL):
- Every member is a ``Product_Type_Member`` of the org — membership is the
  precondition for any access.
- Full member (``OrgMemberAccessScope.restricted`` is False) → sees every
  project at their org-wide role, EXCEPT projects with an explicit
  per-project override: a ``ProjectAccessDenial`` (no access) or a
  ``Product_Member`` grant capped at (never above) their org-wide role.
  Touching one project's override never affects any other project.
- Restricted member (``OrgMemberAccessScope.restricted`` is True, set only by
  a restricted assignment or cleared by ``reset_to_full_access``) → org member
  (baseline Reader) PLUS ``Product_Member`` grants that are the ONLY source of
  their access — including zero of them, meaning zero access everywhere.
- A ``Product_Member`` without org membership grants NOTHING.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Product_Type_Member, Role
from rest_framework.exceptions import PermissionDenied, ValidationError

from aist.authz.members import AssignmentPolicy, MemberAction, MembershipPolicy, managed_organizations
from aist.authz.permissions import require_administrator
from aist.members.email import send_set_password_email
from aist.models import (
    AISTApiToken,
    AISTProject,
    Organization,
    OrgMemberAccessScope,
    OrgMembershipAction,
    OrgMembershipHistory,
    ProjectAccessDenial,
)
from aist.models.invitations import ProjectAccessGrant, ProposedAccess
from aist.roles import ASSIGNABLE_ROLES

if TYPE_CHECKING:
    from collections.abc import Sequence

User = get_user_model()


@dataclass(slots=True)
class ProjectGrantView:
    project_id: int
    product_id: int
    project_name: str
    role_id: int
    role_name: str


@dataclass(slots=True)
class MemberView:
    user_id: int
    username: str
    email: str
    first_name: str
    last_name: str
    is_active: bool
    role_id: int | None
    role_name: str
    membership_type: str  # "full" | "restricted"
    allowed_actions: tuple[MemberAction, ...]
    token_count: int = 0
    project_grants: list[ProjectGrantView] = field(default_factory=list)
    denied_project_ids: list[int] = field(default_factory=list)

    @property
    def has_token(self) -> bool:
        return self.token_count > 0


class OrganizationMembershipService:

    """
    Membership operations scoped to a single organization.

    Admission rechecks management authority when credentials are established.
    Subsequent changes use the organization's API policy and per-grant checks.
    """

    def __init__(self, organization: Organization, actor: User) -> None:
        self.organization = organization
        self.product_type = organization.ensure_product_type()
        self.actor = actor
        self.policy = MembershipPolicy(actor, organization)

    def access_options(self, user_id=None):
        member = self._require_member(user_id) if user_id is not None else None
        return self._assignments(None).options(self.organization, member)

    def list_members(self) -> list[MemberView]:
        grants = self._project_grants_by_user()
        denials = self._denied_project_ids_by_user()
        members = [
            self._member_view(member, grants.get(member.user_id, []), denials.get(member.user_id, []))
            for member in self.policy.members()
        ]
        token_counts = self._token_counts([member.user_id for member in members])
        for member in members:
            member.token_count = token_counts.get(member.user_id, 0)
        return sorted(members, key=lambda m: (m.username or "").lower())

    def _token_counts(self, user_ids) -> dict[int, int]:
        rows = (
            AISTApiToken.objects
            .filter(user_id__in=user_ids, organization=self.organization, revoked_at__isnull=True)
            .values("user_id")
            .annotate(count=Count("id"))
        )
        return {row["user_id"]: row["count"] for row in rows}

    def list_project_grants(self, user_id: int) -> list[ProjectGrantView]:
        self._require_member(user_id)
        return self._project_grants_by_user().get(user_id, [])

    # -- membership mutations -------------------------------------------

    def _record_history(
        self, *, target_user: User, action: str, previous_role: int | None, new_role: int | None,
    ) -> None:
        OrgMembershipHistory.objects.create(
            organization=self.organization,
            actor=self.actor,
            target_user=target_user,
            action=action,
            previous_role=previous_role,
            new_role=new_role,
        )

    def require_management(self):
        if not managed_organizations(self.actor).filter(pk=self.organization.pk).exists():
            raise PermissionDenied

    def validate_access(self, role_id, project_grants):
        self.require_management()
        self._require_full_or_restricted(role_id, project_grants)
        if role_id is not None:
            role = self._role_or_400(role_id)
            self._assignments().require_role(self.organization.pk, role.id)
            return role, []
        if len({grant.project_id for grant in project_grants}) != len(project_grants):
            raise ValidationError({"project_grants": "Select each project only once."})
        assignments = self._assignments([grant.project_id for grant in project_grants])
        projects = [
            self._project_role(grant.project_id, grant.role_id, assignments=assignments, lock=True)
            for grant in sorted(project_grants, key=lambda item: item.project_id)
        ]
        return None, projects

    @transaction.atomic
    def assign_by_id(self, user_id, *, role_id=None, project_grants=None):
        require_administrator(self.actor)
        user = self._lock_user(user_id)
        if user is None:
            raise ValidationError({"user_id": "Unknown user."})
        access = ProposedAccess.from_grants(role_id, project_grants)
        self.assign_member(user, role_id=access.role_id, project_grants=access.project_grants)

    @transaction.atomic
    def assign_member(self, user: User, *, role_id: int | None = None, project_grants: Sequence[ProjectAccessGrant] | None = None) -> None:
        """Assign a new membership without changing the user's credentials or sending an invitation."""
        if not user.is_active:
            raise ValidationError({"email": "Account disabled. Contact a platform administrator."})
        role, projects = self.validate_access(role_id, project_grants)
        if Product_Type_Member.objects.filter(product_type=self.product_type, user=user).exists():
            msg = "This user is already a member. Edit their existing access instead."
            raise ValidationError(msg)
        self._assign_initial_access(user, role, projects)
        self._record_history(target_user=user, action=OrgMembershipAction.INVITED, previous_role=None,
                             new_role=role_id if role_id is not None else Roles.Reader.value)

    def _assign_initial_access(self, user, role, projects):
        if role is not None:
            self._set_org_role(user, role)
            self._set_restricted(user, restricted=False)
        else:
            self._ensure_org_membership(user)
            self._set_restricted(user, restricted=True)
            for project, project_role in projects:
                self._save_project_role(user, project, project_role)

    @transaction.atomic
    def change_role(self, *, user_id: int, role_id: int) -> None:
        member = self._require_member(user_id, lock=True, action=MemberAction.CHANGE_ROLE)
        new_role = self._role_or_400(role_id)
        self._assignments().require_role(self.organization.pk, new_role.id)
        previous_role_id = member.role_id
        member.role = new_role
        member.save(update_fields=["role"])
        self._record_history(
            target_user=member.user,
            action=OrgMembershipAction.ROLE_CHANGED,
            previous_role=previous_role_id,
            new_role=new_role.id,
        )

    @transaction.atomic
    def remove_member(self, *, user_id: int) -> None:
        org_member = self._require_member(user_id, lock=True, action=MemberAction.REMOVE)
        target_user = org_member.user
        # Remove every trace of the user's access inside this organization.
        Product_Member.objects.filter(
            user_id=user_id, product__prod_type=self.product_type,
        ).delete()
        Product_Type_Member.objects.filter(
            product_type=self.product_type, user_id=user_id,
        ).delete()
        OrgMemberAccessScope.objects.filter(
            organization=self.organization, user_id=user_id,
        ).delete()
        ProjectAccessDenial.objects.filter(
            user_id=user_id,
            project__product__prod_type=self.product_type,
        ).delete()
        AISTApiToken.objects.filter(
            user_id=user_id,
            organization=self.organization,
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())
        self._deactivate_if_orphaned(user_id)
        self._record_history(
            target_user=target_user,
            action=OrgMembershipAction.REMOVED,
            previous_role=org_member.role_id,
            new_role=None,
        )

    @staticmethod
    def _deactivate_if_orphaned(user_id: int) -> None:
        """
        If this removal left the user with no membership in any organization,
        deactivate their account. Only a platform administrator may restore it.
        Superusers are exempt: their access doesn't derive from org
        membership, so losing their last org membership must not lock them
        out of everything else.
        """
        has_any_membership = Product_Type_Member.objects.filter(user_id=user_id).exists()
        if not has_any_membership:
            User.objects.filter(pk=user_id, is_active=True, is_superuser=False).update(is_active=False)

    def reset_password(self, *, user_id: int) -> None:
        user = self._require_member(user_id, action=MemberAction.RESET_PASSWORD).user
        send_set_password_email(user)

    # -- per-project grant mutations ------------------------------------

    @transaction.atomic
    def grant_project(self, *, user_id: int, project_id: int, role_id: int) -> None:
        member = self._require_member(user_id, lock=True)
        project, role = self._project_role(project_id, role_id, assignments=self._assignments([project_id]), member=member, lock=True)
        self._save_project_role(member.user, project, role)

    @transaction.atomic
    def revoke_project(self, *, user_id: int, project_id: int) -> None:
        user = self._require_member(user_id, lock=True).user
        project = self._project_in_org_or_400(project_id, lock=True)
        self._editable_grants(user, project).delete()
        # Full members inherit access without a grant, so revocation needs an explicit denial.
        ProjectAccessDenial.objects.get_or_create(user=user, project=project)

    @transaction.atomic
    def reset_to_full_access(self, *, user_id: int) -> None:
        """
        Explicit, deliberate way back to full org access — the only path that
        clears ``restricted``. Also drops any stray Product_Member grants and
        ProjectAccessDenial overrides so a later re-narrowing doesn't silently
        resurrect old, forgotten state.
        """
        user = self._require_member(user_id, lock=True, action=MemberAction.RESET_ACCESS).user
        Product_Member.objects.filter(user=user, product__prod_type=self.product_type).delete()
        ProjectAccessDenial.objects.filter(user=user, project__product__prod_type=self.product_type).delete()
        self._set_restricted(user, restricted=False)

    # -- internal: grants ------------------------------------------------

    def _assignments(self, project_ids=()):
        return AssignmentPolicy(self.actor, [self.organization.pk], project_ids)

    def _project_role(self, project_id, role_id, *, assignments, lock, member=None):
        project = self._project_in_org_or_400(project_id, lock=lock)
        role = self._role_or_400(role_id)
        assignments.require_role(self.organization.pk, role_id, project_id=project_id, member=member)
        return project, role

    def _editable_grants(self, user, project):
        grants = Product_Member.objects.filter(user=user, product=project.product)
        self._assignments([project.pk]).require_editable(project, user)
        return grants

    def _save_project_role(self, user, project, role):
        self._editable_grants(user, project)
        Product_Member.objects.update_or_create(
            user=user, product=project.product, defaults={"role": role},
        )
        ProjectAccessDenial.objects.filter(user=user, project=project).delete()

    def _set_org_role(self, user: User, role: Role) -> None:
        Product_Type_Member.objects.update_or_create(
            product_type=self.product_type, user=user, defaults={"role": role},
        )

    # -- internal: lookups & guards -------------------------------------

    def _project_grants_by_user(self) -> dict[int, list[ProjectGrantView]]:
        projects_by_product = {
            project.product_id: project
            for project in self.policy.projects().select_related("product")
        }
        grants: dict[int, list[ProjectGrantView]] = {}
        for pm in (
            Product_Member.objects
            .filter(product_id__in=projects_by_product)
            .select_related("product", "role")
        ):
            project = projects_by_product.get(pm.product_id)
            if project is None:
                continue
            grants.setdefault(pm.user_id, []).append(
                ProjectGrantView(
                    project_id=project.id,
                    product_id=pm.product_id,
                    project_name=pm.product.name,
                    role_id=pm.role_id,
                    role_name=pm.role.name,
                ),
            )
        return grants

    def _denied_project_ids_by_user(self) -> dict[int, list[int]]:
        denials: dict[int, list[int]] = {}
        for denial in ProjectAccessDenial.objects.filter(project__in=self.policy.projects()):
            denials.setdefault(denial.user_id, []).append(denial.project_id)
        return denials

    def _set_restricted(self, user: User, *, restricted: bool) -> None:
        OrgMemberAccessScope.objects.update_or_create(
            organization=self.organization, user=user, defaults={"restricted": restricted},
        )

    def _member_view(
        self,
        tm: Product_Type_Member,
        grants: list[ProjectGrantView],
        denied_project_ids: list[int],
    ) -> MemberView:
        return MemberView(
            allowed_actions=self.policy.allowed_actions(tm),
            user_id=tm.user_id,
            username=tm.user.username,
            email=tm.user.email,
            first_name=tm.user.first_name,
            last_name=tm.user.last_name,
            is_active=tm.user.is_active,
            role_id=None if tm.restricted else tm.role_id,
            denied_project_ids=denied_project_ids,
            role_name="Selected projects only" if tm.restricted else tm.role.name,
            membership_type="restricted" if tm.restricted else "full",
            project_grants=grants,
        )

    def _project_in_org_or_400(self, project_id: int, *, lock: bool = False) -> AISTProject:
        qs = self.policy.projects().filter(pk=project_id).select_related("product")
        if lock:
            qs = qs.select_for_update(of=("self",))
        project = qs.first()
        if project is None:
            raise ValidationError({"project_id": "Project does not belong to this organization."})
        return project

    def _role_or_400(self, role_id: int) -> Role:
        role = Role.objects.filter(id=role_id).first()
        if role is None or role_id not in ASSIGNABLE_ROLES:
            raise ValidationError({"role_id": "Unknown role."})
        return role

    def _ensure_org_membership(self, user: User) -> None:
        """Guarantee a baseline org membership (Reader) without downgrading an existing role."""
        Product_Type_Member.objects.get_or_create(
            product_type=self.product_type,
            user=user,
            defaults={"role": self._role_or_400(Roles.Reader.value)},
        )

    def _require_member(self, user_id: int, *, lock: bool = False, action: MemberAction | None = None) -> Product_Type_Member:
        # Removal or a change in authority may commit while waiting for the user lock.
        if lock:
            scope = self.policy.membership_scope().filter(user_id=user_id)
            if self._lock_user(user_id, members=scope) is None:
                raise self._missing_member()
        member = self.policy.members().filter(user_id=user_id).first()
        if member is None:
            raise self._missing_member()
        if action is not None:
            self.policy.require(member, action)
        return member

    @staticmethod
    def _missing_member():
        return ValidationError({"user_id": "User is not an organization-level member."})

    @staticmethod
    def _lock_user(user_id, *, members=None):
        users = User.objects.filter(pk=user_id)
        if members is not None:
            users = users.filter(pk__in=members.values("user_id"))
        return users.select_for_update(no_key=True).first()

    @staticmethod
    def _require_full_or_restricted(role_id: int | None, project_grants: Sequence[object] | None) -> None:
        has_role = role_id is not None
        has_grants = bool(project_grants)
        if has_role == has_grants:
            msg = "Provide exactly one of 'role_id' (full member) or 'project_grants' (restricted member)."
            raise ValidationError(msg)
