from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from aist.integrations import validation as integration_validation
from aist.integrations.dast_capability_sync import (
    SYNC_IN_FLIGHT_GRACE,
    DastCapabilitySyncTicket,
    run_dast_capability_sync,
    schedule_dast_capability_sync,
)
from aist.integrations.dast_validation import DastValidationTicket, run_dast_validation
from aist.models import (
    DastIntegrationState,
    DastIntegrationValidationState,
    OrgIntegration,
    OrgIntegrationType,
    WorkItemProvider,
)
from aist.task_reports import TaskPurpose, TaskReport, TaskSubject, ValidationOutcome
from aist.work_items.creation import ticket_options
from aist.work_items.validation import validate_provider

logger = logging.getLogger(__name__)


def _provider(provider_id: int) -> WorkItemProvider:
    return WorkItemProvider.objects.select_related("vpn_integration", "vpn_integration__vpn_secret").get(pk=provider_id)


@shared_task(name="aist.tasks.validate.validate_work_item_provider")
def validate_work_item_provider(provider_id: int, async_user_id=None) -> dict:
    """
    Validate a work-item provider in a worker, which can start the provider's VPN; return a report on the provider.

    A validation that cannot run fails the task.
    """
    valid, detail = validate_provider(_provider(provider_id))
    return TaskReport(
        subject=TaskSubject(purpose=TaskPurpose.PROVIDER_VALIDATION, object_id=provider_id),
        outcome=ValidationOutcome(valid=valid, detail=detail),
    ).as_result()


@shared_task(name="aist.tasks.validate.list_work_item_provider_ticket_options")
def list_work_item_provider_ticket_options(
    provider_id: int, project_key: str, issue_type: str = "", async_user_id=None,
) -> dict:
    """
    List the ticket options of the tracker project ``project_key`` in a worker, which can start the provider's VPN.

    Returns a report on the provider; a listing that cannot run fails the task.
    """
    return TaskReport(
        subject=TaskSubject(purpose=TaskPurpose.PROVIDER_TICKET_OPTIONS, object_id=provider_id),
        outcome=ticket_options(_provider(provider_id), project_key, issue_type),
    ).as_result()


@shared_task(name="aist.tasks.validate.validate_integration")
def validate_integration(integration_id: int, async_user_id=None) -> dict:
    """
    Validate an integration in a worker, which can start the integration's VPN; return a report on the integration.

    A validation that cannot run fails the task.
    """
    integration = OrgIntegration.objects.select_related("vpn_integration", "vpn_secret").get(pk=integration_id)
    valid, detail = integration_validation.validate_integration(integration)
    return TaskReport(
        subject=TaskSubject(purpose=TaskPurpose.INTEGRATION_VALIDATION, object_id=integration_id),
        outcome=ValidationOutcome(valid=valid, detail=detail),
    ).as_result()


@shared_task(name="aist.tasks.validate.validate_dast_integration", bind=True)
def validate_dast_integration(
    self,
    integration_id: int,
    generation: int,
    async_user_id=None,
) -> dict:
    del async_user_id
    ticket = DastValidationTicket(
        integration_id=integration_id,
        generation=generation,
        task_id=self.request.id,
    )
    return run_dast_validation(ticket, on_ready=schedule_dast_capability_sync)


@shared_task(name="aist.tasks.validate.refresh_dast_capability_catalogs", bind=True)
def refresh_dast_capability_catalogs(
    self,
    refresh_after_hours: int = 12,
    in_flight_grace_minutes: int = int(SYNC_IN_FLIGHT_GRACE.total_seconds() // 60),
    async_user_id=None,
) -> dict:
    """
    Keep every validated DAST catalog inside the freshness window launch readiness requires.

    Readiness refuses a launch once the catalog passes `DAST_CATALOG_MAX_AGE`, so without a
    periodic refresh an installation silently stops launching a day after onboarding: schedules
    just stop producing pipelines and nothing points at the cause. Refreshing at half the maximum
    age leaves room for one failed attempt before anything is rejected.

    Each pass only reserves a generation and publishes; the sync task itself does the network
    work and an ETag makes an unchanged catalog cheap.
    """
    del self, async_user_id
    now = timezone.now()
    due = (
        DastIntegrationState.objects.filter(
            validation_state=DastIntegrationValidationState.READY,
            integration__is_active=True,
            integration__integration_type=OrgIntegrationType.DAST,
        )
        .filter(
            Q(capabilities_synced_at__isnull=True)
            | Q(capabilities_synced_at__lte=now - timedelta(hours=refresh_after_hours)),
        )
        .exclude(sync_claimed_at__gt=now - timedelta(minutes=in_flight_grace_minutes))
        .values_list("integration_id", flat=True)
    )

    scheduled = 0
    skipped = 0
    for integration_id in list(due):
        try:
            schedule_dast_capability_sync(OrgIntegration.objects.get(pk=integration_id))
        except (ValueError, OrgIntegration.DoesNotExist):
            # The integration stopped being READY between the query and the reservation.
            # A later pass picks it up again; a refresh is never worth failing the whole tick.
            logger.info("Skipped DAST catalog refresh for integration=%s", integration_id)
            skipped += 1
        else:
            scheduled += 1
    return {"scheduled": scheduled, "skipped": skipped}


@shared_task(name="aist.tasks.validate.sync_dast_capabilities", bind=True)
def sync_dast_capabilities(
    self,
    integration_id: int,
    generation: int,
    async_user_id=None,
) -> dict:
    del async_user_id
    ticket = DastCapabilitySyncTicket(
        integration_id=integration_id,
        generation=generation,
        task_id=self.request.id,
    )
    result = run_dast_capability_sync(ticket)
    return {"_integration_id": result.integration_id, "generation": result.generation,
            "etag": result.etag, "error_code": result.error_code, "stale": result.stale}
