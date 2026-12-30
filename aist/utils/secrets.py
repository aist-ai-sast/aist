from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.urls import Resolver404, resolve
from django.views.debug import get_exception_reporter_filter

_FILTER = get_exception_reporter_filter(None)
MASKED_VALUE = _FILTER.cleansed_substitute
_BARE_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"glpat-[A-Za-z0-9_-]{8,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|ASIA[0-9A-Z]{16}"
    r")(?![A-Za-z0-9])",
)


# A value ends before the next field of a form body (``&name=``), so masking one field keeps the rest.
_KV_VALUE = r"(?P<value>(?:(?!&[\w.%\[\]-]+=)\S)+)"


class SourceRedactedText(str):  # noqa: FURB189 - the JSON encoder writes only a real str

    """Text whose source already removed the secrets it holds; it is shown as received."""

    __slots__ = ()


def as_source_redacted(representation: Mapping) -> dict:
    """``representation`` with its own texts marked as redacted by their source; what it nests is left as it is."""
    def marked(value):
        if isinstance(value, str):
            return SourceRedactedText(value)
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return [SourceRedactedText(item) for item in value]
        return value

    return {key: marked(value) for key, value in representation.items()}


def _is_sensitive_key(key: str) -> bool:
    if key.lower() in _ALWAYS_SENSITIVE_KEYS:
        return True
    return _FILTER.cleanse_setting(key, "value") == MASKED_VALUE


def _mask_url_token(url_value: str) -> str:
    try:
        parsed = urlsplit(url_value)
    except Exception:
        return url_value
    if not parsed.scheme:
        return url_value

    netloc = parsed.netloc
    if "@" in netloc:
        auth_part, host_part = netloc.rsplit("@", 1)
        username, sep, _password = auth_part.partition(":")
        if sep:
            netloc = f"{username}:{MASKED_VALUE}@{host_part}"

    masked_query_parts = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        masked_query_parts.append((key, MASKED_VALUE if _is_sensitive_key(key) else value))
    query = urlencode(masked_query_parts, doseq=True)

    return urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))


def _mask_kv_line(text: str, separator: str) -> str:
    if separator not in text:
        return text

    if separator == ":":
        pattern = re.compile(
            r"(?P<key>\b[A-Za-z0-9_.-]+\b)\s*:\s*(?P<scheme>(?:Bearer|Basic|Token)\s+)?" + _KV_VALUE, re.IGNORECASE)

        def replace_colon(match: re.Match[str]) -> str:
            key = match.group("key")
            if not _is_sensitive_key(key):
                return match.group(0)
            return f"{key}: {match.group('scheme') or ''}{MASKED_VALUE}"

        return pattern.sub(replace_colon, text)

    pattern = re.compile(r"(?P<key>\b[A-Za-z0-9_.-]+\b)=" + _KV_VALUE)

    def replace_equals(match: re.Match[str]) -> str:
        key = match.group("key")
        if not _is_sensitive_key(key):
            return match.group(0)
        return f"{key}={MASKED_VALUE}"

    return pattern.sub(replace_equals, text)


def _mask_urls_in_line(line: str) -> str:
    if "://" not in line:
        return line

    url_pattern = re.compile(r"https?://[^\s\"'<>]+")
    return url_pattern.sub(lambda m: _mask_url_token(m.group(0)), line)


def _mask_bare_tokens_in_line(line: str) -> str:
    return _BARE_TOKEN_PATTERN.sub(MASKED_VALUE, line)


def mask_sensitive_text(text: str) -> str:
    if not text:
        return text

    masked_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        masked_line = _mask_urls_in_line(line)
        masked_line = _mask_kv_line(masked_line, ":")
        masked_line = _mask_kv_line(masked_line, "=")
        masked_line = _mask_bare_tokens_in_line(masked_line)
        masked_lines.append(masked_line)
    return "".join(masked_lines)


# Keys that look sensitive by Django's heuristics but are NOT secrets.
# "key" — generic dict key; "external_key" — issue tracker reference (e.g. PROJ-42);
# "external_id" / "external_url" — issue tracker identifiers, not credentials.
# "vpn_secret" — API response container that already exposes only presence flags
# and non-secret metadata from OrgIntegrationVPNSecretSerializer.
# "source_repo_key" — a DastProjectBinding's plain repository slug (DastProjectBindingSerializer),
# not a credential; matches only because it contains the substring "key".
# "project_key" — the tracker project a work-item provider files tickets into (e.g. SI), not a credential.
# The "*_tokens" / "token_*" group below is DAST agent token *accounting* — model-usage counts and
# their per-phase / per-agent breakdowns from a report's dast_run_metadata (DastRunMetadata). They
# are integers and bucket lists, never credentials, and match only on the substring "token".
# Without these the pipeline card renders "**********" where the spend should be.
# Each entry earns its place by being reachable as a *scalar*: a breakdown the report omitted comes
# through as None, which takes the branch below and would otherwise be replaced by the mask string
# — turning a missing list into text the UI cannot read. A key whose value is always a dict or list
# is deliberately absent from this set, because the container branch above already ignores the key
# name and allowlisting it would only widen the set for nothing.
_NON_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "key",
        "external_key",
        "external_id",
        "external_url",
        "has_token",
        "token_count",
        "has_secret",
        "vpn_secret",
        "tls_key_type",
        "has_client_key",
        "source_repo_key",
        "project_key",
        # Provider document field references, never credential values. Masking these disconnects
        # displayed blocks from their data and changes how a declared command carries its values.
        "data_key",
        "input_key",
        # Message/source attribution, not authentication material.
        "author",
        # An opaque scenario-defined resource name on a DAST queue row (which jobs may not overlap),
        # not a credential. Masking it would corrupt the operator's view of why work is waiting.
        "concurrency_key",
        "total_tokens",
        "input_tokens",
        "output_tokens",
        "thinking_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
        "token_by_phase",
        "token_by_agent_type",
        "token_by_job",
        "token_accounting_consistent",
        "tokens_per_check",
    },
)

_ALWAYS_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "ovpn_content",
        "ca_cert",
        "client_cert",
        "client_key",
        "tls_auth_key",
        "vpn_username",
        "vpn_password",
    },
)


# Mappings whose keys are *data*, not field names, so the key-name heuristic must not be applied
# to them. "counts" — /findings/tags/ facet counts keyed by tag name (aist/api/tags.py): scanner
# tags such as "NoHardcodedPasswords" or "TooSmallKeySize" would otherwise be taken for sensitive
# field names and their counts replaced by the mask. Only integer counts are exempt; any other
# value under such a mapping is masked exactly as it would be anywhere else.
_DATA_KEYED_MAPPINGS: frozenset[str] = frozenset({"counts"})


def mask_sensitive_data(value: dict | list | tuple | str | None) -> dict | list | tuple | str | None:
    if value is None or isinstance(value, SourceRedactedText):
        return value
    if isinstance(value, str):
        return mask_sensitive_text(value)
    if isinstance(value, Mapping):
        masked: dict = {}
        for key, item in value.items():
            # A container (list/dict) is always recursed into, regardless of whether its
            # key name looks sensitive — a key like "tokens" must not collapse the whole
            # list just because "tokens" matches the sensitive-substring heuristic.
            if isinstance(item, Mapping) and str(key).lower() in _DATA_KEYED_MAPPINGS:
                masked[key] = {
                    data_key: data_value if isinstance(data_value, int) else mask_sensitive_data({data_key: data_value})[data_key]
                    for data_key, data_value in item.items()
                }
            elif isinstance(item, (Mapping, list, tuple)):
                masked[key] = mask_sensitive_data(item)
            elif _is_sensitive_key(str(key)) and str(key).lower() not in _NON_SENSITIVE_KEYS:
                masked[key] = MASKED_VALUE
            else:
                masked[key] = mask_sensitive_data(item)
        return masked
    if isinstance(value, tuple):
        return tuple(mask_sensitive_data(item) for item in value)
    if isinstance(value, list):
        return [mask_sensitive_data(item) for item in value]
    return value


def is_openapi_payload(data: object) -> bool:
    """True if ``data`` is an OpenAPI schema document (never masked)."""
    return isinstance(data, Mapping) and "openapi" in data and "paths" in data and "info" in data


def view_disables_masking(request) -> bool:
    """
    True if the view resolved for ``request`` declares ``disable_response_masking = True``.

    Single source of truth for the response-masking opt-out (e.g. the one-time
    reveal of a freshly created API token secret) — shared by every layer that
    masks responses (``aist.api.response.install_masked_api_response`` and
    ``aist_site.middleware.AistResponseMaskingMiddleware``) so they can never
    disagree about which views opted out.
    """
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    view_class = getattr(match.func, "view_class", None)
    return bool(getattr(view_class, "disable_response_masking", False))


class SensitiveLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_sensitive_text(record.msg)
        else:
            record.msg = mask_sensitive_data(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(mask_sensitive_text(arg) if isinstance(arg, str) else mask_sensitive_data(arg) for arg in record.args)
            else:
                record.args = mask_sensitive_data(record.args)
        return True


def get_sensitive_log_filter() -> logging.Filter:
    return SensitiveLogFilter()
