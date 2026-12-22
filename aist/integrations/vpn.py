"""The .ovpn configuration of a VPN integration: reading its directives, splitting out its inline key blocks, and probing its server."""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from aist.models import TlsKeyType

if TYPE_CHECKING:

    from aist.models import OrgIntegration

logger = logging.getLogger(__name__)

# What keeps a tenant profile from running code is the sidecar runtime, not this module: OpenVPN runs
# as an unprivileged user holding only network capabilities, so a file a directive makes it write is
# never one root runs; --script-security 1 means it never calls a profile's script hook (it exits,
# fails TLS, or skips it); --iproute /sbin/ip wins over the profile's; the image holds no plugins;
# OpenVPN's own sockets cannot reach the platform network and only the proxy port accepts connections
# from it, so a management listener is unreachable. These are the directives that runtime cannot
# honour; they are removed before the sidecar starts so an ordinary exported profile keeps working.
_UNSUPPORTED_DIRECTIVES = frozenset({
    "up", "down", "route-up", "route-pre-down", "ipchange", "tls-verify", "learn-address",
    "client-connect", "client-disconnect", "auth-user-pass-verify", "tls-crypt-v2-verify",
    "script-security", "plugin", "iproute", "config", "user", "group",
})
_MANAGEMENT_DIRECTIVE = re.compile(r"management(-|$)")
_COMMENT_MARKS = ("#", ";")
_INLINE_TAG = re.compile(r"^</?[A-Za-z0-9-]+>")


def _tokens(line: str) -> list[str]:
    """Split a profile line as OpenVPN does: quotes and backslash escapes are removed from every token."""
    try:
        return shlex.split(line, comments=False, posix=True)
    except ValueError:
        return [re.sub(r"[\"'\\]", "", token) for token in line.split()]


@dataclass(frozen=True, slots=True)
class OvpnDirective:
    name: str
    args: tuple[str, ...]
    line: int


@dataclass(frozen=True, slots=True)
class OvpnProfile:

    """
    An .ovpn profile's lines and the directive each one names, as OpenVPN reads it.

    Lines are split on newlines only. A directive name loses quotes, backslash escapes and a
    leading ``--``, and ``setenv opt <directive>`` names the wrapped directive. Inline-block
    tags are skipped; block content is not tracked, so no tag arrangement hides a line.
    """

    lines: tuple[str, ...]
    directives: tuple[OvpnDirective, ...]

    @classmethod
    def parse(cls, text: str) -> OvpnProfile:
        lines = tuple(text.split("\n"))
        directives: list[OvpnDirective] = []
        for number, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line or line.startswith(_COMMENT_MARKS) or _INLINE_TAG.match(line):
                continue
            tokens = _tokens(line)
            if tokens[:2] == ["setenv", "opt"]:
                tokens = tokens[2:]
            if tokens:
                name, *args = tokens
                directives.append(OvpnDirective(name=name.removeprefix("--").lower(), args=tuple(args), line=number))
        return cls(lines=lines, directives=tuple(directives))

    def first(self, name: str) -> OvpnDirective | None:
        return next((directive for directive in self.directives if directive.name == name), None)

    def runtime_text(self) -> str:
        """The profile without the directives the sidecar runtime cannot honour."""
        dropped = {directive.line for directive in self.directives if _is_unsupported(directive.name)}
        return "\n".join(line for number, line in enumerate(self.lines, start=1) if number not in dropped)

    @property
    def remote_host(self) -> str | None:
        """The host of the first ``remote <host> [port] [proto]`` directive."""
        remote = self.first("remote")
        return remote.args[0] if remote is not None and remote.args else None

    @property
    def key_direction(self) -> Literal["0", "1"]:
        """The ``key-direction`` value; "1", the client convention, when absent or invalid."""
        directive = self.first("key-direction")
        return "0" if directive is not None and directive.args == ("0",) else "1"


def _is_unsupported(name: str) -> bool:
    return name in _UNSUPPORTED_DIRECTIVES or bool(_MANAGEMENT_DIRECTIVE.match(name))


# Maps OpenVPN XML-like tag names to VPNSecret model field names.
_OVPN_TAG_TO_FIELD: dict[str, str] = {
    "ca": "ca_cert",
    "cert": "client_cert",
    "key": "client_key",
    **{key_type.value: "tls_auth_key" for key_type in TlsKeyType},
}

# The VPN secret fields the sidecar writes into the profile as inline key blocks.
KEY_BLOCK_FIELDS = frozenset(_OVPN_TAG_TO_FIELD.values())


def split_ovpn_pem_blocks(ovpn_content: str) -> tuple[str, dict[str, str]]:
    """
    Extract inline PEM/key blocks from an .ovpn file.

    Returns ``(cleaned_config, extracted)`` where:
    - ``cleaned_config`` — original content with the extracted blocks removed
      (only connection directives remain; safe to log)
    - ``extracted`` — dict mapping model field names to the block content,
      e.g. ``{"ca_cert": "...", "client_key": "..."}``

    Also sets ``extracted["tls_key_type"]`` to "tls-crypt", "tls-crypt-v2", or "tls-auth"
    so the entrypoint can reconstruct the correct block tag.  The distinction
    matters: ``tls-crypt`` and ``tls-auth`` are different OpenVPN protocols and
    the server will silently drop packets if the wrong one is used.

    When multiple tags map to the same field (tls-auth / tls-crypt / tls-crypt-v2)
    the last matched value wins, but in practice a valid .ovpn has only one of them.
    """
    extracted: dict[str, str] = {}
    cleaned = ovpn_content
    for tag, field in _OVPN_TAG_TO_FIELD.items():
        pattern = re.compile(
            rf"<{re.escape(tag)}>(.*?)</{re.escape(tag)}>",
            re.DOTALL | re.IGNORECASE,
        )
        match = pattern.search(cleaned)
        if match:
            extracted[field] = match.group(1).strip()
            if field == "tls_auth_key":
                # Record which tag was used so the sidecar entrypoint can
                # reconstruct <tls-auth> vs <tls-crypt> vs <tls-crypt-v2> correctly.
                extracted["tls_key_type"] = tag
                if tag != TlsKeyType.TLS_AUTH:
                    # tls-crypt and tls-crypt-v2 do not use key-direction; remove it
                    # so the entrypoint does not need to strip it from the base config.
                    cleaned = re.sub(r"\nkey-direction\s+\d+", "", cleaned)
            cleaned = pattern.sub("", cleaned)
    # Collapse runs of blank lines left after block removal
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, extracted


def probe_vpn(integration: OrgIntegration) -> tuple[bool, str]:
    """
    Validate a VPN integration by pinging the VPN server endpoint.

    Uses config.ping_target if set; otherwise parses the 'remote' directive from
    the .ovpn content.  Does NOT establish a VPN tunnel — this is a lightweight
    reachability check only.
    """
    vpn_secret = getattr(integration, "vpn_secret", None)
    if not vpn_secret or not vpn_secret.ovpn_content:
        return False, "No VPN configuration stored. Upload an .ovpn file first."

    config = integration.config or {}
    ping_target = config.get("ping_target") or OvpnProfile.parse(vpn_secret.ovpn_content).remote_host
    if not ping_target:
        return False, (
            "Cannot determine server address. "
            "Set config.ping_target or add a 'remote <host>' directive in the .ovpn content."
        )

    try:
        ping_bin = shutil.which("ping")
        if ping_bin is None:
            return False, "Ping binary is not available on the server."
        result = subprocess.run(
            [ping_bin, "-c", "1", "-W", "5", ping_target],
            capture_output=True,
            timeout=10,
            check=False,
        )
        is_reachable = result.returncode == 0
        detail = (
            f"{ping_target} is reachable."
            if is_reachable
            else f"{ping_target} unreachable (ping returned {result.returncode})."
        )
    except subprocess.TimeoutExpired:
        return False, f"Ping to {ping_target} timed out."
    except Exception as exc:
        logger.exception("VPN reachability check failed for %s", ping_target)
        return False, f"Reachability check failed ({type(exc).__name__}) — see server logs."
    else:
        return is_reachable, detail
