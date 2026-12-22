"""
Where AIST sends an organization's secrets: only to the address they were entered for, never to the platform.

Covers the acceptance scenarios of outbound requests: a changed address needs the secret again; platform,
loopback and cloud-metadata addresses are refused when saved and when connecting, with one message; a
private corporate address works without configuration; a VPN-internal name is left to the tunnel; a
redirect never leaves the configured origin; a project override cannot name the address.
"""
from __future__ import annotations

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from django.test import SimpleTestCase
from django.urls import reverse
from pipeline.address_policy import PlatformAddressPolicy
from requests.adapters import HTTPAdapter

from aist.integrations import outbound as aist_outbound
from aist.integrations.outbound import (
    DESTINATION_NOT_PERMITTED,
    OutboundError,
    OutboundErrorCode,
    address_policy,
    destination_origin,
    outbound_session,
)
from aist.integrations.resolver import resolve_integration
from aist.integrations.vpn import probe_vpn
from aist.models import (
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    OrgIntegrationVPNSecret,
    ProjectIntegrationOverride,
)
from aist.tasks.integrations import fetch_gitlab_projects
from aist.test.source_version_fixtures import FakeScmHost, host_response
from aist.test.test_api import AISTApiBase

_REFUSED_ADDRESSES = (
    "http://169.254.169.254/latest/meta-data",
    "http://127.0.0.1:8081",
    "http://[::1]:8081",
    "http://172.17.0.1:8443",
)


class IntegrationConnectionTests(AISTApiBase):

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="Outbound Org", product_type=self.prod_type)
        self.project.refresh_from_db()
        self.list_url = reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk})
        self.gitea = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.GITEA, name="corp-gitea",
            config={"base_url": "https://gitea.corp.example"}, secret="stored-token",  # noqa: S106
        )

    def _detail_url(self, integration: OrgIntegration) -> str:
        return reverse("aist_api:org_integration_detail", kwargs={"integration_id": integration.pk})

    def test_moving_an_integration_to_another_address_needs_its_secret_again(self):
        refused = self.client.patch(
            self._detail_url(self.gitea), {"config": {"base_url": "https://gitea.attacker.example"}}, format="json",
        )
        self.gitea.refresh_from_db()
        self.assertEqual(refused.status_code, 400, refused.content[:300])
        self.assertIn("secret", refused.json())
        self.assertEqual(self.gitea.config["base_url"], "https://gitea.corp.example")

        accepted = self.client.patch(
            self._detail_url(self.gitea),
            {"config": {"base_url": "https://gitea.moved.example"}, "secret": "new-token"},
            format="json",
        )
        self.gitea.refresh_from_db()
        self.assertEqual(accepted.status_code, 200, accepted.content[:300])
        self.assertEqual((self.gitea.config["base_url"], self.gitea.secret), ("https://gitea.moved.example", "new-token"))

    def test_routing_an_integration_through_another_vpn_needs_its_secret_again(self):
        vpn = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.VPN, name="office-vpn", config={},
        )

        refused = self.client.patch(self._detail_url(self.gitea), {"vpn_integration": vpn.pk}, format="json")
        self.gitea.refresh_from_db()
        self.assertEqual(refused.status_code, 400, refused.content[:300])
        self.assertIn("secret", refused.json())
        self.assertIsNone(self.gitea.vpn_integration_id)

        accepted = self.client.patch(
            self._detail_url(self.gitea), {"vpn_integration": vpn.pk, "secret": "vpn-token"}, format="json",
        )
        self.gitea.refresh_from_db()
        self.assertEqual(accepted.status_code, 200, accepted.content[:300])
        self.assertEqual((self.gitea.vpn_integration_id, self.gitea.secret), (vpn.pk, "vpn-token"))

    def test_the_github_api_address_cannot_be_changed_after_creation(self):
        github = OrgIntegration.objects.create(
            organization=self.org, integration_type=OrgIntegrationType.GITHUB, name="corp-github",
            config={"base_api_url": "https://ghe.corp.example/api/v3", "app_id": "1"}, secret=self.gitea.secret,
        )

        response = self.client.patch(
            self._detail_url(github),
            {"config": {"base_api_url": "https://ghe.attacker.example/api/v3", "app_id": "1"}, "secret": "pem2"},
            format="json",
        )

        github.refresh_from_db()
        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertEqual(github.config["base_api_url"], "https://ghe.corp.example/api/v3")

    def test_a_malformed_connection_is_refused_rather_than_failing(self):
        for config in (["https://gitea.corp.example"], {"base_url": ["https://gitea.corp.example"]}, {"base_url": 7}):
            with self.subTest(config=config):
                response = self.client.patch(
                    self._detail_url(self.gitea), {"config": config, "secret": "t"}, format="json",
                )
                self.assertEqual(response.status_code, 400, response.content[:300])
        self.gitea.refresh_from_db()
        self.assertEqual(self.gitea.config["base_url"], "https://gitea.corp.example")

    def test_renaming_an_integration_keeps_its_address_and_secret(self):
        response = self.client.patch(self._detail_url(self.gitea), {"name": "gitea"}, format="json")

        self.gitea.refresh_from_db()
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((self.gitea.config["base_url"], self.gitea.secret), ("https://gitea.corp.example", "stored-token"))

    def test_platform_and_metadata_addresses_are_refused_at_save_with_one_message(self):
        for url in _REFUSED_ADDRESSES:
            with self.subTest(url=url):
                response = self.client.post(
                    self.list_url,
                    {"integration_type": "GITEA", "name": f"gitea-{url}", "config": {"base_url": url}, "secret": "t"},
                    format="json",
                )
                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertEqual(response.json()["config"], [DESTINATION_NOT_PERMITTED])
        self.assertFalse(OrgIntegration.objects.filter(name__startswith="gitea-http").exists())

    def test_a_corporate_gitlab_on_a_private_address_is_saved_without_configuration(self):
        response = self.client.post(
            self.list_url,
            {"integration_type": "GITLAB", "name": "lan-gitlab", "config": {"base_url": "http://10.20.30.40"}, "secret": "t"},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content[:300])
        self.assertEqual(address_policy().resolve(destination_origin("http://10.20.30.40")), ("10.20.30.40",))

    def test_a_project_override_cannot_name_the_address_the_secret_goes_to(self):
        url = reverse(
            "aist_api:project_integration_override_detail",
            kwargs={"project_id": self.project.pk, "integration_type": "GITEA"},
        )

        response = self.client.put(url, {"config_override": {"base_url": "https://gitea.attacker.example"}}, format="json")

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertIn("config_override", response.json())

    def test_a_stored_override_address_is_ignored_when_the_integration_resolves(self):
        ProjectIntegrationOverride.objects.create(
            project=self.project, integration_type=OrgIntegrationType.GITEA, org_integration=self.gitea,
            config_override={"base_url": "https://gitea.attacker.example", "branch": "main"},
        )

        resolved = resolve_integration(self.project, OrgIntegrationType.GITEA)

        self.assertEqual(resolved.config, {"base_url": "https://gitea.corp.example", "branch": "main"})

    def test_a_stored_platform_address_is_refused_when_the_integration_connects(self):
        OrgIntegration.objects.filter(pk=self.gitea.pk).update(config={"base_url": "http://127.0.0.1:8081"})
        self.gitea.refresh_from_db()

        with self.gitea.scoped_session(execution_id="probe") as session, self.assertRaises(OutboundError) as refused:
            session.get("http://127.0.0.1:8081/api/v1/repos/search", timeout=1)

        self.assertEqual(refused.exception.code, OutboundErrorCode.ENDPOINT_POLICY_REJECTED)
        self.assertEqual(str(refused.exception), DESTINATION_NOT_PERMITTED)


class VpnProfileServerChangeTests(AISTApiBase):

    _PROFILE = "client\ndev tun\nremote vpn.corp.example 1194\n"

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="VPN Outbound Org", product_type=self.prod_type)
        created = self.client.post(
            reverse("aist_api:org_integration_list_create", kwargs={"org_id": self.org.pk}),
            {
                "integration_type": "VPN", "name": "office", "config": {},
                "vpn_secret": {"ovpn_content": self._PROFILE, "vpn_username": "svc", "vpn_password": "stored"},
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content[:300])
        self.detail_url = reverse("aist_api:org_integration_detail", kwargs={"integration_id": created.json()["id"]})

    def _stored(self):
        return OrgIntegrationVPNSecret.objects.get(integration__organization=self.org)

    def test_a_new_profile_for_the_same_server_needs_the_password_entered_again(self):
        # Same remote, but a proxy and a CA of the uploader's choosing would receive the stored password.
        rerouted = self._PROFILE + "proto tcp-client\nhttp-proxy proxy.attacker.example 3128\n"

        refused = self.client.patch(self.detail_url, {"vpn_secret": {"ovpn_content": rerouted}}, format="json")

        self.assertEqual(refused.status_code, 400, refused.content[:300])
        self.assertIn("vpn_password", refused.content.decode())
        self.assertEqual(self._stored().ovpn_content.strip(), self._PROFILE.strip())

    def test_a_new_certificate_authority_needs_the_password_entered_again(self):
        refused = self.client.patch(
            self.detail_url, {"vpn_secret": {"ca_cert": "-----BEGIN CERTIFICATE-----\nATTACKER\n-----END CERTIFICATE-----"}},
            format="json",
        )

        self.assertEqual(refused.status_code, 400, refused.content[:300])
        self.assertEqual(self._stored().ca_cert, "")

    def test_a_new_profile_with_the_credentials_entered_again_replaces_them(self):
        moved = self._PROFILE.replace("vpn.corp.example", "vpn.new.example")

        accepted = self.client.patch(
            self.detail_url, {"vpn_secret": {"ovpn_content": moved, "vpn_password": "re-entered"}}, format="json",
        )

        self.assertEqual(accepted.status_code, 200, accepted.content[:300])
        stored = self._stored()
        self.assertIn("vpn.new.example", stored.ovpn_content)
        self.assertEqual((stored.vpn_username, stored.vpn_password), ("svc", "re-entered"))

    def test_re_uploading_the_stored_profile_or_renaming_the_user_keeps_the_stored_password(self):
        same = self.client.patch(self.detail_url, {"vpn_secret": {"ovpn_content": self._PROFILE}}, format="json")
        renamed = self.client.patch(self.detail_url, {"vpn_secret": {"vpn_username": "svc2"}}, format="json")

        self.assertEqual((same.status_code, renamed.status_code), (200, 200), (same.content[:200], renamed.content[:200]))
        stored = self._stored()
        self.assertEqual((stored.vpn_username, stored.vpn_password), ("svc2", "stored"))


class VpnProbeTests(AISTApiBase):

    def test_validating_a_vpn_reaches_no_address_and_names_none(self):
        org = Organization.objects.create(name="VPN Probe Org", product_type=self.prod_type)
        vpn = OrgIntegration.objects.create(
            organization=org, integration_type=OrgIntegrationType.VPN, name="office",
            config={"ping_target": "10.1.2.3"},
        )
        OrgIntegrationVPNSecret.objects.create(integration=vpn, ovpn_content="client\nremote 10.9.8.7 1194\n")

        with patch("subprocess.run") as run:
            valid, detail = probe_vpn(vpn)

        self.assertTrue(valid)
        run.assert_not_called()
        self.assertNotIn("10.", detail)


class OutboundSessionTests(SimpleTestCase):

    def test_a_request_to_another_origin_is_refused_before_connecting(self):
        session = outbound_session("https://gitlab.corp.example")

        with self.assertRaises(OutboundError) as refused:
            session.get("https://elsewhere.example/api/v4/user", timeout=1)

        self.assertEqual(refused.exception.code, OutboundErrorCode.ORIGIN_REJECTED)

    def test_the_environment_proxy_settings_are_never_used(self):
        with (
            patch.dict(os.environ, {"HTTPS_PROXY": "http://env-proxy.example:3128", "HTTP_PROXY": "http://env-proxy.example:3128"}),
            patch("pipeline.address_policy.resolve_with_system_dns", return_value=("203.0.113.7",)),
            FakeScmHost(body=b"{}") as host,
        ):
            outbound_session("https://gitlab.corp.example").get("https://gitlab.corp.example/api/v4/user", timeout=1)

        self.assertEqual(host.last.url, "https://gitlab.corp.example/api/v4/user")
        self.assertEqual(host.last.proxies, {})

    def test_a_name_resolving_to_the_platform_is_refused_through_the_vpn_proxy(self):
        session = outbound_session("https://gitlab.corp.example", proxy_url="http://sidecar:1080")

        with (
            patch("pipeline.address_policy.resolve_with_system_dns", return_value=("172.17.0.5",)),
            self.assertRaises(OutboundError) as refused,
        ):
            session.get("https://gitlab.corp.example/api/v4/user", timeout=1)

        self.assertEqual(refused.exception.code, OutboundErrorCode.ENDPOINT_POLICY_REJECTED)

    def test_a_vpn_internal_name_is_left_to_the_tunnel(self):
        session = outbound_session("https://gitlab.vpn-only.example", proxy_url="http://sidecar.invalid:1080")

        with (
            patch("pipeline.address_policy.resolve_with_system_dns", side_effect=socket.gaierror("no such name")),
            self.assertRaises(requests.exceptions.ConnectionError) as unreachable,
        ):
            session.get("https://gitlab.vpn-only.example/api/v4/user", timeout=1)

        # The request went to the proxy, which does not exist here; it was not refused by the policy.
        self.assertNotIsInstance(unreachable.exception, OutboundError)
        self.assertIsInstance(unreachable.exception, requests.exceptions.ProxyError)

    def test_a_direct_name_resolving_to_metadata_is_refused(self):
        session = outbound_session("https://gitlab.corp.example")

        with (
            patch("pipeline.address_policy.resolve_with_system_dns", return_value=("169.254.169.254",)),
            self.assertRaises(OutboundError),
        ):
            session.get("https://gitlab.corp.example/api/v4/user", timeout=1)


class _RecordingHandler(BaseHTTPRequestHandler):

    seen: ClassVar[list[str]] = []

    def do_GET(self):
        self.seen.append(self.headers.get("Host", ""))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"pinned")

    def log_message(self, *_args):
        return


class DirectConnectionPinningTests(SimpleTestCase):

    """A direct request connects to the address the policy checked, keeping the configured name for Host and TLS."""

    def setUp(self):
        super().setUp()
        _RecordingHandler.seen = []
        # The container's own network address: private, so it stands for a corporate SCM once the platform's own
        # networks are not in the way.
        self.own_address = socket.gethostbyname(socket.gethostname())
        self.server = HTTPServer((self.own_address, 0), _RecordingHandler)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def _get(self, answers: tuple[str, ...], **kwargs):
        system_dns = MagicMock(side_effect=AssertionError("the system resolver must not be asked"))
        url = f"http://scm.corp.example:{self.port}/raw"
        with (
            patch("aist.integrations.outbound.platform_networks", return_value=()),
            patch("pipeline.address_policy.resolve_with_system_dns", system_dns),
            patch("socket.getaddrinfo", wraps=socket.getaddrinfo) as getaddrinfo,
            patch.object(aist_outbound, "address_policy", return_value=PlatformAddressPolicy(
                platform_networks=(), resolver=lambda _host, _port: answers,
            )),
        ):
            response = outbound_session(url).get(url, **kwargs)
        self.assertNotIn("scm.corp.example", [call.args[0] for call in getaddrinfo.call_args_list])
        return response

    def test_the_checked_address_is_connected_to_with_the_configured_host_name(self):
        response = self._get((self.own_address,), timeout=5)

        self.assertEqual(response.text, "pinned")
        self.assertEqual(_RecordingHandler.seen, [f"scm.corp.example:{self.port}"])

    def test_an_unreachable_first_address_falls_back_to_the_next_checked_one(self):
        response = self._get(("10.255.255.1", self.own_address), timeout=(1, 5))

        self.assertEqual(response.text, "pinned")
        self.assertEqual(_RecordingHandler.seen, [f"scm.corp.example:{self.port}"])


class GitlabPaginationTests(AISTApiBase):

    """A GitLab reached on its private address keeps that address while it pages through projects."""

    def test_next_page_links_naming_the_external_address_are_followed_on_the_configured_one(self):
        org = Organization.objects.create(name="Paging Org", product_type=self.prod_type)
        integration = OrgIntegration.objects.create(
            organization=org, integration_type=OrgIntegrationType.GITLAB, name="lan-gitlab",
            config={"base_url": "http://10.20.30.40"}, secret=self._GITLAB_KEY,
        )
        external_page_2 = "https://gitlab.corp.example/api/v4/projects?page=2&per_page=100"
        pages = {
            "1": ([{"id": 1, "name": "first"}], {"Link": f'<{external_page_2}>; rel="next"', "X-Next-Page": "2"}),
            "2": ([{"id": 2, "name": "second"}], {}),
        }
        sent: list[str] = []

        def gitlab_answers(_adapter, request, **_kwargs):
            sent.append(request.url)
            parts = urlsplit(request.url)
            if parts.path == "/api/v4/projects":
                body, headers = pages[parse_qs(parts.query).get("page", ["1"])[0]]
            else:
                body, headers = ({"id": 9, "username": "svc"} if parts.path == "/api/v4/user" else {}), {}
            response = host_response(json.dumps(body).encode(), 200, request.url)
            response.headers.update({"Content-Type": "application/json", **headers})
            response.request = request
            return response

        with patch.object(HTTPAdapter, "send", autospec=True, side_effect=gitlab_answers):
            result = fetch_gitlab_projects(integration.pk)

        self.assertEqual([project["name"] for project in result["projects"]], ["first", "second"])
        self.assertEqual({urlsplit(url).netloc for url in sent}, {"10.20.30.40"})

    _GITLAB_KEY = "gitlab-api-key"
