"""
Single source of truth for AIST endpoint authorization.

Everything an endpoint is allowed to do is expressed here as data, not scattered
`Permissions.*` literals across `aist/api/*.py`:

- ``Action`` - the named capability ladder (read tiers + the write ladder T1-T3).
- ``ACTION_PERMISSIONS`` — the ONE place mapping each action to a DefectDojo
  ``Permissions`` value. Changing which role a capability needs = editing one row.
- ``RESOURCE_GETTERS`` — resource model → its org-scoped ``aist.queries`` getter,
  so object resolution always knows its tenant-scoping query.
- ``ResourcePolicy`` — an endpoint's declared contract: which resource, which
  action applies to reads vs writes, and its ``Audience`` (tenant members or
  platform administrators only). ``AISTAPIView`` resolves objects through it.
- ``PLATFORM_ADMINISTERED_ROWS`` — rows of a tenant resource that tenants may read
  but only a platform administrator may change.
- ``PUBLIC`` / ``INTERNAL_SERVICE`` / ``PLATFORM_ADMIN`` — the only sanctioned
  escape hatches for endpoints that are not org-owned-resource CRUD (login,
  callbacks, static refs, administrator-only helpers).

This module holds NO request/response logic — it is pure policy data + resolution
helpers, imported by ``aist.authz.base.AISTAPIView``.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from dojo.authorization.roles_permissions import Permissions
from dojo.models import Engagement, Finding, Product, Test

from aist import queries
from aist.authz.permissions import is_administrator
from aist.models import (
    AISTLaunchConfigAction,
    AISTPipeline,
    AISTProject,
    AISTProjectLaunchConfig,
    AISTProjectVersion,
    DastProjectBinding,
    DastTargetOnboarding,
    DastTargetOnboardingCommand,
    LaunchSchedule,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    PipelineLaunchRequest,
    WorkItemProvider,
)
from aist.models.access import TokenAuthority

if TYPE_CHECKING:
    from django.db.models import Model, QuerySet

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class ActionTier(Enum):

    """Whether an action reads or writes; only a platform administrator writes a platform-administered row."""

    READ = "read"
    WRITE = "write"


class Action(Enum):

    """The named capability ladder. Every read/write maps to exactly one here, and carries its tier."""

    def __new__(cls, value: str, tier: ActionTier = ActionTier.WRITE):
        member = object.__new__(cls)
        member._value_ = value
        member.tier = tier
        return member

    @property
    def is_read(self) -> bool:
        return self.tier is ActionTier.READ

    # Read tiers (all *_View permissions are Reader-level; resource-specific so the
    # permission passed to the getter matches the object being read).
    PRODUCT_READ = "product_read", ActionTier.READ
    FINDING_READ = "finding_read", ActionTier.READ
    TEST_READ = "test_read", ActionTier.READ
    ENGAGEMENT_READ = "engagement_read", ActionTier.READ
    ORG_READ = "org_read", ActionTier.READ
    ORG_MANAGE_READ = "org_manage_read", ActionTier.READ

    # Write ladder.
    FINDING_EDIT = "finding_edit"        # T1  Writer+
    RISK_ACCEPT = "risk_accept"          # T1  Writer+ (own permission)
    PROJECT_OPERATE = "project_operate"  # T2  Maintainer+ (Product_Edit)
    PROJECT_CREATE = "project_create"    # T2  Maintainer+ (Product_Type_Add_Product)
    ORG_MANAGE = "org_manage"            # T3  Maintainer+ (Manage_Members)
    PROJECT_OWNER_GRANT = "project_owner_grant"
    OWNER_GRANT = "owner_grant"          # T3  Owner (Add_Owner)


class Audience(Enum):

    """Who may call an endpoint at all, before tenant scoping narrows the objects."""

    TENANT = "tenant"
    PLATFORM_ADMIN = "platform_admin"


# THE single action→permission table. One edit here changes a capability's tier
# everywhere it is used.
ACTION_PERMISSIONS: dict[Action, int] = {
    Action.PRODUCT_READ: Permissions.Product_View,
    Action.FINDING_READ: Permissions.Finding_View,
    Action.TEST_READ: Permissions.Test_View,
    Action.ENGAGEMENT_READ: Permissions.Engagement_View,
    Action.ORG_READ: Permissions.Product_Type_View,
    Action.ORG_MANAGE_READ: Permissions.Product_Type_Manage_Members,
    Action.FINDING_EDIT: Permissions.Finding_Edit,
    Action.RISK_ACCEPT: Permissions.Risk_Acceptance,
    Action.PROJECT_OPERATE: Permissions.Product_Edit,
    Action.PROJECT_CREATE: Permissions.Product_Type_Add_Product,
    Action.ORG_MANAGE: Permissions.Product_Type_Manage_Members,
    Action.PROJECT_OWNER_GRANT: Permissions.Product_Member_Add_Owner,
    Action.OWNER_GRANT: Permissions.Product_Type_Member_Add_Owner,
}


def queryset_for_action(*, resource: type[Model], action: Action, user) -> QuerySet:
    """Return one tenant-scoped resource queryset through the central action map."""
    try:
        getter = RESOURCE_GETTERS[resource]
    except KeyError as exc:
        msg = f"No org-scoped getter registered for {resource.__name__}"
        raise KeyError(msg) from exc
    queryset = getter(ACTION_PERMISSIONS[action], user=user)
    administered = PLATFORM_ADMINISTERED_ROWS.get(resource)
    if administered is not None and not action.is_read and not is_administrator(user):
        queryset = queryset.exclude(administered)
    return queryset


def manageable_integration_types(user) -> frozenset[str]:
    """Integration types the actor may create, change or remove where it manages integrations."""
    every_type = frozenset(OrgIntegrationType.values)
    if is_administrator(user):
        return every_type
    return every_type - OrgIntegrationType.platform_administered()


def require_manageable_integration_type(user, integration_type: str) -> None:
    """Refuse creating an integration of a type only a platform administrator manages."""
    if integration_type not in manageable_integration_types(user):
        msg = "Only a platform administrator can manage this integration type."
        raise PermissionDenied(msg)


def overridable_integration_types(user) -> frozenset[str]:
    """Integration types the actor may override on a project it may configure."""
    return manageable_integration_types(user) & OrgIntegrationType.project_overridable()


def require_overridable_integration_type(user, integration_type: str) -> None:
    """Refuse a project override of ``integration_type`` that the actor may not set."""
    if integration_type not in overridable_integration_types(user):
        msg = "Only a platform administrator can override this integration type."
        raise PermissionDenied(msg)


def write_token_organizations(user):
    """Token issuance uses the same product permission as a finding edit."""
    return queries.get_organizations_with_product_access(ACTION_PERMISSIONS[Action.FINDING_EDIT], user)


class ResourceActions:

    """Batch the server's scoped write decisions for display, without interpreting roles."""

    def __init__(self, user, resource, actions, **additional_scopes):
        self.scopes = {}
        if not TokenAuthority.permits_mutations(user):
            return
        scopes = {
            action.value: queryset_for_action(resource=resource, action=action, user=user)
            for action in actions
        }
        scopes.update(additional_scopes)
        self.scopes = {name: set(scope.values_list("pk", flat=True)) for name, scope in scopes.items()}

    @classmethod
    def projects(cls, user):
        return cls(user, AISTProject, (Action.FINDING_EDIT, Action.PROJECT_OPERATE, Action.RISK_ACCEPT))

    @classmethod
    def organizations(cls, user):
        return cls(user, Organization, (Action.ORG_MANAGE, Action.OWNER_GRANT), create_write_token=write_token_organizations(user))

    @classmethod
    def org_integrations(cls, user):
        return cls(user, OrgIntegration, (Action.ORG_MANAGE,))

    def for_resource(self, resource_id):
        return [name for name, ids in self.scopes.items() if resource_id in ids]

    def navigation(self):
        return [Action.ORG_MANAGE.value] if self.scopes.get(Action.ORG_MANAGE.value) else []


# Resource model → the org-scoped queryset getter that enforces tenant isolation.
# Object resolution NEVER bypasses these (see AISTAPIView.resolve).
RESOURCE_GETTERS: dict[type[Model], object] = {
    Product: queries.get_authorized_aist_products,
    AISTProject: queries.get_authorized_aist_projects,
    AISTProjectVersion: queries.get_authorized_aist_project_versions,
    DastProjectBinding: queries.get_authorized_dast_project_bindings,
    DastTargetOnboarding: queries.get_authorized_dast_target_onboarding,
    DastTargetOnboardingCommand: queries.get_authorized_dast_onboarding_commands,
    AISTPipeline: queries.get_authorized_aist_pipelines,
    AISTProjectLaunchConfig: queries.get_authorized_aist_launch_configs,
    AISTLaunchConfigAction: queries.get_authorized_aist_launch_config_actions,
    LaunchSchedule: queries.get_authorized_aist_launch_schedules,
    PipelineLaunchRequest: queries.get_authorized_aist_launch_requests,
    Finding: queries.get_authorized_findings,
    Test: queries.get_authorized_tests,
    Engagement: queries.get_authorized_engagements,
    Organization: queries.get_authorized_aist_organizations,
    OrgIntegration: queries.get_authorized_org_integrations,
    WorkItemProvider: queries.get_authorized_work_item_providers,
}

# Rows tenants may read but only a platform administrator may change: every write
# action's queryset excludes them for anyone else, so resolve() answers 404.
PLATFORM_ADMINISTERED_ROWS: dict[type[Model], Q] = {
    OrgIntegration: Q(integration_type__in=OrgIntegrationType.platform_administered()),
}


@dataclass(frozen=True, slots=True)
class ResourcePolicy:

    """
    An endpoint's authorization contract.

    ``read``/``write`` are ``Action`` values; ``permission_for`` picks read for safe
    HTTP methods and write for mutating ones, then maps through ``ACTION_PERMISSIONS``.
    ``getter`` is resolved from ``RESOURCE_GETTERS[resource]``. ``audience`` decides
    who may call the endpoint at all: ``PLATFORM_ADMIN`` endpoints refuse everyone
    but platform administrators and are mounted only under ``/aist-admin/``.
    """

    resource: type[Model]
    read: Action
    write: Action
    audience: Audience = Audience.TENANT

    def __post_init__(self) -> None:
        if self.resource not in RESOURCE_GETTERS:
            msg = f"No org-scoped getter registered for {self.resource.__name__}"
            raise KeyError(msg)
        for action in (self.read, self.write):
            if action not in ACTION_PERMISSIONS:
                msg = f"Action {action} is not in ACTION_PERMISSIONS"
                raise KeyError(msg)

    @property
    def getter(self):
        return RESOURCE_GETTERS[self.resource]

    def action_for(self, method: str) -> Action:
        return self.read if (method or "").upper() in _SAFE_METHODS else self.write

    def permission_for(self, method: str) -> int:
        return ACTION_PERMISSIONS[self.action_for(method)]

    def queryset_for(self, method: str, user) -> QuerySet:
        return queryset_for_action(resource=self.resource, action=self.action_for(method), user=user)


class _AuthzMarker:

    """A sanctioned non-resource authorization mode (see ``PUBLIC``/``INTERNAL_SERVICE``)."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"<authz {self.name}>"


# The ONLY escape hatches. Anything else must be a ResourcePolicy.
PUBLIC = _AuthzMarker("PUBLIC")                       # unauthenticated or self-scoped, no org resource
INTERNAL_SERVICE = _AuthzMarker("INTERNAL_SERVICE")   # superuser service principal only
PLATFORM_ADMIN = _AuthzMarker("PLATFORM_ADMIN")       # platform administrators only, no org resource


def is_valid_authz(authz: object) -> bool:
    """True iff ``authz`` is a recognised declaration (policy or sanctioned marker)."""
    return isinstance(authz, ResourcePolicy) or authz in {PUBLIC, INTERNAL_SERVICE, PLATFORM_ADMIN}


def is_platform_admin_authz(authz: object) -> bool:
    """True iff the declaration admits platform administrators only."""
    return authz is PLATFORM_ADMIN or (
        isinstance(authz, ResourcePolicy) and authz.audience is Audience.PLATFORM_ADMIN
    )
