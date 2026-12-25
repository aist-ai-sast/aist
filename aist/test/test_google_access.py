from __future__ import annotations

from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Type_Member, Role
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from aist.members.invitations import add_user
from aist.members.service import OrganizationMembershipService
from aist.models import AISTApiToken, ApiTokenScope, Invitation, Organization
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy, GoogleRequestStatus
from aist.models.organizations import GoogleLoginMode
from aist.sso.decisions import GoogleAccessMode, GoogleApproval
from aist.sso.identity import GoogleIdentity
from aist.sso.notifications import notify_approval, notify_request
from aist.sso.service import (
    approve_request,
    prepare_account,
    prepare_requested_superuser,
    reject_request,
    submit_request,
)
from aist.test.test_api import listed_in_order

User = get_user_model()


@override_settings(AIST_GOOGLE_CLIENT_ID="test-client", AIST_GOOGLE_CLIENT_SECRET="test-secret")  # noqa: S106
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class GoogleAccessTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("access-admin", "admin@example.test", "pass")
        self.org = Organization.objects.create(
            name="Example customer", google_login_mode=GoogleLoginMode.WORKSPACE,
            google_workspace_domains=["example.test"], google_accept_requests=True,
        )
        self.org.ensure_product_type()
        Role.objects.get_or_create(pk=Roles.Reader.value, defaults={"name": "Reader"})
        self.identity = GoogleIdentity(uid="google-subject-1", email="applicant@example.test", hosted_domain="example.test")

    def test_workspace_requires_hosted_domain_not_email_suffix(self):
        with self.assertRaises(PermissionDenied):
            submit_request(GoogleIdentity(uid="external", email="applicant@example.test"), self.org.pk)
        self.assertFalse(GoogleAccessRequest.objects.exists())

    def test_any_google_account_can_request_but_has_no_user_or_membership(self):
        self.org.google_login_mode = GoogleLoginMode.ANY
        self.org.save()
        applicant = GoogleIdentity(uid="personal", email="person@gmail.com")
        first = submit_request(applicant, self.org.pk)
        second = submit_request(applicant, self.org.pk)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(first.status, GoogleRequestStatus.PENDING)
        self.assertFalse(User.objects.filter(email=applicant.email).exists())
        self.assertFalse(Product_Type_Member.objects.exists())

    def test_switching_an_existing_account_to_google_revokes_its_api_tokens(self):
        user = User.objects.create_user("switching", self.identity.email, "pass")
        token, raw = AISTApiToken.issue(user=user, organization=self.org, name="ci", scope=ApiTokenScope.READ_ONLY)
        token_client = APIClient()
        token_client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        application = submit_request(self.identity, self.org.pk)

        approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value, link_existing=True,
        ))

        token.refresh_from_db()
        self.assertIsNotNone(token.revoked_at)
        self.assertIn(token_client.get(reverse("aist_api:me")).status_code, {401, 403})

    def test_approval_assigns_existing_rbac_without_password(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_superuser)
        self.assertTrue(Product_Type_Member.objects.filter(user=user, product_type=self.org.product_type).exists())
        self.assertTrue(user.socialaccount_set.filter(provider="google", uid=self.identity.uid).exists())
        self.assertEqual(GoogleAccountPolicy.objects.get(user=user).organization, self.org)

    def test_only_superuser_can_approve(self):
        application = submit_request(self.identity, self.org.pk)
        member = User.objects.create_user("member", "member@example.test", "pass")
        with self.assertRaises(PermissionDenied):
            approve_request(application.pk, actor=member, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        application.refresh_from_db()
        self.assertEqual(application.status, GoogleRequestStatus.PENDING)

    def test_request_cannot_grant_platform_access(self):
        application = submit_request(self.identity, self.org.pk)
        self.client.force_login(self.admin)
        response = self.client.post(reverse("google_access_review", args=[application.pk]), {
            "decision": "approve", "organization": self.org.pk, "access": "superuser",
        })
        self.assertContains(response, "Select a valid choice")
        self.assertFalse(User.objects.filter(email=self.identity.email).exists())

    def test_rejected_identity_cannot_reopen_request_by_logging_in(self):
        application = submit_request(self.identity, self.org.pk)
        reject_request(application.pk, actor=self.admin)
        repeated = submit_request(self.identity, self.org.pk)
        self.assertEqual(repeated.status, GoogleRequestStatus.REJECTED)
        self.assertEqual(GoogleAccessRequest.objects.count(), 1)

    def test_repeated_decision_cannot_promote_approved_reader(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        with self.assertRaisesMessage(ValueError, "already decided"):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)

    def test_returning_identity_cannot_silently_link_a_recreated_local_account(self):
        application = submit_request(self.identity, self.org.pk)
        previous = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        previous.delete()
        existing = User.objects.create_user("replacement", self.identity.email, "pass")
        updated = GoogleIdentity(self.identity.uid, self.identity.email, self.identity.hosted_domain, "New", "Name")
        repeated = submit_request(updated, self.org.pk)
        self.assertEqual(repeated.status, GoogleRequestStatus.PENDING)
        self.assertEqual((repeated.first_name, repeated.last_name), ("New", "Name"))
        self.assertIsNone(repeated.user_id)
        with self.assertRaisesMessage(ValueError, "existing account"):
            approve_request(repeated.pk, actor=self.admin, approval=GoogleApproval(
                organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
            ))
        existing.refresh_from_db()
        self.assertTrue(existing.check_password("pass"))
        self.assertFalse(existing.is_superuser)
        self.assertFalse(existing.socialaccount_set.exists())

    def test_existing_account_requires_explicit_link_approval(self):
        existing = User.objects.create_user("existing", self.identity.email, "pass")
        application = submit_request(self.identity, self.org.pk)
        with self.assertRaisesMessage(ValueError, "existing account"):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        existing.refresh_from_db()
        self.assertTrue(existing.check_password("pass"))
        self.assertFalse(existing.socialaccount_set.exists())

    def test_preparation_preserves_user_id_and_uses_expiring_email_authorization(self):
        user = User.objects.create_user("prepared", self.identity.email, "pass")
        prepare_account(user, actor=self.admin, organization=self.org)
        policy = GoogleAccountPolicy.objects.get(user=user)
        self.assertEqual(policy.link_email, self.identity.email)
        self.assertGreater(policy.link_expires_at, timezone.now())
        self.assertLess(policy.link_expires_at, timezone.now() + timedelta(days=8))
        user.refresh_from_db()
        self.assertTrue(user.check_password("pass"))

    def test_policy_change_is_rechecked_at_approval(self):
        application = submit_request(self.identity, self.org.pk)
        self.org.google_login_mode = GoogleLoginMode.DISABLED
        self.org.save()
        with self.assertRaises(PermissionDenied):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        self.assertFalse(User.objects.filter(email=self.identity.email).exists())

    def test_admin_reviews_request_from_users(self):
        application = submit_request(self.identity, self.org.pk)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("google_access_requests"))
        self.assertContains(response, self.identity.email)
        response = self.client.post(reverse("google_access_review", args=[application.pk]), {
            "decision": "approve", "organization": self.org.pk,
            "access": "full", "role_id": Roles.Reader.value,
        })
        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, GoogleRequestStatus.APPROVED)

    def test_superuser_request_is_accepted_without_an_organization(self):
        existing = User.objects.create_superuser("existing-admin", self.identity.email, "pass")
        application = submit_request(self.identity, self.org.pk)
        url = reverse("google_access_review", args=[application.pk])
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(url, {"decision": "approve"}).status_code, 200)
        self.assertFalse(GoogleAccountPolicy.objects.filter(user=existing).exists())

        self.assertEqual(self.client.post(url, {"decision": "approve", "confirm": "on"}).status_code, 302)

        policy = GoogleAccountPolicy.objects.get(user=existing)
        self.assertEqual((policy.organization, policy.link_email, policy.prepared_by), (None, self.identity.email, self.admin))
        self.assertGreater(policy.link_expires_at, timezone.now())
        application.refresh_from_db()
        existing.refresh_from_db()
        self.assertEqual(application.status, GoogleRequestStatus.PENDING)
        self.assertTrue(existing.check_password("pass"))
        self.assertFalse(existing.socialaccount_set.exists())

    def test_superuser_request_refusals(self):
        existing = User.objects.create_superuser("existing-admin", self.identity.email, "pass")
        application = submit_request(self.identity, self.org.pk)
        accounts, requests = User.objects.filter(pk=existing.pk), GoogleAccessRequest.objects.filter(pk=application.pk)
        with self.assertRaisesMessage(ValueError, "another administrator"):
            prepare_requested_superuser(application.pk, actor=existing)
        with self.assertRaisesMessage(ValueError, "is a superuser"):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
                organization=self.org, access=GoogleAccessMode.KEEP, link_existing=True))
        accounts.update(is_superuser=False)
        with self.assertRaisesMessage(ValueError, "Reload"):
            prepare_requested_superuser(application.pk, actor=self.admin)
        accounts.update(is_superuser=True)
        requests.update(hosted_domain="")
        with self.assertRaisesMessage(ValueError, "managed Google Workspace"):
            prepare_requested_superuser(application.pk, actor=self.admin)
        requests.update(hosted_domain=self.identity.hosted_domain)
        linked = existing.socialaccount_set.create(provider="google", uid="another-subject")
        with self.assertRaisesMessage(ValueError, "already has a Google identity"):
            prepare_requested_superuser(application.pk, actor=self.admin)
        linked.delete()
        invited = add_user(actor=self.admin, organization=self.org, proposal=Invitation(
            email=self.identity.email, role_id=Roles.Reader.value))
        with self.assertRaisesMessage(ValueError, "invitation is pending"):
            prepare_requested_superuser(application.pk, actor=self.admin)
        Invitation.objects.filter(pk=invited.invitation_id).delete()
        reject_request(application.pk, actor=self.admin)
        with self.assertRaisesMessage(ValueError, "already decided"):
            prepare_requested_superuser(application.pk, actor=self.admin)
        self.assertFalse(GoogleAccountPolicy.objects.filter(user=existing).exists())

    def test_request_list_defaults_to_pending_and_filters_decision_history_by_email(self):
        pending = submit_request(self.identity, self.org.pk)
        rejected = submit_request(GoogleIdentity("rejected", "declined@example.test", "example.test"), self.org.pk)
        reject_request(rejected.pk, actor=self.admin)
        self.client.force_login(self.admin)
        url = reverse("google_access_requests")
        response = self.client.get(url)
        self.assertContains(response, pending.email)
        self.assertNotContains(response, rejected.email)
        response = self.client.get(url, {"status": "rejected", "q": "DECLINED"})
        self.assertContains(response, rejected.email)
        self.assertNotContains(response, pending.email)
        response = self.client.get(url, {"status": "", "q": "unknown"})
        self.assertContains(response, "No matching requests")

    def test_request_list_is_ordered_by_the_column_asked_for_and_keeps_it_across_filters(self):
        for uid, email in (("b", "bravo@example.test"), ("a", "alpha@example.test"), ("c", "charlie@example.test")):
            submit_request(GoogleIdentity(uid, email, "example.test"), self.org.pk)
        self.client.force_login(self.admin)
        url = reverse("google_access_requests")
        emails = ("alpha@example.test", "bravo@example.test", "charlie@example.test")

        self.assertEqual(listed_in_order(self, url, emails, ordering="email"), list(emails))
        self.assertEqual(listed_in_order(self, url, emails, ordering="-email"), list(reversed(emails)))
        # The filter form carries the order, so applying a filter keeps it.
        body = self.client.get(url, {"ordering": "-email"}).content.decode()
        self.assertIn('<input type="hidden" name="ordering" value="-email">', body)

    def test_an_unknown_order_keeps_the_request_filters(self):
        pending = submit_request(self.identity, self.org.pk)
        rejected = submit_request(GoogleIdentity("rejected", "declined@example.test", "example.test"), self.org.pk)
        reject_request(rejected.pk, actor=self.admin)
        self.client.force_login(self.admin)

        response = self.client.get(reverse("google_access_requests"), {"ordering": "decided_by__password"})

        self.assertContains(response, pending.email)
        self.assertNotContains(response, rejected.email)

    def test_organization_sign_in_list_is_ordered_by_the_column_asked_for(self):
        Organization.objects.create(name="Acme corp", google_login_mode=GoogleLoginMode.DISABLED)
        self.client.force_login(self.admin)
        url = reverse("google_organization_policies")
        names = ("Acme corp", "Example customer")

        self.assertEqual(listed_in_order(self, url, names), ["Acme corp", "Example customer"])
        self.assertEqual(listed_in_order(self, url, names, ordering="-organization"), ["Example customer", "Acme corp"])

    def test_public_pending_page_uses_portal_shell_and_offers_status_refresh(self):
        application = submit_request(self.identity, self.org.pk)
        session = self.client.session
        session["aist_google_request_id"] = application.pk
        session.save()
        response = self.client.get(reverse("google_access_status"))
        self.assertTemplateUsed(response, "aist/public_shell.html")
        self.assertContains(response, "Check request status")
        self.assertContains(response, 'aria-current="step"')
        self.assertContains(response, application.email)
        self.assertNotContains(response, 'class="login-wrapper"')
        reject_request(application.pk, actor=self.admin)
        response = self.client.get(reverse("google_access_status"))
        self.assertContains(response, "Request declined")
        self.assertNotContains(response, "Check request status")
        self.assertNotContains(response, 'href="' + reverse("google_access_start") + '"')

    def test_member_cannot_read_admin_requests(self):
        member = User.objects.create_user("member", "member@example.test", "pass")
        self.client.force_login(member)
        response = self.client.get(reverse("google_access_requests"))
        self.assertIn(response.status_code, (302, 403))

    def test_pending_page_only_reads_own_session_request(self):
        application = submit_request(self.identity, self.org.pk)
        response = self.client.get(reverse("google_access_status"), {"id": application.pk})
        self.assertContains(response, "Sign in with Google to check your access")
        self.assertNotContains(response, "Your request has been submitted")
        approved = submit_request(GoogleIdentity("other-subject", "other@example.test", "example.test"), self.org.pk)
        approve_request(approved.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        session = self.client.session
        session["aist_google_request_id"] = application.pk
        session.save()
        response = self.client.get(reverse("google_access_status"), {"id": approved.pk})
        self.assertContains(response, "Your request has been submitted")
        self.assertNotContains(response, "Your request is approved")

    def test_organization_policy_form_requires_workspace_domains(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("google_organization_policy", args=[self.org.pk]), {
            "google_login_mode": "workspace", "google_accept_requests": "on",
            "google_workspace_domains": "", "google_allowed_emails": "",
        })
        self.assertContains(response, "Enter at least one Workspace domain")
        self.org.refresh_from_db()
        self.assertEqual(self.org.google_workspace_domains, ["example.test"])

    def test_user_detail_shows_real_aist_membership_and_google_policy(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        self.client.force_login(self.admin)
        response = self.client.get(reverse("view_user", args=[user.pk]))
        self.assertContains(response, self.org.name)
        self.assertContains(response, "Google connected")

    def test_approval_audit_retains_actor_identity_and_decision(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        event = apps.get_model("aist", "GoogleAccessRequestEvent").objects.filter(pgh_obj_id=application.pk).latest("pgh_id")
        self.assertEqual(event.status, GoogleRequestStatus.APPROVED)
        self.assertEqual(event.decided_by_id, self.admin.pk)
        self.assertEqual(event.user_id, user.pk)
        self.assertEqual(event.uid, self.identity.uid)

    def test_request_and_approval_emails_use_aist_branding_and_google_actions(self):
        with self.captureOnCommitCallbacks(execute=True):
            application = submit_request(self.identity, self.org.pk)
        request_email = mail.outbox[-1]
        self.assertEqual(request_email.to, [self.admin.email])
        self.assertEqual(len(request_email.alternatives), 1)
        request_html, content_type = request_email.alternatives[0]
        self.assertEqual(content_type, "text/html")
        self.assertIn("AIST Security Intelligence Platform", request_html)
        self.assertIn('class="aist-email-cta"', request_html)
        self.assertIn(reverse("google_access_requests"), request_html)
        self.assertIn(self.identity.email, request_email.body)

        application.first_name = '<img src=x onerror="alert(1)">'
        application.save()
        with self.captureOnCommitCallbacks(execute=True):
            user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
                organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
            ))
        approval_email = mail.outbox[-1]
        self.assertEqual(approval_email.to, [user.email])
        self.assertEqual(len(approval_email.alternatives), 1)
        approval_html, content_type = approval_email.alternatives[0]
        self.assertEqual(content_type, "text/html")
        self.assertIn("AIST Security Intelligence Platform", approval_html)
        self.assertIn("Sign in with Google", approval_html)
        self.assertIn(reverse("google_access_start"), approval_html)
        self.assertNotIn('<img src=x onerror="alert(1)">', approval_html)
        self.assertIn("&lt;img", approval_html)
        self.assertNotIn("This link expires", approval_html)
        self.assertNotIn("set-password", approval_email.body)

    def test_google_password_reset_and_invite_reactivation_are_rejected(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        service = OrganizationMembershipService(self.org, self.admin)
        with self.assertRaisesMessage(ValidationError, "Google sign-in"):
            service.reset_password(user_id=user.pk)
        OrganizationMembershipService(self.org, self.admin).remove_member(user_id=user.pk)
        user.is_active = False
        user.save()
        result = add_user(actor=self.admin, organization=self.org, proposal=Invitation(email=user.email, role_id=Roles.Reader.value))
        self.assertTrue(Invitation.objects.filter(pk=result.invitation_id, email=user.email.lower()).exists())
        with self.assertRaisesMessage(ValidationError, "disabled"):
            service.assign_member(user, role_id=Roles.Reader.value)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(Product_Type_Member.objects.filter(user=user).exists())

    def test_cannot_disable_own_password_by_preparing_own_account(self):
        with self.assertRaisesMessage(ValueError, "another administrator"):
            prepare_account(self.admin, actor=self.admin, organization=self.org)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.has_usable_password())

    def test_email_allowlist_accepts_only_selected_email_case_insensitively(self):
        self.org.google_login_mode = GoogleLoginMode.EMAILS
        self.org.google_allowed_emails = [self.identity.email.upper()]
        self.org.save()
        application = submit_request(self.identity, self.org.pk)
        self.assertEqual(application.organization, self.org)
        with self.assertRaises(PermissionDenied):
            submit_request(GoogleIdentity("not-listed", "someone@example.test", "example.test"), self.org.pk)

    def test_closing_requests_does_not_reopen_rejected_identity(self):
        application = submit_request(self.identity, self.org.pk)
        reject_request(application.pk, actor=self.admin)
        self.org.google_accept_requests = False
        self.org.save()
        with self.assertRaises(PermissionDenied):
            submit_request(self.identity, self.org.pk)
        application.refresh_from_db()
        self.assertEqual(application.status, GoogleRequestStatus.REJECTED)

    @override_settings(PUBLIC_BASE_URL="https://portal.example.test", SITE_URL="http://internal.example.test")
    def test_approval_notification_contains_only_google_login_link(self):
        application = submit_request(self.identity, self.org.pk)
        with self.captureOnCommitCallbacks(execute=True):
            approve_request(application.pk, actor=self.admin, approval=GoogleApproval(organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.identity.email])
        self.assertIn(reverse("google_access_start"), mail.outbox[0].body)
        self.assertIn("https://portal.example.test/auth/google/", mail.outbox[0].body)
        self.assertNotIn("internal.example.test", mail.outbox[0].body)
        self.assertNotIn("set-password", mail.outbox[0].body)

    def test_email_actions_follow_each_deployment_with_a_separate_shared_logo(self):
        application = submit_request(self.identity, self.org.pk)
        user = approve_request(application.pk, actor=self.admin, approval=GoogleApproval(
            organization=self.org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        logo = "https://brand.example.test/static/aist/logo.jpg"
        for origin in ("https://localhost:8443", "https://aist.internal", "https://demo.example.test"):
            with self.subTest(origin=origin), override_settings(
                PUBLIC_BASE_URL=origin, SITE_URL=origin, AIST_EMAIL_LOGO_URL=logo,
            ):
                mail.outbox.clear()
                notify_request(application)
                notify_approval(user)
                for message, route in zip(mail.outbox, ("google_access_requests", "google_access_start"), strict=True):
                    html = message.alternatives[0].content
                    action = origin + reverse(route)
                    self.assertIn(action, message.body)
                    self.assertIn(f'href="{action}"', html)
                    self.assertIn(f'src="{logo}"', html)
                    self.assertNotIn('href="https://brand.example.test', html)
