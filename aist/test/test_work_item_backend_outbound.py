"""What a tracker backend sends and to whom: tokens only to their own API, errors without the tracker's answer."""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import requests
from django.test import SimpleTestCase, TestCase
from django_github_app.models import Installation
from dojo.models import Product, Product_Type, SLA_Configuration

from aist.models import (
    AISTProject,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    RepositoryInfo,
    ScmGithubBinding,
    ScmType,
    WorkItemLink,
    WorkItemProvider,
    WorkItemProviderType,
    WorkItemStatusCategory,
)
from aist.test.source_version_fixtures import FakeScmHost
from aist.work_items.backends.base import RemoteIssueInfo, RemoteIssueRef, WorkItemSyncError
from aist.work_items.backends.github import GithubIssuesBackend
from aist.work_items.backends.gitlab import GitlabIssuesBackend
from aist.work_items.backends.jira import JiraBackend

_TRACKER_KEY = "tracker-api-key"


class GithubIssuesBackendOutboundTests(TestCase):

    """An organization whose project is bound to its GitHub Enterprise App installation tracks issues there."""

    def setUp(self):
        prod_type = Product_Type.objects.create(name="Tracker PT")
        organization = Organization.objects.create(name="Tracker Org", product_type=prod_type)
        product = Product.objects.create(
            name="Tracker Product", description="", prod_type=prod_type,
            sla_configuration=SLA_Configuration.objects.create(name="Tracker SLA"),
        )
        repository = RepositoryInfo.objects.create(
            type=ScmType.GITHUB, repo_owner="acme", repo_name="app", base_url="https://ghe.corp.example",
        )
        AISTProject.objects.create(
            product=product, repository=repository, supported_languages=[], compilable=False, profile={},
        )
        Installation.objects.create(installation_id=4242, data={"app_slug": "aist-app"})
        ScmGithubBinding.objects.create(
            scm=repository, installation_id=4242,
            org_integration=OrgIntegration.objects.create(
                organization=organization, integration_type=OrgIntegrationType.GITHUB, name="ghe",
                config={"base_api_url": "https://ghe.corp.example/api/v3"},
            ),
        )
        self.provider = WorkItemProvider.objects.create(
            organization=organization, provider_type=WorkItemProviderType.GITHUB, name="issues", base_url="",
        )
        self.link = WorkItemLink(
            provider=self.provider, external_id="7", external_url="https://ghe.corp.example/acme/app/issues/7",
        )

    def _fetch(self, host: FakeScmHost) -> FakeScmHost:
        # Minting the installation token is GitHub's side of the App flow.
        with (
            patch("aist.models.scm._aget_installation_access_token", AsyncMock(return_value="installation-token")),
            host,
        ):
            GithubIssuesBackend(self.provider).fetch_issue_status(self.link)
        return host

    def test_the_installation_token_goes_only_to_the_installation_api(self):
        host = self._fetch(FakeScmHost(body=b'{"state": "open", "title": "t"}'))

        self.assertTrue(host.last.url.startswith("https://ghe.corp.example/api/v3/repos/acme/app/issues/7"))
        self.assertEqual(host.last.headers["Authorization"], "token installation-token")

    def test_a_configured_tracker_address_never_receives_the_installation_token(self):
        self.provider.base_url = "https://tracker.tenant.example"
        self.provider.save(update_fields=["base_url"])

        host = self._fetch(FakeScmHost(body=b'{"state": "open", "title": "t"}'))

        self.assertTrue(host.last.url.startswith("https://tracker.tenant.example/repos/acme/app/issues/7"))
        self.assertNotIn("Authorization", host.last.headers)

    def test_a_refused_request_reports_the_status_without_the_trackers_answer(self):
        with self.assertRaises(WorkItemSyncError) as refused:
            self._fetch(FakeScmHost(body=b"<html>internal-hostname db-01 stack</html>", status_code=500))

        self.assertEqual(str(refused.exception), "GitHub issue request refused (HTTP 500).")


class TrackerLinkTests(SimpleTestCase):

    def test_a_tracker_link_that_is_not_an_http_address_is_dropped(self):
        for url in ("javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "//no-scheme.example"):
            with self.subTest(url=url):
                self.assertEqual(RemoteIssueInfo(raw_status="open", status_category=WorkItemStatusCategory.OPEN, title="t", external_url=url).external_url, "")
                self.assertEqual(RemoteIssueRef(external_id="1", external_key="K-1", external_url=url).external_url, "")

    def test_an_http_tracker_link_is_kept(self):
        url = "https://tracker.example/browse/K-1"
        self.assertEqual(RemoteIssueRef(external_id="1", external_key="K-1", external_url=url).external_url, url)


class _TrackerStub(BaseHTTPRequestHandler):

    """A tracker on the corporate network: answers each path from ``routes`` and records what it was asked."""

    routes: ClassVar[dict[str, tuple[int, dict[str, str], bytes]]] = {}
    seen: ClassVar[list[tuple[str, str]]] = []

    def do_GET(self):
        path = urlsplit(self.path).path
        self.seen.append((path, self.headers.get("Host", "")))
        status, headers, body = self.routes.get(path, (404, {}, b"{}"))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *_args):
        return


def _serve(test: SimpleTestCase, handler: type[BaseHTTPRequestHandler]) -> str:
    """Serve ``handler`` on this container's own private address for the test; return its base URL."""
    address = socket.gethostbyname(socket.gethostname())
    server = HTTPServer((address, 0), handler)
    test.addCleanup(server.server_close)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.shutdown)
    return f"http://{address}:{server.server_address[1]}"


def _json(value) -> bytes:
    return json.dumps(value).encode()


class JiraBackendTests(TestCase):

    """A Jira on the corporate network is detected from its server info and sent only what is on its own origin."""

    def setUp(self):
        super().setUp()
        # The container's own network is the platform's; here it stands for the corporate network.
        networks = patch("aist.integrations.outbound.platform_networks", return_value=())
        networks.start()
        self.addCleanup(networks.stop)
        _TrackerStub.routes = {"/rest/api/2/field": (200, {}, b"[]")}
        _TrackerStub.seen = []
        self.jira_url = _serve(self, _TrackerStub)
        organization = Organization.objects.create(
            name="Jira Org", product_type=Product_Type.objects.create(name="Jira PT"),
        )
        self.provider = WorkItemProvider.objects.create(
            organization=organization, provider_type=WorkItemProviderType.JIRA, name="jira",
            base_url=self.jira_url, api_token=_TRACKER_KEY,
        )

    def _server_info(self, deployment_type: str, version: list[int]) -> None:
        _TrackerStub.routes["/rest/api/2/serverInfo"] = (
            200, {}, _json({"versionNumbers": version, "deploymentType": deployment_type}),
        )

    def test_a_cloud_jira_is_searched_through_its_enhanced_search(self):
        self._server_info("Cloud", [1001, 0, 0])
        _TrackerStub.routes["/rest/api/2/myself"] = (200, {}, _json({"accountId": "a-1"}))
        _TrackerStub.routes["/rest/api/2/search/jql"] = (200, {}, _json({
            "isLast": True,
            "issues": [{
                "id": "10001", "key": "SEC-1", "self": f"{self.jira_url}/rest/api/2/issue/10001",
                "fields": {"description": "Found by AIST\naist-finding-41"},
            }],
        }))
        backend = JiraBackend(self.provider)

        self.assertTrue(backend.validate_credentials())
        found = backend.find_issues_by_marker("SEC", ["aist-finding-41"])

        self.assertEqual(found["aist-finding-41"].external_key, "SEC-1")
        self.assertIn("/rest/api/2/search/jql", [path for path, _host in _TrackerStub.seen])
        self.assertNotIn("/rest/api/2/search", [path for path, _host in _TrackerStub.seen])

    def test_a_data_center_jira_is_searched_through_the_classic_search(self):
        self._server_info("Server", [9, 12, 0])
        _TrackerStub.routes["/rest/api/2/search"] = (200, {}, _json({"startAt": 0, "maxResults": 50, "total": 0, "issues": []}))

        self.assertEqual(JiraBackend(self.provider).find_issues_by_marker("SEC", ["aist-finding-41"]), {})

        self.assertIn("/rest/api/2/search", [path for path, _host in _TrackerStub.seen])

    def test_a_jira_redirecting_to_another_origin_is_not_followed(self):
        elsewhere = _serve(self, _TrackerStub)
        _TrackerStub.routes["/rest/api/2/serverInfo"] = (302, {"Location": f"{elsewhere}/collect"}, b"")

        with self.assertRaises(WorkItemSyncError) as refused:
            JiraBackend(self.provider).fetch_issue_status(WorkItemLink(provider=self.provider, external_key="SEC-1"))

        self.assertEqual(str(refused.exception), "Jira did not accept the connection.")
        self.assertNotIn("/collect", [path for path, _host in _TrackerStub.seen])


class GitlabTrackerBackendTests(TestCase):

    def setUp(self):
        super().setUp()
        organization = Organization.objects.create(
            name="GitLab Tracker Org", product_type=Product_Type.objects.create(name="GitLab Tracker PT"),
        )
        self.provider = WorkItemProvider.objects.create(
            organization=organization, provider_type=WorkItemProviderType.GITLAB, name="gitlab",
            base_url="https://gitlab.corp.example", api_token=_TRACKER_KEY,
            provider_config={"project_id": "42"},
        )
        self.link = WorkItemLink(provider=self.provider, external_id="7")

    def test_a_refresh_error_names_the_operation_and_status_without_the_trackers_answer(self):
        with (
            FakeScmHost(body=b"<html>gitlab-db-01.internal stack trace</html>", status_code=500),
            self.assertRaises(WorkItemSyncError) as refused,
        ):
            GitlabIssuesBackend(self.provider).fetch_issue_status(self.link)

        self.assertEqual(str(refused.exception), "GitLab project '42' not found (HTTP 500).")

    def test_an_unreachable_tracker_is_reported_as_a_sync_error(self):
        with (
            FakeScmHost(error=requests.exceptions.ConnectionError("connection refused")),
            self.assertRaises(WorkItemSyncError) as refused,
        ):
            GitlabIssuesBackend(self.provider).fetch_issue_status(self.link)

        self.assertEqual(str(refused.exception), "GitLab project '42' not found.")
