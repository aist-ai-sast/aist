from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.paginator import Page, Paginator
from django.http import StreamingHttpResponse
from django.utils import timezone

from aist.models import AISTApiToken

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence


def _qs_without(request, *keys):
    params = request.GET.copy()
    for k in keys:
        params.pop(k, None)
    return urlencode(params, doseq=True)


def page_of(request, items, *, sizes: Sequence[int], default: int, prefix: str = "") -> Page:
    """The page of ``items`` the request asks for; a page size outside ``sizes`` reads as ``default``."""
    try:
        size = int(request.GET.get(f"{prefix}page_size") or default)
    except ValueError:
        size = default
    if size not in sizes:
        size = default
    return Paginator(items, size).get_page(request.GET.get(f"{prefix}page") or 1)


SSE_REAUTHORIZE_SECONDS = 30
SSE_REVOKED_EVENT = "event: revoked\ndata: access revoked\n\n"


def request_still_authorized(request, readable: Callable[[Any], bool]) -> Callable[[], bool]:
    """
    A check, asked again while a stream is open, that the credential the request came with is still
    live and ``readable(user)`` still holds for the account as it is now.

    The account must still be active; a personal access token must still be usable and is applied
    as at authentication; a session must still exist.
    """
    user_id = request.user.pk
    token_id = request.auth.pk if isinstance(getattr(request, "auth", None), AISTApiToken) else None
    session_key = None if token_id is not None else request.session.session_key

    def still_authorized() -> bool:
        if token_id is not None:
            token = AISTApiToken.objects.select_related("user").filter(pk=token_id, user_id=user_id).first()
            if token is None or not token.is_usable or not token.user.is_active:
                return False
            return readable(token.scoped_user())
        user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
        if user is None or not session_key:
            return False
        if not Session.objects.filter(session_key=session_key, expire_date__gt=timezone.now()).exists():
            return False
        return readable(user)

    return still_authorized


def _while_authorized(events: Iterator, still_authorized: Callable[[], bool], every_seconds: float) -> Iterator:
    checked_at = time.monotonic()
    try:
        for event in events:
            if time.monotonic() - checked_at >= every_seconds:
                if not still_authorized():
                    yield SSE_REVOKED_EVENT
                    return
                checked_at = time.monotonic()
            yield event
    finally:
        close = getattr(events, "close", None)
        if close is not None:
            close()


def sse_response(events, still_authorized: Callable[[], bool] | None = None) -> StreamingHttpResponse:
    """
    Stream server-sent ``events`` unbuffered and uncached.

    With ``still_authorized``, an event is sent only while it answers True when asked, at most
    ``SSE_REAUTHORIZE_SECONDS`` after the last answer; once it answers False the stream sends ``event: revoked``
    and ends.
    """
    if still_authorized is not None:
        events = _while_authorized(iter(events), still_authorized, SSE_REAUTHORIZE_SECONDS)
    resp = StreamingHttpResponse(events, content_type="text/event-stream; charset=utf-8")
    resp["Cache-Control"] = "no-cache, no-transform"
    resp["X-Accel-Buffering"] = "no"
    return resp
