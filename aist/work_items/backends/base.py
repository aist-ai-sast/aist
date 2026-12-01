from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import requests

from aist.models.organizations import resolve_bound_vpn

if TYPE_CHECKING:
    from collections.abc import Sequence

    from aist.models import WorkItemLink, WorkItemProvider


@dataclass(frozen=True)
class IssueDraft:

    """A ticket to file; ``priority`` is the name of one of the tracker's priorities, or None for its default."""

    summary: str
    description: str
    priority: str | None
    labels: tuple[str, ...]


@dataclass(frozen=True)
class IssueTypeFields:

    """What a new issue of one type may set: the tracker ids of its settable fields, and its priorities or None."""

    settable: frozenset[str]
    priorities: tuple[str, ...] | None


@dataclass(frozen=True)
class RemoteIssueRef:

    """Identity of an issue in the tracker."""

    external_id: str
    external_key: str
    external_url: str


@dataclass
class RemoteIssueInfo:

    """Normalised issue information returned by any backend."""

    raw_status: str
    # One of WorkItemStatusCategory values: OPEN / IN_PROGRESS / DONE / CANCELLED / UNKNOWN
    status_category: str
    title: str
    external_url: str = ""
    # Extra backend-specific fields (e.g. assignee, priority) — not stored, just for reference
    extra: dict = field(default_factory=dict)


class WorkItemBackend(ABC):

    """
    Abstract base for all external issue-tracker integrations.

    Concrete subclasses register themselves via ``@register_backend(provider_type)``
    and are picked up automatically when the ``aist.work_items.backends`` package
    is imported.

    Credentials and config are taken from ``self.provider`` at runtime so that
    the same class handles both cloud and self-hosted variants of a tracker.
    """

    def __init__(self, provider: WorkItemProvider, proxy_url: str | None = None) -> None:
        self.provider = provider
        self.proxy_url = proxy_url

    def _proxies(self) -> dict | None:
        """Return a requests-compatible proxies dict, or None when no proxy is set."""
        if not self.proxy_url:
            return None
        return {"http": self.proxy_url, "https": self.proxy_url}

    def _make_proxied_session(self) -> requests.Session:
        """Return a requests.Session pre-configured with the proxy (if any)."""
        session = requests.Session()
        proxies = self._proxies()
        if proxies:
            session.proxies.update(proxies)
        return session

    @contextmanager
    def scoped_context(self, execution_id: str):
        """
        Context manager — yield self with proxy_url set if provider.vpn_integration
        may route the provider organization's traffic.

        Must run in a Celery worker (Docker socket access required for VPN sidecar).
        When no VPN is configured, yields self with proxy_url=None.
        """
        from aist.utils.vpn import vpn_sidecar_context  # noqa: PLC0415
        vpn_resolved = resolve_bound_vpn(self.provider.vpn_integration, organization_id=self.provider.organization_id)
        with vpn_sidecar_context(vpn_resolved, execution_id=execution_id) as (_, proxy_url):
            self.proxy_url = proxy_url
            yield self

    @abstractmethod
    def validate_credentials(self) -> bool:
        """Return True if the stored credentials are valid, False otherwise."""

    @abstractmethod
    def fetch_issue_status(self, link: WorkItemLink) -> RemoteIssueInfo:
        """
        Fetch current status for the given WorkItemLink from the tracker.

        Backends may use ``link.external_id``, ``link.external_key``,
        or ``link.external_url`` depending on what makes most sense for
        the tracker (e.g. GitHub parses owner/repo from the URL).

        Raises ``WorkItemSyncError`` on transport / auth failures.
        """

    # Backends that file new issues set this and implement issue_types, issue_type_fields, create_issue and
    # find_issues_by_marker. Each raises ``WorkItemSyncError`` when the tracker refuses the call.
    creates_issues = False

    def issue_types(self, project_key: str) -> dict[str, str]:
        """The issue types ``project_key`` accepts, as name → tracker id."""
        raise NotImplementedError

    def issue_type_fields(self, project_key: str, issue_type_id: str) -> IssueTypeFields:
        """What a new issue of the type with tracker id ``issue_type_id`` may set in ``project_key``."""
        raise NotImplementedError

    def create_issue(self, project_key: str, issue_type: str, draft: IssueDraft, fields: IssueTypeFields) -> RemoteIssueRef:
        """File ``draft`` as an ``issue_type`` in ``project_key``, setting only the optional fields ``fields`` allows."""
        raise NotImplementedError

    def find_issues_by_marker(self, project_key: str, markers: Sequence[str]) -> dict[str, RemoteIssueRef]:
        """Return, per marker, an issue of ``project_key`` whose description has a line equal to that marker."""
        raise NotImplementedError


class WorkItemSyncError(Exception):

    """Raised when a backend cannot fetch issue status (network, auth, not-found…)."""
