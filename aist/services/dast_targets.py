from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from aist.models import (
    DastIntegrationValidationState,
    DastProjectBinding,
    DastTarget,
    OrgIntegration,
    OrgIntegrationType,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from aist.integrations.dast_config import DastTargetSnapshot


def refresh_dast_targets(
    integration: OrgIntegration,
    snapshots: Iterable[DastTargetSnapshot],
    *,
    seen_at=None,
) -> list[DastTarget]:
    if integration.integration_type != OrgIntegrationType.DAST:
        msg = "Target refresh requires a DAST integration."
        raise ValidationError(msg)
    parsed = list(snapshots)
    provider_ids = [snapshot.provider_id for snapshot in parsed]
    if len(provider_ids) != len(set(provider_ids)):
        msg = "DAST target refresh contains duplicate provider ids."
        raise ValidationError(msg)

    observed_at = seen_at or timezone.now()
    refreshed = []
    with transaction.atomic():
        OrgIntegration.objects.select_for_update().get(pk=integration.pk)
        for snapshot in parsed:
            wire_snapshot = snapshot.to_snapshot()
            target, _ = DastTarget.objects.update_or_create(
                integration=integration,
                provider_id=snapshot.provider_id,
                defaults={
                    "display_name": snapshot.display_name,
                    "contract_revision": snapshot.contract_revision,
                    "capability_revision": snapshot.capability_revision,
                    "schema_digest": snapshot.schema_digest,
                    "parameter_schema": wire_snapshot["parameter_schema"],
                    "provider_defaults": wire_snapshot["defaults"],
                    "repository_keys": list(snapshot.repository_keys),
                    "launch_requirements": wire_snapshot["launch_requirements"],
                    "autonomous_ready": snapshot.autonomous_ready,
                    "is_available": True,
                    "last_seen_at": observed_at,
                },
            )
            refreshed.append(target)
        stale = DastTarget.objects.filter(integration=integration).exclude(provider_id__in=provider_ids)
        stale.update(is_available=False)
    return refreshed


def touch_dast_targets(integration: OrgIntegration, *, seen_at=None) -> int:
    """Record that an unchanged catalog (304 or same ETag) still lists every available target."""
    return DastTarget.objects.filter(integration=integration, is_available=True).update(
        last_seen_at=seen_at or timezone.now(),
    )


def validate_dast_binding(candidate: DastProjectBinding, *, capability_revision: str, schema_digest: str) -> None:
    """Apply the catalog revision and model rules shared by every binding producer."""
    target = candidate.target
    state = getattr(target.integration, "dast_state", None)
    if state is None or state.validation_state != DastIntegrationValidationState.READY:
        raise ValidationError({"target_id": "DAST integration is not ready."})
    if not target.is_available:
        raise ValidationError({"target_id": "DAST target is no longer available."})
    if capability_revision != target.capability_revision:
        raise ValidationError({"capability_revision": "Target capability changed; reload the catalog."})
    if schema_digest != target.schema_digest:
        raise ValidationError({"schema_digest": "Target schema changed; reload the catalog."})
    candidate.full_clean(exclude=["id"], validate_unique=False, validate_constraints=False)


def save_dast_binding(*, project, target, capability_revision, schema_digest, source_repo_key,
                      enabled, parameter_snapshot) -> DastProjectBinding:
    """
    Save against the current catalog, serialized with refresh and integration retirement.

    Callers supply an authorized project and target. Validation runs again under the catalog's
    integration lock, since a serializer's earlier snapshot may change before it saves.
    """
    with transaction.atomic():
        OrgIntegration.objects.select_for_update().get(pk=target.integration_id)
        current = DastTarget.objects.select_related("integration__dast_state").get(pk=target.pk)
        candidate = DastProjectBinding(
            project=project, target=current, source_repo_key=source_repo_key,
            enabled=enabled, parameter_snapshot=parameter_snapshot,
        )
        validate_dast_binding(candidate, capability_revision=capability_revision, schema_digest=schema_digest)
        binding, _created = DastProjectBinding.objects.update_or_create(
            project=project, target=current,
            defaults={"source_repo_key": source_repo_key, "enabled": enabled, "parameter_snapshot": parameter_snapshot},
        )
        return binding
