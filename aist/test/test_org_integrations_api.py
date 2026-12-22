from __future__ import annotations

import secrets
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Product_Type, Product_Type_Member, Role
from rest_framework.test import APIClient

from aist.models import (
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    OrgMemberAccessScope,
    ProjectIntegrationOverride,
    WorkItemProvider,
)
from aist.tasks.validate import list_work_item_provider_ticket_options
from aist.tasks.validate import validate_integration as validate_integration_task
from aist.tasks.validate import validate_work_item_provider as validate_work_item_provider_task
from aist.test.test_api import AISTApiBase
from aist.test.vpn_fixtures import refused_vpn_routes
from aist.work_items.creation import TicketOptions
from aist.work_items.validation import validate_provider


def _dast_config(**overrides):
    config = {
        "gateway_url": "https://dast-gateway.internal",
        "ca_bundle": "",
        "contract_major": 2,
        "integrator_public_id": "pub_abc123",
        "server_fingerprint": "sha256:server-fingerprint",
    }
    config.update(overrides)
    return config


class OrgIntegrationListCreateAPITests(AISTApiBase):

    """GET/POST /organizations/<org_id>/integrations/"""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org_prod_type = self.prod_type
        self.org = Organization.objects.create(name="Test Org", product_type=self.org_prod_type)
        self.project.refresh_from_db()
        self.url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})

    def test_list_empty(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_create_gitlab_integration(self):
        resp = self.client.post(self.url, {
            "integration_type": "GITLAB",
            "name": "Production GitLab",
            "config": {"base_url": "https://gitlab.example.com"},
            "secret": "glpat-test-token",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["integration_type"], "GITLAB")
        self.assertEqual(resp.data["name"], "Production GitLab")
        self.assertTrue(resp.data["has_secret"])
        self.assertNotIn("secret", resp.data)  # write-only
        self.assertEqual(OrgIntegration.objects.count(), 1)

    def test_create_gerrit_integration(self):
        resp = self.client.post(self.url, {
            "integration_type": "GERRIT",
            "name": "Production Gerrit",
            "config": {"base_url": "https://gerrit.example.com", "username": "svc-user"},
            "secret": "http-password",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["integration_type"], "GERRIT")
        self.assertTrue(resp.data["has_secret"])
        self.assertNotIn("secret", resp.data)  # write-only

    def test_create_gerrit_integration_requires_username(self):
        resp = self.client.post(self.url, {
            "integration_type": "GERRIT",
            "name": "Bad Gerrit",
            "config": {"base_url": "https://gerrit.example.com"},
            "secret": "http-password",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("config", resp.data)

    def test_create_gitea_integration(self):
        resp = self.client.post(self.url, {
            "integration_type": "GITEA",
            "name": "Production Gitea",
            "config": {"base_url": "https://gitea.example.com"},
            "secret": "pat-token",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["integration_type"], "GITEA")
        self.assertTrue(resp.data["has_secret"])
        self.assertNotIn("secret", resp.data)  # write-only

    def test_create_gitea_integration_requires_base_url(self):
        resp = self.client.post(self.url, {
            "integration_type": "GITEA",
            "name": "Bad Gitea",
            "config": {},
            "secret": "pat-token",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("config", resp.data)

    def test_create_dast_integration(self):
        payload = {
            "integration_type": "DAST",
            "name": "Production DAST",
            "config": _dast_config(),
            "secret": "pub_abc123.secretvaluevaluevalue",
            "is_active": True,
        }
        refused = self.client.post(self.url, payload, format="json")
        self.assertEqual(refused.status_code, 403)
        self.assertIn("Only a platform administrator can manage this integration type.", str(refused.data))
        self.assertFalse(OrgIntegration.objects.exists())

        self.login_as_superuser()
        resp = self.client.post(self.url, payload, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["integration_type"], "DAST")
        self.assertTrue(resp.data["has_secret"])
        self.assertNotIn("secret", resp.data)  # write-only

    def test_second_active_dast_integration_returns_conflict(self):
        OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.DAST,
            name="Existing DAST",
            config=_dast_config(),
            secret="pub_existing.secretvaluevaluevalue",  # noqa: S106
            is_active=True,
        )
        self.login_as_superuser()

        resp = self.client.post(self.url, {
            "integration_type": "DAST",
            "name": "Conflicting DAST",
            "config": _dast_config(integrator_public_id="pub_other"),
            "secret": "pub_other.secretvaluevaluevalue",
            "is_active": True,
        }, format="json")

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(
            OrgIntegration.objects.filter(
                organization=self.org,
                integration_type=OrgIntegrationType.DAST,
                is_active=True,
            ).count(),
            1,
        )

    def test_create_dast_integration_requires_gateway_url(self):
        self.login_as_superuser()
        resp = self.client.post(self.url, {
            "integration_type": "DAST",
            "name": "Bad DAST",
            "config": {},
            "secret": "pub_abc123.secretvaluevaluevalue",
            "is_active": True,
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("config", resp.data)

    def test_create_slack_integration(self):
        resp = self.client.post(self.url, {
            "integration_type": "SLACK",
            "name": "Slack",
            "config": {"default_channel": "#appsec"},
            "secret": "xoxb-test-token",
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(resp.data["has_secret"])

    def test_create_github_integration_no_secret(self):
        resp = self.client.post(self.url, {
            "integration_type": "GITHUB",
            "name": "GitHub",
            "config": {"base_api_url": ""},
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertFalse(resp.data["has_secret"])

    def test_create_duplicate_name_fails(self):
        OrgIntegration.objects.create(
            organization=self.org,
            integration_type="GITLAB",
            name="Production GitLab",
        )
        resp = self.client.post(self.url, {
            "integration_type": "GITLAB",
            "name": "Production GitLab",
            "config": {},
        }, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_list_returns_only_own_org(self):
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization  # noqa: PLC0415

        other_prod_type = Product_Type.objects.create(name="Other Org PT")
        other_org = Organization.objects.create(name="Other Org", product_type=other_prod_type)
        OrgIntegration.objects.create(organization=other_org, integration_type="SLACK", name="Other Slack")
        OrgIntegration.objects.create(organization=self.org, integration_type="SLACK", name="My Slack")

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]["name"], "My Slack")

    def test_unauthenticated_rejected(self):
        from rest_framework.test import APIClient  # noqa: PLC0415

        resp = APIClient().get(self.url)
        self.assertEqual(resp.status_code, 403)


class OrgIntegrationDetailAPITests(AISTApiBase):

    """GET/PATCH/DELETE /integrations/<id>/"""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org_prod_type = self.prod_type
        self.org = Organization.objects.create(name="Detail Org", product_type=self.org_prod_type)
        self.project.refresh_from_db()
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="GITLAB",
            name="My GitLab",
            config={"base_url": "https://gitlab.example.com"},
            secret="glpat-initial",  # noqa: S106
            is_active=True,
        )
        self.url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": self.integration.pk})

    def test_get_returns_integration(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["name"], "My GitLab")
        self.assertTrue(resp.data["has_secret"])
        self.assertNotIn("glpat-initial", str(resp.data))

    def test_patch_updates_config(self):
        resp = self.client.patch(
            self.url, {"config": {"base_url": "https://gitlab2.example.com"}, "secret": "glpat-moved"}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.integration.refresh_from_db()
        self.assertEqual(self.integration.config["base_url"], "https://gitlab2.example.com")

    def test_patch_without_secret_preserves_existing_secret(self):
        resp = self.client.patch(self.url, {"name": "Updated Name"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.integration.refresh_from_db()
        self.assertEqual(self.integration.secret, "glpat-initial")
        self.assertEqual(self.integration.name, "Updated Name")

    def test_patch_with_empty_secret_clears_it(self):
        resp = self.client.patch(self.url, {"secret": ""}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.integration.refresh_from_db()
        self.assertEqual(self.integration.secret, "")

    def test_delete(self):
        resp = self.client.delete(self.url)
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(OrgIntegration.objects.filter(pk=self.integration.pk).exists())

    def test_cannot_access_other_org_integration(self):
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization  # noqa: PLC0415

        other_org = Organization.objects.create(
            name="Alien Org",
            product_type=Product_Type.objects.create(name="Alien PT"),
        )
        alien = OrgIntegration.objects.create(
            organization=other_org, integration_type="SLACK", name="Alien Slack",
        )
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": alien.pk})
        self.assertEqual(self.client.get(url).status_code, 404)


class OrgIntegrationValidateAPITests(AISTApiBase):

    """POST /integrations/<id>/validate/ and GET /…/<task_id>/"""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org = Organization.objects.create(
            name="Validate Org",
            product_type=self.prod_type,
        )
        self.project.refresh_from_db()

    def _post_validate(self, integration):
        url = reverse("aist_api:org_integration_validate", kwargs={"integration_id": integration.pk})
        fake_result = MagicMock()
        fake_result.id = "fake-task-id"
        with patch("aist.tasks.validate.validate_integration.delay", return_value=fake_result):
            return self.client.post(url)

    def test_validate_returns_202_and_task_id(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITHUB", name="GitHub", config={},
        )
        resp = self._post_validate(integration)
        self.assertEqual(resp.status_code, 202)
        self.assertIn("task_id", resp.data)

    def _status(self, integration, task_result):
        """The validate-status response for ``integration`` while its task is in the state of ``task_result``."""
        url = reverse(
            "aist_api:org_integration_validate_status",
            kwargs={"integration_id": integration.pk, "task_id": task_result.id},
        )
        with patch("aist.task_reports.AsyncResult", return_value=task_result):
            return self.client.get(url)

    def _validated(self, integration):
        """The finished validation task of ``integration``."""
        return validate_integration_task.apply(args=[integration.pk], throw=False)

    def test_validate_status_pending(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITHUB", name="GitHub", config={},
        )
        running = MagicMock(id="some-task", state="PENDING")

        resp = self._status(integration, running)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"state": "PENDING", "done": False, "valid": None, "detail": ""})

    def test_validate_status_success(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITHUB", name="GitHub", config={},
        )
        with patch("aist.integrations.validation.validate_integration", return_value=(True, "")):
            finished = self._validated(integration)

        resp = self._status(integration, finished)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {"state": "SUCCESS", "done": True, "valid": True, "detail": ""})

    def test_a_validation_that_crashes_is_reported_failed_instead_of_pending_forever(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITHUB", name="GitHub", config={},
        )
        with patch(
            "aist.integrations.validation.validate_integration",
            side_effect=RuntimeError("connection refused to 10.0.0.1"),
        ):
            finished = self._validated(integration)

        resp = self._status(integration, finished)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.data,
            {"state": "FAILURE", "done": True, "valid": False, "detail": "The task failed — see server logs."},
        )

    def test_validate_status_cross_org_rejected(self):
        """Cannot poll status for an integration from another org."""
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization  # noqa: PLC0415

        other_org = Organization.objects.create(
            name="Other Org V",
            product_type=Product_Type.objects.create(name="Other PT V"),
        )
        foreign = OrgIntegration.objects.create(
            organization=other_org, integration_type="GITHUB", name="Foreign GitHub",
        )
        url = reverse(
            "aist_api:org_integration_validate_status",
            kwargs={"integration_id": foreign.pk, "task_id": "task-x"},
        )
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 404)

    def test_validating_an_email_integration_reports_it_is_not_checked_remotely(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.EMAIL, name="Mail", config={},
        )

        resp = self._status(integration, self._validated(integration))

        self.assertEqual(
            resp.data,
            {
                "state": "SUCCESS",
                "done": True,
                "valid": True,
                "detail": "Email configuration is not automatically validated.",
            },
        )

    def test_validating_a_stored_type_without_a_probe_reports_it_invalid(self):
        integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="RETIRED", name="Retired", config={},
        )

        resp = self._status(integration, self._validated(integration))

        self.assertEqual(
            resp.data,
            {"state": "SUCCESS", "done": True, "valid": False, "detail": "No validator for integration type RETIRED"},
        )


class ProjectIntegrationOverrideAPITests(AISTApiBase):

    """GET /projects/<id>/integration-overrides/ and PUT/DELETE /…/<type>/"""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org = Organization.objects.create(
            name="Override Org",
            product_type=self.prod_type,
        )
        self.project.refresh_from_db()
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Slack",
            config={"default_channel": "#appsec"},
            secret="xoxb-org-token",  # noqa: S106
        )
        self.list_url = reverse("aist_api:project_integration_overrides", kwargs={"project_id": self.project.pk})
        self.detail_url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "SLACK"},
        )

    def test_list_empty_initially(self):
        resp = self.client.get(self.list_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

    def test_writer_can_read_but_cannot_put_or_delete_override(self):
        role_writer, _ = Role.objects.get_or_create(id=Roles.Writer, defaults={"name": "Writer"})
        Product_Type_Member.objects.filter(product_type=self.project.product.prod_type, user=self.user).update(
            role=role_writer,
        )
        self.assertEqual(self.client.get(self.list_url).status_code, 200)
        put = self.client.put(
            self.detail_url,
            {"org_integration": self.integration.pk, "config_override": {}},
            format="json",
        )
        self.assertEqual(put.status_code, 404)
        override = ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="SLACK",
            org_integration=self.integration,
        )
        self.assertEqual(self.client.delete(self.detail_url).status_code, 404)
        self.assertTrue(ProjectIntegrationOverride.objects.filter(pk=override.pk).exists())

    def test_put_creates_override(self):
        resp = self.client.put(self.detail_url, {
            "org_integration": self.integration.pk,
            "config_override": {"channels": ["#my-project"]},
        }, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(ProjectIntegrationOverride.objects.count(), 1)
        override = ProjectIntegrationOverride.objects.get()
        self.assertEqual(override.config_override["channels"], ["#my-project"])

    def test_put_upserts_override(self):
        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="SLACK",
            org_integration=self.integration,
            config_override={"channels": ["#old"]},
        )
        resp = self.client.put(self.detail_url, {
            "config_override": {"channels": ["#new"]},
        }, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(ProjectIntegrationOverride.objects.count(), 1)

    def test_delete_override(self):
        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="SLACK",
            org_integration=self.integration,
        )
        resp = self.client.delete(self.detail_url)
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(ProjectIntegrationOverride.objects.exists())

    def test_invalid_type_rejected(self):
        url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "UNKNOWN_TYPE"},
        )
        resp = self.client.put(url, {"config_override": {}}, format="json")
        self.assertEqual(resp.status_code, 400)
        message = resp.json()["integration_type"]
        self.assertIn("'VPN'", message)
        self.assertNotIn("'GOOGLE_AUTH'", message)
        self.assertNotIn("OrgIntegrationType.", message)

    def test_deleting_an_override_of_a_type_no_project_may_override_is_a_bad_request_even_for_an_administrator(self):
        self.login_as_superuser()
        url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "GOOGLE_AUTH"},
        )

        resp = self.client.delete(url)

        self.assertEqual(resp.status_code, 400, resp.content[:300])
        message = resp.json()["integration_type"]
        self.assertIn("'VPN'", message)
        self.assertNotIn("'GOOGLE_AUTH'", message)

    def _vpn_override_url(self):
        return reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "VPN"},
        )

    def test_a_restricted_project_maintainer_cannot_bind_an_integration_it_cannot_read(self):
        vpn = OrgIntegration.objects.create(organization=self.org, integration_type="VPN", name="Office VPN")
        user = get_user_model().objects.create_user(username="restricted-maintainer", email="rm@example.com")
        reader, _ = Role.objects.get_or_create(id=Roles.Reader, defaults={"name": "Reader"})
        maintainer, _ = Role.objects.get_or_create(id=Roles.Maintainer, defaults={"name": "Maintainer"})
        Product_Type_Member.objects.create(product_type=self.prod_type, user=user, role=reader)
        OrgMemberAccessScope.objects.create(organization=self.org, user=user, restricted=True)
        Product_Member.objects.create(product=self.project.product, user=user, role=maintainer)
        client = APIClient()
        client.force_authenticate(user=user)

        resp = client.put(self._vpn_override_url(), {"org_integration": vpn.pk}, format="json")

        self.assertEqual(resp.status_code, 400, resp.content[:300])
        self.assertIn("does not exist", str(resp.data["org_integration"][0]))
        self.assertFalse(
            ProjectIntegrationOverride.objects.filter(project=self.project, integration_type="VPN").exists(),
        )
        self.assertFalse(ProjectIntegrationOverride.objects.filter(org_integration=vpn).exists())

    def test_another_organizations_integration_is_answered_like_one_that_does_not_exist(self):
        other_type = Product_Type.objects.create(name="Other Override Org PT")
        other_org = Organization.objects.create(name="Other Override Org", product_type=other_type)
        foreign_vpn = OrgIntegration.objects.create(organization=other_org, integration_type="VPN", name="Their VPN")
        missing_pk = OrgIntegration.objects.order_by("-pk").values_list("pk", flat=True).first() + 1000
        client = self.client_for_member("override-maintainer", Roles.Maintainer)

        foreign = client.put(self._vpn_override_url(), {"org_integration": foreign_vpn.pk}, format="json")
        missing = client.put(self._vpn_override_url(), {"org_integration": missing_pk}, format="json")

        self.assertEqual((foreign.status_code, missing.status_code), (400, 400))
        self.assertEqual(
            str(foreign.data["org_integration"][0]).replace(str(foreign_vpn.pk), "<pk>"),
            str(missing.data["org_integration"][0]).replace(str(missing_pk), "<pk>"),
        )
        self.assertFalse(ProjectIntegrationOverride.objects.filter(org_integration=foreign_vpn).exists())


class CrossOrgDataLeakTests(AISTApiBase):

    """
    User from Org A must never see integrations of a valid Org B project.

    A project whose explicit organization disagrees with its Product_Type is
    now rejected by the database and covered in test_tenant_model_integrity.py.
    """

    def setUp(self):
        super().setUp()
        from dojo.models import Product, Product_Type  # noqa: PLC0415

        from aist.models import AISTProject, Organization  # noqa: PLC0415

        # Org A — user has Maintainer membership (via AISTApiBase.prod_type)
        self.org_a = Organization.objects.create(
            name="Org A", product_type=self.prod_type,
        )

        # Org B — completely separate product_type, user has NO membership
        self.prod_type_b = Product_Type.objects.create(name="PT B")
        self.org_b = Organization.objects.create(
            name="Org B", product_type=self.prod_type_b,
        )

        # Create an integration in Org B
        self.org_b_integration = OrgIntegration.objects.create(
            organization=self.org_b,
            integration_type="SLACK",
            name="Org B Slack",
            config={"default_channel": "#b"},
        )

        product_in_b = Product.objects.create(
            name="Isolated Product",
            description="",
            prod_type=self.prod_type_b,
            sla_configuration_id=self.sla.id,
        )
        AISTProject.objects.create(
            product=product_in_b,
            supported_languages=[],
            compilable=False,
            profile={},
        )

    def test_user_cannot_list_org_b_integrations(self):
        """User from Org A must not see Org B's integrations via the org B URL."""
        url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org_b.pk})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 404)

    def test_user_cannot_access_org_b_integration_detail(self):
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": self.org_b_integration.pk})
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_user_cannot_create_integration_in_org_b(self):
        url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org_b.pk})
        resp = self.client.post(url, {"integration_type": "GITHUB", "name": "Injected", "config": {}}, format="json")
        self.assertEqual(resp.status_code, 404)

    def test_manageable_orgs_endpoint_excludes_org_b(self):
        """GET /organizations/?manage=true must not return Org B."""
        url = reverse("aist_api:organization_create") + "?manage=true"
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        results = payload.get("results", payload)
        ids = [o["id"] for o in results]
        self.assertNotIn(self.org_b.pk, ids)
        self.assertIn(self.org_a.pk, ids)


class OrgIntegrationReaderAccessTests(AISTApiBase):

    """Reader-role user must not be able to write integrations (POST/PATCH/DELETE)."""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org_prod_type = self.prod_type
        self.org = Organization.objects.create(name="Reader Test Org", product_type=self.org_prod_type)
        self.project.refresh_from_db()

        # Give the base (Maintainer) user access to this org too so integrations exist
        Product_Type_Member.objects.get_or_create(
            product_type=self.org_prod_type,
            user=self.user,
            defaults={"role": self.role_maintainer},
        )

        # Create a separate Reader user with only Reader role on this org
        role_reader, _ = Role.objects.get_or_create(
            id=Roles.Reader,
            defaults={"name": "Reader"},
        )
        self.reader_user = get_user_model().objects.create_user(
            username="reader_tester",
            email="reader@example.com",
            password="pass",  # noqa: S106
        )
        Product_Type_Member.objects.create(
            product_type=self.org_prod_type,
            user=self.reader_user,
            role=role_reader,
        )
        self.reader_client = APIClient()
        self.reader_client.force_authenticate(user=self.reader_user)

        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Shared Slack",
            config={"default_channel": "#all"},
        )
        self.detail_url = reverse(
            "aist_api:org_integration_detail",
            kwargs={"integration_id": self.integration.pk},
        )

    def test_reader_cannot_list_integrations(self):
        """Reader must not be able to open org integrations even for their own org."""
        resp = self.reader_client.get(self.list_url)
        self.assertEqual(resp.status_code, 404)

    def test_reader_cannot_get_integration_detail(self):
        resp = self.reader_client.get(self.detail_url)
        self.assertEqual(resp.status_code, 404)

    def test_reader_cannot_create_integration(self):
        resp = self.reader_client.post(self.list_url, {
            "integration_type": "GITLAB",
            "name": "Smuggled GitLab",
            "config": {"base_url": "https://evil.example.com"},
        }, format="json")
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(OrgIntegration.objects.filter(name="Smuggled GitLab").exists())

    def test_reader_cannot_patch_integration(self):
        resp = self.reader_client.patch(self.detail_url, {"name": "Hijacked"}, format="json")
        self.assertEqual(resp.status_code, 404)
        self.integration.refresh_from_db()
        self.assertEqual(self.integration.name, "Shared Slack")

    def test_reader_cannot_delete_integration(self):
        resp = self.reader_client.delete(self.detail_url)
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(OrgIntegration.objects.filter(pk=self.integration.pk).exists())

    def test_reader_cannot_validate_integration(self):
        url = reverse("aist_api:org_integration_validate", kwargs={"integration_id": self.integration.pk})
        resp = self.reader_client.post(url)
        self.assertEqual(resp.status_code, 404)

    def test_maintainer_can_still_create_integration(self):
        """Regression: existing Maintainer user must not lose write access."""
        resp = self.client.post(self.list_url, {
            "integration_type": "GITHUB",
            "name": "Maintainer GitHub",
            "config": {},
        }, format="json")
        self.assertEqual(resp.status_code, 201)


class IntegrationResolverTests(AISTApiBase):

    """Unit tests for aist.integrations.resolver.resolve_integration"""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org = Organization.objects.create(
            name="Resolver Org",
            product_type=self.prod_type,
        )
        self.project.refresh_from_db()

    def test_returns_none_when_no_integration(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        result = resolve_integration(self.project, OrgIntegrationType.SLACK)
        self.assertIsNone(result)

    def test_returns_org_default(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Slack",
            secret="xoxb-default",  # noqa: S106
        )
        result = resolve_integration(self.project, OrgIntegrationType.SLACK)
        self.assertIsNotNone(result)
        self.assertEqual(result.integration.pk, integration.pk)
        self.assertEqual(result.integration.secret, "xoxb-default")

    def test_project_override_takes_precedence(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Slack Org",
            config={"default_channel": "#org"},
            secret="xoxb-org",  # noqa: S106
        )
        override_integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Slack Project",
            config={"default_channel": "#project"},
            secret="xoxb-project",  # noqa: S106
        )
        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="SLACK",
            org_integration=override_integration,
            config_override={"channels": ["#my-override"]},
        )
        result = resolve_integration(self.project, OrgIntegrationType.SLACK)
        self.assertEqual(result.integration.pk, override_integration.pk)
        # Config is merged: override_integration.config + config_override
        self.assertEqual(result.config["channels"], ["#my-override"])
        self.assertEqual(result.config["default_channel"], "#project")

    def test_inactive_integration_skipped_in_org_default(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        OrgIntegration.objects.create(
            organization=self.org, integration_type="SLACK", name="Inactive Slack",
            secret="xoxb-inactive", is_active=False,  # noqa: S106
        )
        result = resolve_integration(self.project, OrgIntegrationType.SLACK)
        self.assertIsNone(result)

    def test_returns_none_when_project_has_no_org(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        # An unowned Product_Type has no derivable AIST organization and
        # therefore fails closed. A project under an owned Product_Type cannot
        # be detached from that organization anymore.
        result = resolve_integration(self.other_project, OrgIntegrationType.GITLAB)
        self.assertIsNone(result)


class OrgIntegrationVPNLinkTests(AISTApiBase):

    """Tests for the vpn_integration FK on OrgIntegration."""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org_prod_type = self.prod_type
        self.org = Organization.objects.create(name="VPN Link Org", product_type=self.org_prod_type)
        self.project.refresh_from_db()

        self.vpn = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="VPN",
            name="Corp VPN",
            is_active=True,
        )
        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})

    def test_create_gitlab_with_vpn_link(self):
        resp = self.client.post(self.list_url, {
            "integration_type": "GITLAB",
            "name": "Corp GitLab",
            "config": {"base_url": "https://gitlab.corp.example"},
            "vpn_integration": self.vpn.pk,
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["vpn_integration"], self.vpn.pk)
        integration = OrgIntegration.objects.get(name="Corp GitLab")
        self.assertEqual(integration.vpn_integration_id, self.vpn.pk)

    def test_create_gitlab_without_vpn_link(self):
        resp = self.client.post(self.list_url, {
            "integration_type": "GITLAB",
            "name": "Direct GitLab",
            "config": {},
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertIsNone(resp.data["vpn_integration"])

    def test_patch_adds_vpn_link(self):
        integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="GITLAB",
            name="GitLab No VPN",
        )
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})
        resp = self.client.patch(url, {"vpn_integration": self.vpn.pk}, format="json")
        self.assertEqual(resp.status_code, 200)
        integration.refresh_from_db()
        self.assertEqual(integration.vpn_integration_id, self.vpn.pk)

    def test_patch_removes_vpn_link(self):
        integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="GITLAB",
            name="GitLab With VPN",
            vpn_integration=self.vpn,
        )
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})
        resp = self.client.patch(url, {"vpn_integration": None}, format="json")
        self.assertEqual(resp.status_code, 200)
        integration.refresh_from_db()
        self.assertIsNone(integration.vpn_integration_id)

    def test_vpn_integration_not_shown_for_vpn_type(self):
        """VPN integrations must not expose vpn_integration field (they are the VPN)."""
        url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": self.vpn.pk})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("vpn_integration", resp.data)

    def test_a_route_that_may_not_carry_this_organization_traffic_is_refused(self):
        other_org = Organization.objects.create(
            name="Other Org",
            product_type=Product_Type.objects.create(name="Other PT"),
        )
        for case, route in refused_vpn_routes(self.org, other_org).items():
            with self.subTest(case=case):
                resp = self.client.post(self.list_url, {
                    "integration_type": "GITLAB",
                    "name": f"GitLab via {case}",
                    "config": {},
                    "vpn_integration": route.pk,
                }, format="json")
                self.assertEqual(resp.status_code, 400)
                self.assertIn("vpn_integration", resp.data)
                self.assertFalse(OrgIntegration.objects.filter(name=f"GitLab via {case}").exists())

    def test_a_foreign_vpn_is_indistinguishable_from_a_missing_one(self):
        other_org = Organization.objects.create(
            name="Other Org",
            product_type=Product_Type.objects.create(name="Other PT"),
        )
        foreign_vpn = OrgIntegration.objects.create(organization=other_org, integration_type="VPN", name="Foreign VPN")
        missing_pk = OrgIntegration.objects.order_by("-pk").first().pk + 1000

        responses = [
            self.client.post(self.list_url, {
                "integration_type": "GITLAB",
                "name": "Probe GitLab",
                "config": {},
                "vpn_integration": pk,
            }, format="json")
            for pk in (foreign_vpn.pk, missing_pk)
        ]

        self.assertEqual([r.status_code for r in responses], [400, 400])
        self.assertEqual(
            str(responses[0].data["vpn_integration"][0]).replace(str(foreign_vpn.pk), "<pk>"),
            str(responses[1].data["vpn_integration"][0]).replace(str(missing_pk), "<pk>"),
        )


class VpnProjectOverrideTests(AISTApiBase):

    """Tests for per-project VPN disable via ProjectIntegrationOverride.is_disabled."""

    def setUp(self):
        super().setUp()

        from aist.models import Organization  # noqa: PLC0415

        self.org_prod_type = self.prod_type
        self.org = Organization.objects.create(name="VPN Override Org", product_type=self.org_prod_type)
        self.project.refresh_from_db()

        self.vpn = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="VPN",
            name="Corp VPN",
            is_active=True,
        )
        self.detail_url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "VPN"},
        )

    # ------------------------------------------------------------------
    # Resolver behaviour
    # ------------------------------------------------------------------

    def test_resolver_returns_org_vpn_when_no_override(self):
        """With no override, resolver should return the org-level VPN."""
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        result = resolve_integration(self.project, OrgIntegrationType.VPN)
        self.assertIsNotNone(result)
        self.assertEqual(result.integration.pk, self.vpn.pk)

    def test_resolver_returns_none_when_is_disabled_true(self):
        """Override with is_disabled=True must suppress org-level VPN."""
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="VPN",
            is_disabled=True,
        )
        result = resolve_integration(self.project, OrgIntegrationType.VPN)
        self.assertIsNone(result)

    def test_resolver_falls_back_to_org_default_when_is_disabled_false(self):
        """Override with is_disabled=False and no org_integration → use org default."""
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="VPN",
            is_disabled=False,
        )
        result = resolve_integration(self.project, OrgIntegrationType.VPN)
        self.assertIsNotNone(result)
        self.assertEqual(result.integration.pk, self.vpn.pk)

    # ------------------------------------------------------------------
    # API behaviour
    # ------------------------------------------------------------------

    def test_put_vpn_override_is_disabled(self):
        """PUT /projects/<id>/integration-overrides/VPN/ with is_disabled=true must persist."""
        resp = self.client.put(self.detail_url, {"is_disabled": True}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["is_disabled"])
        override = ProjectIntegrationOverride.objects.get(project=self.project, integration_type="VPN")
        self.assertTrue(override.is_disabled)

    def test_put_vpn_override_re_enable(self):
        """Setting is_disabled=false on an existing disabled override re-enables org VPN."""
        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="VPN",
            is_disabled=True,
        )
        resp = self.client.put(self.detail_url, {"is_disabled": False}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data["is_disabled"])

    def test_delete_vpn_override_restores_org_default(self):
        """DELETE removes the override — resolver falls back to org-level VPN."""
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="VPN",
            is_disabled=True,
        )
        resp = self.client.delete(self.detail_url)
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(ProjectIntegrationOverride.objects.filter(project=self.project, integration_type="VPN").exists())
        result = resolve_integration(self.project, OrgIntegrationType.VPN)
        self.assertIsNotNone(result)
        self.assertEqual(result.integration.pk, self.vpn.pk)

    def test_other_project_in_same_org_unaffected(self):
        """Disabling VPN for one project must not affect other projects in the same org."""
        from dojo.models import Product  # noqa: PLC0415

        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415
        from aist.models import AISTProject  # noqa: PLC0415

        other_product = Product.objects.create(
            name=f"Other Product {self.project.pk}",
            description="",
            prod_type=self.org_prod_type,
            sla_configuration_id=self.sla.id,
        )
        other_project = AISTProject.objects.create(
            product=other_product,
            supported_languages=[],
            compilable=False,
            profile={},
        )
        ProjectIntegrationOverride.objects.create(
            project=self.project,
            integration_type="VPN",
            is_disabled=True,
        )
        result = resolve_integration(other_project, OrgIntegrationType.VPN)
        self.assertIsNotNone(result)
        self.assertEqual(result.integration.pk, self.vpn.pk)


class VpnOrgIsolationAPITests(AISTApiBase):

    """
    H-3: vpn_integration FK must always be validated against the target integration's org.
    The validator must reject cross-org VPN links unconditionally.
    """

    def setUp(self):
        super().setUp()
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization  # noqa: PLC0415

        self.org_pt = self.prod_type
        self.org = Organization.objects.create(name="VPN Iso Org", product_type=self.org_pt)
        self.project.refresh_from_db()

        # Own-org VPN
        self.own_vpn = OrgIntegration.objects.create(
            organization=self.org, integration_type="VPN", name="Own VPN",
        )
        # Own-org GitLab
        self.gitlab = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITLAB", name="Own GitLab",
        )
        # Cross-org VPN (user has NO membership in this org)
        other_pt = Product_Type.objects.create(name="Cross Org PT")
        self.other_org = Organization.objects.create(name="Cross Org", product_type=other_pt)
        self.cross_vpn = OrgIntegration.objects.create(
            organization=self.other_org, integration_type="VPN", name="Cross VPN",
        )

        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})
        self.gitlab_url = reverse("aist_api:org_integration_detail",
                                  kwargs={"integration_id": self.gitlab.pk})

    def test_cross_org_vpn_link_rejected_on_patch(self):
        """Cannot link a VPN integration from another org via PATCH."""
        resp = self.client.patch(self.gitlab_url, {"vpn_integration": self.cross_vpn.pk}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.gitlab.refresh_from_db()
        self.assertIsNone(self.gitlab.vpn_integration_id)

    def test_same_org_vpn_link_accepted_on_create(self):
        """Linking an own-org VPN at creation must succeed."""
        resp = self.client.post(self.list_url, {
            "integration_type": "SLACK",
            "name": "Slack With VPN",
            "config": {},
            "vpn_integration": self.own_vpn.pk,
        }, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["vpn_integration"], self.own_vpn.pk)

    def test_same_org_vpn_link_accepted_on_patch(self):
        """Linking an own-org VPN via PATCH must succeed."""
        resp = self.client.patch(self.gitlab_url, {"vpn_integration": self.own_vpn.pk}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["vpn_integration"], self.own_vpn.pk)

    def test_null_vpn_integration_always_accepted(self):
        """Setting vpn_integration=null must always be allowed (removes the link)."""
        self.gitlab.vpn_integration = self.own_vpn
        self.gitlab.save(update_fields=["vpn_integration"])
        resp = self.client.patch(self.gitlab_url, {"vpn_integration": None}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.data["vpn_integration"])


class ResolverCrossOrgDefenseTests(AISTApiBase):

    """
    M-2: resolve_integration must log and ignore cross-org overrides even if they
    somehow exist in the DB, and fall back to the org default.
    """

    def setUp(self):
        super().setUp()
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization  # noqa: PLC0415

        self.org_pt = self.prod_type
        self.org = Organization.objects.create(name="Resolver Sec Org", product_type=self.org_pt)
        self.project.refresh_from_db()

        # Legitimate org-level VPN
        self.org_vpn = OrgIntegration.objects.create(
            organization=self.org, integration_type="VPN", name="Org VPN", is_active=True,
        )
        # Cross-org VPN (different org)
        other_pt = Product_Type.objects.create(name="CrossOrg PT Res")
        self.other_org = Organization.objects.create(name="CrossOrg Res", product_type=other_pt)
        self.cross_vpn = OrgIntegration.objects.create(
            organization=self.other_org, integration_type="VPN", name="Cross VPN",
        )

    def test_cross_org_override_is_rejected_and_default_remains_effective(self):
        from aist.integrations.resolver import resolve_integration  # noqa: PLC0415

        with self.assertRaises(IntegrityError), transaction.atomic():
            ProjectIntegrationOverride.objects.create(
                project=self.project,
                integration_type="VPN",
                org_integration=self.cross_vpn,
            )

        result = resolve_integration(self.project, OrgIntegrationType.VPN)
        # Must NOT return the cross-org integration
        self.assertIsNotNone(result)
        self.assertNotEqual(result.integration.pk, self.cross_vpn.pk)
        self.assertEqual(result.integration.pk, self.org_vpn.pk)


class ValidateStatusTaskBindingTests(AISTApiBase):

    """The validate status endpoint reveals a task's outcome only to the integration the task was dispatched for."""

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(
            name="Binding Test Org",
            product_type=self.prod_type,
        )
        self.project.refresh_from_db()

        self.my_integration = OrgIntegration.objects.create(
            organization=self.org, integration_type="GITHUB", name="My GitHub",
        )

    def _status(self, integration_id, task_result):
        url = reverse(
            "aist_api:org_integration_validate_status",
            kwargs={"integration_id": integration_id, "task_id": task_result.id},
        )
        with patch("aist.task_reports.AsyncResult", return_value=task_result):
            return self.client.get(url)

    def test_the_outcome_of_another_integrations_validation_is_not_revealed(self):
        other = OrgIntegration.objects.create(organization=self.org, integration_type="GITHUB", name="Other GitHub")
        with patch("aist.integrations.validation.validate_integration", return_value=(False, "bad creds")):
            finished = validate_integration_task.apply(args=[other.pk])

        resp = self._status(self.my_integration.pk, finished)

        self.assertEqual(resp.data, {"state": "PENDING", "done": False, "valid": None, "detail": ""})


# ---------------------------------------------------------------------------
# WorkItemProvider validate — async + VPN routing
# ---------------------------------------------------------------------------

class WorkItemProviderValidateAPITests(AISTApiBase):

    """
    POST /work-item-providers/<id>/validate/ must return 202 + task_id.
    GET  /work-item-providers/<id>/validate/<task_id>/ must poll result with
    provider_id binding to prevent cross-task disclosure.
    """

    def setUp(self):
        super().setUp()
        from dojo.models import Product_Type  # noqa: PLC0415

        from aist.models import Organization, WorkItemProvider  # noqa: PLC0415

        self.org_pt = Product_Type.objects.create(name="WIP Validate PT")
        self.org = Organization.objects.create(name="WIP Validate Org", product_type=self.org_pt)
        from dojo.models import Product_Type_Member  # noqa: PLC0415
        Product_Type_Member.objects.create(
            product_type=self.org_pt, user=self.user, role=self.role_maintainer,
        )
        self.provider = WorkItemProvider.objects.create(
            organization=self.org,
            provider_type="JIRA",
            name="Test Jira",
            base_url="https://jira.example.com",
        )

    def _validate_url(self, provider_id: int) -> str:
        return reverse("aist_api:work_item_provider_validate", kwargs={"provider_id": provider_id})

    def _status(self, provider_id: int, task_result):
        url = reverse(
            "aist_api:work_item_provider_validate_status",
            kwargs={"provider_id": provider_id, "task_id": task_result.id},
        )
        with patch("aist.task_reports.AsyncResult", return_value=task_result):
            return self.client.get(url)

    def _validated(self, provider, *, outcome=None, crash=None):
        with patch("aist.tasks.validate.validate_provider", return_value=outcome, side_effect=crash):
            return validate_work_item_provider_task.apply(args=[provider.pk], throw=False)

    @patch("aist.tasks.validate.validate_work_item_provider.delay")
    def test_post_returns_202_with_task_id(self, mock_delay):
        mock_delay.return_value = MagicMock(id="test-task-id")
        resp = self.client.post(self._validate_url(self.provider.pk))
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.data["task_id"], "test-task-id")
        mock_delay.assert_called_once_with(self.provider.pk)

    def test_status_success_matching_provider_id(self):
        resp = self._status(self.provider.pk, self._validated(self.provider, outcome=(True, "")))

        self.assertEqual(resp.data, {"state": "SUCCESS", "done": True, "valid": True, "detail": ""})

    def test_the_outcome_of_another_providers_validation_is_not_revealed(self):
        other = WorkItemProvider.objects.create(
            organization=self.org, provider_type="JIRA", name="Other Jira", base_url="https://other.example.test",
        )
        finished = self._validated(other, outcome=(False, "bad creds"))

        resp = self._status(self.provider.pk, finished)

        self.assertEqual(resp.data, {"state": "PENDING", "done": False, "valid": None, "detail": ""})

    def test_a_validation_that_crashes_is_reported_failed_without_its_error(self):
        finished = self._validated(self.provider, crash=RuntimeError("connection refused to 10.0.0.1"))

        resp = self._status(self.provider.pk, finished)

        self.assertEqual(
            resp.data,
            {"state": "FAILURE", "done": True, "valid": False, "detail": "The task failed — see server logs."},
        )

    def test_the_providers_ticket_options_listing_is_not_read_as_its_validation(self):
        with patch("aist.tasks.validate.ticket_options", return_value=TicketOptions(issue_types=["Bug"])):
            listing = list_work_item_provider_ticket_options.apply(args=[self.provider.pk, "APPSEC"])

        resp = self._status(self.provider.pk, listing)

        self.assertEqual(resp.data, {"state": "PENDING", "done": False, "valid": None, "detail": ""})

    def test_status_pending(self):
        resp = self._status(self.provider.pk, MagicMock(id="task-pending", state="PENDING"))

        self.assertEqual(resp.data, {"state": "PENDING", "done": False, "valid": None, "detail": ""})


class ValidateWorkItemProviderHelperTests(AISTApiBase):

    """
    validate_provider reaches the tracker through the provider's VPN sidecar when one is bound, directly otherwise,
    and reports a failure without its raw error.
    """

    SIDECAR_PROXY = "http://vpn-sidecar.test:1080"

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="Provider Validation Org", product_type=self.prod_type)
        self.sidecar_routes = []

    def _provider(self, provider_type="JIRA", vpn_integration=None):
        return WorkItemProvider.objects.create(
            organization=self.org,
            provider_type=provider_type,
            name="Tracker",
            base_url="https://tracker.example.test",
            api_token=secrets.token_urlsafe(),
            provider_config={"jira_email": "bot@example.test"},
            vpn_integration=vpn_integration,
        )

    @contextmanager
    def _sidecar(self, resolved, *, execution_id):
        """Stands in for the VPN sidecar: records what it was asked to route, and proxies only a bound VPN."""
        self.sidecar_routes.append(resolved.integration.pk if resolved else None)
        yield ("sidecar", self.SIDECAR_PROXY) if resolved else (None, None)

    def _validate(self, provider):
        with (
            patch("aist.utils.vpn.vpn_sidecar_context", side_effect=self._sidecar),
            patch("aist.work_items.backends.jira.GuardedJira") as jira,
        ):
            return validate_provider(provider), jira

    def test_a_provider_without_a_vpn_reaches_jira_directly(self):
        (valid, detail), jira = self._validate(self._provider())

        self.assertEqual((valid, detail), (True, ""))
        self.assertEqual(self.sidecar_routes, [None])
        self.assertIsNone(jira.call_args.kwargs["proxy_url"])

    def test_a_provider_behind_a_vpn_reaches_jira_through_its_sidecar(self):
        vpn = OrgIntegration.objects.create(organization=self.org, integration_type=OrgIntegrationType.VPN, name="Office VPN")

        (valid, _detail), jira = self._validate(self._provider(vpn_integration=vpn))

        self.assertTrue(valid)
        self.assertEqual(self.sidecar_routes, [vpn.pk])
        self.assertEqual(jira.call_args.kwargs["proxy_url"], self.SIDECAR_PROXY)

    def test_a_provider_type_without_a_tracker_backend_is_reported_unsupported(self):
        valid, detail = validate_provider(self._provider(provider_type="GENERIC"))

        self.assertFalse(valid)
        self.assertIn("not support", detail)

    def test_a_failure_to_reach_the_tracker_is_reported_without_its_raw_error(self):
        provider = self._provider()
        with patch("aist.utils.vpn.vpn_sidecar_context", side_effect=RuntimeError("connection refused to 10.0.0.1")):
            valid, detail = validate_provider(provider)

        self.assertFalse(valid)
        self.assertNotIn("10.0.0.1", detail)
        self.assertIn("see server logs", detail)
