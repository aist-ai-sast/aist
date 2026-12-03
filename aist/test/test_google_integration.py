from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from aist.integrations.validation import validate_integration
from aist.models import Organization, OrgIntegration
from aist.test.test_org_members_api import OrgMembersApiBase


class GoogleIntegrationTests(OrgMembersApiBase):
    def payload(self, **updates):
        return {"integration_type": "GOOGLE_AUTH", "name": "Google sign-in",
                "config": {"client_id": "organization-client.apps.googleusercontent.com"},
                "secret": "oauth-fixture-secret", **updates}

    def test_google_credentials_are_write_only_and_one_client_per_organization(self):
        client = self._client(self.superuser)
        url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org_a.pk})
        response = client.post(url, self.payload(), format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["has_secret"])
        self.assertNotIn("secret", response.data)
        integration = OrgIntegration.objects.get(pk=response.data["id"])
        self.assertEqual(integration.secret, "oauth-fixture-secret")
        second = client.post(url, self.payload(name="Second", is_active=False), format="json")
        self.assertEqual(second.status_code, 400)
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrgIntegration.objects.create(organization=self.org_a, **self.payload(name="Race"))

    def test_secret_cannot_be_put_in_public_config_and_missing_credentials_fail(self):
        client = self._client(self.superuser)
        url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org_a.pk})
        for updates in ({"secret": ""}, {"config": {"client_id": "bad"}},
                        {"config": {"client_id": "valid.apps.googleusercontent.com", "client_secret": "leak"}}):
            with self.subTest(updates=updates):
                self.assertEqual(client.post(url, self.payload(**updates), format="json").status_code, 400)

    def test_org_manager_cannot_modify_another_organizations_google_client(self):
        integration = OrgIntegration.objects.create(organization=self.org_b, **self.payload())
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})
        self.assertEqual(self._client(self.owner_a).patch(url, {"secret": "replacement"}, format="json").status_code, 404)

    def test_org_manager_can_rotate_credentials_without_exposing_or_clearing_secret(self):
        integration = OrgIntegration.objects.create(organization=self.org_a, **self.payload())
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})
        client = self._client(self.owner_a)
        response = client.patch(url, {"config": {"client_id": "rotated.apps.googleusercontent.com"}}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("secret", response.data)
        integration.refresh_from_db()
        self.assertEqual(integration.secret, "oauth-fixture-secret")
        response = client.patch(url, {"secret": "rotated-fixture"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("rotated-fixture", response.content.decode())
        integration.refresh_from_db()
        self.assertEqual(integration.secret, "rotated-fixture")

    def test_google_auth_cannot_be_overridden_by_a_project(self):
        url = reverse("aist_api:project_integration_override_detail", kwargs={
            "project_id": self.proj_a1.pk, "integration_type": "GOOGLE_AUTH",
        })
        response = self._client(self.owner_a).put(url, {"is_disabled": True}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_validation_reports_format_check_instead_of_claiming_google_accepted_credentials(self):
        integration = OrgIntegration.objects.create(organization=self.org_a, **self.payload())
        valid, detail = validate_integration(integration)
        self.assertTrue(valid)
        self.assertIn("Complete Google sign-in", detail)
        integration.secret = ""
        valid, _ = validate_integration(integration)
        self.assertFalse(valid)

    def test_admin_can_configure_and_rotate_google_client_on_existing_policy_page(self):
        self.client.force_login(self.superuser)
        url = reverse("google_organization_policy", args=[self.org_a.pk])
        response = self.client.post(url, {"section": "integration", "client_id": "admin-client.apps.googleusercontent.com",
                                          "client_secret": "admin-oauth-fixture", "is_active": "on"})
        self.assertEqual(response.status_code, 302)
        integration = OrgIntegration.objects.get(organization=self.org_a, integration_type="GOOGLE_AUTH")
        self.assertEqual(integration.secret, "admin-oauth-fixture")
        response = self.client.get(url)
        self.assertContains(response, "admin-client.apps.googleusercontent.com")
        self.assertNotContains(response, "admin-oauth-fixture")
        integration.name = "Corporate sign-in"
        integration.save()
        self.client.post(url, {"section": "integration", "client_id": integration.config["client_id"], "client_secret": "", "is_active": "on"})
        integration.refresh_from_db()
        self.assertEqual(integration.secret, "admin-oauth-fixture")
        self.assertEqual(integration.name, "Corporate sign-in")


class GoogleIntegrationModelTests(TestCase):
    def test_organizations_can_have_different_google_clients(self):
        for name in ("First", "Second"):
            org = Organization.objects.create(name=name)
            OrgIntegration.objects.create(organization=org, integration_type="GOOGLE_AUTH", name="Google",
                                          config={"client_id": f"{name}.apps.googleusercontent.com"}, secret="fixture")  # noqa: S106
        self.assertEqual(OrgIntegration.objects.filter(integration_type="GOOGLE_AUTH").count(), 2)
