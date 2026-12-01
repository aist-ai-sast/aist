"""The .ovpn configuration of a VPN integration: splitting out its inline key blocks, and probing its server."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aist.models import OrgIntegration

logger = logging.getLogger(__name__)

# Maps OpenVPN XML-like tag names to VPNSecret model field names.
_OVPN_TAG_TO_FIELD: dict[str, str] = {
    "ca": "ca_cert",
    "cert": "client_cert",
    "key": "client_key",
    "tls-auth": "tls_auth_key",
    "tls-crypt": "tls_auth_key",  # tls-crypt uses same storage field
    "tls-crypt-v2": "tls_auth_key",  # OpenVPN 2.5+ per-client wrapped keys
}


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
                if tag != "tls-auth":
                    # tls-crypt and tls-crypt-v2 do not use key-direction; remove it
                    # so the entrypoint does not need to strip it from the base config.
                    cleaned = re.sub(r"\nkey-direction\s+\d+", "", cleaned)
            cleaned = pattern.sub("", cleaned)
    # Collapse runs of blank lines left after block removal
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, extracted


def _parse_remote_from_ovpn(ovpn_content: str) -> str | None:
    """Return the hostname from the first 'remote <host> [port] [proto]' line."""
    for line in ovpn_content.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0] == "remote":
            return parts[1]
    return None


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
    ping_target = config.get("ping_target") or _parse_remote_from_ovpn(vpn_secret.ovpn_content)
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
