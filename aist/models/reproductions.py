"""How findings are repeated."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from django.db import models
from dojo.models import Finding

if TYPE_CHECKING:
    from aist.reproduction import FindingReproduction


class AISTFindingReproduction(models.Model):

    """The stored :class:`aist.reproduction.FindingReproduction` of a finding whose report stated one."""

    finding = models.OneToOneField(
        Finding, on_delete=models.CASCADE, primary_key=True, related_name="aist_reproduction")
    steps = models.JSONField(
        default=list, blank=True,
        help_text="The steps that repeat the finding; empty when its report gave them as plain text.")
    blocking_precondition = models.JSONField(
        default=list, blank=True, help_text="What was missing to verify the finding in full.")

    class Meta:
        verbose_name = "Finding reproduction"

    def __str__(self) -> str:
        return f"Reproduction(finding={self.finding_id}, steps={len(self.steps)})"

    @classmethod
    def of(cls, finding: Finding, reproduction: FindingReproduction) -> Self:
        """The unsaved record of how ``finding`` is repeated."""
        return cls(finding=finding, **reproduction.model_dump())
