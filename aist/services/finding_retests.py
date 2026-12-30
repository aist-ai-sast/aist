"""Asking for a re-test of findings: which ones can be, and what each kind of launch is asked."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

import hyperlink
from dojo.models import Endpoint, Finding, Test

from aist.services.ai_triage import pipeline_findings
from aist.services.open_retests import open_retests
from aist.work_items.finding_state import OPEN_FINDING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from django.db.models import QuerySet
    from dojo.models import Endpoint_Status

    from aist.models import AISTPipeline, AISTProjectVersion
    from aist.pipeline_args import PipelineArguments
    from aist.retest_contracts import RetestRequest


class RetestRequestError(ValueError):

    """These findings cannot be re-tested as asked."""


def address_of(endpoint: Endpoint) -> str:
    """The instance an endpoint is served by, one text however its host was written: no route, no implied port."""
    host = endpoint.host.lower()
    if endpoint.protocol:
        return hyperlink.URL(scheme=endpoint.protocol.lower(), host=host, port=endpoint.port).to_iri().to_text()
    return f"{host}:{endpoint.port}" if endpoint.port else host


def instance_at(address: str) -> str:
    """The instance that serves ``address``, as :func:`address_of` writes it; text that is no URL stays as it is."""
    try:
        # Only the instance is read: a tested route may hold escapes that decode to no text.
        served_by = hyperlink.URL.from_text(address).replace(userinfo="", path=(), query=(), fragment="")
    except ValueError:
        return address
    endpoint = Endpoint.from_uri(served_by.to_text())
    return address_of(endpoint) if endpoint.host else address


def open_instances(finding: Finding) -> list[Endpoint_Status]:
    """The hosts the finding still affects: neither fixed there nor dismissed there by a person."""
    return [
        status for status in finding.status_finding.all()
        if status.endpoint.host
        and not (status.mitigated or status.false_positive or status.out_of_scope or status.risk_accepted)
    ]


def open_addresses(finding: Finding) -> tuple[str, ...]:
    """The instances the finding is still open on, each once."""
    return tuple(dict.fromkeys(address_of(status.endpoint) for status in open_instances(finding)))


@dataclass(frozen=True, slots=True)
class RetestCandidate:

    """A finding that can be re-tested."""

    finding: Finding
    #: Where it was found: see :meth:`RetestSource.found_at`.
    addresses: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RetestChoice:

    """What the requester said about one finding; blank fields leave it to be checked as it was found."""

    finding: int
    addresses: Sequence[str] = ()
    note: str = ""


class RetestSource(ABC):

    """The pipeline a re-test repeats the launch of, for its own findings and those one launch can check with them."""

    def __init__(self, pipeline: AISTPipeline):
        self.pipeline = pipeline

    @abstractmethod
    def supported(self, findings: QuerySet[Finding]) -> QuerySet[Finding]:
        """Those of the findings this kind of launch can re-test."""

    @abstractmethod
    def pipelines(self) -> QuerySet[AISTPipeline]:
        """The pipelines whose findings one launch can re-test together."""

    @abstractmethod
    def found_at(self, finding: Finding) -> tuple[str, ...]:
        """Where the finding is, for a requester to recognise it by."""

    def queue_notice(self) -> str:
        """Why the launch would wait for its turn, in words for the requester; blank when it would not."""
        return ""

    def source_version(self, request: RetestRequest) -> str:
        """The source version the launch would check unless another is named; blank when it checks a running system."""
        del request
        return ""

    @abstractmethod
    def request(self, choices: Iterable[RetestChoice], *, tier: str = "", stand: str = "") -> RetestRequest:
        """The re-test of the chosen findings; raises :class:`RetestRequestError` when it cannot be asked."""

    @abstractmethod
    def arguments(self, request: RetestRequest, version: AISTProjectVersion | None = None) -> PipelineArguments:
        """The launch the findings came from, on ``version`` when the fix is in another one."""

    def candidates(self) -> list[RetestCandidate]:
        """The pipeline's findings that can be re-tested now: nobody has settled them and no re-test covers them yet."""
        return self._offered(pipeline_findings(self.pipeline).exclude(pk__in=list(open_retests())))

    def _offered(self, findings: QuerySet[Finding]) -> list[RetestCandidate]:
        findings = self.supported(findings.filter(OPEN_FINDING))
        return [
            RetestCandidate(finding, self.found_at(finding))
            for finding in findings.prefetch_related("status_finding__endpoint").order_by("pk")
        ]

    def chosen(self, choices: Iterable[RetestChoice]) -> list[tuple[RetestChoice, RetestCandidate]]:
        """Each choice with the open finding it names."""
        choices = list(choices)
        repeated = [finding for finding, count in Counter(choice.finding for choice in choices).items() if count > 1]
        if repeated:
            msg = f"Finding {repeated[0]} is chosen twice. State its addresses and note in one choice."
            raise RetestRequestError(msg)
        named = Finding.objects.filter(
            pk__in=[choice.finding for choice in choices], test__in=Test.objects.filter(
                aist_pipelines__in=self.pipelines()))
        candidates = {candidate.finding.pk: candidate for candidate in self._offered(named)}
        rows = [(choice, candidates.get(choice.finding)) for choice in choices]
        for choice, candidate in rows:
            if candidate is None:
                msg = (
                    f"Finding {choice.finding} is not an open finding that can be re-tested together with the others. "
                    "One re-test takes the findings of one DAST target, or those of one project's code analyzers."
                )
                raise RetestRequestError(msg)
        if not rows:
            msg = "Choose at least one finding to re-test."
            raise RetestRequestError(msg)
        return rows
