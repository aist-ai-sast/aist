from __future__ import annotations

from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from dojo.models import Product, Product_Type, SLA_Configuration
from rest_framework.test import APIClient

from aist.integrations.scm import repository_server_url
from aist.models import (
    AISTProject,
    AISTProjectVersion,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    RepositoryInfo,
    ScmGitlabBinding,
    ScmType,
    VersionType,
)
from aist.utils.secrets import MASKED_VALUE

TEST_GITLAB_TOKEN = "xtoken".removeprefix("x")
TEST_GITLAB_PAT = "xglpat-abcdef12345678".removeprefix("x")


class GitlabIntegrationAPITests(TestCase):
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
        return reverse("aist_admin_api:import_project_from_gitlab")

    def _create_gitlab_integration(
        self,
        org: Organization,
        *,
        secret: str | None = None,
        base_url: str = "https://gitlab.example.com",
    ):
        return OrgIntegration.objects.create(
            organization=org,
            integration_type=OrgIntegrationType.GITLAB,
            name=f"{org.name} GitLab",
            config={"base_url": base_url},
            secret=secret or TEST_GITLAB_TOKEN,
            is_active=True,
            created_by=self.user,
        )

    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_import_gitlab_project_happy_path(self, mock_delay, mock_cfg):
        org = Organization.objects.create(name="Org")
        integration = self._create_gitlab_integration(org)

        mock_cfg.return_value = Mock(convert_languages=Mock(return_value=["python"]))
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "group/my-repo",
            "description": "desc",
            "web_url": "https://gitlab.example.com/group/my-repo",
            "inferred_base": "https://gitlab.example.com",
            "langs_raw": {"Python": 80.0, "Go": 20.0},
        }

        resp = self.client.post(
            self._url(),
            data={
                "project_id": 123,
                "organization_id": org.id,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 201)
        self.assertIn("aist_project_id", resp.data)

        aist_project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        self.assertEqual(aist_project.organization_id, org.id)
        self.assertEqual(aist_project.repository.type, ScmType.GITLAB)
        org.refresh_from_db()
        self.assertIsNotNone(org.product_type_id)
        self.assertEqual(aist_project.product.prod_type_id, org.product_type_id)

        repo = RepositoryInfo.objects.get(id=resp.data["repository_id"])
        binding = ScmGitlabBinding.objects.get(scm=repo)
        self.assertEqual(binding.org_integration_id, integration.id)
        self.assertEqual(binding.org_integration.secret, TEST_GITLAB_TOKEN)
        self.assertEqual(binding.org_integration.integration_type, "GITLAB")

    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_import_seeds_real_default_branch_not_hardcoded_master(self, mock_delay, mock_cfg):
        """Regression: initial version must use the real default branch, not a hardcoded "master"."""
        org = Organization.objects.create(name="Org DefaultBranch")
        self._create_gitlab_integration(org)
        mock_cfg.return_value = Mock(convert_languages=Mock(return_value=["python"]))
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "group/my-repo",
            "description": "desc",
            "web_url": "https://gitlab.example.com/group/my-repo",
            "inferred_base": "https://gitlab.example.com",
            "default_branch": "main",
            "langs_raw": {"Python": 80.0},
        }

        resp = self.client.post(
            self._url(),
            data={"project_id": 123, "organization_id": org.id},
            format="json",
        )

        self.assertEqual(resp.status_code, 201, resp.data)
        aist_project = AISTProject.objects.get(id=resp.data["aist_project_id"])
        versions = list(AISTProjectVersion.objects.filter(project=aist_project))
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].version, "main")
        self.assertEqual(versions[0].version_type, VersionType.GIT_BRANCH)

    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_import_gitlab_project_returns_404(self, mock_delay):
        org = Organization.objects.create(name="Org 404")
        self._create_gitlab_integration(org)
        mock_delay.return_value.get.return_value = {"ok": False, "response_code": 404, "error": "Not Found"}

        resp = self.client.post(
            self._url(),
            data={
                "project_id": 999,
                "organization_id": org.id,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 404)

    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_import_gitlab_project_masks_token_in_error_detail(self, mock_delay):
        org = Organization.objects.create(name="Org 502")
        self._create_gitlab_integration(org, secret=TEST_GITLAB_PAT)
        mock_delay.return_value.get.return_value = {
            "ok": False,
            "response_code": 500,
            "error": f"GitLab API error: {MASKED_VALUE}",
        }

        resp = self.client.post(
            self._url(),
            data={
                "project_id": 999,
                "organization_id": org.id,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 502)
        self.assertNotIn(TEST_GITLAB_PAT, resp.data.get("detail", ""))
        self.assertIn("GitLab API error:", resp.data.get("detail", ""))
        self.assertIn(MASKED_VALUE, resp.data.get("detail", ""))

    def test_import_gitlab_project_requires_organization(self):
        resp = self.client.post(
            self._url(),
            data={
                "project_id": 123,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("organization_id", resp.data)

    def test_import_gitlab_project_requires_active_integration(self):
        org = Organization.objects.create(name="Org Missing Integration")
        resp = self.client.post(
            self._url(),
            data={
                "project_id": 123,
                "organization_id": org.id,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.data["detail"], "No active GitLab integration found for this organization.")

    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_import_gitlab_project_conflicts_on_existing_product_type_mismatch(self, mock_delay, mock_cfg):
        org = Organization.objects.create(name="Org A")
        self._create_gitlab_integration(org)
        other_pt = Product_Type.objects.create(name="Other PT")
        Product.objects.create(
            name="group/my-repo",
            description="desc",
            prod_type=other_pt,
            sla_configuration_id=1,
        )

        mock_cfg.return_value = Mock(convert_languages=Mock(return_value=["python"]))
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "group/my-repo",
            "description": "desc",
            "web_url": "https://gitlab.example.com/group/my-repo",
            "inferred_base": "https://gitlab.example.com",
            "langs_raw": {"Python": 100.0},
        }

        resp = self.client.post(
            self._url(),
            data={
                "project_id": 123,
                "organization_id": org.id,
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 409)

    # auto_analyze targets the branch version the import itself created — nothing else.

    def _import_with_auto_analyze(self, mock_delay, mock_cfg, *, default_branch: str | None):
        org = Organization.objects.create(name=f"Org AA {default_branch}")
        self._create_gitlab_integration(org)
        mock_cfg.return_value = Mock(convert_languages=Mock(return_value=["python"]))
        info = {
            "ok": True,
            "path_with_namespace": "group/analyzed-repo",
            "description": "desc",
            "web_url": "https://gitlab.example.com/group/analyzed-repo",
            "inferred_base": "https://gitlab.example.com",
            "langs_raw": {"Python": 100.0},
        }
        if default_branch:
            info["default_branch"] = default_branch
        mock_delay.return_value.get.return_value = info
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self._url(),
                data={"project_id": 321, "organization_id": org.id, "auto_analyze": True},
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        return AISTProject.objects.get(id=resp.data["aist_project_id"])

    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_queues_analysis_for_the_imported_default_branch(self, mock_delay, mock_cfg, mock_analyze):
        project = self._import_with_auto_analyze(mock_delay, mock_cfg, default_branch="main")

        main = project.versions.get(version="main", version_type=VersionType.GIT_BRANCH)
        mock_analyze.assert_called_once_with(project.id, main.id)
        # Until Claude binds its script, main runs the project's own copy of the default.
        self.assertEqual(main.script.project_id, project.id)

    @patch("aist.models.ScmGitlabBinding.get_project_info", return_value=None)
    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_unknown_default_branch_skips_analysis_with_warning(self, mock_delay, mock_cfg, mock_analyze, mock_info):
        with self.assertLogs("aist.scm_import", level="WARNING") as logs:
            self._import_with_auto_analyze(mock_delay, mock_cfg, default_branch=None)

        mock_analyze.assert_not_called()
        self.assertIn("auto-analyze not queued", "\n".join(logs.output))

    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_reimport_of_existing_project_does_not_queue_analysis(self, mock_delay, mock_cfg, mock_analyze):
        project = self._import_with_auto_analyze(mock_delay, mock_cfg, default_branch="main")
        mock_analyze.reset_mock()

        with self.assertLogs("aist.scm_import", level="WARNING"), self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                self._url(),
                data={"project_id": 321, "organization_id": project.organization_id, "auto_analyze": True},
                format="json",
            )

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["aist_project_id"], project.id)
        mock_analyze.assert_not_called()

    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_reimport_relinks_the_repository_and_keeps_the_languages_an_administrator_set(
        self, mock_delay, mock_cfg, mock_analyze,
    ):
        project = self._import_with_auto_analyze(mock_delay, mock_cfg, default_branch="main")
        repository_id = project.repository_id
        AISTProject.objects.filter(pk=project.pk).update(repository=None, supported_languages=["cpp", "python"])

        resp = self.client.post(
            self._url(), data={"project_id": 321, "organization_id": project.organization_id}, format="json",
        )

        self.assertEqual(resp.status_code, 201, resp.data)
        project.refresh_from_db()
        self.assertEqual(project.repository_id, repository_id)
        self.assertEqual(project.supported_languages, ["cpp", "python"])

    @patch("aist.scm_import._load_analyzers_config")
    @patch("aist.api.gitlab_integration.fetch_gitlab_project_info.delay")
    def test_importing_a_repository_another_organization_owns_keeps_its_binding(self, mock_delay, mock_cfg):
        owner_org = Organization.objects.create(name="Owner Org")
        owner_integration = self._create_gitlab_integration(owner_org)
        repo = RepositoryInfo.objects.create(
            type=ScmType.GITLAB, repo_owner="group", repo_name="shared", base_url="https://gitlab.example.com",
        )
        ScmGitlabBinding.objects.create(scm=repo, org_integration=owner_integration)
        AISTProject.objects.create(
            product=Product.objects.create(
                name="Shared service", prod_type=owner_org.ensure_product_type(), sla_configuration_id=1,
            ),
            supported_languages=[], compilable=False, profile={}, repository=repo,
        )
        importing_org = Organization.objects.create(name="Importing Org")
        self._create_gitlab_integration(importing_org)
        mock_cfg.return_value = Mock(convert_languages=Mock(return_value=["python"]))
        mock_delay.return_value.get.return_value = {
            "ok": True,
            "path_with_namespace": "group/shared",
            "description": "desc",
            "inferred_base": "https://gitlab.example.com",
            "langs_raw": {"Python": 100.0},
        }

        resp = self.client.post(
            self._url(), data={"project_id": 7, "organization_id": importing_org.id}, format="json",
        )

        self.assertEqual(resp.status_code, 409, resp.data)
        self.assertEqual(ScmGitlabBinding.objects.get(scm=repo).org_integration_id, owner_integration.id)
        self.assertFalse(Product.objects.filter(name="group/shared").exists())


class RepositoryServerUrlTests(TestCase):
    def test_a_subgroup_path_and_a_server_path_prefix_leave_the_server_url(self):
        self.assertEqual(
            repository_server_url("https://scm.example/gitlab/group/sub/repo", "group/sub/repo"),
            "https://scm.example/gitlab",
        )

    def test_a_web_url_not_ending_with_the_repository_path_gives_the_fallback(self):
        self.assertEqual(
            repository_server_url("https://scm.example/other/repo", "group/repo", fallback="https://scm.example"),
            "https://scm.example",
        )
