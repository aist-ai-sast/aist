"""Account allocation shared by all admission paths, and ending an account's credentials."""
from allauth.account.adapter import get_adapter
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from dojo.models import Product_Member, Product_Type_Member, UserContactInfo
from rest_framework.exceptions import ValidationError
from single_session.signals import remove_all_sessions

from aist.models import AISTApiToken, OrgMemberAccessScope, ProjectAccessDenial

User = get_user_model()


def end_credentials(user, *, keep_session_key: str | None = None) -> None:
    """Revoke every personal access token of the user and end every session except ``keep_session_key``."""
    AISTApiToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
    if keep_session_key is None:
        remove_all_sessions(sender=type(user), user=user, request=None)
    else:
        Session.objects.filter(usersession__user=user).exclude(session_key=keep_session_key).delete()


def revoke_organization_tokens(user, organization) -> None:
    """Revoke the user's personal access tokens bound to ``organization``; sessions stay."""
    AISTApiToken.objects.filter(
        user=user, organization=organization, revoked_at__isnull=True,
    ).update(revoked_at=timezone.now())


def release_tenant_memberships(user) -> None:
    """A platform administrator holds no organization membership: drop the user's memberships, grants and denials."""
    Product_Member.objects.filter(user=user).delete()
    Product_Type_Member.objects.filter(user=user).delete()
    OrgMemberAccessScope.objects.filter(user=user).delete()
    ProjectAccessDenial.objects.filter(user=user).delete()


def lockout_username(request, credentials) -> str:
    """
    The key failed passwords are counted under: the account an identifier names, whichever
    identifier (username or email, any case) was typed; an identifier naming no account is
    counted under its lowercased form.
    """
    identifier = ((credentials or {}).get("username") or "").strip()
    account = (
        User.objects.filter(username=identifier).first()
        or User.objects.filter(email__iexact=identifier).order_by("pk").first()
        if identifier else None
    )
    return account.get_username() if account is not None else identifier.lower()


def lock_address(email):
    """Always acquire before request, invitation, organization and user rows."""
    normalized = email.strip().lower()
    if not normalized or not connection.in_atomic_block:
        msg = "An email and an active transaction are required."
        raise ValueError(msg)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [normalized])
    return normalized


def account_for(email):
    accounts = list(User.objects.select_for_update().filter(email__iexact=email).order_by("pk")[:2])
    if len(accounts) > 1:
        raise ValidationError({"email": "Multiple accounts use this address. Contact a platform administrator."})
    return accounts[0] if accounts else None


def allocate_account(source, *, superuser=False):
    """Caller holds the address lock and has excluded an existing account."""
    for _attempt in range(5):
        username = get_adapter().generate_unique_username([source.email])
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=username, email=source.email, first_name=source.first_name, last_name=source.last_name,
                    is_superuser=superuser, is_staff=superuser,
                )
        except IntegrityError:
            continue
        UserContactInfo.objects.get_or_create(user=user)
        return user
    raise ValidationError({"email": "Could not allocate a unique username. Please retry."})
