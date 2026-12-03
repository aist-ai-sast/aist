from datetime import timedelta

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from dojo.models import UserContactInfo
from single_session.signals import remove_all_sessions

from aist.members.service import OrganizationMembershipService, ProjectAccessGrant
from aist.models import Organization
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy, GoogleRequestStatus
from aist.models.organizations import GoogleLoginMode
from aist.sso.decisions import GoogleAccessMode, GoogleApproval
from aist.sso.identity import GoogleIdentity
from aist.sso.notifications import notify_approval, notify_request

User = get_user_model()


def require_administrator(actor):
    if not actor.is_authenticated or not actor.is_active or not actor.is_superuser:
        msg = "Only a platform administrator can manage Google access."
        raise PermissionDenied(msg)


def request_organization(identity, organization_id=None):
    organizations = Organization.objects.filter(google_accept_requests=True).exclude(google_login_mode=GoogleLoginMode.DISABLED)
    if organization_id is not None:
        organizations = organizations.filter(pk=organization_id)
    eligible = [org for org in organizations if identity.allowed_by(org)]
    if not eligible:
        msg = "This Google account cannot request access. Contact your administrator."
        raise PermissionDenied(msg)
    return eligible[0] if len(eligible) == 1 else None


@transaction.atomic
def submit_request(identity: GoogleIdentity, organization_id=None, *, unassigned=False):
    if unassigned and (organization_id is not None or not identity.email.endswith("@gmail.com")):
        msg = "Only an unassigned personal Gmail applicant can use the instance sign-in client."
        raise PermissionDenied(msg)
    organization = None if unassigned else request_organization(identity, organization_id)
    identity_fields = {"email": identity.email, "hosted_domain": identity.hosted_domain,
                       "first_name": identity.first_name, "last_name": identity.last_name, "organization": organization}
    application, created = GoogleAccessRequest.objects.select_for_update().get_or_create(
        uid=identity.uid,
        defaults=identity_fields,
    )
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
    organization = Organization.objects.select_for_update(no_key=True).get(pk=organization.pk)
    user = User.objects.select_for_update().get(pk=user.pk)
    if not user.is_active or not user.email or organization.google_login_mode == GoogleLoginMode.DISABLED:
        msg = "An active user with an email and an enabled organization policy is required."
        raise ValueError(msg)
    if SocialAccount.objects.filter(user=user, provider="google").exists():
        msg = "This account already has a Google identity."
        raise ValueError(msg)
    policy, _ = GoogleAccountPolicy.objects.update_or_create(
        user=user, defaults={"organization": organization, "link_email": user.email.lower(),
                            "link_expires_at": timezone.now() + timedelta(seconds=settings.AIST_GOOGLE_LINK_TTL), "prepared_by": actor},
    )
    _disable_password_sign_in(user)
    return policy


def _disable_password_sign_in(user):
    user.set_unusable_password()
    user.save(update_fields=["password"])
    UserContactInfo.objects.filter(user=user).update(force_password_reset=False)
    remove_all_sessions(sender=type(user), user=user, request=None)


def _pending_request(request_id):
    application = GoogleAccessRequest.objects.select_for_update().get(pk=request_id)
    if application.status != GoogleRequestStatus.PENDING:
        msg = "This request is already decided."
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
    application = _pending_request(request_id)
    organization = Organization.objects.select_for_update(no_key=True).get(pk=approval.organization.pk)
    identity = GoogleIdentity(application.uid, application.email, application.hosted_domain)
    identity.require_allowed(organization)
    service = OrganizationMembershipService(organization, actor)
    user, created = service.provision_google_user(email=application.email, first_name=application.first_name, last_name=application.last_name)
    user = User.objects.select_for_update().get(pk=user.pk)
    if not created and not approval.link_existing:
        msg = "Explicit approval to link the existing account is required."
        raise ValueError(msg)
    if not user.is_active:
        msg = "The existing account is disabled. It cannot be linked or reactivated by this request."
        raise ValueError(msg)
    if SocialAccount.objects.filter(user=user, provider="google").exists():
        msg = "The existing account already has a Google identity."
        raise ValueError(msg)
    if approval.access == GoogleAccessMode.SUPERUSER:
        user.is_superuser = True
        user.is_staff = True
        user.save(update_fields=["is_superuser", "is_staff"])
    elif approval.access == GoogleAccessMode.FULL:
        service.assign_member(user, role_id=approval.role_id)
    elif approval.access == GoogleAccessMode.RESTRICTED:
        service.assign_member(user, project_grants=[ProjectAccessGrant(project_id=pk, role_id=approval.role_id) for pk in approval.project_ids])
    elif approval.access != GoogleAccessMode.KEEP or created:
        msg = "Select an access level for the new account."
        raise ValueError(msg)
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


@transaction.atomic
def connect_prepared_account(request, sociallogin, identity):
    if not identity.authoritative_email:
        return False
    policy = GoogleAccountPolicy.objects.filter(link_email__iexact=identity.email, user__email__iexact=identity.email).first()
    if policy is None:
        return False
    application, _ = GoogleAccessRequest.objects.get_or_create(
        uid=identity.uid, defaults={"email": identity.email, "hosted_domain": identity.hosted_domain,
                                    "first_name": identity.first_name, "last_name": identity.last_name},
    )
    application = GoogleAccessRequest.objects.select_for_update().get(pk=application.pk)
    if application.status == GoogleRequestStatus.REJECTED:
        msg = "This access request was declined. Contact your administrator."
        raise PermissionDenied(msg)
    organization = Organization.objects.select_for_update(no_key=True).get(pk=policy.organization_id)
    user = User.objects.select_for_update().get(pk=policy.user_id)
    policy = GoogleAccountPolicy.objects.select_for_update().get(pk=policy.pk)
    existing = SocialAccount.objects.filter(user=user, provider="google").first()
    if existing is not None:
        if existing.uid != identity.uid:
            msg = "This account is linked to a different Google identity."
            raise PermissionDenied(msg)
        sociallogin.account = existing
        sociallogin.user = user
        return True
    if not user.is_active or user.email.lower() != policy.link_email.lower():
        msg = "This account is unavailable for Google sign-in."
        raise PermissionDenied(msg)
    if policy.link_expires_at is None or policy.link_expires_at <= timezone.now():
        msg = "The Google connection approval has expired. Contact your administrator."
        raise PermissionDenied(msg)
    identity.require_allowed(organization)
    sociallogin.connect(request, user)
    policy.link_expires_at = None
    policy.save(update_fields=["link_expires_at"])
    application.user = user
    application.organization = organization
    application.email = identity.email
    application.hosted_domain = identity.hosted_domain
    _decide(application, policy.prepared_by, GoogleRequestStatus.APPROVED)
    return True
