from datetime import timedelta

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from dojo.models import UserContactInfo

from aist.authz.members import managed_organizations
from aist.authz.permissions import require_administrator
from aist.members.accounts import account_for, allocate_account, end_credentials, lock_address
from aist.members.invitations import accept, active_invitations
from aist.members.service import OrganizationMembershipService
from aist.models import Organization
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy, GoogleRequestStatus
from aist.models.organizations import GoogleLoginMode
from aist.sso.config import GoogleRoute, discover_google_client, google_client_id, instance_google_enabled
from aist.sso.decisions import GoogleAccessMode, GoogleApproval
from aist.sso.identity import GoogleIdentity
from aist.sso.notifications import notify_approval, notify_request

User = get_user_model()


def _request_fields(identity):
    return {
        "email": identity.email,
        "hosted_domain": identity.hosted_domain,
        "first_name": identity.first_name,
        "last_name": identity.last_name,
    }


def _request_organization(identity, organization_id):
    if organization_id is None:
        return None
    organization = Organization.objects.filter(pk=organization_id, google_accept_requests=True).first()
    if not identity.allowed_by(organization):
        msg = "This Google account cannot request access. Contact your administrator."
        raise PermissionDenied(msg)
    return organization


@transaction.atomic
def submit_request(identity: GoogleIdentity, organization_id: int | None):
    lock_address(identity.email)
    if active_invitations(identity.email).exists():
        msg = "Open your invitation email to continue."
        raise PermissionDenied(msg)
    organization = _request_organization(identity, organization_id)
    identity_fields = {**_request_fields(identity), "organization": organization}
    application, created = GoogleAccessRequest.objects.select_for_update().get_or_create(uid=identity.uid, defaults=identity_fields)
    reopened = application.status == GoogleRequestStatus.APPROVED and application.user_id is None
    if reopened:
        # Deleting a user preserves the decision for audit, but its approval must
        # not authorize a replacement account. History retains the old decision.
        for field, value in identity_fields.items():
            setattr(application, field, value)
        application.status = GoogleRequestStatus.PENDING
        application.decided_by = None
        application.decided_at = None
        application.save(update_fields=[*identity_fields, "status", "decided_by", "decided_at"])
    if created or reopened:
        def send_notification():
            notify_request(application)

        transaction.on_commit(send_notification, robust=True)
    return application


@transaction.atomic
def prepare_account(user, *, actor, organization):
    require_administrator(actor)
    if user.pk == actor.pk:
        msg = "Ask another administrator to prepare your Google connection so your current access remains recoverable."
        raise ValueError(msg)
    if user.is_superuser:
        organization = None
    elif organization:
        organization = managed_organizations(actor).select_for_update(no_key=True).get(pk=organization.pk)
    user = User.objects.select_for_update().get(pk=user.pk)
    enabled = instance_google_enabled() if user.is_superuser else organization and organization.google_login_mode != GoogleLoginMode.DISABLED
    if not user.is_active or not user.email or not enabled:
        msg = "An active user with an email and an enabled organization policy is required."
        raise ValueError(msg)
    if SocialAccount.objects.filter(user=user, provider="google").exists():
        msg = "This account already has a Google identity."
        raise ValueError(msg)
    policy, _ = GoogleAccountPolicy.objects.update_or_create(
        user=user, defaults={"organization": organization, "link_email": user.email.lower(),
                            "link_expires_at": timezone.now() + timedelta(seconds=settings.AIST_GOOGLE_LINK_TTL), "prepared_by": actor},
    )
    return policy


@transaction.atomic
def prepare_requested_superuser(request_id, *, actor):
    """
    Accept a superuser's request by preparing the account, which belongs to no organization.

    Google confirms the address again at the next sign-in, and that sign-in approves the request.
    """
    require_administrator(actor)
    application = _request_under_review(request_id)
    user = account_for(application.email)
    if user is None or not user.is_superuser:
        msg = "This account is no longer a superuser. Reload the request."
        raise ValueError(msg)
    if not GoogleIdentity(application.uid, application.email, application.hosted_domain).authoritative_email:
        msg = "A superuser signs in only with a Gmail or managed Google Workspace account."
        raise ValueError(msg)
    prepare_account(user, actor=actor, organization=None)
    return user


def _disable_password_sign_in(user):
    user.set_unusable_password()
    user.save(update_fields=["password"])
    UserContactInfo.objects.filter(user=user).update(force_password_reset=False)
    end_credentials(user)


def _pending_request(request_id):
    application = GoogleAccessRequest.objects.select_for_update().get(pk=request_id)
    if application.status != GoogleRequestStatus.PENDING:
        msg = "This request is already decided."
        raise ValueError(msg)
    return application


def _request_under_review(request_id):
    email = lock_address(GoogleAccessRequest.objects.get(pk=request_id).email)
    application = _pending_request(request_id)
    if application.email.lower() != email or active_invitations(email).exists():
        msg = "An invitation is pending or the request changed. Resolve the invitation before approval."
        raise ValueError(msg)
    return application


@transaction.atomic
def reject_request(request_id, *, actor):
    require_administrator(actor)
    application = _pending_request(request_id)
    _decide(application, actor, GoogleRequestStatus.REJECTED)


def _decide(application, actor, status):
    application.status = status
    application.decided_by = actor
    application.decided_at = timezone.now()
    application.save()


@transaction.atomic
def approve_request(request_id, *, actor, approval: GoogleApproval):
    require_administrator(actor)
    application = _request_under_review(request_id)
    organization = managed_organizations(actor).select_for_update(no_key=True).get(pk=approval.organization.pk)
    identity = GoogleIdentity(application.uid, application.email, application.hosted_domain)
    identity.require_allowed(organization)
    google_client_id(organization)
    service = OrganizationMembershipService(organization, actor)
    user = _approval_account(application, application.email.lower(), approval)
    _assign_approved_access(service, user, approval)
    _disable_password_sign_in(user)
    SocialAccount.objects.create(user=user, provider="google", uid=application.uid)
    GoogleAccountPolicy.objects.update_or_create(user=user, defaults={"organization": organization, "link_email": application.email,
                                                                    "prepared_by": actor, "link_expires_at": None})
    application.user = user
    application.organization = organization
    _decide(application, actor, GoogleRequestStatus.APPROVED)

    def send_notification():
        notify_approval(user)

    transaction.on_commit(send_notification, robust=True)
    return user


def _approval_account(application, email, approval):
    user = account_for(email)
    if user is None:
        if approval.access == GoogleAccessMode.KEEP:
            msg = "Select an access level for the new account."
            raise ValueError(msg)
        return allocate_account(application)
    if user.is_superuser:
        msg = "This account is a superuser. Reload the request to accept it without an organization."
        raise ValueError(msg)
    if not approval.link_existing:
        msg = "Explicit approval to link the existing account is required."
        raise ValueError(msg)
    if not user.is_active:
        msg = "The existing account is disabled. It cannot be linked or reactivated by this request."
        raise ValueError(msg)
    if SocialAccount.objects.filter(user=user, provider="google").exists():
        msg = "The existing account already has a Google identity."
        raise ValueError(msg)
    return user


def _assign_approved_access(service, user, approval):
    if approval.access == GoogleAccessMode.KEEP:
        return
    if approval.access == GoogleAccessMode.FULL:
        service.assign_member(user, role_id=approval.role_id)
    elif approval.access == GoogleAccessMode.RESTRICTED:
        service.assign_member(user, project_grants=approval.project_grants)
    else:
        msg = "Select an access level."
        raise ValueError(msg)


@transaction.atomic
def connect_prepared_account(request, sociallogin, identity: GoogleIdentity, route: GoogleRoute) -> bool:
    if not identity.authoritative_email:
        return False
    lock_address(identity.email)
    policy = GoogleAccountPolicy.objects.filter(link_email__iexact=identity.email, user__email__iexact=identity.email).first()
    if policy is None:
        return False
    application, _ = GoogleAccessRequest.objects.select_for_update().get_or_create(uid=identity.uid, defaults=_request_fields(identity))
    if application.status == GoogleRequestStatus.REJECTED:
        msg = "This access request was declined. Contact your administrator."
        raise PermissionDenied(msg)
    organization = Organization.objects.select_for_update(no_key=True).filter(pk=policy.organization_id).first()
    user = User.objects.select_for_update().get(pk=policy.user_id)
    policy = GoogleAccountPolicy.objects.select_for_update().filter(pk=policy.pk, organization=organization).first()
    if policy is None:
        msg = "The Google connection changed. Restart Google sign-in."
        raise PermissionDenied(msg)
    existing = SocialAccount.objects.filter(user=user, provider="google").first()
    if existing is not None:
        if existing.uid != identity.uid:
            msg = "This account is linked to a different Google identity."
            raise PermissionDenied(msg)
        sociallogin.account = existing
        sociallogin.user = user
        return True
    _require_valid_preparation(user, policy, identity, route, organization)
    sociallogin.connect(request, user)
    _disable_password_sign_in(user)
    policy.link_expires_at = None
    policy.save(update_fields=["link_expires_at"])
    application.user = user
    application.organization = organization
    application.email = identity.email
    application.hosted_domain = identity.hosted_domain
    _decide(application, policy.prepared_by, GoogleRequestStatus.APPROVED)
    return True


def _require_valid_preparation(user, policy, identity, route, organization):
    matches_preparation = user.email.lower() == policy.link_email.lower() == identity.email
    if not user.is_active or not matches_preparation:
        msg = "This account is unavailable for Google sign-in."
        raise PermissionDenied(msg)
    if policy.link_expires_at is None or policy.link_expires_at <= timezone.now():
        msg = "The Google connection approval has expired. Contact your administrator."
        raise PermissionDenied(msg)
    if discover_google_client(user.email).integration != route.integration:
        msg = "Sign-in configuration changed. Restart Google sign-in."
        raise PermissionDenied(msg)
    if not user.is_superuser:
        identity.require_allowed(organization)


def accept_google_invitation(request, sociallogin, identity, route):
    if sociallogin.is_existing or request.user.is_authenticated or identity.email != route.email:
        msg = "Sign out and open the invitation with the invited Google account."
        raise PermissionDenied(msg)
    email_ownership_verified = route.from_link or identity.authoritative_email
    if not email_ownership_verified:
        msg = "Open your invitation email to verify this address. No access request was created."
        raise PermissionDenied(msg)

    def connect(user, invite):
        expected = discover_google_client(identity.email, invitation=invite)
        if route.integration != expected.integration or route.organization != invite.organization_id:
            msg = "The sign-in policy changed. Open the invitation again."
            raise PermissionDenied(msg)
        if invite.organization:
            identity.require_allowed(invite.organization)
        _fulfill_invited_request(identity, invite, user)
        sociallogin.connect(request, user)
        GoogleAccountPolicy.objects.create(user=user, organization=invite.organization,
                                           link_email=identity.email, prepared_by=invite.invited_by)

    accept(email=identity.email, invitation_id=route.invitation, revision=route.revision, establish_identity=connect)


def _fulfill_invited_request(identity, invite, user):
    application = GoogleAccessRequest.objects.select_for_update().filter(uid=identity.uid).first()
    if application is None:
        return
    same_email = application.email.lower() == identity.email
    compatible_organization = application.organization_id in {None, invite.organization_id}
    if application.status != GoogleRequestStatus.PENDING or not same_email or not compatible_organization:
        msg = "An existing access decision needs administrator review."
        raise PermissionDenied(msg)
    application.user = user
    application.organization = invite.organization
    _decide(application, invite.invited_by, GoogleRequestStatus.APPROVED)
