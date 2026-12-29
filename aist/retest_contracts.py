"""What a re-test was asked, as its launch froze it, and what a run answered."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True, slots=True)
class RetestSubject:

    """One finding to re-test and where: a DAST finding on one of its hosts, a SAST finding at its place in the source."""

    #: The finding whose status the answer decides.
    finding: int
    #: The id its answer carries: for DAST, the one DAST exported it under.
    finding_id: str
    #: The affected address this row answers for; blank for a finding with none.
    found_at: str
    #: Where to re-test it: for DAST ``found_at`` or the instance the fix was rolled out on; for SAST ``file:line``.
    address: str
    note: str
    #: The DAST run that reported it; blank for a SAST finding or a run nobody recorded.
    source_run: str
    #: The finding's text as it was when the re-test was asked for.
    report: Mapping[str, Any]

    def as_wire(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "address": self.address,
            "source_run": self.source_run,
            "note": self.note,
            "finding": dict(self.report),
        }

    def is_answered_by(self, answer: RetestAnswer) -> bool:
        return self.finding_id == answer.finding_id and self.covers(answer.address)

    def covers(self, address: str) -> bool:
        """Whether an answer given at ``address`` is about this subject; one asked without an address takes any."""
        return self.address in {"", address}


@dataclass(frozen=True, slots=True)
class RetestRequest:

    """The findings one launch re-tests, and the environment the requester sent it to."""

    subjects: tuple[RetestSubject, ...]
    #: Naming an environment other than the target's default, such as production, permits testing there.
    tier: str = ""
    stand: str = ""

    @classmethod
    def from_snapshot(cls, snapshot: Mapping[str, Any]) -> RetestRequest:
        return cls(**{**snapshot, "subjects": tuple(RetestSubject(**row) for row in snapshot["subjects"])})

    def to_snapshot(self) -> dict[str, Any]:
        return {**asdict(self), "subjects": [asdict(subject) for subject in self.subjects]}

    def as_wire(self) -> dict[str, Any]:
        """The ``retest`` block of the DAST start and preview requests."""
        return {
            "findings": [subject.as_wire() for subject in self.subjects],
            "tier": self.tier,
            "stand": self.stand,
        }


@dataclass(frozen=True, slots=True)
class RetestAnswer:

    """What a run answered about one finding at one address."""

    finding_id: str
    address: str
    status: str
    reasoning: str
    #: The finding is known on production and was re-tested elsewhere.
    awaits_production: bool = False
