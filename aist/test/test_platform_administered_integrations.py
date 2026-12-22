"""
DAST and build-environment integrations are platform-administered; a VPN stays the organization's.

An organization Maintainer manages the organization's other integrations, its VPN included,
and sees DAST and build-environment rows without being able to change them.
"""
from __future__ import annotations

from django.urls import reverse

from aist.models import Organization, OrgIntegration, OrgIntegrationType, ProjectIntegrationOverride
from aist.test.test_api import AISTApiBase


class PlatformAdministeredIntegrationTests(AISTApiBase):

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="Acme", product_type=self.prod_type)
        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})
        self.gitlab = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.GITLAB, name="corp-gitlab",
            config={"base_url": "https://gitlab.acme.example"},
        )
        self.build_env = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.BUILD_ENV, name="conan",
        )

    def _detail_url(self, integration: OrgIntegration) -> str:
        return reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})

    def _become_superuser(self):
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])

    def _listed_actions(self) -> dict[str, list[str]]:
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200, response.content[:300])
        return {row["name"]: row["allowed_actions"] for row in response.json()}

    def test_maintainer_sees_a_platform_administered_row_but_cannot_change_it(self):
        self.assertEqual(self._listed_actions(), {"corp-gitlab": ["org_manage"], "conan": []})

        patched = self.client.patch(self._detail_url(self.build_env), {"name": "renamed"}, format="json")
        validated = self.client.post(
            reverse("aist_api:org_integration_validate", kwargs={"integration_id": self.build_env.pk}),
        )
        deleted = self.client.delete(self._detail_url(self.build_env))

        self.assertEqual((patched.status_code, validated.status_code, deleted.status_code), (404, 404, 404))
        self.build_env.refresh_from_db()
        self.assertEqual(self.build_env.name, "conan")
        self.assertEqual(self.client.patch(self._detail_url(self.gitlab), {"name": "gitlab"}, format="json").status_code, 200)

    def test_maintainer_creates_its_own_vpn_but_not_dast_or_build_environment_integrations(self):
        for integration_type in (OrgIntegrationType.BUILD_ENV, OrgIntegrationType.DAST):
            with self.subTest(integration_type=integration_type):
                response = self.client.post(
                    self.list_url,
                    {"integration_type": integration_type, "name": f"new-{integration_type}", "config": {}},
                    format="json",
                )
                self.assertEqual(response.status_code, 403, response.content[:300])
        self.assertFalse(OrgIntegration.objects.filter(name__startswith="new-").exists())

        vpn = self.client.post(
            self.list_url,
            {"integration_type": "VPN", "name": "office", "config": {},
             "vpn_secret": {"ovpn_content": "client\ndev tun\nremote vpn.acme.example 1194\n"}},
            format="json",
        )
        self.assertEqual(vpn.status_code, 201, vpn.content[:300])
        self.assertEqual(vpn.json()["allowed_actions"], ["org_manage"])

    def test_platform_administrator_manages_the_same_rows(self):
        self._become_superuser()

        self.assertEqual(self._listed_actions(), {"corp-gitlab": ["org_manage"], "conan": ["org_manage"]})
        created = self.client.post(
            self.list_url,
            {"integration_type": "BUILD_ENV", "name": "staging", "config": {},
             "build_env": [{"name": "CONAN_LOGIN_USERNAME_ACME", "value": "ci-bot"}]},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content[:300])
        self.assertEqual(self.client.patch(self._detail_url(self.build_env), {"name": "prod"}, format="json").status_code, 200)

    def test_account_payload_names_the_types_the_account_may_create(self):
        maintainer_types = set(self.client.get(reverse("aist_api:me")).json()["manageable_integration_types"])
        self._become_superuser()
        administrator_types = set(self.client.get(reverse("aist_api:me")).json()["manageable_integration_types"])

        self.assertEqual(administrator_types, set(OrgIntegrationType.values))
        self.assertEqual(administrator_types - maintainer_types, {"DAST", "BUILD_ENV"})
        self.assertIn("VPN", maintainer_types)

    def test_only_a_platform_administrator_overrides_a_platform_administered_type_on_a_project(self):
        def override_url(integration_type):
            return reverse(
                "aist_api:project_integration_override_detail",
                kwargs={"project_id": self.project.pk, "integration_type": integration_type},
            )

        refused = self.client.put(override_url("BUILD_ENV"), {"is_disabled": True}, format="json")
        vpn = self.client.put(override_url("VPN"), {"is_disabled": True}, format="json")

        self.assertEqual(refused.status_code, 403, refused.content[:300])
        self.assertEqual(vpn.status_code, 200, vpn.content[:300])
        self.assertFalse(ProjectIntegrationOverride.objects.filter(integration_type="BUILD_ENV").exists())

        self._become_superuser()
        allowed = self.client.put(override_url("BUILD_ENV"), {"is_disabled": True}, format="json")
        self.assertEqual(allowed.status_code, 200, allowed.content[:300])
        self.assertEqual(self.client.delete(override_url("BUILD_ENV")).status_code, 204)

    def test_a_maintainer_cannot_remove_a_build_environment_override_an_administrator_set(self):
        override = ProjectIntegrationOverride.objects.create(
            project=self.project, integration_type=OrgIntegrationType.BUILD_ENV, org_integration=self.build_env,
        )
        url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "BUILD_ENV"},
        )

        refused = self.client.delete(url)

        self.assertEqual(refused.status_code, 403, refused.content[:300])
        self.assertTrue(ProjectIntegrationOverride.objects.filter(pk=override.pk).exists())
