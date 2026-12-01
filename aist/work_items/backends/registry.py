from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator

    from aist.models import WorkItemProvider
    from aist.work_items.backends.base import WorkItemBackend

_BACKENDS: dict[str, type] = {}


def register_backend(provider_type: str):
    """
    Class decorator that registers a ``WorkItemBackend`` subclass for a provider type.

    Usage::

        @register_backend("JIRA")
        class JiraBackend(WorkItemBackend):
            ...
    """

    def decorator(cls: type) -> type:
        _BACKENDS[provider_type] = cls
        return cls

    return decorator


def get_backend(provider: WorkItemProvider, proxy_url: str | None = None) -> WorkItemBackend:
    """
    Return an instantiated backend for *provider*.

    Raises ``NotImplementedError`` when no backend is registered for the
    provider type (e.g. GENERIC providers have no sync backend).
    """
    cls = _BACKENDS.get(provider.provider_type)
    if cls is None:
        msg = f"No sync backend registered for provider type '{provider.provider_type}'"
        raise NotImplementedError(msg)
    return cls(provider, proxy_url=proxy_url)


@contextmanager
def tracker_session(provider: WorkItemProvider, label: str) -> Generator[WorkItemBackend]:
    """
    The provider's backend, reaching the tracker through the provider's VPN when one is bound.

    ``label`` names the session's VPN execution, which gets a unique suffix.
    """
    with get_backend(provider).scoped_context(execution_id=f"{label}-{uuid.uuid4().hex[:8]}") as backend:
        yield backend


def has_backend(provider_type: str) -> bool:
    """Return True if a sync backend exists for the given provider type."""
    return provider_type in _BACKENDS


def creates_issues(provider_type: str) -> bool:
    """Return True if the provider type's backend can file new issues."""
    return provider_type in issue_creating_types()


def issue_creating_types() -> list[str]:
    """The provider types whose backend can file new issues."""
    return [provider_type for provider_type, cls in _BACKENDS.items() if cls.creates_issues]
