"""
A SARIF report whose locations are absolute ``file:`` URIs, as ESLint's formatter writes them: import stores the
decoded path relative to the scanned checkout and matches profile exclusions against it, deduplication fingerprints
its line from the checked-out source, and enrichment links it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from dojo.middleware import watson_search_context_for_task
from dojo.models import DojoMeta, Finding

from aist.dedupe.evolution import AIST_LHASH_META_NAME, annotate_line_fingerprints
from aist.internal_upload import ScanCheckout
from aist.link_builder import SOURCEFILE_LINK_META_NAME, LinkBuilder
from aist.models import AISTStatus, AISTTestMeta
from aist.profile import ProjectProfile
from aist.tasks.dedup import watch_deduplication
from aist.tasks.enrich import enrich_finding_batch
from aist.test.scan_import_helpers import import_report, upload_engagement
from aist.test.test_api import AISTApiBase, create_pipeline

CHECKOUT_ROOT = "/workspace/storefront"
PAGE_SOURCE = "export default function Page({ params }) {\n  const raw = params.query;\n  return lookup[raw];\n}\n"
PAGE_LINE = 3


def eslint_sarif(locations: list[tuple[str, int]]) -> bytes:
    """An ESLint SARIF report with one object-injection result at each (file URI, line)."""
    return json.dumps({
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "ESLint",
                "rules": [{
                    "id": "security/detect-object-injection",
                    "shortDescription": {"text": "Detects variable[key] as a left- or right-hand assignment operand."},
                }],
            }},
            "artifacts": [{"location": {"uri": uri}} for uri, _line in locations],
            "results": [
                {
                    "level": "warning",
                    "message": {"text": "Generic Object Injection Sink"},
                    "ruleId": "security/detect-object-injection",
                    "ruleIndex": 0,
                    "locations": [{"physicalLocation": {
                        "artifactLocation": {"uri": uri, "index": index},
                        "region": {"startLine": line, "startColumn": 10},
                    }}],
                }
                for index, (uri, line) in enumerate(locations)
            ],
        }],
    }).encode()


class SarifFileUriPathTests(AISTApiBase):

    def setUp(self):
        super().setUp()
        self.engagement = upload_engagement(self.product, "eslint_security main")
        self.source_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.source_root, ignore_errors=True)
        page = self.source_root / "src" / "app" / "[slug]" / "page.tsx"
        page.parent.mkdir(parents=True)
        page.write_text(PAGE_SOURCE, encoding="utf-8")

    def _import(self, locations, checkout=None):
        return import_report(
            self.engagement,
            eslint_sarif(locations),
            report_name="eslint_security.sarif",
            scan_type="SARIF",
            lead=self.user,
            checkout=checkout or ScanCheckout(root=CHECKOUT_ROOT),
        )

    def test_a_profile_path_exclusion_matches_the_decoded_file_uri_path(self):
        profile = ProjectProfile.from_dict({"paths": {"exclude": ["/src/generated code/"]}})

        test, _findings = self._import(
            [
                (f"file://{CHECKOUT_ROOT}/src/app/%5Bslug%5D/page.tsx", PAGE_LINE),
                (f"file://{CHECKOUT_ROOT}/src/generated%20code/client.ts", 1),
            ],
            ScanCheckout(profile=profile, root=CHECKOUT_ROOT),
        )

        self.assertEqual(list(Finding.objects.filter(test=test).values_list("line", flat=True)), [PAGE_LINE])

    def test_the_path_imported_relative_to_the_checkout_is_linked_by_enrichment(self):
        _test, findings = self._import([(f"file://{CHECKOUT_ROOT}/src/app/%5Bslug%5D/page.tsx", PAGE_LINE)])
        finding = findings[0]

        with patch("dojo.celery_dispatch.dojo_dispatch_task"), watson_search_context_for_task():
            enrich_finding_batch.run([finding.id], CHECKOUT_ROOT, self.pv.id)

        finding.refresh_from_db()
        self.assertEqual(finding.file_path, "src/app/[slug]/page.tsx")
        link = DojoMeta.objects.get(finding=finding, name=SOURCEFILE_LINK_META_NAME).value
        self.assertEqual(LinkBuilder.parse(link), (self.pv.id, "src/app/[slug]/page.tsx"))

    def test_the_line_fingerprint_is_read_from_the_checked_out_source(self):
        _test, findings = self._import([(f"file://{CHECKOUT_ROOT}/src/app/%5Bslug%5D/page.tsx", PAGE_LINE)])
        finding = findings[0]

        annotated = annotate_line_fingerprints([finding.id], str(self.source_root))

        self.assertEqual(annotated, 1)
        expected = hashlib.sha256(b"return lookup[raw];").hexdigest()[:16]
        self.assertEqual(DojoMeta.objects.get(finding=finding, name=AIST_LHASH_META_NAME).value, expected)

    def test_an_encoded_traversal_out_of_the_checkout_is_never_read(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        (outside / "secret.txt").write_text("worker secret\n", encoding="utf-8")
        traversal = f"file://{CHECKOUT_ROOT}/%2e%2e/{outside.name}/secret.txt"
        _test, findings = self._import([(traversal, 1)])
        finding = findings[0]

        annotated = annotate_line_fingerprints([finding.id], str(self.source_root))

        self.assertEqual(annotated, 0)
        self.assertFalse(DojoMeta.objects.filter(finding=finding, name=AIST_LHASH_META_NAME).exists())

    def test_a_source_link_built_from_an_unenriched_file_uri_opens_the_decoded_path(self):
        link = LinkBuilder(self.pv.id, CHECKOUT_ROOT).build(f"file://{CHECKOUT_ROOT}/src/app/%5Bslug%5D/page.tsx")

        self.assertEqual(LinkBuilder.parse(link), (self.pv.id, "src/app/[slug]/page.tsx"))

    def test_the_deduplication_stage_fingerprints_findings_from_the_checkout_its_scan_recorded(self):
        test, findings = self._import([(f"file://{CHECKOUT_ROOT}/src/app/%5Bslug%5D/page.tsx", PAGE_LINE)])
        pipeline = create_pipeline(
            "eslint-run",
            status=AISTStatus.WAITING_DEDUPLICATION_TO_FINISH,
            project_version=self.pv,
            launch_data={"trim_path": CHECKOUT_ROOT, "project_path": str(self.source_root)},
        )
        pipeline.tests.add(test)
        AISTTestMeta.objects.update_or_create(test=test, defaults={"deduplication_complete": True})

        with (
            patch("aist.tasks.dedup.install_pipeline_logging", return_value=logging.getLogger(__name__)),
            patch("aist.tasks.enrich.make_enrich_chord"),
            patch("dojo.celery_dispatch.dojo_dispatch_task"),
            watson_search_context_for_task(),
        ):
            watch_deduplication.run(pipeline_id=pipeline.id, log_level="INFO")

        finding = Finding.objects.get(pk=findings[0].pk)
        self.assertEqual(finding.file_path, "src/app/[slug]/page.tsx")
        expected = hashlib.sha256(b"return lookup[raw];").hexdigest()[:16]
        self.assertEqual(DojoMeta.objects.get(finding=finding, name=AIST_LHASH_META_NAME).value, expected)
