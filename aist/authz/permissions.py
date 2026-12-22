"""
Platform administrator access and DRF internal endpoint permissions.

``IsInternalService`` gates callback/internal endpoints (AI triage callbacks,
pipeline source-info) that are driven by the platform's own service principal —
the superuser ``aist-service`` account whose stock DRF ``Token`` is minted by
``bootstrap_service_token`` from ``AIST_SERVICE_TOKEN``. Callers "just use the
superuser token" (session or stock ``Token``); a scoped ``aistpat_`` personal
access token is NEVER an internal-service principal and is rejected outright, so
a rank-and-file token can never reach these endpoints even if its owner is a
superuser.
"""
from __future__ import annotations

from django.core.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from aist.authentication import header_carries_scoped_token
from aist.models.access import TokenAuthority


def is_administrator(actor):
    """Platform access requires an active superuser outside any personal token scope."""
    return bool(
        actor and actor.is_authenticated and actor.is_active and actor.is_superuser
        and TokenAuthority.for_user(actor) is None,
    )


def require_administrator(actor):
    if not is_administrator(actor):
        msg = "Only a platform administrator can manage this access."
        raise PermissionDenied(msg)


class IsPlatformAdministrator(BasePermission):

    """Allow only a superuser authenticated by session/stock token, never a scoped PAT."""

    message = "This endpoint is restricted to platform administrators."

    def has_permission(self, request, view) -> bool:
        # A scoped aistpat_ token is disqualified regardless of its owner's rights.
        if header_carries_scoped_token(request):
            return False
        return is_administrator(request.user)


class IsInternalService(IsPlatformAdministrator):

    """The internal service principal is the platform's superuser service account."""

    message = "This endpoint is restricted to the internal service principal."
