"""Shared project, membership and source-version fixtures."""

from dojo.authorization.roles_permissions import Roles
from dojo.models import Dojo_Group, Dojo_Group_Member, Product, Product_Type_Group

from aist.models import AISTProject, AISTProjectVersion, VersionType


def create_project(*, name, product_type, sla) -> AISTProject:
    product = Product.objects.create(name=name, description="d", prod_type=product_type, sla_configuration=sla)
    return AISTProject.objects.create(product=product, supported_languages=[], compilable=False, profile={})


def create_project_version(*, project, name, version_type=VersionType.GIT_BRANCH, **extra) -> AISTProjectVersion:
    return AISTProjectVersion.objects.create(project=project, version=name, version_type=version_type, **extra)


def as_legacy_version_without_script(version: AISTProjectVersion) -> AISTProjectVersion:
    """``version`` as one stored before new versions were given a script: its ``script`` is empty."""
    AISTProjectVersion.objects.filter(pk=version.pk).update(script=None)
    version.refresh_from_db()
    return version


def grant_group_membership(*, user, product_type, role):
    group = Dojo_Group.objects.create(name=f"group-{user.pk}-{product_type.pk}")
    Dojo_Group_Member.objects.create(group=group, user=user, role_id=Roles.Reader)
    Product_Type_Group.objects.create(product_type=product_type, group=group, role=role)
