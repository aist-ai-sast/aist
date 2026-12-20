from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.core.validators import validate_email

from aist.models.organizations import GoogleLoginMode


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    uid: str
    email: str
    hosted_domain: str = ""
    first_name: str = ""
    last_name: str = ""

    @classmethod
    def from_social_login(cls, sociallogin):
        account = sociallogin.account
        if account.provider != "google":
            msg = "Unsupported sign-in provider."
            raise PermissionDenied(msg)
        data = account.extra_data
        email = data.get("email", "").strip().lower()
        validate_email(email)
        if not account.uid or not any(address.verified and address.email.lower() == email for address in sociallogin.email_addresses):
            msg = "Google must verify your email address."
            raise PermissionDenied(msg)
        return cls(
            uid=account.uid, email=email, hosted_domain=data.get("hd", "").lower(),
            first_name=data.get("given_name", "")[:150], last_name=data.get("family_name", "")[:150],
        )

    @property
    def authoritative_email(self):
        return bool(self.hosted_domain or self.email.endswith("@gmail.com"))

    @staticmethod
    def email_allowed(email, organization):
        return email.lower() in {address.lower() for address in organization.google_allowed_emails}

    def allowed_by(self, organization):
        if organization is None:
            return False
        mode = organization.google_login_mode
        if mode == GoogleLoginMode.ANY:
            return True
        if mode == GoogleLoginMode.WORKSPACE:
            return bool(self.hosted_domain and self.hosted_domain.lower() in {d.lower() for d in organization.google_workspace_domains})
        if mode == GoogleLoginMode.EMAILS:
            return self.email_allowed(self.email, organization)
        return False

    def require_allowed(self, organization):
        if not self.allowed_by(organization):
            msg = "This Google account is not permitted by the organization's sign-in policy."
            raise PermissionDenied(msg)
