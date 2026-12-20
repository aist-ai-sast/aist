"""Revalidate persisted user or token authority before a worker performs a project mutation."""

from aist.authz.permissions import is_administrator
from aist.authz.policy import Action, queryset_for_action
from aist.models import AISTProject


def project_operation_actor(*, project, requester, api_token=None, token_bound=False, administrative=False):
    user = requester
    # Match the admin boundary again when a queued operation reaches a worker.
    if administrative and (token_bound or not is_administrator(user)):
        return None
    if token_bound:
        if (
            api_token is None or requester is None or requester.pk != api_token.user_id
            or api_token.organization_id != project.organization_id
            or not api_token.authority.allows_writes or not api_token.is_usable
        ):
            return None
        user = api_token.scoped_user()
    if user is None or not user.is_active:
        return None
    if not queryset_for_action(resource=AISTProject, action=Action.PROJECT_OPERATE, user=user).filter(pk=project.pk).exists():
        return None
    return user
