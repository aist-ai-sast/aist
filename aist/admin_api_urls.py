"""
Platform-administrator API, mounted behind AistAdminGuardMiddleware.

Every view here declares a platform-administrator authz (``PLATFORM_ADMIN`` or
``ResourcePolicy(audience=Audience.PLATFORM_ADMIN)``) and is mounted nowhere else:
project lifecycle, build scripts, pipeline launching, schedules, the launch queue,
repository import and DAST operation.
"""

from django.urls import path

from aist.api.dast_integrations import (
    DastIntegrationDisableAPI,
    DastIntegrationOnboardingDetailAPI,
    OrganizationDastIntegrationImportAPI,
)
from aist.api.dast_queue import (
    PipelineDastQueueAPI,
    PipelineDastQueueCommandAPI,
    PipelineDastQueueCommandOutcomeAPI,
    PipelineDastQueueRefreshAPI,
)
from aist.api.dast_target_onboarding import DastOnboardingCommandAPI, DastOnboardingTaskAPI, ProjectDastOnboardingAPI
from aist.api.dast_targets import (
    DastIntegrationCapabilitySyncAPI,
    OrganizationDastTargetCatalogAPI,
    ProjectDastBindingDetailAPI,
    ProjectDastBindingListCreateAPI,
)
from aist.api.finding_retests import (
    FindingRetestAPI,
    FindingsRetestAPI,
    FindingsRetestPreviewAPI,
    PipelineRetestAPI,
)
from aist.api.gerrit_integration import ImportProjectFromGerritAPI
from aist.api.gitea_integration import ImportProjectFromGiteaAPI
from aist.api.github_integration import (
    GithubConnectCallbackAPI,
    GithubImportConnectStartAPI,
    GithubImportExecuteAPI,
    GithubImportRepositoriesAPI,
)
from aist.api.gitlab_integration import ImportProjectFromGitlabAPI
from aist.api.launch_configs import (
    LaunchConfigDashboardListAPI,
    ProjectLaunchConfigActionDetailAPI,
    ProjectLaunchConfigActionListCreateAPI,
    ProjectLaunchConfigDetailAPI,
    ProjectLaunchConfigListCreateAPI,
    ProjectLaunchConfigStartAPI,
)
from aist.api.launch_schedules import (
    LaunchConfigScheduleAPI,
    LaunchScheduleBulkDisableAPI,
    LaunchScheduleListAPI,
    LaunchSchedulePreviewAPI,
    LaunchScheduleRunOnceAPI,
)
from aist.api.pipelines import PipelineDastRunAPI, PipelineStopAPI
from aist.api.project_versions import ProjectVersionScriptUpdateAPI
from aist.api.projects import (
    AISTProjectActiveScriptAPI,
    AISTProjectCreateAPI,
    AISTProjectDetailAPI,
    AISTProjectRegenerateAnalysisAPI,
    AISTProjectScriptListCreateAPI,
)
from aist.api.queue import (
    PipelineLaunchRequestCancelAPI,
    PipelineLaunchRequestClearDispatchedAPI,
    PipelineLaunchRequestDetailAPI,
    PipelineLaunchRequestListAPI,
)

app_name = "aist_admin_api"
urlpatterns = [
    # Projects and their build configuration.
    path("projects/", AISTProjectCreateAPI.as_view(), name="project_create"),
    path("projects/<int:project_id>/", AISTProjectDetailAPI.as_view(), name="project_detail"),
    path(
        "projects/<int:project_id>/regenerate-analysis/",
        AISTProjectRegenerateAnalysisAPI.as_view(),
        name="project_regenerate_analysis",
    ),
    path(
        "projects/<int:project_id>/scripts/",
        AISTProjectScriptListCreateAPI.as_view(),
        name="project_script_list_create",
    ),
    path(
        "projects/<int:project_id>/active-script/",
        AISTProjectActiveScriptAPI.as_view(),
        name="project_active_script",
    ),
    path(
        "projects/<int:project_id>/versions/<int:version_id>/script",
        ProjectVersionScriptUpdateAPI.as_view(),
        name="project_version_script_update",
    ),
    # Repository import.
    path("import_project_from_gitlab/", ImportProjectFromGitlabAPI.as_view(), name="import_project_from_gitlab"),
    path("import_project_from_gerrit/", ImportProjectFromGerritAPI.as_view(), name="import_project_from_gerrit"),
    path("import_project_from_gitea/", ImportProjectFromGiteaAPI.as_view(), name="import_project_from_gitea"),
    path("github/import/connect/start/", GithubImportConnectStartAPI.as_view(), name="github_import_connect_start"),
    path("github/import/connect/callback/", GithubConnectCallbackAPI.as_view(), name="github_connect_callback"),
    path("github/import/repositories/", GithubImportRepositoriesAPI.as_view(), name="github_import_repositories"),
    path("github/import/execute/", GithubImportExecuteAPI.as_view(), name="github_import_execute"),
    # Launching: presets, schedules, the launch queue and running pipelines.
    path(
        "projects/<int:project_id>/launch-configs/",
        ProjectLaunchConfigListCreateAPI.as_view(),
        name="project_launch_config_list_create",
    ),
    path(
        "projects/<int:project_id>/launch-configs/<int:config_id>/",
        ProjectLaunchConfigDetailAPI.as_view(),
        name="project_launch_config_detail",
    ),
    path(
        "projects/<int:project_id>/launch-configs/<int:config_id>/actions/",
        ProjectLaunchConfigActionListCreateAPI.as_view(),
        name="project_launch_config_action_list_create",
    ),
    path(
        "projects/<int:project_id>/launch-configs/<int:config_id>/actions/<int:action_id>/",
        ProjectLaunchConfigActionDetailAPI.as_view(),
        name="project_launch_config_action_detail",
    ),
    path(
        "projects/<int:project_id>/launch-configs/<int:config_id>/start/",
        ProjectLaunchConfigStartAPI.as_view(),
        name="project_launch_config_start",
    ),
    path("launch-configs/", LaunchConfigDashboardListAPI.as_view(), name="launch_config_dashboard_list"),
    path(
        "projects/<int:project_id>/launch-configs/<int:config_id>/schedule/",
        LaunchConfigScheduleAPI.as_view(),
        name="launch_config_schedule",
    ),
    path("launch-schedules/", LaunchScheduleListAPI.as_view(), name="launch_schedule_list"),
    path("launch-schedules/preview/", LaunchSchedulePreviewAPI.as_view(), name="launch_schedule_preview"),
    path("launch-schedules/bulk-disable/", LaunchScheduleBulkDisableAPI.as_view(), name="launch_schedule_bulk_disable"),
    path(
        "launch-schedules/<int:launch_schedule_id>/run-once/",
        LaunchScheduleRunOnceAPI.as_view(),
        name="launch_schedule_run_once",
    ),
    path("launch-requests/", PipelineLaunchRequestListAPI.as_view(), name="pipeline_launch_request_list"),
    path(
        "launch-requests/clear-dispatched/",
        PipelineLaunchRequestClearDispatchedAPI.as_view(),
        name="pipeline_launch_request_clear_dispatched",
    ),
    path(
        "launch-requests/<int:request_id>/",
        PipelineLaunchRequestDetailAPI.as_view(),
        name="pipeline_launch_request_detail",
    ),
    path(
        "launch-requests/<int:request_id>/cancel/",
        PipelineLaunchRequestCancelAPI.as_view(),
        name="pipeline_launch_request_cancel",
    ),
    path("pipelines/<str:pipeline_id>/stop/", PipelineStopAPI.as_view(), name="pipeline_stop"),
    # DAST operation.
    path(
        "organizations/<int:org_id>/dast-integration/import/",
        OrganizationDastIntegrationImportAPI.as_view(),
        name="organization_dast_integration_import",
    ),
    path(
        "dast-integrations/<int:integration_id>/onboarding/",
        DastIntegrationOnboardingDetailAPI.as_view(),
        name="dast_integration_onboarding_detail",
    ),
    path(
        "dast-integrations/<int:integration_id>/disable/",
        DastIntegrationDisableAPI.as_view(),
        name="dast_integration_disable",
    ),
    path("pipelines/<str:pipeline_id>/dast-run/", PipelineDastRunAPI.as_view(), name="pipeline_dast_run"),
    path("pipelines/<str:pipeline_id>/dast-queue/", PipelineDastQueueAPI.as_view(), name="pipeline_dast_queue"),
    path("pipelines/<str:pipeline_id>/dast-queue/refresh/", PipelineDastQueueRefreshAPI.as_view(),
         name="pipeline_dast_queue_refresh"),
    path("pipelines/<str:pipeline_id>/dast-queue/command/", PipelineDastQueueCommandAPI.as_view(),
         name="pipeline_dast_queue_command"),
    path("pipelines/<str:pipeline_id>/dast-queue/command/<str:request_id>/", PipelineDastQueueCommandOutcomeAPI.as_view(),
         name="pipeline_dast_queue_command_outcome"),
    path("pipelines/<str:pipeline_id>/retests/", PipelineRetestAPI.as_view(), name="pipeline_retests"),
    path("findings/retests/", FindingsRetestAPI.as_view(), name="findings_retest"),
    path("findings/retests/preview/", FindingsRetestPreviewAPI.as_view(), name="findings_retest_preview"),
    path("findings/<int:finding_id>/retests/", FindingRetestAPI.as_view(), name="finding_retests"),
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
]
