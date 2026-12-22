"""
Outbound HTTP from AIST to a tenant-configured system: one session factory and one address policy.

Every request an integration makes goes to the single origin it was configured with. A direct
connection resolves that origin, refuses it when any answer is the platform itself (loopback,
link-local cloud metadata, the platform's container networks, the Docker host bridge, multicast,
reserved), and connects to the checked addresses in order. A connection through the organization's VPN
proxy refuses what this process can already see is the platform and leaves the rest to the
tunnel. Redirects are followed only within the origin, and the environment's proxy settings are
never used.
"""

from __future__ import annotations

import importlib
import ipaddress
import logging
import threading
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import ConnectTimeoutError

from aist.utils.pipeline_imports import _import_sast_pipeline_package

logger = logging.getLogger(__name__)

_import_sast_pipeline_package()
_address_policy = importlib.import_module("pipeline.address_policy")
AddressPolicyError = _address_policy.AddressPolicyError
Origin = _address_policy.Origin
PlatformAddressPolicy = _address_policy.PlatformAddressPolicy

# The Docker host bridge: host services every container reaches.
_DOCKER_HOST_BRIDGE = ipaddress.ip_network("172.17.0.0/16")
_PROC_ROUTE = Path("/proc/net/route")
_PROC_IPV6_ROUTE = Path("/proc/net/ipv6_route")


# One message for every refused destination, so a refusal does not reveal which rule matched.
DESTINATION_NOT_PERMITTED = "This address cannot be used for an integration."


class OutboundErrorCode(StrEnum):

    """Why an outbound request to a tenant-configured system was refused."""

    ENDPOINT_POLICY_REJECTED = "ENDPOINT_POLICY_REJECTED"
    ORIGIN_REJECTED = "ORIGIN_REJECTED"


class OutboundError(requests.exceptions.InvalidURL):

    """A request AIST refused to send; ``code`` says why, the message never says which address rule matched."""

    def __init__(self, code: OutboundErrorCode):
        self.code = code
        super().__init__(DESTINATION_NOT_PERMITTED if code is OutboundErrorCode.ENDPOINT_POLICY_REJECTED else str(code))


def _ipv4_on_link_network(fields: list[str]) -> ipaddress.IPv4Network | None:
    if len(fields) < 8 or fields[0] == "lo" or int(fields[2], 16) != 0:
        return None
    destination = ipaddress.IPv4Address(int(fields[1], 16).to_bytes(4, "little"))
    mask = ipaddress.IPv4Address(int(fields[7], 16).to_bytes(4, "little"))
    return ipaddress.IPv4Network(f"{destination}/{mask}", strict=False) if int(destination) else None


def _ipv6_on_link_network(fields: list[str]) -> ipaddress.IPv6Network | None:
    if len(fields) < 10 or fields[9] == "lo" or int(fields[4], 16) != 0:
        return None
    network = ipaddress.IPv6Network((int(fields[0], 16), int(fields[1], 16)), strict=False)
    return network if network.prefixlen and not network.is_link_local and not network.is_multicast else None


# Kernel route tables: (path, header lines, parser of one row's fields).
_ROUTE_TABLES = ((_PROC_ROUTE, 1, _ipv4_on_link_network), (_PROC_IPV6_ROUTE, 0, _ipv6_on_link_network))


def _on_link_networks() -> tuple[list[ipaddress.IPv4Network | ipaddress.IPv6Network], bool]:
    """The container's on-link networks, and whether every route table was read in full."""
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    complete = True
    for path, header_lines, parse in _ROUTE_TABLES:
        try:
            lines = path.read_text(encoding="ascii").splitlines()[header_lines:]
        except OSError:
            logger.warning("outbound: %s is not readable; the platform networks it lists are not refused", path)
            complete = False
            continue
        for line in lines:
            try:
                network = parse(line.split())
            except ValueError:
                logger.warning("outbound: skipped an unreadable route in %s", path)
                complete = False
                continue
            if network is not None:
                networks.append(network)
    return networks, complete


# The platform networks of a complete reading, kept for the life of the process.
_COMPLETE_PLATFORM_NETWORKS: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]] = []


def platform_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """
    The platform's own container networks (this container's on-link routes) and the Docker host bridge.

    Kept for the process once every route table was read; a partial reading is used for this call only.
    """
    if _COMPLETE_PLATFORM_NETWORKS:
        return _COMPLETE_PLATFORM_NETWORKS[0]
    found, complete = _on_link_networks()
    networks = tuple(dict.fromkeys([_DOCKER_HOST_BRIDGE, *found]))
    if complete:
        _COMPLETE_PLATFORM_NETWORKS.append(networks)
    return networks


def address_policy() -> PlatformAddressPolicy:
    return PlatformAddressPolicy(platform_networks=platform_networks())


def destination_origin(url: str) -> Origin:
    """The origin ``url`` names; raises OutboundError when it is not an absolute http(s) URL without credentials."""
    try:
        return Origin.of(url)
    except AddressPolicyError as exc:
        raise OutboundError(OutboundErrorCode.ENDPOINT_POLICY_REJECTED) from exc


def check_destination(url: str) -> None:
    """
    Refuse, when saving a configuration, an address this process can already see is the platform.

    A name that does not resolve here (one only the organization's VPN can resolve) is accepted;
    every connection checks again.
    """
    origin = destination_origin(url)
    try:
        address_policy().deny_locally_visible(origin)
    except AddressPolicyError as exc:
        raise OutboundError(OutboundErrorCode.ENDPOINT_POLICY_REJECTED) from exc


# The addresses a request to the origin may connect to directly, in order; empty means "through the proxy".
OriginRoute = Callable[[], tuple[str, ...]]


def _never_connected(exc: requests.exceptions.ConnectionError) -> bool:
    """Whether ``exc`` failed before any byte of the request was sent, so another address may receive it."""
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    return isinstance(exc, requests.exceptions.ConnectTimeout) or isinstance(reason, ConnectTimeoutError)


class PinnedOriginAdapter(HTTPAdapter):

    """
    Send only to ``origin``; connect to the addresses ``route`` approves, in order, checking TLS against its name.

    When ``route`` approves none the request goes through the session's proxy unchanged. Raises
    OutboundError for a request to another origin or a direct request that would use a proxy.
    """

    def __init__(self, origin: Origin, route: OriginRoute, **kwargs):
        self._origin = origin
        self._route = route
        self._pinned = threading.local()
        super().__init__(**kwargs)

    def _require_origin(self, url: str) -> None:
        try:
            if Origin.of(url) == self._origin:
                return
        except AddressPolicyError:
            pass
        raise OutboundError(OutboundErrorCode.ORIGIN_REJECTED)

    def send(self, request, **kwargs):
        self._require_origin(request.url)
        self._pinned.addresses = None
        self._pinned.index = 0
        while True:
            try:
                return super().send(request, **kwargs)
            except requests.exceptions.ConnectionError as exc:
                addresses = self._pinned.addresses
                if not addresses or self._pinned.index + 1 >= len(addresses) or not _never_connected(exc):
                    raise
                self._pinned.index += 1

    def _pinned_address(self) -> str | None:
        addresses = getattr(self._pinned, "addresses", None)
        return addresses[self._pinned.index] if addresses else None

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        if getattr(self._pinned, "addresses", None) is None:
            self._pinned.addresses = self._route()
            self._pinned.index = 0
        address = self._pinned_address()
        if address is None:
            return super().get_connection_with_tls_context(request, verify, proxies=proxies, cert=cert)
        if proxies and any(proxies.values()):
            raise OutboundError(OutboundErrorCode.ORIGIN_REJECTED)
        host_params, pool_kwargs = self.build_connection_pool_key_attributes(request, verify, cert)
        host_params["host"] = address
        pool_kwargs["assert_hostname"] = self._origin.hostname
        pool_kwargs["server_hostname"] = self._origin.hostname
        return self.poolmanager.connection_from_host(**host_params, pool_kwargs=pool_kwargs)

    def add_headers(self, request, **kwargs):
        super().add_headers(request, **kwargs)
        if self._pinned_address() is not None:
            request.headers["Host"] = origin_host_header(self._origin)


def origin_host_header(origin: Origin) -> str:
    """The ``Host`` header naming ``origin``: bracketed for an IPv6 literal, without the scheme's default port."""
    host = f"[{origin.hostname}]" if ":" in origin.hostname else origin.hostname
    default_port = _address_policy.DEFAULT_PORTS[origin.scheme]
    return host if origin.port == default_port else f"{host}:{origin.port}"


def _platform_route(origin: Origin, policy: PlatformAddressPolicy, *, proxied: bool) -> OriginRoute:
    def route() -> tuple[str, ...]:
        try:
            if proxied:
                policy.deny_locally_visible(origin)
                return ()
            return policy.resolve(origin)
        except AddressPolicyError as exc:
            raise OutboundError(OutboundErrorCode.ENDPOINT_POLICY_REJECTED) from exc

    return route


def guard_session(session: requests.Session, url: str, *, proxy_url: str | None = None) -> requests.Session:
    """
    Make ``session`` send only to the origin of ``url``, directly or through ``proxy_url``.

    For a client library that builds its own session. Raises OutboundError when ``url`` is not an
    absolute http(s) URL; each request raises it when its destination leaves that origin or is the
    platform itself.
    """
    origin = destination_origin(url)
    session.trust_env = False
    session.proxies.clear()
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    adapter = PinnedOriginAdapter(origin, _platform_route(origin, address_policy(), proxied=bool(proxy_url)))
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def outbound_session(url: str, *, proxy_url: str | None = None) -> requests.Session:
    """A new session that sends only to the origin of ``url``; see :func:`guard_session`."""
    return guard_session(requests.Session(), url, proxy_url=proxy_url)
