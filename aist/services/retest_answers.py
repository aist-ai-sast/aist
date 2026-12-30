"""Applying what a re-test answered: the comment, the record, and the state of the finding."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from dojo.finding.helper import close_finding
from dojo.importers.endpoint_manager import EndpointManager
from dojo.models import Finding, Notes

from aist.models import SOURCELESS_VERSION_TYPES, FindingRetest, RetestOutcome
from aist.services.finding_retests import address_of, instance_at, open_addresses, open_instances
from aist.work_items.finding_state import OPEN_FINDING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.contrib.auth.models import AbstractBaseUser

    from aist.models import AISTPipeline, AISTProjectVersion
    from aist.retest_contracts import RetestAnswer, RetestRequest, RetestSubject

PARTLY_FIXED_TAG = "aist:partially-fixed"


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
        answered = set(self.pipeline.finding_retests.values_list("finding_id", flat=True))
        return [subject for subject in self.request.subjects if subject.finding not in answered]


@dataclass(frozen=True, slots=True)
class _FindingAnswer:

    """What a run answered about one finding, and what that makes of the finding."""

    finding: Finding
    answer: RetestAnswer
    #: Whether nobody has settled the finding, so its answer may.
    may_settle: bool

    def apply(self, *, pipeline: AISTPipeline, environment: str, user: AbstractBaseUser) -> None:
        outcome = self.answer.status
        if self.may_settle:
            self._mark_fixed_instances(user)
            outcome = self._over_every_instance(outcome)
        note = Notes.objects.create(entry=self._comment(outcome, environment), author=user, private=False)
        self.finding.notes.add(note)
        FindingRetest.objects.create(
            pipeline=pipeline, finding=self.finding, outcome=outcome, note=note,
            addresses=[asdict(row) for row in self.answer.addresses],
        )
        if not self.may_settle:
            return
        self._tag(outcome)
        if outcome == RetestOutcome.FIXED:
            close_finding(
                finding=self.finding, user=user, is_mitigated=True, mitigated=None, mitigated_by=user,
                false_p=False, out_of_scope=False, duplicate=False,
            )

    def _said_of_instances(self) -> dict[str, RetestOutcome]:
        """The answer for each instance that was checked: fixed only when everything checked there is."""
        said = defaultdict(set)
        for row in self.answer.addresses:
            said[instance_at(row.address)].add(row.status)
        return {
            instance: next(outcome for outcome in (
                RetestOutcome.STILL_OPEN, RetestOutcome.PARTLY_FIXED, RetestOutcome.INCONCLUSIVE, RetestOutcome.FIXED,
            ) if outcome in outcomes)
            for instance, outcomes in said.items()
        }

    def _mark_fixed_instances(self, user: AbstractBaseUser) -> None:
        said = self._said_of_instances()
        endpoints = EndpointManager(self.finding.test.engagement.product)
        endpoints.record_statuses_to_mitigate([
            status for status in open_instances(self.finding)
            if said.get(address_of(status.endpoint)) == RetestOutcome.FIXED
        ], user)
        endpoints.persist()

    def _over_every_instance(self, outcome: RetestOutcome) -> RetestOutcome:
        """The outcome for the finding: a fix on some instances is partial while it is open on another."""
        said = set(self._said_of_instances().values())
        still_somewhere = open_instances(self.finding) or said & {RetestOutcome.STILL_OPEN, RetestOutcome.PARTLY_FIXED}
        if outcome == RetestOutcome.FIXED and not still_somewhere:
            return outcome
        fixed_somewhere = (
            outcome == RetestOutcome.FIXED
            or RetestOutcome.FIXED in said
            or (outcome != RetestOutcome.INCONCLUSIVE and self.finding.status_finding.filter(mitigated=True).exists())
        )
        return RetestOutcome.PARTLY_FIXED if fixed_somewhere else outcome

    def _comment(self, outcome: RetestOutcome, environment: str) -> str:
        places = [(place, said.label.lower()) for place, said in self._said_of_instances().items()]
        checked = {place for place, _said in places}
        if checked or outcome == RetestOutcome.PARTLY_FIXED:
            places += [(place, "not checked") for place in open_addresses(self.finding) if place not in checked]
        only = places[0][0] if checked and len(places) == 1 else ""
        where = f"{f' on {only}' if only else ''}{f' ({environment})' if environment else ''}"
        return "\n\n".join(part for part in (
            f"**Re-test: {outcome.label.lower()}{where}.**",
            "" if only else "\n".join(f"- {place}: {said}" for place, said in places),
            self.answer.reasoning,
        ) if part)

    def _tag(self, outcome: RetestOutcome) -> None:
        """The latest re-test replaces what an earlier one said, unless it could not check the finding."""
        if outcome == RetestOutcome.PARTLY_FIXED:
            self.finding.tags.add(PARTLY_FIXED_TAG)
        elif outcome != RetestOutcome.INCONCLUSIVE:
            self.finding.tags.remove(PARTLY_FIXED_TAG)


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
    given = {answer.finding_id: answer for answer in answers}
    for subject in request.subjects:
        # A finding deleted while its re-test ran has nothing left to answer for.
        if subject.finding_id in given and subject.finding in findings:
            _FindingAnswer(
                findings[subject.finding], given[subject.finding_id], may_settle=subject.finding in unsettled,
            ).apply(pipeline=pipeline, environment=environment, user=user)
