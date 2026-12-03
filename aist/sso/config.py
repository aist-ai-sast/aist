from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from dojo.models import Product_Type_Member

from aist.models import Organization, OrgIntegration, OrgIntegrationType
from aist.models.google_access import GoogleAccountPolicy
from aist.models.organizations import GoogleLoginMode

ROUTE_UNAVAILABLE = "Google sign-in is not available for this address. Contact your administrator."


def instance_google_enabled():
    return bool(settings.AIST_GOOGLE_CLIENT_ID and settings.AIST_GOOGLE_CLIENT_SECRET)


def google_enabled():
    return instance_google_enabled() or OrgIntegration.objects.filter(
        integration_type=OrgIntegrationType.GOOGLE_AUTH, is_active=True,
    ).exists()


def discover_google_client(email):
    """Choose authentication credentials from an identifier, without granting access."""
    email = email.strip().lower()
    user = get_user_model().objects.filter(email__iexact=email).first()
    domain = email.rsplit("@", 1)[-1]
    route = {"email": email, "user": user.pk if user else None, "organization": None, "integration": 0, "domain": None}
    policy = GoogleAccountPolicy.objects.select_related("organization").filter(user=user).first() if user else None
    organization = policy.organization if policy else None
    if organization is None and user:
        memberships = list(Organization.objects.filter(
            product_type_id__in=Product_Type_Member.objects.filter(user=user).values("product_type_id"),
        ).exclude(google_login_mode=GoogleLoginMode.DISABLED)[:2])
        if len(memberships) == 1:
            organization = memberships[0]
    if organization is None:
        matches = [org for org in Organization.objects.exclude(google_login_mode=GoogleLoginMode.DISABLED)
                   if domain in {value.lower() for value in org.google_workspace_domains}]
        if len(matches) > 1:
            raise PermissionDenied(ROUTE_UNAVAILABLE)
        if matches:
            organization = matches[0]
            route["domain"] = domain
    if organization is not None:
        route["organization"] = organization.pk
        if organization.google_login_mode == GoogleLoginMode.DISABLED:
            raise PermissionDenied(ROUTE_UNAVAILABLE)
        integration = organization.integrations.filter(integration_type=OrgIntegrationType.GOOGLE_AUTH).first()
        if integration is not None:
            if not integration.is_active or not integration.secret or not integration.config.get("client_id"):
                raise PermissionDenied(ROUTE_UNAVAILABLE)
            route["integration"] = integration.pk
            return route
    # No silent downgrade of a configured organization client. Personal Gmail may
    # use the instance client when no organization integration exists, including
    # an approved Gmail account during initial organization setup.
    if domain != "gmail.com" or not instance_google_enabled():
        raise PermissionDenied(ROUTE_UNAVAILABLE)
    return route
