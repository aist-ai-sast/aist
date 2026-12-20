from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from dojo.models import Product_Type_Member

from aist.members.invitations import active_invitations
from aist.models import Organization, OrgIntegration, OrgIntegrationType
from aist.models.google_access import GoogleAccountPolicy
from aist.models.organizations import GoogleLoginMode
from aist.sso.identity import GoogleIdentity

ROUTE_UNAVAILABLE = "Google sign-in is not available for this address. Contact your administrator."


def instance_google_enabled():
    return bool(settings.AIST_GOOGLE_CLIENT_ID and settings.AIST_GOOGLE_CLIENT_SECRET)


def google_enabled():
    return instance_google_enabled() or OrgIntegration.objects.filter(
        integration_type=OrgIntegrationType.GOOGLE_AUTH, is_active=True,
    ).exists()


@dataclass(frozen=True, slots=True)
class GoogleRoute:
    email: str
    integration: int
    user: int | None = None
    organization: int | None = None
    domain: str | None = None
    invitation: int | None = None
    revision: int | None = None
    from_link: bool = False

    @classmethod
    def from_state(cls, state):
        try:
            return cls(**state)
        except TypeError as exc:
            raise PermissionDenied(ROUTE_UNAVAILABLE) from exc


def _account_organization(user):
    policy = GoogleAccountPolicy.objects.select_related("organization").filter(user=user).first()
    if policy:
        return policy.organization
    memberships = list(Organization.objects.filter(
        product_type_id__in=Product_Type_Member.objects.filter(user=user).values("product_type_id"),
    ).exclude(google_login_mode=GoogleLoginMode.DISABLED)[:2])
    return memberships[0] if len(memberships) == 1 else None


def google_client_id(organization):
    if organization:
        if organization.google_login_mode == GoogleLoginMode.DISABLED:
            raise PermissionDenied(ROUTE_UNAVAILABLE)
        integration = organization.integrations.filter(integration_type=OrgIntegrationType.GOOGLE_AUTH).first()
        if integration:
            if not integration.is_active or not integration.secret or not integration.config.get("client_id"):
                raise PermissionDenied(ROUTE_UNAVAILABLE)
            return integration.pk
    if not instance_google_enabled():
        raise PermissionDenied(ROUTE_UNAVAILABLE)
    return 0


def _invitation_route(invitation, *, from_link):
    org = invitation.organization
    if org and org.google_login_mode == GoogleLoginMode.EMAILS and not GoogleIdentity.email_allowed(invitation.email, org):
        raise PermissionDenied(ROUTE_UNAVAILABLE)
    return GoogleRoute(invitation.email, google_client_id(org), organization=invitation.organization_id,
                       invitation=invitation.pk, revision=invitation.revision, from_link=from_link)


def verified_invitation_route(identity):
    if not identity.authoritative_email:
        return None
    invitations = list(active_invitations(identity.email).select_related("organization")[:2])
    if len(invitations) != 1:
        return None
    invite = invitations[0]
    if invite.organization:
        identity.require_allowed(invite.organization)
    return _invitation_route(invite, from_link=False)


def discover_google_client(email, *, invitation=None):
    """Route an identifier to credentials. Only the callback can establish identity."""
    if invitation:
        return _invitation_route(invitation, from_link=True)
    email = email.strip().lower()
    user = get_user_model().objects.filter(email__iexact=email).first()
    if user and user.is_superuser:
        return GoogleRoute(email, google_client_id(None), user=user.pk)
    organization = _account_organization(user) if user else None
    expected_domain = None
    if organization is None:
        domain = email.rsplit("@", 1)[-1]
        matches = [org for org in Organization.objects.exclude(google_login_mode=GoogleLoginMode.DISABLED)
                   if domain in {value.lower() for value in org.google_workspace_domains}]
        if len(matches) > 1:
            raise PermissionDenied(ROUTE_UNAVAILABLE)
        if matches:
            organization = matches[0]
            expected_domain = domain
    return GoogleRoute(email, google_client_id(organization), user=getattr(user, "pk", None),
                       organization=getattr(organization, "pk", None), domain=expected_domain)
