"""The project list tells each user which projects they may change, as the project's own policy decides."""
from __future__ import annotations

from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product_Member, Role

from aist.test.project_fixtures import create_project
from aist.test.test_api import AISTApiBase


class ProjectListCanOperateTests(AISTApiBase):

    def _listed(self, client) -> dict[int, list[str]]:
        resp = client.get(reverse("aist_api:project_list"))
        self.assertEqual(resp.status_code, 200, resp.data)
        rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
        return {row["id"]: row["allowed_actions"] for row in rows}

    def test_a_maintainer_may_operate_the_project(self):
        self.assertEqual(self._listed(self.client), {self.project.id: ["finding_edit", "project_operate", "risk_accept"]})

    def test_a_reader_sees_the_project_but_may_not_operate_it(self):
        reader = self.client_for_member("project_reader", Roles.Reader)

        self.assertEqual(self._listed(reader), {self.project.id: []})

    def test_another_organization_s_project_is_not_listed_even_to_its_writer_role_elsewhere(self):
        other_maintainer = self.client_for_member("other_maintainer", Roles.Maintainer, product_type=self.other_prod_type)

        self.assertEqual(self._listed(other_maintainer), {self.other_project.id: ["finding_edit", "project_operate", "risk_accept"]})

    def test_project_pages_expose_each_products_risk_setting_to_a_writer(self):
        sibling = create_project(name="Sibling", product_type=self.prod_type, sla=self.sla)
        for product, enabled in [(self.product, False), (sibling.product, True)]:
            product.enable_full_risk_acceptance = enabled
            product.save(update_fields=["enable_full_risk_acceptance"])
        writer = self.client_for_member("risk-writer", Roles.Writer)
        for offset, project in enumerate([self.project, sibling]):
            result = writer.get(reverse("aist_api:project_list"), {"limit": 1, "offset": offset}).json()
            row, = result["results"]
            self.assertEqual(row["id"], project.pk)
            self.assertIn("risk_accept", row["allowed_actions"])
            self.assertEqual(row["enable_full_risk_acceptance"], project == sibling)

    def test_read_only_override_hides_edits_on_that_project_alone(self):
        sibling = create_project(name="Sibling", product_type=self.prod_type, sla=self.sla)
        reader, _ = Role.objects.get_or_create(pk=Roles.Reader, defaults={"name": "Reader"})
        Product_Member.objects.create(product=sibling.product, user=self.user, role=reader)
        listed = self._listed(self.client)
        self.assertIn("finding_edit", listed[self.project.pk])
        self.assertEqual(listed[sibling.pk], [])
