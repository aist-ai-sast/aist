"""
Tests for VPN integration: OVPN PEM-block parser, serializer validation,
_assemble_env base64 encoding, key-direction extraction, orphan cleanup,
and vpn_sidecar_context security properties.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from subprocess import CalledProcessError
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.urls import reverse
from dojo.models import Product_Type

from aist.integrations import egress
from aist.integrations.vpn import OvpnProfile, split_ovpn_pem_blocks
from aist.models import (
    AISTPipeline,
    AISTStatus,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    OrgIntegrationVPNSecret,
    PipelineExecutionType,
)
from aist.tasks.integrations import fetch_gerrit_project_info
from aist.test.test_api import AISTApiBase
from aist.utils.vpn import (
    _assemble_env,
    _wait_for_sidecar_ready,
    cleanup_orphaned_vpn_containers,
    vpn_sidecar_container_name,
    vpn_sidecar_context,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_FAKE_CA = "-----BEGIN CERTIFICATE-----\nFAKECA\n-----END CERTIFICATE-----"
_FAKE_CERT = "-----BEGIN CERTIFICATE-----\nFAKECERT\n-----END CERTIFICATE-----"
_FAKE_KEY = "-----BEGIN PRIVATE KEY-----\nFAKEKEY\n-----END PRIVATE KEY-----"
_FAKE_TLS_AUTH = "-----BEGIN OpenVPN Static key V1-----\nFAKETLS\n-----END OpenVPN Static key V1-----"
_VPN_TEST_VALUE = "hunter2"
_GITLAB_TEST_VALUE = "glpat-test"
_JIRA_TEST_VALUE = "jira-token"

_BASE_OVPN = "client\ndev tun\nproto udp\nremote vpn.example.com 1194\ncipher AES-256-GCM\n"

_FULL_OVPN_WITH_CERTS = (
    _BASE_OVPN + f"<ca>\n{_FAKE_CA}\n</ca>\n" + f"<cert>\n{_FAKE_CERT}\n</cert>\n" + f"<key>\n{_FAKE_KEY}\n</key>\n"
)


# ---------------------------------------------------------------------------
# Unit tests: split_ovpn_pem_blocks
# ---------------------------------------------------------------------------


class SplitOvpnPemBlocksTests(AISTApiBase):
    def test_extracts_ca_cert_block(self):
        cleaned, extracted = split_ovpn_pem_blocks(f"client\nremote host\n<ca>\n{_FAKE_CA}\n</ca>\n")
        self.assertEqual(extracted["ca_cert"], _FAKE_CA)
        self.assertNotIn("<ca>", cleaned)
        self.assertNotIn("FAKECA", cleaned)

    def test_extracts_client_cert_and_key(self):
        ovpn = f"client\n<cert>\n{_FAKE_CERT}\n</cert>\n<key>\n{_FAKE_KEY}\n</key>\n"
        cleaned, extracted = split_ovpn_pem_blocks(ovpn)
        self.assertEqual(extracted["client_cert"], _FAKE_CERT)
        self.assertEqual(extracted["client_key"], _FAKE_KEY)
        self.assertNotIn("<cert>", cleaned)
        self.assertNotIn("<key>", cleaned)

    def test_extracts_tls_auth_block(self):
        ovpn = f"client\n<tls-auth>\n{_FAKE_TLS_AUTH}\n</tls-auth>\n"
        cleaned, extracted = split_ovpn_pem_blocks(ovpn)
        self.assertEqual(extracted["tls_auth_key"], _FAKE_TLS_AUTH)
        self.assertNotIn("<tls-auth>", cleaned)

    def test_tls_crypt_maps_to_tls_auth_key_field(self):
        ovpn = f"client\n<tls-crypt>\n{_FAKE_TLS_AUTH}\n</tls-crypt>\n"
        cleaned, extracted = split_ovpn_pem_blocks(ovpn)
        self.assertIn("tls_auth_key", extracted)
        self.assertNotIn("<tls-crypt>", cleaned)

    def test_tls_crypt_v2_extracted(self):
        """tls-crypt-v2 (OpenVPN 2.5+) must be extracted and recorded correctly."""
        ovpn = f"client\n<tls-crypt-v2>\n{_FAKE_TLS_AUTH}\n</tls-crypt-v2>\n"
        cleaned, extracted = split_ovpn_pem_blocks(ovpn)
        self.assertIn("tls_auth_key", extracted)
        self.assertEqual(extracted.get("tls_key_type"), "tls-crypt-v2")
        self.assertNotIn("<tls-crypt-v2>", cleaned)

    def test_tls_crypt_v2_key_direction_removed_from_config(self):
        """tls-crypt-v2 does not use key-direction; it must be removed from the cleaned config."""
        ovpn = f"client\nkey-direction 1\n<tls-crypt-v2>\n{_FAKE_TLS_AUTH}\n</tls-crypt-v2>\n"
        cleaned, _ = split_ovpn_pem_blocks(ovpn)
        self.assertNotIn("key-direction", cleaned)

    def test_key_direction_preserved_in_extracted_when_tls_auth(self):
        """tls-auth keeps key-direction in the cleaned config for later extraction."""
        ovpn = f"client\nkey-direction 0\n<tls-auth>\n{_FAKE_TLS_AUTH}\n</tls-auth>\n"
        cleaned, _ = split_ovpn_pem_blocks(ovpn)
        self.assertIn("key-direction 0", cleaned)

    def test_config_directives_preserved(self):
        ovpn = f"client\nremote vpn.example.com 1194\n<ca>\n{_FAKE_CA}\n</ca>\n"
        cleaned, _ = split_ovpn_pem_blocks(ovpn)
        self.assertIn("remote vpn.example.com 1194", cleaned)
        self.assertIn("client", cleaned)

    def test_no_blocks_returns_original(self):
        cleaned, extracted = split_ovpn_pem_blocks(_BASE_OVPN)
        self.assertEqual(extracted, {})
        self.assertIn("remote vpn.example.com 1194", cleaned)

    def test_full_ovpn_all_blocks_extracted(self):
        cleaned, extracted = split_ovpn_pem_blocks(_FULL_OVPN_WITH_CERTS)
        self.assertIn("ca_cert", extracted)
        self.assertIn("client_cert", extracted)
        self.assertIn("client_key", extracted)
        for tag in ("<ca>", "<cert>", "<key>"):
            self.assertNotIn(tag, cleaned)
        self.assertIn("remote vpn.example.com 1194", cleaned)

    def test_excessive_blank_lines_collapsed(self):
        ovpn = f"client\n\n\n\n<ca>\n{_FAKE_CA}\n</ca>\n\n\n"
        cleaned, _ = split_ovpn_pem_blocks(ovpn)
        self.assertNotIn("\n\n\n", cleaned)


# ---------------------------------------------------------------------------
# Unit tests: OvpnProfile
# ---------------------------------------------------------------------------

# What an OpenVPN Access Server or a VPN provider typically exports for a Linux client.
_PROVIDER_EXPORT_OVPN = (
    "client\n"
    "dev tun\n"
    "remote vpn.example.com 1194 udp\n"
    "# DNS from the server push on Linux\n"
    "script-security 2\n"
    "up /etc/openvpn/update-resolv-conf\n"
    "down /etc/openvpn/update-resolv-conf\n"
    "key-direction 1\n"
    f"<ca>\n{_FAKE_CA}\n</ca>\n"
    f"<tls-auth>\n{_FAKE_TLS_AUTH}\n</tls-auth>\n"
)


class OvpnProfileTests(AISTApiBase):
    def test_key_direction_is_read_from_the_profile(self):
        self.assertEqual(OvpnProfile.parse("client\nkey-direction 0\nremote vpn.example.com 1194\n").key_direction, "0")
        self.assertEqual(OvpnProfile.parse("client\nkey-direction 1\n").key_direction, "1")

    def test_key_direction_defaults_to_the_client_convention(self):
        self.assertEqual(OvpnProfile.parse("client\nremote vpn.example.com 1194\n").key_direction, "1")
        self.assertEqual(OvpnProfile.parse("client\nkey-direction 5\n").key_direction, "1")
        self.assertEqual(OvpnProfile.parse("").key_direction, "1")

    def test_remote_host_is_the_first_remote_including_one_inside_a_connection_block(self):
        self.assertEqual(OvpnProfile.parse(_BASE_OVPN).remote_host, "vpn.example.com")
        profile = OvpnProfile.parse("client\n<connection>\nremote primary.example.com 443 tcp\n</connection>\n")
        self.assertEqual(profile.remote_host, "primary.example.com")

    def test_a_provider_export_reaches_the_sidecar_without_the_hooks_its_openvpn_refuses_to_run(self):
        runtime = OvpnProfile.parse(_PROVIDER_EXPORT_OVPN).runtime_text()
        self.assertEqual(
            [line for line in runtime.split("\n") if line and not line.startswith(("-----", "FAKE"))],
            [
                "client", "dev tun", "remote vpn.example.com 1194 udp", "# DNS from the server push on Linux",
                "key-direction 1", "<ca>", "</ca>", "<tls-auth>", "</tls-auth>",
            ],
        )

    def test_connection_settings_are_passed_through_unchanged(self):
        text = (
            "client\nremote vpn.example.com 1194\ndata-ciphers AES-256-GCM\npull-filter ignore route\n"
            "providers legacy default\nroute 10.20.0.0 255.255.0.0\n"
        )
        self.assertEqual(OvpnProfile.parse(text).runtime_text(), text)

    def test_every_spelling_of_a_directive_openvpn_reads_is_recognised(self):
        # OpenVPN removes quotes and backslash escapes, accepts a leading "--" and applies
        # "setenv opt <directive>"; the match also ignores case, which only removes more.
        for line in (
            "up /etc/openvpn/up.sh",
            "--up /etc/openvpn/up.sh",
            "  UP /etc/openvpn/up.sh",
            '"up" /etc/openvpn/up.sh',
            "'plugin' /usr/lib/openvpn/plugins/x.so",
            "u\\p /etc/openvpn/up.sh",
            "setenv opt plugin /usr/lib/openvpn/plugins/x.so",
            "iproute /tmp/x.sh",
            "management 0.0.0.0 7505",
            "management-client-auth",
            "config /etc/openvpn/other.conf",
        ):
            with self.subTest(line=line):
                runtime = OvpnProfile.parse(f"client\nremote vpn.example.com 1194\n{line}\n").runtime_text()
                self.assertEqual(runtime, "client\nremote vpn.example.com 1194\n")

    def test_a_line_is_read_whole_whatever_control_characters_it_holds(self):
        # OpenVPN splits a profile on newlines only, so a file-separator byte does not start a new line.
        text = "client\nremote vpn.example.com 1194\x1cup /tmp/x.sh\n"
        self.assertEqual(OvpnProfile.parse(text).runtime_text(), text)

    def test_a_hook_inside_any_inline_block_arrangement_is_still_seen(self):
        for text in (
            "client\n<connection>\nremote vpn.example.com 1194\nup /tmp/x.sh\n</connection>\n",
            "client\n</ca>x\nup /tmp/x.sh\n",
            "client\n<ca>\nup /tmp/x.sh\n</ca>\n",
        ):
            with self.subTest(text=text):
                self.assertNotIn("up /tmp/x.sh", OvpnProfile.parse(text).runtime_text())

    def test_comments_are_kept_and_not_read_as_directives(self):
        text = "client\n# plugin /tmp/evil.so\n; config /tmp/other.conf\n"
        self.assertEqual(OvpnProfile.parse(text).runtime_text(), text)


class RuntimeProfileOwnershipTests(AISTApiBase):
    def test_user_and_group_are_removed_because_openvpn_already_runs_unprivileged(self):
        text = "client\nremote vpn.example.com 1194\nuser nobody\ngroup nogroup\n"
        self.assertEqual(OvpnProfile.parse(text).runtime_text(), "client\nremote vpn.example.com 1194\n")


# ---------------------------------------------------------------------------
# Unit tests: _assemble_env base64 encoding
# ---------------------------------------------------------------------------


class AssembleEnvBase64Tests(AISTApiBase):
    def _make_secret(self, **kwargs):
        defaults = {
            "ovpn_content": _BASE_OVPN,
            "ca_cert": _FAKE_CA,
            "client_cert": "",
            "client_key": _FAKE_KEY,
            "tls_auth_key": "",
            "vpn_username": "alice",
            "vpn_password": "s3cr3t",
        }
        defaults.update(kwargs)
        return SimpleNamespace(**defaults)

    def test_ovpn_content_is_base64(self):
        secret = self._make_secret()
        env = _assemble_env(secret)
        decoded = base64.b64decode(env["AIST_VPN_OVPN_CONTENT"]).decode()
        self.assertEqual(decoded, _BASE_OVPN)

    def test_ca_cert_is_base64(self):
        secret = self._make_secret()
        env = _assemble_env(secret)
        decoded = base64.b64decode(env["AIST_VPN_CA_CERT"]).decode()
        self.assertEqual(decoded, _FAKE_CA)

    def test_client_key_is_base64(self):
        secret = self._make_secret()
        env = _assemble_env(secret)
        decoded = base64.b64decode(env["AIST_VPN_CLIENT_KEY"]).decode()
        self.assertEqual(decoded, _FAKE_KEY)

    def test_base64_values_contain_no_newlines(self):
        """Encoded values must be single-line so docker run -e KEY=VALUE works."""
        secret = self._make_secret()
        env = _assemble_env(secret)
        for key, value in env.items():
            self.assertNotIn("\n", value, f"{key} contains a newline")

    def test_the_sidecar_receives_the_profile_without_the_hooks_its_openvpn_refuses_to_run(self):
        secret = self._make_secret(ovpn_content=_BASE_OVPN + "script-security 2\nup /etc/openvpn/update-resolv-conf\n")
        decoded = base64.b64decode(_assemble_env(secret)["AIST_VPN_OVPN_CONTENT"]).decode()
        self.assertEqual(decoded, _BASE_OVPN)

    def test_username_and_password_not_base64_encoded(self):
        secret = self._make_secret()
        env = _assemble_env(secret)
        self.assertEqual(env["AIST_VPN_USERNAME"], "alice")
        self.assertEqual(env["AIST_VPN_PASSWORD"], "s3cr3t")

    def test_empty_fields_excluded(self):
        secret = self._make_secret(ca_cert="", client_cert="", tls_auth_key="")
        env = _assemble_env(secret)
        self.assertNotIn("AIST_VPN_CA_CERT", env)
        self.assertNotIn("AIST_VPN_CLIENT_CERT", env)
        self.assertNotIn("AIST_VPN_TLS_AUTH_KEY", env)


# ---------------------------------------------------------------------------
# Unit tests: _get_own_eth0_ip IP detection
# ---------------------------------------------------------------------------


class GetOwnEth0IpTests(AISTApiBase):

    """Verify _get_own_eth0_ip falls back correctly across detection methods."""

    @patch("socket.gethostbyname", return_value="172.19.0.8")
    @patch("socket.gethostname", return_value="worker")
    def test_socket_method_returns_non_loopback(self, mock_name, mock_addr):
        from aist.utils.vpn import _get_own_eth0_ip  # noqa: PLC0415

        self.assertEqual(_get_own_eth0_ip(), "172.19.0.8")
        mock_name.assert_called_once()
        mock_addr.assert_called_once_with("worker")

    @patch("socket.gethostbyname", return_value="127.0.0.1")
    @patch("socket.gethostname", return_value="worker")
    @patch("aist.utils.vpn._find_executable", side_effect=["/usr/bin/ip", "/usr/bin/hostname"])
    @patch("subprocess.run")
    def test_skips_loopback_falls_back_to_ip_command(self, mock_run, mock_find, mock_name, mock_addr):
        """When socket returns 127.x, fall back to 'ip' command."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="  inet 172.19.0.8/16 brd 172.19.255.255\n",
        )
        from aist.utils.vpn import _get_own_eth0_ip  # noqa: PLC0415

        result = _get_own_eth0_ip()
        self.assertEqual(result, "172.19.0.8")
        mock_find.assert_called()
        mock_name.assert_called_once()
        mock_addr.assert_called_once_with("worker")

    @patch("socket.gethostbyname", side_effect=OSError("no name"))
    @patch("socket.gethostname", return_value="worker")
    @patch("subprocess.run", side_effect=FileNotFoundError("ip not found"))
    def test_all_methods_fail_returns_none(self, mock_run, mock_name, mock_addr):
        from aist.utils.vpn import _get_own_eth0_ip  # noqa: PLC0415

        result = _get_own_eth0_ip()
        self.assertIsNone(result)
        mock_name.assert_called_once()
        mock_addr.assert_called_once_with("worker")
        mock_run.assert_called()


# ---------------------------------------------------------------------------
# Unit tests: vpn_sidecar_context security
# ---------------------------------------------------------------------------


class VpnSidecarContextSecurityTests(AISTApiBase):

    """Verify that vpn_sidecar_context does not leak credentials via exceptions."""

    def _make_resolved(self):
        from aist.integrations.resolver import ResolvedIntegration  # noqa: PLC0415

        secret = SimpleNamespace(
            ovpn_content=_BASE_OVPN,
            ca_cert=_FAKE_CA,
            client_cert="",
            client_key=_FAKE_KEY,
            tls_auth_key="",
            tls_key_type="tls-auth",
            vpn_username="testuser",
            vpn_password=_VPN_TEST_VALUE,
        )
        integration = SimpleNamespace(vpn_secret=secret)
        return ResolvedIntegration(integration=integration, config={})

    def test_selected_vpn_without_configuration_fails_closed(self):
        from aist.integrations.resolver import ResolvedIntegration  # noqa: PLC0415

        resolved = ResolvedIntegration(
            integration=SimpleNamespace(vpn_secret=None),
            config={},
        )
        with self.assertRaisesRegex(
            RuntimeError,
            "no usable OpenVPN configuration",
        ), vpn_sidecar_context(resolved, execution_id="missing-config"):
            pass  # pragma: no cover

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("subprocess.run")
    def test_docker_run_failure_raises_runtime_error_not_called_process_error(
        self,
        mock_run,
        mock_build,
    ):
        """CalledProcessError must NOT propagate — its .cmd contains credentials."""
        mock_run.side_effect = CalledProcessError(
            1,
            cmd=["docker", "run", "-e", "AIST_VPN_PASSWORD=hunter2"],
        )

        resolved = self._make_resolved()
        with self.assertRaises(RuntimeError) as ctx, vpn_sidecar_context(resolved, execution_id="sectest") as _:
            pass  # pragma: no cover
        mock_build.assert_called_once()
        # The RuntimeError message must NOT contain the credential value
        self.assertNotIn(_VPN_TEST_VALUE, str(ctx.exception))
        self.assertNotIn("AIST_VPN_PASSWORD", str(ctx.exception))

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("aist.utils.vpn._wait_for_sidecar_ready")
    @patch("aist.utils.vpn.stop_sidecar")
    @patch("subprocess.run")
    def test_stop_sidecar_called_on_wait_failure(
        self,
        mock_run,
        mock_stop,
        mock_wait,
        mock_build,
    ):
        """_stop_sidecar must be called even when _wait_for_sidecar_ready raises."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        mock_wait.side_effect = RuntimeError("tun0 timeout")

        resolved = self._make_resolved()
        with self.assertRaises(RuntimeError), vpn_sidecar_context(resolved, execution_id="stoptest") as _:
            pass  # pragma: no cover
        mock_build.assert_called_once()
        mock_stop.assert_called_once()

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("aist.utils.vpn._wait_for_sidecar_ready")
    @patch("aist.utils.vpn.stop_sidecar")
    @patch("subprocess.run")
    def test_tls_key_type_and_direction_passed_as_env_not_credentials(
        self,
        mock_run,
        mock_stop,
        mock_wait,
        mock_build,
    ):
        """Non-secret metadata must be in -e args; credential keys must also be present."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        resolved = self._make_resolved()
        with vpn_sidecar_context(resolved, execution_id="envtest") as _:
            pass
        mock_wait.assert_called_once()
        mock_stop.assert_called_once()
        mock_build.assert_called_once()
        # Find the docker run call
        run_calls = [c for c in mock_run.call_args_list if c.args and "run" in (c.args[0] or [])]
        self.assertTrue(run_calls, "docker run was not called")
        cmd = run_calls[0].args[0]
        cmd_str = " ".join(str(x) for x in cmd)
        # Non-secret metadata must be present
        self.assertIn("AIST_VPN_TLS_KEY_TYPE", cmd_str)
        self.assertIn("AIST_VPN_TLS_KEY_DIRECTION", cmd_str)
        # Credentials also present (still via -e, known limitation)
        self.assertIn("AIST_VPN_OVPN_CONTENT", cmd_str)

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("aist.utils.vpn._wait_for_sidecar_ready")
    @patch("aist.utils.vpn.stop_sidecar")
    @patch("subprocess.run")
    def test_the_sidecar_keeps_only_the_capabilities_its_entrypoint_needs(self, mock_run, mock_stop, mock_wait, mock_build):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        with vpn_sidecar_context(self._make_resolved(), execution_id="limits"):
            pass

        cmd = next(c.args[0] for c in mock_run.call_args_list if c.args and "run" in (c.args[0] or []))
        added = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--cap-add"}
        self.assertEqual(added, {"NET_ADMIN", "NET_BIND_SERVICE", "CHOWN", "SETUID", "SETGID", "SETPCAP"})
        self.assertEqual(cmd[cmd.index("--cap-drop") + 1], "ALL")
        self.assertEqual(cmd[cmd.index("--security-opt") + 1], "no-new-privileges")

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("aist.utils.vpn._wait_for_sidecar_ready")
    @patch("aist.utils.vpn.stop_sidecar")
    @patch("aist.utils.vpn._get_own_eth0_ip", return_value="172.19.0.8")
    @patch("subprocess.run")
    def test_allowed_ip_passed_to_sidecar_when_eth0_detected(
        self,
        mock_run,
        mock_ip,
        mock_stop,
        mock_wait,
        mock_build,
    ):
        """AIST_ALLOWED_IP must be included in docker run when own IP is detected."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        resolved = self._make_resolved()
        with vpn_sidecar_context(resolved, execution_id="iptest") as _:
            pass
        mock_ip.assert_called_once()
        mock_wait.assert_called_once()
        mock_stop.assert_called_once()
        mock_build.assert_called_once()
        run_calls = [c for c in mock_run.call_args_list if c.args and "run" in (c.args[0] or [])]
        self.assertTrue(run_calls, "docker run was not called")
        cmd = run_calls[0].args[0]
        cmd_str = " ".join(str(x) for x in cmd)
        self.assertIn("AIST_ALLOWED_IP=172.19.0.8", cmd_str)

    @patch("aist.utils.vpn._build_vpn_sidecar_if_needed")
    @patch("aist.utils.vpn._wait_for_sidecar_ready")
    @patch("aist.utils.vpn.stop_sidecar")
    @patch("aist.utils.vpn._get_own_eth0_ip", return_value=None)
    @patch("subprocess.run")
    def test_no_allowed_ip_when_eth0_not_detected(
        self,
        mock_run,
        mock_ip,
        mock_stop,
        mock_wait,
        mock_build,
    ):
        """AIST_ALLOWED_IP must not be added when own IP cannot be detected."""
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        resolved = self._make_resolved()
        with vpn_sidecar_context(resolved, execution_id="noitest") as _:
            pass
        mock_ip.assert_called_once()
        mock_wait.assert_called_once()
        mock_stop.assert_called_once()
        mock_build.assert_called_once()
        run_calls = [c for c in mock_run.call_args_list if c.args and "run" in (c.args[0] or [])]
        self.assertTrue(run_calls, "docker run was not called")
        cmd = run_calls[0].args[0]
        cmd_str = " ".join(str(x) for x in cmd)
        self.assertNotIn("AIST_ALLOWED_IP", cmd_str)


# ---------------------------------------------------------------------------
# Unit tests: orphaned container cleanup
# ---------------------------------------------------------------------------


class OrphanCleanupTests(AISTApiBase):
    def _make_mock_run(self, containers: list[dict]):
        lines = "\n".join(json.dumps(c) for c in containers)
        return MagicMock(returncode=0, stdout=lines + "\n" if lines else "")

    @patch("subprocess.run")
    def test_removes_containers_older_than_max_age(self, mock_run):
        old_ts = "2020-01-01 00:00:00 +0000 UTC"
        mock_run.return_value = self._make_mock_run(
            [
                {"Names": "aist-vpn-old", "CreatedAt": old_ts},
            ],
        )
        removed = cleanup_orphaned_vpn_containers(max_age_minutes=30)
        self.assertEqual(removed, 1)

    @patch("subprocess.run")
    def test_skips_recent_containers(self, mock_run):
        recent = (datetime.now(tz=UTC) - timedelta(minutes=5)).strftime(
            "%Y-%m-%d %H:%M:%S +0000 UTC",
        )
        mock_run.return_value = self._make_mock_run(
            [
                {"Names": "aist-vpn-recent", "CreatedAt": recent},
            ],
        )
        removed = cleanup_orphaned_vpn_containers(max_age_minutes=30)
        self.assertEqual(removed, 0)

    @patch("subprocess.run")
    def test_non_utc_timezone_parsed_correctly(self, mock_run):
        """Container created 6h ago in +0200 zone must be detected as old (>30 min)."""
        # 6 hours ago in UTC, expressed as +0200
        base_utc = datetime.now(tz=UTC) - timedelta(hours=6)
        local_dt = base_utc.astimezone(timezone(timedelta(hours=2)))
        ts = local_dt.strftime("%Y-%m-%d %H:%M:%S +0200 CEST")
        mock_run.return_value = self._make_mock_run(
            [
                {"Names": "aist-vpn-tz", "CreatedAt": ts},
            ],
        )
        removed = cleanup_orphaned_vpn_containers(max_age_minutes=30)
        self.assertEqual(removed, 1)

    @patch("subprocess.run")
    def test_unparseable_created_at_skipped(self, mock_run):
        mock_run.return_value = self._make_mock_run(
            [
                {"Names": "aist-vpn-bad", "CreatedAt": "not-a-date"},
            ],
        )
        # Must not raise, must skip silently
        removed = cleanup_orphaned_vpn_containers(max_age_minutes=30)
        self.assertEqual(removed, 0)

    @patch("subprocess.run")
    def test_empty_output_returns_zero(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="")
        self.assertEqual(cleanup_orphaned_vpn_containers(), 0)


# ---------------------------------------------------------------------------
# API / serializer tests: ovpn upload triggers PEM extraction
# ---------------------------------------------------------------------------


class VpnSecretSerializerParseTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.org_pt = self.prod_type
        self.org = Organization.objects.create(name="VPN Org", product_type=self.org_pt)
        self.project.refresh_from_db()
        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})

    def _create_vpn_integration(self, ovpn_content):
        return self.client.post(
            self.list_url,
            {
                "integration_type": "VPN",
                "name": "Corp VPN",
                "config": {},
                "vpn_secret": {"ovpn_content": ovpn_content},
            },
            format="json",
        )

    def test_upload_ovpn_with_inline_certs_strips_blocks(self):
        resp = self._create_vpn_integration(_FULL_OVPN_WITH_CERTS)
        self.assertEqual(resp.status_code, 201)

        from aist.models import OrgIntegrationVPNSecret  # noqa: PLC0415

        secret = OrgIntegrationVPNSecret.objects.get(integration_id=resp.data["id"])
        self.assertIn("FAKECA", secret.ca_cert)
        self.assertIn("FAKECERT", secret.client_cert)
        self.assertIn("FAKEKEY", secret.client_key)
        self.assertNotIn("<ca>", secret.ovpn_content)
        self.assertNotIn("<cert>", secret.ovpn_content)
        self.assertNotIn("<key>", secret.ovpn_content)
        self.assertIn("remote vpn.example.com 1194", secret.ovpn_content)

    def test_upload_clean_ovpn_leaves_cert_fields_empty(self):
        resp = self._create_vpn_integration(_BASE_OVPN)
        self.assertEqual(resp.status_code, 201)

        from aist.models import OrgIntegrationVPNSecret  # noqa: PLC0415

        secret = OrgIntegrationVPNSecret.objects.get(integration_id=resp.data["id"])
        self.assertEqual(secret.ca_cert, "")
        self.assertEqual(secret.client_cert, "")
        self.assertEqual(secret.client_key, "")

    def test_response_has_presence_indicators_not_raw_certs(self):
        resp = self._create_vpn_integration(_FULL_OVPN_WITH_CERTS)
        self.assertEqual(resp.status_code, 201)
        vpn_secret_data = resp.data.get("vpn_secret", {})
        self.assertTrue(vpn_secret_data["has_ovpn_content"])
        self.assertTrue(vpn_secret_data["has_client_cert"])
        self.assertTrue(vpn_secret_data["has_client_key"])
        for field in ("ovpn_content", "ca_cert", "client_cert", "client_key", "tls_auth_key"):
            self.assertNotIn(field, vpn_secret_data)

    def test_response_does_not_expose_raw_vpn_password_or_username(self):
        resp = self.client.post(
            self.list_url,
            {
                "integration_type": "VPN",
                "name": "Corp VPN creds",
                "config": {},
                "vpn_secret": {
                    "ovpn_content": _FULL_OVPN_WITH_CERTS,
                    "vpn_username": "alice",
                    "vpn_password": "hunter2",
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

        vpn_secret_data = resp.data.get("vpn_secret", {})
        self.assertTrue(vpn_secret_data["has_username"])
        self.assertNotIn("vpn_username", vpn_secret_data)
        self.assertNotIn("vpn_password", vpn_secret_data)
        self.assertNotIn("ovpn_content", vpn_secret_data)
        self.assertNotIn("ca_cert", vpn_secret_data)
        self.assertNotIn("client_cert", vpn_secret_data)
        self.assertNotIn("client_key", vpn_secret_data)
        self.assertNotIn("tls_auth_key", vpn_secret_data)

    def test_explicit_ca_cert_not_overwritten_by_parsed_value(self):
        """When ca_cert is explicitly provided, it takes precedence over the inline block."""
        explicit_ca = "-----BEGIN CERTIFICATE-----\nEXPLICIT\n-----END CERTIFICATE-----"
        resp = self.client.post(
            self.list_url,
            {
                "integration_type": "VPN",
                "name": "Corp VPN2",
                "config": {},
                "vpn_secret": {
                    "ovpn_content": _FULL_OVPN_WITH_CERTS,
                    "ca_cert": explicit_ca,
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)

        from aist.models import OrgIntegrationVPNSecret  # noqa: PLC0415

        secret = OrgIntegrationVPNSecret.objects.get(integration_id=resp.data["id"])
        self.assertIn("EXPLICIT", secret.ca_cert)
        self.assertNotIn("FAKECA", secret.ca_cert)

    def test_vpn_secret_not_shown_for_non_vpn_integration(self):
        resp = self.client.post(
            self.list_url,
            {
                "integration_type": "GITLAB",
                "name": "GitLab",
                "config": {},
                "secret": "token",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertNotIn("vpn_secret", resp.data)

    def test_vpn_secret_sent_for_a_non_vpn_integration_is_ignored(self):
        created = self.client.post(
            self.list_url,
            {
                "integration_type": "GITLAB",
                "name": "GitLab with stray VPN",
                "config": {},
                "secret": "token",
                "vpn_secret": {"ovpn_content": _BASE_OVPN},
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        detail_url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": created.data["id"]})

        patched = self.client.patch(detail_url, {"vpn_secret": {"vpn_username": "alice"}}, format="json")

        self.assertEqual(patched.status_code, 200, patched.data)
        self.assertNotIn("vpn_secret", patched.data)
        self.assertFalse(OrgIntegrationVPNSecret.objects.filter(integration_id=created.data["id"]).exists())

    def test_a_maintainer_saves_a_provider_export_with_script_hooks(self):
        resp = self._create_vpn_integration(_PROVIDER_EXPORT_OVPN)

        self.assertEqual(resp.status_code, 201, resp.data)
        secret = OrgIntegrationVPNSecret.objects.get(integration_id=resp.data["id"])
        self.assertIn("remote vpn.example.com 1194 udp", secret.ovpn_content)

    def test_an_unknown_tls_key_type_is_refused(self):
        resp = self.client.post(
            self.list_url,
            {
                "integration_type": "VPN",
                "name": "Corp VPN",
                "config": {},
                "vpn_secret": {"ovpn_content": _BASE_OVPN, "tls_key_type": "tls-auth\nup /tmp/x.sh"},
            },
            format="json",
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("tls_key_type", resp.data["vpn_secret"])

    def test_upload_ovpn_with_tls_crypt_v2(self):
        """tls-crypt-v2 block must be extracted and tls_key_type set correctly."""
        ovpn = _BASE_OVPN + f"<tls-crypt-v2>\n{_FAKE_TLS_AUTH}\n</tls-crypt-v2>\n"
        resp = self._create_vpn_integration(ovpn)
        self.assertEqual(resp.status_code, 201)

        from aist.models import OrgIntegrationVPNSecret  # noqa: PLC0415

        secret = OrgIntegrationVPNSecret.objects.get(integration_id=resp.data["id"])
        self.assertIn("FAKETLS", secret.tls_auth_key)
        self.assertEqual(secret.tls_key_type, "tls-crypt-v2")
        self.assertNotIn("<tls-crypt-v2>", secret.ovpn_content)


# ---------------------------------------------------------------------------
# OrgIntegration.scoped_session tests
# ---------------------------------------------------------------------------


class ScopedSessionTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.org_pt = Product_Type.objects.create(name="Scoped Session PT")
        self.org = Organization.objects.create(name="Scoped Session Org", product_type=self.org_pt)
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.GITLAB,
            name="GL Integration",
            config={"base_url": "https://gitlab.example.com"},
            secret=_GITLAB_TEST_VALUE,
            is_active=True,
        )

    @patch("aist.utils.vpn.vpn_sidecar_context")
    def test_no_vpn_yields_plain_session_without_proxy(self, mock_ctx):
        """When vpn_integration is None, scoped_session yields session with no proxy."""
        from contextlib import contextmanager  # noqa: PLC0415

        import requests  # noqa: PLC0415

        @contextmanager
        def _noop(*args, **kwargs):
            yield (None, None)

        mock_ctx.side_effect = _noop

        with self.integration.scoped_session(execution_id="test-no-vpn") as session:
            self.assertIsInstance(session, requests.Session)
            self.assertFalse(session.proxies)

        mock_ctx.assert_called_once()
        self.assertIsNone(mock_ctx.call_args[0][0])  # vpn_resolved is None

    @patch("aist.utils.vpn.vpn_sidecar_context")
    def test_with_vpn_session_has_proxy(self, mock_ctx):
        """When vpn_integration is set and active, scoped_session configures proxy."""
        from contextlib import contextmanager  # noqa: PLC0415

        import requests  # noqa: PLC0415

        vpn_integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.VPN,
            name="Corp VPN",
            is_active=True,
        )
        self.integration.vpn_integration = vpn_integration
        self.integration.save(update_fields=["vpn_integration"])
        self.integration.refresh_from_db()

        @contextmanager
        def _with_proxy(*args, **kwargs):
            yield (None, "http://proxy:1080")

        mock_ctx.side_effect = _with_proxy

        with self.integration.scoped_session(execution_id="test-with-vpn") as session:
            self.assertIsInstance(session, requests.Session)
            self.assertEqual(session.proxies.get("http"), "http://proxy:1080")
            self.assertEqual(session.proxies.get("https"), "http://proxy:1080")


# ---------------------------------------------------------------------------
# WorkItemBackend.scoped_context tests
# ---------------------------------------------------------------------------


class ScopedContextTests(AISTApiBase):
    def _make_provider(self):
        from aist.models import WorkItemProvider, WorkItemProviderType  # noqa: PLC0415

        org_pt = Product_Type.objects.create(name="WIP Scoped PT")
        org = Organization.objects.create(name="WIP Scoped Org", product_type=org_pt)
        return WorkItemProvider.objects.create(
            organization=org,
            provider_type=WorkItemProviderType.JIRA,
            name="Jira Test",
            base_url="https://jira.example.com",
            api_token=_JIRA_TEST_VALUE,
            provider_config={"default_project_key": "TEST"},
        )

    @patch("aist.utils.vpn.vpn_sidecar_context")
    def test_no_vpn_proxy_url_is_none(self, mock_ctx):
        from contextlib import contextmanager  # noqa: PLC0415

        from aist.work_items.backends.registry import get_backend  # noqa: PLC0415

        @contextmanager
        def _noop(*args, **kwargs):
            yield (None, None)

        mock_ctx.side_effect = _noop
        provider = self._make_provider()
        backend = get_backend(provider)

        with backend.scoped_context(execution_id="test-no-vpn") as b:
            self.assertIsNone(b.proxy_url)

        self.assertIsNone(mock_ctx.call_args[0][0])  # vpn_resolved is None

    @patch("aist.utils.vpn.vpn_sidecar_context")
    def test_with_vpn_proxy_url_set(self, mock_ctx):
        from contextlib import contextmanager  # noqa: PLC0415

        from aist.models import OrgIntegrationType  # noqa: PLC0415
        from aist.work_items.backends.registry import get_backend  # noqa: PLC0415

        @contextmanager
        def _with_proxy(*args, **kwargs):
            yield (None, "http://proxy:1080")

        mock_ctx.side_effect = _with_proxy
        provider = self._make_provider()
        vpn_int = OrgIntegration.objects.create(
            organization=provider.organization,
            integration_type=OrgIntegrationType.VPN,
            name="Provider VPN",
            is_active=True,
        )
        provider.vpn_integration = vpn_int
        provider.save(update_fields=["vpn_integration"])

        backend = get_backend(provider)
        with backend.scoped_context(execution_id="test-with-vpn") as b:
            self.assertEqual(b.proxy_url, "http://proxy:1080")


# ---------------------------------------------------------------------------
# fetch_gitlab_projects / fetch_gitlab_project_info task tests
# ---------------------------------------------------------------------------


class FetchGitlabProjectsTaskTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        org_pt = Product_Type.objects.create(name="GL Task PT")
        self.org = Organization.objects.create(name="GL Task Org", product_type=org_pt)
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.GITLAB,
            name="GL Integration",
            config={"base_url": "https://gitlab.example.com"},
            secret=_GITLAB_TEST_VALUE,
            is_active=True,
        )

    @patch("aist.utils.vpn.vpn_sidecar_context")
    @patch("gitlab.Gitlab")
    def test_returns_project_list_on_success(self, mock_gl_module, mock_sidecar):
        from contextlib import contextmanager  # noqa: PLC0415

        from aist.tasks.integrations import fetch_gitlab_projects  # noqa: PLC0415

        @contextmanager
        def _noop(*args, **kwargs):
            yield (None, None)

        mock_sidecar.side_effect = _noop
        fake_proj = SimpleNamespace(
            id=1,
            name="my-project",
            path_with_namespace="group/my-project",
            description="desc",
            web_url="https://gitlab.example.com/group/my-project",
            default_branch="main",
            visibility="private",
        )
        mock_gl_module.return_value.projects.list.return_value = [fake_proj]

        result = fetch_gitlab_projects(self.integration.pk)

        self.assertTrue(result["ok"])
        self.assertEqual(len(result["projects"]), 1)
        self.assertEqual(result["projects"][0]["id"], 1)
        self.assertEqual(result["projects"][0]["path_with_namespace"], "group/my-project")

    @patch("aist.utils.vpn.vpn_sidecar_context")
    @patch("gitlab.Gitlab")
    def test_fetch_project_info_404_returns_error_dict(self, mock_gl_module, mock_sidecar):
        from contextlib import contextmanager  # noqa: PLC0415

        import gitlab as gl_module  # noqa: PLC0415

        from aist.tasks.integrations import fetch_gitlab_project_info  # noqa: PLC0415

        @contextmanager
        def _noop(*args, **kwargs):
            yield (None, None)

        mock_sidecar.side_effect = _noop
        exc = gl_module.exceptions.GitlabGetError("not found", response_code=404)
        mock_gl_module.return_value.projects.get.side_effect = exc

        result = fetch_gitlab_project_info(self.integration.pk, project_id=999)

        self.assertFalse(result["ok"])
        self.assertEqual(result["response_code"], 404)

    @patch("aist.utils.vpn.vpn_sidecar_context")
    @patch("gitlab.Gitlab")
    def test_fetch_project_info_success_returns_metadata(self, mock_gl_module, mock_sidecar):
        from contextlib import contextmanager  # noqa: PLC0415

        from aist.tasks.integrations import fetch_gitlab_project_info  # noqa: PLC0415

        @contextmanager
        def _noop(*args, **kwargs):
            yield (None, None)

        mock_sidecar.side_effect = _noop
        fake_proj = MagicMock()
        fake_proj.path_with_namespace = "group/repo"
        fake_proj.description = "Test repo"
        fake_proj.web_url = "https://gitlab.example.com/group/repo"
        fake_proj.languages.return_value = {"Python": 80.0, "Shell": 20.0}
        mock_gl_module.return_value.projects.get.return_value = fake_proj

        result = fetch_gitlab_project_info(self.integration.pk, project_id=42)

        self.assertTrue(result["ok"])
        self.assertEqual(result["path_with_namespace"], "group/repo")
        self.assertIn("Python", result["langs_raw"])
        self.assertEqual(result["inferred_base"], "https://gitlab.example.com")


class FetchGerritProjectInfoTaskTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        org_pt = Product_Type.objects.create(name="Gerrit Task PT")
        self.org = Organization.objects.create(name="Gerrit Task Org", product_type=org_pt)
        self.integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type=OrgIntegrationType.GERRIT,
            name="Gerrit Integration",
            config={"base_url": "https://gerrit.example.com", "username": "ci"},
            secret=_GITLAB_TEST_VALUE,
            is_active=True,
        )

    @patch("aist.tasks.integrations.gerrit_rest")
    def test_the_requested_project_path_is_reported_as_the_repository_path(self, mock_gerrit_rest):
        rest = MagicMock()
        rest.get.side_effect = lambda path: (
            "refs/heads/main" if path.endswith("/HEAD") else {"description": "Platform core"}
        )
        mock_gerrit_rest.return_value = (rest, "https://gerrit.example.com")

        result = fetch_gerrit_project_info(self.integration.pk, project_path="platform/core")

        self.assertTrue(result["ok"])
        self.assertEqual(result["path_with_namespace"], "platform/core")
        self.assertEqual(result["default_branch"], "main")
        self.assertEqual(result["inferred_base"], "https://gerrit.example.com")


class EgressNamingTests(AISTApiBase):

    """Deterministic warm-egress container name/URL helpers (per VPN integration)."""

    def test_container_name(self):
        self.assertEqual(egress.container_name(42), "aist-vpn-egress-42")

    def test_proxy_url(self):
        self.assertEqual(egress.proxy_url(42), "http://aist-vpn-egress-42:1080")

    def test_name_and_url_agree(self):
        # web and worker must derive the same name; URL wraps the name verbatim.
        self.assertIn(egress.container_name(7), egress.proxy_url(7))


class EgressAllowedIpsTests(AISTApiBase):

    """`_allowed_ips` resolves the web service + own IP, or an explicit override."""

    def test_explicit_override_wins(self):
        with self.settings(AIST_EGRESS_ALLOWED_IPS="10.0.0.1, 10.0.0.2"):
            self.assertEqual(egress._allowed_ips(), ["10.0.0.1", "10.0.0.2"])

    def test_resolves_web_service_and_own_ip(self):
        with (
            patch("aist.integrations.egress.socket.gethostbyname_ex", return_value=("uwsgi", [], ["172.20.0.5"])),
            patch("aist.integrations.egress.vpn.own_eth0_ip", return_value="172.20.0.9"),
            self.settings(AIST_EGRESS_ALLOWED_IPS=""),
        ):
            self.assertEqual(egress._allowed_ips(), ["172.20.0.5", "172.20.0.9"])

    def test_dns_failure_falls_back_to_own_ip(self):
        with (
            patch("aist.integrations.egress.socket.gethostbyname_ex", side_effect=OSError("no dns")),
            patch("aist.integrations.egress.vpn.own_eth0_ip", return_value="172.20.0.9"),
            self.settings(AIST_EGRESS_ALLOWED_IPS=""),
        ):
            self.assertEqual(egress._allowed_ips(), ["172.20.0.9"])


# ---------------------------------------------------------------------------
# Unit tests: vpn_sidecar_container_name
# ---------------------------------------------------------------------------


class VpnSidecarContainerNameTests(AISTApiBase):

    """
    The name is also the proxy hostname, so it must stay one resolvable DNS label.

    A DAST capability sync used to compose a 66-character name and every sync failed with a URL
    parse error before a request left the worker, while validation happened to fit at 61 and worked
    -- so the integration reported itself ready with an empty target catalog.
    """

    def test_a_name_that_fits_is_used_verbatim_so_pipeline_cleanup_still_matches(self):
        pipeline_id = "3f2b8c14-9a6d-4e51-8b77-1c2d3e4f5a6b"

        name = vpn_sidecar_container_name(pipeline_id)

        # cleanup_pipeline_containers() removes a pipeline's containers by substring on its id.
        self.assertEqual(name, f"aist-vpn-{pipeline_id}")
        self.assertIn(pipeline_id, name)

    def test_long_execution_ids_stay_within_the_dns_label_limit(self):
        task_id = "5b76090f-0a81-4476-8466-d1fb43201972"
        execution_ids = (
            f"dast-capability-sync-{task_id}",
            f"dast-validation-{task_id}",
            "x" * 200,
        )
        for execution_id in execution_ids:
            with self.subTest(execution_id=execution_id):
                name = vpn_sidecar_container_name(execution_id)
                self.assertLessEqual(len(name), 63)
                self.assertTrue(name.startswith("aist-vpn-"))
                # A trailing or doubled hyphen would not survive as a label component.
                self.assertFalse(name.endswith("-"))
                self.assertNotIn("--", name)

    def test_an_execution_id_that_strips_to_nothing_still_yields_one_clean_label(self):
        # Nothing produces such an id today, but the name is a DNS label for whatever it is given.
        name = vpn_sidecar_container_name("-" * 80)

        self.assertEqual(name, f"aist-vpn-{name.rsplit('-', maxsplit=1)[-1]}")
        self.assertNotIn("--", name)
        self.assertLessEqual(len(name), 63)

    def test_shortened_names_are_reproducible_and_distinct_per_execution(self):
        first = f"dast-capability-sync-{'a' * 40}"
        second = f"dast-capability-sync-{'a' * 39}b"

        self.assertEqual(vpn_sidecar_container_name(first), vpn_sidecar_container_name(first))
        self.assertNotEqual(vpn_sidecar_container_name(first), vpn_sidecar_container_name(second))


class SidecarReadinessTests(AISTApiBase):

    """
    Readiness is the sidecar's own statement, not something inferred from outside.

    Waiting on ``tun0`` raced the sidecar's rewrite of ``/etc/resolv.conf``, so a joined container
    could resolve a VPN-internal name against Docker's resolver and fail.
    """

    def test_the_readiness_marker_is_what_is_waited_for_not_the_tunnel_interface(self):
        probes = []

        def fake_run(cmd, **_kwargs):
            probes.append(cmd)
            # Ready only once the marker exists; the tunnel being up is not enough.
            ready = len(probes) >= 2
            return MagicMock(returncode=0 if ready else 1, stdout=b"", stderr=b"")

        with (
            patch("aist.utils.vpn._find_executable", return_value="/usr/bin/docker"),
            patch("aist.utils.vpn.subprocess.run", side_effect=fake_run),
            patch("aist.utils.vpn.time.sleep"),
        ):
            _wait_for_sidecar_ready("aist-vpn-p1", timeout=5)

        self.assertTrue(probes)
        for probe in probes:
            self.assertNotIn("tun0", probe)
            self.assertEqual(probe[-3:], ["test", "-f", "/run/aist-vpn-ready"])


class SidecarOwnershipSweepTests(AISTApiBase):

    """
    The leak sweep must never double as an execution time limit.

    It removed every ``aist-vpn-*`` container older than four hours without asking who was using
    it, which with a realistic run ceiling kills the tunnel of a working scan.
    """

    def _make_mock_run(self, containers: list[dict]):
        lines = "\n".join(json.dumps(c) for c in containers)
        return MagicMock(returncode=0, stdout=lines + "\n" if lines else "")

    def _pipeline(self, pipeline_id: str, status: str):
        return AISTPipeline.objects.create(
            id=pipeline_id,
            project=self.project,
            project_version=self.pv,
            execution_type=PipelineExecutionType.DAST,
            status=status,
        )

    def _sweep(self, mock_run, containers, *, max_age_minutes=30):
        mock_run.return_value = self._make_mock_run(containers)
        return cleanup_orphaned_vpn_containers(max_age_minutes=max_age_minutes)

    @patch("subprocess.run")
    def test_a_live_pipelines_sidecar_survives_any_age(self, mock_run):
        pipeline = self._pipeline("livedast1", AISTStatus.EXECUTING)
        name = vpn_sidecar_container_name(pipeline.id)

        removed = self._sweep(
            mock_run,
            [{"Names": name, "CreatedAt": "2020-01-01 00:00:00 +0000 UTC"}],
        )

        self.assertEqual(removed, 0)

    @patch("subprocess.run")
    def test_a_finished_pipelines_sidecar_is_swept_up(self, mock_run):
        pipeline = self._pipeline("donedast1", AISTStatus.FINISHED)
        name = vpn_sidecar_container_name(pipeline.id)

        removed = self._sweep(
            mock_run,
            [{"Names": name, "CreatedAt": "2020-01-01 00:00:00 +0000 UTC"}],
        )

        self.assertEqual(removed, 1)

    @patch("subprocess.run")
    def test_a_warm_egress_sidecar_is_left_to_its_own_idle_reaper(self, mock_run):
        removed = self._sweep(
            mock_run,
            [{"Names": egress.container_name(7), "CreatedAt": "2020-01-01 00:00:00 +0000 UTC"}],
        )

        self.assertEqual(removed, 0)

    @patch("subprocess.run")
    def test_an_unanswerable_ownership_question_removes_nothing(self, mock_run):
        """Without the ownership answer the sweep cannot tell a leak from live work."""
        with patch(
            "aist.utils.vpn._sidecar_ownership",
            side_effect=RuntimeError("database is unreachable"),
        ):
            removed = self._sweep(
                mock_run,
                [{"Names": "aist-vpn-unknown", "CreatedAt": "2020-01-01 00:00:00 +0000 UTC"}],
            )

        self.assertEqual(removed, 0)
