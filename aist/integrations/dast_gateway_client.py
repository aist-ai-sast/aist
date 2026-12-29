from __future__ import annotations

import json
import logging
import os
import string
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import quote, urlencode, urlsplit

import requests
from django.conf import settings
from rest_framework.exceptions import ValidationError
from urllib3.util.retry import Retry

from aist.execution.observability import observe_provider_call
from aist.integrations.dast_config import (
    DastConfigError,
    DastIntegrationConfig,
    DastSecretParameterSchemaError,
    DastTargetSnapshot,
)
from aist.integrations.dast_endpoint_policy import (
    AddressResolver,
    DastEndpointPolicy,
    DastEndpointPolicyError,
)
from aist.integrations.dast_http_adapter import dast_gateway_adapter
from aist.integrations.dast_queue_contract import GATEWAY_API_PREFIX, validate_onboarding_href, validate_relative_href
from aist.integrations.dast_target_onboarding_contract import OnboardingMethod

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from aist.models import OrgIntegration

logger = logging.getLogger(__name__)

#: Run ids and item ids are minted by the engine from this alphabet. AIST composes read paths from
#: them, so anything else is refused here rather than percent-escaped into a request.
_PATH_SEGMENT_CHARACTERS = frozenset(string.ascii_letters + string.digits + "._:@+-")


class DastGatewayClientError(RuntimeError):

    """Redacted transport/contract failure safe for durable state and API responses."""

    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class DastGatewayErrorCode(StrEnum):
    TOKEN_MISSING = "TOKEN_MISSING"  # noqa: S105 - error code, not a credential
    TLS_VERIFY_REQUIRED = "TLS_VERIFY_REQUIRED"
    ENDPOINT_POLICY_REJECTED = "ENDPOINT_POLICY_REJECTED"
    GATEWAY_NOT_READY = "GATEWAY_NOT_READY"
    CATALOG_INVALID = "CATALOG_INVALID"
    CATALOG_SECRET_PARAMETERS = "CATALOG_SECRET_PARAMETERS"  # noqa: S105 - error code
    GATEWAY_UNREACHABLE = "GATEWAY_UNREACHABLE"
    TLS_HANDSHAKE_FAILED = "TLS_HANDSHAKE_FAILED"
    GATEWAY_REQUEST_FAILED = "GATEWAY_REQUEST_FAILED"
    REDIRECT_REJECTED = "REDIRECT_REJECTED"
    TOKEN_REJECTED = "TOKEN_REJECTED"  # noqa: S105 - error code, not a credential
    GATEWAY_HTTP_ERROR = "GATEWAY_HTTP_ERROR"
    RESPONSE_CONTENT_TYPE_INVALID = "RESPONSE_CONTENT_TYPE_INVALID"
    RESPONSE_SCHEMA_INVALID = "RESPONSE_SCHEMA_INVALID"
    RESPONSE_TOO_LARGE = "RESPONSE_TOO_LARGE"
    RESPONSE_SIZE_INVALID = "RESPONSE_SIZE_INVALID"
    RESPONSE_JSON_INVALID = "RESPONSE_JSON_INVALID"
    CONTRACT_UNSUPPORTED = "CONTRACT_UNSUPPORTED"
    CONFIG_INVALID = "CONFIG_INVALID"


def _client_error(code: DastGatewayErrorCode, *, retryable: bool = False) -> DastGatewayClientError:
    return DastGatewayClientError(str(code), retryable=retryable)


@dataclass(frozen=True, slots=True)
class DastGatewayPing:

    contract_version: str
    gateway_version: str
    status: str


@dataclass(frozen=True, slots=True)
class DastTargetCatalog:

    contract_version: str
    etag: str
    targets: tuple[DastTargetSnapshot, ...]
    not_modified: bool = False


@dataclass(frozen=True, slots=True)
class DastQueueDocument:

    """One queue read. ``not_modified`` means the caller's entity-tag still describes the answer."""

    payload: dict[str, Any]
    etag: str
    not_modified: bool = False


@dataclass(frozen=True, slots=True)
class DastQueueCommandResult:

    """What one operator command produced: an accepted receipt, or a refusal to show as-is."""

    accepted: bool
    payload: dict[str, Any]
    revision: str = ""


@dataclass(frozen=True, slots=True)
class GatewayResponsePolicy:
    allow_not_modified: bool = False
    capture_refusal: bool = False
    success_statuses: tuple[int, ...] = (200,)


DEFAULT_RESPONSE_POLICY = GatewayResponsePolicy()


class DastGatewayClient:

    """Client for the DAST gateway's v2 API, used by workers."""

    PING_PATH: ClassVar[str] = "/integrations/v2/ping"
    TARGETS_PATH: ClassVar[str] = "/integrations/v2/targets"
    RETEST_PREVIEW_PATH: ClassVar[str] = "/integrations/v2/retests/preview"
    TIMEOUT: ClassVar[tuple[float, float]] = (3.05, 10.0)
    MAX_RESPONSE_BYTES: ClassVar[int] = 2 * 1024 * 1024
    MAX_TARGETS: ClassVar[int] = 1000
    _PING_FIELDS: ClassVar[frozenset[str]] = frozenset({"contract_version", "gateway_version", "status"})
    _CATALOG_FIELDS: ClassVar[frozenset[str]] = frozenset({"contract_version", "etag", "targets"})

    def __init__(
        self,
        *,
        session: requests.Session,
        config: DastIntegrationConfig,
        token: str,
        verify: str | bool,
        trusted_vpn: bool,
        resolver: AddressResolver | None = None,
    ):
        if not token:
            raise _client_error(DastGatewayErrorCode.TOKEN_MISSING)
        if verify is False:
            raise _client_error(DastGatewayErrorCode.TLS_VERIFY_REQUIRED)
        self._session = session
        self._config = config
        self._token = token
        self._verify = verify
        try:
            self._endpoint_policy = DastEndpointPolicy(
                trusted_vpn=trusted_vpn,
                resolver=resolver,
                allowed_private_networks=settings.AIST_DAST_ALLOWED_PRIVATE_NETWORKS,
            )
            endpoint = self._endpoint_policy.validate(config.gateway_url)
        except DastEndpointPolicyError as exc:
            raise _client_error(DastGatewayErrorCode.ENDPOINT_POLICY_REJECTED) from exc
        self._session.trust_env = False
        retry = Retry(
            total=2,
            connect=2,
            read=2,
            status=2,
            allowed_methods=frozenset({"GET"}),
            status_forcelist=(429, 502, 503, 504),
            backoff_factor=0.2,
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = dast_gateway_adapter(endpoint, trusted_vpn=trusted_vpn, max_retries=retry)
        self._session.mount("http://", adapter)
        self._session.mount("https://", adapter)

    def ping(self) -> DastGatewayPing:
        started = time.monotonic()
        try:
            payload, _headers = self._get_json(self.PING_PATH)
            self._require_exact_fields(payload, self._PING_FIELDS)
            contract_version = self._contract_version(payload["contract_version"])
            gateway_version = self._required_string(payload["gateway_version"])
            status = self._required_string(payload["status"])
            if status != "ok":
                raise _client_error(DastGatewayErrorCode.GATEWAY_NOT_READY, retryable=True)
            result = DastGatewayPing(
                contract_version=contract_version,
                gateway_version=gateway_version,
                status=status,
            )
        except DastGatewayClientError as exc:
            observe_provider_call(
                operation="ping",
                duration_seconds=time.monotonic() - started,
                error_code=exc.code,
            )
            raise
        observe_provider_call(operation="ping", duration_seconds=time.monotonic() - started)
        return result

    def catalog(self, *, etag: str = "") -> DastTargetCatalog:
        started = time.monotonic()
        try:
            headers = {"If-None-Match": etag} if etag else None
            response = self._get_json(self.TARGETS_PATH, headers=headers, allow_not_modified=True)
            if response is None:
                result = DastTargetCatalog(contract_version="", etag=etag, targets=(), not_modified=True)
            else:
                payload, _response_headers = response
                self._require_exact_fields(payload, self._CATALOG_FIELDS)
                contract_version = self._contract_version(payload["contract_version"])
                # The catalog's own entity-tag is the one in the body: it is what gets stored and
                # replayed as If-None-Match. The transport header is deliberately not cross-checked
                # against it -- an entity-tag identifies the representation that was served, so an
                # intermediary that re-encodes the response is entitled to re-tag it, and a gzipping
                # proxy in front of the gateway would otherwise make every catalog look like a
                # gateway contradicting itself.
                response_etag = self._required_string(payload["etag"])
                raw_targets = payload["targets"]
                if not isinstance(raw_targets, list) or len(raw_targets) > self.MAX_TARGETS:
                    raise _client_error(DastGatewayErrorCode.CATALOG_INVALID)
                try:
                    targets = tuple(DastTargetSnapshot.from_snapshot(item) for item in raw_targets)
                except DastSecretParameterSchemaError as exc:
                    logger.warning("DAST catalog rejected because launch parameters contain credentials.")
                    raise _client_error(DastGatewayErrorCode.CATALOG_SECRET_PARAMETERS) from exc
                except DastConfigError as exc:
                    # The persisted code is deliberately fixed and carries no detail, so without this
                    # the reason is lost: one malformed target reads as "invalid catalog" with nothing
                    # for the operator to act on. The message names the offending field and limit and
                    # never carries a credential.
                    logger.warning("DAST catalog rejected as invalid: %s", exc)
                    raise _client_error(DastGatewayErrorCode.CATALOG_INVALID) from exc
                provider_ids = [target.provider_id for target in targets]
                if len(provider_ids) != len(set(provider_ids)):
                    raise _client_error(DastGatewayErrorCode.CATALOG_INVALID)
                result = DastTargetCatalog(
                    contract_version=contract_version,
                    etag=response_etag,
                    targets=targets,
                )
        except DastGatewayClientError as exc:
            observe_provider_call(
                operation="catalog",
                duration_seconds=time.monotonic() - started,
                error_code=exc.code,
            )
            raise
        observe_provider_call(operation="catalog", duration_seconds=time.monotonic() - started)
        return result

    def queue_descriptor(self, run_id: str, *, etag: str = "") -> DastQueueDocument:
        """The run's description of its own queue: vocabulary, enums, action catalog and cadence."""
        return self._queue_read(
            operation="queue_descriptor",
            path=f"{self._run_path(run_id)}/queue/descriptor",
            etag=etag,
        )

    def onboarding_read(self, task_id: str = "") -> dict[str, Any]:
        path = (f"onboarding/tasks/{self._path_segment(task_id)}" if task_id else "onboarding/descriptor")
        payload, _headers = self._get_json(f"{GATEWAY_API_PREFIX}{path}")
        return payload

    def onboarding_command(self, *, task_id: str, method: str, href: str, body: Mapping[str, Any],
                           attachment=None, attachment_content_type: str = "") -> dict[str, Any]:
        """Relay an action from a validated descriptor, restricted to its own conversation."""
        try:
            validate_onboarding_href(href, task_id=self._path_segment(task_id) if task_id else "")
            OnboardingMethod(method)
        except (ValidationError, ValueError) as error:
            raise _client_error(DastGatewayErrorCode.ENDPOINT_POLICY_REJECTED) from error
        if attachment is not None:
            query = urlencode({"command": json.dumps(body)})
            with attachment.open("rb") as source:
                payload, _headers = self._request_json(
                    method, f"{GATEWAY_API_PREFIX}{href}" + ("" if attachment_content_type else f"?{query}"), raw_body=source,
                    headers={"Content-Type": attachment_content_type or "application/octet-stream"}, policy=GatewayResponsePolicy(capture_refusal=True, success_statuses=(200, 202)),
                )
            return payload
        payload, _headers = self._request_json(
            method, f"{GATEWAY_API_PREFIX}{href}", json_body=dict(body), policy=GatewayResponsePolicy(capture_refusal=True, success_statuses=(200, 202)),
        )
        return payload

    def queue_page(
        self,
        run_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        status: str = "",
        include_planned: bool = False,
        etag: str = "",
    ) -> DastQueueDocument:
        """One page of the queue, with its revision in the entity-tag."""
        query = {"offset": str(max(offset, 0)), "limit": str(max(min(limit, 500), 1))}
        if status:
            query["status"] = status
        if include_planned:
            query["include_planned"] = "true"
        return self._queue_read(
            operation="queue_page",
            path=f"{self._run_path(run_id)}/queue?{urlencode(query)}",
            etag=etag,
        )

    def queue_continuation(self, run_id: str, continuation: Mapping[str, Any]) -> DastQueueDocument:
        """Follow the provider's read continuation within this run, keeping its parameters opaque."""
        try:
            href = validate_relative_href(continuation.get("href", ""))
            parameters = continuation.get("parameters", {})
            if (href != f"runs/{self._path_segment(run_id)}/queue"
                    or not isinstance(parameters, dict)
                    or any(not isinstance(key, str) or not isinstance(value, (str, int, bool))
                           for key, value in parameters.items())):
                raise _client_error(DastGatewayErrorCode.ENDPOINT_POLICY_REJECTED)
        except (ValidationError, AttributeError, TypeError) as error:
            raise _client_error(DastGatewayErrorCode.ENDPOINT_POLICY_REJECTED) from error
        return self._queue_read(
            operation="queue_page", path=f"{GATEWAY_API_PREFIX}{href}?{urlencode(parameters)}", etag="",
        )

    def queue_item(self, run_id: str, item_id: str) -> DastQueueDocument:
        """One item, which is also the only read that carries its own operator history."""
        return self._queue_read(
            operation="queue_item",
            path=f"{self._run_path(run_id)}/queue/{quote(self._path_segment(item_id), safe='')}",
            etag="",
        )

    def queue_command(
        self, *, run_id: str, method: str, href: str, body: Mapping[str, Any],
    ) -> DastQueueCommandResult:
        """
        Send one operator command to an address the gateway itself published.

        ``href`` is relative and already validated by the queue contract module; it is joined here
        onto the configured gateway URL and never taken from a browser. The composed URL is then
        checked against the run's own subtree, so the one place that builds the request is also the
        one that proves where it is going.
        """
        started = time.monotonic()
        path = f"{GATEWAY_API_PREFIX}{href}"
        expected_prefix = f"{GATEWAY_API_PREFIX}runs/{self._path_segment(run_id)}/"
        sent_path = urlsplit(requests.Request(method.upper(), f"{self._config.gateway_url}{path}")
                             .prepare().url).path
        if not sent_path.startswith(expected_prefix) or "/.." in sent_path or "/." in sent_path:
            raise _client_error(DastGatewayErrorCode.ENDPOINT_POLICY_REJECTED)
        try:
            answer = self._request_json(
                method.upper(), path, json_body=dict(body), policy=GatewayResponsePolicy(capture_refusal=True),
            )
        except DastGatewayClientError as exc:
            observe_provider_call(
                operation="queue_command", duration_seconds=time.monotonic() - started, error_code=exc.code,
            )
            raise
        observe_provider_call(operation="queue_command", duration_seconds=time.monotonic() - started)
        payload, headers = answer
        return self._answered(payload, revision=(headers.get("ETag") or "").strip('"'))

    def retest_preview(
        self, *, target_id: str, parameters: Mapping[str, Any], retest: Mapping[str, Any],
    ) -> DastQueueCommandResult:
        """What DAST would do with each finding of a re-test request, launching nothing."""
        payload, _headers = self._request_json(
            "POST", self.RETEST_PREVIEW_PATH, policy=GatewayResponsePolicy(capture_refusal=True),
            json_body={"target_id": target_id, "parameters": dict(parameters), "retest": dict(retest)},
        )
        return self._answered(payload)

    @staticmethod
    def _answered(payload: Mapping[str, Any], *, revision: str = "") -> DastQueueCommandResult:
        """The gateway answers a refusal with a typed `code`; no other answer carries one."""
        refused = isinstance(payload.get("code"), str) and bool(payload["code"])
        return DastQueueCommandResult(accepted=not refused, payload=payload, revision=revision)

    def _queue_read(self, *, operation: str, path: str, etag: str) -> DastQueueDocument:
        started = time.monotonic()
        headers = {"If-None-Match": f'"{etag}"'} if etag else None
        try:
            answer = self._get_json(path, headers=headers, allow_not_modified=True)
        except DastGatewayClientError as exc:
            observe_provider_call(
                operation=operation, duration_seconds=time.monotonic() - started, error_code=exc.code,
            )
            raise
        observe_provider_call(operation=operation, duration_seconds=time.monotonic() - started)
        if answer is None:
            return DastQueueDocument(payload={}, etag=etag, not_modified=True)
        payload, headers = answer
        return DastQueueDocument(payload=payload, etag=(headers.get("ETag") or "").strip('"'))

    def _run_path(self, run_id: str) -> str:
        return f"{GATEWAY_API_PREFIX}runs/{quote(self._path_segment(run_id), safe='')}"

    @staticmethod
    def _path_segment(value: str) -> str:
        """A path segment AIST composes itself, so it is bounded to the shape the gateway mints."""
        segment = (value or "").strip()
        # `.` and `..` are spelled from the admitted alphabet but address a parent, so they are
        # refused as whole segments rather than escaped into a path AIST did not mean to read.
        if (
            not segment
            or len(segment) > 255
            or segment in {".", ".."}
            or not all(character in _PATH_SEGMENT_CHARACTERS for character in segment)
        ):
            raise _client_error(DastGatewayErrorCode.CONFIG_INVALID)
        return segment

    def _get_json(
        self,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        allow_not_modified: bool = False,
    ) -> tuple[dict[str, Any], Mapping[str, str]] | None:
        return self._request_json("GET", path, headers=headers,
                                  policy=GatewayResponsePolicy(allow_not_modified=allow_not_modified))

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        raw_body: Any = None,
        policy: GatewayResponsePolicy = DEFAULT_RESPONSE_POLICY,
    ) -> tuple[dict[str, Any], Mapping[str, str]] | None:
        """
        One transport for every gateway call: same TLS, redirect, size and content-type rules.

        ``capture_refusal`` returns a typed 4xx body instead of raising, because a queue command's
        refusal is an answer an operator has to read -- which field was wrong, what is allowed --
        and not a transport failure.
        """
        request_headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            **({"Content-Type": "application/json"} if json_body is not None else {}),
            **(headers or {}),
        }
        url = f"{self._config.gateway_url}{path}"
        arguments = {
            "headers": request_headers,
            "timeout": self.TIMEOUT,
            "verify": self._verify,
            "allow_redirects": False,
            "stream": True,
        }
        try:
            if method == "GET":
                response = self._session.get(url, **arguments)
            else:
                body = {"data": raw_body} if raw_body is not None else {"json": json_body}
                response = self._session.request(method, url, **body, **arguments)
        except requests.exceptions.SSLError as exc:
            # SSLError subclasses ConnectionError, so it has to be caught first or a certificate
            # problem reports as "unreachable" and sends the operator looking at the network.
            raise _client_error(DastGatewayErrorCode.TLS_HANDSHAKE_FAILED) from exc
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise _client_error(DastGatewayErrorCode.GATEWAY_UNREACHABLE, retryable=True) from exc
        except requests.RequestException as exc:
            raise _client_error(DastGatewayErrorCode.GATEWAY_REQUEST_FAILED) from exc

        try:
            if self._accept_response(response, policy):
                return self._decode_object(response), response.headers
            return None
        finally:
            response.close()

    def _accept_response(self, response, policy: GatewayResponsePolicy) -> bool:
        if policy.allow_not_modified and response.status_code == 304:
            return False
        try:
            self._endpoint_policy.reject_redirect(response.status_code)
        except DastEndpointPolicyError as error:
            raise _client_error(DastGatewayErrorCode.REDIRECT_REJECTED) from error
        if response.status_code in {401, 403} and not policy.capture_refusal:
            raise _client_error(DastGatewayErrorCode.TOKEN_REJECTED)
        refusal = policy.capture_refusal and 400 <= response.status_code < 500 and response.status_code != 429
        if response.status_code not in policy.success_statuses and not refusal:
            raise _client_error(DastGatewayErrorCode.GATEWAY_HTTP_ERROR,
                                retryable=response.status_code in {429, 502, 503, 504})
        return True

    def _decode_object(self, response) -> dict[str, Any]:
        content_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            raise _client_error(DastGatewayErrorCode.RESPONSE_CONTENT_TYPE_INVALID)
        payload = self._read_bounded_json(response)
        if not isinstance(payload, dict):
            raise _client_error(DastGatewayErrorCode.RESPONSE_SCHEMA_INVALID)
        return payload

    def _read_bounded_json(self, response) -> Any:
        content_length = response.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > self.MAX_RESPONSE_BYTES:
                    raise _client_error(DastGatewayErrorCode.RESPONSE_TOO_LARGE)
            except ValueError as exc:
                raise _client_error(DastGatewayErrorCode.RESPONSE_SIZE_INVALID) from exc
        body = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            body.extend(chunk)
            if len(body) > self.MAX_RESPONSE_BYTES:
                raise _client_error(DastGatewayErrorCode.RESPONSE_TOO_LARGE)
        try:
            return json.loads(body)
        except (ValueError, RecursionError) as exc:
            # ValueError covers a decode failure, malformed JSON, and an over-long integer literal.
            # RecursionError covers a body nested deeply enough to exhaust the parser while staying
            # far inside the size cap -- no byte or count limit bounds nesting depth, and an escaping
            # error here would be recorded as an opaque internal failure rather than a bad response.
            raise _client_error(DastGatewayErrorCode.RESPONSE_JSON_INVALID) from exc

    def _contract_version(self, value: Any) -> str:
        contract_version = self._required_string(value)
        try:
            major = int(contract_version.split(".", maxsplit=1)[0])
        except ValueError as exc:
            raise _client_error(DastGatewayErrorCode.CONTRACT_UNSUPPORTED) from exc
        if major != self._config.contract_major:
            raise _client_error(DastGatewayErrorCode.CONTRACT_UNSUPPORTED)
        return contract_version

    @staticmethod
    def _required_string(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise _client_error(DastGatewayErrorCode.RESPONSE_SCHEMA_INVALID)
        return value.strip()

    @staticmethod
    def _require_exact_fields(payload: Mapping[str, Any], expected: frozenset[str]) -> None:
        if set(payload) != expected:
            raise _client_error(DastGatewayErrorCode.RESPONSE_SCHEMA_INVALID)


@contextmanager
def scoped_dast_gateway_client(
    integration: OrgIntegration,
    *,
    execution_id: str,
    resolver: AddressResolver | None = None,
) -> Generator[DastGatewayClient]:
    """Own one integration-scoped VPN/session/CA lifetime for ping and catalog calls."""
    try:
        config = integration.get_dast_config()
    except DastConfigError as exc:
        raise _client_error(DastGatewayErrorCode.CONFIG_INVALID) from exc
    token = integration.secret or ""
    trusted_vpn = bool(integration.vpn_integration and integration.vpn_integration.is_active)
    with ExitStack() as stack:
        verify: str | bool = True
        if config.ca_bundle:
            ca_file = stack.enter_context(tempfile.NamedTemporaryFile(mode="w", encoding="utf-8"))
            os.fchmod(ca_file.fileno(), 0o600)
            ca_file.write(config.ca_bundle)
            ca_file.flush()
            verify = ca_file.name
        session = stack.enter_context(integration.scoped_session(execution_id=execution_id))
        yield DastGatewayClient(
            session=session,
            config=config,
            token=token,
            verify=verify,
            trusted_vpn=trusted_vpn,
            resolver=resolver,
        )
