from __future__ import annotations

from dataclasses import dataclass

from crum import get_current_user
from django.core.exceptions import PermissionDenied
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, Greatest
from dojo.authorization.roles_permissions import Permissions, Roles
from dojo.models import (
    Engagement,
    Finding,
    Product,
    Product_Member,
    Product_Type_Group,
    Product_Type_Member,
    Test,
)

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
    OrgMemberAccessScope,
    PipelineLaunchRequest,
    ProjectAccessDenial,
    WorkItemProvider,
)
from aist.models.access import TokenAuthority
from aist.roles import ROLE_RANK, roles_for_permission


def _resolve_user(user):
    """Resolve the acting user, or None when there is nobody to authorize."""
    resolved = user or get_current_user()
    if resolved is None or not getattr(resolved, "is_authenticated", False):
        return None
    return resolved


def _token_organization_id(user) -> int | None:
    authority = TokenAuthority.for_user(user)
    return authority.organization_id if authority else None


ROLE_BY_RANK = {rank: role for role, rank in ROLE_RANK.items()}


def _permitted_ranks(permission):
    return [ROLE_RANK[role] for role in roles_for_permission(permission)]


def _highest_rank(rows):
    weights = (When(role_id=role, then=Value(rank)) for role, rank in ROLE_RANK.items())
    ranked = rows.annotate(access_rank=Case(*weights, output_field=IntegerField())).order_by("-access_rank")
    return Subquery(ranked.values("access_rank")[:1])


def organization_roles(queryset, user, type_field):
    """Keep the direct ceiling separate from the role inherited through groups."""
    direct = Product_Type_Member.objects.filter(user=user, product_type_id=OuterRef(type_field))
    groups = Product_Type_Group.objects.filter(group__users=user, product_type_id=OuterRef(type_field))
    return queryset.alias(
        direct_rank=_highest_rank(direct), group_rank=_highest_rank(groups),
    ).alias(inherited_rank=Greatest(Coalesce("direct_rank", -1), Coalesce("group_rank", -1)))


class ProductAccess:

    """Resolve membership and overrides in the same SQL snapshot as the requested data."""

    def __init__(self, user):
        restrictions = OrgMemberAccessScope.objects.filter(
            user=user, restricted=True, organization__product_type_id=OuterRef("prod_type_id"),
        )
        denied = ProjectAccessDenial.objects.filter(user=user, project__product_id=OuterRef("pk"))
        overrides = Product_Member.objects.filter(user=user, product_id=OuterRef("pk"))
        memberships = organization_roles(Product.objects.all(), user, "prod_type_id")
        self.scope = memberships.alias(override_rank=_highest_rank(overrides)).alias(
            effective_rank=Case(
                When(Q(inherited_rank__lt=0) | Exists(denied), then=Value(None)),
                When(Exists(restrictions), then=F("override_rank")),
                When(override_rank__lte=F("direct_rank"), then=F("override_rank")),
                default=F("inherited_rank"), output_field=IntegerField(),
            ),
        )

    def products(self, permission):
        return self.scope.filter(effective_rank__in=_permitted_ranks(permission))

    def project_roles(self, projects):
        products = self.scope.filter(pk__in=[project.product_id for project in projects])
        rows = products.annotate(current_rank=F("effective_rank"), assigned_rank=F("override_rank"))
        return {
            pk: (ROLE_BY_RANK.get(current), ROLE_BY_RANK.get(assigned))
            for pk, current, assigned in rows.values_list("pk", "current_rank", "assigned_rank")
        }


def get_authorized_aist_products(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return Product.objects.none()
    products = Product.objects.all() if user.is_superuser else ProductAccess(user).products(permission)
    token_organization_id = _token_organization_id(user)
    if token_organization_id is not None:
        products = products.filter(prod_type__aist_organization__id=token_organization_id)
    return products


def require_product_permission(product, permission, user=None) -> None:
    """Raise ``PermissionDenied`` unless the scoped queryset grants the user this product."""
    if not get_authorized_aist_products(permission, user=user).filter(pk=product.pk).exists():
        raise PermissionDenied


def require_organization_permission(product_type, permission, user=None) -> None:
    """Same check for an organization, identified by the product type it is bound to."""
    authorized = get_authorized_aist_organizations(permission, user=user)
    if not authorized.filter(product_type=product_type).exists():
        raise PermissionDenied


def get_authorized_findings(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return Finding.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return Finding.objects.filter(test__engagement__product__in=products).order_by("id")


def get_authorized_tests(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return Test.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return Test.objects.filter(engagement__product__in=products)


def get_authorized_engagements(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return Engagement.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return Engagement.objects.filter(product__in=products)


def get_authorized_aist_projects(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return AISTProject.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return AISTProject.objects.filter(product__in=products)


def get_authorized_aist_project_versions(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return AISTProjectVersion.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return AISTProjectVersion.objects.filter(project__product__in=products)


def get_authorized_aist_pipelines(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return AISTPipeline.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return AISTPipeline.objects.filter(project__product__in=products)


def get_authorized_aist_launch_configs(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return AISTProjectLaunchConfig.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return AISTProjectLaunchConfig.objects.filter(project__product__in=products)


def get_authorized_aist_launch_config_actions(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return AISTLaunchConfigAction.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return AISTLaunchConfigAction.objects.filter(launch_config__project__product__in=products)


def get_authorized_aist_launch_schedules(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return LaunchSchedule.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return LaunchSchedule.objects.filter(launch_config__project__product__in=products)


def get_authorized_aist_launch_requests(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return PipelineLaunchRequest.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return PipelineLaunchRequest.objects.filter(project__product__in=products)


def get_authorized_dast_project_bindings(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return DastProjectBinding.objects.none()
    products = get_authorized_aist_products(permission, user=user)
    return DastProjectBinding.objects.filter(project__product__in=products)


def get_authorized_dast_target_onboarding(permission, user=None):
    projects = get_authorized_aist_projects(permission, user=user)
    return DastTargetOnboarding.objects.filter(project__in=projects)


def get_authorized_dast_onboarding_commands(permission, user=None):
    tasks = get_authorized_dast_target_onboarding(permission, user=user)
    return DastTargetOnboardingCommand.objects.filter(task__in=tasks)


def get_authorized_aist_organizations(permission, user=None):
    user = _resolve_user(user)
    if user is None:
        return Organization.objects.none()
    organizations = _organization_scope(user)
    if user.is_superuser:
        return organizations
    memberships = organization_roles(organizations, user, "product_type_id")
    return memberships.filter(inherited_rank__in=_permitted_ranks(permission))


def _organization_scope(user):
    organizations = Organization.objects.all()
    organization_id = _token_organization_id(user)
    if organization_id is not None:
        organizations = organizations.filter(pk=organization_id)
    return organizations


def get_organizations_with_product_access(permission, user):
    """A platform superuser may also work with empty organizations in scope."""
    user = _resolve_user(user)
    if user is None:
        return Organization.objects.none()
    organizations = _organization_scope(user)
    if user.is_superuser:
        return organizations
    products = get_authorized_aist_products(permission, user=user)
    return organizations.filter(product_type_id__in=products.values("prod_type_id"))


def get_visible_aist_organizations(user=None):
    """Navigation and membership listings require a visible product for non-superusers."""
    return get_organizations_with_product_access(Permissions.Product_View, user)


@dataclass(slots=True)
class OrganizationMembership:
    organization_id: int
    organization_name: str
    role_id: int | None
    role_name: str


def organization_memberships(user) -> list[OrganizationMembership]:
    visible = get_visible_aist_organizations(user=user).order_by("name").only("id", "name", "product_type_id")
    if user.is_superuser:
        return [OrganizationMembership(org.id, org.name, None, "Superuser") for org in visible]
    roles = organization_roles(visible, user, "product_type_id").annotate(current_rank=F("inherited_rank"))
    return [
        OrganizationMembership(org.id, org.name, role_id, Roles(role_id).name)
        for org in roles
        if (role_id := ROLE_BY_RANK.get(org.current_rank)) is not None
    ]


def get_authorized_work_item_providers(permission, user=None):
    """Return WorkItemProviders whose organization the user can access."""
    user = _resolve_user(user)
    if user is None:
        return WorkItemProvider.objects.none()
    orgs = get_authorized_aist_organizations(permission, user=user)
    return WorkItemProvider.objects.filter(organization__in=orgs)


def get_authorized_org_integrations(permission, user=None):
    """Return OrgIntegrations whose organization the user can access."""
    user = _resolve_user(user)
    if user is None:
        return OrgIntegration.objects.none()
    orgs = get_authorized_aist_organizations(permission, user=user)
    return OrgIntegration.objects.filter(organization__in=orgs)
