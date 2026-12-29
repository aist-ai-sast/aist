"""Applying what a re-test answered: the comment, the record, and the state of the finding."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from dojo.finding.helper import close_finding
from dojo.importers.endpoint_manager import EndpointManager
from dojo.models import Finding, Notes

from aist.models import SOURCELESS_VERSION_TYPES, FindingRetest, RetestOutcome
from aist.services.finding_retests import address_of, open_instances
from aist.work_items.finding_state import OPEN_FINDING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.contrib.auth.models import AbstractBaseUser

    from aist.models import AISTPipeline, AISTProjectVersion
    from aist.retest_contracts import RetestAnswer, RetestRequest, RetestSubject

PARTLY_FIXED_TAG = "aist:partially-fixed"
AWAITS_PRODUCTION_TAG = "aist:fixed-not-on-production"


def environment_label(tier: str | None, version: AISTProjectVersion | None) -> str:
    """Where a re-test ran, as its comments name it: the environment, and the source version when one is known."""
    revision = f"version {version.version}" if version and version.version_type not in SOURCELESS_VERSION_TYPES else ""
    return ", ".join(part for part in (tier, revision) if part)


@dataclass(frozen=True)
class RetestRun(ABC):

    """A re-test pipeline that has results or has ended, and the answers it has not given yet."""

    pipeline: AISTPipeline
    request: RetestRequest

    @abstractmethod
    def answers(self) -> list[RetestAnswer]:
        """An answer for every subject that has none yet."""

    @property
    def environment(self) -> str:
        return environment_label(self.request.tier, self.pipeline.project_version)

    def unanswered(self) -> list[RetestSubject]:
        answered = list(self.pipeline.finding_retests.values_list("finding_id", "address"))
        return [
            subject for subject in self.request.subjects
            if not any(finding == subject.finding and subject.covers(address) for finding, address in answered)
        ]


@dataclass(frozen=True, slots=True)
class _SubjectAnswer:

    """What was answered about one subject."""

    subject: RetestSubject
    answer: RetestAnswer
    outcome: RetestOutcome

    @property
    def is_fixed(self) -> bool:
        """Whether the instance it was asked about is fixed; a fix seen only off production leaves that one open."""
        return self.outcome == RetestOutcome.FIXED and not self.answer.awaits_production

    def comment(self, environment: str) -> str:
        place = " ".join(part for part in (self.answer.address, f"({environment})" if environment else "") if part)
        parts = [
            f"**Re-test: {self.outcome.label.lower()}{f' on {place}' if place else ''}.**", self.answer.reasoning]
        if self.answer.awaits_production:
            parts.append("The finding is known on production, which this re-test did not check.")
        return "\n\n".join(part for part in parts if part)


@dataclass(slots=True)
class _FindingAnswers:

    """Every answer one run gave about one finding, applied together."""

    finding: Finding
    #: Whether nobody has settled the finding, so its answers may.
    may_settle: bool
    answers: list[_SubjectAnswer] = field(default_factory=list)

    def apply(self, *, pipeline: AISTPipeline, environment: str, user: AbstractBaseUser) -> None:
        for row in self.answers:
            note = Notes.objects.create(entry=row.comment(environment), author=user, private=False)
            self.finding.notes.add(note)
            FindingRetest.objects.create(
                pipeline=pipeline, finding=self.finding, address=row.answer.address, outcome=row.outcome, note=note,
            )
        if not self.may_settle:
            return
        self._mark_fixed_instances(user)
        still_open = open_instances(self.finding)
        checked = any(row.outcome != RetestOutcome.INCONCLUSIVE for row in self.answers)
        self._tag(fixed_in_part=(
            checked and bool(still_open) and self.finding.status_finding.filter(mitigated=True).exists()))
        if all(row.is_fixed for row in self.answers) and not still_open:
            close_finding(
                finding=self.finding, user=user, is_mitigated=True, mitigated=None, mitigated_by=user,
                false_p=False, out_of_scope=False, duplicate=False,
            )

    def _mark_fixed_instances(self, user: AbstractBaseUser) -> None:
        fixed = {row.subject.found_at for row in self.answers if row.is_fixed}
        endpoints = EndpointManager(self.finding.test.engagement.product)
        endpoints.record_statuses_to_mitigate(
            [status for status in open_instances(self.finding) if address_of(status.endpoint) in fixed], user)
        endpoints.persist()

    def _tag(self, *, fixed_in_part: bool) -> None:
        """
        The latest re-test replaces what an earlier one said, unless some address could not be checked.

        ``fixed_in_part`` says that some of the affected addresses are fixed and others are not.
        """
        said = {
            PARTLY_FIXED_TAG: fixed_in_part or any(
                row.outcome == RetestOutcome.PARTLY_FIXED for row in self.answers),
            AWAITS_PRODUCTION_TAG: any(
                row.outcome == RetestOutcome.FIXED and row.answer.awaits_production for row in self.answers),
        }
        all_checked = all(row.outcome != RetestOutcome.INCONCLUSIVE for row in self.answers)
        for tag, holds in said.items():
            if holds:
                self.finding.tags.add(tag)
            elif all_checked:
                self.finding.tags.remove(tag)


def apply_retest_answers(
    *, pipeline: AISTPipeline, request: RetestRequest, answers: Sequence[RetestAnswer], environment: str,
    user: AbstractBaseUser,
) -> None:
    """
    Apply a re-test run's answers. The caller holds the transaction that applies them exactly once.

    The findings are locked first, so a person's decision made while the run was going is seen and kept.
    """
    findings = Finding.objects.select_for_update().in_bulk({subject.finding for subject in request.subjects})
    unsettled = set(Finding.objects.filter(OPEN_FINDING, pk__in=findings).values_list("pk", flat=True))
    by_finding: dict[int, _FindingAnswers] = {}
    for subject in request.subjects:
        # A finding deleted while its re-test ran has nothing left to answer for.
        answer = next((row for row in answers if subject.is_answered_by(row)), None)
        if answer is None or subject.finding not in findings:
            continue
        group = by_finding.setdefault(
            subject.finding, _FindingAnswers(findings[subject.finding], may_settle=subject.finding in unsettled))
        group.answers.append(_SubjectAnswer(subject, answer, RetestOutcome.of(answer.status)))
    for group in by_finding.values():
        group.apply(pipeline=pipeline, environment=environment, user=user)
