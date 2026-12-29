"""Settling the findings a pipeline re-tested."""

from __future__ import annotations

from celery import shared_task
from django.db import OperationalError

from aist.services.retest_sources import settle_retest


@shared_task(acks_late=True, autoretry_for=(OperationalError,), retry_backoff=True, retry_jitter=True, max_retries=5)
def answer_retest(pipeline_id: str, async_user_id=None) -> None:
    """Record what the re-test found, now that its results are compared or it has ended."""
    del async_user_id  # unused; accepted only for the DojoAsyncTask contract
    settle_retest(pipeline_id)
