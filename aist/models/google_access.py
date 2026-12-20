"""Admission decisions and password policy; established identities belong to allauth."""
from django.conf import settings
from django.db import models


class GoogleRequestStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class GoogleAccessRequest(models.Model):
    uid = models.CharField(max_length=255, unique=True)
    email = models.EmailField()
    hosted_domain = models.CharField(max_length=253, blank=True)
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    organization = models.ForeignKey("aist.Organization", null=True, blank=True, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=GoogleRequestStatus.choices, default=GoogleRequestStatus.PENDING)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="google_requests")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="google_decisions")
    created = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created", "-pk"]


class GoogleAccountPolicy(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="google_policy")
    organization = models.ForeignKey("aist.Organization", null=True, on_delete=models.PROTECT)
    link_email = models.EmailField()
    link_expires_at = models.DateTimeField(null=True, blank=True)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="prepared_google_accounts")
    created = models.DateTimeField(auto_now_add=True)
