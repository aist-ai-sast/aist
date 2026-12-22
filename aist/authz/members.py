"""Authorization for membership operations, assignment choices and invitations."""
from dataclasses import dataclass
from enum import StrEnum

from django.db.models import Exists, F, OuterRef
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Product_Type_Group, Product_Type_Member
from rest_framework.exceptions import PermissionDenied, ValidationError

from aist.authz.accounts import password_reset_error
from aist.authz.permissions import is_administrator
from aist.authz.policy import Action, queryset_for_action
from aist.models import AISTProject, Invitation, Organization, OrgMemberAccessScope, ProjectAccessDenial
from aist.models.access import TokenAuthority
from aist.queries import ProductAccess
from aist.roles import ASSIGNABLE_ROLES, capped_project_role


class MemberAction(StrEnum):
    CHANGE_ROLE = "change_role"
    REMOVE = "remove"
    RESET_ACCESS = "reset_access"
    RESET_PASSWORD = "reset_password"  # noqa: S105


class InvitationAction(StrEnum):
    RESEND = "resend"
    REVOKE = "revoke"


def managed_organizations(actor):
    return queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=actor)


def managed_projects(actor):
    return queryset_for_action(resource=AISTProject, action=Action.PROJECT_OPERATE, user=actor).filter(
        product__prod_type__aist_organization__in=managed_organizations(actor),
    )


def owned_organizations(actor):
    return queryset_for_action(resource=Organization, action=Action.OWNER_GRANT, user=actor)


def owner_projects(actor):
    return queryset_for_action(resource=AISTProject, action=Action.PROJECT_OWNER_GRANT, user=actor).filter(
        product__prod_type__aist_organization__in=owned_organizations(actor),
    )


@dataclass(frozen=True, slots=True)
class ProjectOption:
    id: int
    name: str
    role_id: int | None
    allowed_actions: tuple[str, ...]
    role_ids: tuple[Roles, ...]


@dataclass(frozen=True, slots=True)
class MembershipOptions:
    role_ids: tuple[Roles, ...]
    projects: tuple[ProjectOption, ...]
    default_role_id: int = Roles.Reader.value
    roles: tuple[Roles, ...] = ASSIGNABLE_ROLES


class AssignmentPolicy:

    """A single operation's role choices across the selected organizations and projects."""

    def __init__(self, actor, organization_ids, project_ids=()):
        self.actor = actor
        scope = managed_organizations(actor).filter(pk__in=organization_ids)
        self.organizations = set(scope.values_list("pk", flat=True))
        owners = owned_organizations(actor)
        self.owner_orgs = set(owners.filter(pk__in=self.organizations).values_list("pk", flat=True))
        self.project_records = []
        if project_ids is None or project_ids:
            projects = managed_projects(actor).filter(product__prod_type__aist_organization__in=self.organizations)
            if project_ids is not None:
                projects = projects.filter(pk__in=project_ids)
            self.project_records = list(projects.select_related("product").annotate(
                scope_id=F("product__prod_type__aist_organization"),
            ).only("pk", "product__name", "product__prod_type").order_by("product__name", "pk"))
        self.projects = {(p.scope_id, p.pk): p.product.name for p in self.project_records}
        self.project_ids = {pk for _, pk in self.projects}
        self.owner_projects = set(owner_projects(actor).filter(pk__in=self.project_ids).values_list("pk", flat=True))

    def roles(self, org_id, *, project_id=None, member=None):
        if not TokenAuthority.permits_mutations(self.actor) or org_id not in self.organizations:
            return ()
        if project_id is not None and (org_id, project_id) not in self.projects:
            return ()
        roles = ASSIGNABLE_ROLES
        if org_id not in self.owner_orgs or (project_id is not None and project_id not in self.owner_projects):
            roles = tuple(role for role in roles if role != Roles.Owner)
        if project_id is not None and member is not None and not member.restricted:
            roles = tuple(role for role in roles if capped_project_role(member.role_id, role) == role)
        return roles

    def require_role(self, org_id, role_id, *, project_id=None, member=None):
        if role_id not in self.roles(org_id, project_id=project_id):
            msg = "You cannot assign this role."
            raise PermissionDenied(msg)
        if role_id not in self.roles(org_id, project_id=project_id, member=member):
            raise ValidationError({"role_id": "Cannot grant a project role higher than the member's organization role."})

    def grant_actions(self, project_id, current, override):
        if project_id not in self.project_ids or not TokenAuthority.permits_mutations(self.actor):
            return ()
        if Roles.Owner in {current, override} and project_id not in self.owner_projects:
            return ()
        return (Action.PROJECT_OPERATE.value,)

    def require_editable(self, project, user):
        access = ProductAccess(user).project_roles([project])
        current, override = access.get(project.product_id, (None, None))
        if Action.PROJECT_OPERATE.value not in self.grant_actions(project.pk, current, override):
            msg = "Only a project owner can change this grant."
            raise PermissionDenied(msg)

    def options(self, organization, member):
        org_id = organization.pk
        access = ProductAccess(member.user).project_roles(self.project_records) if member is not None else {}
        choices = []
        for project in self.project_records:
            current, override = access.get(project.product_id, (None, None))
            actions = self.grant_actions(project.pk, current, override)
            choices.append(ProjectOption(
                id=project.pk, name=project.product.name,
                role_id=current,
                allowed_actions=actions,
                role_ids=self.roles(org_id, project_id=project.pk, member=member) if actions else (),
            ))
        return MembershipOptions(role_ids=self.roles(org_id), projects=tuple(choices))


class InvitationAccess(AssignmentPolicy):
    def __init__(self, actor, records):
        org_ids = {invite.organization_id for invite in records}
        projects = {grant.project_id for invite in records for grant in invite.access_proposal.project_grants}
        super().__init__(actor, org_ids, projects)
        self.platform = is_administrator(actor)

    def allowed_actions(self, invite):
        if not TokenAuthority.permits_mutations(self.actor) or invite.status != Invitation.Status.PENDING:
            return ()
        org_id = invite.organization_id
        if org_id is None:
            return (InvitationAction.REVOKE, InvitationAction.RESEND) if self.platform else ()
        if org_id not in self.organizations:
            return ()
        if invite.role_id is not None:
            assignable = invite.role_id in self.roles(org_id)
        else:
            assignable = all(
                grant.role_id in self.roles(org_id, project_id=grant.project_id) for grant in invite.access_proposal.project_grants
            )
        return (InvitationAction.REVOKE, InvitationAction.RESEND) if assignable else (InvitationAction.REVOKE,)


class MembershipPolicy:

    """Scope member data first. Evaluate record constraints for both reads and writes."""

    def __init__(self, actor, organization):
        self.actor = actor
        self.organization = organization

    def projects(self):
        return managed_projects(self.actor).filter(product__prod_type=self.organization.product_type_id)

    def membership_scope(self):
        """The organization's members the actor manages; a platform administrator is never one of them."""
        scope = managed_organizations(self.actor).filter(pk=self.organization.pk)
        return Product_Type_Member.objects.filter(
            product_type_id__in=scope.values("product_type_id"),
        ).exclude(user__is_superuser=True)

    def members(self):
        org = self.organization
        owners = owned_organizations(self.actor)
        grants = Product_Member.objects.filter(product__prod_type=org.product_type_id, user_id=OuterRef("user_id"))
        denials = ProjectAccessDenial.objects.filter(project__product__prod_type=org.product_type_id, user_id=OuterRef("user_id"))
        protected = grants.filter(role_id=Roles.Owner).exclude(product_id__in=owner_projects(self.actor).values("product_id"))
        managed = self.projects()
        groups = Product_Type_Group.objects.filter(product_type=org.product_type_id, group__users=OuterRef("user_id"))
        others = Product_Type_Member.objects.filter(product_type=org.product_type_id, role_id=Roles.Owner).exclude(user_id=OuterRef("user_id"))
        return self.membership_scope().select_related(
            "user__google_policy", "role",
        ).annotate(
            owner_authority=Exists(owners.filter(pk=org.pk)),
            inherited=Exists(groups),
            protected_grant=Exists(protected),
            other_owner=Exists(others),
            restricted=Exists(OrgMemberAccessScope.objects.filter(organization=org, user_id=OuterRef("user_id"), restricted=True)),
            has_grants=Exists(grants),
            has_denials=Exists(denials),
            unmanaged_grant=Exists(grants.exclude(product_id__in=managed.values("product_id"))),
            unmanaged_denial=Exists(denials.exclude(project__in=managed)),
        )

    def allowed_actions(self, member):
        return tuple(action for action in MemberAction if self._denial(member, action) is None)

    def require(self, member, action):
        if action in {MemberAction.CHANGE_ROLE, MemberAction.REMOVE} and member.role_id == Roles.Owner:
            member.other_owner = self._lock_owners(member)
        error = self._denial(member, action)
        if error is not None:
            raise error

    def _lock_owners(self, member):
        # Lock every owner in a stable order before deciding if another owner remains.
        owners = Product_Type_Member.objects.select_for_update().filter(
            product_type=self.organization.product_type_id, role_id=Roles.Owner,
        ).order_by("pk")
        return bool(set(owners.values_list("user_id", flat=True)) - {member.user_id})

    def _denial(self, member, action):
        if not TokenAuthority.permits_mutations(self.actor):
            return PermissionDenied()
        match action:
            case MemberAction.CHANGE_ROLE:
                return self._role_error(member)
            case MemberAction.REMOVE:
                return self._remove_error(member)
            case MemberAction.RESET_ACCESS:
                return self._reset_error(member)
            case MemberAction.RESET_PASSWORD:
                return password_reset_error(member.user)
            case _:
                return PermissionDenied()

    def _remove_error(self, member):
        if member.inherited:
            return PermissionDenied("Remove inherited organization access from groups before removing this membership.")
        return self._owner_error(member) or self._grant_removal_error(member)

    def _role_error(self, member):
        if member.restricted:
            return ValidationError("Restore full access before changing the organization role.")
        if member.user_id == self.actor.pk:
            return ValidationError({"user_id": "You cannot change your own organization role."})
        return self._owner_error(member)

    def _reset_error(self, member):
        if member.user_id == self.actor.pk:
            return PermissionDenied("You cannot reset your own project access.")
        if not (member.restricted or member.has_grants or member.has_denials):
            return ValidationError("This member already has full access.")
        if member.unmanaged_grant or member.unmanaged_denial:
            return PermissionDenied("Only a member who manages every project with an override can reset this access.")
        return self._grant_removal_error(member)

    @staticmethod
    def _owner_error(member):
        if member.role_id != Roles.Owner:
            return None
        if not member.owner_authority:
            return PermissionDenied("Only an owner can manage an organization owner.")
        if not member.other_owner:
            return ValidationError("The organization must keep at least one owner.")
        return None

    @staticmethod
    def _grant_removal_error(member):
        if member.protected_grant:
            return PermissionDenied("Only a project owner can remove an explicit Owner grant.")
        return None
