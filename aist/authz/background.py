"""Revalidate persisted user or token authority before a worker performs a project mutation."""

from aist.authz.policy import Action, queryset_for_action
from aist.models import AISTProject, ApiTokenScope


def project_operation_actor(*, project, requester, api_token=None, token_bound=False, administrative=False):
    user = requester
    # Match the admin boundary again when a queued operation reaches a worker.
    if administrative and (token_bound or user is None or not user.is_superuser):
        return None
    if token_bound:
        if (
            api_token is None or requester is None or requester.pk != api_token.user_id
            or api_token.organization_id != project.organization_id
            or api_token.scope != ApiTokenScope.READ_WRITE or not api_token.is_usable
        ):
            return None
        user = api_token.user
        user._aist_token_organization_id = api_token.organization_id
    if user is None or not user.is_active:
        return None
    if not queryset_for_action(resource=AISTProject, action=Action.PROJECT_OPERATE, user=user).filter(pk=project.pk).exists():
        return None
    return user
