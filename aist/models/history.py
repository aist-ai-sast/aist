"""Native pghistory registration; explicit snapshots keep new fields out until reviewed."""
from __future__ import annotations

import pghistory
from django.db import models

from aist.models.dast import DastProjectBinding, DastTestBinding
from aist.models.google_access import GoogleAccessRequest, GoogleAccountPolicy
from aist.models.invitations import Invitation
from aist.models.launching import AISTLaunchConfigAction, AISTProjectLaunchConfig, LaunchSchedule, PipelineLaunchRequest
from aist.models.organizations import Organization, OrgIntegration, OrgIntegrationBuildEnvVar, OrgIntegrationVPNSecret
from aist.models.pipelines import AISTPipeline
from aist.models.projects import AISTProject, AISTProjectScript, AISTProjectVersion, ProjectIntegrationOverride
from aist.models.work_items import TicketCreationSettings, WorkItemLink, WorkItemProvider


class PipelineTestMembership(AISTPipeline.tests.through):
    class Meta:
        proxy = True


class VersionFindingMembership(AISTProjectVersion.findings.through):
    class Meta:
        proxy = True


def _track(model, fields: tuple[str, ...], *, credentials: tuple[str, ...] = (), unrecorded: tuple[str, ...] = ()) -> None:
    trackers = [
        pghistory.InsertEvent(),
        pghistory.UpdateEvent(condition=pghistory.AnyChange(*fields, exclude_auto=True)),
        pghistory.DeleteEvent(),
    ]
    if credentials:
        # Fernet rewrites can change ciphertext even when plaintext is unchanged.
        trackers.append(pghistory.UpdateEvent("credentials_written", condition=pghistory.AnyChange(*credentials)))
    trackers.extend(
        pghistory.UpdateEvent(f"{field}_changed", condition=pghistory.AnyChange(field)) for field in unrecorded
    )
    pghistory.track(
        *trackers,
        fields=list(fields),
        model_name=f"{model.__name__}Event",
        obj_field=pghistory.ObjForeignKey(related_name="events", db_index=True),
        context_field=pghistory.ContextJSONField(),
        context_id_field=pghistory.ContextUUIDField(),
        append_only=True,
        meta={"indexes": [
            models.Index(fields=["pgh_obj", "-pgh_id"]),
            models.Index(fields=["pgh_created_at"]),
        ]},
    )(model)


def register_history() -> None:
    """Register regardless of ENABLE_AUDITLOG, keeping migration state deterministic."""
    _track(Organization, ("id", "name", "description", "product_type", "ai_default_filter",
                          "google_login_mode", "google_workspace_domains", "google_allowed_emails", "google_accept_requests"), unrecorded=("metadata",))
    _track(Invitation, ("id", "organization", "email", "role_id", "project_grants", "invited_by", "created", "expires_at",
                        "revision", "status", "delivery", "decided_by", "decided_at"))
    _track(GoogleAccessRequest, ("id", "uid", "email", "hosted_domain", "organization", "status", "user", "decided_by", "created", "decided_at"))
    _track(GoogleAccountPolicy, ("id", "user", "organization", "link_email", "link_expires_at", "prepared_by"))
    _track(AISTProject, (
        "id", "product", "supported_languages", "compilable", "repository", "ai_default_filter",
    ), unrecorded=("profile",))
    _track(AISTProjectVersion, (
        "id", "project", "version", "version_type", "description", "resolved_from_branch", "script",
        "source_archive", "source_archive_sha256", "last_resolved_commit",
    ), unrecorded=("metadata",))
    _track(AISTProjectScript, ("id", "project", "is_shared", "base_image", "sha256", "created_by"), unrecorded=("content",))
    _track(AISTPipeline, (
        "id", "project", "project_version", "trigger_project_version", "dast_binding", "execution_type",
        "status", "started", "finished_at", "pull_request",
    ))
    _track(DastProjectBinding, ("id", "project", "target", "source_repo_key", "enabled"), unrecorded=("parameter_snapshot",))
    _track(DastTestBinding, ("id", "test", "binding", "project_version", "repository"))
    _track(OrgIntegration, (
        "id", "organization", "integration_type", "name", "is_active", "vpn_integration", "created_by",
    ), credentials=("secret",), unrecorded=("config",))
    _track(ProjectIntegrationOverride, (
        "id", "project", "integration_type", "org_integration", "is_disabled",
    ), unrecorded=("config_override",))
    _track(OrgIntegrationBuildEnvVar, ("id", "integration", "name"), credentials=("value",))
    _track(OrgIntegrationVPNSecret, ("id", "integration", "tls_key_type"), credentials=(
        "ovpn_content", "ca_cert", "client_cert", "client_key", "tls_auth_key", "vpn_username", "vpn_password",
    ))
    _track(WorkItemProvider, (
        "id", "organization", "provider_type", "name", "base_url", "sync_enabled", "is_active",
        "vpn_integration",
    ), credentials=("api_token",), unrecorded=("provider_config",))
    _track(TicketCreationSettings, (
        "id", "provider", "enabled", "project_key", "issue_type", "priority_by_severity", "link_created_tickets",
    ))
    _track(WorkItemLink, (
        "id", "finding", "provider", "external_id", "external_key", "external_url", "title", "raw_status",
        "status_category", "created_by",
    ))
    _track(AISTProjectLaunchConfig, (
        "id", "project", "execution_type", "dast_binding", "trigger_project_version", "name", "description",
        "is_default",
    ), unrecorded=("params",))
    _track(AISTLaunchConfigAction, ("id", "launch_config", "trigger_status", "action_type"), unrecorded=("config",))
    _track(LaunchSchedule, ("id", "cron_expression", "enabled", "max_concurrent_runs", "launch_config"))
    _track(PipelineLaunchRequest, (
        "id", "origin", "execution_type", "project", "dast_binding", "trigger_project_version", "schedule",
        "launch_config", "requester", "api_token", "authority_kind", "state", "pipeline", "priority", "expires_at",
        "superseded_by", "failure_code",
    ))
    _track(PipelineTestMembership, ("id", "aistpipeline", "test"))
    _track(VersionFindingMembership, ("id", "aistprojectversion", "finding"))
