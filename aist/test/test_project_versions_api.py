from __future__ import annotations

import io
import json
import zipfile

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from dojo.authorization.roles_permissions import Roles

from aist.models import AISTProjectScript, AISTProjectVersion, RepositoryInfo, ScmType, VersionType
from aist.test.project_fixtures import as_legacy_version_without_script
from aist.test.test_api import AISTApiBase
from aist.utils.report_import import ReportImportError, resolve_import_version


def _zip_with_files(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


class ProjectVersionCreateViewTests(AISTApiBase):

    """A platform administrator adds versions on the projects page; the form validates each one."""

    def setUp(self):
        super().setUp()
        self.page = self.administrator_client("version-admin")
        self.url = reverse("aist:project_version_create", kwargs={"project_id": self.project.id})

    def _post(self, **fields):
        return self.page.post(self.url, data={"description": "", "metadata": "{}", **fields})

    def test_an_uploaded_archive_becomes_a_version_whose_files_are_readable(self):
        upload = SimpleUploadedFile(
            "src.zip", _zip_with_files({"main.py": "print('ok')\n", "README.txt": "readme\n"}),
            content_type="application/zip",
        )

        resp = self._post(version_type=VersionType.FILE_HASH, source_archive=upload)

        self.assertEqual(resp.status_code, 200, resp.json().get("html"))
        version_id = resp.json()["version"]["id"]
        blob = self.client.get(
            reverse("aist_api:project_version_file_blob", kwargs={"project_version_id": version_id, "subpath": "main.py"}),
        )
        self.assertEqual(blob.status_code, 200)
        self.assertIn(b"print('ok')", b"".join(blob.streaming_content))

    def test_a_new_version_runs_the_projects_newest_script_revision(self):
        revision, _ = AISTProjectScript.get_or_create_for_project(
            content="#!/bin/bash\necho build acme\n", project=self.project, user=self.user,
        )

        resp = self._post(version_type=VersionType.GIT_BRANCH, version="release-2")

        self.assertEqual(resp.status_code, 200, resp.json().get("html"))
        version = AISTProjectVersion.objects.get(pk=resp.json()["version"]["id"])
        self.assertEqual(version.script_id, revision.pk)

    def test_a_git_version_requires_a_ref_and_an_archive_version_requires_an_archive(self):
        for version_type in (VersionType.GIT_HASH, VersionType.GIT_BRANCH, VersionType.FILE_HASH):
            with self.subTest(version_type=version_type):
                resp = self._post(version_type=version_type)
                self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.project.versions.count(), 1)

    def test_a_sourceless_type_is_not_offered(self):
        """A DAST target version is created by the import that produces its findings, never by hand."""
        resp = self._post(version_type=VersionType.DAST_TARGET, version="perimeter")

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(AISTProjectVersion.objects.filter(version_type=VersionType.DAST_TARGET).exists())

    def test_an_existing_version_is_not_created_twice(self):
        resp = self._post(version_type=VersionType.GIT_HASH, version=self.pv.version)

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.project.versions.filter(version=self.pv.version).count(), 1)

    def test_a_name_that_is_not_a_git_ref_is_refused(self):
        for version_type, name in (
            (VersionType.GIT_HASH, "../../acme/payroll/main"),
            (VersionType.GIT_BRANCH, "main/../../payroll"),
            (VersionType.GIT_BRANCH, "feature branch"),
        ):
            with self.subTest(version_type=version_type, name=name):
                resp = self._post(version_type=version_type, version=name)

                self.assertEqual(resp.status_code, 400)
                self.assertFalse(AISTProjectVersion.objects.filter(project=self.project, version=name).exists())


class ProjectVersionFileBlobTests(AISTApiBase):

    """Organization members read source files of their projects' versions; nobody reads another organization's."""

    def _archive_version(self, project, files: dict[str, str]) -> AISTProjectVersion:
        upload = SimpleUploadedFile("src.zip", _zip_with_files(files), content_type="application/zip")
        return AISTProjectVersion.objects.create(project=project, version_type=VersionType.FILE_HASH, source_archive=upload)

    def _blob(self, version: AISTProjectVersion, path: str):
        return self.client.get(
            reverse("aist_api:project_version_file_blob", kwargs={"project_version_id": version.id, "subpath": path}),
        )

    def test_a_file_missing_from_the_archive_is_not_found(self):
        version = self._archive_version(self.project, {"src/only.py": "print('ok')\n"})

        self.assertEqual(self._blob(version, "missing.py").status_code, 404)

    def test_file_blob_returns_404_when_source_archive_is_missing_in_storage(self):
        version = self._archive_version(self.project, {"src/only.py": "print('ok')\n"})
        archive_name = version.source_archive.name
        self.assertTrue(default_storage.exists(archive_name))
        default_storage.delete(archive_name)
        self.assertFalse(default_storage.exists(archive_name))

        blob_resp = self._blob(version, "src/only.py")

        self.assertEqual(blob_resp.status_code, 404)
        self.assertEqual(blob_resp.json(), {"detail": "File not found in version archive"})

    def test_file_blob_denies_other_product_version(self):
        other_version = self._archive_version(self.other_project, {"main.py": "print('other')\n"})

        self.assertEqual(self._blob(other_version, "main.py").status_code, 404)

    def test_report_import_refuses_a_commit_that_is_not_a_git_ref(self):
        self.project.repository = RepositoryInfo.objects.create(type=ScmType.GITHUB, repo_owner="acme", repo_name="widgets")
        self.project.save(update_fields=["repository"])

        with self.assertRaises(ReportImportError):
            resolve_import_version(self.project, "../../acme/payroll/main")

        self.assertFalse(AISTProjectVersion.objects.filter(project=self.project, version__contains="..").exists())


class ProjectVersionScriptGetAPITests(AISTApiBase):

    """GET on the per-version script endpoint with inheritance resolution."""

    def setUp(self):
        super().setUp()
        self.login_as_superuser()

    def _json(self, resp):
        return json.loads(resp.content.decode("utf-8") or "{}")

    def _url(self, project_id: int, version_id: int) -> str:
        return reverse(
            "aist_admin_api:project_version_script_update",
            kwargs={"project_id": project_id, "version_id": version_id},
        )

    def test_returns_versions_own_script(self):
        own_script = AISTProjectScript.objects.create(
            project=self.project,
            is_shared=False,
            content="#!/bin/bash\necho version-own\n",
        )
        self.pv.script = own_script
        self.pv.save(update_fields=["script"])

        resp = self.client.get(self._url(self.project.id, self.pv.id))
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        own_script.refresh_from_db()
        self.assertEqual(data["id"], own_script.id)
        self.assertEqual(data["content"].rstrip("\n"), own_script.content.rstrip("\n"))
        self.assertFalse(data["inherited"])
        self.assertEqual(data["source"], "version")
        self.assertFalse(data["is_shared"])

    def test_version_without_script_shows_shared_default_even_with_revisions(self):
        """The version runs the shared default, so an unbound revision must not be shown instead."""
        self.pv = as_legacy_version_without_script(self.pv)
        AISTProjectScript.objects.create(
            project=self.project,
            is_shared=False,
            content="#!/bin/bash\necho unbound\n",
        )

        resp = self.client.get(self._url(self.project.id, self.pv.id))
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertEqual(data["id"], AISTProjectScript.get_shared_default().id)
        self.assertTrue(data["inherited"])
        self.assertEqual(data["source"], "shared_default")
        self.assertTrue(data["is_shared"])

    def test_falls_back_to_shared_default_when_no_revisions(self):
        self.pv = as_legacy_version_without_script(self.pv)
        self.project.script_revisions.all().delete()

        resp = self.client.get(self._url(self.project.id, self.pv.id))
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertEqual(data["content"].rstrip("\n"), AISTProjectScript.get_shared_default().content.rstrip("\n"))
        self.assertTrue(data["inherited"])
        self.assertEqual(data["source"], "shared_default")
        self.assertTrue(data["is_shared"])

    def test_an_organization_maintainer_cannot_read_a_versions_script(self):
        maintainer = self.client_for_member("script-viewer", Roles.Maintainer, session=True)

        resp = maintainer.get(self._url(self.project.id, self.pv.id))

        self.assertEqual(resp.status_code, 403)

    def test_returns_404_for_version_not_in_project(self):
        # other_pv belongs to other_project, not self.project; must not leak.
        resp = self.client.get(self._url(self.project.id, self.other_pv.id))
        self.assertEqual(resp.status_code, 404)

    def test_returns_404_for_unknown_version(self):
        resp = self.client.get(self._url(self.project.id, 99999999))
        self.assertEqual(resp.status_code, 404)
