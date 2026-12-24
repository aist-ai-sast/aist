"""Require every public and administrative API view to use AISTAuthzMixin and a valid authz policy."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase
from django.urls import URLResolver
from dojo.authorization.roles_permissions import Roles
from dojo.models import Product, Product_Type, Product_Type_Member, Role
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from aist import admin_api_urls, api_urls
from aist.authz import (
    PLATFORM_ADMIN,
    Action,
    AISTAPIView,
    AISTAuthzMixin,
    Audience,
    ResourcePolicy,
    is_platform_admin_authz,
    is_valid_authz,
)
from aist.models import AISTApiToken, ApiTokenScope, Organization

_DAST_TENANT_ROUTE_NAMES = frozenset({
    "organization_dast_integration_import",
    "dast_integration_onboarding_detail",
    "dast_integration_disable",
    "organization_dast_target_catalog",
    "dast_integration_sync_capabilities",
    "project_dast_binding_list_create",
    "project_dast_binding_detail",
    "project_dast_launch_options",
    "pipeline_dast_coverage",
    "pipeline_dast_run",
    "pipeline_dast_queue",
    "pipeline_dast_queue_refresh",
    "pipeline_dast_queue_command",
    "pipeline_dast_queue_command_outcome",
    "project_dast_target_onboarding",
    "dast_target_onboarding",
    "dast_target_onboarding_command",
    "pipeline_stop",
    "project_launch_config_start",
    "aist_pipeline_import_validate",
    "aist_pipeline_import",
})


def _iter_view_classes(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _iter_view_classes(pattern.url_patterns)
            continue
        callback = pattern.callback
        view_class = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
        if view_class is not None:
            yield pattern, view_class


def _route(pattern, view_class):
    return getattr(pattern, "name", "?"), f"{view_class.__module__}.{view_class.__name__}"


def _nonconforming_views():
    bad = []
    for pattern, view_class in _iter_view_classes([*api_urls.urlpatterns, *admin_api_urls.urlpatterns]):
        conforms = (
            isinstance(view_class, type)
            and issubclass(view_class, AISTAuthzMixin)
            and is_valid_authz(getattr(view_class, "authz", None))
        )
        if not conforms:
            bad.append(_route(pattern, view_class))
    return bad


class AuthzConformanceTests(SimpleTestCase):

    def test_walker_finds_views(self):
        # Sanity: the enumeration actually resolves view classes from the URLconf.
        self.assertGreater(len(list(_iter_view_classes(api_urls.urlpatterns))), 0, "URLconf walker found no AIST views")
        self.assertGreater(
            len(list(_iter_view_classes(admin_api_urls.urlpatterns))), 0, "URLconf walker found no administrator views",
        )

    def test_every_aist_endpoint_uses_central_authz(self):
        bad = _nonconforming_views()
        self.assertEqual(
            bad, [],
            f"{len(bad)} AIST endpoint(s) do not use AISTAPIView + a valid authz: {bad}",
        )

    def test_every_administrator_route_admits_platform_administrators_only(self):
        tenant_declared = [
            _route(pattern, view_class)
            for pattern, view_class in _iter_view_classes(admin_api_urls.urlpatterns)
            if not is_platform_admin_authz(getattr(view_class, "authz", None))
        ]
        self.assertEqual(
            tenant_declared,
            [],
            "Every view mounted under /aist-admin/api/v2/aist/ must declare PLATFORM_ADMIN or "
            f"ResourcePolicy(audience=Audience.PLATFORM_ADMIN): {tenant_declared}",
        )

    def test_platform_administrator_views_are_never_mounted_on_the_tenant_api(self):
        leaked = [
            _route(pattern, view_class)
            for pattern, view_class in _iter_view_classes(api_urls.urlpatterns)
            if is_platform_admin_authz(getattr(view_class, "authz", None))
        ]
        self.assertEqual(
            leaked, [], f"Platform-administrator views must be mounted only in aist.admin_api_urls: {leaked}",
        )

    def test_dast_tenant_endpoints_cannot_use_public_authz(self):
        routed = {
            pattern.name: view_class
            for pattern, view_class in _iter_view_classes([*api_urls.urlpatterns, *admin_api_urls.urlpatterns])
            if pattern.name in _DAST_TENANT_ROUTE_NAMES
        }
        self.assertEqual(
            _DAST_TENANT_ROUTE_NAMES - set(routed),
            set(),
            "The DAST authz gate must enumerate every expected endpoint.",
        )
        invalid = {
            name: f"{view_class.__module__}.{view_class.__name__}"
            for name, view_class in routed.items()
            if not isinstance(getattr(view_class, "authz", None), ResourcePolicy)
        }
        self.assertEqual(
            invalid,
            {},
            "DAST endpoints must resolve objects through a scoped ResourcePolicy (tenant or platform-administrator "
            f"audience); PUBLIC, INTERNAL_SERVICE and PLATFORM_ADMIN are forbidden: {invalid}",
        )


class _AnsweringView(AISTAPIView, abstract=True):
    def get(self, request):
        return Response({"ok": True})


class _AdminView(_AnsweringView):
    authz = ResourcePolicy(
        resource=Product,
        read=Action.PRODUCT_READ,
        write=Action.PROJECT_OPERATE,
        audience=Audience.PLATFORM_ADMIN,
    )


class _AdminHelperView(_AnsweringView):
    authz = PLATFORM_ADMIN


class _TenantView(_AnsweringView):
    authz = ResourcePolicy(resource=Product, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)


class PlatformAdministratorPermissionTests(TestCase):

    """The base view itself refuses non-administrators: these requests reach the view without any middleware."""

    def setUp(self):
        product_type = Product_Type.objects.create(name="Authz conformance PT")
        self.organization = Organization.objects.create(name="Authz conformance org", product_type=product_type)
        self.maintainer = get_user_model().objects.create_user("authz-maintainer", "authz-maintainer@example.com")
        role, _ = Role.objects.get_or_create(id=Roles.Maintainer, defaults={"name": "Maintainer"})
        Product_Type_Member.objects.create(product_type=product_type, user=self.maintainer, role=role)
        self.administrator = get_user_model().objects.create_superuser("authz-admin", "authz-admin@example.com")
        self.factory = APIRequestFactory()

    def _status(self, view, *, user=None, bearer: str | None = None) -> int:
        headers = {"HTTP_AUTHORIZATION": f"Bearer {bearer}"} if bearer else {}
        request = self.factory.get("/conformance/", **headers)
        if user is not None:
            force_authenticate(request, user=user)
        return view.as_view()(request).status_code

    def test_only_a_platform_administrator_without_a_personal_token_reaches_an_administrator_view(self):
        _token, raw = AISTApiToken.issue(
            user=self.administrator, organization=self.organization, name="admin-pat", scope=ApiTokenScope.READ_WRITE,
        )
        for view in (_AdminView, _AdminHelperView):
            with self.subTest(view=view.__name__):
                self.assertEqual(self._status(view, user=self.maintainer), 403)
                self.assertEqual(self._status(view, bearer=raw), 403)
                self.assertEqual(self._status(view, user=self.administrator), 200)

    def test_a_tenant_view_admits_an_organization_member(self):
        self.assertEqual(self._status(_TenantView, user=self.maintainer), 200)


class PlatformAdministratorEnforcementTests(SimpleTestCase):

    def test_platform_administrator_view_cannot_override_permission_classes(self):
        with self.assertRaises(ImproperlyConfigured):
            class _LeakyAdminView(AISTAPIView):
                authz = ResourcePolicy(
                    resource=Product,
                    read=Action.PRODUCT_READ,
                    write=Action.PROJECT_OPERATE,
                    audience=Audience.PLATFORM_ADMIN,
                )
                permission_classes = [IsAuthenticated]

        with self.assertRaises(ImproperlyConfigured):
            class _LeakyAdminHelperView(AISTAPIView):
                authz = PLATFORM_ADMIN
                permission_classes = [IsAuthenticated]
