"""A project's build configuration (script and builder image) is platform-administrator configuration."""

from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product

from aist.models import AISTProject, AISTProjectScript, AISTProjectVersion, ApiTokenScope
from aist.test.test_api import session_client
from aist.test.test_api_tokens import TokenTestBase

BASE_IMAGE = "registry.example/build/runtime@sha256:" + "a" * 64


class EnvironmentAuthorizationTests(TokenTestBase):
    def setUp(self):
        super().setUp()
        self.token_org = self._grant_write_role(self.user, role=Roles.Maintainer)
        self.other_org = self._grant_write_role(self.other, role=Roles.Maintainer)
        self.project = AISTProject.objects.create(product=Product.objects.get(prod_type=self.token_org.product_type))
        self.other_project = AISTProject.objects.create(product=Product.objects.get(prod_type=self.other_org.product_type))
        self.version = AISTProjectVersion.objects.create(project=self.project, version="main")
        self.other_version = AISTProjectVersion.objects.create(project=self.other_project, version="main")
        self.url = reverse("aist_admin_api:project_script_list_create", kwargs={"project_id": self.project.pk})

    def test_a_platform_administrator_edits_a_projects_script_and_builder_image(self):
        other_script_id = self.other_version.script_id

        response = session_client(self.superuser).post(
            self.url, {"content": "echo local", "base_image": BASE_IMAGE}, format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.version.refresh_from_db()
        self.assertEqual(self.version.script_id, response.data["id"])
        self.assertEqual(self.version.script.base_image, BASE_IMAGE)
        self.other_version.refresh_from_db()
        self.assertEqual(self.other_version.script_id, other_script_id)

    def test_a_personal_access_token_never_edits_build_configuration_even_a_superusers(self):
        shared = AISTProjectScript.get_shared_default()
        original = (shared.content, shared.base_image, shared.sha256)
        revisions = set(self.project.script_revisions.values_list("pk", flat=True))
        _, raw = self._issue(user=self.superuser, name="organization writer", scope=ApiTokenScope.READ_WRITE)
        client = self._bearer(raw)

        global_edit = client.post(
            self.url, {"scope": "global", "content": "echo changed", "base_image": BASE_IMAGE}, format="json",
        )
        local_edit = client.post(self.url, {"content": "echo local", "base_image": BASE_IMAGE}, format="json")

        self.assertEqual((global_edit.status_code, local_edit.status_code), (403, 403))
        shared.refresh_from_db()
        self.assertEqual((shared.content, shared.base_image, shared.sha256), original)
        self.assertEqual(set(self.project.script_revisions.values_list("pk", flat=True)), revisions)

    def test_an_organization_maintainer_edits_no_build_configuration_with_a_session_or_a_token(self):
        foreign = AISTProjectScript.objects.create(project=self.other_project, content="echo other configuration")
        self.other_version.script = foreign
        self.other_version.save(update_fields=["script", "updated"])
        own_script_id = self.version.script_id
        own_revisions = set(self.project.script_revisions.values_list("pk", flat=True))
        other_revisions = set(self.other_project.script_revisions.values_list("pk", flat=True))
        _, raw = self._issue(user=self.user, name="project writer", scope=ApiTokenScope.READ_WRITE)
        foreign_url = reverse("aist_admin_api:project_script_list_create", kwargs={"project_id": self.other_project.pk})

        for authentication, client in (("session", session_client(self.user)), ("token", self._bearer(raw))):
            with self.subTest(authentication=authentication):
                own = client.post(self.url, {"content": "echo mine", "base_image": BASE_IMAGE}, format="json")
                copied = client.post(
                    self.url, {"source_script_id": foreign.pk, "base_image": BASE_IMAGE}, format="json",
                )
                other = client.post(foreign_url, {"content": "echo denied", "base_image": BASE_IMAGE}, format="json")
                self.assertEqual((own.status_code, copied.status_code, other.status_code), (403, 403, 403))

        self.version.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(self.version.script_id, own_script_id)
        self.assertEqual(foreign.content, "echo other configuration")
        self.assertEqual(set(self.project.script_revisions.values_list("pk", flat=True)), own_revisions)
        self.assertEqual(set(self.other_project.script_revisions.values_list("pk", flat=True)), other_revisions)
