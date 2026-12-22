"""
Central AIST authorization layer.

Import the public surface from here:

    from aist.authz import AISTAPIView, ResourcePolicy, Action, PUBLIC, INTERNAL_SERVICE
"""
from __future__ import annotations

from aist.authz.base import AISTAPIView, AISTAuthzMixin
from aist.authz.permissions import IsInternalService, IsPlatformAdministrator
from aist.authz.policy import (
    ACTION_PERMISSIONS,
    INTERNAL_SERVICE,
    PLATFORM_ADMIN,
    PUBLIC,
    RESOURCE_GETTERS,
    Action,
    Audience,
    ResourcePolicy,
    is_platform_admin_authz,
    is_valid_authz,
    manageable_integration_types,
    overridable_integration_types,
    queryset_for_action,
    require_manageable_integration_type,
    require_overridable_integration_type,
)

__all__ = [
    "ACTION_PERMISSIONS",
    "INTERNAL_SERVICE",
    "PLATFORM_ADMIN",
    "PUBLIC",
    "RESOURCE_GETTERS",
    "AISTAPIView",
    "AISTAuthzMixin",
    "Action",
    "Audience",
    "IsInternalService",
    "IsPlatformAdministrator",
    "ResourcePolicy",
    "is_platform_admin_authz",
    "is_valid_authz",
    "manageable_integration_types",
    "overridable_integration_types",
    "queryset_for_action",
    "require_manageable_integration_type",
    "require_overridable_integration_type",
]
