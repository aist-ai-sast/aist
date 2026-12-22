from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django_github_app.views import AsyncWebhookView
from dojo.user.views import login_view, logout_view
from dojo.utils import get_system_setting

from aist.views.auth import logout_all_devices_view
from aist.views.client_portal import client_portal_index
from aist.views.summaries import dashboard_summary, pipeline_summary, product_summary
from aist_site import views as aist_site_views
from aist_site.openapi import build_schema_custom_settings

urlpatterns = [
    path("", include("aist.sso.urls")),
    path(
        "",
        RedirectView.as_view(pattern_name="client_dashboard", permanent=False),
    ),
    path(
        "dashboard",
        client_portal_index,
        name="client_dashboard",
    ),
    path(
        "findings",
        client_portal_index,
        name="findings",
    ),
    path(
        "findings/",
        client_portal_index,
    ),
    path("findings/<int:finding_id>", client_portal_index, name="client_finding_detail"),
    path("products", client_portal_index, name="client_products"),
    path("pipelines", client_portal_index, name="client_pipelines"),
    path("calendar", client_portal_index, name="client_calendar"),
    path("search", client_portal_index, name="client_search"),
    path("settings", client_portal_index, name="client_settings"),
    path("integrations", client_portal_index, name="client_integrations"),
    path("users", client_portal_index, name="client_users"),
    path("aist-admin/aist/", include(("aist.urls", "aist"), namespace="aist")),
    path("aist-admin/api/v2/aist/", include("aist.admin_api_urls")),
    # A GitHub App whose Setup URL still names the former path keeps working.
    re_path(
        r"^{}api/v2/aist/github/import/connect/callback/$".format(get_system_setting("url_prefix")),
        RedirectView.as_view(pattern_name="aist_admin_api:github_connect_callback", query_string=True),
        name="legacy_github_connect_callback",
    ),
    path("aist/github_hook/", AsyncWebhookView.as_view(), name="aist_github_hook_public"),
    path("summary/products/", product_summary, name="client_product_summary"),
    path("summary/pipelines/", pipeline_summary, name="client_pipeline_summary"),
    path("summary/dashboard/", dashboard_summary, name="client_dashboard_summary"),
    re_path(
        r"^{}api/v2/aist/".format(get_system_setting("url_prefix")),
        include(("aist.api_urls", "aist_api")),
        name="aist_api",
    ),
    path("auth/login/", client_portal_index, name="client_login"),
    # Anonymous set-password page (emailed password reset link) — served by the SPA.
    re_path(r"^auth/set-password/[^/]+/[^/]+/?$", client_portal_index, name="client_set_password"),
    path("auth/logout/", logout_view, name="client_logout"),
    path("auth/logout-all/", logout_all_devices_view, name="client_logout_all_devices"),
    path(
        "aist-admin/api/v2/oa3/swagger-ui/",
        RedirectView.as_view(url="/aist-admin/api/v2/oa3/swagger-ui/aist/", permanent=False),
        name="admin_swagger_ui_oa3_root",
    ),
    path(
        "aist-admin/api/v2/oa3/swagger-ui/aist/",
        aist_site_views.AistOnlySpectacularSwaggerView.as_view(
            url="/aist-admin/api/v2/oa3/schema/?format=json",
        ),
        name="admin_swagger_ui_oa3_aist",
    ),
    path(
        "aist-admin/api/v2/oa3/swagger-ui/aist/dojo/",
        RedirectView.as_view(url="/aist-admin/api/v2/oa3/swagger-ui/dojo/", permanent=False),
        name="admin_swagger_ui_oa3_aist_dojo_redirect",
    ),
    path(
        "aist-admin/api/v2/oa3/swagger-ui/dojo/",
        aist_site_views.AistOnlySpectacularSwaggerView.as_view(
            url="/aist-admin/api/v2/oa3/schema/dojo/?format=json",
        ),
        name="admin_swagger_ui_oa3_dojo",
    ),
    path(
        "aist-admin/api/v2/oa3/schema/",
        aist_site_views.AistOnlySpectacularAPIView.as_view(
            custom_settings=build_schema_custom_settings(
                preprocessing_hook="aist_site.views.aist_only_preprocessing_hook",
            ),
        ),
        name="admin_schema_oa3_aist",
    ),
    path(
        "aist-admin/api/v2/oa3/schema/dojo/",
        aist_site_views.AistOnlySpectacularAPIView.as_view(
            custom_settings=build_schema_custom_settings(
                preprocessing_hook="aist_site.views.dojo_preprocessing_hook",
            ),
        ),
        name="admin_schema_oa3_dojo",
    ),
    path("aist-admin/login/", login_view),
    path("aist-admin/logout/", logout_view),
    path("aist-admin/", include("dojo.urls")),
    path(
        "api/v2/oa3/schema/",
        aist_site_views.AistOnlySpectacularAPIView.as_view(
            custom_settings=build_schema_custom_settings(
                preprocessing_hook="aist_site.views.aist_only_preprocessing_hook",
            ),
        ),
    ),
    path(
        "api/v2/oa3/swagger-ui/",
        aist_site_views.AistOnlySpectacularSwaggerView.as_view(
            url="/api/v2/oa3/schema/?format=json",
        ),
        name="swagger-ui_oa3_aist",
    ),
    path(
        "api/v2/oa3/schema/dojo/",
        aist_site_views.AistOnlySpectacularAPIView.as_view(
            custom_settings=build_schema_custom_settings(
                preprocessing_hook="aist_site.views.dojo_preprocessing_hook",
            ),
        ),
        name="schema_oa3_dojo",
    ),
    path(
        "api/v2/oa3/swagger-ui/dojo/",
        aist_site_views.AistOnlySpectacularSwaggerView.as_view(
            url="/api/v2/oa3/schema/dojo/?format=json",
        ),
        name="swagger-ui_oa3_dojo",
    ),
    re_path(r"^(?!aist-admin/|aist/|api/|projects_version/|auth/|assets/).*$", client_portal_index),
]

handler404 = aist_site_views.aist_not_found
handler403 = aist_site_views.aist_forbidden
handler500 = aist_site_views.aist_server_error
