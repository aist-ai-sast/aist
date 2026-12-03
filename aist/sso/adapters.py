from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.base import AuthProcess
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse

from aist.models import OrgIntegration, OrgIntegrationType
from aist.models.google_access import GoogleAccountPolicy
from aist.sso.config import discover_google_client, google_enabled, instance_google_enabled
from aist.sso.identity import GoogleIdentity
from aist.sso.service import connect_prepared_account, submit_request


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def get_login_redirect_url(self, request):
        return reverse("dashboard") if request.user.is_superuser else reverse("client_dashboard")

    def login(self, request, user):
        super().login(request, user)
        request.session.set_expiry(settings.AIST_GOOGLE_SESSION_AGE)

    def respond_user_inactive(self, request, user):
        return render(request, "aist/sso/status.html", {"error": "This account is disabled. Contact your administrator."}, status=403)


class GoogleAdmissionAdapter(DefaultSocialAccountAdapter):
    def generate_state_param(self, state):
        # allauth stores and validates this entire random state key in the browser
        # session. The public prefix only selects credentials before its callback
        # consumes the state; it is never an authorization or identity assertion.
        return f"{state['data']['integration']}:{super().generate_state_param(state)}"

    def get_app(self, request, provider, client_id=None):
        if provider != "google":
            return super().get_app(request, provider, client_id=client_id)
        route = getattr(request, "aist_google_route", None)
        selector = str(route["integration"]) if route else request.GET.get("state", "").partition(":")[0]
        if not selector.isascii() or not selector.isdecimal() or len(selector) > 19:
            self.on_authentication_error(request, provider)
        integration_id = int(selector)
        if integration_id > 2**63 - 1:
            self.on_authentication_error(request, provider)
        if integration_id:
            integration = OrgIntegration.objects.filter(
                pk=integration_id, integration_type=OrgIntegrationType.GOOGLE_AUTH, is_active=True,
            ).first()
            if integration is None or not integration.secret or not integration.config.get("client_id"):
                self.on_authentication_error(request, provider)
            return SocialApp(provider="google", client_id=integration.config["client_id"], secret=integration.secret)
        if not instance_google_enabled():
            self.on_authentication_error(request, provider)
        return SocialApp(provider="google", client_id=settings.AIST_GOOGLE_CLIENT_ID, secret=settings.AIST_GOOGLE_CLIENT_SECRET)

    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        try:
            self.admit(request, sociallogin)
        except (PermissionDenied, ValidationError) as exc:
            raise ImmediateHttpResponse(render(request, "aist/sso/status.html", {"error": str(exc)}, status=403)) from exc

    def admit(self, request, sociallogin):
        if not google_enabled():
            msg = "Google sign-in is not configured."
            raise PermissionDenied(msg)
        if sociallogin.state.get("process") != AuthProcess.LOGIN:
            msg = "Connect Google through an administrator-approved request."
            raise PermissionDenied(msg)
        identity = GoogleIdentity.from_social_login(sociallogin)
        route = sociallogin.state.get("data")
        if not isinstance(route, dict) or (identity.email != route.get("email") and not (
            sociallogin.is_existing and sociallogin.user.pk == route.get("user")
        )):
            msg = "Use the Google account matching the email entered on the sign-in page."
            raise PermissionDenied(msg)
        if route.get("domain") and identity.hosted_domain != route["domain"]:
            msg = "Google did not confirm the expected Workspace domain."
            raise PermissionDenied(msg)
        if not sociallogin.is_existing:
            connect_prepared_account(request, sociallogin, identity)
        if sociallogin.is_existing:
            policy = GoogleAccountPolicy.objects.select_related("organization").filter(user=sociallogin.user).first()
            if policy is None or not sociallogin.user.is_active:
                msg = "This account is unavailable for Google sign-in."
                raise PermissionDenied(msg)
            expected = discover_google_client(sociallogin.user.email)
            if route["integration"] != expected["integration"]:
                msg = "Restart Google sign-in using the email registered on your AIST account."
                raise PermissionDenied(msg)
            identity.require_allowed(policy.organization)
            sociallogin.state.pop("next", None)
            return
        application = submit_request(identity, route.get("organization"), unassigned=route.get("organization") is None)
        request.session["aist_google_request_id"] = application.pk
        raise ImmediateHttpResponse(redirect("google_access_status"))

    def on_authentication_error(self, request, provider, error=None, exception=None, extra_context=None):
        raise ImmediateHttpResponse(render(request, "aist/sso/status.html", {
            "error": "Google sign-in could not be completed. Please start again.",
        }, status=400))
