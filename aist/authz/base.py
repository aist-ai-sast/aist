"""
The single sanctioned base for every AIST API endpoint.

The enforcement lives in ``AISTAuthzMixin`` so it composes with either a plain
``APIView`` (``AISTAPIView``, the common case) or a DRF ``generics.*`` view
(``class X(AISTAuthzMixin, generics.ListAPIView)``). Either way the mixin turns
authorization from an opt-in convention into an enforced-by-construction contract:

- Every concrete subclass MUST declare ``authz`` (a ``ResourcePolicy`` or the
  ``PUBLIC``/``INTERNAL_SERVICE``/``PLATFORM_ADMIN`` marker). A missing/invalid declaration raises
  ``ImproperlyConfigured`` **at import time**, so an unscoped endpoint cannot even
  be loaded, let alone shipped. Intermediate (non-routed) bases opt out with
  ``class Base(AISTAPIView, abstract=True)``.
- Object resolution goes through the ONE resolver ``self.resolve(...)``, which
  derives the org-scoped getter + required permission from the declared policy and
  the HTTP method — no per-view ``get_object_or_404(Model, ...)`` on org-owned data.
- ``INTERNAL_SERVICE`` endpoints get ``IsInternalService`` and platform-administrator
  declarations (``PLATFORM_ADMIN`` or ``audience=PLATFORM_ADMIN``) get
  ``IsPlatformAdministrator`` unconditionally; a subclass may not weaken either. Other ``PUBLIC``/``ResourcePolicy``
  views default to ``IsAuthenticated`` and may still set ``AllowAny`` (e.g. login).

Deliberately self-contained (no ``aist.api`` import) to avoid an import cycle with
the view modules that import this base.
"""
from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from aist.authz.permissions import IsInternalService, IsPlatformAdministrator
from aist.authz.policy import (
    INTERNAL_SERVICE,
    Action,
    ResourcePolicy,
    is_platform_admin_authz,
    is_valid_authz,
    queryset_for_action,
)


class AISTAuthzMixin:

    """Authorization enforcement + the sole object resolver. See module docstring."""

    permission_classes = [IsAuthenticated]

    # Subclasses MUST override with a ResourcePolicy / PUBLIC / INTERNAL_SERVICE.
    authz: object = None

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if abstract:
            return
        authz = getattr(cls, "authz", None)
        if not is_valid_authz(authz):
            msg = (
                f"{cls.__module__}.{cls.__qualname__} must declare a valid `authz` "
                "(ResourcePolicy, PUBLIC, INTERNAL_SERVICE or PLATFORM_ADMIN). Undeclared AIST "
                "endpoints are forbidden — see aist/authz/policy.py."
            )
            raise ImproperlyConfigured(msg)
        if authz is INTERNAL_SERVICE:
            cls._enforce_permission(IsInternalService, "authz=INTERNAL_SERVICE")
        elif is_platform_admin_authz(authz):
            cls._enforce_permission(IsPlatformAdministrator, "a platform-administrator authz")

    @classmethod
    def _enforce_permission(cls, permission, declaration: str) -> None:
        # A subclass must NOT weaken an enforced permission by declaring its own
        # permission_classes — that would silently reopen the endpoint, so it is a
        # loud import-time error rather than a quietly-honored override.
        if "permission_classes" in cls.__dict__:
            msg = (
                f"{cls.__module__}.{cls.__qualname__} declares {declaration} and must NOT "
                f"set its own permission_classes; {permission.__name__} is enforced by the base."
            )
            raise ImproperlyConfigured(msg)
        cls.permission_classes = [permission]

    def resolve(self, *, action: Action | None = None, resource=None, **lookup):
        """
        Fetch a single org-owned object for this request, tenant-scoped.

        Picks the getter + permission from ``self.authz`` and the request method
        (safe method → read action, else write action). 404s on a cross-tenant or
        unknown identifier — the sole sanctioned object lookup for AIST resources.
        """
        if not isinstance(self.authz, ResourcePolicy):
            msg = "resolve() requires a ResourcePolicy `authz`; this view has none."
            raise ImproperlyConfigured(msg)
        queryset = self.authorized_queryset(action=action, resource=resource)
        return get_object_or_404(queryset, **lookup)

    def authorized_queryset(self, *, action: Action | None = None, resource=None):
        """Return a tenant-scoped queryset using only named, centrally mapped actions."""
        if not isinstance(self.authz, ResourcePolicy):
            msg = "authorized_queryset_for_request() requires a ResourcePolicy `authz`."
            raise ImproperlyConfigured(msg)
        try:
            return queryset_for_action(
                resource=resource or self.authz.resource,
                action=action or self.authz.action_for(self.request.method),
                user=self.request.user,
            )
        except KeyError as exc:
            raise ImproperlyConfigured(str(exc)) from exc

    def authorized_queryset_for_request(self):
        """Backward-compatible spelling used by the first migration batch."""
        return self.authorized_queryset()


class AISTAPIView(AISTAuthzMixin, APIView, abstract=True):

    """Enforced base for plain (non-generics) AIST endpoints."""
