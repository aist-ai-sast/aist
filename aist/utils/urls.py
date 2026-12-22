from __future__ import annotations

import re
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

from django.conf import settings
from django.urls import reverse


def _best_effort_outbound_ip() -> str:
    """Return the outbound IP chosen by the OS when connecting to a public address (no packets actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    finally:
        s.close()


def _is_abs_url(value: str) -> bool:
    try:
        p = urlsplit(value)
        return bool(p.scheme and p.netloc)
    except Exception:
        return False


def _scheme_from_settings_or_request(request):
    """Decide scheme respecting SECURE_SSL_REDIRECT and reverse proxy headers."""
    if getattr(settings, "SECURE_SSL_REDIRECT", False):
        return "https"

    hdr = getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
    if request is not None and hdr:
        header_name, expected_value = hdr
        actual = request.META.get(header_name, "")
        if actual.split(",")[0].strip().lower() == expected_value.lower():
            return "https"

    if request is not None and request.is_secure():
        return "https"

    return "http"


def _normalize_base_url(url: str) -> str:
    """Return 'scheme://host[:port]' without path/query/fragment and no trailing slash."""
    p = urlsplit(url)
    scheme = p.scheme or "http"
    netloc = p.netloc or p.path
    if not netloc:
        return ""
    return urlunsplit((scheme, netloc.strip("/"), "", "", "")).rstrip("/")


def get_public_base_url() -> str:
    return getattr(settings, "PUBLIC_BASE_URL", settings.SITE_URL)


def public_url(path: str) -> str:
    """The absolute URL of the site path ``path`` under the public base URL; ``path`` itself when none is set."""
    base_url = get_public_base_url()
    if not base_url:
        return path
    return urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))


def public_finding_url(finding_id: int) -> str:
    """Absolute URL of the finding's page in the client portal."""
    return public_url(reverse("client_finding_detail", kwargs={"finding_id": finding_id}))


def build_callback_url(pipeline_id: str) -> str:
    return public_url(reverse("aist_api:pipeline_callback", kwargs={"pipeline_id": str(pipeline_id)}))


def url_template(url: str, *placeholders: str) -> str:
    """``url``, reversed with 0 for each integer parameter, with those parameters written as ``placeholders`` in path order."""
    for placeholder in placeholders:
        url = re.sub(r"/0(/|$)", lambda match, value=placeholder: f"/{value}{match.group(1)}", url, count=1)
    return url
