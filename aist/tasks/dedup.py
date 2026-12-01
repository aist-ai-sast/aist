from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from celery import shared_task
from django.conf import settings
from django.db import OperationalError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from dojo.finding.deduplication import do_dedupe_batch_task
from dojo.models import Finding, Test
from dojo.tasks import async_dupe_delete

from aist.dedupe.evolution import annotate_line_fingerprints, run_evolution_dedup
from aist.launch_data import PipelineLaunchData
from aist.logging_transport import install_pipeline_logging
from aist.models import (
    AISTPipeline,
    AISTStatus,
    AISTTestMeta,
    ProcessedFinding,
    TestDeduplicationProgress,
)
from aist.services.pipeline_lifecycle import lock_existing_pipeline
from aist.utils.pipeline import finish_pipeline, set_pipeline_status

logger = logging.getLogger(__name__)

DEDUP_POLL_SLEEP_S = getattr(settings, "AIST_DEDUP_POLL_SLEEP_S", 3)
DEDUP_STALE_TIMEOUT_S = getattr(settings, "AIST_DEDUP_STALE_TIMEOUT_S", 600)
DEDUP_RECONCILE_INTERVAL_S = getattr(settings, "AIST_DEDUP_RECONCILE_INTERVAL_S", 300)
DEDUP_RECONCILE_BATCH_SIZE = getattr(settings, "AIST_DEDUP_RECONCILE_BATCH_SIZE", 200)
DEDUP_RECONCILE_MAX_ATTEMPTS = getattr(settings, "AIST_DEDUP_RECONCILE_MAX_ATTEMPTS", 3)
DEDUP_MAX_WAIT_S = getattr(settings, "AIST_DEDUP_MAX_WAIT_S", 3600)
DEDUP_DUPLICATE_DELETE_TRIGGER_INTERVAL_S = getattr(
    settings,
    "AIST_DEDUP_DUPLICATE_DELETE_TRIGGER_INTERVAL_S",
    60,
)


def _chunked_ids(iterator, batch_size: int):
    batch = []
    for item in iterator:
        batch.append(item)
        if len(batch) >= batch_size:
            yield batch
            batch = []
    if batch:
        yield batch


@dataclass(frozen=True)
class DedupDeadlines:

    """Moments before which deduplication progress counts as stale, a reconcile as due, and waiting as over."""

    stale: datetime
    reconcile: datetime
    max_wait: datetime

    @classmethod
    def at(cls, now: datetime) -> DedupDeadlines:
        return cls(
            stale=now - timedelta(seconds=DEDUP_STALE_TIMEOUT_S),
            reconcile=now - timedelta(seconds=DEDUP_RECONCILE_INTERVAL_S),
            max_wait=now - timedelta(seconds=DEDUP_MAX_WAIT_S),
        )


def _progress_is_stale(prog: TestDeduplicationProgress, *, stale_deadline, reconcile_deadline) -> bool:
    return not (
        (prog.last_progress_at and prog.last_progress_at >= stale_deadline)
        or (prog.last_reconcile_at and prog.last_reconcile_at > reconcile_deadline)
    )


def _requeue_missing_findings(*, test_id: int, batch_size: int, logger) -> int:
    missing_qs = (
        Finding.objects
        .filter(test_id=test_id)
        .filter(
            ~Exists(
                ProcessedFinding.objects.filter(
                    test_id=test_id,
                    finding_id=OuterRef("id"),
                ),
            ),
        )
        .values_list("id", flat=True)
    )
    total = 0
    for batch in _chunked_ids(missing_qs.iterator(), batch_size):
        if not batch:
            continue
        do_dedupe_batch_task(batch)
        total += len(batch)
    if total:
        logger.info("Requeued %s findings for deduplication (test_id=%s)", total, test_id)
    return total


def _release_pipeline_after_dedup(pipeline_id: str) -> None:
    """
    Hand a deduplicated pipeline to the tail its findings support, via on_commit so the
    dispatch only happens if the transition commits.

    Findings that describe a running system have no source tree to enrich against and no code
    for AIST to triage, so that pipeline finishes here instead of entering post-processing.

    Idempotent: if the pipeline has already moved past WAITING_DEDUPLICATION_TO_FINISH
    (e.g. a concurrent watch_deduplication instance already released it), this is a no-op.
    """
    from aist.tasks.enrich import make_enrich_chord  # noqa: PLC0415

    with transaction.atomic():
        pipeline = lock_existing_pipeline(pipeline_id)
        if pipeline.status != AISTStatus.WAITING_DEDUPLICATION_TO_FINISH:
            logger.debug(
                "Pipeline %s already past dedup status (%s); skipping release.",
                pipeline_id,
                pipeline.status,
            )
            return
        if not PipelineLaunchData(pipeline.launch_data).finding_postprocessing:
            transaction.on_commit(partial(finish_pipeline, pipeline_id))
            return
        set_pipeline_status(pipeline, AISTStatus.FINDING_POSTPROCESSING)
        transaction.on_commit(lambda: make_enrich_chord(pipeline_id=pipeline_id).apply_async())


def _ensure_dedup_tracking_rows(test_ids: list[int]) -> None:
    if not test_ids:
        return
    existing = set(
        TestDeduplicationProgress.objects
        .filter(test_id__in=test_ids)
        .values_list("test_id", flat=True),
    )
    missing_ids = [tid for tid in test_ids if tid not in existing]
    if missing_ids:
        now = timezone.now()
        TestDeduplicationProgress.objects.bulk_create(
            [
                TestDeduplicationProgress(
                    test_id=tid,
                    started_at=now,
                    last_progress_at=now,
                )
                for tid in missing_ids
            ],
            ignore_conflicts=True,
        )
    AISTTestMeta.objects.bulk_create(
        [AISTTestMeta(test_id=tid) for tid in test_ids],
        ignore_conflicts=True,
    )


def _sleep_poll() -> None:
    time.sleep(DEDUP_POLL_SLEEP_S)


def _hash_dedup_abandoned(
    *,
    pipeline_id: str,
    test_ids: list[int],
    now: datetime,
    deadlines: DedupDeadlines,
    logger,
) -> bool:
    """
    Whether to stop waiting for the tests' unfinished hash deduplication: its time or its retries ran out.

    While it is still worth waiting, stalled tests are queued for reconciliation.
    """
    progress_qs = (
        TestDeduplicationProgress.objects
        .filter(test_id__in=test_ids, deduplication_complete=False)
    )
    progress_qs.filter(started_at__isnull=True).update(
        started_at=now,
        last_progress_at=now,
    )
    progress_qs.filter(last_progress_at__isnull=True).update(last_progress_at=now)

    has_max_wait_timeout = progress_qs.filter(started_at__lt=deadlines.max_wait).exists()
    if has_max_wait_timeout:
        logger.error(
            "Deduplication timeout reached; no longer waiting for it (pipeline_id=%s).",
            pipeline_id,
        )
        return True

    has_retries_exhausted = progress_qs.filter(
        reconcile_attempts__gte=DEDUP_RECONCILE_MAX_ATTEMPTS,
        last_progress_at__lt=deadlines.stale,
    ).exists()
    if has_retries_exhausted:
        logger.error(
            "Deduplication retries exhausted; no longer waiting for it (pipeline_id=%s).",
            pipeline_id,
        )
        return True

    stale_ids = list(
        progress_qs
        .filter(last_progress_at__lt=deadlines.stale)
        .exclude(last_reconcile_at__gt=deadlines.reconcile)
        .exclude(reconcile_attempts__gte=DEDUP_RECONCILE_MAX_ATTEMPTS)
        .values_list("test_id", flat=True),
    )
    if stale_ids:
        reconcile_deduplication.delay(
            batch_size=DEDUP_RECONCILE_BATCH_SIZE,
            test_ids=stale_ids,
            stale_only=True,
        )
    return False


@shared_task(bind=True)
def watch_deduplication(self, pipeline_id: str, log_level, async_user_id=None) -> None:
    """
    Hold the pipeline in WAITING_DEDUPLICATION_TO_FINISH until every deduplication of its findings is done.

    Once hash deduplication of the imported tests completes (or is given up on), the findings are correlated
    with earlier findings at the same line of code, the duplicates both steps marked are deleted, and the
    pipeline is released to the tail its findings support. Polling sleeps between checks.
    """
    pipeline = AISTPipeline.objects.get(id=pipeline_id)

    logger = install_pipeline_logging(pipeline_id, log_level)
    if not pipeline.tests.exists():
        finish_pipeline(pipeline_id, degraded=True)
        logger.warning("No tests to wait")
        return

    test_ids = list(pipeline.tests.values_list("id", flat=True))
    _ensure_dedup_tracking_rows(test_ids)

    try:
        _poll_dedup_until_done(pipeline, test_ids, logger)
    except Exception:
        logger.exception(
            "Exception while waiting for deduplication to finish (pipeline_id=%s)", pipeline_id,
        )
        finish_pipeline(pipeline_id, degraded=True)


def _still_in_dedup_window(pipeline: AISTPipeline) -> bool:
    """
    Whether the pipeline still waits for deduplication.

    It leaves the window when it is stopped, or when a concurrent watcher of the same pipeline released it.
    """
    pipeline.refresh_from_db(fields=["status"])
    return pipeline.status == AISTStatus.WAITING_DEDUPLICATION_TO_FINISH


def _wait_for_hash_dedup(pipeline: AISTPipeline, test_ids: list[int], logger) -> bool:
    """Wait until hash deduplication of the tests completes or is given up on; False if the pipeline left first."""
    while _still_in_dedup_window(pipeline):
        if not AISTTestMeta.objects.filter(test_id__in=test_ids, deduplication_complete=False).exists():
            return True
        now = timezone.now()
        if _hash_dedup_abandoned(
            pipeline_id=pipeline.id, test_ids=test_ids, now=now, deadlines=DedupDeadlines.at(now), logger=logger,
        ):
            return True
        _sleep_poll()
    return False


def _correlate_by_source(pipeline: AISTPipeline, test_ids: list[int], logger) -> None:
    """
    Mark the pipeline's findings that repeat an earlier finding at the same line of code as its duplicates.

    A pipeline whose findings have no source tree skips this. A failure is logged and the pipeline continues, as
    it does without a match.
    """
    if not PipelineLaunchData(pipeline.launch_data).finding_postprocessing:
        return
    try:
        finding_ids = list(
            Finding.objects.filter(test_id__in=test_ids, duplicate=False).values_list("id", flat=True),
        )
        annotate_line_fingerprints(finding_ids, pipeline.source_root)
        run_evolution_dedup(pipeline_id=pipeline.id, test_ids=test_ids, logger=logger)
    except Exception:
        logger.exception("Evolution dedup failed (pipeline_id=%s); continuing.", pipeline.id)


def _wait_for_duplicate_cleanup(pipeline: AISTPipeline, test_ids: list[int], logger) -> None:
    """
    Have the marked duplicates deleted, then release the pipeline.

    Deletion is requested at most once per interval. When the wait runs out, the pipeline is released with the
    duplicates still present.
    """
    last_delete_request: float | None = None
    while _still_in_dedup_window(pipeline):
        if not Finding.objects.filter(test_id__in=test_ids, duplicate=True).exists():
            _release_pipeline_after_dedup(pipeline.id)
            return
        now_ts = time.time()
        if last_delete_request is None or now_ts - last_delete_request >= DEDUP_DUPLICATE_DELETE_TRIGGER_INTERVAL_S:
            async_dupe_delete.delay()
            last_delete_request = now_ts
        max_wait = DedupDeadlines.at(timezone.now()).max_wait
        if TestDeduplicationProgress.objects.filter(test_id__in=test_ids, started_at__lt=max_wait).exists():
            logger.error("Duplicate cleanup timeout reached; releasing pipeline (pipeline_id=%s).", pipeline.id)
            _release_pipeline_after_dedup(pipeline.id)
            return
        _sleep_poll()


def _poll_dedup_until_done(pipeline: AISTPipeline, test_ids: list[int], logger) -> None:
    if not _wait_for_hash_dedup(pipeline, test_ids, logger):
        return
    _correlate_by_source(pipeline, test_ids, logger)
    _wait_for_duplicate_cleanup(pipeline, test_ids, logger)


@shared_task(
    name="aist.reconcile_deduplication",
    rate_limit="5/s",                    # throttle to protect the DB
    autoretry_for=(OperationalError,),   # retry on transient DB issues
    retry_backoff=True,
    retry_jitter=True,
    max_retries=5,
)
def reconcile_deduplication(
    batch_size: int = 200,
    max_runtime_s: int = 50,
    async_user_id=None,
    *,
    test_ids: list[int] | None = None,
    stale_only: bool = True,
) -> dict:
    """
    Reconcile deduplication progress and requeue missing findings when progress stalls.

    How it works:
    - Always refresh pending_tasks based on ProcessedFinding (single source of truth).
    - If stale_only is True, only requeue tests with no recent progress and no recent reconcile.
    - If stale_only is False, reconcile all matching tests (useful for manual/cron runs).

    Concurrency:
    - Uses row-level lock on TestDeduplicationProgress with skip_locked=True to avoid contention.
    """
    start = time.time()
    processed = 0
    requeued = 0
    now = timezone.now()
    deadlines = DedupDeadlines.at(now)

    # Fetch candidate Tests; optionally restrict to specific test_ids.
    metas_qs = AISTTestMeta.objects.filter(deduplication_complete=False)
    if test_ids:
        metas_qs = metas_qs.filter(test_id__in=test_ids)
    metas = (
        metas_qs
        .select_related("test", "test__dedupe_progress")
        .order_by("test__updated" if hasattr(Test, "updated") else "test__id")[:batch_size]
    )

    for meta in metas:
        test = meta.test
        if time.time() - start > max_runtime_s:
            break

        try:
            prog = test.dedupe_progress
        except TestDeduplicationProgress.DoesNotExist:
            prog = None

        if prog is None:
            continue  # no progress row yet — a later run can create/handle it

        # Strict per-item reconciliation with row lock on the progress record.
        with transaction.atomic():
            # Lock just this progress row; if another worker already locked it,
            # skip it now to avoid contention and try others.
            locked_prog = (
                TestDeduplicationProgress.objects
                .select_for_update(skip_locked=True)
                .get(pk=prog.pk)
            )

            # Always refresh pending to sync state with DB (SSOT: ProcessedFinding).
            locked_prog.refresh_pending_tasks()
            locked_prog.refresh_from_db()

            # Nothing to do if complete or attempts exceeded.
            if locked_prog.deduplication_complete:
                processed += 1
                continue

            if locked_prog.reconcile_attempts >= DEDUP_RECONCILE_MAX_ATTEMPTS:
                processed += 1
                continue

            # When stale_only is set, requeue only if:
            # - no recent progress
            # - no recent reconcile
            if stale_only:
                if not _progress_is_stale(
                    locked_prog,
                    stale_deadline=deadlines.stale,
                    reconcile_deadline=deadlines.reconcile,
                ):
                    processed += 1
                    continue

            # Requeue missing findings (no ProcessedFinding) for this test.
            requeued += _requeue_missing_findings(
                test_id=locked_prog.test_id,
                batch_size=batch_size,
                logger=install_pipeline_logging("reconcile_dedup", "INFO"),
            )
            locked_prog.last_reconcile_at = now
            locked_prog.reconcile_attempts += 1
            locked_prog.save(update_fields=["last_reconcile_at", "reconcile_attempts"])
            processed += 1
    return {
        "processed": processed,
        "requeued": requeued,
        "batch_size": batch_size,
        "duration_s": round(time.time() - start, 3),
    }
