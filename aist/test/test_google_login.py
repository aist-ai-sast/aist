from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse, urlsplit

import jwt
from django.apps import apps
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.hashers import MD5PasswordHasher
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Type_Member, Role, UserContactInfo

from aist.members.invitations import add_user
from aist.members.service import OrganizationMembershipService
from aist.models import Invitation, Organization, OrgIntegration
from aist.models.google_access import GoogleAccessRequest
from aist.models.organizations import GoogleLoginMode
from aist.sso.decisions import GoogleAccessMode, GoogleApproval
from aist.sso.service import approve_request, prepare_account
from aist.test.test_org_members_api import invitation_link, profile_data

User = get_user_model()


@override_settings(
    AIST_GOOGLE_CLIENT_ID="test-google-client", AIST_GOOGLE_CLIENT_SECRET="test-google-secret",  # noqa: S106
    SOCIALACCOUNT_PROVIDERS={"google": {
        "SCOPE": ["openid", "email", "profile"], "OAUTH_PKCE_ENABLED": True,
        "APPS": [{"client_id": "test-google-client", "secret": "test-google-secret", "key": ""}],
    }},
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class GoogleLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("admin", "admin@example.test", "pass")
        self.org = Organization.objects.create(name="Workspace", google_login_mode=GoogleLoginMode.WORKSPACE,
                                               google_workspace_domains=["example.test"], google_accept_requests=True)
        self.org.ensure_product_type()
        Role.objects.get_or_create(pk=Roles.Reader.value, defaults={"name": "Reader"})
        self.claims = {"sub": "google-123", "email": "member@example.test", "email_verified": True,
                       "hd": "example.test", "iss": "https://accounts.google.com", "aud": "org-client.apps.googleusercontent.com",
                       "exp": int((timezone.now() + timedelta(minutes=5)).timestamp()), "given_name": "Alex"}
        self.integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GOOGLE_AUTH", name="Google sign-in",
            config={"client_id": self.claims["aud"]}, secret="organization-oauth-fixture",  # noqa: S106
        )

    def start(self, client=None, email=None, *, invitation=None, client_id=None):
        client = client or self.client
        if invitation:
            response = client.post(reverse("accept_invitation"), {"token": invitation, "method": "google"})
        else:
            response = client.post(reverse("google_access_start"), {"email": email or self.claims["email"]})
        return self.oauth_state(response, client_id=client_id)

    def oauth_state(self, response, *, client_id=None):
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlparse(response.url).query)
        if client_id:
            self.assertEqual(query["client_id"], [client_id])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertTrue(query["code_challenge"])
        return query["state"][0]

    def callback(self, state, *, client=None, claims=None):
        token = jwt.encode(claims or self.claims, "only-the-mocked-tls-token-endpoint-uses-this-key", algorithm="HS256")
        response = Mock(status_code=200, ok=True, headers={"content-type": "application/json"})
        response.json.return_value = {"access_token": "mock-access-token", "token_type": "Bearer", "id_token": token}
        with patch("requests.sessions.Session.request", return_value=response) as http:
            result = (client or self.client).get(reverse("google_callback"), {"state": state, "code": "mock-authorization-code"})
        return result, http

    def other_organization(self, domain="other.test"):
        org = Organization.objects.create(name="Other Workspace", google_login_mode=GoogleLoginMode.WORKSPACE,
                                          google_workspace_domains=[domain], google_accept_requests=True)
        integration = OrgIntegration.objects.create(
            organization=org, integration_type="GOOGLE_AUTH", name="Google",
            config={"client_id": "other-client.apps.googleusercontent.com"}, secret="other-oauth-fixture",  # noqa: S106
        )
        return org, integration

    def test_new_workspace_email_selects_org_client_without_creating_membership(self):
        response = self.client.post(reverse("google_access_start"), {"email": "NEW@EXAMPLE.TEST"})
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlparse(response.url).query)
        self.assertEqual(query["client_id"], [self.integration.config["client_id"]])
        self.assertEqual(query["login_hint"], ["new@example.test"])
        self.assertFalse(User.objects.filter(email__iexact="new@example.test").exists())
        self.assertFalse(Product_Type_Member.objects.exists())

    @override_settings(AIST_GOOGLE_CLIENT_ID="", AIST_GOOGLE_CLIENT_SECRET="")
    def test_org_google_works_without_instance_credentials(self):
        self.assertContains(self.client.get(reverse("google_access_start")), "Continue with Google")
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))

    def test_ambiguous_corporate_domain_does_not_use_instance_client(self):
        self.other_organization(domain="EXAMPLE.TEST")
        response = self.client.post(reverse("google_access_start"), {"email": self.claims["email"]})
        self.assertContains(response, "Google sign-in is not available for this address")
        self.assertNotIn("socialaccount_states", self.client.session)

    def test_unmapped_workspace_uses_instance_client_before_and_after_manual_approval(self):
        organization = Organization.objects.create(
            name="Onboarded organization", google_login_mode=GoogleLoginMode.ANY, google_accept_requests=True,
        )
        organization.ensure_product_type()
        claims = {
            **self.claims, "email": "new@unknown.test", "hd": "unknown.test", "aud": "test-google-client",
        }
        response, http = self.callback(self.start(email=claims["email"]), claims=claims)
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertEqual(http.call_args.kwargs["data"]["client_id"], "test-google-client")
        application = GoogleAccessRequest.objects.get(uid=claims["sub"])
        self.assertIsNone(application.organization_id)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=claims["email"]).exists())
        self.assertFalse(Product_Type_Member.objects.exists())

        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=organization, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        response, http = self.callback(self.start(email=claims["email"]), claims=claims)
        self.assertRedirects(response, reverse("client_dashboard"), fetch_redirect_response=False)
        self.assertEqual(http.call_args.kwargs["data"]["client_id"], "test-google-client")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertFalse(user.is_superuser)

    def test_disabled_org_client_fails_closed_even_for_an_approved_gmail_user(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        user = User.objects.create_user("personal", "personal@gmail.com", "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.integration.is_active = False
        self.integration.save()
        response = self.client.post(reverse("google_access_start"), {"email": user.email})
        self.assertContains(response, "Google sign-in is not available for this address")
        self.assertNotIn("socialaccount_states", self.client.session)

    def test_two_browser_tabs_keep_their_own_clients_and_state(self):
        other_org, integration = self.other_organization()
        first = self.start()
        second = self.start(email="new@other.test")
        response, http = self.callback(first)
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertEqual(http.call_args.kwargs["data"]["client_id"], self.integration.config["client_id"])
        response, http = self.callback(second, claims={**self.claims, "sub": "second-user", "email": "new@other.test",
                                                      "hd": "other.test", "aud": integration.config["client_id"]})
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertEqual(http.call_args.kwargs["data"]["client_id"], integration.config["client_id"])
        self.assertEqual(GoogleAccessRequest.objects.get(uid="second-user").organization_id, other_org.pk)
        self.assertFalse(Product_Type_Member.objects.exists())

    def test_switching_callback_client_prefix_cannot_reuse_another_clients_state(self):
        _, integration = self.other_organization()
        state = self.start()
        suffix = state.partition(":")[2]
        for selector in (integration.pk, 0, "bad", "9" * 100, str(2**63)):
            response, http = self.callback(f"{selector}:{suffix}")
            self.assertEqual(response.status_code, 400)
            http.assert_not_called()
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_selected_google_identity_must_match_the_identifier(self):
        response, _ = self.callback(self.start(), claims={**self.claims, "email": "someone-else@example.test"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_domain_discovery_requires_google_verified_workspace_even_in_any_mode(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        response, _ = self.callback(self.start(), claims={**self.claims, "hd": ""})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_disabling_client_between_start_and_callback_prevents_token_exchange(self):
        state = self.start()
        self.integration.is_active = False
        self.integration.save()
        response, http = self.callback(state)
        self.assertEqual(response.status_code, 400)
        http.assert_not_called()

    def test_known_identity_cannot_bypass_organization_client_using_a_new_gmail_alias(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        user = User.objects.create_user("known", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        browser = Client()
        state = self.start(browser, email="new-alias@gmail.com")
        response, _ = self.callback(state, client=browser, claims={**self.claims, "email": "new-alias@gmail.com",
                                                                  "aud": "test-google-client", "hd": ""})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", browser.session)

    def test_new_identity_requests_then_approved_identity_logs_in(self):
        response, http = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertTrue(http.called)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=self.claims["email"]).exists())
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("client_dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertLessEqual(self.client.session.get_expiry_age(), settings.AIST_GOOGLE_SESSION_AGE)

    def test_prepared_superuser_links_and_enters_admin(self):
        self.claims["aud"] = "test-google-client"
        user = User.objects.create_superuser("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertTrue(user.socialaccount_set.filter(uid=self.claims["sub"]).exists())
        self.assertEqual(GoogleAccessRequest.objects.get(uid=self.claims["sub"]).status, "approved")

    def test_superuser_request_closes_at_the_sign_in_after_it_is_accepted(self):
        self.claims["aud"] = "test-google-client"
        user = User.objects.create_superuser("security", self.claims["email"], "old-password")
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        reviewer = self.client_class()
        reviewer.force_login(self.admin)
        reviewer.post(reverse("google_access_review", args=[application.pk]), {"decision": "approve", "confirm": "on"})

        response, _ = self.callback(self.start())

        self.assertEqual(response.url, reverse("dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        application.refresh_from_db()
        self.assertEqual((application.status, application.user, application.organization), ("approved", user, None))
        self.assertEqual(user.socialaccount_set.get(provider="google").uid, self.claims["sub"])

    def test_personal_gmail_can_request_without_an_organization_then_admin_assigns_access(self):
        self.org.google_login_mode = GoogleLoginMode.DISABLED
        self.org.google_accept_requests = False
        self.org.save()
        claims = {**self.claims, "email": "aist-applicant@gmail.com", "aud": "test-google-client"}
        claims.pop("hd")
        response, _ = self.callback(self.start(email=claims["email"]), claims=claims)
        self.assertRedirects(response, reverse("google_access_status"))
        application = GoogleAccessRequest.objects.get(uid=claims["sub"])
        self.assertIsNone(application.organization_id)
        self.assertFalse(User.objects.filter(email=claims["email"]).exists())

        self.client.force_login(self.admin)
        response = self.client.post(reverse("google_organization_policy", args=[self.org.pk]), {
            "google_login_mode": "any", "google_accept_requests": "on",
            "google_workspace_domains": "", "google_allowed_emails": "",
        })
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        response, _ = self.callback(self.start(email=claims["email"]), claims=claims)
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=claims["email"]).exists())
        application = GoogleAccessRequest.objects.get(uid=claims["sub"])
        self.assertIsNone(application.organization_id)
        self.org.refresh_from_db()
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        response, _ = self.callback(self.start(email=claims["email"]), claims={**claims, "aud": self.integration.config["client_id"]})
        self.assertEqual(response.url, reverse("client_dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertFalse(user.is_superuser)

    def test_matching_existing_account_does_not_auto_link(self):
        self.claims["aud"] = "test-google-client"
        user = User.objects.create_superuser("security", self.claims["email"], "old-password")
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertFalse(user.socialaccount_set.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_deleted_google_user_requests_again_and_needs_fresh_approval(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        claims = {**self.claims, "email": "returning@gmail.com", "aud": "test-google-client"}
        claims.pop("hd")
        self.callback(self.start(email=claims["email"]), claims=claims)
        application = GoogleAccessRequest.objects.get(uid=claims["sub"])
        previous = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        previous_id = previous.pk
        previous.delete()
        application.refresh_from_db()
        self.assertIsNone(application.user_id)

        with patch("aist.sso.service.notify_request") as notify, self.captureOnCommitCallbacks(execute=True):
            response, _ = self.callback(self.start(email=claims["email"]), claims=claims)
        self.assertRedirects(response, reverse("google_access_status"))
        application.refresh_from_db()
        self.assertEqual(application.status, "pending")
        self.assertIsNone(application.organization_id)
        self.assertIsNone(application.decided_at)
        self.assertIsNone(application.decided_by_id)
        self.assertIsNone(application.user_id)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=claims["email"]).exists())
        notify.assert_called_once()
        self.assertContains(self.client.get(reverse("google_access_status")), "Waiting for administrator approval")
        with patch("aist.sso.service.notify_request") as notify, self.captureOnCommitCallbacks(execute=True):
            self.callback(self.start(email=claims["email"]), claims=claims)
        notify.assert_not_called()
        self.assertEqual(GoogleAccessRequest.objects.filter(uid=claims["sub"]).count(), 1)
        self.assertTrue(apps.get_model("aist", "GoogleAccessRequestEvent").objects.filter(
            pgh_obj_id=application.pk, status="approved", user_id=previous_id, decided_by_id=self.admin.pk,
        ).exists())

        replacement = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        self.assertNotEqual(replacement.pk, previous_id)
        self.assertFalse(replacement.is_superuser)
        response, _ = self.callback(self.start(email=claims["email"]), claims={**claims, "aud": self.integration.config["client_id"]})
        self.assertEqual(response.url, reverse("client_dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), replacement.pk)

    def test_deleted_account_status_does_not_claim_access_is_still_approved(self):
        self.callback(self.start())
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        user.delete()
        response = self.client.get(reverse("google_access_status"))
        self.assertContains(response, "Request access again")
        self.assertNotContains(response, "Your request is approved.")
        self.assertContains(response, "Sign in with Google")

    def test_manual_keep_approval_preserves_existing_user_and_logs_in_with_google(self):
        user = User.objects.create_user("existing-member", self.claims["email"], "old-password", is_staff=True)
        OrganizationMembershipService(self.org, self.admin).assign_member(user, role_id=Roles.Reader.value)
        contact, _ = UserContactInfo.objects.get_or_create(user=user)
        contact.force_password_reset = True
        contact.save()
        previous_browser = Client()
        previous_browser.force_login(user)
        memberships = list(Product_Type_Member.objects.filter(user=user).values_list("product_type_id", "role_id"))
        self.callback(self.start())
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        self.client.force_login(self.admin)
        response = self.client.post(reverse("google_access_review", args=[application.pk]), {
            "decision": "approve", "organization": self.org.pk, "access": "keep", "link_existing": "on",
        })
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        contact.refresh_from_db()
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.is_staff)
        self.assertFalse(user.has_usable_password())
        self.assertFalse(contact.force_password_reset)
        self.assertEqual(memberships, list(Product_Type_Member.objects.filter(user=user).values_list("product_type_id", "role_id")))
        self.assertIn(previous_browser.get(reverse("aist_api:me")).status_code, (401, 403))
        response, _ = self.callback(self.start())
        self.assertEqual(response.url, reverse("client_dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_cross_browser_and_replayed_state_are_rejected(self):
        state = self.start()
        response, http = self.callback(state, client=Client())
        self.assertEqual(response.status_code, 400)
        http.assert_not_called()
        self.callback(state)
        response, http = self.callback(state)
        self.assertEqual(response.status_code, 400)
        http.assert_not_called()
        self.assertEqual(GoogleAccessRequest.objects.count(), 1)

    def test_wrong_audience_issuer_expiry_and_unverified_email_fail(self):
        for claim, value in [("aud", "another-client"), ("iss", "https://attacker.test"), ("exp", 1), ("email_verified", False)]:
            with self.subTest(claim=claim):
                response, _ = self.callback(self.start(), claims={**self.claims, claim: value})
                self.assertIn(response.status_code, (400, 403))
                self.assertNotIn("_auth_user_id", self.client.session)
                self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_password_guard_rejects_password_even_if_set_by_another_endpoint(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        user.refresh_from_db()
        password = "new-password"  # noqa: S105
        user.set_password(password)
        user.save()
        request = RequestFactory().post("/auth/login/")
        self.assertIsNone(authenticate(request, username=user.username, password=password))
        self.assertIsNone(authenticate(request, username=user.email, password=password))

    def test_expired_preparation_and_disabled_account_fail(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        policy = prepare_account(user, actor=self.admin, organization=self.org)
        policy.link_expires_at = timezone.now() - timedelta(seconds=1)
        policy.save()
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(user.socialaccount_set.exists())
        user.is_active = False
        user.save()
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 403)

    def test_google_start_requires_csrf_and_get_does_not_start_oauth(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.get(reverse("google_access_start"))
        self.assertContains(response, "Continue with Google")
        self.assertNotIn("socialaccount_states", browser.session)
        response = browser.post(reverse("google_access_start"))
        self.assertEqual(response.status_code, 403)

    def test_google_managed_account_cannot_set_password_with_valid_reset_token(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        user.refresh_from_db()
        response = self.client.post(reverse("aist_api:auth_set_password"), {
            "uid": urlsafe_base64_encode(force_bytes(user.pk)), "token": default_token_generator.make_token(user),
            "new_password": "Str0ng-fixture-password!", "new_password_confirm": "Str0ng-fixture-password!",
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password())

    def test_disabled_google_user_loses_existing_session(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        user.is_active = False
        user.save()
        response = self.client.get(reverse("aist_api:me"))
        self.assertIn(response.status_code, (401, 403))

    def test_recycled_email_with_different_subject_never_relinks_account(self):
        self.claims["aud"] = "test-google-client"
        user = User.objects.create_superuser("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        other_browser = Client()
        response, _ = self.callback(self.start(other_browser), client=other_browser, claims={**self.claims, "sub": "replacement-google-user"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(user.socialaccount_set.get().uid, self.claims["sub"])
        self.assertNotIn("_auth_user_id", other_browser.session)

    def test_existing_subject_uses_current_policy_and_keeps_existing_user_id(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        other_browser = Client()
        response, _ = self.callback(self.start(other_browser), client=other_browser, claims={**self.claims, "email": "renamed@example.test"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(other_browser.session["_auth_user_id"]), user.pk)
        state = self.start(other_browser)
        self.org.google_login_mode = GoogleLoginMode.DISABLED
        self.org.save()
        response, _ = self.callback(state, client=other_browser)
        self.assertEqual(response.status_code, 403)

    def test_external_email_preparation_requires_manual_identity_review(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        claims = {**self.claims}
        claims.pop("hd")
        response, _ = self.callback(self.start(), claims=claims)
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertFalse(user.socialaccount_set.exists())

    def test_notification_is_sent_only_for_first_submission(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.callback(self.start())
            self.callback(self.start())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.admin.email])
        self.assertIn(self.claims["email"], mail.outbox[0].body)
        self.assertIn(reverse("google_access_requests"), mail.outbox[0].body)

    def test_switching_google_account_clears_previous_principal_before_pending_page(self):
        self.client.force_login(self.admin)
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertIn(self.client.get(reverse("aist_api:me")).status_code, (401, 403))

    def test_mail_failure_keeps_request_pending_and_does_not_break_callback(self):
        with self.captureOnCommitCallbacks(execute=True), patch("aist.sso.notifications.send_action_email", side_effect=RuntimeError("SMTP unavailable")):
            response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("google_access_status"))
        self.assertEqual(GoogleAccessRequest.objects.get(uid=self.claims["sub"]).status, "pending")

    def test_approval_mail_failure_preserves_successful_admin_response(self):
        self.callback(self.start())
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True), patch("aist.sso.notifications.send_action_email", side_effect=RuntimeError("SMTP unavailable")):
            response = self.client.post(reverse("google_access_review", args=[application.pk]), {
                "decision": "approve", "organization": self.org.pk, "access": "full", "role_id": Roles.Reader.value,
            })
        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, "approved")

    @override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
    def test_denied_google_password_login_has_same_hash_work_as_unknown_identifier(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        request = RequestFactory().post("/auth/login/")
        for password in ("incorrect-password", ""):
            counts = []
            for identifier in (user.username, "missing-identifier"):
                with patch.object(MD5PasswordHasher, "encode", autospec=True, side_effect=MD5PasswordHasher.encode) as encode:
                    self.assertIsNone(authenticate(request, username=identifier, password=password))
                counts.append(encode.call_count)
            self.assertEqual(counts[0], counts[1])
            self.assertGreater(counts[0], 0)

    def test_closed_applications_still_allow_prepared_account_to_sign_in(self):
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.org.google_accept_requests = False
        self.org.save()
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_email_policy_is_rechecked_for_the_connected_identity(self):
        self.org.google_login_mode = GoogleLoginMode.EMAILS
        self.org.google_allowed_emails = [self.claims["email"].upper()]
        self.org.save()
        user = User.objects.create_user("security", self.claims["email"], "old-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 302)
        self.org.google_allowed_emails = ["different@example.test"]
        self.org.save()
        response, _ = self.callback(self.start())
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

    def invite(self, *, platform=False, organization=None):
        with self.captureOnCommitCallbacks(execute=True):
            proposal = Invitation(email=self.claims["email"], role_id=None if platform else Roles.Reader.value)
            add_user(actor=self.admin, proposal=proposal, organization=None if platform else (organization or self.org))
        return urlsplit(invitation_link(mail.outbox[-1])).fragment

    def test_invited_workspace_signs_in_from_login_with_requests_closed(self):
        self.org.google_accept_requests = False
        self.org.save()
        self.invite()
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("client_dashboard"), fetch_redirect_response=False)
        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.assertFalse(user.has_usable_password())
        self.assertTrue(Product_Type_Member.objects.filter(user=user, product_type=self.org.product_type).exists())
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_external_address_needs_link_and_exact_identity(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        self.claims.pop("hd")
        self.claims["email"] = "member@outside.test"
        token = self.invite()
        response, _ = self.callback(self.start(), claims={**self.claims, "aud": "test-google-client"})
        self.assertContains(response, "Open your invitation email", status_code=403)
        response, _ = self.callback(self.start(invitation=token), claims={**self.claims, "email": "other@example.test"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(email=self.claims["email"]).exists())
        response, _ = self.callback(self.start(invitation=token))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(GoogleAccessRequest.objects.exists())
        self.assertTrue(User.objects.get(email=self.claims["email"]).socialaccount_set.filter(uid=self.claims["sub"]).exists())

    def test_platform_invitation_and_returning_superuser_use_instance_client(self):
        self.invite(platform=True)
        response, _ = self.callback(self.start())
        self.assertFalse(User.objects.filter(email=self.claims["email"]).exists())
        state = self.oauth_state(response, client_id="test-google-client")
        self.claims["aud"] = "test-google-client"
        for attempt in range(2):
            response, _ = self.callback(state if attempt == 0 else self.start())
            self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
            user = User.objects.get(pk=self.client.session["_auth_user_id"])
            self.assertTrue(user.is_superuser)
            self.assertIsNone(user.google_policy.organization_id)
            self.assertFalse(Product_Type_Member.objects.filter(user=user).exists())
            self.client.logout()

    def test_revocation_between_google_clients_stops_platform_admission(self):
        self.invite(platform=True)
        response, _ = self.callback(self.start())
        state = self.oauth_state(response, client_id="test-google-client")
        invitation = Invitation.objects.get(email=self.claims["email"])
        admin = Client()
        admin.force_login(self.admin)
        result = admin.post(reverse("admin_invitation_data"), {
            "invitation_id": invitation.pk, "revision": invitation.revision, "action": "revoke",
        }, content_type="application/json")
        self.assertEqual(result.status_code, 200)
        response, _ = self.callback(state, claims={**self.claims, "aud": "test-google-client"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=self.claims["email"]).exists())
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_demoted_google_administrator_uses_the_selected_membership_policy(self):
        original_client = self.claims["aud"]
        self.claims["aud"] = "test-google-client"
        token = self.invite(platform=True)
        self.callback(self.start(invitation=token))
        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.client.force_login(self.admin)
        url = reverse("view_user", args=[user.pk])
        # A platform administrator is never an organization member, so the demotion comes first.
        self.client.post(url, profile_data(self.client.get(url), user))
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)
        OrganizationMembershipService(self.org, self.admin).assign_member(user, role_id=Roles.Reader.value)
        data = profile_data(self.client.get(url), user)
        self.assertContains(self.client.post(url, data), "Choose the organization")
        self.assertRedirects(self.client.post(url, {**data, "sign_in_policy": self.org.pk}), url, fetch_redirect_response=False)
        self.client.logout()
        self.claims["aud"] = original_client
        response, _ = self.callback(self.start())
        self.assertRedirects(response, reverse("client_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_invitation_fulfills_unassigned_google_request_without_a_second_decision(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        self.claims["email"] = "invited-applicant@gmail.com"
        self.claims.pop("hd")
        self.callback(self.start(), claims={**self.claims, "aud": "test-google-client"})
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        self.assertIsNone(application.organization_id)
        self.invite()
        response, _ = self.callback(self.start(), claims={**self.claims, "aud": "test-google-client"})
        state = self.oauth_state(response, client_id=self.integration.config["client_id"])
        response, _ = self.callback(state)
        self.assertRedirects(response, reverse("client_dashboard"), fetch_redirect_response=False)
        application.refresh_from_db()
        self.assertEqual(application.status, "approved")
        self.assertEqual(application.organization, self.org)
        self.assertEqual(application.user_id, int(self.client.session["_auth_user_id"]))

    def test_approval_cannot_remove_a_password_when_the_google_client_was_disabled(self):
        user = User.objects.create_user("member", self.claims["email"], "current-password")
        self.callback(self.start())
        application = GoogleAccessRequest.objects.get(uid=self.claims["sub"])
        self.integration.is_active = False
        self.integration.save()
        with self.assertRaises(PermissionDenied):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
                organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value, link_existing=True,
            ))
        user.refresh_from_db()
        application.refresh_from_db()
        self.assertTrue(user.check_password("current-password"))
        self.assertEqual(application.status, "pending")
        self.assertFalse(user.socialaccount_set.exists())

    def test_google_username_does_not_shadow_another_accounts_email(self):
        other = User.objects.create_user("account", "login@example.test", "password-for-other")
        user = User.objects.create_user(other.email, self.claims["email"], "unused-password")
        prepare_account(user, actor=self.admin, organization=self.org)
        self.callback(self.start())
        self.assertEqual(self.client.get(reverse("aist_api:me")).json()["email"], user.email)
        self.client.logout()
        request = RequestFactory().post("/auth/login/")
        self.assertEqual(authenticate(request, username=other.email, password="password-for-other"), other)  # noqa: S106

    def test_public_route_does_not_disclose_disabled_or_multiple_invitations(self):
        self.claims.update(email="private@gmail.com", aud="test-google-client")
        self.claims.pop("hd")
        disabled = Organization.objects.create(name="No Google", google_login_mode=GoogleLoginMode.DISABLED)
        disabled.ensure_product_type()
        self.start(client_id="test-google-client")
        for organization in (disabled, self.org):
            self.invite(organization=organization)
            state = self.start(client_id="test-google-client")
            denied, _ = self.callback(state)
            self.assertEqual(denied.status_code, 403)
            self.assertFalse(GoogleAccessRequest.objects.exists())
            self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(User.objects.filter(email=self.claims["email"]).exists())

    def test_multiple_organizations_require_a_link_and_only_grant_the_chosen_membership(self):
        first_token = self.invite()
        other = Organization.objects.create(name="Second", google_login_mode=GoogleLoginMode.ANY)
        other.ensure_product_type()
        token = self.invite(organization=other)
        response, _ = self.callback(self.start())
        self.assertContains(response, "Open your invitation email", status_code=403)
        self.assertFalse(GoogleAccessRequest.objects.exists())
        state = self.start(invitation=token)
        self.callback(state, claims={**self.claims, "aud": "test-google-client"})
        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.assertEqual(list(Product_Type_Member.objects.filter(user=user).values_list("product_type_id", flat=True)), [other.product_type_id])
        self.assertEqual(Invitation.objects.get(organization=self.org).status, Invitation.Status.PENDING)
        self.assertContains(Client().post(reverse("accept_invitation"), {"token": first_token}), "Sign in to accept")
        self.assertFalse(Product_Type_Member.objects.filter(user=user, product_type=self.org.product_type).exists())
