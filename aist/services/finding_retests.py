"""Asking for a re-test of a pipeline's findings: which ones can be, and what each kind of launch is asked."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

import hyperlink

from aist.retest_contracts import RetestSubject
from aist.services.ai_triage import pipeline_findings
from aist.work_items.finding_state import OPEN_FINDING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models import QuerySet
    from dojo.models import Endpoint, Endpoint_Status, Finding

    from aist.models import AISTPipeline, AISTProjectVersion
    from aist.pipeline_args import PipelineArguments
    from aist.retest_contracts import RetestRequest

#: The parts of a finding DAST reads to repeat it.
_REPORT_FIELDS = (
    "title", "severity", "description", "impact", "steps_to_reproduce", "mitigation", "references", "cwe",
    "param", "payload",
)


class RetestRequestError(ValueError):

    """These findings cannot be re-tested as asked."""


def address_of(endpoint: Endpoint) -> str:
    """The instance an endpoint is served by, without the route on it or a port its scheme implies."""
    if endpoint.protocol:
        return hyperlink.URL(scheme=endpoint.protocol, host=endpoint.host, port=endpoint.port).to_text()
    return f"{endpoint.host}:{endpoint.port}" if endpoint.port else endpoint.host


def open_instances(finding: Finding) -> list[Endpoint_Status]:
    """The hosts the finding still affects: neither fixed there nor dismissed there by a person."""
    return [
        status for status in finding.status_finding.all()
        if status.endpoint.host
        and not (status.mitigated or status.false_positive or status.out_of_scope or status.risk_accepted)
    ]


@dataclass(frozen=True, slots=True)
class RetestCandidate:

    """A finding of one pipeline that can be re-tested."""

    finding: Finding

    @property
    def addresses(self) -> tuple[str, ...]:
        """The instances it is still open on."""
        return tuple(dict.fromkeys(address_of(status.endpoint) for status in open_instances(self.finding)))

    def subject(self, *, found_at: str, address: str, note: str) -> RetestSubject:
        report = {name: value for name in _REPORT_FIELDS if (value := getattr(self.finding, name))}
        return RetestSubject(
            finding=self.finding.pk,
            finding_id=self.finding.unique_id_from_tool or self.finding.vuln_id_from_tool or str(self.finding.pk),
            found_at=found_at,
            address=address or found_at,
            note=note,
            report={**report, **({"endpoints": [found_at]} if found_at else {})},
        )


@dataclass(frozen=True, slots=True)
class RetestChoice:

    """What the requester chose for one finding; a blank field leaves it as it was found."""

    finding: int
    found_at: str = ""
    address: str = ""
    note: str = ""


class RetestSource(ABC):

    """A pipeline whose findings are re-tested by a launch like its own."""

    def __init__(self, pipeline: AISTPipeline):
        self.pipeline = pipeline

    @abstractmethod
    def supported(self, findings: QuerySet[Finding]) -> QuerySet[Finding]:
        """Those of the pipeline's findings this kind of launch can re-test."""

    @abstractmethod
    def request(self, choices: Iterable[RetestChoice], *, tier: str = "", stand: str = "") -> RetestRequest:
        """The re-test of the chosen findings; raises :class:`RetestRequestError` when it cannot be asked."""

    @abstractmethod
    def arguments(self, request: RetestRequest, version: AISTProjectVersion | None = None) -> PipelineArguments:
        """The launch the findings came from, on ``version`` when the fix is in another one."""

    def candidates(self) -> list[RetestCandidate]:
        """The pipeline's findings nobody has settled and this kind of launch can re-test."""
        findings = self.supported(pipeline_findings(self.pipeline).filter(OPEN_FINDING))
        return [
            RetestCandidate(finding)
            for finding in findings.prefetch_related("status_finding__endpoint").order_by("pk")
        ]

    def chosen(self, choices: Iterable[RetestChoice]) -> list[tuple[RetestChoice, RetestCandidate]]:
        """Each choice with the open finding it names."""
        candidates = {candidate.finding.pk: candidate for candidate in self.candidates()}
        rows = [(choice, candidates.get(choice.finding)) for choice in choices]
        for choice, candidate in rows:
            if candidate is None:
                msg = f"Finding {choice.finding} is not an open finding of this pipeline."
                raise RetestRequestError(msg)
        if not rows:
            msg = "Choose at least one finding to re-test."
            raise RetestRequestError(msg)
        return rows
