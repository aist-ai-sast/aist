"""
The project list tells each caller which integration types it may override on each project.

A Maintainer may override the organization's own types on a project it operates, but not the
platform-administered ones; a platform administrator may override every type; a Reader none.
"""
from __future__ import annotations

from django.urls import reverse
from dojo.authorization.roles_permissions import Roles

from aist.models import Organization, OrgIntegrationType
from aist.test.test_api import AISTApiBase

_OVERRIDABLE_BY_ADMINISTRATOR = sorted(
    integration_type for integration_type in OrgIntegrationType.values
    if integration_type != OrgIntegrationType.GOOGLE_AUTH
)


class ProjectOverridableIntegrationTypesTests(AISTApiBase):

    def setUp(self):
        super().setUp()
        Organization.objects.create(name="Acme overrides", product_type=self.prod_type)

    def _overridable_types(self, client) -> list[str]:
        response = client.get(reverse("aist_api:project_list"))
        self.assertEqual(response.status_code, 200, response.content[:300])
        rows = {row["id"]: row for row in response.json()["results"]}
        return rows[self.project.pk]["overridable_integration_types"]

    def test_a_maintainer_may_override_the_organizations_own_types_but_not_the_platform_administered_ones(self):
        overridable = self._overridable_types(self.client)

        self.assertIn(OrgIntegrationType.VPN, overridable)
        self.assertIn(OrgIntegrationType.GITLAB, overridable)
        self.assertNotIn(OrgIntegrationType.DAST, overridable)
        self.assertNotIn(OrgIntegrationType.BUILD_ENV, overridable)
        self.assertNotIn(OrgIntegrationType.GOOGLE_AUTH, overridable)

    def test_a_platform_administrator_may_override_every_type(self):
        self.login_as_superuser()

        self.assertEqual(self._overridable_types(self.client), _OVERRIDABLE_BY_ADMINISTRATOR)

    def test_a_reader_may_override_nothing(self):
        reader = self.client_for_member("overrides-reader", Roles.Reader)

        self.assertEqual(self._overridable_types(reader), [])
