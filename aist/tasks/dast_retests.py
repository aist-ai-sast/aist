"""Worker-side preview of a DAST re-test: only a worker can reach the gateway."""

from __future__ import annotations

from celery import shared_task

from aist.integrations.dast_gateway_client import DastGatewayClientError, scoped_dast_gateway_client
from aist.integrations.dast_readiness import check_dast_binding_readiness
from aist.models import AISTPipeline
from aist.services.dast_queue_state import CommandOutcome, CommandState, store_outcome


@shared_task
def preview_dast_retest(
    pipeline_id: str, *, parameters: dict, retest: dict, request_id: str, actor: str, async_user_id=None,
) -> None:
    """Ask DAST what it would do with a re-test request and leave the answer where its page will look."""
    del async_user_id  # unused; accepted only for the DojoAsyncTask contract
    pipeline = AISTPipeline.objects.select_related("dast_binding__target__integration").filter(pk=pipeline_id).first()
    if pipeline is None or pipeline.dast_binding is None:
        return
    target = pipeline.dast_binding.target
    readiness = check_dast_binding_readiness(pipeline.dast_binding)
    if not readiness.ready:
        issue = readiness.issues[0]
        store_outcome(pipeline_id, actor=actor, request_id=request_id, outcome=CommandOutcome(
            state=CommandState.DONE, refusal={"code": issue.code.value, "message": issue.detail}))
        return
    try:
        with scoped_dast_gateway_client(target.integration, execution_id=f"retest-preview-{pipeline.pk}") as client:
            answer = client.retest_preview(target_id=target.provider_id, parameters=parameters, retest=retest)
        outcome = CommandOutcome(
            state=CommandState.DONE, accepted=answer.accepted,
            receipt=answer.payload if answer.accepted else {}, refusal={} if answer.accepted else answer.payload,
        )
    except DastGatewayClientError as exc:
        outcome = CommandOutcome(state=CommandState.DONE, refusal={"code": exc.code, "message": ""})
    store_outcome(pipeline_id, actor=actor, request_id=request_id, outcome=outcome)
