from __future__ import annotations

from django.urls import reverse

from aist.test.project_fixtures import create_project
from aist.test.test_api import AISTApiBase


class AISTProjectListOrderingTests(AISTApiBase):

    """The projects table on /aist-admin/aist/projects/: the server orders its rows."""

    NAMES = ("Alpha service", "Test Product", "Zulu service")

    def setUp(self):
        super().setUp()
        self.login_as_superuser()
        self.url = reverse("aist:aist_project_list")
        zulu = create_project(name="Zulu service", product_type=self.prod_type, sla=self.sla)
        zulu.compilable = True
        zulu.save(update_fields=["compilable"])
        create_project(name="Alpha service", product_type=self.prod_type, sla=self.sla)

    def test_projects_are_listed_by_product_name_unless_another_order_is_asked_for(self):
        self.assertEqual(self.listed_in_order(self.url, self.NAMES), ["Alpha service", "Test Product", "Zulu service"])
        self.assertEqual(
            self.listed_in_order(self.url, self.NAMES, ordering="-product"),
            ["Zulu service", "Test Product", "Alpha service"],
        )

    def test_compilable_projects_can_be_listed_first(self):
        self.assertEqual(self.listed_in_order(self.url, self.NAMES, ordering="-compilable")[0], "Zulu service")

    def test_an_unknown_order_keeps_the_product_name_order(self):
        # Honoured, `-pk` would list the newest project first: Alpha, Zulu, Test.
        self.assertEqual(
            self.listed_in_order(self.url, self.NAMES, ordering="-pk"),
            ["Alpha service", "Test Product", "Zulu service"],
        )
