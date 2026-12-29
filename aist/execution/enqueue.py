from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from aist.execution.contracts import LaunchAuthorityKind, LaunchSource, PipelineExecutionKind
from aist.execution.dast import build_dast_coalesce_key
from aist.execution.launch_request import (
    LaunchRequestSnapshotError,
    LaunchRequestSnapshots,
    validated_secret_free_json,
)
from aist.execution.observability import AuditContext, audit_event, record_queue_event
from aist.execution.retry import DEFAULT_LAUNCH_RETRY_POLICY
from aist.execution.sast import build_sast_coalesce_key, resolve_effective_sast_schedule
from aist.integrations.dast_readiness import check_dast_launch_readiness
from aist.launch_data import PipelineLaunchData
from aist.models import (
    AISTApiToken,
    AISTLaunchConfigAction,
    AISTProject,
    AISTProjectLaunchConfig,
    AISTProjectVersion,
    DastProjectBinding,
    LaunchSchedule,
    Organization,
    OrgIntegration,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
)
from aist.pipeline_args import PipelineArguments

if TYPE_CHECKING:
    from collections.abc import Mapping

    from django.contrib.auth.base_user import AbstractBaseUser


_MAX_CLIENT_REQUEST_KEY_LENGTH = 255
_ERR_ORGANIZATION = "Launch principal requires a persisted organization."
_ERR_PROJECT_ORGANIZATION = "Launch project must belong to the launch principal organization."
_ERR_USER = "User launch principal requires a persisted requester."
_ERR_PAT = "PAT launch principal requires a persisted token owned by the requester and organization."
_ERR_SYSTEM_PRINCIPAL = "System launch principal cannot carry a requester or PAT."
_ERR_AUTHORITY_SOURCE = "Launch authority kind is not valid for its source."
_ERR_CONFIG_PROJECT = "Launch configuration must belong to the launch project."
_ERR_SCHEDULE_CONFIG = "Launch schedule must belong to the launch configuration."
_ERR_CLIENT_KEY = "Client request key must be a non-blank string of at most 255 characters."
_ERR_IDEMPOTENCY_CONFLICT = "Client request key was already used with a different launch snapshot."


class LaunchEnqueueError(ValueError):

    """Raised when trusted producer context cannot form a valid launch request."""

    def __init__(self, detail: str, *, code: str = "ADMISSION_REJECTED"):
        self.code = code[:64]
        self.safe_detail = str(detail)[:512]
        super().__init__(self.safe_detail)


class LaunchIdempotencyConflictError(LaunchEnqueueError):

    """Raised when an idempotency key is replayed with a different immutable request."""


@dataclass(frozen=True, slots=True)
class LaunchPrincipal:

    """Server-built, secret-free producer identity; HTTP payloads never construct this value."""

    organization: Organization
    kind: LaunchAuthorityKind
    source: LaunchSource
    requester: AbstractBaseUser | None = None
    api_token: AISTApiToken | None = None

    def __post_init__(self) -> None:
        if self.organization is None or self.organization.pk is None:
            raise LaunchEnqueueError(_ERR_ORGANIZATION)
        if self.kind == LaunchAuthorityKind.USER:
            if self.requester is None or self.requester.pk is None or self.api_token is not None:
                raise LaunchEnqueueError(_ERR_USER)
        elif self.kind == LaunchAuthorityKind.PAT:
            if (
                self.requester is None
                or self.requester.pk is None
                or self.api_token is None
                or self.api_token.pk is None
                or self.api_token.user_id != self.requester.pk
                or self.api_token.organization_id != self.organization.pk
            ):
                raise LaunchEnqueueError(_ERR_PAT)
        elif self.requester is not None or self.api_token is not None:
            raise LaunchEnqueueError(_ERR_SYSTEM_PRINCIPAL)

        expected_kind = {
            LaunchSource.SCHEDULE: LaunchAuthorityKind.SCHEDULE,
            LaunchSource.SCM_WEBHOOK: LaunchAuthorityKind.SCM_WEBHOOK,
            LaunchSource.RECONCILER: LaunchAuthorityKind.RECONCILER,
        }.get(self.source)
        if expected_kind is not None and self.kind != expected_kind:
            raise LaunchEnqueueError(_ERR_AUTHORITY_SOURCE)
        if self.source == LaunchSource.MANUAL and self.kind not in {
            LaunchAuthorityKind.USER,
            LaunchAuthorityKind.PAT,
        }:
            raise LaunchEnqueueError(_ERR_AUTHORITY_SOURCE)

    @classmethod
    def for_user(
        cls,
        *,
        organization: Organization | None,
        requester: AbstractBaseUser,
        api_token: AISTApiToken | None = None,
    ) -> LaunchPrincipal:
        return cls(
            organization=organization,
            kind=LaunchAuthorityKind.PAT if api_token is not None else LaunchAuthorityKind.USER,
            source=LaunchSource.MANUAL,
            requester=requester,
            api_token=api_token,
        )

    @classmethod
    def for_schedule(cls, *, organization: Organization) -> LaunchPrincipal:
        return cls(
            organization=organization,
            kind=LaunchAuthorityKind.SCHEDULE,
            source=LaunchSource.SCHEDULE,
        )

    @classmethod
    def for_scm_webhook(cls, *, organization: Organization) -> LaunchPrincipal:
        return cls(
            organization=organization,
            kind=LaunchAuthorityKind.SCM_WEBHOOK,
            source=LaunchSource.SCM_WEBHOOK,
        )


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    request: PipelineLaunchRequest
    created: bool


def _client_request_key_hash(
    *,
    principal: LaunchPrincipal,
    project_id: int,
    client_request_key: str | None,
) -> str | None:
    if client_request_key is None:
        return None
    if (
        not isinstance(client_request_key, str)
        or not client_request_key.strip()
        or len(client_request_key) > _MAX_CLIENT_REQUEST_KEY_LENGTH
    ):
        raise LaunchEnqueueError(_ERR_CLIENT_KEY)
    namespace = {
        "organization_id": principal.organization.pk,
        "project_id": project_id,
        "source": principal.source.value,
        "kind": principal.kind.value,
        "requester_id": principal.requester.pk if principal.requester is not None else None,
        "api_token_id": principal.api_token.pk if principal.api_token is not None else None,
        "client_request_key": client_request_key,
    }
    canonical = json.dumps(namespace, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _launch_config_actions_snapshot(launch_config: AISTProjectLaunchConfig) -> list[dict]:
    return [
        action.as_action_payload()
        for action in AISTLaunchConfigAction.objects.filter(launch_config=launch_config).order_by("pk")
    ]


def _matches_existing(existing: PipelineLaunchRequest, values: dict[str, object]) -> bool:
    comparable_fields = (
        "origin",
        "execution_type",
        "project_id",
        "dast_binding_id",
        "trigger_project_version_id",
        "schedule_id",
        "launch_config_id",
        "requester_id",
        "api_token_id",
        "authority_kind",
        "params_snapshot",
        "capability_snapshot",
        "initial_launch_data_snapshot",
        "coalesce_key",
    )
    return all(getattr(existing, field) == values[field] for field in comparable_fields)


@dataclass(frozen=True, slots=True)
class _FrozenLaunch:

    """What one launch will run with, fixed under the project's lock."""

    execution_type: PipelineExecutionKind
    project: AISTProject
    params_snapshot: dict
    capability_snapshot: dict
    launch_data: dict
    dast_binding: DastProjectBinding | None = None
    trigger_project_version: AISTProjectVersion | None = None

    @classmethod
    def of(cls, arguments: PipelineArguments, *, launch_data: dict) -> _FrozenLaunch:
        """Lock what the launch depends on and freeze it. Call inside a transaction."""
        execution_type = PipelineExecutionKind(arguments.execution_type)
        if execution_type == PipelineExecutionKind.DAST:
            arguments = _ready_dast_arguments(arguments)
        else:
            _lock_project(arguments.project)
        try:
            snapshots = LaunchRequestSnapshots.from_values(
                params=arguments.params_snapshot,
                capability=arguments.capability_snapshot,
            )
        except (TypeError, ValueError, ValidationError, LaunchRequestSnapshotError) as exc:
            raise LaunchEnqueueError(str(exc)) from exc
        dast = arguments.dast if execution_type == PipelineExecutionKind.DAST else None
        return cls(
            execution_type=execution_type,
            project=arguments.project,
            params_snapshot=snapshots.params_snapshot(),
            capability_snapshot=snapshots.capability_snapshot(),
            launch_data=launch_data,
            dast_binding=dast.binding if dast is not None else None,
            trigger_project_version=dast.trigger_project_version if dast is not None else None,
        )

    def coalesce_key(
        self, *, schedule: LaunchSchedule | None, launch_config: AISTProjectLaunchConfig | None,
    ) -> str | None:
        if self.execution_type == PipelineExecutionKind.SAST:
            return build_sast_coalesce_key(
                project_id=self.project.pk,
                effective_project_version_id=(self.params_snapshot.get("project_version") or {}).get("id"),
                params_snapshot=self.params_snapshot,
                initial_launch_data_snapshot=self.launch_data,
                schedule=resolve_effective_sast_schedule(schedule=schedule, launch_config=launch_config),
            )
        return build_dast_coalesce_key(
            project_id=self.project.pk,
            binding_id=self.dast_binding.pk,
            integration_id=self.dast_binding.target.integration_id,
            trigger_project_version_id=_pk(self.trigger_project_version),
            params_snapshot=self.params_snapshot,
            capability_snapshot=self.capability_snapshot,
            retest=PipelineLaunchData(self.launch_data).retest,
        )


def _pk(instance) -> int | None:
    return instance.pk if instance is not None else None


def _lock_project(project: AISTProject) -> None:
    AISTProject.objects.select_for_update().only("pk").get(pk=project.pk)


def _ready_dast_arguments(arguments: PipelineArguments) -> PipelineArguments:
    """The DAST arguments re-read under the integration's and project's locks, or a refusal when DAST is not ready."""
    payload = arguments.dast
    OrgIntegration.objects.select_for_update().only("pk").get(pk=payload.binding.target.integration_id)
    _lock_project(arguments.project)
    binding = (
        DastProjectBinding.objects
        .select_related(
            "target__integration__dast_state",
            "target__integration__vpn_integration__vpn_secret",
        )
        .get(pk=payload.binding.pk, project=arguments.project)
    )
    try:
        frozen = PipelineArguments.for_dast(
            project=arguments.project,
            binding=binding,
            trigger_project_version=payload.trigger_project_version,
            raw_params=payload.parameters,
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise LaunchEnqueueError(str(exc)) from exc
    readiness = check_dast_launch_readiness(frozen)
    if not readiness.ready:
        codes = ", ".join(issue.code.value for issue in readiness.issues)
        detail = f"DAST launch is not ready: {codes}."
        raise LaunchEnqueueError(detail)
    return frozen


def _refuse_foreign_context(
    *,
    arguments: PipelineArguments,
    principal: LaunchPrincipal,
    launch_config: AISTProjectLaunchConfig | None,
    schedule: LaunchSchedule | None,
) -> None:
    project = arguments.project
    if project.pk is None or project.organization_id != principal.organization.pk:
        raise LaunchEnqueueError(_ERR_PROJECT_ORGANIZATION)
    if launch_config is not None and (
        launch_config.project_id != project.pk
        or PipelineExecutionKind(launch_config.execution_type) != PipelineExecutionKind(arguments.execution_type)
    ):
        raise LaunchEnqueueError(_ERR_CONFIG_PROJECT)
    if schedule is not None and (launch_config is None or schedule.launch_config_id != launch_config.pk):
        raise LaunchEnqueueError(_ERR_SCHEDULE_CONFIG)


def _frozen_launch_data(
    initial_launch_data: Mapping[str, object] | None, launch_config: AISTProjectLaunchConfig | None,
) -> dict:
    """The launch data to store: free of secrets, with the configuration's own actions and nobody else's."""
    try:
        launch_data = dict(initial_launch_data or {})
        launch_data.pop("launch_config_actions", None)
        if launch_config is not None:
            launch_data["launch_config_actions"] = _launch_config_actions_snapshot(launch_config)
        return validated_secret_free_json(launch_data, label="initial_launch_data_snapshot")
    except (LaunchRequestSnapshotError, TypeError, ValueError) as exc:
        raise LaunchEnqueueError(str(exc)) from exc


def _replay_of(key_hash: str | None, values: dict[str, object]) -> PipelineLaunchRequest | None:
    """The request this client key already made, or None; the same key for another launch is refused."""
    if key_hash is None:
        return None
    existing = PipelineLaunchRequest.objects.filter(client_request_key_hash=key_hash).first()
    if existing is not None and not _matches_existing(existing, values):
        raise LaunchIdempotencyConflictError(_ERR_IDEMPOTENCY_CONFLICT)
    return existing


def _create_or_replay(key_hash: str | None, values: dict[str, object]) -> EnqueueResult:
    if (existing := _replay_of(key_hash, values)) is not None:
        return EnqueueResult(request=existing, created=False)
    request = PipelineLaunchRequest(**values)
    try:
        request.full_clean(validate_unique=False)
        with transaction.atomic():
            request.save(force_insert=True)
    except IntegrityError:
        # A concurrent call with the same key saved first.
        if (existing := _replay_of(key_hash, values)) is None:
            raise
        return EnqueueResult(request=existing, created=False)
    except ValidationError as exc:
        raise LaunchEnqueueError(str(exc)) from exc
    return EnqueueResult(request=request, created=True)


def _supersede_pending(request: PipelineLaunchRequest) -> None:
    """Retire the waiting requests this one repeats."""
    if request.coalesce_key is None:
        return
    superseded_count = (
        PipelineLaunchRequest.objects
        .select_for_update()
        .filter(
            project_id=request.project_id,
            coalesce_key=request.coalesce_key,
            state=PipelineLaunchRequestState.PENDING,
        )
        .exclude(pk=request.pk)
        .update(
            state=PipelineLaunchRequestState.SUPERSEDED,
            superseded_by=request,
            failure_code="SUPERSEDED",
            failure_detail=f"Superseded by launch request {request.pk}.",
        )
    )
    if superseded_count:
        transaction.on_commit(
            lambda: record_queue_event(
                execution_type=request.execution_type,
                event="coalesced",
                amount=superseded_count,
            ),
        )


def enqueue_pipeline_launch(
    *,
    arguments: PipelineArguments,
    principal: LaunchPrincipal,
    launch_config: AISTProjectLaunchConfig | None = None,
    schedule: LaunchSchedule | None = None,
    client_request_key: str | None = None,
    initial_launch_data: Mapping[str, object] | None = None,
) -> EnqueueResult:
    """Validate, normalize, freeze, and atomically persist one durable launch intent."""
    _refuse_foreign_context(
        arguments=arguments, principal=principal, launch_config=launch_config, schedule=schedule,
    )
    launch_data = _frozen_launch_data(initial_launch_data, launch_config)
    key_hash = _client_request_key_hash(
        principal=principal,
        project_id=arguments.project.pk,
        client_request_key=client_request_key,
    )
    with transaction.atomic():
        launch = _FrozenLaunch.of(arguments, launch_data=launch_data)
        result = _create_or_replay(key_hash, {
            "origin": principal.source.value,
            "execution_type": launch.execution_type.value,
            "project_id": launch.project.pk,
            "dast_binding_id": _pk(launch.dast_binding),
            "trigger_project_version_id": _pk(launch.trigger_project_version),
            "schedule_id": _pk(schedule),
            "launch_config_id": _pk(launch_config),
            "requester_id": _pk(principal.requester),
            "api_token_id": _pk(principal.api_token),
            "authority_kind": principal.kind.value,
            "params_snapshot": launch.params_snapshot,
            "capability_snapshot": launch.capability_snapshot,
            "initial_launch_data_snapshot": launch.launch_data,
            "coalesce_key": launch.coalesce_key(schedule=schedule, launch_config=launch_config),
            "client_request_key_hash": key_hash,
            "expires_at": timezone.now() + DEFAULT_LAUNCH_RETRY_POLICY.max_age,
        })
        if not result.created:
            return result
        _supersede_pending(result.request)
        transaction.on_commit(
            lambda: audit_event(
                "pipeline_launch_enqueued",
                context=AuditContext(
                    organization_id=principal.organization.pk,
                    project_id=launch.project.pk,
                    binding_id=_pk(launch.dast_binding),
                    request_id=result.request.pk,
                    actor_id=_pk(principal.requester),
                ),
            ),
        )
    return result
