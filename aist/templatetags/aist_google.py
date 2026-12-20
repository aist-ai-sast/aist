from dataclasses import asdict, dataclass
from typing import Any

from django import template
from django.urls import reverse
from dojo.models import Product_Type_Member

from aist.authz.policy import Action, queryset_for_action
from aist.members.invitations import active_invitations
from aist.models import Organization
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy, GoogleRequestStatus
from aist.sso.config import google_enabled
from aist.sso.decisions import EditorMode
from aist.views.client_portal import build_routes

register = template.Library()
register.simple_tag(google_enabled)


@register.filter
def permission_columns(field):
    return (field.view_codename, field.add_codename, field.change_codename, field.delete_codename)


@dataclass(frozen=True, slots=True)
class AccessTarget:
    id: int
    email: str
    username: str
    isActive: bool
    isSuperuser: bool
    organizationId: int | None


@dataclass(frozen=True, slots=True)
class EditorData:
    mode: EditorMode
    routes: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProfileEditor(EditorData):
    target: AccessTarget


@dataclass(frozen=True, slots=True)
class ReviewEditor(EditorData):
    existing: bool
    organizationId: int | None


@dataclass(frozen=True, slots=True)
class InvitationEditor(EditorData):
    listUrl: str
    inviteUrl: str
    directoryUrl: str


@register.inclusion_tag("aist/sso/user_editor.html", takes_context=True)
def aist_user_access_editor(context, user=None, mode=EditorMode.ACCESS):
    actor = context["request"].user
    if not actor.is_active or not actor.is_superuser:
        return {}
    mode = EditorMode(mode)
    routes = build_routes()
    if mode == EditorMode.REVIEW:
        bootstrap = ReviewEditor(mode, routes, bool(context["existing"]), context["application"].organization_id)
    elif mode == EditorMode.ACCESS:
        organization = queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=actor).filter(
            product_type_id__in=Product_Type_Member.objects.filter(user=user).values("product_type_id"),
        ).first()
        target = AccessTarget(user.pk, user.email, user.username, user.is_active, user.is_superuser, organization.pk if organization else None)
        bootstrap = ProfileEditor(mode, routes, target)
    else:
        bootstrap = InvitationEditor(mode, routes, reverse("admin_invitation_data"), reverse("admin_invite_platform"), reverse("users"))
    return {"access_bootstrap": asdict(bootstrap)}


@register.inclusion_tag("aist/sso/tabs.html", takes_context=True)
def google_access_tabs(context):
    request = context["request"]
    count = GoogleAccessRequest.objects.filter(status=GoogleRequestStatus.PENDING).count() if request.user.is_superuser else 0
    pending = active_invitations().count() if request.user.is_superuser else 0
    return {"request": request, "pending_count": count, "invitation_count": pending}


@register.inclusion_tag("aist/sso/user_access.html", takes_context=True)
def google_user_access(context, user):
    request = context["request"]
    if not request.user.is_superuser:
        return {}
    return {"target_user": user, "policy": GoogleAccountPolicy.objects.select_related("organization").filter(user=user).first(),
            "identity": user.socialaccount_set.filter(provider="google").first()}
