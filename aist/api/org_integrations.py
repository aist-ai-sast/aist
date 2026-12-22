from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from celery import states
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_field
from rest_framework import serializers, status
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from aist.api.common import VpnLinkField
from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import (
    Action,
    AISTAPIView,
    ResourcePolicy,
    queryset_for_action,
    require_manageable_integration_type,
    require_overridable_integration_type,
)
from aist.authz.policy import ResourceActions
from aist.execution.observability import AuditContext, audit_event
from aist.integrations.build_env import build_env_name_violation
from aist.integrations.claude import validate_claude_secret_format
from aist.integrations.dast_capability_sync import SYNC_STATUS_STALLED, reported_sync_status
from aist.integrations.dast_config import DastConfigError, DastIntegrationConfig
from aist.integrations.dast_validation import (
    mark_vpn_linked_dast_validations_pending,
    schedule_dast_validation,
)
from aist.integrations.google import validate_google_credentials
from aist.integrations.vpn import KEY_BLOCK_FIELDS, split_ovpn_pem_blocks
from aist.models import (
    AISTProject,
    DastCapabilitySyncStatus,
    DastIntegrationValidationState,
    IntegrationConnectionError,
    IntegrationDestinationError,
    Organization,
    OrgIntegration,
    OrgIntegrationBuildEnvVar,
    OrgIntegrationType,
    OrgIntegrationVPNSecret,
    ProjectIntegrationOverride,
    TlsKeyType,
)
from aist.services.dast_integration_lifecycle import DastIntegrationLifecycleError, delete_dast_integration
from aist.task_reports import (
    VALIDATION_FAILED,
    TaskPurpose,
    TaskStatus,
    TaskSubject,
    ValidationOutcome,
    read_task_report,
)
from aist.tasks.validate import validate_integration

if TYPE_CHECKING:
    from collections.abc import Callable

# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

# The VPN secret fields that authenticate the client to a server.
_VPN_CREDENTIAL_FIELDS = ("vpn_password", "client_key", "tls_auth_key")
# The VPN secret fields that decide which server, proxy and certificate the credentials are presented to.
_VPN_SERVER_IDENTITY_FIELDS = ("ovpn_content", "ca_cert", "client_cert", "client_key", "tls_auth_key", "tls_key_type")


class OrgIntegrationVPNSecretSerializer(serializers.ModelSerializer):

    """
    Serializer for OrgIntegrationVPNSecret.
    All credential fields are write-only; only boolean presence indicators are readable.
    On PATCH, fields not present in the request body are preserved unchanged.
    """

    ovpn_content = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        style={"input_type": "password"},
        help_text="Full .ovpn file content (inline <ca>/<cert>/<key> blocks supported).",
    )
    ca_cert = serializers.CharField(write_only=True, required=False, allow_blank=True)
    client_cert = serializers.CharField(write_only=True, required=False, allow_blank=True)
    client_key = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        style={"input_type": "password"},
    )
    tls_auth_key = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        style={"input_type": "password"},
    )
    vpn_username = serializers.CharField(write_only=True, required=False, allow_blank=True)
    vpn_password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        style={"input_type": "password"},
    )
    # Not sensitive: the inline block the TLS key belongs in. An uploaded .ovpn sets it from its own
    # tag (see validate); a PATCH may correct it.
    tls_key_type = serializers.ChoiceField(choices=TlsKeyType.choices, required=False)
    has_ovpn_content = serializers.SerializerMethodField()
    has_client_cert = serializers.SerializerMethodField()
    has_client_key = serializers.SerializerMethodField()
    has_username = serializers.SerializerMethodField()

    def get_has_ovpn_content(self, obj) -> bool:
        return bool(obj.ovpn_content)

    def get_has_client_cert(self, obj) -> bool:
        return bool(obj.client_cert)

    def get_has_client_key(self, obj) -> bool:
        return bool(obj.client_key)

    def get_has_username(self, obj) -> bool:
        return bool(obj.vpn_username)

    def validate(self, attrs):
        ovpn = attrs.get("ovpn_content", "")
        if ovpn:
            cleaned, extracted = split_ovpn_pem_blocks(ovpn)
            attrs["ovpn_content"] = cleaned
            # Populate separate cert fields from the inline blocks only when
            # the caller has not explicitly supplied those fields themselves.
            # Fields absent from the request are not present in attrs at all
            # (DRF omits them during to_internal_value for optional fields).
            # tls_key_type is always overwritten from the parsed file — it must
            # reflect the actual tag (<tls-auth> vs <tls-crypt>) found in the
            # uploaded .ovpn regardless of any previously stored value.
            for field, value in extracted.items():
                if field not in attrs or field == "tls_key_type":
                    attrs[field] = value
        self._require_credentials_for_identity_change(attrs)
        return attrs

    def _require_credentials_for_identity_change(self, attrs):
        """A new profile, certificate or key needs every stored credential entered again, never reused."""
        stored = self.instance
        if stored is None:
            return
        if not any(field in attrs and attrs[field] != getattr(stored, field) for field in _VPN_SERVER_IDENTITY_FIELDS):
            return
        stored_credentials = [field for field in _VPN_CREDENTIAL_FIELDS if getattr(stored, field)]
        missing = [field for field in stored_credentials if not attrs.get(field)]
        if missing:
            raise serializers.ValidationError(
                dict.fromkeys(missing, "A new VPN profile, certificate or key needs this credential entered again."),
            )

    def update(self, instance, validated_data):
        # On PATCH: preserve fields not explicitly provided in the request body,
        # EXCEPT for fields derived from ovpn_content when it was uploaded —
        # those must be saved together with the new ovpn_content.
        ovpn_provided = "ovpn_content" in self.initial_data
        # Fields extracted from ovpn_content during validate():
        ovpn_derived = KEY_BLOCK_FIELDS | {"tls_key_type"}
        secret_fields = (
            "ovpn_content",
            "ca_cert",
            "client_cert",
            "client_key",
            "tls_auth_key",
            "tls_key_type",
            "vpn_username",
            "vpn_password",
        )
        for field in secret_fields:
            if field not in self.initial_data:
                # Keep derived fields when they came from a freshly uploaded ovpn_content.
                if ovpn_provided and field in ovpn_derived:
                    continue
                validated_data.pop(field, None)
        return super().update(instance, validated_data)

    class Meta:
        model = OrgIntegrationVPNSecret
        fields = [
            "ovpn_content",
            "ca_cert",
            "client_cert",
            "client_key",
            "tls_auth_key",
            "tls_key_type",
            "vpn_username",
            "vpn_password",
            "has_ovpn_content",
            "has_client_cert",
            "has_client_key",
            "has_username",
        ]


class BuildEnvVarSerializer(serializers.ModelSerializer):

    """One build-environment variable. ``value`` is write-only; omitting it keeps the stored value."""

    has_value = serializers.SerializerMethodField()

    class Meta:
        model = OrgIntegrationBuildEnvVar
        fields = ["name", "value", "has_value"]
        extra_kwargs = {
            "value": {
                "write_only": True,
                "required": False,
                "trim_whitespace": False,
                "style": {"input_type": "password"},
            },
        }

    def get_has_value(self, obj) -> bool:
        return bool(obj.value)

    def validate_name(self, value: str) -> str:
        violation = build_env_name_violation(value)
        if violation is not None:
            msg = f"{value} {violation.value}."
            raise serializers.ValidationError(msg)
        return value

    def validate_value(self, value: str) -> str:
        if "\n" in value or "\r" in value:
            msg = "A value cannot contain a line break."
            raise serializers.ValidationError(msg)
        return value


class DastIntegrationStateSerializer(serializers.Serializer):

    validation_state = serializers.CharField()
    validation_error_code = serializers.CharField(allow_blank=True)
    contract_version = serializers.CharField(allow_blank=True)
    validated_at = serializers.DateTimeField(allow_null=True)
    capabilities_etag = serializers.CharField(allow_blank=True)
    capabilities_synced_at = serializers.DateTimeField(allow_null=True)
    sync_error_code = serializers.CharField(allow_blank=True)
    sync_status = serializers.ChoiceField(
        choices=[*DastCapabilitySyncStatus.values, SYNC_STATUS_STALLED],
        help_text="Lifecycle of the latest catalog synchronization; STALLED once an in-flight sync is presumed lost.",
    )


@dataclass(frozen=True, slots=True)
class _IntegrationTypeSpec:

    """
    The rules one integration type adds to the fields every integration shares.

    Each hook is an ``OrgIntegrationSerializer`` method called with the serializer as its first argument.
    """

    # Writable nested field only this type accepts and shows.
    nested: str | None = None
    # Error raised when another type writes ``nested``; None ignores that write.
    foreign_nested_error: str | None = None
    # Read-only fields only this type shows.
    read_fields: frozenset[str] = frozenset()
    # Whether this type's requests may route through a VPN integration.
    vpn_routable: bool = True
    # Raises ValidationError for attrs this type refuses; may canonicalize attrs in place.
    validate_attrs: Callable[[OrgIntegrationSerializer, dict], None] | None = None
    # Adjusts the response data of an integration of this type in place.
    represent: Callable[[OrgIntegrationSerializer, OrgIntegration, dict], None] | None = None
    # Called with the nested write (None when absent) after the integration is created.
    after_create: Callable[[OrgIntegrationSerializer, OrgIntegration, Any], None] | None = None
    # Taken before an update and passed to ``after_update`` with the nested write.
    snapshot: Callable[[OrgIntegrationSerializer, OrgIntegration], Any] | None = None
    after_update: Callable[[OrgIntegrationSerializer, OrgIntegration, Any, Any], None] | None = None

    @property
    def shown_fields(self) -> frozenset[str]:
        return self.read_fields | ({self.nested} if self.nested else frozenset())


class OrgIntegrationSerializer(serializers.ModelSerializer):

    """Full serializer for creating / updating org integrations. secret is write-only."""

    secret = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        default="",
        help_text="API token / password. Omit to leave unchanged on PATCH.",
        style={"input_type": "password"},
    )
    has_secret = serializers.SerializerMethodField(
        help_text="True when a secret is stored (value is never returned).",
    )
    integration_type_display = serializers.CharField(source="get_integration_type_display", read_only=True)
    # Present in responses only when integration_type == VPN (removed in to_representation otherwise)
    vpn_secret = OrgIntegrationVPNSecretSerializer(required=False)
    # Present only for BUILD_ENV integrations. A write replaces the whole set of variables.
    build_env = BuildEnvVarSerializer(source="build_env_vars", many=True, required=False)
    dast_state = serializers.SerializerMethodField()
    allowed_actions = serializers.SerializerMethodField(
        help_text=(
            "Write actions the caller may take on this integration; a platform-administered row has none "
            "unless the caller is a platform administrator."
        ),
    )

    # VPN routing FK — nullable; not applicable to VPN or BUILD_ENV integrations
    vpn_integration = VpnLinkField(
        allow_null=True,
        required=False,
        help_text=(
            "Optional VPN integration to route requests through. "
            "Must be an active VPN-type integration in the same organization."
        ),
    )

    class Meta:
        model = OrgIntegration
        fields = [
            "id",
            "organization",
            "integration_type",
            "integration_type_display",
            "name",
            "config",
            "secret",
            "has_secret",
            "vpn_secret",
            "build_env",
            "vpn_integration",
            "dast_state",
            "allowed_actions",
            "is_active",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["id", "organization", "created_by", "created", "updated"]

    def get_has_secret(self, obj) -> bool:
        return bool(obj.secret)

    @cached_property
    def _actor_actions(self) -> ResourceActions:
        # Computed when the first row is represented, so a row this request just created is in scope.
        return ResourceActions.org_integrations(self.context["request"].user)

    def get_allowed_actions(self, obj) -> list[str]:
        return self._actor_actions.for_resource(obj.pk)

    @extend_schema_field(DastIntegrationStateSerializer(allow_null=True))
    def get_dast_state(self, obj) -> dict | None:
        state = getattr(obj, "dast_state", None)
        if state is None:
            return None
        return {
            "validation_state": state.validation_state,
            "validation_error_code": state.validation_error_code,
            "contract_version": state.contract_version,
            "validated_at": state.validated_at,
            "capabilities_etag": state.capabilities_etag,
            "capabilities_synced_at": state.capabilities_synced_at,
            "sync_error_code": state.sync_error_code,
            "sync_status": reported_sync_status(state),
        }

    def validate(self, attrs):
        # Application-level guards specific to integration_type. Centralised
        # here so the view stays a thin dispatcher and DB constraints are
        # never exposed as 500s to API clients.
        if self.instance is not None and attrs.get("integration_type", self.instance.integration_type) != (
            self.instance.integration_type
        ):
            raise serializers.ValidationError({"integration_type": "The type of an existing integration cannot change."})
        itype = attrs.get("integration_type") or (
            self.instance.integration_type if self.instance is not None else None
        )
        if self.instance is None:
            require_manageable_integration_type(self.context["request"].user, itype)
        spec = _spec_for(itype)
        self._apply_connection(attrs, itype)
        if spec.validate_attrs is not None:
            spec.validate_attrs(self, attrs)
        for owner in _INTEGRATION_TYPE_SPECS.values():
            if (
                owner.foreign_nested_error is not None
                and owner.nested != spec.nested
                and self.fields[owner.nested].source in attrs
            ):
                raise serializers.ValidationError({owner.nested: owner.foreign_nested_error})
        organization = self.context.get("organization")
        name = attrs.get("name") or (self.instance.name if self.instance is not None else None)
        if organization is not None and itype and name:
            duplicate = OrgIntegration.objects.filter(
                organization=organization,
                integration_type=itype,
                name=name,
            )
            if self.instance is not None:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                raise serializers.ValidationError({"name": "An integration with this name and type already exists."})
        return super().validate(attrs)

    def _effective_config(self, attrs):
        """
        Merge in-flight ``attrs['config']`` with the existing instance's config on a PATCH
        that doesn't touch config — the single place every per-type validator resolves "the
        config this save will actually end up with" from, instead of each repeating the
        attrs-vs-instance fallback itself.
        """
        config = attrs.get("config")
        if config is None and self.instance is not None:
            config = self.instance.config or {}
        return config or {}

    def _require_config_key(self, attrs, key, message):
        """
        Raise unless ``config[key]`` (post-save, per ``_effective_config``) is a non-empty
        string — the shared shape behind Gerrit's username, Gitea's base_url, and DAST's
        gateway_url requirements.
        """
        value = self._effective_config(attrs).get(key)
        if not isinstance(value, str) or not value.strip():
            raise serializers.ValidationError({"config": message})

    def _validate_gerrit_attrs(self, attrs):
        """Gerrit needs an HTTP username (in config) alongside the HTTP password (secret)."""
        self._require_config_key(attrs, "username", "Gerrit integration requires a 'username' in config.")

    def _validate_google_attrs(self, attrs):
        secret = attrs.get("secret", self.instance.secret if self.instance else "")
        try:
            validate_google_credentials(self._effective_config(attrs), secret)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict) from exc
        if attrs.get("vpn_integration") is not None:
            raise serializers.ValidationError({"vpn_integration": "Google Auth does not use a project VPN."})
        org = self.context.get("organization") or (self.instance.organization if self.instance else None)
        if org is not None:
            conflicting = org.integrations.filter(integration_type=OrgIntegrationType.GOOGLE_AUTH)
            if self.instance:
                conflicting = conflicting.exclude(pk=self.instance.pk)
            if conflicting.exists():
                raise serializers.ValidationError({"integration_type": "This organization already has a Google Auth integration. Edit that integration."})

    def _apply_connection(self, attrs, itype):
        """
        Settle the config, secret and VPN route this request leaves the integration with.

        :meth:`OrgIntegration.apply_connection` owns the rule; ``attrs`` then carries the config
        and the secret to store. A secret absent from the request keeps the stored one.
        """
        if itype is None:
            return
        current = self.instance
        candidate = OrgIntegration(
            pk=current.pk if current else None,
            integration_type=itype,
            config=current.config if current else {},
            secret=current.secret if current else "",
            vpn_integration_id=current.vpn_integration_id if current else None,
        )
        secret = attrs.get("secret") if current is None or "secret" in self.initial_data else None
        vpn = attrs.get("vpn_integration", candidate.vpn_integration)
        try:
            candidate.apply_connection(
                attrs.get("config", candidate.config), secret, vpn_integration_id=vpn.pk if vpn else None,
            )
        except IntegrationDestinationError as exc:
            raise serializers.ValidationError({"config": str(exc)}) from exc
        except IntegrationConnectionError as exc:
            raise serializers.ValidationError({"secret": str(exc)}) from exc
        attrs["config"] = candidate.config
        attrs["secret"] = candidate.secret

    def _validate_gitea_attrs(self, attrs):
        """Gitea is always self-hosted — there is no public default like gitlab.com."""
        self._require_config_key(attrs, "base_url", "Gitea integration requires a 'base_url' in config.")

    def _validate_dast_attrs(self, attrs):
        """Validate and canonicalize the complete versioned DAST connection snapshot."""
        try:
            config = DastIntegrationConfig.from_snapshot(self._effective_config(attrs))
        except DastConfigError as exc:
            raise serializers.ValidationError({"config": str(exc)}) from exc
        attrs["config"] = config.to_snapshot()

    def _validate_build_env_attrs(self, attrs):
        """Variables carry the credentials: no secret or VPN route, unique names, a value for every new name."""
        if attrs.get("secret"):
            raise serializers.ValidationError({"secret": "A build environment integration keeps its values in variables."})
        if attrs.get("vpn_integration") is not None:
            raise serializers.ValidationError({"vpn_integration": "A build environment integration has no network route."})
        variables = attrs.get("build_env_vars")
        if variables is None:
            return
        stored = set(self.instance.build_env_vars.values_list("name", flat=True)) if self.instance is not None else set()
        seen: set[str] = set()
        for variable in variables:
            name = variable["name"]
            if name in seen:
                raise serializers.ValidationError({"build_env": f"{name} is listed more than once."})
            seen.add(name)
            if "value" not in variable and name not in stored:
                raise serializers.ValidationError({"build_env": f"{name} needs a value."})

    def _validate_claude_attrs(self, attrs):
        """
        All CLAUDE_CODE-specific create/update guards in one place.

        Delegates format validation to ``aist/integrations/claude.py`` so
        the OAuth-token regex stays in its single source of truth (I1).
        """
        secret = attrs.get("secret")
        if secret is None and self.instance is not None:
            # PATCH without secret → leave existing value alone.
            secret = self.instance.secret
        config = attrs.get("config")
        if config is None and self.instance is not None:
            config = self.instance.config or {}
        config = config or {}
        auth_mode = config.get("auth_mode", "oauth")

        ok, detail = validate_claude_secret_format(secret or "", auth_mode=auth_mode)
        if not ok:
            raise serializers.ValidationError({"secret": detail})

        is_active = attrs.get("is_active")
        if is_active is None:
            is_active = self.instance.is_active if self.instance is not None else True
        if is_active:
            organization = self.context.get("organization")
            organization_id = (
                organization.pk if organization is not None
                else (self.instance.organization_id if self.instance is not None else None)
            )
            if organization_id is not None:
                conflicting = OrgIntegration.objects.filter(
                    organization_id=organization_id,
                    integration_type=OrgIntegrationType.CLAUDE_CODE,
                    is_active=True,
                )
                if self.instance is not None:
                    conflicting = conflicting.exclude(pk=self.instance.pk)
                if conflicting.exists():
                    msg = (
                        "Only one active Claude integration is allowed per organization. "
                        "Deactivate the existing one before creating a new active integration."
                    )
                    raise serializers.ValidationError({"is_active": msg})

    def to_representation(self, instance):
        data = super().to_representation(instance)
        spec = _spec_for(instance.integration_type)
        for field in _TYPE_FIELDS - spec.shown_fields:
            data.pop(field, None)
        if not spec.vpn_routable:
            data.pop("vpn_integration", None)
        if spec.represent is not None:
            spec.represent(self, instance, data)
        return data

    def update(self, instance, validated_data):
        spec = _spec_for(instance.integration_type)
        before = spec.snapshot(self, instance) if spec.snapshot is not None else None
        nested_writes = self._pop_nested_writes(validated_data)
        instance = super().update(instance, validated_data)
        if spec.after_update is not None:
            spec.after_update(self, instance, nested_writes.get(spec.nested), before)
        return instance

    def create(self, validated_data):
        nested_writes = self._pop_nested_writes(validated_data)
        instance = super().create(validated_data)
        spec = _spec_for(instance.integration_type)
        if spec.after_create is not None:
            spec.after_create(self, instance, nested_writes.get(spec.nested))
        return instance

    def _pop_nested_writes(self, validated_data) -> dict[str, Any]:
        """Remove every type-owned nested write from ``validated_data``, keyed by field name."""
        return {
            spec.nested: validated_data.pop(self.fields[spec.nested].source, None)
            for spec in _INTEGRATION_TYPE_SPECS.values()
            if spec.nested is not None
        }

    def _create_vpn_secret(self, instance, vpn_data):
        OrgIntegrationVPNSecret.objects.create(integration=instance, **(vpn_data or {}))
        instance.refresh_from_db()

    def _update_vpn_secret(self, instance, vpn_data, _before):
        """Apply a VPN secret write and mark DAST integrations routed through this VPN for revalidation."""
        if vpn_data is not None:
            vpn_secret, _ = OrgIntegrationVPNSecret.objects.get_or_create(integration=instance)
            vpn_ser = OrgIntegrationVPNSecretSerializer(
                vpn_secret,
                data=vpn_data,
                partial=True,
                context=self.context,
            )
            vpn_ser.is_valid(raise_exception=True)
            vpn_ser.save()
            instance.refresh_from_db()
        if vpn_data is not None or any(field in self.initial_data for field in ("config", "secret", "is_active")):
            mark_vpn_linked_dast_validations_pending(instance)

    def _create_build_env(self, instance, variables):
        if variables is not None:
            instance.replace_build_env({variable["name"]: variable["value"] for variable in variables})

    def _update_build_env(self, instance, variables, _before):
        """Replace the variables; a variable sent without a value keeps its stored value."""
        if variables is not None:
            instance.replace_build_env({variable["name"]: variable.get("value") for variable in variables})

    def _represent_dast(self, instance, data):
        data["config"] = instance.get_dast_config().to_snapshot()

    def _dast_connection(self, instance):
        """What a DAST validation probe depends on."""
        return (instance.config, instance.secret, instance.vpn_integration_id, instance.is_active)

    def _schedule_dast_validation(self, instance, _nested):
        schedule_dast_validation(instance)

    def _revalidate_changed_dast_connection(self, instance, _nested, before):
        if self._dast_connection(instance) != before:
            schedule_dast_validation(instance)


_INTEGRATION_TYPE_SPECS: dict[OrgIntegrationType, _IntegrationTypeSpec] = {
    OrgIntegrationType.GOOGLE_AUTH: _IntegrationTypeSpec(
        vpn_routable=False, validate_attrs=OrgIntegrationSerializer._validate_google_attrs,
    ),
    OrgIntegrationType.VPN: _IntegrationTypeSpec(
        nested="vpn_secret",
        vpn_routable=False,
        after_create=OrgIntegrationSerializer._create_vpn_secret,
        after_update=OrgIntegrationSerializer._update_vpn_secret,
    ),
    OrgIntegrationType.BUILD_ENV: _IntegrationTypeSpec(
        nested="build_env",
        foreign_nested_error="Only a build environment integration has variables.",
        vpn_routable=False,
        validate_attrs=OrgIntegrationSerializer._validate_build_env_attrs,
        after_create=OrgIntegrationSerializer._create_build_env,
        after_update=OrgIntegrationSerializer._update_build_env,
    ),
    OrgIntegrationType.DAST: _IntegrationTypeSpec(
        read_fields=frozenset({"dast_state"}),
        validate_attrs=OrgIntegrationSerializer._validate_dast_attrs,
        represent=OrgIntegrationSerializer._represent_dast,
        after_create=OrgIntegrationSerializer._schedule_dast_validation,
        snapshot=OrgIntegrationSerializer._dast_connection,
        after_update=OrgIntegrationSerializer._revalidate_changed_dast_connection,
    ),
    OrgIntegrationType.CLAUDE_CODE: _IntegrationTypeSpec(validate_attrs=OrgIntegrationSerializer._validate_claude_attrs),
    OrgIntegrationType.GERRIT: _IntegrationTypeSpec(validate_attrs=OrgIntegrationSerializer._validate_gerrit_attrs),
    OrgIntegrationType.GITEA: _IntegrationTypeSpec(validate_attrs=OrgIntegrationSerializer._validate_gitea_attrs),
}
# A type without an entry has only the fields every integration shares.
_GENERIC_SPEC = _IntegrationTypeSpec()
# Fields shown only for the type that owns them.
_TYPE_FIELDS = frozenset().union(*(spec.shown_fields for spec in _INTEGRATION_TYPE_SPECS.values()))


def _integration_conflict_response(exc):
    for constraint, message in (
        ("one_active_dast_integration_per_org", "Only one active DAST integration is allowed per organization."),
        ("one_google_auth_integration_per_org", "Only one Google Auth integration is allowed per organization."),
    ):
        if constraint in str(exc):
            return Response({"detail": message}, status=status.HTTP_409_CONFLICT)
    raise exc


def _spec_for(integration_type: str | None) -> _IntegrationTypeSpec:
    return _INTEGRATION_TYPE_SPECS.get(integration_type, _GENERIC_SPEC)


class ProjectIntegrationOverrideSerializer(serializers.ModelSerializer):

    """Serializer for per-project integration overrides."""

    class Meta:
        model = ProjectIntegrationOverride
        fields = [
            "id",
            "project",
            "integration_type",
            "org_integration",
            "config_override",
            "is_disabled",
        ]
        read_only_fields = ["id", "project", "integration_type"]

    def get_fields(self):
        fields = super().get_fields()
        request, project = self.context.get("request"), self.context.get("project")
        fields["org_integration"].queryset = (
            queryset_for_action(resource=OrgIntegration, action=Action.ORG_MANAGE_READ, user=request.user)
            .filter(organization_id=project.organization_id)
            if request is not None and project is not None
            else OrgIntegration.objects.none()
        )
        return fields

    def validate_org_integration(self, value):
        integration_type = self.instance.integration_type if self.instance is not None else None
        if value is not None and integration_type and value.integration_type != integration_type:
            msg = "Integration type must match the override type."
            raise serializers.ValidationError(msg)
        return value

    def validate_config_override(self, value):
        """A project override never names the system the organization's secret is sent to."""
        integration_type = self.instance.integration_type if self.instance is not None else None
        forbidden = set(OrgIntegrationType(integration_type).connection_fields) if integration_type else set()
        named = sorted(forbidden & set(value or {}))
        if named:
            msg = f"A project override cannot set {', '.join(named)}."
            raise serializers.ValidationError(msg)
        return value


# ---------------------------------------------------------------------------
# Org-level integration views
# ---------------------------------------------------------------------------


class OrgIntegrationListCreateAPI(AISTAPIView):

    """
    GET  /organizations/<org_id>/integrations/   — list integrations for an org
    POST /organizations/<org_id>/integrations/   — create a new integration
    """

    # Org-scoped: managing an org's integrations is Manage_Members for read and write.
    authz = ResourcePolicy(resource=Organization, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="List org integrations",
        parameters=[OpenApiParameter("org_id", int, OpenApiParameter.PATH)],
        responses={200: OrgIntegrationSerializer(many=True)},
    )
    def get(self, request, org_id: int):
        org = self.resolve(pk=org_id)
        qs = org.integrations.prefetch_related("build_env_vars")
        return Response(OrgIntegrationSerializer(qs, many=True, context={"request": request}).data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Create org integration",
        parameters=[OpenApiParameter("org_id", int, OpenApiParameter.PATH)],
        request=OrgIntegrationSerializer,
        responses={
            201: OrgIntegrationSerializer,
            400: OpenApiResponse(description="Validation error"),
            403: OpenApiResponse(description="Forbidden"),
            409: OpenApiResponse(description="An active DAST integration already exists"),
        },
    )
    def post(self, request, org_id: int):
        org = self.resolve(pk=org_id)
        serializer = OrgIntegrationSerializer(
            data=request.data,
            context={"request": request, "organization": org},
        )
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(organization=org, created_by=request.user)
        except IntegrityError as exc:
            return _integration_conflict_response(exc)
        if serializer.instance.integration_type == OrgIntegrationType.DAST:
            audit_event(
                "dast_integration_imported",
                context=AuditContext(
                    organization_id=org.pk,
                    integration_id=serializer.instance.pk,
                    actor_id=request.user.pk,
                ),
            )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class OrgIntegrationDetailAPI(AISTAPIView):

    """
    GET    /integrations/<integration_id>/
    PATCH  /integrations/<integration_id>/
    DELETE /integrations/<integration_id>/
    """

    # Each write here can store a new DAST connection, and storing one schedules a probe of the
    # tenant-supplied gateway URL. Bound how often one actor can drive that; reads stay free.
    throttle_scope = "aist_dast_gateway_probe"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return [SharedScopedRateThrottle()]

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    def _get_integration(self, integration_id: int) -> OrgIntegration:
        return self.resolve(pk=integration_id)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Retrieve an org integration",
        responses={200: OrgIntegrationSerializer},
    )
    def get(self, request, integration_id: int):
        return Response(OrgIntegrationSerializer(self._get_integration(integration_id), context={"request": request}).data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Update an org integration",
        request=OrgIntegrationSerializer,
        responses={
            200: OrgIntegrationSerializer,
            400: OpenApiResponse(description="Validation error"),
            409: OpenApiResponse(description="An active DAST integration already exists"),
        },
    )
    def patch(self, request, integration_id: int):
        integration = self._get_integration(integration_id)
        serializer = OrgIntegrationSerializer(
            integration,
            data=request.data,
            partial=True,
            context={"request": request, "organization": integration.organization},
        )
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError as exc:
            return _integration_conflict_response(exc)
        return Response(serializer.data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Delete an org integration",
        responses={
            204: None,
            409: OpenApiResponse(description="Integration must be disabled or still has active dependencies"),
        },
    )
    def delete(self, request, integration_id: int):
        integration = self._get_integration(integration_id)
        if integration.integration_type == OrgIntegrationType.DAST:
            try:
                delete_dast_integration(integration.pk)
            except DastIntegrationLifecycleError as exc:
                detail = {
                    "INTEGRATION_MUST_BE_DISABLED": "Disable the DAST integration before deleting it.",
                    "EXECUTION_ACTIVE": (
                        "Wait for active DAST launches to finish or cancel them before deleting the integration."
                    ),
                }.get(exc.code.value, "The DAST integration cannot be deleted while dependencies are active.")
                return Response(
                    {
                        "code": exc.code.value,
                        "detail": detail,
                        "dependency_count": exc.dependency_count,
                    },
                    status=status.HTTP_409_CONFLICT,
                )
        else:
            integration.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class OrgIntegrationValidateAPI(AISTAPIView):

    """
    POST /integrations/<integration_id>/validate/

    Dispatches credential validation to a Celery worker (which has Docker socket
    access for VPN-routed checks).  Returns 202 {"task_id": "..."} immediately.
    Poll GET /integrations/<id>/validate/<task_id>/ for the result.
    """

    # Each write here can store a new DAST connection, and storing one schedules a probe of the
    # tenant-supplied gateway URL. Bound how often one actor can drive that; reads stay free.
    throttle_scope = "aist_dast_gateway_probe"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return [SharedScopedRateThrottle()]

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Start async integration credential validation",
        request=None,
        responses={
            202: {"type": "object", "properties": {"task_id": {"type": "string"}}},
        },
    )
    def post(self, request, integration_id: int):
        integration = self.resolve(pk=integration_id)
        if integration.integration_type == OrgIntegrationType.DAST:
            ticket = schedule_dast_validation(integration)
            return Response({"task_id": ticket.task_id}, status=status.HTTP_202_ACCEPTED)
        result = validate_integration.delay(integration.pk)
        return Response({"task_id": result.id}, status=status.HTTP_202_ACCEPTED)


# The validation result of each final DAST validation state.
_DAST_VALIDATION_RESULTS = {
    DastIntegrationValidationState.READY: True,
    DastIntegrationValidationState.INVALID: False,
}


class OrgIntegrationValidateStatusAPI(AISTAPIView):

    """
    GET /integrations/<integration_id>/validate/<task_id>/

    Returns the result of a previously dispatched validation: a Celery task's state, or for a DAST integration its
    validation state. ``done`` is true once ``valid`` is final.
    """

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Poll validation task status",
        parameters=[
            OpenApiParameter("integration_id", int, OpenApiParameter.PATH),
            OpenApiParameter("task_id", str, OpenApiParameter.PATH),
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "state": {"type": "string"},
                    "done": {"type": "boolean"},
                    "valid": {"type": "boolean", "nullable": True},
                    "detail": {"type": "string"},
                },
            },
        },
    )
    def get(self, request, integration_id: int, task_id: str):
        integration = self.resolve(pk=integration_id)
        if integration.integration_type == OrgIntegrationType.DAST:
            dast_state = getattr(integration, "dast_state", None)
            if dast_state is None or dast_state.validation_task_id != task_id:
                return Response(TaskStatus(states.PENDING, ValidationOutcome()).body())
            valid = _DAST_VALIDATION_RESULTS.get(dast_state.validation_state)
            outcome = ValidationOutcome(valid=valid, detail=dast_state.validation_error_code)
            return Response(TaskStatus(dast_state.validation_state, outcome, done=valid is not None).body())
        subject = TaskSubject(purpose=TaskPurpose.INTEGRATION_VALIDATION, object_id=integration.pk)
        return Response(read_task_report(task_id, subject, VALIDATION_FAILED).body())


# ---------------------------------------------------------------------------
# Project-level override views
# ---------------------------------------------------------------------------


class ProjectIntegrationOverrideAPI(AISTAPIView):

    """
    GET    /projects/<project_id>/integration-overrides/
    PUT    /projects/<project_id>/integration-overrides/<type>/   (upsert)
    DELETE /projects/<project_id>/integration-overrides/<type>/
    """

    # G-2: mutating a project's integration override is a project config change
    # (Product_Edit / Maintainer+); reads stay Product_View.
    authz = ResourcePolicy(resource=AISTProject, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    def _get_project(self, project_id: int):
        return self.resolve(pk=project_id)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="List integration overrides for a project",
        parameters=[OpenApiParameter("project_id", int, OpenApiParameter.PATH)],
        responses={200: ProjectIntegrationOverrideSerializer(many=True)},
    )
    def get(self, request, project_id: int):
        project = self._get_project(project_id)
        overrides = ProjectIntegrationOverride.objects.filter(project=project).select_related("org_integration")
        return Response(ProjectIntegrationOverrideSerializer(overrides, many=True).data)


class ProjectIntegrationOverrideDetailAPI(AISTAPIView):

    """
    PUT    /projects/<project_id>/integration-overrides/<integration_type>/
    DELETE /projects/<project_id>/integration-overrides/<integration_type>/
    """

    # Changing a project's integration override is project configuration (Maintainer+); a
    # platform-administered type also needs a platform administrator. Reads stay Product_View.
    authz = ResourcePolicy(resource=AISTProject, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    def _get_project(self, project_id: int):
        return self.resolve(pk=project_id)

    @staticmethod
    def _unknown_type_response(integration_type: str) -> Response | None:
        """The 400 for a type no project may override, or None for one that may be."""
        overridable = OrgIntegrationType.project_overridable()
        if integration_type in overridable:
            return None
        return Response(
            {"integration_type": f"Must be one of {sorted(t.value for t in overridable)}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Upsert project integration override",
        parameters=[
            OpenApiParameter("project_id", int, OpenApiParameter.PATH),
            OpenApiParameter("integration_type", str, OpenApiParameter.PATH),
        ],
        request=ProjectIntegrationOverrideSerializer,
        responses={200: ProjectIntegrationOverrideSerializer, 400: OpenApiResponse(description="Validation error")},
    )
    def put(self, request, project_id: int, integration_type: str):
        if (refused := self._unknown_type_response(integration_type)) is not None:
            return refused
        require_overridable_integration_type(request.user, integration_type)
        project = self._get_project(project_id)
        # A refused body leaves no override row behind.
        with transaction.atomic():
            override, _ = ProjectIntegrationOverride.objects.get_or_create(
                project=project,
                integration_type=integration_type,
            )
            serializer = ProjectIntegrationOverrideSerializer(
                override,
                data=request.data,
                partial=True,
                context={"request": request, "project": project},
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
        return Response(ProjectIntegrationOverrideSerializer(override).data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Delete project integration override",
        parameters=[
            OpenApiParameter("project_id", int, OpenApiParameter.PATH),
            OpenApiParameter("integration_type", str, OpenApiParameter.PATH),
        ],
        responses={204: None, 400: OpenApiResponse(description="Not an overridable integration type")},
    )
    def delete(self, request, project_id: int, integration_type: str):
        if (refused := self._unknown_type_response(integration_type)) is not None:
            return refused
        require_overridable_integration_type(request.user, integration_type)
        project = self._get_project(project_id)
        deleted, _ = ProjectIntegrationOverride.objects.filter(
            project=project,
            integration_type=integration_type,
        ).delete()
        if not deleted:
            raise Http404
        return Response(status=status.HTTP_204_NO_CONTENT)
