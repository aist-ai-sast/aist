"""
API tests for organization member & per-project access management.

The matrix deliberately concentrates on ACCESS-VIOLATION scenarios: cross-org
grants, granting to non-members, management by non-managers, Owner-role
escalation, the last-owner guard, and idempotency under concurrent edits.
Invitation delivery uses the Django test outbox.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import caches
from django.db import connections, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from dojo.authorization.roles_permissions import Permissions, Roles
from dojo.models import (
    Product,
    Product_Member,
    Product_Type,
    Product_Type_Member,
    Role,
    SLA_Configuration,
)
from rest_framework.test import APIClient

from aist.authz.members import MembershipPolicy
from aist.members.service import OrganizationMembershipService
from aist.models import (
    AISTApiToken,
    AISTProject,
    ApiTokenScope,
    Invitation,
    Organization,
    OrgMemberAccessScope,
    OrgMembershipAction,
    OrgMembershipHistory,
    ProjectAccessDenial,
)
from aist.queries import get_authorized_aist_products
from aist.test.project_fixtures import grant_group_membership
from aist.utils.cache import QUEUE_CACHE_ALIAS

User = get_user_model()

EMAIL_PATCH = "aist.members.service.send_set_password_email"


def invitation_link(message):
    return next(line for line in message.body.splitlines() if urlsplit(line).path == reverse("accept_invitation"))


def profile_data(response, user, **changes):
    data = {"username": user.username, "email": user.email, "is_active": "on", **changes}
    for field in response.context["contact"]:
        if field.value() is not None and field.value() is not False and not field.field.disabled:
            data[field.name] = field.value()
    return data


class OrgMembersApiBase(TestCase):
    def setUp(self):
        self.sla = SLA_Configuration.objects.create(name="SLA")
        self.role_reader, _ = Role.objects.get_or_create(id=Roles.Reader, defaults={"name": "Reader"})
        self.role_writer, _ = Role.objects.get_or_create(id=Roles.Writer, defaults={"name": "Writer"})
        self.role_maintainer, _ = Role.objects.get_or_create(id=Roles.Maintainer, defaults={"name": "Maintainer"})
        self.role_owner, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})

        self.pt_a = Product_Type.objects.create(name="Org A")
        self.org_a = Organization.objects.create(name="Org A", product_type=self.pt_a)
        self.proj_a1 = self._project("A1", self.pt_a)
        self.proj_a2 = self._project("A2", self.pt_a)

        self.pt_b = Product_Type.objects.create(name="Org B")
        self.org_b = Organization.objects.create(name="Org B", product_type=self.pt_b)
        self.proj_b1 = self._project("B1", self.pt_b)

        self.owner_a = self._member("owner_a", self.pt_a, self.role_owner)
        self.maintainer_a = self._member("maintainer_a", self.pt_a, self.role_maintainer)
        self.reader_a = self._member("reader_a", self.pt_a, self.role_reader)
        self.owner_b = self._member("owner_b", self.pt_b, self.role_owner)
        self.outsider = self._user("outsider")
        self.superuser = User.objects.create_superuser("root", "root@example.com", "pass")

    # -- fixtures --------------------------------------------------------

    def _activate(self, response):
        message = next(item for item in reversed(mail.outbox) if response.json()["email"] in item.to)
        token = urlsplit(invitation_link(message)).fragment
        result = self.client.post(reverse("accept_invitation"), {
            "token": token, "method": "password", "new_password1": "Vibrant.2026.Fixture", "new_password2": "Vibrant.2026.Fixture",
        })
        self.assertContains(result, "Your account is ready")
        return User.objects.get(email=response.json()["email"])

    def _project(self, name, prod_type) -> AISTProject:
        product = Product.objects.create(
            name=name, description="d", prod_type=prod_type, sla_configuration_id=self.sla.id,
        )
        return AISTProject.objects.create(
            product=product, supported_languages=["python"], compilable=False, profile={},
        )

    def _user(self, username):
        return User.objects.create_user(username, f"{username}@example.com", "pass")

    def _member(self, username, prod_type, role):
        user = self._user(username)
        Product_Type_Member.objects.create(product_type=prod_type, user=user, role=role)
        return user

    def _client(self, user) -> APIClient:
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    # -- url helpers -----------------------------------------------------

    def _members_url(self, org):
        return reverse("aist_api:org_member_list_create", kwargs={"org_id": org.id})

    def _member_url(self, org, user):
        return reverse("aist_api:org_member_detail", kwargs={"org_id": org.id, "user_id": user.id})

    def _reset_url(self, org, user):
        return reverse("aist_api:org_member_reset_password", kwargs={"org_id": org.id, "user_id": user.id})

    def _reset_access_url(self, org, user):
        return reverse("aist_api:org_member_reset_access", kwargs={"org_id": org.id, "user_id": user.id})

    def _grants_url(self, org, user):
        return reverse(
            "aist_api:org_member_project_grant_list_create",
            kwargs={"org_id": org.id, "user_id": user.id},
        )

    def _grant_detail_url(self, org, user, project):
        return reverse(
            "aist_api:org_member_project_grant_detail",
            kwargs={"org_id": org.id, "user_id": user.id, "project_id": project.id},
        )


class ManagementGateTests(OrgMembersApiBase):
    def test_reader_cannot_list_members(self):
        resp = self._client(self.reader_a).get(self._members_url(self.org_a))
        self.assertEqual(resp.status_code, 404)

    def test_maintainer_can_list_members(self):
        resp = self._client(self.maintainer_a).get(self._members_url(self.org_a))
        self.assertEqual(resp.status_code, 200)

    def test_outsider_cannot_list_members(self):
        resp = self._client(self.outsider).get(self._members_url(self.org_a))
        self.assertEqual(resp.status_code, 404)

    def test_owner_cannot_manage_other_org(self):
        resp = self._client(self.owner_a).get(self._members_url(self.org_b))
        self.assertEqual(resp.status_code, 404)

    def test_superuser_can_manage_any_org(self):
        resp = self._client(self.superuser).get(self._members_url(self.org_b))
        self.assertEqual(resp.status_code, 200)

    def test_list_marks_full_and_restricted(self):
        # "restricted" is the explicit OrgMemberAccessScope flag, not implied
        # by grant presence — a bare Product_Member grant alone is now a
        # legitimate per-project downgrade for a full member (see
        # test_full_member_grant_capped_at_org_role).
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_reader)
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        resp = self._client(self.owner_a).get(self._members_url(self.org_a))
        by_user = {m["user_id"]: m for m in resp.json()}
        self.assertEqual(by_user[self.owner_a.id]["membership_type"], "full")
        self.assertEqual(by_user[self.reader_a.id]["membership_type"], "restricted")
        self.assertIsNone(by_user[self.reader_a.id]["role_id"])
        self.assertEqual(by_user[self.reader_a.id]["role_name"], "Selected projects only")
        # A user with no org membership never appears, even with a stray grant.
        self.assertNotIn(self.outsider.id, by_user)

    def test_reader_cannot_list_project_grants(self):
        resp = self._client(self.reader_a).get(self._grants_url(self.org_a, self.owner_a))
        self.assertEqual(resp.status_code, 404)

    def test_reader_cannot_create_project_grant(self):
        resp = self._client(self.reader_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_reader_cannot_delete_project_grant(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        resp = self._client(self.reader_a).delete(self._grant_detail_url(self.org_a, self.reader_a, self.proj_a1))
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_list_reports_token_indicator_without_secret(self):
        AISTApiToken.issue(
            user=self.reader_a, organization=self.org_a, name="ci", scope=ApiTokenScope.READ_ONLY,
        )
        resp = self._client(self.owner_a).get(self._members_url(self.org_a))
        row = next(m for m in resp.json() if m["user_id"] == self.reader_a.id)
        self.assertTrue(row["has_token"])
        self.assertEqual(row["token_count"], 1)
        self.assertNotIn("token", row)
        owner_row = next(m for m in resp.json() if m["user_id"] == self.owner_a.id)
        self.assertFalse(owner_row["has_token"])


class InviteTests(OrgMembersApiBase):
    def test_invite_new_full_member_sends_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._client(self.owner_a).post(self._members_url(self.org_a), {
                "email": "new@example.com", "role_id": Roles.Reader.value,
            }, format="json")
        self.assertIn("invitation_id", response.json())
        self.assertFalse(User.objects.filter(email="new@example.com").exists())
        self.assertEqual(Invitation.objects.get(email="new@example.com").delivery, "sent")
        user = self._activate(response)
        self.assertTrue(user.has_usable_password())
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_a, user=user).exists())

    def test_an_existing_account_is_invited_and_joins_only_after_accepting(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {"email": self.owner_b.email, "role_id": Roles.Reader.value},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        self.assertIn("invitation_id", resp.json())
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())
        token = urlsplit(invitation_link(mail.outbox[-1])).fragment

        self.client.force_login(self.owner_b)
        self.assertContains(self.client.post(reverse("accept_invitation"), {"token": token}), "Join")
        joined = self.client.post(reverse("accept_invitation"), {"token": token, "decision": "join"})

        self.assertContains(joined, "You joined Org A")
        member = Product_Type_Member.objects.get(product_type=self.pt_a, user=self.owner_b)
        self.assertEqual(member.role_id, Roles.Reader.value)

    def test_an_existing_member_of_the_organization_is_refused(self):
        response = self._client(self.owner_a).post(
            self._members_url(self.org_a), {"email": self.reader_a.email, "role_id": Roles.Reader.value}, format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Invitation.objects.filter(email=self.reader_a.email).exists())

    def test_removing_the_last_membership_keeps_the_account_active_and_reinvitable(self):
        client = self._client(self.owner_a)
        self.assertEqual(client.delete(self._member_url(self.org_a, self.reader_a)).status_code, 204)
        self.reader_a.refresh_from_db()
        self.assertTrue(self.reader_a.is_active)
        self.assertFalse(Product_Type_Member.objects.filter(user=self.reader_a).exists())
        response = client.post(self._members_url(self.org_a), {"email": self.reader_a.email, "role_id": Roles.Reader.value}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertIn("invitation_id", response.json())

    def test_removal_does_not_deactivate_orphaned_superuser(self):
        # Superuser access doesn't derive from org membership — losing their
        # last org membership must never lock them out of everything else.
        Product_Type_Member.objects.create(product_type=self.pt_a, user=self.superuser, role=self.role_owner)
        self._client(self.owner_a).delete(self._member_url(self.org_a, self.superuser))
        self.superuser.refresh_from_db()
        self.assertTrue(self.superuser.is_active)

    def test_removal_does_not_deactivate_member_of_another_org(self):
        Product_Type_Member.objects.create(product_type=self.pt_a, user=self.owner_b, role=self.role_reader)
        self._client(self.owner_a).delete(self._member_url(self.org_a, self.owner_b))
        self.owner_b.refresh_from_db()
        self.assertTrue(self.owner_b.is_active)
        self.assertTrue(
            Product_Type_Member.objects.filter(product_type=self.pt_b, user=self.owner_b).exists(),
        )

    def test_invite_restricted_member_with_grants(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {
                    "email": "restricted@example.com",
                    "project_grants": [{"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}],
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        user = self._activate(resp)
        # Restricted member is STILL an org member (baseline Reader) — membership
        # is required — plus the per-project grant that narrows their access.
        membership = Product_Type_Member.objects.get(product_type=self.pt_a, user=user)
        self.assertEqual(membership.role_id, Roles.Reader.value)
        self.assertTrue(Product_Member.objects.filter(user=user, product=self.proj_a1.product).exists())

    def test_invite_requires_exactly_one_of_role_or_grants(self):
        both = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": "x@example.com", "role_id": Roles.Reader.value,
             "project_grants": [{"project_id": self.proj_a1.id, "role_id": Roles.Reader.value}]},
            format="json",
        )
        self.assertEqual(both.status_code, 400)
        neither = self._client(self.owner_a).post(
            self._members_url(self.org_a), {"email": "y@example.com"}, format="json",
        )
        self.assertEqual(neither.status_code, 400)

    def test_invite_invalid_email_rejected(self):
        resp = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": "not-an-email", "role_id": Roles.Reader.value},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_maintainer_cannot_invite_owner(self):
        resp = self._client(self.maintainer_a).post(
            self._members_url(self.org_a),
            {"email": "boss@example.com", "role_id": Roles.Owner.value},
            format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_owner_can_invite_owner(self):
        resp = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": "boss@example.com", "role_id": Roles.Owner.value},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

    def test_invite_rejects_privileged_extra_fields(self):
        resp = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {
                "email": "massassign@example.com",
                "role_id": Roles.Reader.value,
                "is_superuser": True,
                "organization": self.org_b.id,
                "product_type": self.pt_b.id,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Invitation.objects.exists())

    def test_the_answer_does_not_reveal_whether_an_account_exists(self):
        never_seen_before = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": "definitely-new@example.com", "role_id": Roles.Reader.value},
            format="json",
        )
        already_exists_elsewhere = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": self.owner_b.email, "role_id": Roles.Reader.value},
            format="json",
        )
        self.assertEqual((never_seen_before.status_code, already_exists_elsewhere.status_code), (201, 201))
        for response in (never_seen_before, already_exists_elsewhere):
            self.assertEqual(set(response.json()), {"email", "invitation_id"})
            self.assertIn("invitation_id", response.json())
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())

    def test_a_platform_administrator_never_becomes_an_organization_member(self):
        with self.captureOnCommitCallbacks(execute=True):
            invited = self._client(self.owner_a).post(
                self._members_url(self.org_a), {"email": self.superuser.email, "role_id": Roles.Reader.value}, format="json",
            )
        self.assertEqual(invited.status_code, 201)
        token = urlsplit(invitation_link(mail.outbox[-1])).fragment

        assigned = self._client(self.superuser).post(
            self._member_url(self.org_a, self.superuser), {"role_id": Roles.Reader.value}, format="json",
        )
        self.client.force_login(self.superuser)
        joined = self.client.post(reverse("accept_invitation"), {"token": token, "decision": "join"})

        self.assertEqual(assigned.status_code, 400)
        self.assertContains(joined, "platform administrator cannot be an organization member", status_code=409)
        self.assertFalse(Product_Type_Member.objects.filter(user=self.superuser).exists())

    def test_promoting_a_member_to_platform_administrator_ends_their_memberships(self):
        Product_Member.objects.create(product=self.proj_a1.product, user=self.reader_a, role=self.role_writer)
        admin_client = Client()
        admin_client.force_login(self.superuser)
        url = reverse("view_user", args=[self.reader_a.pk])

        admin_client.post(url, profile_data(admin_client.get(url), self.reader_a, is_superuser="on"))

        self.reader_a.refresh_from_db()
        self.assertTrue(self.reader_a.is_superuser)
        self.assertFalse(Product_Type_Member.objects.filter(user=self.reader_a).exists())
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a).exists())
        listed = self._client(self.owner_a).get(self._members_url(self.org_a)).json()
        self.assertNotIn(self.reader_a.pk, [row["user_id"] for row in listed])

    def test_a_platform_administrator_left_with_a_membership_is_not_an_organization_member(self):
        Product_Type_Member.objects.create(product_type=self.pt_a, user=self.superuser, role=self.role_reader)

        listed = self._client(self.owner_a).get(self._members_url(self.org_a)).json()
        changed = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.superuser), {"role_id": Roles.Owner.value}, format="json",
        )

        self.assertNotIn(self.superuser.pk, [row["user_id"] for row in listed])
        self.assertEqual(changed.status_code, 400)
        self.assertIn("not an organization-level member", str(changed.json()))
        self.assertEqual(
            Product_Type_Member.objects.get(product_type=self.pt_a, user=self.superuser).role_id, self.role_reader.id,
        )

    def test_resending_uses_the_same_email_budget_as_new_invitations(self):
        caches[QUEUE_CACHE_ALIAS].clear()
        client = self._client(self.owner_a)
        invitation = client.post(self._members_url(self.org_a), {
            "email": "retry@example.com", "role_id": Roles.Reader.value,
        }, format="json").json()["invitation_id"]
        for index in range(25):
            response = client.post(self._members_url(self.org_a), {
                "email": f"bulk-{index}@example.com", "role_id": Roles.Reader.value,
            }, format="json")
            if response.status_code == 429:
                break
        response = client.post(reverse("aist_api:org_invitations", args=[self.org_a.pk]), {
            "invitation_id": invitation, "revision": 1, "action": "resend",
        }, format="json")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(Invitation.objects.get(pk=invitation).revision, 1)

    def test_api_importer_role_cannot_be_assigned_on_invite(self):
        resp = self._client(self.owner_a).post(
            self._members_url(self.org_a),
            {"email": "api-importer@example.com", "role_id": Roles.API_Importer.value},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(User.objects.filter(email="api-importer@example.com").exists())
        self.assertFalse(Invitation.objects.filter(email="api-importer@example.com").exists())


class RoleChangeTests(OrgMembersApiBase):
    def test_owner_changes_reader_to_writer(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.reader_a),
            {"role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        member = Product_Type_Member.objects.get(product_type=self.pt_a, user=self.reader_a)
        self.assertEqual(member.role_id, Roles.Writer.value)

    def test_maintainer_cannot_promote_to_owner(self):
        resp = self._client(self.maintainer_a).patch(
            self._member_url(self.org_a, self.reader_a),
            {"role_id": Roles.Owner.value}, format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_maintainer_cannot_demote_existing_owner(self):
        # Owner-protection: editing an existing Owner needs Add_Owner (which a
        # Maintainer lacks) even when demoting, not only when promoting.
        second_owner = self._member("owner_a2", self.pt_a, self.role_owner)
        resp = self._client(self.maintainer_a).patch(
            self._member_url(self.org_a, second_owner),
            {"role_id": Roles.Maintainer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(
            Product_Type_Member.objects.get(product_type=self.pt_a, user=second_owner).role_id,
            Roles.Owner.value,
        )

    def test_cannot_demote_last_owner(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.owner_a),
            {"role_id": Roles.Maintainer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_owner_cannot_change_own_role_even_when_another_owner_exists(self):
        self._member("owner_a2", self.pt_a, self.role_owner)
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.owner_a),
            {"role_id": Roles.Maintainer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            Product_Type_Member.objects.get(product_type=self.pt_a, user=self.owner_a).role_id,
            Roles.Owner.value,
        )

    def test_api_importer_role_cannot_be_assigned_to_member(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.reader_a),
            {"role_id": Roles.API_Importer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            Product_Type_Member.objects.get(product_type=self.pt_a, user=self.reader_a).role_id,
            Roles.Reader.value,
        )

    def test_can_demote_owner_when_another_exists(self):
        second = self._member("owner_a2", self.pt_a, self.role_owner)
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, second),
            {"role_id": Roles.Maintainer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 200)

    def test_change_role_of_non_member_rejected(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.outsider),
            {"role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_change_role_missing_field_rejected(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.reader_a), {}, format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_change_role_ignores_privileged_extra_fields(self):
        # AISTMemberRoleSerializer only has role_id — extra keys like
        # is_superuser must be silently dropped, never interpreted.
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.reader_a),
            {"role_id": Roles.Writer.value, "is_superuser": True}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.reader_a.refresh_from_db()
        self.assertFalse(self.reader_a.is_superuser)


class RemoveMemberTests(OrgMembersApiBase):
    def test_direct_removal_cannot_expose_projects_through_an_inherited_role(self):
        user = self.maintainer_a
        Product_Type_Member.objects.create(product_type=self.pt_b, user=user, role=self.role_reader)
        grant_group_membership(user=user, product_type=self.pt_a, role=self.role_maintainer)
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=user, restricted=True)
        manager = self._client(user)
        for client in (manager, self._client(self.owner_a)):
            row = next(m for m in client.get(self._members_url(self.org_a)).json() if m["user_id"] == user.pk)
            self.assertNotIn("remove", row["allowed_actions"])
            self.assertEqual(client.delete(self._member_url(self.org_a, user)).status_code, 403)
        visible = get_authorized_aist_products(Permissions.Product_View, user=user)
        self.assertFalse(visible.filter(prod_type=self.pt_a).exists())
        self.assertTrue(visible.filter(pk=self.proj_b1.product_id).exists())
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_a, user=user).exists())

        owner = self._client(self.owner_b)
        self.assertEqual(owner.delete(self._member_url(self.org_b, user)).status_code, 204)
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_b, user=user).exists())

    def test_remove_full_member_clears_all_access(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        ProjectAccessDenial.objects.create(user=self.reader_a, project=self.proj_a2)
        token, _raw = AISTApiToken.issue(
            user=self.reader_a,
            organization=self.org_a,
            name="org-a-token",
            scope=ApiTokenScope.READ_ONLY,
        )
        resp = self._client(self.owner_a).delete(self._member_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.reader_a).exists())
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product__prod_type=self.pt_a).exists())
        self.assertFalse(ProjectAccessDenial.objects.filter(user=self.reader_a, project=self.proj_a2).exists())
        token.refresh_from_db()
        self.assertIsNotNone(token.revoked_at)

    def test_remove_restricted_member(self):
        # Restricted member = org member (reader_a) + a per-project grant.
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        resp = self._client(self.owner_a).delete(self._member_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.reader_a).exists())
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_cannot_remove_last_owner(self):
        resp = self._client(self.owner_a).delete(self._member_url(self.org_a, self.owner_a))
        self.assertEqual(resp.status_code, 400)

    def test_maintainer_cannot_remove_existing_owner(self):
        # Owner-protection: a Maintainer lacks Add_Owner and must not evict an
        # Owner, even when another Owner remains.
        second_owner = self._member("owner_a2", self.pt_a, self.role_owner)
        resp = self._client(self.maintainer_a).delete(self._member_url(self.org_a, second_owner))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(
            Product_Type_Member.objects.filter(product_type=self.pt_a, user=second_owner).exists(),
        )

    def test_remove_does_not_touch_other_org(self):
        # owner_b is a member of both orgs (restricted in A, member of B).
        Product_Type_Member.objects.create(product_type=self.pt_a, user=self.owner_b, role=self.role_reader)
        Product_Member.objects.create(user=self.owner_b, product=self.proj_a1.product, role=self.role_reader)
        Product_Member.objects.create(user=self.owner_b, product=self.proj_b1.product, role=self.role_writer)
        self._client(self.owner_a).delete(self._member_url(self.org_a, self.owner_b))
        # Org A access removed; org B membership and grants untouched.
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.owner_b).exists())
        self.assertFalse(Product_Member.objects.filter(user=self.owner_b, product=self.proj_a1.product).exists())
        self.assertTrue(Product_Member.objects.filter(user=self.owner_b, product=self.proj_b1.product).exists())
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_b, user=self.owner_b).exists())


class MemberOptionsTests(OrgMembersApiBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("aist_api:org_member_options", args=[self.org_a.pk])

    def test_removal_invalidates_a_pending_resource_lookup(self):
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_reader)
        lookup = get_authorized_aist_products(Permissions.Product_View, user=self.reader_a)
        self.assertEqual(list(lookup.all()), [self.proj_a1.product])
        self.assertEqual(self._client(self.owner_a).delete(self._member_url(self.org_a, self.reader_a)).status_code, 204)
        self.assertEqual(list(lookup), [])

    def test_revoked_override_is_not_inherited_by_a_pending_lookup(self):
        lookup = get_authorized_aist_products(Permissions.Finding_Edit, user=self.maintainer_a)
        self.assertIn(self.proj_a1.product, lookup.all())
        revoke = self._grant_detail_url(self.org_a, self.maintainer_a, self.proj_a1)
        self.assertEqual(self._client(self.owner_a).delete(revoke).status_code, 204)
        self.assertEqual(list(lookup), [self.proj_a2.product])

    def test_maintainer_cannot_reduce_an_inherited_project_owner(self):
        client = self._client(self.maintainer_a)
        project = self.proj_a1
        member = self.owner_a
        options = client.get(self.url, {"user_id": member.pk}).data["projects"]
        row = next(item for item in options if item["id"] == project.pk)
        self.assertEqual(row["role_id"], Roles.Owner)
        with self.subTest(operation="options"):
            self.assertEqual(row["allowed_actions"], [])
            self.assertEqual(row["role_ids"], [])
        with self.subTest(operation="downgrade"):
            result = client.post(self._grants_url(self.org_a, member), {
                "project_id": project.pk, "role_id": Roles.Reader.value,
            }, format="json")
            self.assertEqual(result.status_code, 403)
        with self.subTest(operation="deny"):
            self.assertEqual(client.delete(self._grant_detail_url(self.org_a, member, project)).status_code, 403)
        self.assertTrue(get_authorized_aist_products(Permissions.Product_Member_Add_Owner, user=member).filter(pk=project.product_id).exists())

    def test_organization_owner_with_project_downgrade_can_only_grant_owner_on_the_other_project(self):
        Product_Member.objects.create(user=self.owner_a, product=self.proj_a1.product, role=self.role_maintainer)
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        client = self._client(self.owner_a)
        first, second = client.get(self.url, {"user_id": self.reader_a.pk}).data["projects"]
        self.assertNotIn(Roles.Owner, first["role_ids"])
        self.assertIn(Roles.Owner, second["role_ids"])
        url = self._grants_url(self.org_a, self.reader_a)
        for project, expected in [(self.proj_a1, 403), (self.proj_a2, 200)]:
            response = client.post(url, {"project_id": project.pk, "role_id": Roles.Owner.value}, format="json")
            self.assertEqual(response.status_code, expected)
        self.assertEqual(list(Product_Member.objects.filter(user=self.reader_a).values_list("product_id", "role_id")),
                         [(self.proj_a2.product_id, Roles.Owner)])

    def test_invitation_choices_follow_manager_project_scope(self):
        ProjectAccessDenial.objects.create(user=self.maintainer_a, project=self.proj_a2)
        response = self._client(self.maintainer_a).get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["role_ids"], [Roles.Reader, Roles.Writer, Roles.Maintainer])
        self.assertEqual(response.data["default_role_id"], Roles.Reader)
        self.assertEqual([p["id"] for p in response.data["projects"]], [self.proj_a1.pk])
        self.assertNotIn(Roles.Owner, response.data["projects"][0]["role_ids"])
        self.assertEqual(self._client(self.reader_a).get(self.url).status_code, 404)
        self.assertEqual(self._client(self.owner_b).get(self.url).status_code, 404)
        self.assertEqual(self._client(self.owner_a).get(self.url, {"user_id": self.owner_b.pk}).status_code, 400)

    def test_full_member_choices_match_access_and_write_cap(self):
        manager = self._client(self.owner_a)
        ProjectAccessDenial.objects.create(user=self.reader_a, project=self.proj_a2)
        options = manager.get(self.url, {"user_id": self.reader_a.pk}).data
        first, second = options["projects"]
        self.assertEqual(first["role_id"], Roles.Reader)
        self.assertIsNone(second["role_id"])
        self.assertEqual(first["role_ids"], [Roles.Reader])
        self.assertEqual(second["role_ids"], [Roles.Reader])
        self.assertIn(Roles.Owner, options["role_ids"])

    def test_group_role_is_visible_until_an_explicit_override_applies(self):
        grant_group_membership(user=self.reader_a, product_type=self.pt_a, role=self.role_writer)
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a2.product, role=self.role_reader)
        options = self._client(self.owner_a).get(self.url, {"user_id": self.reader_a.pk}).data
        first, second = options["projects"]
        self.assertEqual(first["role_id"], Roles.Writer)
        self.assertEqual(second["role_id"], Roles.Reader)
        products = get_authorized_aist_products(Permissions.Finding_Edit, user=self.reader_a)
        self.assertEqual(list(products), [self.proj_a1.product])

    def test_restricted_member_requires_explicit_reset_and_protects_owner_grants(self):
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_owner)
        manager = self._client(self.maintainer_a)
        first, second = manager.get(self.url, {"user_id": self.reader_a.pk}).data["projects"]
        self.assertEqual(first["role_id"], Roles.Owner)
        self.assertEqual(first["allowed_actions"], [])
        self.assertIn("project_operate", second["allowed_actions"])
        self.assertIn(Roles.Maintainer, second["role_ids"])
        members = manager.get(self._members_url(self.org_a)).data
        actions = next(row["allowed_actions"] for row in members if row["user_id"] == self.reader_a.pk)
        self.assertNotIn("reset_access", actions)
        self.assertNotIn("change_role", actions)
        self.assertNotIn("remove", actions)
        response = manager.patch(self._member_url(self.org_a, self.reader_a), {"role_id": Roles.Writer.value}, format="json")
        self.assertEqual(response.status_code, 400)


class ProjectGrantTests(OrgMembersApiBase):
    def test_cannot_grant_cross_org_project(self):
        resp = self._client(self.owner_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_b1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product=self.proj_b1.product).exists())

    def test_grant_to_non_member_rejected(self):
        resp = self._client(self.owner_a).post(
            self._grants_url(self.org_a, self.outsider),
            {"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_grant_to_member_succeeds(self):
        # Grant is above reader_a's org-wide Reader role, so — per the new
        # "project role can only be ≤ org role" cap for full members — this
        # scenario only makes sense for a restricted (allow-list) member.
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        resp = self._client(self.owner_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_grant_is_idempotent_and_updates_role(self):
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        url = self._grants_url(self.org_a, self.reader_a)
        self._client(self.owner_a).post(url, {"project_id": self.proj_a1.id, "role_id": Roles.Reader.value}, format="json")
        self._client(self.owner_a).post(url, {"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}, format="json")
        grants = Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product)
        self.assertEqual(grants.count(), 1)
        self.assertEqual(grants.first().role_id, Roles.Writer.value)

    def test_maintainer_cannot_grant_owner_role(self):
        # Restricted, so the cap doesn't pre-empt the Add_Owner permission
        # check this test actually targets.
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        resp = self._client(self.maintainer_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Owner.value}, format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_full_member_grant_capped_at_org_role(self):
        # New rule: a full member's per-project role can never exceed their
        # org-wide role — granting higher is a 400, not a silent elevation.
        resp = self._client(self.owner_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_restricted_member_grant_exempt_from_cap(self):
        # Restricted members have no meaningful org-wide role to cap against
        # — grants are their only real access, any role is legitimate.
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        resp = self._client(self.owner_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Owner.value}, format="json",
        )
        self.assertEqual(resp.status_code, 200)

    def test_maintainer_cannot_overwrite_existing_owner_grant(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_owner)
        resp = self._client(self.maintainer_a).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_a1.id, "role_id": Roles.Reader.value}, format="json",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(
            Product_Member.objects.get(user=self.reader_a, product=self.proj_a1.product).role_id,
            Roles.Owner.value,
        )

    def test_maintainer_cannot_revoke_owner_grant(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_owner)
        resp = self._client(self.maintainer_a).delete(
            self._grant_detail_url(self.org_a, self.reader_a, self.proj_a1),
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(
            Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists(),
        )

    def test_revoke_grant(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        resp = self._client(self.owner_a).delete(self._grant_detail_url(self.org_a, self.reader_a, self.proj_a1))
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product=self.proj_a1.product).exists())

    def test_superuser_grant_still_validates_org_boundary(self):
        # Superuser bypasses the management gate but the belongs-to-org rule in
        # the serializer/service still runs.
        resp = self._client(self.superuser).post(
            self._grants_url(self.org_a, self.reader_a),
            {"project_id": self.proj_b1.id, "role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_revoking_every_project_from_a_full_member_leaves_them_with_no_access(self):
        # THE regression test for the original reported bug: reader_a starts
        # as a full member (org role, zero project grants). Setting every org
        # project to "No access" in the UI fires a revoke call per project —
        # each one used to be a no-op against Product_Member (there was never
        # a row to delete), so membership silently stayed unaffected and the
        # member kept access to every project at their org-wide role. Now
        # each revoke records an explicit per-project denial instead — the
        # member stays "full" (denying every project individually must NOT
        # narrow them to allow-list mode; see the one-project variant below),
        # but ends up with zero actual access since every project is denied.
        client = self._client(self.owner_a)
        for project in (self.proj_a1, self.proj_a2):
            resp = client.delete(self._grant_detail_url(self.org_a, self.reader_a, project))
            self.assertEqual(resp.status_code, 204)

        members = {m["user_id"]: m for m in client.get(self._members_url(self.org_a)).json()}
        self.assertEqual(members[self.reader_a.id]["membership_type"], "full")
        self.assertEqual(members[self.reader_a.id]["project_grants"], [])
        self.assertEqual(
            set(members[self.reader_a.id]["denied_project_ids"]), {self.proj_a1.id, self.proj_a2.id},
        )

        authorized = get_authorized_aist_products(Permissions.Product_View, user=self.reader_a)
        self.assertFalse(authorized.filter(prod_type=self.pt_a).exists())

    def test_revoking_one_project_from_a_full_member_does_not_affect_others(self):
        # The bug reported after the previous fix: denying ONE project must
        # leave every other, untouched project visible at the org-wide role.
        client = self._client(self.owner_a)
        resp = client.delete(self._grant_detail_url(self.org_a, self.reader_a, self.proj_a1))
        self.assertEqual(resp.status_code, 204)

        members = {m["user_id"]: m for m in client.get(self._members_url(self.org_a)).json()}
        self.assertEqual(members[self.reader_a.id]["membership_type"], "full")
        self.assertEqual(members[self.reader_a.id]["denied_project_ids"], [self.proj_a1.id])

        authorized = get_authorized_aist_products(Permissions.Product_View, user=self.reader_a)
        self.assertFalse(authorized.filter(pk=self.proj_a1.product_id).exists())
        self.assertTrue(authorized.filter(pk=self.proj_a2.product_id).exists())


class ResetAccessTests(OrgMembersApiBase):
    def test_reset_to_full_access_clears_restriction_and_grants(self):
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)

        resp = self._client(self.owner_a).post(self._reset_access_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 200)

        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product__prod_type=self.pt_a).exists())
        members = {m["user_id"]: m for m in self._client(self.owner_a).get(self._members_url(self.org_a)).json()}
        self.assertEqual(members[self.reader_a.id]["membership_type"], "full")

        authorized = get_authorized_aist_products(Permissions.Product_View, user=self.reader_a)
        self.assertTrue(authorized.filter(pk=self.proj_a1.product_id).exists())
        self.assertTrue(authorized.filter(pk=self.proj_a2.product_id).exists())

    def test_reset_access_rejected_for_non_manager(self):
        resp = self._client(self.reader_a).post(self._reset_access_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 404)

    def test_a_maintainer_cannot_reset_overrides_on_a_project_it_does_not_manage(self):
        ProjectAccessDenial.objects.create(user=self.maintainer_a, project=self.proj_a1)
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        grant = Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)
        manager = self._client(self.maintainer_a)

        members = manager.get(self._members_url(self.org_a)).data
        actions = next(row["allowed_actions"] for row in members if row["user_id"] == self.reader_a.pk)
        resp = manager.post(self._reset_access_url(self.org_a, self.reader_a))

        self.assertNotIn("reset_access", actions)
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Product_Member.objects.filter(pk=grant.pk).exists())
        self.assertTrue(OrgMemberAccessScope.objects.filter(organization=self.org_a, user=self.reader_a, restricted=True).exists())

    def test_a_maintainer_who_manages_every_overridden_project_resets_access(self):
        OrgMemberAccessScope.objects.create(organization=self.org_a, user=self.reader_a, restricted=True)
        Product_Member.objects.create(user=self.reader_a, product=self.proj_a1.product, role=self.role_writer)

        resp = self._client(self.maintainer_a).post(self._reset_access_url(self.org_a, self.reader_a))

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Product_Member.objects.filter(user=self.reader_a, product__prod_type=self.pt_a).exists())

    def test_reset_access_for_non_member_rejected(self):
        resp = self._client(self.owner_a).post(self._reset_access_url(self.org_a, self.outsider))
        self.assertEqual(resp.status_code, 400)


class InviteRestrictedMemberScopeTests(OrgMembersApiBase):
    def test_invite_restricted_member_persists_restricted_flag(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {
                    "email": "new.restricted@example.com",
                    "project_grants": [{"project_id": self.proj_a1.id, "role_id": Roles.Writer.value}],
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        user_id = self._activate(resp).pk
        self.assertTrue(
            OrgMemberAccessScope.objects.get(organization=self.org_a, user_id=user_id).restricted,
        )

        # Revoking the only grant must leave them with zero access, not fall
        # back to full org access, exactly like the reader_a regression above.
        new_user = User.objects.get(pk=user_id)
        self._client(self.owner_a).delete(self._grant_detail_url(self.org_a, new_user, self.proj_a1))
        authorized = get_authorized_aist_products(Permissions.Product_View, user=new_user)
        self.assertFalse(authorized.filter(prod_type=self.pt_a).exists())


class ResetPasswordTests(OrgMembersApiBase):
    @patch(EMAIL_PATCH)
    def test_reset_member_sends_email(self, mock_email):
        resp = self._client(self.owner_a).post(self._reset_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 200)
        mock_email.assert_called_once()

    @patch(EMAIL_PATCH)
    def test_reset_non_member_rejected(self, mock_email):
        resp = self._client(self.owner_a).post(self._reset_url(self.org_a, self.outsider))
        self.assertEqual(resp.status_code, 400)
        mock_email.assert_not_called()

    def test_invite_email_failure_leaves_retryable_record_without_access(self):
        with patch("aist.members.invitations.send_action_email", side_effect=OSError), self.captureOnCommitCallbacks(execute=True):
            response = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {"email": "rollback@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Invitation.objects.get().delivery, "failed")
        self.assertFalse(User.objects.filter(email="rollback@example.com").exists())
        self.assertFalse(
            Product_Type_Member.objects.filter(product_type=self.pt_a, user__email="rollback@example.com").exists(),
        )


class MultiOrgAdminTests(OrgMembersApiBase):

    """
    Every admin fixture in the classes above (owner_a, owner_b, ...) manages
    exactly ONE org. These tests build a single real admin who manages TWO
    organizations (possibly with a different role in each) and check that
    every mutation stays correctly scoped to the org named in the URL — never
    bleeding into, or being blocked by, the admin's role in the other org.
    """

    def setUp(self):
        super().setUp()
        # owner_a is made an Owner of org_b too — one real admin, two orgs.
        Product_Type_Member.objects.create(product_type=self.pt_b, user=self.owner_a, role=self.role_owner)

    def test_admin_of_two_orgs_can_invite_into_each_independently(self):
        client = self._client(self.owner_a)
        with self.captureOnCommitCallbacks(execute=True):
            resp_a = client.post(
                self._members_url(self.org_a),
                {"email": "new-a@example.com", "role_id": Roles.Reader.value}, format="json",
            )
            resp_b = client.post(
                self._members_url(self.org_b),
                {"email": "new-b@example.com", "role_id": Roles.Reader.value}, format="json",
            )
        self.assertEqual(resp_a.status_code, 201)
        self.assertEqual(resp_b.status_code, 201)
        new_a = self._activate(resp_a)
        new_b = self._activate(resp_b)
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_a, user=new_a).exists())
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_b, user=new_a).exists())
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_b, user=new_b).exists())
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=new_b).exists())

    def test_role_change_in_one_org_does_not_touch_the_other_org(self):
        # owner_b is Owner of org_b only; add them to org_a as a plain Reader
        # too, so ONE user now has two different roles in two orgs.
        Product_Type_Member.objects.create(product_type=self.pt_a, user=self.owner_b, role=self.role_reader)

        client = self._client(self.owner_a)
        resp = client.patch(
            self._member_url(self.org_a, self.owner_b),
            {"role_id": Roles.Writer.value}, format="json",
        )
        self.assertEqual(resp.status_code, 200)

        org_a_membership = Product_Type_Member.objects.get(product_type=self.pt_a, user=self.owner_b)
        org_b_membership = Product_Type_Member.objects.get(product_type=self.pt_b, user=self.owner_b)
        self.assertEqual(org_a_membership.role_id, Roles.Writer.value)
        self.assertEqual(org_b_membership.role_id, Roles.Owner.value, "org_b's role must be untouched")

    def test_owner_of_org_a_only_still_cannot_manage_org_b(self):
        # Sanity check the inverse: being Owner of org_a (and ONLY org_a, this
        # time using the unmodified maintainer_a fixture) must not leak into
        # org_b management, matching test_owner_cannot_manage_other_org above
        # but re-asserted here alongside the genuinely-multi-org admin tests.
        resp = self._client(self.maintainer_a).get(self._members_url(self.org_b))
        self.assertEqual(resp.status_code, 404)

    def test_removing_member_from_org_a_leaves_their_org_b_membership_intact(self):
        # reader_a is a plain member of org_a; also add them to org_b.
        Product_Type_Member.objects.create(product_type=self.pt_b, user=self.reader_a, role=self.role_reader)

        resp = self._client(self.owner_a).delete(self._member_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 204)

        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt_a, user=self.reader_a).exists())
        self.assertTrue(Product_Type_Member.objects.filter(product_type=self.pt_b, user=self.reader_a).exists())
        self.reader_a.refresh_from_db()
        self.assertTrue(self.reader_a.is_active, "still a member of org_b — must not be deactivated")


class LastOwnerRaceTests(TransactionTestCase):

    """
    Real-thread concurrency regression for MembershipPolicy's
    last-owner guard. Uses TransactionTestCase (not
    TestCase) because the two removal requests need real, independently
    committing transactions on separate DB connections — TestCase's wrapping
    transaction would prevent that.
    """

    def setUp(self):
        self.role_owner, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        self.pt = Product_Type.objects.create(name="Race Org")
        self.org = Organization.objects.create(name="Race Org", product_type=self.pt)
        self.owner1 = User.objects.create_user("race_owner1", "race_owner1@example.com", "pass")
        self.owner2 = User.objects.create_user("race_owner2", "race_owner2@example.com", "pass")
        Product_Type_Member.objects.create(product_type=self.pt, user=self.owner1, role=self.role_owner)
        Product_Type_Member.objects.create(product_type=self.pt, user=self.owner2, role=self.role_owner)

    def test_concurrent_removal_of_last_two_owners_leaves_at_least_one(self):
        owner1_id = self.owner1.id
        owner2_id = self.owner2.id
        ready = threading.Event()
        release = threading.Event()
        original_guard = MembershipPolicy._lock_owners

        def synchronized_guard(self, member):
            # Runs the REAL guard (real select_for_update lock against real
            # Postgres) first, then — only for the thread removing owner1 —
            # holds the still-open transaction open until the test signals,
            # forcing thread2's own select_for_update to genuinely block on
            # the row lock instead of racing to read stale state.
            result = original_guard(self, member)
            if member.user_id == owner1_id:
                ready.set()
                release.wait(timeout=5)
            return result

        results = {}

        def remove(user_id, actor, key):
            client = APIClient()
            client.force_authenticate(user=actor)
            url = reverse("aist_api:org_member_detail", kwargs={"org_id": self.org.id, "user_id": user_id})
            results[key] = client.delete(url).status_code
            connections.close_all()

        with patch.object(MembershipPolicy, "_lock_owners", synchronized_guard):
            t1 = threading.Thread(target=remove, args=(owner1_id, self.owner1, "t1"))
            t1.start()
            self.assertTrue(ready.wait(timeout=5), "t1 did not reach the guard in time")

            t2 = threading.Thread(target=remove, args=(owner2_id, self.owner2, "t2"))
            t2.start()
            t2.join(timeout=2)
            self.assertTrue(t2.is_alive(), "t2 should still be blocked on the row lock held by t1")

            release.set()
            t1.join(timeout=5)
            t2.join(timeout=5)

        statuses = sorted([results.get("t1"), results.get("t2")])
        # Exactly one removal succeeds; the other is correctly rejected once
        # it sees the post-commit state — never both succeeding, which would
        # leave the organization with zero Owners.
        self.assertEqual(statuses, [204, 400])
        remaining_owners = Product_Type_Member.objects.filter(
            product_type=self.pt, role_id=Roles.Owner.value,
        ).count()
        self.assertGreaterEqual(remaining_owners, 1)


class InviteRaceTests(TransactionTestCase):

    """Concurrent proposals for one address and separate organizations."""

    def setUp(self):
        self.role_reader, _ = Role.objects.get_or_create(id=Roles.Reader, defaults={"name": "Reader"})
        self.role_owner, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        self.pt_x = Product_Type.objects.create(name="Race Org X")
        self.org_x = Organization.objects.create(name="Race Org X", product_type=self.pt_x)
        self.pt_y = Product_Type.objects.create(name="Race Org Y")
        self.org_y = Organization.objects.create(name="Race Org Y", product_type=self.pt_y)
        self.owner_x = User.objects.create_user("race_owner_x", "race_owner_x@example.com", "pass")
        self.owner_y = User.objects.create_user("race_owner_y", "race_owner_y@example.com", "pass")
        Product_Type_Member.objects.create(product_type=self.pt_x, user=self.owner_x, role=self.role_owner)
        Product_Type_Member.objects.create(product_type=self.pt_y, user=self.owner_y, role=self.role_owner)

    def _concurrent_membership_changes(self, user, *, add_in_y):
        barrier = threading.Barrier(2, timeout=10)

        def change(owner, org, add):
            try:
                client = APIClient()
                client.force_authenticate(user=owner)
                barrier.wait()
                if add:
                    return client.post(reverse("aist_api:org_member_list_create", args=[org.pk]), {
                        "email": user.email, "role_id": Roles.Reader.value,
                    }, format="json").status_code
                return client.delete(reverse("aist_api:org_member_detail", args=[org.pk, user.pk])).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(change, self.owner_x, self.org_x, add=False)
            second = pool.submit(change, self.owner_y, self.org_y, add=add_in_y)
            self.assertEqual(first.result(timeout=20), 204)
            return second.result(timeout=20)

    def test_final_removals_in_different_organizations_keep_the_account_active(self):
        user = User.objects.create_user("shared", "shared@example.test", "pass")
        for product_type in (self.pt_x, self.pt_y):
            Product_Type_Member.objects.create(product_type=product_type, user=user, role=self.role_reader)
        self.assertEqual(self._concurrent_membership_changes(user, add_in_y=False), 204)
        user.refresh_from_db()
        self.assertFalse(Product_Type_Member.objects.filter(user=user).exists())
        self.assertTrue(user.is_active)

    def test_last_removal_and_a_concurrent_invitation_leave_an_active_invitee(self):
        user = User.objects.create_user("transfer", "transfer@example.test", "pass")
        Product_Type_Member.objects.create(product_type=self.pt_x, user=user, role=self.role_reader)
        self.assertEqual(self._concurrent_membership_changes(user, add_in_y=True), 201)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertFalse(Product_Type_Member.objects.filter(user=user).exists())
        self.assertTrue(Invitation.objects.filter(email=user.email, organization=self.org_y, status=Invitation.Status.PENDING).exists())

    def test_concurrent_invites_for_same_new_email_stay_scoped(self):
        barrier = threading.Barrier(2)
        results = {}

        def invite(org, owner, key):
            barrier.wait(timeout=5)
            client = APIClient()
            client.force_authenticate(user=owner)
            resp = client.post(
                reverse("aist_api:org_member_list_create", kwargs={"org_id": org.id}),
                {"email": "race@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
            results[key] = resp.status_code
            connections.close_all()

        t1 = threading.Thread(target=invite, args=(self.org_x, self.owner_x, "x"))
        t2 = threading.Thread(target=invite, args=(self.org_y, self.owner_y, "y"))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertEqual(results.get("x"), 201)
        self.assertEqual(results.get("y"), 201)
        self.assertFalse(User.objects.filter(email__iexact="race@example.com").exists())
        self.assertCountEqual(Invitation.objects.filter(email="race@example.com").values_list("organization_id", flat=True), [self.org_x.pk, self.org_y.pk])


class GrantRevokeRaceTests(TransactionTestCase):

    """
    Concurrent grant and revoke calls for the same member and project must
    never leave both a Product_Member grant and a ProjectAccessDenial.
    """

    def setUp(self):
        self.role_owner, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        self.role_writer, _ = Role.objects.get_or_create(id=Roles.Writer, defaults={"name": "Writer"})
        self.sla = SLA_Configuration.objects.create(name="SLA-race-grant")
        self.pt = Product_Type.objects.create(name="Race Grant Org")
        self.org = Organization.objects.create(name="Race Grant Org", product_type=self.pt)
        product = Product.objects.create(
            name="RaceProj", description="d", prod_type=self.pt, sla_configuration_id=self.sla.id,
        )
        self.project = AISTProject.objects.create(
            product=product, supported_languages=["python"], compilable=False, profile={},
        )
        self.actor = User.objects.create_user("race_grant_actor", "race_grant_actor@example.com", "pass")
        self.target = User.objects.create_user("race_grant_target", "race_grant_target@example.com", "pass")
        # Owner org role for the target so the new "project role capped at
        # org role" rule never rejects the Writer grant this test performs —
        # concurrency is what's under test here, not the cap.
        Product_Type_Member.objects.create(product_type=self.pt, user=self.actor, role=self.role_owner)
        Product_Type_Member.objects.create(product_type=self.pt, user=self.target, role=self.role_owner)

    def test_removing_member_while_reset_waits_leaves_no_access_scope(self):
        waiting = threading.Event()
        OrgMemberAccessScope.objects.create(organization=self.org, user=self.target, restricted=True)
        original_lock = OrganizationMembershipService._lock_user

        def signal_lock(*args, **kwargs):
            waiting.set()
            return original_lock(*args, **kwargs)

        def reset():
            client = APIClient()
            client.force_authenticate(user=self.actor)
            try:
                url = reverse("aist_api:org_member_reset_access", kwargs={"org_id": self.org.pk, "user_id": self.target.pk})
                return client.post(url).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                OrganizationMembershipService(self.org, self.actor).remove_member(user_id=self.target.pk)
                with patch.object(OrganizationMembershipService, "_lock_user", staticmethod(signal_lock)):
                    result = pool.submit(reset)
                    self.assertTrue(waiting.wait(timeout=5))
            self.assertEqual(result.result(timeout=10), 400)
        self.assertFalse(Product_Type_Member.objects.filter(product_type=self.pt, user=self.target).exists())
        self.assertFalse(OrgMemberAccessScope.objects.filter(organization=self.org, user=self.target).exists())

    def test_concurrent_grant_and_revoke_never_leave_both_grant_and_denial(self):
        ready = threading.Event()
        release = threading.Event()
        pause_lock = threading.Lock()
        paused_once = {"value": False}
        original_lookup = OrganizationMembershipService._project_in_org_or_400

        def synchronized_lookup(self, project_id, *, lock=False):
            project = original_lookup(self, project_id, lock=lock)
            if lock:
                with pause_lock:
                    should_pause = not paused_once["value"]
                    paused_once["value"] = True
                if should_pause:
                    # Holds the real Postgres row lock open (still inside the
                    # caller's @transaction.atomic) until the test releases
                    # it, forcing the concurrent call to genuinely block
                    # instead of racing to read stale, pre-commit state.
                    ready.set()
                    release.wait(timeout=5)
            return project

        results = {}

        def grant():
            client = APIClient()
            client.force_authenticate(user=self.actor)
            url = reverse(
                "aist_api:org_member_project_grant_list_create",
                kwargs={"org_id": self.org.id, "user_id": self.target.id},
            )
            results["grant"] = client.post(
                url, {"project_id": self.project.id, "role_id": Roles.Writer.value}, format="json",
            ).status_code
            connections.close_all()

        def revoke():
            client = APIClient()
            client.force_authenticate(user=self.actor)
            url = reverse(
                "aist_api:org_member_project_grant_detail",
                kwargs={"org_id": self.org.id, "user_id": self.target.id, "project_id": self.project.id},
            )
            results["revoke"] = client.delete(url).status_code
            connections.close_all()

        with patch.object(OrganizationMembershipService, "_project_in_org_or_400", synchronized_lookup):
            t1 = threading.Thread(target=grant)
            t1.start()
            self.assertTrue(ready.wait(timeout=5), "grant did not reach the lock in time")

            t2 = threading.Thread(target=revoke)
            t2.start()
            t2.join(timeout=2)
            self.assertTrue(t2.is_alive(), "revoke should still be blocked on the row lock held by grant")

            release.set()
            t1.join(timeout=5)
            t2.join(timeout=5)

        self.assertEqual(results.get("grant"), 200)
        self.assertEqual(results.get("revoke"), 204)
        # Never both: revoke ran strictly after grant committed (forced by
        # the lock), so it correctly deleted the grant and recorded a denial.
        has_grant = Product_Member.objects.filter(user=self.target, product=self.project.product).exists()
        has_denial = ProjectAccessDenial.objects.filter(user=self.target, project=self.project).exists()
        self.assertFalse(has_grant and has_denial, "a project must never end up both granted and denied at once")
        self.assertTrue(has_denial)
        self.assertFalse(has_grant)


class SqlInjectionSafetyTests(OrgMembersApiBase):

    def test_invite_with_quote_in_local_part_via_real_endpoint(self):
        # Django's EmailValidator permits a single quote in the local part
        # (RFC 5322 dot-atom-text) — this is a realistic, validator-accepted
        # value that would break naive string-formatted SQL.
        email = "a'b@example.com"
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {"email": email, "role_id": Roles.Reader.value},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        user = self._activate(resp)
        self.assertEqual(user.email, email)
        self.client.force_login(self.superuser)
        url = reverse("view_user", args=[user.pk])
        data = profile_data(self.client.get(url), user, first_name="Robin")
        self.assertRedirects(self.client.post(url, data), url, fetch_redirect_response=False)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Robin")


class RateLimitTests(OrgMembersApiBase):

    """
    Invite/reset-password emails are actor-authenticated, so ScopedRateThrottle
    keys by the actor's user id — these bound how many emails one admin can fire,
    independent of any other scope.
    """

    def setUp(self):
        super().setUp()
        caches[QUEUE_CACHE_ALIAS].clear()

    def test_invite_email_is_throttled_per_actor(self):
        client = self._client(self.owner_a)
        statuses = [
            client.post(
                self._members_url(self.org_a),
                {"email": f"spam{i}@example.com", "role_id": Roles.Reader.value},
                format="json",
            ).status_code
            for i in range(25)
        ]
        self.assertIn(429, statuses)

    def test_reset_password_email_is_throttled_per_actor(self):
        client = self._client(self.owner_a)
        with patch(EMAIL_PATCH):
            statuses = [
                client.post(self._reset_url(self.org_a, self.reader_a)).status_code
                for _ in range(25)
            ]
        self.assertIn(429, statuses)

    def test_invite_email_list_get_is_not_throttled(self):
        # Only the invite POST sends mail; listing members must stay unlimited.
        client = self._client(self.owner_a)
        statuses = [client.get(self._members_url(self.org_a)).status_code for _ in range(25)]
        self.assertNotIn(429, statuses)

    @patch(EMAIL_PATCH)
    def test_invite_and_reset_password_scopes_are_independent(self, mock_email):
        client = self._client(self.owner_a)
        for i in range(20):
            client.post(
                self._members_url(self.org_a),
                {"email": f"other{i}@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
        exhausted = client.post(
            self._members_url(self.org_a),
            {"email": "final@example.com", "role_id": Roles.Reader.value},
            format="json",
        )
        self.assertEqual(exhausted.status_code, 429)

        reset_resp = client.post(self._reset_url(self.org_a, self.reader_a))
        self.assertNotEqual(
            reset_resp.status_code, 429,
            "invite-email throttle exhaustion must not bleed into reset-password-email scope",
        )


class AuditTrailTests(OrgMembersApiBase):

    """OrgMembershipHistory is written inside the same transaction as each mutation."""

    def test_invite_records_history(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.owner_a).post(
                self._members_url(self.org_a),
                {"email": "audited@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
        self.assertEqual(resp.status_code, 201)
        user = self._activate(resp)
        entry = OrgMembershipHistory.objects.get(target_user=user, organization=self.org_a)
        self.assertEqual(entry.action, OrgMembershipAction.INVITED)
        self.assertEqual(entry.actor, self.owner_a)
        self.assertIsNone(entry.previous_role)
        self.assertEqual(entry.new_role, Roles.Reader.value)

    def test_role_change_records_previous_and_new_role(self):
        resp = self._client(self.owner_a).patch(
            self._member_url(self.org_a, self.reader_a),
            {"role_id": Roles.Writer.value},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        entry = OrgMembershipHistory.objects.get(
            target_user=self.reader_a, organization=self.org_a, action=OrgMembershipAction.ROLE_CHANGED,
        )
        self.assertEqual(entry.actor, self.owner_a)
        self.assertEqual(entry.previous_role, Roles.Reader.value)
        self.assertEqual(entry.new_role, Roles.Writer.value)

    def test_remove_records_role_held_at_removal(self):
        resp = self._client(self.owner_a).delete(self._member_url(self.org_a, self.reader_a))
        self.assertEqual(resp.status_code, 204)
        entry = OrgMembershipHistory.objects.get(
            target_user=self.reader_a, organization=self.org_a, action=OrgMembershipAction.REMOVED,
        )
        self.assertEqual(entry.actor, self.owner_a)
        self.assertEqual(entry.previous_role, Roles.Reader.value)
        self.assertIsNone(entry.new_role)

    def test_remove_then_reinvite_creates_two_distinct_rows(self):
        client = self._client(self.owner_a)
        with self.captureOnCommitCallbacks(execute=True):
            response = client.post(
                self._members_url(self.org_a),
                {"email": "churn@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
        user = self._activate(response)
        Product_Type_Member.objects.create(product_type=self.pt_b, user=user, role=self.role_reader)
        client.delete(self._member_url(self.org_a, user))
        with self.captureOnCommitCallbacks(execute=True):
            client.post(
                self._members_url(self.org_a),
                {"email": "churn@example.com", "role_id": Roles.Reader.value},
                format="json",
            )
        # The existing account rejoins only by accepting the new invitation.
        token = urlsplit(invitation_link(mail.outbox[-1])).fragment
        self.client.force_login(user)
        self.client.post(reverse("accept_invitation"), {"token": token, "decision": "join"})
        entries = OrgMembershipHistory.objects.filter(target_user=user, organization=self.org_a).order_by("created")
        self.assertEqual(
            list(entries.values_list("action", flat=True)),
            [OrgMembershipAction.INVITED, OrgMembershipAction.REMOVED, OrgMembershipAction.INVITED],
        )
