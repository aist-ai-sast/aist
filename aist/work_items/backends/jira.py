from __future__ import annotations

import logging
from functools import cached_property
from typing import TYPE_CHECKING

import requests
from dojo.jira.helper import prepare_jira_issue_fields
from jira import JIRA, JIRAError

from aist.integrations.outbound import guard_session
from aist.models import WorkItemStatusCategory
from aist.work_items.backends.base import (
    IssueDraft,
    IssueTypeFields,
    RemoteIssueInfo,
    RemoteIssueRef,
    WorkItemBackend,
    WorkItemSyncError,
)
from aist.work_items.backends.registry import register_backend

if TYPE_CHECKING:
    from collections.abc import Sequence

    from jira.resources import Issue

    from aist.models import WorkItemLink

logger = logging.getLogger("aist.work_items")

# Jira status-category key → our normalised category
# https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-statuses/
_JIRA_CATEGORY_MAP: dict[str, WorkItemStatusCategory] = {
    "new": WorkItemStatusCategory.OPEN,
    "indeterminate": WorkItemStatusCategory.IN_PROGRESS,
    "done": WorkItemStatusCategory.DONE,
}

_CREATE_FIELDS_PAGE_SIZE = 100
_PRIORITY_FIELD = "priority"
# Jira refusals and transport failures, including a request the outbound policy refuses.
_JIRA_FAILURES = (JIRAError, requests.RequestException)


class GuardedJira(JIRA):

    """
    A ``jira.JIRA`` client whose session sends only to ``server``, through ``proxy_url`` when set, from its first request.

    ``jira.JIRA`` accepts no session of its own, so the client is built without its server-info
    request, its session is guarded, and the version and deployment type that request decides
    (jira 3.10 ``JIRA.__init__``) are then read the same way over the guarded session.
    """

    def __init__(self, server: str, *, proxy_url: str | None, **auth):
        super().__init__(server=server, get_server_info=False, **auth)
        guard_session(self._session, server, proxy_url=proxy_url)
        server_info = self.server_info()
        self._version = tuple(server_info["versionNumbers"])
        self.deploymentType = server_info.get("deploymentType")


@register_backend("JIRA")
class JiraBackend(WorkItemBackend):

    """
    Sync backend for Jira Cloud and Jira Data Center.

    Uses the ``jira`` Python library (jira==3.10.5, already in vendor requirements).

    Required provider fields:
    - ``base_url``: Jira instance root, e.g. "https://company.atlassian.net"
    - ``api_token``: API token (Cloud ATATT…) or PAT (Data Center)
    - ``provider_config["jira_email"]``: account email — required for Jira Cloud;
      omit for Jira Data Center/Server (uses Bearer PAT auth instead)

    A Jira error reaches callers only as what failed and its HTTP status; the response itself is logged, because
    it can carry the body and headers of whatever service answered at ``base_url``.
    """

    creates_issues = True

    def _build_client(self) -> JIRA:
        """
        Return an authenticated jira.JIRA client.

        Jira Cloud API tokens (ATATT…) require Basic auth with email+token.
        Jira Data Center PATs use Bearer token auth (no email needed).
        """
        server = (self.provider.base_url or "").rstrip("/")
        if not server:
            msg = "WorkItemProvider.base_url must be set for JIRA providers"
            raise WorkItemSyncError(msg)

        token = (self.provider.api_token or "").strip()
        if not token:
            msg = "WorkItemProvider.api_token must be set for JIRA providers"
            raise WorkItemSyncError(msg)

        email = (self.provider.provider_config or {}).get("jira_email", "").strip()

        # Jira Cloud: API token requires Basic auth (email + token); Data Center/Server: PAT uses Bearer auth.
        auth = {"basic_auth": (email, token)} if email else {"token_auth": token}
        try:
            return GuardedJira(server, proxy_url=self.proxy_url, **auth)
        except _JIRA_FAILURES as exc:
            msg = "Jira did not accept the connection"
            raise self._error(msg, exc) from exc

    @cached_property
    def _client(self) -> JIRA:
        """The backend's authenticated client, built on first use."""
        return self._build_client()

    def _error(self, what: str, exc: JIRAError | requests.RequestException) -> WorkItemSyncError:
        """The sync error naming only what failed and its HTTP status; the response itself goes to the log."""
        logger.warning("%s (provider %s): %s", what, self.provider.pk, exc)
        return WorkItemSyncError.for_status(what, getattr(exc, "status_code", None))

    def validate_credentials(self) -> bool:
        try:
            self._client.myself()
        except (WorkItemSyncError, Exception):
            logger.debug("Jira credential validation failed for provider %s", self.provider.pk, exc_info=True)
            return False
        else:
            return True

    def fetch_issue_status(self, link: WorkItemLink) -> RemoteIssueInfo:
        issue_key = (link.external_id or link.external_key or "").strip()
        try:
            issue = self._client.issue(issue_key, fields="summary,status")
        except _JIRA_FAILURES as exc:
            msg = f"Jira issue '{issue_key}' is not available"
            raise self._error(msg, exc) from exc

        status_name: str = issue.fields.status.name
        category_key: str = issue.fields.status.statusCategory.key
        status_category = _JIRA_CATEGORY_MAP.get(category_key, WorkItemStatusCategory.UNKNOWN)

        return RemoteIssueInfo(
            raw_status=status_name,
            status_category=status_category,
            title=issue.fields.summary or "",
            external_url=issue.permalink(),
        )

    def issue_types(self, project_key: str) -> dict[str, str]:
        try:
            issue_types = self._client.issue_types_for_project(project_key)
        except _JIRA_FAILURES as exc:
            msg = f"Jira project '{project_key}' is not available"
            raise self._error(msg, exc) from exc
        return {issue_type.name: issue_type.id for issue_type in issue_types}

    def issue_type_fields(self, project_key: str, issue_type_id: str) -> IssueTypeFields:
        """
        Read from the per-issue-type create metadata, which Jira Cloud and Data Center 8.4+ both serve.

        The client library's own wrapper refuses Cloud, so the resource is fetched through its generic ``find``.
        Cloud names a page's items ``fields``, Data Center ``values``.
        """
        allowed: dict[str, list[str]] = {}
        read = 0
        while True:
            resource = f"issue/createmeta/{{0}}/issuetypes/{{1}}?startAt={read}&maxResults={_CREATE_FIELDS_PAGE_SIZE}"
            try:
                page = self._client.find(resource, (project_key, issue_type_id)).raw
            except _JIRA_FAILURES as exc:
                msg = f"Jira create metadata of project '{project_key}' is not available"
                raise self._error(msg, exc) from exc
            items = page.get("fields", page.get("values", []))
            for item in items:
                allowed[item["fieldId"]] = [value["name"] for value in item.get("allowedValues", []) if "name" in value]
            read += len(items)
            if not items or read >= page.get("total", read):
                break
        priorities = allowed.get(_PRIORITY_FIELD)
        return IssueTypeFields(
            settable=frozenset(allowed),
            priorities=tuple(priorities) if priorities is not None else None,
        )

    def create_issue(self, project_key: str, issue_type: str, draft: IssueDraft, fields: IssueTypeFields) -> RemoteIssueRef:
        issue_fields = prepare_jira_issue_fields(
            project_key,
            issue_type,
            draft.summary,
            draft.description,
            labels=list(draft.labels),
            priority_name=draft.priority,
            issuetype_fields=list(fields.settable),
        )
        try:
            issue = self._client.create_issue(fields=issue_fields)
        except _JIRA_FAILURES as exc:
            msg = f"Jira refused the issue in '{project_key}'"
            raise self._error(msg, exc) from exc
        return _issue_ref(issue)

    def find_issues_by_marker(self, project_key: str, markers: Sequence[str]) -> dict[str, RemoteIssueRef]:
        if not markers:
            return {}
        phrases = " OR ".join(f'text ~ "\\"{_jql_escape(marker)}\\""' for marker in markers)
        jql = f'project = "{_jql_escape(project_key)}" AND ({phrases})'
        try:
            issues = self._client.search_issues(jql, maxResults=False, fields="description")
        except _JIRA_FAILURES as exc:
            msg = f"Jira search in '{project_key}' failed"
            raise self._error(msg, exc) from exc
        wanted = set(markers)
        found: dict[str, RemoteIssueRef] = {}
        for issue in issues:
            description = issue.fields.description if isinstance(issue.fields.description, str) else ""
            for line in description.splitlines():
                marker = line.strip()
                if marker in wanted and marker not in found:
                    found[marker] = _issue_ref(issue)
        return found


def _issue_ref(issue: Issue) -> RemoteIssueRef:
    return RemoteIssueRef(external_id=str(issue.id), external_key=issue.key, external_url=issue.permalink())


def _jql_escape(value: str) -> str:
    """Escape ``value`` for use inside a double-quoted JQL string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')
