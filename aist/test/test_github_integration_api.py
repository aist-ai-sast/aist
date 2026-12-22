from __future__ import annotations

from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product, Product_Type_Member, Role, SLA_Configuration
from rest_framework.test import APIClient

from aist.api.github_integration import _fetch_repository_details
from aist.models import (
    AISTProject,
    AISTProjectVersion,
    Organization,
    RepositoryInfo,
    ScmGithubBinding,
    ScmType,
    VersionType,
)


class _AnalyzerConfigStub:
    @staticmethod
    def convert_languages(_languages):
        return ["python"]


class GithubIntegrationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_superuser(
            username="gh-admin",
            email="gh-admin@example.com",
            password="pass",  # noqa: S106
        )
        # A session login: the administrator API is guarded in middleware, before DRF authentication.
        self.client.force_login(self.user)
        SLA_Configuration.objects.bulk_create(
            [SLA_Configuration(id=1, name="SLA default")],
            ignore_conflicts=True,
        )
        self.sla = SLA_Configuration.objects.get(id=1)

    @patch("aist.api.github_integration._list_installation_repositories")
    def test_an_organization_owner_cannot_list_or_import_installation_repositories(self, mock_list_repos):
        org = Organization.objects.create(name="Org Member Import")
        owner = get_user_model().objects.create_user(username="gh-owner")
        owner_role, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner", "is_owner": True})
        Product_Type_Member.objects.create(product_type=org.ensure_product_type(), user=owner, role=owner_role)
        member_client = APIClient()
        member_client.force_login(owner)

        listed = member_client.get(
            reverse("aist_admin_api:github_import_repositories"),
            data={"organization_id": org.id, "installation_id": 77},
        )
        imported = member_client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": org.id, "installation_id": 77, "repositories": ["owner/repo"]},
            format="json",
        )

        self.assertEqual(listed.status_code, 403)
        self.assertEqual(imported.status_code, 403)
        mock_list_repos.assert_not_called()
        self.assertFalse(AISTProject.objects.filter(product__name="owner/repo").exists())

    @patch("aist.api.github_integration.settings.GITHUB_APP", {"NAME": "aist-app"})
    def test_connect_start_returns_github_redirect_url(self):
        org = Organization.objects.create(name="Org Connect")

        resp = self.client.post(
            reverse("aist_admin_api:github_import_connect_start"),
            data={"organization_id": org.id},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        redirect_url = resp.data["redirect_url"]
        self.assertIn("https://github.com/apps/aist-app/installations/new", redirect_url)
        parsed = urlparse(redirect_url)
        self.assertIn("state", parse_qs(parsed.query))

    @patch("aist.api.github_integration.settings.GITHUB_APP", {"NAME": "aist-app"})
    def test_connect_callback_redirects_with_installation(self):
        org = Organization.objects.create(name="Org Callback")
        start_resp = self.client.post(
            reverse("aist_admin_api:github_import_connect_start"),
            data={"organization_id": org.id},
            format="json",
        )
        state = parse_qs(urlparse(start_resp.data["redirect_url"]).query)["state"][0]

        callback_resp = self.client.get(
            reverse("aist_admin_api:github_connect_callback"),
            data={"state": state, "installation_id": 1001},
        )

        self.assertEqual(callback_resp.status_code, 302)
        self.assertIn("github_installation_id=1001", callback_resp.url)
        org.refresh_from_db()
        self.assertIsNotNone(org.product_type_id)

    @patch("aist.api.github_integration.settings.GITHUB_APP", {"NAME": "aist-app"})
    def test_an_app_still_configured_with_the_former_setup_url_completes_the_connect(self):
        org = Organization.objects.create(name="Org Former Setup URL")
        start_resp = self.client.post(
            reverse("aist_admin_api:github_import_connect_start"),
            data={"organization_id": org.id},
            format="json",
        )
        state = parse_qs(urlparse(start_resp.data["redirect_url"]).query)["state"][0]

        callback_resp = self.client.get(
            reverse("legacy_github_connect_callback"),
            data={"state": state, "installation_id": 1002},
            follow=True,
        )

        self.assertEqual(callback_resp.redirect_chain[0][1], 302)
        self.assertTrue(callback_resp.redirect_chain[0][0].startswith(reverse("aist_admin_api:github_connect_callback")))
        self.assertIn("github_installation_id=1002", callback_resp.redirect_chain[-1][0])

    @patch("aist.api.github_integration.settings.GITHUB_APP", {"NAME": "aist-app"})
    def test_connect_callback_rejects_reused_state(self):
        org = Organization.objects.create(name="Org Callback Replay")
        start_resp = self.client.post(
            reverse("aist_admin_api:github_import_connect_start"),
            data={"organization_id": org.id},
            format="json",
        )
        state = parse_qs(urlparse(start_resp.data["redirect_url"]).query)["state"][0]

        first_resp = self.client.get(
            reverse("aist_admin_api:github_connect_callback"),
            data={"state": state, "installation_id": 1001},
        )
        self.assertEqual(first_resp.status_code, 302)

        second_resp = self.client.get(
            reverse("aist_admin_api:github_connect_callback"),
            data={"state": state, "installation_id": 1001},
        )
        self.assertEqual(second_resp.status_code, 400)
        self.assertIn("state", second_resp.data)

    @patch("aist.api.github_integration._list_installation_repositories")
    def test_import_repositories_returns_repositories(self, mock_list_repos):
        org = Organization.objects.create(name="Org Repos")
        org.ensure_product_type()
        mock_list_repos.return_value = [
            {"id": 1, "full_name": "owner/repo", "private": True, "default_branch": "main"},
        ]

        resp = self.client.get(
            reverse("aist_admin_api:github_import_repositories"),
            data={"organization_id": org.id, "installation_id": 77},
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["installation_id"], 77)
        self.assertEqual(len(resp.data["repositories"]), 1)

    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_import_execute_creates_project_and_binding(self, mock_cfg, mock_list_repos, mock_fetch_details):
        org = Organization.objects.create(name="Org Import")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [
            {"id": 1, "full_name": "owner/repo", "private": True, "default_branch": "main"},
        ]
        mock_fetch_details.return_value = (
            {
                "html_url": "https://github.com/owner/repo",
                "description": "repo desc",
            },
            {"Python": 100},
        )

        resp = self.client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": org.id, "installation_id": 77, "repositories": ["owner/repo"]},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data["imported"]), 1)

        repo = RepositoryInfo.objects.get(type=ScmType.GITHUB, repo_owner="owner", repo_name="repo")
        binding = ScmGithubBinding.objects.get(scm=repo)
        self.assertEqual(binding.installation_id, 77)

        project = AISTProject.objects.get(repository=repo)
        self.assertEqual(project.organization_id, org.id)
        self.assertEqual(repo.base_url, "https://github.com")

    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_reimport_relinks_the_repository_and_keeps_the_languages_an_administrator_set(
        self, mock_cfg, mock_list_repos, mock_fetch_details,
    ):
        org = Organization.objects.create(name="Org Reimport")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [{"id": 1, "full_name": "owner/repo", "private": True, "default_branch": "main"}]
        mock_fetch_details.return_value = ({"html_url": "https://github.com/owner/repo", "description": "d"}, {"Python": 100})
        execute = reverse("aist_admin_api:github_import_execute")
        payload = {"organization_id": org.id, "installation_id": 77, "repositories": ["owner/repo"]}
        first = self.client.post(execute, data=payload, format="json")
        project = AISTProject.objects.get(pk=first.data["imported"][0]["aist_project_id"])
        repository_id = project.repository_id
        AISTProject.objects.filter(pk=project.pk).update(repository=None, supported_languages=["cpp"])

        again = self.client.post(execute, data=payload, format="json")

        self.assertEqual([item["aist_project_id"] for item in again.data["imported"]], [project.pk])
        project.refresh_from_db()
        self.assertEqual(project.repository_id, repository_id)
        self.assertEqual(project.supported_languages, ["cpp"])

    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_a_github_enterprise_server_path_prefix_is_kept_in_the_imported_repository(
        self, mock_cfg, mock_list_repos, mock_fetch_details,
    ):
        org = Organization.objects.create(name="Org GHE")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [{"id": 2, "full_name": "acme-tools/acme-tools", "private": True}]
        mock_fetch_details.return_value = (
            {"html_url": "https://ghe.example/github/acme-tools/acme-tools", "description": ""},
            {},
        )

        resp = self.client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": org.id, "installation_id": 78, "repositories": ["acme-tools/acme-tools"]},
            format="json",
        )

        self.assertEqual(len(resp.data["imported"]), 1, resp.data)
        repo = RepositoryInfo.objects.get(type=ScmType.GITHUB, repo_owner="acme-tools", repo_name="acme-tools")
        self.assertEqual(repo.base_url, "https://ghe.example/github")

    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_import_seeds_real_default_branch_not_hardcoded_master(self, mock_cfg, mock_list_repos, mock_fetch_details):
        """Regression: initial version must use the real default branch, not a hardcoded "master"."""
        org = Organization.objects.create(name="Org DefaultBranch")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [
            {"id": 1, "full_name": "owner/repo-db", "private": True, "default_branch": "main"},
        ]
        mock_fetch_details.return_value = (
            {
                "html_url": "https://github.com/owner/repo-db",
                "description": "repo desc",
                "default_branch": "main",
            },
            {"Python": 100},
        )

        resp = self.client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": org.id, "installation_id": 77, "repositories": ["owner/repo-db"]},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data["imported"]), 1)

        repo = RepositoryInfo.objects.get(type=ScmType.GITHUB, repo_owner="owner", repo_name="repo-db")
        project = AISTProject.objects.get(repository=repo)
        versions = list(AISTProjectVersion.objects.filter(project=project))
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].version, "main")
        self.assertEqual(versions[0].version_type, VersionType.GIT_BRANCH)

    @patch("aist.tasks.claude.analyze_project_after_import.delay")
    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_auto_analyze_targets_imported_default_branch(
        self, mock_cfg, mock_list_repos, mock_fetch_details, mock_analyze,
    ):
        org = Organization.objects.create(name="Org AutoAnalyze")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [
            {"id": 1, "full_name": "owner/repo-aa", "private": True, "default_branch": "trunk"},
        ]
        mock_fetch_details.return_value = (
            {"html_url": "https://github.com/owner/repo-aa", "description": "d", "default_branch": "trunk"},
            {"Python": 100},
        )

        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                reverse("aist_admin_api:github_import_execute"),
                data={
                    "organization_id": org.id,
                    "installation_id": 77,
                    "repositories": ["owner/repo-aa"],
                    "auto_analyze": True,
                },
                format="json",
            )

        self.assertEqual(resp.status_code, 200, resp.data)
        project = AISTProject.objects.get(repository__repo_owner="owner", repository__repo_name="repo-aa")
        trunk = project.versions.get(version="trunk", version_type=VersionType.GIT_BRANCH)
        mock_analyze.assert_called_once_with(project.id, trunk.id)

    @patch("aist.api.github_integration._import_github_repository")
    @patch("aist.api.github_integration._list_installation_repositories")
    def test_import_execute_returns_failed_item_details(self, mock_list_repos, mock_import_repo):
        org = Organization.objects.create(name="Org Import Failed")
        mock_list_repos.return_value = [
            {"id": 1, "full_name": "owner/repo-fail", "private": True, "default_branch": "main"},
        ]
        mock_import_repo.side_effect = RuntimeError("upstream api timeout")

        resp = self.client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": org.id, "installation_id": 77, "repositories": ["owner/repo-fail"]},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["imported"], [])
        self.assertEqual(len(resp.data["failed"]), 1)
        self.assertEqual(resp.data["failed"][0]["repo"], "owner/repo-fail")
        self.assertEqual(resp.data["failed"][0]["reason"], "import_failed")
        self.assertEqual(resp.data["failed"][0]["detail"], "upstream api timeout")

    @patch("aist.api.github_integration._fetch_repository_details")
    @patch("aist.api.github_integration._list_installation_repositories")
    @patch("aist.scm_import._load_analyzers_config")
    def test_importing_a_repository_another_organization_owns_keeps_its_binding(
        self, mock_cfg, mock_list_repos, mock_fetch_details,
    ):
        owner_org = Organization.objects.create(name="Owner Org")
        repo = RepositoryInfo.objects.create(
            type=ScmType.GITHUB, repo_owner="owner", repo_name="shared", base_url="https://github.com",
        )
        ScmGithubBinding.objects.create(scm=repo, installation_id=11)
        AISTProject.objects.create(
            product=Product.objects.create(
                name="Shared service", prod_type=owner_org.ensure_product_type(), sla_configuration=self.sla,
            ),
            supported_languages=[], compilable=False, profile={}, repository=repo,
        )
        importing_org = Organization.objects.create(name="Importing Org")
        mock_cfg.return_value = _AnalyzerConfigStub()
        mock_list_repos.return_value = [{"id": 2, "full_name": "owner/shared", "private": True, "default_branch": "main"}]
        mock_fetch_details.return_value = (
            {"html_url": "https://github.com/owner/shared", "description": "d", "default_branch": "main"},
            {"Python": 100},
        )

        resp = self.client.post(
            reverse("aist_admin_api:github_import_execute"),
            data={"organization_id": importing_org.id, "installation_id": 22, "repositories": ["owner/shared"]},
            format="json",
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["imported"], [])
        self.assertEqual([item["repo"] for item in resp.data["skipped"]], ["owner/shared"])
        self.assertEqual(ScmGithubBinding.objects.get(scm=repo).installation_id, 11)
        self.assertFalse(Product.objects.filter(name="owner/shared").exists())

    @patch("aist.api.github_integration.async_to_sync")
    @patch("aist.api.github_integration._afetch_repository_details")
    @patch("aist.api.github_integration._ensure_installation_exists")
    def test_fetch_repository_details_uses_async_github_client(
        self,
        mock_ensure,
        mock_afetch,
        mock_async_to_sync,
    ):
        installation = Mock()
        mock_ensure.return_value = installation
        runner = Mock(return_value=({"html_url": "https://github.com/owner/repo"}, {"Python": 100}))
        mock_async_to_sync.return_value = runner

        details, languages = _fetch_repository_details(77, "owner/repo")

        self.assertEqual(details["html_url"], "https://github.com/owner/repo")
        self.assertEqual(languages, {"Python": 100})
        mock_async_to_sync.assert_called_once_with(mock_afetch)
        runner.assert_called_once_with(installation, "owner/repo")
