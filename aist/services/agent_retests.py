"""Asking an agent whether the findings an agent reported are still present in the sources."""

from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

from django.conf import settings
from dojo.models import Finding

from aist.models import RetestOutcome
from aist.retest_contracts import AddressAnswer, RetestAnswer
from aist.utils.bridge_client_factory import format_extra_args, prepare_bridge_output_dir
from aist.utils.storable import is_storable

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pipeline.config_utils import AnalyzerReport  # type: ignore[import-not-found]

    from aist.retest_contracts import RetestSubject
    from aist.utils.bridge_client_factory import BridgeClient

RETEST_SKILL = "aist-finding-retest"
FINDINGS_FILENAME = "retest_findings.json"
RESULT_FILENAME = "retest_result.json"


@dataclass(frozen=True, slots=True)
class AgentRetest:

    """One question per finding, asked in sessions of at most ``AIST_LOCAL_TRIAGE_BATCH_SIZE`` findings."""

    pipeline_id: str
    source_root: str
    output_dir: Path
    bridge: BridgeClient
    logger: object

    def answers(self, analyzer: AnalyzerReport, subjects: Sequence[RetestSubject]) -> list[RetestAnswer]:
        """An answer for every subject ``analyzer`` found; one its session left out is inconclusive and says why."""
        answers: list[RetestAnswer] = []
        for number, batch in enumerate(batched(subjects, settings.AIST_LOCAL_TRIAGE_BATCH_SIZE, strict=False), start=1):
            directory = self.output_dir / f"retest-{analyzer.analyzer_name}-{number}"
            answers.extend(self._ask(batch, directory, model=analyzer.model))
        return answers

    def _ask(self, subjects: Sequence[RetestSubject], directory: Path, *, model: str) -> list[RetestAnswer]:
        prepare_bridge_output_dir(directory)
        (directory / FINDINGS_FILENAME).write_text(json.dumps(self._questions(subjects)), encoding="utf-8")
        session = self.bridge.analyze_sync(
            skill_name=RETEST_SKILL,
            project_id=self.pipeline_id,
            source_path=self.source_root,
            extra_args=format_extra_args({
                "output_path": directory,
                "findings_filename": FINDINGS_FILENAME,
                "result_filename": RESULT_FILENAME,
            }),
            model=model,
        )
        # The session's own text can quote a rejected credential, so the log and the comment name only how it ended.
        self.logger.info("Re-test session for %s findings ended: %s", len(subjects), session.status)
        given = self._read(directory / RESULT_FILENAME, subjects)
        unanswered = (
            f"The agent gave no answer about this finding. Its session ended as `{session.status}` in pipeline "
            f"{self.pipeline_id}."
        )
        return [
            given.get(subject.finding) or self._answer(subject, RetestOutcome.INCONCLUSIVE, unanswered)
            for subject in subjects
        ]

    @staticmethod
    def _answer(subject: RetestSubject, status: RetestOutcome, reasoning: str) -> RetestAnswer:
        return RetestAnswer(
            finding_id=subject.finding_id, status=status, reasoning=reasoning,
            addresses=tuple(AddressAnswer(address, status) for address in subject.addresses))

    @staticmethod
    def _questions(subjects: Sequence[RetestSubject]) -> list[dict]:
        findings = Finding.objects.in_bulk([subject.finding for subject in subjects])
        return [{
            "finding": finding.pk, "title": finding.title, "severity": finding.severity,
            "description": finding.description, "file_path": finding.file_path, "line": finding.line,
            "rule": finding.vuln_id_from_tool, "cwe": finding.cwe, "note": subject.note,
        } for subject in subjects if (finding := findings.get(subject.finding))]

    def _read(self, path: Path, subjects: Sequence[RetestSubject]) -> dict[int, RetestAnswer]:
        """The session's answers that say a status and explain it, by finding; any other row is left out."""
        try:
            written = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.logger.warning("The re-test session left no readable answer at %s: %s", path, type(exc).__name__)
            return {}
        rows = written.get("answers") if isinstance(written, dict) else None
        asked = {subject.finding: subject for subject in subjects}
        given = {}
        for row in rows if isinstance(rows, list) else []:
            match row:
                case {"finding": int(finding), "status": str(status), "explanation": str(explanation)} if (
                    finding in asked and status in RetestOutcome.values
                    and explanation.strip() and is_storable(explanation)
                ):
                    given[finding] = self._answer(asked[finding], RetestOutcome(status), explanation)
                case _:
                    self.logger.warning("The re-test session wrote an unusable answer at %s", path)
        return given
