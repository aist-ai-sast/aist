"""Durable, tenant-scoped delivery of DAST's declarative onboarding actions."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import tempfile
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import timedelta
from enum import StrEnum
from threading import Event, Thread

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files import File
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from jsonschema import Draft7Validator
from pydantic import TypeAdapter
from requests_toolbelt import MultipartEncoder
from rest_framework.exceptions import ValidationError as APIValidationError

from aist.authz import Action, queryset_for_action
from aist.authz.background import project_operation_actor
from aist.integrations.dast_capability_sync import prepare_dast_capability_sync, run_dast_capability_sync
from aist.integrations.dast_gateway_client import DastGatewayClientError, scoped_dast_gateway_client
from aist.integrations.dast_queue_contract import validate_onboarding_href
from aist.integrations.dast_target_onboarding_contract import (
    OnboardingDocument,
    OnboardingMethod,
    OnboardingTransport,
    PublishedBinding,
    TargetOnboardingContractError,
    normalise_document,
    normalise_published_bindings,
    normalise_task_view,
)
from aist.models import (
    DastIntegrationState,
    DastOnboardingCommandState,
    DastProjectBinding,
    DastTarget,
    DastTargetOnboarding,
    DastTargetOnboardingCommand,
    OrgIntegration,
    OrgIntegrationType,
)
from aist.services.dast_targets import save_dast_binding

logger = logging.getLogger(__name__)
DELETE_ACTION = "delete"


class OnboardingErrorCode(StrEnum):
    INTEGRATION_UNAVAILABLE = "INTEGRATION_UNAVAILABLE"
    INTEGRATION_NOT_READY = "INTEGRATION_NOT_READY"
    AUTHORITY_REVOKED = "AUTHORITY_REVOKED"
    ACTION_UNAVAILABLE = "ACTION_UNAVAILABLE"
    PROVIDER_CONTRACT_INVALID = "PROVIDER_CONTRACT_INVALID"
    INTERNAL_DELIVERY_ERROR = "INTERNAL_DELIVERY_ERROR"
    BINDING_AUTHORITY_REVOKED = "BINDING_AUTHORITY_REVOKED"
    BINDING_CATALOG_PENDING = "BINDING_CATALOG_PENDING"
    BINDING_REVIEW_REQUIRED = "BINDING_REVIEW_REQUIRED"


class OnboardingCommandError(ValueError):

    """A command cannot be admitted or delivered under its recorded authority and intent."""

    def __init__(self, message, *, code=OnboardingErrorCode.ACTION_UNAVAILABLE):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class BindingOutcome:
    target: str
    revision: str
    error_code: str = ""
    binding_id: int | None = None


_BINDING_OUTCOMES = TypeAdapter(dict[str, BindingOutcome])


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    state: DastOnboardingCommandState | None = None
    error_code: str = ""


class ClaimStatus(StrEnum):
    ACQUIRED = "acquired"
    MISSING = "missing"
    DISABLED = "disabled"
    BUSY = "busy"


@dataclass(frozen=True, slots=True)
class ClaimResult:
    status: ClaimStatus
    task: DastTargetOnboarding | None = None


def enqueue_command(task, *, request_id, requester, api_token, action, descriptor_digest, values, context,
                    attachment=None, attachments=None):
    with ExitStack() as files, ExitStack() as rollback_files:
        content_type = ""
        if attachments is not None:
            body = {**context, "request_id": str(request_id), "values": values}
            encoded = MultipartEncoder(
                fields=[("command", json.dumps(body, sort_keys=True, separators=(",", ":"))),
                        *(("attachments", (str(index), source, "application/octet-stream"))
                          for index, source in enumerate(attachments))],
                boundary=request_id.hex,
            )
            spool = files.enter_context(tempfile.TemporaryFile())
            shutil.copyfileobj(encoded, spool)
            spool.seek(0)
            attachment = File(spool)
            content_type = encoded.content_type
        digest = ""
        if attachment is not None:
            digest = hashlib.file_digest(attachment, "sha256").hexdigest()
            attachment.seek(0)
        with transaction.atomic():
            task = DastTargetOnboarding.objects.select_for_update().get(pk=task.pk)
            candidate = {
                "task": task, "requester": requester, "api_token": api_token, "token_bound": api_token is not None,
                "action": action, "descriptor_digest": descriptor_digest, "values": values, "context": context,
                "attachment_sha256": digest,
                "attachment_content_type": content_type,
            }
            existing = DastTargetOnboardingCommand.objects.filter(pk=request_id).first()
            if existing is not None:
                if any(getattr(existing, key) != value for key, value in candidate.items()):
                    msg = "Request identity is already in use."
                    raise OnboardingCommandError(msg)
                return existing
            if task.commands.filter(action=DELETE_ACTION, state=DastOnboardingCommandState.PENDING).exists() or task.provider_state == "deleting":
                msg = "This task is being deleted."
                raise OnboardingCommandError(msg)
            if action == DELETE_ACTION and not task.provider_task_id:
                if values or context or attachment is not None:
                    msg = "Deleting a local task accepts no input fields or attachments."
                    raise OnboardingCommandError(msg)
                command = DastTargetOnboardingCommand.objects.create(id=request_id, **candidate)
                task.next_refresh_at = timezone.now()
                task.save(update_fields=["next_refresh_at", "updated"])
                return command
            if not task.provider_task_id and task.commands.filter(state=DastOnboardingCommandState.PENDING).exists():
                msg = "The initial target request is still awaiting delivery."
                raise OnboardingCommandError(msg)
            document = normalise_document(task.document, task_id=task.provider_task_id)
            offered, body = _action_body(document, action, descriptor_digest, values, context, str(request_id))
            if action == DELETE_ACTION and offered.method != OnboardingMethod.DELETE:
                msg = "DAST does not offer task deletion."
                raise OnboardingCommandError(msg)
            multipart = offered.transport == OnboardingTransport.MULTIPART
            if multipart:
                field = offered.file_input.field if offered.file_input else ""
                if attachments is None or not field or len(values.get(field, [])) != len(attachments):
                    msg = "Each declared attachment requires one file."
                    raise OnboardingCommandError(msg)
                if offered.input_key != "values":
                    msg = "Multipart forms require a values envelope."
                    raise OnboardingCommandError(msg)
            if multipart != (attachments is not None) or (
                not multipart and (offered.transport == OnboardingTransport.FILE) != (attachment is not None)
            ):
                msg = "This action requires exactly the advertised upload transport."
                raise OnboardingCommandError(msg)
            command = DastTargetOnboardingCommand(
                id=request_id, **candidate, wire_method=offered.method, wire_href=offered.href, wire_body=body,
            )
            if attachment is not None:
                command.attachment.save("attachment", attachment, save=False)
                rollback_files.callback(command.attachment.storage.delete, command.attachment.name)
            command.save()
            task.next_refresh_at = timezone.now()
            task.save(update_fields=["next_refresh_at", "updated"])
        rollback_files.pop_all()
        return command


def _action_body(document: OnboardingDocument, action_id, digest, values, context, request_id):
    if document.contract_version != 1 or document.descriptor_digest != digest:
        msg = "DAST changed this form; reload before submitting."
        raise OnboardingCommandError(msg)
    action = next((item for item in document.actions if item.id == action_id), None)
    if action is None or action.context != context:
        msg = "DAST no longer offers this action at the displayed revision."
        raise OnboardingCommandError(msg)
    if not Draft7Validator(action.form_schema).is_valid(values):
        msg = "The submitted fields do not match the DAST form."
        raise OnboardingCommandError(msg)
    body = {**context, "request_id": request_id}
    if action.input_key:
        body[action.input_key] = values
    elif values:
        msg = "This action accepts no form fields."
        raise OnboardingCommandError(msg)
    return action, body


def _authorized(command, task):
    actor = project_operation_actor(project=task.project, requester=command.requester,
                                    api_token=command.api_token, token_bound=command.token_bound, administrative=True)
    return actor is not None and queryset_for_action(
        resource=OrgIntegration, action=Action.ORG_MANAGE, user=actor,
    ).filter(pk=task.integration_id).exists()


def _claim(task_id):
    now = timezone.now()
    with transaction.atomic():
        task = DastTargetOnboarding.objects.select_for_update(of=("self",)).filter(
            pk=task_id,
        ).first()
        if task is None:
            return ClaimResult(ClaimStatus.MISSING)
        if not _deliverable_tasks().filter(pk=task.pk).exists():
            return ClaimResult(ClaimStatus.DISABLED)
        if task.claim_until is not None and task.claim_until > now:
            return ClaimResult(ClaimStatus.BUSY)
        task.claim_token = uuid.uuid4()
        task.claim_until = now + timedelta(seconds=settings.AIST_DAST_ONBOARDING_LEASE_SECONDS)
        task.save(update_fields=["claim_token", "claim_until", "updated"])
        return ClaimResult(ClaimStatus.ACQUIRED, task)


def _owned(task):
    return DastTargetOnboarding.objects.filter(pk=task.pk, claim_token=task.claim_token,
                                              claim_until__gt=timezone.now())


@contextmanager
def _keep_claim(task):
    """Renew delivery ownership while VPN setup or a provider request is still in progress."""
    stop = Event()
    interval = settings.AIST_DAST_ONBOARDING_LEASE_SECONDS / 3

    def renew():
        try:
            while not stop.wait(interval):
                close_old_connections()
                renewed = _owned(task).update(
                    claim_until=timezone.now() + timedelta(seconds=settings.AIST_DAST_ONBOARDING_LEASE_SECONDS),
                )
                if not renewed:
                    return
        except DatabaseError as error:
            logger.warning("DAST onboarding claim %s could not renew: %s", task.pk, type(error).__name__)
        finally:
            connections.close_all()

    heartbeat = Thread(target=renew, name=f"dast-onboarding-claim-{task.pk}", daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        stop.set()
        heartbeat.join(timeout=interval)


def _store_document(task, payload):
    if task.provider_task_id or "task_id" in payload:
        view = normalise_task_view(payload, task_id=task.provider_task_id)
        if view.revision < task.provider_revision:
            msg = "DAST returned an older conversation revision."
            raise TargetOnboardingContractError(msg)
        task.provider_task_id = view.task_id
        task.provider_revision = view.revision
        task.provider_state = view.state
        task.document = asdict(view.document)
        task.published_bindings = [asdict(receipt) for receipt in view.published_bindings]
    else:
        task.document = asdict(normalise_document(payload))


def _next_command(task):
    return task.commands.filter(state=DastOnboardingCommandState.PENDING).select_related(
        "requester", "api_token__user",
    ).first()


def _prepare_command(task, command):
    document = normalise_document(task.document, task_id=task.provider_task_id)
    digest, context = command.descriptor_digest, command.context
    if command.action == DELETE_ACTION and not command.wire_method:
        offered = next((item for item in document.actions if item.id == DELETE_ACTION), None)
        if offered is None or offered.method != OnboardingMethod.DELETE:
            msg = "DAST does not offer task deletion."
            raise OnboardingCommandError(msg)
        digest, context = document.descriptor_digest, offered.context
    action, body = _action_body(document, command.action, digest, command.values, context, str(command.pk))
    with transaction.atomic():
        if not _owned(task).select_for_update().exists():
            return False
        command.wire_method = action.method
        command.wire_href = action.href
        command.wire_body = body
        command.save(update_fields=["wire_method", "wire_href", "wire_body", "updated"])
    return True


def _unbound_publications(task) -> list[PublishedBinding]:
    outcomes = _BINDING_OUTCOMES.validate_python(task.binding_results)
    return [receipt for receipt in normalise_published_bindings(task.published_bindings)
            if receipt.key not in outcomes or outcomes[receipt.key].binding_id is None]


def _binding_authority(task, receipt, accepted_command):
    command = task.commands.filter(pk=receipt.request_id).select_related("requester", "api_token__user").first()
    accepted = (command is not None and (command.state == DastOnboardingCommandState.ACCEPTED
                or (accepted_command is not None and command.pk == accepted_command.pk)))
    return (accepted and command.wire_body.get("proposal_digest") == receipt.proposal_digest
            and _authorized(command, task))


def _published_target(task, receipt):
    binding = receipt.binding
    return DastTarget.objects.filter(
        integration_id=task.integration_id, provider_id=receipt.target, is_available=True,
        capability_revision=binding.capability_revision, schema_digest=binding.schema_digest,
    ).first()


def _reconcile_bindings(task, *, accepted_command, client_context_factory):
    """Join provider receipts to the ordinary catalog and binding owner, never create a scan."""
    if not _owned(task).exists():
        return
    pending = _unbound_publications(task)
    authorized = [receipt for receipt in pending if _binding_authority(task, receipt, accepted_command)]
    sync_error = ""
    if any(_published_target(task, receipt) is None for receipt in authorized):
        try:
            ticket = prepare_dast_capability_sync(task.integration)
            result = run_dast_capability_sync(ticket, client_context_factory=client_context_factory)
            sync_error = result.error_code
        except (ValueError, DastIntegrationState.DoesNotExist):
            sync_error = OnboardingErrorCode.INTEGRATION_NOT_READY
    for receipt in pending:
        # The integration lifecycle takes this lock before deleting conversations or targets.
        # Follow the same order; never hold either row lock across a gateway/VPN call.
        with transaction.atomic():
            integration = OrgIntegration.objects.select_for_update().filter(pk=task.integration_id).first()
            if integration is None or not integration.is_active or not _owned(task).select_for_update().exists():
                return
            result = _bind_publication(task, receipt, accepted_command, sync_error)
            task.binding_results[receipt.key] = asdict(result)
            _owned(task).update(binding_results=task.binding_results)


def _bind_publication(task, receipt, accepted_command, sync_error) -> BindingOutcome:
    if not _binding_authority(task, receipt, accepted_command):
        return BindingOutcome(receipt.target, receipt.revision, OnboardingErrorCode.BINDING_AUTHORITY_REVOKED)
    target = _published_target(task, receipt)
    if target is None:
        code = sync_error or OnboardingErrorCode.BINDING_CATALOG_PENDING
        if not sync_error and DastTarget.objects.filter(
            integration_id=task.integration_id, provider_id=receipt.target, is_available=True,
        ).exists():
            code = OnboardingErrorCode.BINDING_REVIEW_REQUIRED
        return BindingOutcome(receipt.target, receipt.revision, code)
    existing = DastProjectBinding.objects.filter(project=task.project, target=target).first()
    if existing is not None:
        # Publication recovery preserves the operator's existing binding settings.
        return BindingOutcome(receipt.target, receipt.revision, binding_id=existing.pk)
    try:
        binding = save_dast_binding(project=task.project, target=target, enabled=True, **asdict(receipt.binding))
    except ValidationError:
        return BindingOutcome(receipt.target, receipt.revision, OnboardingErrorCode.BINDING_REVIEW_REQUIRED)
    return BindingOutcome(receipt.target, receipt.revision, binding_id=binding.pk)


def process_task(task_id, *, client_context_factory=scoped_dast_gateway_client):
    """One recoverable delivery cycle. Celery carries only the local task id, never operator input."""
    claim = _claim(task_id)
    if claim.status != ClaimStatus.ACQUIRED:
        logger.info("DAST onboarding delivery %s skipped: %s", task_id, claim.status)
        return
    with _keep_claim(claim.task):
        _deliver(claim.task, client_context_factory=client_context_factory)


def _delivery_authorized(task, command):
    """Reload authority after blocking I/O; retain the original claim and immutable wire request."""
    current = _owned(task).select_related("integration", "project").first()
    if current is None:
        return False
    integration = current.integration
    if (integration.integration_type != OrgIntegrationType.DAST or not _deliverable_tasks().filter(pk=current.pk).exists()
            or integration.organization_id != current.project.organization_id):
        msg = "Integration is unavailable."
        raise OnboardingCommandError(msg, code=OnboardingErrorCode.INTEGRATION_UNAVAILABLE)
    if command is not None:
        principal = current.commands.filter(pk=command.pk).select_related("requester", "api_token__user").first()
        if principal is None or not _authorized(principal, current):
            msg = "Delivery authority was revoked."
            raise OnboardingCommandError(msg, code=OnboardingErrorCode.AUTHORITY_REVOKED)
    return True


def _exchange(task, command, client) -> DeliveryOutcome:
    if not _delivery_authorized(task, command):
        return DeliveryOutcome()
    if command is None or not command.wire_method:
        _store_document(task, client.onboarding_read(task.provider_task_id))
    if command is None:
        return DeliveryOutcome()
    if not command.wire_method and not _prepare_command(task, command):
        return DeliveryOutcome()
    try:
        validate_onboarding_href(command.wire_href, task_id=task.provider_task_id)
        OnboardingMethod(command.wire_method)
    except (APIValidationError, ValueError) as error:
        msg = "The saved action no longer addresses this conversation."
        raise OnboardingCommandError(msg) from error
    if not _delivery_authorized(task, command):
        return DeliveryOutcome()
    # A lost answer is retried with the exact proposal and revision the operator approved.
    response = client.onboarding_command(
        task_id=task.provider_task_id, method=command.wire_method,
        href=command.wire_href, body=command.wire_body,
        **({"attachment": command.attachment,
            **({"attachment_content_type": command.attachment_content_type} if command.attachment_content_type else {})}
           if command.attachment_sha256 else {}),
    )
    if response.get("code"):
        return DeliveryOutcome(DastOnboardingCommandState.REFUSED, str(response["code"])[:64])
    _store_document(task, response)
    return DeliveryOutcome(DastOnboardingCommandState.ACCEPTED)


def _deliver(task, *, client_context_factory):
    command = _next_command(task)
    outcome = DeliveryOutcome()
    try:
        if not _delivery_authorized(task, command):
            return
        if command is not None and command.action == DELETE_ACTION and not task.provider_task_id:
            task.provider_state = "deleted"
            outcome = DeliveryOutcome(DastOnboardingCommandState.ACCEPTED)
            return
        with client_context_factory(task.integration, execution_id=f"dast-onboarding-{task.pk}") as client:
            outcome = _exchange(task, command, client)
            if task.provider_state not in {"deleting", "deleted"}:
                _reconcile_bindings(
                    task, accepted_command=command if outcome.state == DastOnboardingCommandState.ACCEPTED else None,
                    client_context_factory=lambda *_args, **_kwargs: nullcontext(client),
                )
    except OnboardingCommandError as error:
        outcome = DeliveryOutcome(DastOnboardingCommandState.REFUSED, error.code)
    except TargetOnboardingContractError:
        outcome = DeliveryOutcome(error_code=OnboardingErrorCode.PROVIDER_CONTRACT_INVALID)
    except DastGatewayClientError as error:
        outcome = DeliveryOutcome(error_code=error.code)
    except Exception as error:
        outcome = DeliveryOutcome(error_code=OnboardingErrorCode.INTERNAL_DELIVERY_ERROR)
        logger.error("DAST onboarding delivery %s failed: %s", task.pk, type(error).__name__)
        raise
    finally:
        _finish_delivery(task, command, outcome)


def _finish_delivery(task, command, outcome: DeliveryOutcome):
    with transaction.atomic():
        if not _owned(task).select_for_update().exists():
            return
        if task.provider_state == "deleted" and not outcome.error_code:
            for stored in task.commands.exclude(attachment=""):
                stored.attachment.delete(save=False)
            _owned(task).delete()
            return
        if command is not None and outcome.state is not None:
            command.state = outcome.state
            command.error_code = outcome.error_code
            command.save(update_fields=["state", "error_code", "updated"])
            if command.attachment:
                transaction.on_commit(lambda: _release_attachment(command.pk))
        interval = task.document.get("poll_after_seconds")
        if outcome.error_code or _next_command(task) is not None or _unbound_publications(task):
            interval = settings.AIST_DAST_ONBOARDING_POLL_SECONDS
        _owned(task).update(
            provider_task_id=task.provider_task_id, provider_revision=task.provider_revision,
            provider_state=task.provider_state, document=task.document, error_code=outcome.error_code,
            published_bindings=task.published_bindings,
            fetched_at=timezone.now(), claim_token=None, claim_until=None,
            next_refresh_at=timezone.now() + timedelta(seconds=interval) if interval is not None else None,
            updated=timezone.now(),
        )


def _release_attachment(command_id):
    with transaction.atomic():
        command = DastTargetOnboardingCommand.objects.select_for_update().filter(pk=command_id).first()
        if command is None or command.state == DastOnboardingCommandState.PENDING or not command.attachment:
            return
        command.attachment.delete(save=False)
        command.save(update_fields=["attachment", "updated"])


def cleanup_delivered_attachments():
    """Retry post-commit cleanup after a worker stopped following durable delivery."""
    commands = DastTargetOnboardingCommand.objects.exclude(
        state=DastOnboardingCommandState.PENDING,
    ).exclude(attachment="").values_list("pk", flat=True)
    for command_id in commands.iterator():
        _release_attachment(command_id)


def due_tasks():
    now = timezone.now()
    return _deliverable_tasks().filter(next_refresh_at__lte=now).filter(
        Q(claim_until__isnull=True) | Q(claim_until__lte=now),
    ).values_list("pk", flat=True)


def _deliverable_tasks():
    """Disabled integrations pause remote work; an unsent form's leading delete needs no provider."""
    pending = DastTargetOnboardingCommand.objects.filter(
        task_id=OuterRef("pk"), state=DastOnboardingCommandState.PENDING,
    )
    return DastTargetOnboarding.objects.alias(next_action=Subquery(pending.values("action")[:1])).filter(
        Q(integration__is_active=True) | Q(provider_task_id="", next_action=DELETE_ACTION),
    )
