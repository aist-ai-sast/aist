from django import template
from dojo.models import Product_Type_Member

from aist.authz.policy import Action, queryset_for_action
from aist.members.service import OrganizationMembershipService
from aist.models import Organization
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy, GoogleRequestStatus
from aist.sso.config import google_enabled
from aist.views.client_portal import _build_routes

register = template.Library()
register.simple_tag(google_enabled)


@register.inclusion_tag("aist/sso/user_editor.html", takes_context=True)
def aist_user_access_editor(context, user):
    actor = context["request"].user
    if not actor.is_active or not actor.is_superuser:
        return {}
    organization = queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=actor).filter(
        product_type_id__in=Product_Type_Member.objects.filter(user=user).values("product_type_id"),
    ).first()
    return {"access_bootstrap": {"routes": _build_routes(), "target": {
        "id": user.pk, "username": user.username, "email": user.email,
        "isActive": user.is_active, "isSuperuser": user.is_superuser,
        "organizationId": organization.pk if organization else None,
    }}}


@register.inclusion_tag("aist/sso/tabs.html", takes_context=True)
def google_access_tabs(context):
    request = context["request"]
    count = GoogleAccessRequest.objects.filter(status=GoogleRequestStatus.PENDING).count() if request.user.is_superuser else 0
    return {"request": request, "pending_count": count}


@register.inclusion_tag("aist/sso/user_access.html", takes_context=True)
def google_user_access(context, user):
    request = context["request"]
    if not request.user.is_superuser:
        return {}
    organizations = queryset_for_action(resource=Organization, action=Action.ORG_MANAGE_READ, user=request.user).filter(
        product_type_id__in=Product_Type_Member.objects.filter(user=user).values("product_type_id"),
    )
    memberships = []
    for organization in organizations:
        members = OrganizationMembershipService(organization, request.user).list_members()
        memberships.extend({"organization": organization, "member": member} for member in members if member.user_id == user.pk)
    return {"target_user": user, "memberships": memberships,
            "policy": GoogleAccountPolicy.objects.select_related("organization").filter(user=user).first(),
            "identity": user.socialaccount_set.filter(provider="google").first()}
