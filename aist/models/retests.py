"""What re-tests answered about findings."""

from __future__ import annotations

from django.db import models
from dojo.models import Finding, Notes

from aist.models.pipelines import AISTPipeline, PipelineExecutionType
from aist.utils.secrets import SourceRedactedText


class RetestOutcome(models.TextChoices):
    FIXED = "fixed", "Fixed"
    PARTLY_FIXED = "partly-fixed", "Partly fixed"
    STILL_OPEN = "open", "Not fixed"
    INCONCLUSIVE = "inconclusive", "Could not be checked"

    @classmethod
    def of(cls, status: str) -> RetestOutcome:
        """The outcome a provider status means; one that settles nothing is inconclusive."""
        return cls(status) if status in cls.values else cls.INCONCLUSIVE


class FindingRetest(models.Model):

    """
    What one re-test answered about one finding.

    Only the answer lives here. The explanation is the finding's own note, the state of each host its
    ``Endpoint_Status``, what was asked the pipeline's launch data, and the environment its run metadata.
    """

    pipeline = models.ForeignKey(AISTPipeline, on_delete=models.CASCADE, related_name="finding_retests")
    finding = models.ForeignKey(Finding, on_delete=models.CASCADE, related_name="aist_retests")
    addresses = models.JSONField(
        blank=True, default=list, help_text="What was seen at each address it was checked at.")
    outcome = models.CharField(max_length=16, choices=RetestOutcome.choices)
    note = models.ForeignKey(Notes, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        ordering = ["-pk"]
        constraints = [models.UniqueConstraint(fields=["pipeline", "finding"], name="aist_one_answer_per_retest")]

    def __str__(self) -> str:
        return f"FindingRetest(finding={self.finding_id}, pipeline={self.pipeline_id}, outcome={self.outcome})"

    @property
    def explanation(self) -> str:
        """What the comment says, for display: DAST redacts its text itself, and masking it again would cut it."""
        entry = self.note.entry if self.note else ""
        return SourceRedactedText(entry) if self.pipeline.execution_type == PipelineExecutionType.DAST else entry
