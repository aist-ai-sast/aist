import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Product_Type_Member, Role
from rest_framework.exceptions import ValidationError

from aist.authz.policy import Action, queryset_for_action
from aist.members.invitations import add_user
from aist.members.service import OrganizationMembershipService
from aist.models import AISTProject, Invitation, Organization, ProjectAccessDenial
from aist.models.google_access import GoogleAccessRequest, GoogleRequestStatus
from aist.models.invitations import ProjectAccessGrant
from aist.models.organizations import GoogleLoginMode
from aist.sso.decisions import GoogleAccessMode, GoogleApproval
from aist.sso.identity import GoogleIdentity
from aist.sso.service import approve_request, submit_request
from aist.test.test_org_members_api import OrgMembersApiBase

User = get_user_model()


@override_settings(AIST_GOOGLE_CLIENT_ID="test-client", AIST_GOOGLE_CLIENT_SECRET="test-secret")  # noqa: S106
class GooglePermissionTests(OrgMembersApiBase):
    def setUp(self):
        super().setUp()
        self.org_a.google_login_mode = GoogleLoginMode.ANY
        self.org_a.google_accept_requests = True
        self.org_a.save()
        self.application = submit_request(GoogleIdentity("google-new", "applicant@gmail.com"), self.org_a.pk)

    def test_approved_account_uses_existing_edit_page_and_membership_api(self):
        user = approve_request(self.application.pk, actor=self.superuser, approval=GoogleApproval(
            organization=self.org_a, access=GoogleAccessMode.FULL, role_id=Roles.Writer.value,
        ))
        self.client.force_login(self.superuser)
        edit_url = reverse("edit_user", args=[user.pk])
        page = self.client.get(edit_url)
        self.assertContains(page, 'id="aist-user-access-root"')
        self.assertContains(page, 'name="is_superuser"')
        self.assertContains(page, 'name="email"')
        self.assertContains(page, '"org_member_project_grants_url"')
        self.assertContains(page, f'"organizationId": {self.org_a.pk}')
        self.assertContains(page, "aist/js/user-access.js?v=")
        decision = self.client.get(reverse("google_access_review", args=[self.application.pk]))
        self.assertContains(decision, f"{edit_url}#aist-user-access-root")
        api = self._client(self.superuser)
        detail = reverse("aist_api:org_member_detail", kwargs={"org_id": self.org_a.pk, "user_id": user.pk})
        response = api.patch(detail, {"role_id": Roles.Reader.value}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Product_Type_Member.objects.get(user=user, product_type=self.pt_a).role_id, Roles.Reader.value)

    def test_organization_owner_cannot_open_platform_user_editor(self):
        self.client.force_login(self.owner_a)
        response = self.client.get(reverse("edit_user", args=[self.reader_a.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, 'id="aist-user-access-root"', status_code=403)

    def test_request_paging_validates_size_and_renders_shared_select(self):
        self.client.force_login(self.superuser)
        url = reverse("google_access_requests")
        response = self.client.get(url, {"page_size": "50"})
        self.assertEqual(response.context["applications"].paginator.per_page, 50)
        self.assertEqual(list(response.context["applications"]), [self.application])
        self.assertContains(response, 'name="page_size"')
        self.assertContains(response, "aistEnhanceSelect")
        self.assertNotContains(response, 'id="page_size"')
        for invalid in ("bad", "0", "-1", "999999"):
            with self.subTest(size=invalid):
                response = self.client.get(url, {"page_size": invalid})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["paging"].errors)
                self.assertEqual(list(response.context["applications"]), [])

    def test_admin_reviews_without_deciding_request(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("google_access_review", args=[self.application.pk]))
        self.assertContains(response, 'id="aist-user-access-root"')
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, GoogleRequestStatus.PENDING)
        self.assertIsNone(self.application.decided_at)
        self.assertIsNone(self.application.decided_by_id)
        self.assertFalse(User.objects.filter(email=self.application.email).exists())

    def test_restricted_approval_reuses_project_grant_boundary(self):
        user = approve_request(self.application.pk, actor=self.superuser, approval=GoogleApproval(organization=self.org_a, access=GoogleAccessMode.RESTRICTED, project_grants=(ProjectAccessGrant(self.proj_a1.pk, Roles.Writer.value),)))
        visible = queryset_for_action(resource=AISTProject, action=Action.PRODUCT_READ, user=user)
        self.assertQuerySetEqual(visible, [self.proj_a1], ordered=False)
        writable = queryset_for_action(resource=AISTProject, action=Action.FINDING_EDIT, user=user)
        self.assertQuerySetEqual(writable, [self.proj_a1], ordered=False)

    def test_foreign_project_rejected_and_no_account_or_partial_membership_created(self):
        with self.assertRaises(ValidationError):
            approve_request(self.application.pk, actor=self.superuser, approval=GoogleApproval(organization=self.org_a, access=GoogleAccessMode.RESTRICTED, project_grants=(ProjectAccessGrant(self.proj_b1.pk, Roles.Writer.value),)))
        self.assertFalse(User.objects.filter(email=self.application.email).exists())
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, GoogleRequestStatus.PENDING)

    def test_admin_form_does_not_accept_foreign_project(self):
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("google_access_review", args=[self.application.pk]), {
            "decision": "approve", "organization": self.org_a.pk, "access": "restricted",
            "project_grants": json.dumps([{"project_id": self.proj_b1.pk, "role_id": Roles.Writer.value}]),
        })
        self.assertContains(response, "Project does not belong")
        self.assertFalse(User.objects.filter(email=self.application.email).exists())

    def test_new_applicant_cannot_be_approved_without_an_access_assignment(self):
        approval = GoogleApproval(organization=self.org_a, access=GoogleAccessMode.KEEP)
        with self.assertRaisesMessage(ValueError, "Select an access level"):
            approve_request(self.application.pk, actor=self.superuser, approval=approval)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, GoogleRequestStatus.PENDING)
        self.assertFalse(User.objects.filter(email=self.application.email).exists())

    def test_keep_approval_preserves_memberships_project_grants_and_denials(self):
        service = OrganizationMembershipService(self.org_a, self.superuser)
        service.grant_project(user_id=self.reader_a.pk, project_id=self.proj_a1.pk, role_id=Roles.Reader.value)
        service.revoke_project(user_id=self.reader_a.pk, project_id=self.proj_a2.pk)
        OrganizationMembershipService(self.org_b, self.superuser).assign_member(self.reader_a, role_id=Roles.Reader.value)
        application = submit_request(GoogleIdentity("existing-member-subject", self.reader_a.email), self.org_a.pk)
        memberships = list(Product_Type_Member.objects.filter(user=self.reader_a).values_list("product_type_id", "role_id"))
        grants = list(Product_Member.objects.filter(user=self.reader_a).values_list("product_id", "role_id"))
        denials = list(ProjectAccessDenial.objects.filter(user=self.reader_a).values_list("project_id", flat=True))
        user = approve_request(application.pk, actor=self.superuser, approval=GoogleApproval(
            organization=self.org_a, access=GoogleAccessMode.KEEP, link_existing=True,
        ))
        self.assertEqual(user.pk, self.reader_a.pk)
        self.assertFalse(user.is_superuser)
        self.assertCountEqual(memberships, Product_Type_Member.objects.filter(user=user).values_list("product_type_id", "role_id"))
        self.assertCountEqual(grants, Product_Member.objects.filter(user=user).values_list("product_id", "role_id"))
        self.assertCountEqual(denials, ProjectAccessDenial.objects.filter(user=user).values_list("project_id", flat=True))
        self.assertCountEqual(queryset_for_action(resource=AISTProject, action=Action.PRODUCT_READ, user=user), [self.proj_a1, self.proj_b1])


@override_settings(AIST_GOOGLE_CLIENT_ID="test-client", AIST_GOOGLE_CLIENT_SECRET="test-secret")  # noqa: S106
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class GoogleDecisionRaceTests(TransactionTestCase):
    def test_concurrent_sign_ins_reopen_deleted_users_request_and_notify_once(self):
        admin = User.objects.create_superuser("reopen-admin", "admin@example.test", "pass")
        org = Organization.objects.create(name="Reopen race org", google_login_mode=GoogleLoginMode.ANY)
        Role.objects.get_or_create(pk=Roles.Reader.value, defaults={"name": "Reader"})
        identity = GoogleIdentity("reopen-subject", "returning@gmail.com")
        application = submit_request(identity, organization_id=None)
        user = approve_request(application.pk, actor=admin, approval=GoogleApproval(
            organization=org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
        ))
        user.delete()
        barrier = Barrier(2, timeout=10)

        def request_again():
            try:
                barrier.wait()
                return submit_request(identity, organization_id=None).pk
            finally:
                connections.close_all()

        with patch("aist.sso.service.notify_request") as notify, ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(request_again) for _ in range(2)]
            self.assertEqual([future.result(timeout=20) for future in futures], [application.pk, application.pk])
        notify.assert_called_once()
        application.refresh_from_db()
        self.assertEqual(application.status, GoogleRequestStatus.PENDING)
        self.assertIsNone(application.user_id)
        self.assertIsNone(application.organization_id)
        self.assertFalse(User.objects.filter(email=identity.email).exists())

    def test_invitation_and_google_approval_can_commit_without_deadlock(self):
        admin = User.objects.create_superuser("invite-admin", "admin@example.test", "pass")
        org = Organization.objects.create(name="Invite race org", google_login_mode=GoogleLoginMode.ANY, google_accept_requests=True)
        org.ensure_product_type()
        Role.objects.get_or_create(pk=Roles.Reader.value, defaults={"name": "Reader"})
        application = submit_request(GoogleIdentity("invite-race-subject", "race-invite@gmail.com"), org.pk)
        barrier = Barrier(2, timeout=10)

        def attempt(operation):
            try:
                barrier.wait()
                operation()
            except (ValueError, ValidationError):
                return False
            else:
                return True
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            invitation = pool.submit(attempt, lambda: add_user(actor=admin, organization=org, proposal=Invitation(email=application.email, role_id=Roles.Reader.value)))
            approval = pool.submit(attempt, lambda: approve_request(application.pk, actor=admin, approval=GoogleApproval(
                organization=org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value,
            )))
            self.assertCountEqual([invitation.result(timeout=20), approval.result(timeout=20)], [True, False])
        self.assertEqual(User.objects.filter(email=application.email).count() + org.invitations.count(), 1)

    def test_concurrent_approvals_commit_only_one_decision_and_one_identity(self):
        admin = User.objects.create_superuser("admin-race", "admin@example.test", "pass")
        org = Organization.objects.create(name="Race org", google_login_mode=GoogleLoginMode.ANY, google_accept_requests=True)
        org.ensure_product_type()
        Role.objects.get_or_create(pk=Roles.Reader.value, defaults={"name": "Reader"})
        application = submit_request(GoogleIdentity("race-subject", "race@gmail.com"), org.pk)
        barrier = Barrier(2, timeout=10)

        def approve():
            try:
                barrier.wait()
                try:
                    user = approve_request(application.pk, actor=admin, approval=GoogleApproval(organization=org, access=GoogleAccessMode.FULL, role_id=Roles.Reader.value))
                except ValueError as exc:
                    return str(exc)
                return user.pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(approve), pool.submit(approve)]
            results = [future.result(timeout=20) for future in futures]
        self.assertEqual(sum(isinstance(result, int) for result in results), 1)
        self.assertIn("This request is already decided.", results)
        self.assertEqual(User.objects.filter(email="race@gmail.com").count(), 1)
        self.assertEqual(SocialAccount.objects.filter(uid="race-subject").count(), 1)
        self.assertEqual(GoogleAccessRequest.objects.get(pk=application.pk).status, GoogleRequestStatus.APPROVED)
