from datetime import timedelta
from urllib.parse import urlsplit

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Product_Type_Member

from aist.models import GoogleAccountPolicy, Invitation, OrgMemberAccessScope, ProjectAccessDenial
from aist.test.test_org_members_api import OrgMembersApiBase, invitation_link, profile_data

User = get_user_model()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class InvitationTests(OrgMembersApiBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.address = "invited@example.test"
        self.owner = self._client(self.owner_a)
        self.list_url = reverse("aist_api:org_invitations", args=[self.org_a.pk])
        self.entry = reverse("accept_invitation")
        self.password = {"method": "password", "new_password1": "Secure.E2E.Fixture12", "new_password2": "Secure.E2E.Fixture12"}

    def invite(self, email=None, *, client=None, organization=None):
        with self.captureOnCommitCallbacks(execute=True):
            result = (client or self.owner).post(self._members_url(organization or self.org_a), {
                "email": email or self.address, "role_id": Roles.Reader.value,
            }, format="json")
        self.assertEqual(result.status_code, 201)
        return Invitation.objects.get(pk=result.json()["invitation_id"])

    def link(self):
        message = mail.outbox[-1]
        link = invitation_link(message)
        self.assertIn(link, message.alternatives[0].content)
        self.assertNotIn("set-password", message.body)
        return urlsplit(link).fragment

    @override_settings(AIST_INVITATION_DAYS=2)
    def test_resend_rotates_link_and_only_one_password_can_be_set(self):
        invitation = self.invite()
        self.assertAlmostEqual((invitation.expires_at - invitation.created).total_seconds(), 172800, delta=5)
        token = self.link()
        self.assertContains(self.client.get(self.entry), "Checking invitation")
        self.assertContains(self.client.post(self.entry, {"token": token}), self.address)
        self.assertFalse(User.objects.filter(email=self.address).exists())
        with self.captureOnCommitCallbacks(execute=True):
            result = self.owner.post(self.list_url, {"action": "resend", "invitation_id": invitation.pk, "revision": 1}, format="json")
        self.assertEqual(result.status_code, 204)
        self.assertEqual(self.client.post(self.entry, {**self.password, "token": token}).status_code, 403)
        data = {**self.password, "token": self.link(), "email": "different@example.test"}
        self.assertContains(self.client.post(self.entry, {**data, "new_password2": "different"}), 'role="alert"')
        self.assertFalse(User.objects.filter(email=self.address).exists())
        self.assertContains(self.client.post(self.entry, data), "Your account is ready")
        self.assertEqual(self.client.post(self.entry, data).status_code, 403)
        self.assertFalse(User.objects.filter(email=data["email"]).exists())
        self.assertTrue(User.objects.get(email=self.address).check_password(data["new_password1"]))

    def test_scoped_list_sort_and_revocation(self):
        record = self.invite()
        token = self.link()
        self.invite("alex@example.test")
        records = self.owner.get(self.list_url, {"ordering": "email", "status": "pending"}).json()
        self.assertEqual([row["email"] for row in records["results"]], ["alex@example.test", self.address])
        other_url = reverse("aist_api:org_invitations", args=[self.org_b.pk])
        data = {"action": "revoke", "invitation_id": record.pk, "revision": 1}
        self.assertEqual(self._client(self.owner_b).post(other_url, data, format="json").status_code, 400)
        self.assertEqual(self.owner.get(other_url).status_code, 404)
        self.assertEqual(self.owner.post(self.list_url, data, format="json").status_code, 204)
        self.assertEqual(self.client.post(self.entry, {**self.password, "token": token}).status_code, 403)

    def test_a_second_organization_invitation_stays_open_for_the_new_account(self):
        self.invite()
        token = self.link()
        other = self._client(self.owner_b)
        self.invite(client=other, organization=self.org_b)
        other_token = self.link()
        self.assertContains(self.client.post(self.entry, {"token": token, **self.password}), "Your account is ready")
        user = User.objects.get(email=self.address)
        self.assertEqual(self.owner.get(self.list_url).json()["results"][0]["decided_by"], user.username)
        self.assertEqual(Invitation.objects.get(organization=self.org_b).status, Invitation.Status.PENDING)

        signed_out = Client().post(self.entry, {"token": other_token})
        self.assertContains(signed_out, "Sign in to accept")
        self.client.force_login(user)
        self.assertContains(self.client.post(self.entry, {"token": other_token, "decision": "join"}), "You joined Org B")
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_b, user=user).exists())

    def test_an_account_without_an_email_is_asked_to_sign_out(self):
        self.invite("addressee@example.test")
        token = self.link()
        nameless = User.objects.create_user("nameless-account", "")
        self.client.force_login(nameless)

        response = self.client.post(self.entry, {"token": token, "decision": "join"})

        self.assertContains(response, "Sign out and continue")

    def test_the_invitee_may_decline_and_another_account_is_asked_to_sign_out(self):
        self.invite(self.owner_b.email)
        token = self.link()
        self.client.force_login(self.reader_a)
        other = self.client.post(self.entry, {"token": token, "decision": "join"})
        self.assertContains(other, "Sign out and continue")
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())

        signed_out = self.client.post(self.entry, {"token": token, "decision": "sign_out"})
        self.assertContains(signed_out, "Sign in to accept")
        self.client.force_login(self.owner_b)
        self.assertContains(self.client.post(self.entry, {"token": token, "decision": "decline"}), "Invitation declined")
        self.assertEqual(Invitation.objects.get(email=self.owner_b.email).status, Invitation.Status.DECLINED)
        self.assertContains(self.client.post(self.entry, {"token": token}), "unavailable", status_code=403)
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())

    def test_lost_authority_and_expiry_do_not_grant_access(self):
        record = self.invite()
        token = self.link()
        Product_Type_Member.objects.filter(user=self.owner_a).update(role=self.role_reader)
        self.assertEqual(self.client.post(self.entry, {**self.password, "token": token}).status_code, 403)
        record.expires_at = timezone.now() - timedelta(minutes=1)
        record.save()
        self.assertContains(self.client.post(self.entry, {"token": token}), "expired", status_code=403)
        self.assertFalse(User.objects.filter(email=self.address).exists())

    def test_only_platform_admin_can_invite_superuser_and_client_cannot_see_it(self):
        url = reverse("admin_invite_platform")
        self.client.force_login(self.owner_a)
        self.assertEqual(self.client.post(url, {"email": self.address}, content_type="application/json").status_code, 403)
        self.client.force_login(self.superuser)
        response = self.client.post(self._members_url(self.org_a), {
            "email": self.address, "is_superuser": True, "role_id": Roles.Owner.value,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {"email": self.address}, content_type="application/json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get(self.list_url).json()["count"], 0)
        self.assertEqual(self.client.get(reverse("admin_invitation_data")).json()["count"], 1)
        data = {"token": self.link(), **self.password}
        self.assertContains(self.client.post(self.entry, data), "Sign out and continue")
        self.assertContains(Client().post(self.entry, data), "Your account is ready")
        self.assertTrue(User.objects.get(email=self.address).is_superuser)

    def test_admin_directory_and_profile_update_preserve_credentials(self):
        self.client.force_login(self.superuser)
        self.assertContains(self.client.get(reverse("users")), '"mode": "directory"')
        self.assertNotContains(self.client.get(reverse("add_user")), 'name="password"')
        self.assertEqual(self.client.post(reverse("add_user"), {"username": "bypass"}).status_code, 405)
        self.assertEqual(self.client.post("/aist-admin/api/v2/users/", {"username": "bypass"}).status_code, 403)
        url = reverse("view_user", args=[self.reader_a.pk])
        initial = self.client.get(url)
        self.assertContains(initial, 'name="email"')
        self.assertContains(initial, "View account history")
        self.assertContains(initial, reverse("edit_user_permissions", args=[self.reader_a.pk]))
        self.assertContains(initial, "Date joined")
        data = profile_data(initial, self.reader_a, email=self.address, is_superuser="on")
        self.assertContains(self.client.post(url, data), "Confirm the email change")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {**data, "confirm_email": "on"})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertCountEqual([item.to[0] for item in mail.outbox], [self.reader_a.email, self.address])
        updated = User.objects.get(pk=self.reader_a.pk)
        self.assertEqual(updated.password, self.reader_a.password)
        self.assertTrue(updated.is_superuser)
        self.assertEqual(updated.email, self.address)

    def test_restricted_invitation_details_and_admin_assign_by_id(self):
        response = self.owner.post(self._members_url(self.org_a), {
            "email": self.address, "project_grants": [{"project_id": self.proj_a1.pk, "role_id": Roles.Writer.value}],
        }, format="json")
        self.assertEqual(response.status_code, 201)
        grant = self.owner.get(self.list_url).json()["results"][0]["project_grants"][0]
        self.assertEqual(grant["name"], self.proj_a1.product.name)
        url = self._member_url(self.org_a, self.owner_b)
        self.assertEqual(self.owner.post(url, {"role_id": Roles.Reader.value}, format="json").status_code, 403)
        self.assertEqual(self._client(self.superuser).post(url, {"role_id": Roles.Reader.value}, format="json").status_code, 204)
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())
        self.assertFalse(Invitation.objects.filter(email=self.owner_b.email).exists())

    def test_address_change_cancels_pending_credentials(self):
        self.invite()
        token = self.link()
        GoogleAccountPolicy.objects.create(user=self.reader_a, organization=self.org_a, link_email=self.reader_a.email,
                                           link_expires_at=timezone.now() + timedelta(hours=1), prepared_by=self.superuser)
        self.client.force_login(self.superuser)
        url = reverse("view_user", args=[self.reader_a.pk])
        data = profile_data(self.client.get(url), self.reader_a, email=self.address, confirm_email="on")
        self.assertRedirects(self.client.post(url, data), url, fetch_redirect_response=False)
        self.assertFalse(GoogleAccountPolicy.objects.filter(user=self.reader_a).exists())
        self.assertEqual(Invitation.objects.get(email=self.address).status, Invitation.Status.REVOKED)
        self.assertNotContains(Client().post(self.entry, {"token": token}), self.address, status_code=403)
        self.assertEqual(Client().post(self.entry, {"token": token, **self.password}).status_code, 403)

    def test_history_retains_each_link_and_decision(self):
        record = self.invite()
        for revision, action in [(1, "resend"), (2, "revoke")]:
            response = self.owner.post(self.list_url, {
                "invitation_id": record.pk, "revision": revision, "action": action,
            }, format="json")
            self.assertEqual(response.status_code, 204)
        history = apps.get_model("aist", "InvitationEvent").objects.filter(pgh_obj=record)
        self.assertTrue(history.filter(revision=1, invited_by_id=self.owner_a.pk, status="pending").exists())
        self.assertTrue(history.filter(revision=2, status="pending").exists())
        self.assertTrue(history.filter(revision=2, status="revoked", decided_by_id=self.owner_a.pk).exists())

    def test_project_denial_hides_grants_and_blocks_new_assignments_and_acceptance(self):
        grant = {"project_id": self.proj_a1.pk, "role_id": Roles.Writer.value}
        payload = {"email": self.address, "project_grants": [grant]}
        url = self._members_url(self.org_a)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.owner.post(url, payload, format="json").status_code, 201)
        token = self.link()
        ProjectAccessDenial.objects.create(user=self.owner_a, project=self.proj_a1)
        row = self.owner.get(self.list_url).json()["results"][0]
        self.assertEqual(row["project_grants"], [])
        self.assertNotIn("resend", row["allowed_actions"])
        self.assertEqual(self.owner.post(url, {**payload, "email": self.owner_b.email}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.entry, {"token": token, **self.password}).status_code, 409)
        self.assertFalse(User.objects.filter(email=self.address).exists())
        OrgMemberAccessScope.objects.create(user=self.maintainer_a, organization=self.org_a, restricted=True)
        manager = self._client(self.maintainer_a)
        self.assertEqual(manager.get(self.list_url).json()["results"][0]["project_grants"], [])
        self.assertEqual(manager.post(url, {**payload, "email": "elsewhere@example.test"}, format="json").status_code, 400)

    def test_maintainer_cannot_change_self_or_remove_owner_or_resend_owner_invitation(self):
        manager = self._client(self.maintainer_a)
        url = self._members_url(self.org_a)
        members = {member["user_id"]: member for member in manager.get(url).json()}
        self.assertNotIn("change_role", members[self.maintainer_a.pk]["allowed_actions"])
        self.assertNotIn("remove", members[self.owner_a.pk]["allowed_actions"])
        self.owner.post(url, {"email": self.address, "role_id": Roles.Owner.value}, format="json")
        self.assertNotIn("resend", manager.get(self.list_url).json()["results"][0]["allowed_actions"])

    def test_restricted_manager_cannot_restore_their_own_access(self):
        scope = OrgMemberAccessScope.objects.create(user=self.maintainer_a, organization=self.org_a, restricted=True)
        manager = self._client(self.maintainer_a)
        row = next(m for m in manager.get(self._members_url(self.org_a)).json() if m["user_id"] == self.maintainer_a.pk)
        self.assertNotIn("reset_access", row["allowed_actions"])
        self.assertEqual(manager.post(self._reset_access_url(self.org_a, self.maintainer_a)).status_code, 403)
        scope.refresh_from_db()
        self.assertTrue(scope.restricted)

    def test_project_owner_survives_bulk_reset_or_removal_by_maintainer(self):
        OrgMemberAccessScope.objects.create(user=self.reader_a, organization=self.org_a, restricted=True)
        grant = self.owner.post(self._grants_url(self.org_a, self.reader_a), {
            "project_id": self.proj_a1.pk, "role_id": Roles.Owner.value,
        }, format="json")
        self.assertIn(grant.status_code, (200, 201))
        manager = self._client(self.maintainer_a)
        row = next(m for m in manager.get(self._members_url(self.org_a)).json() if m["user_id"] == self.reader_a.pk)
        options = manager.get(reverse("aist_api:org_member_options", args=[self.org_a.pk]), {"user_id": self.reader_a.pk}).json()
        project = next(item for item in options["projects"] if item["id"] == self.proj_a1.pk)
        self.assertNotIn("project_operate", project["allowed_actions"])
        self.assertNotIn("remove", row["allowed_actions"])
        self.assertNotIn("reset_access", row["allowed_actions"])
        self.assertEqual(manager.post(self._reset_access_url(self.org_a, self.reader_a)).status_code, 403)
        self.assertEqual(manager.delete(self._member_url(self.org_a, self.reader_a)).status_code, 403)
        self.assertTrue(Product_Type_Member.objects.filter(user=self.reader_a, product_type=self.pt_a, role=self.role_reader).exists())
        self.assertTrue(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product, role=self.role_owner).exists())
