"""Recover onboarding deliveries after worker or broker interruption."""

from celery import shared_task

from aist.services.dast_target_onboarding import cleanup_delivered_attachments, due_tasks, process_task


@shared_task
def process_dast_target_onboarding(task_id: str, *, async_user_id=None):
    del async_user_id
    process_task(task_id)


@shared_task
def reconcile_dast_target_onboarding(*, async_user_id=None):
    del async_user_id
    cleanup_delivered_attachments()
    for task_id in due_tasks().iterator():
        process_dast_target_onboarding.delay(str(task_id))
