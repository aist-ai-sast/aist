"""Administrative DAST operations, mounted behind AistAdminGuardMiddleware."""

from django.urls import path

from aist.api.dast_queue import PipelineDastQueueAPI, PipelineDastQueueCommandAPI, PipelineDastQueueCommandOutcomeAPI
from aist.api.dast_target_onboarding import DastOnboardingCommandAPI, DastOnboardingTaskAPI, ProjectDastOnboardingAPI
from aist.api.dast_targets import (
    DastIntegrationCapabilitySyncAPI,
    OrganizationDastTargetCatalogAPI,
    ProjectDastBindingDetailAPI,
    ProjectDastBindingListCreateAPI,
)
from aist.api.org_integrations import OrgIntegrationListCreateAPI
from aist.api.pipelines import PipelineDastRunAPI

app_name = "aist_admin_api"
urlpatterns = [
    path("pipelines/<str:pipeline_id>/dast-run/", PipelineDastRunAPI.as_view(), name="pipeline_dast_run"),
    path("pipelines/<str:pipeline_id>/dast-queue/", PipelineDastQueueAPI.as_view(), name="pipeline_dast_queue"),
    path("pipelines/<str:pipeline_id>/dast-queue/command/", PipelineDastQueueCommandAPI.as_view(),
         name="pipeline_dast_queue_command"),
    path("pipelines/<str:pipeline_id>/dast-queue/command/<str:request_id>/", PipelineDastQueueCommandOutcomeAPI.as_view(),
         name="pipeline_dast_queue_command_outcome"),
    path("projects/<int:project_id>/dast-onboarding/", ProjectDastOnboardingAPI.as_view(),
         name="project_dast_target_onboarding"),
    path("dast-onboarding/<uuid:task_id>/", DastOnboardingTaskAPI.as_view(), name="dast_target_onboarding"),
    path("dast-onboarding/<uuid:task_id>/commands/<uuid:request_id>/", DastOnboardingCommandAPI.as_view(),
         name="dast_target_onboarding_command"),
    path("organizations/<int:org_id>/dast-targets/", OrganizationDastTargetCatalogAPI.as_view(),
         name="organization_dast_target_catalog"),
    path("dast-integrations/<int:integration_id>/sync-capabilities/", DastIntegrationCapabilitySyncAPI.as_view(),
         name="dast_integration_sync_capabilities"),
    path("projects/<int:project_id>/dast-bindings/", ProjectDastBindingListCreateAPI.as_view(),
         name="project_dast_binding_list_create"),
    path("dast-bindings/<int:binding_id>/", ProjectDastBindingDetailAPI.as_view(), name="project_dast_binding_detail"),
    path("organizations/<int:org_id>/integrations/", OrgIntegrationListCreateAPI.as_view(http_method_names=["get"]),
         name="org_integrations"),
]
