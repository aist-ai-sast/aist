"""What a re-test was asked, as its launch froze it, and what a run answered."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from aist.models import RetestOutcome


@dataclass(frozen=True, slots=True)
class RetestSubject:

    """One finding to re-test, and what the requester said about it."""

    #: The finding whose status the answer decides.
    finding: int
    #: The id its answer carries: for DAST, the one DAST exported it under.
    finding_id: str
    #: Where the requester wants it checked; empty leaves the choice to whoever re-tests it.
    addresses: tuple[str, ...]
    note: str
    #: The ``file:line`` of a finding in source; blank for one on a running system.
    location: str = ""

    def as_wire(self) -> dict[str, Any]:
        return {"finding_id": self.finding_id, "addresses": list(self.addresses), "note": self.note}


@dataclass(frozen=True, slots=True)
class RetestRequest:

    """The findings one launch re-tests, and the environment the requester sent it to."""

    subjects: tuple[RetestSubject, ...]
    #: The environment DAST prepares; blank leaves the choice to DAST.
    tier: str = ""
    stand: str = ""

    @classmethod
    def from_snapshot(cls, snapshot: Mapping[str, Any]) -> RetestRequest:
        return cls(**{**snapshot, "subjects": tuple(
            RetestSubject(**{**row, "addresses": tuple(row["addresses"])}) for row in snapshot["subjects"])})

    def to_snapshot(self) -> dict[str, Any]:
        """The request as JSON holds it, so that one read back equals one just made."""
        return {**asdict(self), "subjects": [
            {**asdict(subject), "addresses": list(subject.addresses)} for subject in self.subjects]}

    def as_wire(self) -> dict[str, Any]:
        """The ``retest`` block of the DAST start and preview requests."""
        return {
            "findings": [subject.as_wire() for subject in self.subjects],
            "tier": self.tier,
            "stand": self.stand,
        }


@dataclass(frozen=True, slots=True)
class AddressAnswer:

    """What a re-test saw at one address of a finding."""

    address: str
    status: RetestOutcome


@dataclass(frozen=True, slots=True)
class RetestAnswer:

    """What a run answered about one finding."""

    finding_id: str
    status: RetestOutcome
    reasoning: str
    #: Where it was checked; empty when nothing was.
    addresses: tuple[AddressAnswer, ...] = ()
