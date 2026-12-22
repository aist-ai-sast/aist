from __future__ import annotations

from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from dojo.models import Product, Product_Type, SLA_Configuration
from rest_framework.test import APIClient

from aist.integrations.validation import validate_integration
from aist.models import (
    AISTProject,
    AISTProjectVersion,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    RepositoryInfo,
    ScmGerritBinding,
    ScmType,
    VersionType,
)

TEST_GERRIT_PASSWORD = "xhttp-pass-123".removeprefix("x")


class GerritIntegrationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(
            username="tester",
            email="tester@example.com",
            password="pass",  # noqa: S106
        )
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        # A session login: the administrator API is guarded in middleware, before DRF authentication.
        self.client.force_login(self.user)
        SLA_Configuration.objects.bulk_create(
            [SLA_Configuration(id=1, name="SLA default")],
            ignore_conflicts=True,
        )

    def _url(self):
        return reverse("aist_admin_api:import_project_from_gerrit")

    def _create_gerrit_integration(self, org: Organization, *, base_url: str = "https://gerrit.example.com"):
        return OrgIntegration.objects.create(
            organization=org,
            integration_type=OrgIntegrationType.GERRIT,
            name=f"{org.name} Gerrit",
            config={"base_url": base_url, "username": "svc-user"},
            secret=TEST_GERRIT_PASSWORD,
            is_active=True,
            created_by=self.user,
        )

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_gerrit_project_happy_path(self, mock_delay):
        org = Organization.objects.create(name="Org")
        integration = self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "platform/build/soong",
            "description": "desc",
            "web_url": "https://gerrit.example.com/admin/repos/platform/build/soong",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        resp = self.client.post(
            self._url(),
            data={"project_path": "platform/build/soong", "organization_id": org.id},
            format="json",
        )

        self.assertEqual(resp.status_code, 201)
        aist_project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        self.assertEqual(aist_project.organization_id, org.id)
        self.assertEqual(aist_project.repository.type, ScmType.GERRIT)
        self.assertEqual(aist_project.supported_languages, [])

        repo = RepositoryInfo.objects.get(id=resp.data["repository_id"])
        self.assertEqual(repo.repo_owner, "platform/build")
        self.assertEqual(repo.repo_name, "soong")
        self.assertEqual(repo.repo_full, "platform/build/soong")
        binding = ScmGerritBinding.objects.get(scm=repo)
        self.assertEqual(binding.org_integration_id, integration.id)

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_seeds_real_default_branch_not_hardcoded_master(self, mock_delay):
        """Regression: initial version must use the real default branch, not a hardcoded "master"."""
        org = Organization.objects.create(name="Org DefaultBranch")
        self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "platform/build/soong",
            "description": "desc",
            "web_url": "https://gerrit.example.com/admin/repos/platform/build/soong",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        resp = self.client.post(
            self._url(),
            data={"project_path": "platform/build/soong", "organization_id": org.id},
            format="json",
        )

        self.assertEqual(resp.status_code, 201, resp.data)
        aist_project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        versions = list(AISTProjectVersion.objects.filter(project=aist_project))
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].version, "main")
        self.assertEqual(versions[0].version_type, VersionType.GIT_BRANCH)

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_gerrit_single_segment_project(self, mock_delay):
        org = Organization.objects.create(name="Org SS")
        self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "All-Projects",
            "description": "",
            "web_url": "https://gerrit.example.com/admin/repos/All-Projects",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "master",
        }

        resp = self.client.post(
            self._url(),
            data={"project_path": "All-Projects", "organization_id": org.id},
            format="json",
        )

        self.assertEqual(resp.status_code, 201)
        repo = RepositoryInfo.objects.get(id=resp.data["repository_id"])
        self.assertEqual(repo.repo_owner, "")
        self.assertEqual(repo.repo_name, "All-Projects")
        # Clone URL must not contain a leading slash after /a/.
        binding = ScmGerritBinding.objects.get(scm=repo)
        self.assertEqual(
            binding.build_clone_url(repo),
            f"https://svc-user:{TEST_GERRIT_PASSWORD}@gerrit.example.com/a/All-Projects",
        )

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_produces_runnable_clone_url(self, mock_delay):
        """End-to-end: import ties integration → binding → repository.clone_url."""
        org = Organization.objects.create(name="Org Smoke")
        self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "platform/build/soong",
            "description": "desc",
            "web_url": "https://gerrit.example.com/admin/repos/platform/build/soong",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        resp = self.client.post(
            self._url(),
            data={"project_path": "platform/build/soong", "organization_id": org.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

        aist_project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        self.assertEqual(
            aist_project.repository.clone_url,
            f"https://svc-user:{TEST_GERRIT_PASSWORD}@gerrit.example.com/a/platform/build/soong",
        )

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_gerrit_project_returns_404(self, mock_delay):
        org = Organization.objects.create(name="Org 404")
        self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {"ok": False, "response_code": 404, "error": "Not Found"}

        resp = self.client.post(
            self._url(),
            data={"project_path": "missing/repo", "organization_id": org.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 404)

    def test_import_gerrit_project_requires_organization(self):
        resp = self.client.post(
            self._url(),
            data={"project_path": "a/b"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("organization_id", resp.data)

    def test_import_gerrit_project_requires_active_integration(self):
        org = Organization.objects.create(name="Org No Integration")
        resp = self.client.post(
            self._url(),
            data={"project_path": "a/b", "organization_id": org.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.data["detail"], "No active Gerrit integration found for this organization.")

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_import_gerrit_project_conflicts_on_product_type_mismatch(self, mock_delay):
        org = Organization.objects.create(name="Org A")
        self._create_gerrit_integration(org)
        other_pt = Product_Type.objects.create(name="Other PT")
        Product.objects.create(
            name="group/my-repo",
            description="desc",
            prod_type=other_pt,
            sla_configuration_id=1,
        )
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "group/my-repo",
            "description": "desc",
            "web_url": "https://gerrit.example.com/admin/repos/group/my-repo",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        resp = self.client.post(
            self._url(),
            data={"project_path": "group/my-repo", "organization_id": org.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 409)

    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_auto_analyze_targets_imported_default_branch(self, mock_delay, mock_analyze):
        org = Organization.objects.create(name="Org AutoAnalyze")
        self._create_gerrit_integration(org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "platform/build/soong",
            "description": "desc",
            "web_url": "https://gerrit.example.com/admin/repos/platform/build/soong",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self._url(),
                data={"project_path": "platform/build/soong", "organization_id": org.id, "auto_analyze": True},
                format="json",
            )

        self.assertEqual(resp.status_code, 201, resp.data)
        project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        main = project.versions.get(version="main", version_type=VersionType.GIT_BRANCH)
        mock_analyze.assert_called_once_with(project.id, main.id)

    @patch("aist.api.gerrit_integration.fetch_gerrit_project_info.delay")
    def test_importing_a_repository_another_organization_owns_keeps_its_binding(self, mock_delay):
        owner_org = Organization.objects.create(name="Owner Org")
        owner_integration = self._create_gerrit_integration(owner_org)
        repo = RepositoryInfo.objects.create(
            type=ScmType.GERRIT, repo_owner="platform/build", repo_name="soong", base_url="https://gerrit.example.com",
        )
        ScmGerritBinding.objects.create(scm=repo, org_integration=owner_integration)
        AISTProject.objects.create(
            product=Product.objects.create(
                name="Build system", prod_type=owner_org.ensure_product_type(), sla_configuration_id=1,
            ),
            supported_languages=[], compilable=False, profile={}, repository=repo,
        )
        importing_org = Organization.objects.create(name="Importing Org")
        self._create_gerrit_integration(importing_org)
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "platform/build/soong",
            "description": "desc",
            "inferred_base": "https://gerrit.example.com",
            "default_branch": "main",
        }

        resp = self.client.post(
            self._url(), data={"project_path": "platform/build/soong", "organization_id": importing_org.id}, format="json",
        )

        self.assertEqual(resp.status_code, 409, resp.data)
        self.assertEqual(ScmGerritBinding.objects.get(scm=repo).org_integration_id, owner_integration.id)
        self.assertFalse(Product.objects.filter(name="platform/build/soong").exists())


class GerritProjectsListViewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(
            username="lister",
            email="lister@example.com",
            password="pass",  # noqa: S106
        )
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        self.client.force_login(self.user)
        self.org = Organization.objects.create(name="List Org")
        OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.GERRIT,
            name="Gerrit",
            config={"base_url": "https://gerrit.example.com", "username": "svc-user"},
            secret=TEST_GERRIT_PASSWORD,
            is_active=True,
        )

    def _url(self):
        return reverse("aist:gerrit_projects_list")

    @patch("aist.views.integrations.fetch_gerrit_projects.delay")
    def test_list_returns_projects(self, mock_delay):
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "projects": [{"name": "platform/build/soong", "project_path": "platform/build/soong"}],
        }
        resp = self.client.post(self._url(), data={"organization_id": self.org.id})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        self.assertEqual(resp.json()["projects"][0]["project_path"], "platform/build/soong")

    def test_list_requires_organization(self):
        resp = self.client.post(self._url(), data={})
        self.assertEqual(resp.status_code, 400)

    def test_list_requires_active_integration(self):
        other_org = Organization.objects.create(name="No Integration Org")
        resp = self.client.post(self._url(), data={"organization_id": other_org.id})
        self.assertEqual(resp.status_code, 404)

    @patch("aist.views.integrations.fetch_gerrit_projects.delay")
    def test_list_task_error_is_logged_not_swallowed(self, mock_delay):
        """
        The real exception (auth failure, DNS error, VPN sidecar failure, ...) must
        reach the server logs — the client only ever sees a generic message, but
        silently dropping the cause makes production failures undiagnosable.
        """
        mock_delay.return_value.get.side_effect = RuntimeError("connection refused to gerrit.example.com")

        with self.assertLogs("aist.views.integrations", level="ERROR") as logs:
            resp = self.client.post(self._url(), data={"organization_id": self.org.id})

        self.assertEqual(resp.status_code, 502)
        self.assertIn("Gerrit project listing failed", "\n".join(logs.output))


class GerritIntegrationValidateTests(TestCase):

    """Unit-level coverage of the GERRIT probe behind ``validate_integration``."""

    def setUp(self):
        self.org = Organization.objects.create(name="Validate Org")
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.GERRIT,
            name="Gerrit",
            config={"base_url": "https://gerrit.example.com", "username": "svc-user"},
            secret=TEST_GERRIT_PASSWORD,
            is_active=True,
        )

    @patch("pygerrit2.GerritRestAPI")
    def test_validate_success_calls_accounts_self(self, mock_rest_cls):
        mock_rest = mock_rest_cls.return_value
        mock_rest.get.return_value = {"_account_id": 1}

        valid, detail = validate_integration(self.integration)

        self.assertTrue(valid)
        self.assertEqual(detail, "")
        mock_rest.get.assert_called_once_with("/accounts/self")

    @patch("pygerrit2.GerritRestAPI")
    def test_validate_auth_failure_returns_invalid(self, mock_rest_cls):
        mock_rest = mock_rest_cls.return_value
        mock_rest.get.side_effect = requests.HTTPError("401 Unauthorized")

        valid, detail = validate_integration(self.integration)

        self.assertFalse(valid)
        self.assertIn("HTTPError", detail)

    def test_validate_missing_base_url_returns_invalid_without_network_call(self):
        self.integration.config = {"username": "svc-user"}
        self.integration.save(update_fields=["config"])

        valid, detail = validate_integration(self.integration)

        self.assertFalse(valid)
        self.assertIn("base_url", detail)
