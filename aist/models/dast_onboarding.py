"""Project-scoped DAST conversations and the durable delivery outbox."""

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


def onboarding_attachment_path(instance, _filename):
    return f"aist_onboarding/{instance.task_id}/{instance.pk}/attachment"


class DastTargetOnboarding(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey("AISTProject", on_delete=models.CASCADE, related_name="dast_onboarding_tasks")
    integration = models.ForeignKey("OrgIntegration", on_delete=models.PROTECT, related_name="target_onboarding_tasks")
    provider_task_id = models.CharField(max_length=255, blank=True, default="")
    provider_revision = models.PositiveBigIntegerField(default=0)
    provider_state = models.CharField(max_length=64, blank=True, default="")
    document = models.JSONField(default=dict)
    published_bindings = models.JSONField(default=list)
    binding_results = models.JSONField(default=dict)
    error_code = models.CharField(max_length=64, blank=True, default="")
    fetched_at = models.DateTimeField(null=True, blank=True)
    next_refresh_at = models.DateTimeField(default=timezone.now, db_index=True, null=True, blank=True)
    claim_token = models.UUIDField(null=True, blank=True)
    claim_until = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created"]

    def clean(self):
        super().clean()
        if self.project_id and self.integration_id and self.project.organization_id != self.integration.organization_id:
            raise ValidationError({"integration": "Project and integration must belong to the same organization."})


class DastOnboardingCommandState(models.TextChoices):
    PENDING = "pending", "Pending delivery"
    ACCEPTED = "accepted", "Accepted by DAST"
    REFUSED = "refused", "Refused"


class DastTargetOnboardingCommand(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(DastTargetOnboarding, on_delete=models.CASCADE, related_name="commands")
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    api_token = models.ForeignKey("AISTApiToken", on_delete=models.SET_NULL, null=True, blank=True)
    token_bound = models.BooleanField(default=False)
    action = models.CharField(max_length=128)
    descriptor_digest = models.CharField(max_length=96)
    values = models.JSONField(default=dict)
    context = models.JSONField(default=dict)
    wire_method = models.CharField(max_length=8, blank=True, default="")
    wire_href = models.TextField(blank=True, default="")
    wire_body = models.JSONField(default=dict)
    attachment = models.FileField(upload_to=onboarding_attachment_path, blank=True)
    attachment_sha256 = models.CharField(max_length=64, blank=True, default="")
    attachment_content_type = models.CharField(max_length=255, blank=True, default="")
    state = models.CharField(max_length=16, choices=DastOnboardingCommandState.choices,
                             default=DastOnboardingCommandState.PENDING)
    error_code = models.CharField(max_length=64, blank=True, default="")
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created", "pk"]
