"""The admin console's page header: the product tab bar on a product's pages, breadcrumbs elsewhere."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils.crypto import get_random_string
from dojo.models import Product, Product_Type, SLA_Configuration


class AdminPageHeaderTests(TestCase):
    def setUp(self):
        sla = SLA_Configuration.objects.create(name="Header SLA")
        product_type = Product_Type.objects.create(name="Header PT")
        self.product = Product.objects.create(
            name="Header Product", description="d", prod_type=product_type, sla_configuration=sla,
        )
        user = get_user_model().objects.create_superuser(
            "header-admin", "header@example.test", get_random_string(16),
        )
        self.client.force_login(user)

    def test_a_product_page_shows_the_product_tab_bar(self):
        overview = reverse("view_product", args=[self.product.id])

        response = self.client.get(overview)

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertInHTML(
            f'<a href="{overview}" data-testid="product-tab-overview">'
            '<span class="fa-solid fa-earth-americas" aria-hidden="true"></span>'
            '<span class="hidden-xs">Overview</span>'
            "</a>",
            html,
        )
        self.assertInHTML(
            f'<a class="text-danger" href="{reverse("delete_product", args=[self.product.id])}">'
            '<i class="fa-solid fa-trash"></i>Delete'
            "</a>",
            html,
        )

    def test_a_page_outside_a_product_shows_the_breadcrumb_trail(self):
        components = reverse("components")

        response = self.client.get(components)

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn('data-testid="product-tab-overview"', html)
        self.assertInHTML(f'<a class="active" href="{components}">Components</a>', html)
