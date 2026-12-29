"""What re-tests answered about findings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import models
from dojo.models import Finding, Notes

from aist.models.pipelines import AISTPipeline

if TYPE_CHECKING:
    from collections.abc import Collection


class RetestOutcome(models.TextChoices):
    FIXED = "fixed", "Fixed"
    PARTLY_FIXED = "partly-fixed", "Partly fixed"
    STILL_OPEN = "open", "Not fixed"
    INCONCLUSIVE = "inconclusive", "Could not be checked"

    @classmethod
    def of(cls, status: str) -> RetestOutcome:
        """The outcome a provider status means; one that settles nothing is inconclusive."""
        return cls(status) if status in cls.values else cls.INCONCLUSIVE

    @classmethod
    def together(cls, outcomes: Collection[str]) -> RetestOutcome:
        """What the answers about one finding's addresses say of the finding: fixed only when every one of them is."""
        said = set(outcomes)
        if said == {cls.FIXED}:
            return cls.FIXED
        if said & {cls.FIXED, cls.PARTLY_FIXED}:
            return cls.PARTLY_FIXED
        return cls.STILL_OPEN if cls.STILL_OPEN in said else cls.INCONCLUSIVE


class FindingRetest(models.Model):

    """
    What one re-test answered about one finding at one address.

    Only the answer lives here. The explanation is the finding's own note, the state of each host its
    ``Endpoint_Status``, what was asked the pipeline's launch data, and the environment its run metadata.
    """

    pipeline = models.ForeignKey(AISTPipeline, on_delete=models.CASCADE, related_name="finding_retests")
    finding = models.ForeignKey(Finding, on_delete=models.CASCADE, related_name="aist_retests")
    address = models.TextField(blank=True, default="")
    outcome = models.CharField(max_length=16, choices=RetestOutcome.choices)
    note = models.ForeignKey(Notes, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return f"FindingRetest(finding={self.finding_id}, pipeline={self.pipeline_id}, outcome={self.outcome})"
