from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from django.db.models import Q
from dojo.finding.deduplication import set_duplicate
from dojo.models import DojoMeta, Finding

from aist.utils.archive import safe_join

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

AIST_EVOLUTION_TAG = "aist:evolved:auto"
AIST_LHASH_META_NAME = "aist:lhash"
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def line_fingerprint(lines: Sequence[str], line_number: int) -> str | None:
    """
    Return the AIST_LHASH_META_NAME value of the 1-based `line_number` in `lines`.

    The value is the first 16 hex digits of the SHA-256 of the line without surrounding whitespace;
    None when the line does not exist or is blank.
    """
    if not 1 <= line_number <= len(lines):
        return None
    content = lines[line_number - 1].strip()
    return sha256(content.encode()).hexdigest()[:16] if content else None


def _checkout_source_lines(source_root: Path, file_path: str) -> list[str] | None:
    """
    The lines of the regular file at the checkout-relative ``file_path`` inside ``source_root``.

    None when it resolves outside ``source_root``, is not a regular file, or cannot be read.
    """
    try:
        full = safe_join(source_root, file_path)
    except ValueError:
        return None
    if not full.is_file():
        return None
    try:
        return full.read_text(errors="replace").splitlines()
    except OSError:
        return None


@dataclass
class FingerprintTally:

    """What one fingerprinting pass did: fingerprints computed, and findings left without one and why."""

    fingerprinted: int = 0
    unreadable: int = 0
    blank: int = 0


def store_line_fingerprints[SourceKey](
    groups: Mapping[SourceKey, Sequence[tuple[int, int]]],
    read_lines: Callable[[SourceKey], Sequence[str] | None],
    *,
    dry_run: bool = False,
) -> FingerprintTally:
    """
    Store a DojoMeta(name=AIST_LHASH_META_NAME) for each ``(finding id, line)`` of ``groups``.

    Each group is one source file, read once through ``read_lines``; None from it leaves the group's findings
    without a fingerprint, as does a blank or missing line. A finding that already has one keeps it.
    """
    tally = FingerprintTally()
    to_create = []
    for key, members in groups.items():
        lines = read_lines(key)
        if lines is None:
            tally.unreadable += len(members)
            continue
        for finding_id, line in members:
            fingerprint = line_fingerprint(lines, line)
            if fingerprint is None:
                tally.blank += 1
                continue
            to_create.append(DojoMeta(name=AIST_LHASH_META_NAME, value=fingerprint, finding_id=finding_id))
    if to_create and not dry_run:
        DojoMeta.objects.bulk_create(to_create, ignore_conflicts=True)
    tally.fingerprinted = len(to_create)
    return tally


def annotate_line_fingerprints(finding_ids: Iterable[int], source_root: str) -> int:
    """
    Fingerprint the findings' lines from the checkout at ``source_root``; return how many were computed.

    A finding's ``file_path`` is read as relative to the checkout. A finding whose file resolves outside
    ``source_root`` or is not a readable regular file gets no fingerprint.
    """
    if not source_root:
        return 0
    groups: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for finding_id, file_path, line in Finding.objects.filter(id__in=finding_ids).values_list("id", "file_path", "line"):
        if file_path and line:
            groups[file_path].append((finding_id, line))
    tally = store_line_fingerprints(groups, partial(_checkout_source_lines, Path(source_root)))
    if tally.unreadable:
        logger.warning(
            "No line fingerprint for %s findings: their source file is not readable inside the checkout %s",
            tally.unreadable,
            source_root,
        )
    return tally.fingerprinted


def _normalize_vuln_id(vuln_id: str) -> str:
    """
    Normalize a scanner rule identifier so that format changes between scanner
    versions (dots/hyphens/slashes vs underscores) do not prevent evolution matching.

    Examples:
      "javascript.browser.security.insufficient-postmessage-origin-validation"
      → "javascript_browser_security_insufficient_postmessage_origin_validation"
      "python/XSS" → "python_xss"

    """
    return _NON_ALNUM_RE.sub("_", vuln_id.lower())


MatchKey = tuple[int, str, str, str, str]


def _match_key(finding: Finding, lhash: str) -> MatchKey:
    """
    What two findings must share to be one finding that moved: product, file, rule, scanner and line content.

    The scanner type keeps different analyzers reporting the same line with an empty rule id apart.
    """
    return (
        finding.test.engagement.product_id,
        finding.file_path or "",
        _normalize_vuln_id(finding.vuln_id_from_tool or ""),
        finding.test.test_type.name if finding.test and finding.test.test_type else "",
        lhash,
    )


def _findings_with_hash(test_ids: Iterable[int]) -> list[tuple[Finding, str]]:
    """The tests' non-duplicate findings that carry a line fingerprint, each with that fingerprint."""
    findings = (
        Finding.objects
        .filter(test_id__in=test_ids, duplicate=False)
        .prefetch_related("finding_meta")
        .select_related("test__engagement", "test__test_type")
    )
    pairs = []
    for finding in findings:
        lhash = next((m.value for m in finding.finding_meta.all() if m.name == AIST_LHASH_META_NAME), None)
        if lhash:
            pairs.append((finding, lhash))
    return pairs


def _ancestor_index(findings_with_hash: Sequence[tuple[Finding, str]], test_ids: Iterable[int]) -> dict[MatchKey, Finding]:
    """
    The oldest earlier finding of the same products for each match key, from other tests.

    Mitigated findings are not ancestors: fixed code that comes back is a regression and is triaged again.
    Findings reviewed as false positive, out of scope or risk-accepted are, so a new finding inherits that
    decision; closing a finding as a false positive also sets ``is_mitigated``, so those statuses are matched
    explicitly.
    """
    ancestor_metas = (
        DojoMeta.objects
        .filter(
            Q(finding__is_mitigated=False)
            | Q(finding__false_p=True)
            | Q(finding__out_of_scope=True)
            | Q(finding__risk_accepted=True),
            name=AIST_LHASH_META_NAME,
            value__in={lhash for _, lhash in findings_with_hash},
            finding__test__engagement__product_id__in={f.test.engagement.product_id for f, _ in findings_with_hash},
            finding__duplicate=False,
        )
        .exclude(finding__test_id__in=test_ids)
        .select_related("finding__test__engagement", "finding__test__test_type")
        .order_by("finding__created", "finding__id")
    )
    index: dict[MatchKey, Finding] = {}
    for meta in ancestor_metas:
        if meta.finding is not None:
            index.setdefault(_match_key(meta.finding, meta.value), meta.finding)
    return index


def _mark_evolved(finding: Finding, ancestor: Finding, pipeline_id: str, logger: logging.Logger) -> bool:
    """Mark ``finding`` a duplicate of ``ancestor`` and tag it as evolved; False, logged, when that fails."""
    try:
        set_duplicate(finding, ancestor)
        finding.tags.add(AIST_EVOLUTION_TAG)
    except Exception:
        logger.exception("Evolution dedup failed for finding %d (pipeline=%s)", finding.id, pipeline_id)
        return False
    return True


def run_evolution_dedup(
    *,
    pipeline_id: str,
    test_ids: list[int],
    logger: logging.Logger = logger,
    dry_run: bool = False,
) -> int:
    """
    Match non-duplicate findings from the current pipeline against historical
    findings with the same code content fingerprint (aist:lhash) and mark
    them as duplicates.

    Expects checkout-relative file paths, which import stores, and stored
    aist:lhash values, which the deduplication stage stores before it calls this.

    Uses two bulk queries instead of per-finding lookups to stay efficient
    for large pipelines (thousands of findings).

    When dry_run=True, counts matches without writing to the database.
    """
    findings_with_hash = _findings_with_hash(test_ids)
    if not findings_with_hash:
        logger.info("Evolution dedup: no findings with lhash (pipeline=%s)", pipeline_id)
        return 0

    ancestor_index = _ancestor_index(findings_with_hash, test_ids)
    matched = 0
    for finding, lhash in findings_with_hash:
        ancestor = ancestor_index.get(_match_key(finding, lhash))
        # The index holds the oldest match; if even that one is newer, the current
        # finding is the root of the chain. Pointing it at a newer finding inverts
        # the chain and later breaks set_duplicate's re-parenting of its children.
        if ancestor is None or (ancestor.created, ancestor.id) >= (finding.created, finding.id):
            continue
        if dry_run or _mark_evolved(finding, ancestor, pipeline_id, logger):
            matched += 1

    logger.info(
        "Evolution dedup: %d/%d findings matched (pipeline=%s, dry_run=%s)",
        matched,
        len(findings_with_hash),
        pipeline_id,
        dry_run,
    )
    return matched
