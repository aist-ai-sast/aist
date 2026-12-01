from __future__ import annotations

from celery import shared_task

from aist.services.pipeline_actions import execute_action_run


@shared_task(name="aist.run_pipeline_action")
def run_pipeline_action(pipeline_id: str, key: str, async_user_id=None) -> None:
    """Run the pipeline action claimed under ``key``; a run that is no longer pending is left as it is."""
    execute_action_run(pipeline_id, key)
