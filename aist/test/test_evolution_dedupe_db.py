"""
Database-backed scenarios for evolution deduplication.

Reproduces the production flow: a scanner finding is closed as False Positive
(which also sets is_mitigated), the code shifts, and the next scan reports the
same line content at a different line number.
"""
from __future__ import annotations

import hashlib
import logging
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.utils import timezone
from dojo.finding.deduplication import set_duplicate
from dojo.models import DojoMeta, Engagement, Finding, Test, Test_Type

from aist.dedupe.evolution import AIST_EVOLUTION_TAG, AIST_LHASH_META_NAME, run_evolution_dedup
from aist.models import AISTPipeline, AISTStatus, AISTTestMeta
from aist.tasks.dedup import watch_deduplication
from aist.test.test_api import AISTApiBase

LOGGER_LINE_HASH = "f4ffd0aff9a1b2c3"
BILLING_SERVICE = "billing/src/billing/services/token_service.py"
BILLING_SERVICE_SOURCE = "import logging\n\nlogger = logging.getLogger(__name__)\nlogger.info('session token %s', token)\n"
SCANNED_CHECKOUT_ROOT = "/workspace/billing"
# The fingerprint of line 4 of BILLING_SERVICE_SOURCE: the first 16 hex digits of the SHA-256 of the stripped line.
TOKEN_LINE_FINGERPRINT = hashlib.sha256(b"logger.info('session token %s', token)").hexdigest()[:16]


class EvolutionDedupeReviewedAncestorTests(AISTApiBase):
    def _scan(self, name: str, scan_type: str = "Bearer CLI") -> Test:
        engagement = Engagement.objects.create(
            name=name,
            target_start=timezone.now(),
            target_end=timezone.now(),
            product=self.product,
        )
        test_type, _ = Test_Type.objects.get_or_create(name=scan_type)
        return Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=test_type,
        )

    def _finding(self, test: Test, *, line: int, vuln_id: str = "python_lang_logger", **status) -> Finding:
        finding = Finding.objects.create(
            test=test,
            title="Leakage of Sensitive Information in Logger Message",
            severity="Medium",
            date=timezone.now(),
            reporter=self.user,
            vuln_id_from_tool=vuln_id,
            file_path=BILLING_SERVICE,
            line=line,
            cwe=532,
            **status,
        )
        DojoMeta.objects.create(finding=finding, name=AIST_LHASH_META_NAME, value=LOGGER_LINE_HASH)
        return finding

    def _closed_as_false_positive(self, test: Test, *, line: int, vuln_id: str = "python_lang_logger") -> Finding:
        return self._finding(
            test,
            line=line,
            vuln_id=vuln_id,
            active=False,
            false_p=True,
            is_mitigated=True,
            mitigated=timezone.now(),
        )

    def test_shifted_rescan_inherits_false_positive_ancestor(self):
        previous_scan = self._scan("weekly scan 1")
        ancestor = self._closed_as_false_positive(previous_scan, line=1173)
        current_scan = self._scan("weekly scan 2")
        rescanned = self._finding(current_scan, line=1231)

        matched = run_evolution_dedup(pipeline_id="weekly-2", test_ids=[current_scan.id])

        rescanned.refresh_from_db()
        self.assertEqual(matched, 1)
        self.assertTrue(rescanned.duplicate)
        self.assertFalse(rescanned.active)
        self.assertEqual(rescanned.duplicate_finding_id, ancestor.id)
        self.assertIn(AIST_EVOLUTION_TAG, [tag.name for tag in rescanned.tags.all()])

    def test_legacy_slash_rule_id_still_matches_false_positive_ancestor(self):
        previous_scan = self._scan("legacy snyk scan", scan_type="Snyk Code Scan")
        ancestor = self._closed_as_false_positive(previous_scan, line=624, vuln_id="python/XSS")
        current_scan = self._scan("current snyk scan", scan_type="Snyk Code Scan")
        rescanned = self._finding(current_scan, line=624, vuln_id="python_xss")

        matched = run_evolution_dedup(pipeline_id="snyk-2", test_ids=[current_scan.id])

        rescanned.refresh_from_db()
        self.assertEqual(matched, 1)
        self.assertEqual(rescanned.duplicate_finding_id, ancestor.id)

    def test_backfill_of_older_scan_does_not_point_at_newer_copy(self):
        older_scan = self._scan("weekly scan 1")
        older_copy = self._closed_as_false_positive(older_scan, line=1173)
        newer_scan = self._scan("weekly scan 2")
        newer_copy = self._closed_as_false_positive(newer_scan, line=1231)

        matched = run_evolution_dedup(pipeline_id="weekly-1", test_ids=[older_scan.id])

        older_copy.refresh_from_db()
        self.assertEqual(matched, 0)
        self.assertFalse(older_copy.duplicate)

        matched = run_evolution_dedup(pipeline_id="weekly-2", test_ids=[newer_scan.id])

        newer_copy.refresh_from_db()
        self.assertEqual(matched, 1)
        self.assertEqual(newer_copy.duplicate_finding_id, older_copy.id)

    def test_fixed_ancestor_does_not_absorb_regression(self):
        previous_scan = self._scan("scan before fix")
        self._finding(previous_scan, line=1173, active=False, is_mitigated=True, mitigated=timezone.now())
        current_scan = self._scan("scan after regression")
        regression = self._finding(current_scan, line=1231)

        matched = run_evolution_dedup(pipeline_id="regression", test_ids=[current_scan.id])

        regression.refresh_from_db()
        self.assertEqual(matched, 0)
        self.assertFalse(regression.duplicate)
        self.assertTrue(regression.active)


class EvolutionDedupeInDeduplicationWindowTests(AISTApiBase):

    """A finding that repeats an earlier one at the same line of code is gone before the pipeline leaves deduplication."""

    def setUp(self):
        super().setUp()
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        self.checkout = Path(checkout.name)
        source = self.checkout / BILLING_SERVICE
        source.parent.mkdir(parents=True)
        source.write_text(BILLING_SERVICE_SOURCE)
        self.test_type, _ = Test_Type.objects.get_or_create(name="Bearer CLI")

    def _scan(self, name: str) -> Test:
        engagement = Engagement.objects.create(
            name=name, target_start=timezone.now(), target_end=timezone.now(), product=self.product,
        )
        return Test.objects.create(
            engagement=engagement, target_start=timezone.now(), target_end=timezone.now(), test_type=self.test_type,
        )

    def _logger_finding(self, test: Test, *, file_path: str, **status) -> Finding:
        return Finding.objects.create(
            test=test,
            title="Leakage of Sensitive Information in Logger Message",
            severity="Medium",
            date=timezone.now(),
            reporter=self.user,
            vuln_id_from_tool="python_lang_logger",
            file_path=file_path,
            line=4,
            **status,
        )

    def _reviewed_ancestor(self) -> Finding:
        ancestor = self._logger_finding(
            self._scan("previous scan"),
            file_path=BILLING_SERVICE,
            active=False,
            false_p=True,
            is_mitigated=True,
            mitigated=timezone.now(),
        )
        DojoMeta.objects.create(finding=ancestor, name=AIST_LHASH_META_NAME, value=TOKEN_LINE_FINGERPRINT)
        return ancestor

    def _deduplicated_pipeline(self, test: Test, **launch_data) -> AISTPipeline:
        pipeline = AISTPipeline.objects.create(
            id=f"pipe-window-{test.id}",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.WAITING_DEDUPLICATION_TO_FINISH,
            launch_data={"trim_path": SCANNED_CHECKOUT_ROOT, "project_path": str(self.checkout), **launch_data},
        )
        pipeline.tests.add(test)
        AISTTestMeta.objects.update_or_create(test=test, defaults={"deduplication_complete": True})
        return pipeline

    def _watch(self, pipeline: AISTPipeline, current_scan: Test) -> tuple[list[list[int]], MagicMock]:
        """Run the deduplication watch; returns the scan's findings as enrichment saw them, and the finish call."""
        findings_at_enrichment: list[list[int]] = []

        def enrich_chord(*, pipeline_id):
            findings_at_enrichment.append(list(Finding.objects.filter(test=current_scan).values_list("id", flat=True)))
            return MagicMock()

        def delete_duplicates():
            Finding.objects.filter(duplicate=True).delete()

        with (
            patch("aist.tasks.dedup.install_pipeline_logging", return_value=logging.getLogger(__name__)),
            patch("aist.tasks.dedup._sleep_poll"),
            patch("aist.tasks.dedup.async_dupe_delete.delay", side_effect=delete_duplicates),
            patch("aist.tasks.enrich.make_enrich_chord", side_effect=enrich_chord),
            patch("aist.tasks.dedup.finish_pipeline") as finish,
            self.captureOnCommitCallbacks(execute=True),
        ):
            watch_deduplication.run(pipeline_id=pipeline.id, log_level="INFO")
        return findings_at_enrichment, finish

    def test_repeat_of_a_reviewed_finding_is_deleted_before_enrichment(self):
        self._reviewed_ancestor()
        current_scan = self._scan("current scan")
        repeat = self._logger_finding(current_scan, file_path=BILLING_SERVICE)
        pipeline = self._deduplicated_pipeline(current_scan)

        findings_at_enrichment, _ = self._watch(pipeline, current_scan)

        self.assertEqual(findings_at_enrichment, [[]])
        self.assertFalse(Finding.objects.filter(pk=repeat.pk).exists())
        pipeline.refresh_from_db()
        self.assertEqual(pipeline.status, AISTStatus.FINDING_POSTPROCESSING)

    def test_new_finding_reaches_enrichment_with_its_fingerprint(self):
        current_scan = self._scan("first scan")
        new_finding = self._logger_finding(current_scan, file_path=BILLING_SERVICE)
        pipeline = self._deduplicated_pipeline(current_scan)

        findings_at_enrichment, _ = self._watch(pipeline, current_scan)

        self.assertEqual(findings_at_enrichment, [[new_finding.pk]])
        new_finding.refresh_from_db()
        self.assertEqual(
            new_finding.finding_meta.get(name=AIST_LHASH_META_NAME).value,
            TOKEN_LINE_FINGERPRINT,
        )

    def test_a_repeat_whose_scan_reported_it_twice_leaves_no_duplicate_without_an_original(self):
        self._reviewed_ancestor()
        current_scan = self._scan("current scan")
        repeat = self._logger_finding(current_scan, file_path=BILLING_SERVICE)
        DojoMeta.objects.create(finding=repeat, name=AIST_LHASH_META_NAME, value=TOKEN_LINE_FINGERPRINT)
        twin = self._logger_finding(current_scan, file_path=BILLING_SERVICE)
        set_duplicate(twin, repeat)

        run_evolution_dedup(pipeline_id="pipe-twins", test_ids=[current_scan.id])

        twin.refresh_from_db()
        self.assertEqual((twin.duplicate, twin.duplicate_finding_id), (True, repeat.id))
        self.assertFalse(Finding.objects.filter(duplicate=True, duplicate_finding__isnull=True).exists())

    def test_findings_without_a_source_tree_keep_their_path_and_finish(self):
        self._reviewed_ancestor()
        current_scan = self._scan("dynamic scan")
        reported_path = f"file://{SCANNED_CHECKOUT_ROOT}/{BILLING_SERVICE}"
        finding = self._logger_finding(current_scan, file_path=reported_path)
        pipeline = self._deduplicated_pipeline(current_scan, finding_postprocessing=False)

        findings_at_enrichment, finish = self._watch(pipeline, current_scan)

        self.assertEqual(findings_at_enrichment, [])
        finish.assert_called_once_with(pipeline.id)
        finding.refresh_from_db()
        self.assertEqual(finding.file_path, reported_path)
        self.assertFalse(finding.duplicate)
