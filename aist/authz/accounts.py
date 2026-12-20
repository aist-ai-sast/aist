"""Self-service account settings and credential eligibility."""
from enum import StrEnum

from dojo.utils import get_system_setting
from rest_framework.exceptions import ValidationError

from aist.authz.permissions import is_administrator
from aist.models.access import TokenAuthority


class AccountAction(StrEnum):
    OPEN_ADMIN = "open_admin"
    EDIT_PROFILE = "edit_profile"
    CHANGE_PASSWORD = "change_password"  # noqa: S105


def password_allowed(user):
    policy = getattr(user, "google_policy", None)
    return policy is None or policy.link_expires_at is not None


def can_manage_password(user):
    return user.is_active and user.has_usable_password() and password_allowed(user)


def password_reset_error(user):
    if not password_allowed(user):
        return ValidationError({"email": "This account uses Google sign-in. Password resets are disabled."})
    if not can_manage_password(user) or not user.email:
        return ValidationError({"email": "An active password account with an email address is required."})
    return None


def profile_editable(user):
    return is_administrator(user) or get_system_setting("enable_user_profile_editable")


def account_actions(user):
    if not TokenAuthority.permits_mutations(user):
        return
    if is_administrator(user):
        yield AccountAction.OPEN_ADMIN
    if profile_editable(user):
        yield AccountAction.EDIT_PROFILE
    if can_manage_password(user):
        yield AccountAction.CHANGE_PASSWORD
