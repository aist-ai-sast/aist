from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.core.paginator import Page, Paginator
from django.http import StreamingHttpResponse

if TYPE_CHECKING:
    from collections.abc import Sequence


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


def sse_response(events) -> StreamingHttpResponse:
    """Stream server-sent ``events`` unbuffered and uncached."""
    resp = StreamingHttpResponse(events, content_type="text/event-stream; charset=utf-8")
    resp["Cache-Control"] = "no-cache, no-transform"
    resp["X-Accel-Buffering"] = "no"
    return resp
