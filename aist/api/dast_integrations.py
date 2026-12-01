"""DAST integration lifecycle endpoints: importing an onboarding bundle, replacing it, rotating the token, disabling."""
from __future__ import annotations

from django.db import IntegrityError, transaction
from django.http import Http404
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from aist.api.common import VpnLinkField
from aist.api.org_integrations import OrgIntegrationSerializer
from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, ResourcePolicy
from aist.execution.observability import AuditContext, audit_event
from aist.integrations.dast_config import DastConfigError, DastOnboardingBundle
from aist.integrations.dast_validation import schedule_dast_validation
from aist.models import DastOnboardingBundleUse, Organization, OrgIntegration, OrgIntegrationType
from aist.services.dast_integration_lifecycle import disable_dast_integration


class DastOnboardingBundleSerializer(serializers.Serializer):

    """Strict write boundary for a versioned, one-shot DAST onboarding bundle."""

    bundle_version = serializers.IntegerField()
    gateway_url = serializers.CharField()
    ca_bundle = serializers.CharField(allow_blank=True, trim_whitespace=False)
    contract_major = serializers.IntegerField()
    integrator_public_id = serializers.CharField()
    server_fingerprint = serializers.CharField()
    token = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
        style={"input_type": "password"},
    )

    def __repr__(self):
        return f"{self.__class__.__name__}(token=<write-only>)"

    def to_internal_value(self, data):
        try:
            DastOnboardingBundle.from_mapping(data)
        except DastConfigError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return super().to_internal_value(data)

    def validate(self, attrs):
        try:
            bundle = DastOnboardingBundle.from_mapping(attrs)
        except DastConfigError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        self.bundle = bundle
        return {
            **bundle.to_safe_snapshot(),
            "token": bundle.token,
        }


class DastIntegrationOnboardingSerializer(serializers.Serializer):

    """Create/update boundary that keeps bundle parsing and secret extraction together."""

    name = serializers.CharField(max_length=255, required=False, default="DAST Gateway")
    vpn_integration_id = VpnLinkField(source="vpn_integration", required=False, allow_null=True, write_only=True)
    bundle = DastOnboardingBundleSerializer(write_only=True)

    def to_internal_value(self, data):
        # A partial update may omit the bundle: the stored token is never readable, so requiring one
        # would make renaming an integration or moving it to another VPN impossible without the
        # operator re-exporting a fresh bundle from the gateway. Creating still requires one.
        if (
            not isinstance(data, dict)
            or ("bundle" not in data and not self.partial)
            or set(data) - {"name", "vpn_integration_id", "bundle"}
        ):
            msg = "A DAST onboarding bundle is required and unknown fields are not allowed."
            raise serializers.ValidationError({"non_field_errors": [msg]})
        return super().to_internal_value(data)

    def validate(self, attrs):
        if "bundle" in attrs:
            attrs["parsed_bundle"] = DastOnboardingBundle.from_mapping(attrs["bundle"])
        return attrs

    def create(self, validated_data):
        bundle = validated_data.pop("parsed_bundle")
        validated_data.pop("bundle")
        integration = OrgIntegration.objects.create(
            organization=self.context["organization"],
            integration_type=OrgIntegrationType.DAST,
            config=bundle.config.to_snapshot(),
            secret=bundle.token,
            created_by=self.context["requester"],
            is_active=True,
            **validated_data,
        )
        schedule_dast_validation(integration)
        return integration

    def update(self, instance, validated_data):
        bundle = validated_data.pop("parsed_bundle", None)
        validated_data.pop("bundle", None)
        update_fields = ["updated"]
        if bundle is not None:
            instance.config = bundle.config.to_snapshot()
            instance.secret = bundle.token
            update_fields += ["config", "secret"]
        for field in ("name", "vpn_integration"):
            if field in validated_data:
                setattr(instance, field, validated_data[field])
                update_fields.append(field)
        instance.save(update_fields=update_fields)
        # Only a new connection or a new egress route changes what a probe would reach. Re-validating
        # on a rename would drop a READY integration back to VALIDATING and spend a gateway probe to
        # rediscover the result it already had.
        if bundle is not None or "vpn_integration" in validated_data:
            schedule_dast_validation(instance)
        return instance

    def to_representation(self, instance):
        return OrgIntegrationSerializer(instance).data


class DastTokenRotationSerializer(serializers.Serializer):

    token = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
        max_length=DastOnboardingBundle.MAX_TOKEN_BYTES,
        style={"input_type": "password"},
    )

    def __repr__(self):
        return f"{self.__class__.__name__}(token=<write-only>)"

    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) != {"token"}:
            msg = "A token rotation object with no unknown fields is required."
            raise serializers.ValidationError({"non_field_errors": [msg]})
        return super().to_internal_value(data)

    def validate_token(self, value):
        if not value or value != value.strip():
            msg = "token must be non-empty and contain no surrounding whitespace."
            raise serializers.ValidationError(msg)
        return value


class OrganizationDastIntegrationImportAPI(AISTAPIView):

    """Import the one active DAST integration for an authorized organization."""

    # Each write here can store a new DAST connection, and storing one schedules a probe of the
    # tenant-supplied gateway URL. Bound how often one actor can drive that; reads stay free.
    throttle_scope = "aist_dast_gateway_probe"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return [ScopedRateThrottle()]

    authz = ResourcePolicy(resource=Organization, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)
    serializer_class = DastIntegrationOnboardingSerializer

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Retrieve the active DAST integration",
        responses={200: OrgIntegrationSerializer},
    )
    def get(self, request, org_id: int):
        organization = self.resolve(pk=org_id)
        integration = OrgIntegration.objects.filter(
            organization=organization,
            integration_type=OrgIntegrationType.DAST,
            is_active=True,
        ).first()
        if integration is None:
            raise Http404
        return Response(OrgIntegrationSerializer(integration).data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Import a versioned DAST onboarding bundle",
        request=DastIntegrationOnboardingSerializer,
        responses={
            201: OrgIntegrationSerializer,
            400: OpenApiResponse(description="Invalid onboarding bundle"),
            409: OpenApiResponse(
                description="An active DAST integration already exists, or this bundle was already imported",
            ),
        },
    )
    def post(self, request, org_id: int):
        organization = self.resolve(pk=org_id)
        serializer = DastIntegrationOnboardingSerializer(
            data=request.data,
            context={"organization": organization, "requester": request.user},
        )
        serializer.is_valid(raise_exception=True)
        integrator_public_id = serializer.validated_data["bundle"]["integrator_public_id"]
        try:
            with transaction.atomic():
                serializer.save()
                # Claiming the bundle inside the same transaction as the integration it
                # creates: a UNIQUE constraint on integrator_public_id makes re-importing
                # the same exported bundle (elsewhere, or after this integration is later
                # deleted) fail closed instead of silently succeeding again.
                DastOnboardingBundleUse.objects.create(
                    integrator_public_id=integrator_public_id,
                    org_integration=serializer.instance,
                )
        except IntegrityError as exc:
            message = str(exc)
            if "dastonboardingbundleuse" in message.lower():
                return Response(
                    {"detail": "This onboarding bundle has already been used."},
                    status=status.HTTP_409_CONFLICT,
                )
            if "one_active_dast_integration_per_org" not in message:
                raise
            return Response(
                {"detail": "Only one active DAST integration is allowed per organization."},
                status=status.HTTP_409_CONFLICT,
            )
        audit_event(
            "dast_integration_imported",
            context=AuditContext(
                organization_id=organization.pk,
                integration_id=serializer.instance.pk,
                actor_id=request.user.pk,
            ),
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class DastIntegrationOnboardingDetailAPI(AISTAPIView):

    """Read or replace a DAST connection using the strict bundle boundary."""

    # Each write here can store a new DAST connection, and storing one schedules a probe of the
    # tenant-supplied gateway URL. Bound how often one actor can drive that; reads stay free.
    throttle_scope = "aist_dast_gateway_probe"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return [ScopedRateThrottle()]

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)
    serializer_class = DastIntegrationOnboardingSerializer

    def _integration(self, integration_id: int):
        integration = self.resolve(pk=integration_id)
        if integration.integration_type != OrgIntegrationType.DAST:
            raise Http404
        return integration

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Retrieve a DAST onboarding connection",
        responses={200: OrgIntegrationSerializer},
    )
    def get(self, request, integration_id: int):
        return Response(OrgIntegrationSerializer(self._integration(integration_id)).data)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Replace a DAST onboarding bundle",
        request=DastIntegrationOnboardingSerializer,
        responses={200: OrgIntegrationSerializer, 400: OpenApiResponse(description="Invalid onboarding bundle")},
    )
    def patch(self, request, integration_id: int):
        integration = self._integration(integration_id)
        serializer = DastIntegrationOnboardingSerializer(
            integration,
            data=request.data,
            partial=True,
            context={"organization": integration.organization, "requester": request.user},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        audit_event(
            "dast_integration_updated",
            context=AuditContext(
                organization_id=integration.organization_id,
                integration_id=integration.pk,
                actor_id=request.user.pk,
            ),
        )
        return Response(serializer.data)


class DastIntegrationDisableAPI(AISTAPIView):

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)
    serializer_class = OrgIntegrationSerializer

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Disable a DAST integration",
        request=None,
        responses={200: OrgIntegrationSerializer},
    )
    def post(self, request, integration_id: int):
        integration = self.resolve(pk=integration_id)
        if integration.integration_type != OrgIntegrationType.DAST:
            raise Http404
        disable_dast_integration(integration.pk)
        integration.refresh_from_db()
        audit_event(
            "dast_integration_disabled",
            context=AuditContext(
                organization_id=integration.organization_id,
                integration_id=integration.pk,
                actor_id=request.user.pk,
            ),
        )
        return Response(OrgIntegrationSerializer(integration).data)


class DastIntegrationTokenRotateAPI(AISTAPIView):

    # Each write here can store a new DAST connection, and storing one schedules a probe of the
    # tenant-supplied gateway URL. Bound how often one actor can drive that; reads stay free.
    throttle_scope = "aist_dast_gateway_probe"

    def get_throttles(self):
        if self.request.method in SAFE_METHODS:
            return []
        return [ScopedRateThrottle()]

    authz = ResourcePolicy(resource=OrgIntegration, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.INTEGRATIONS],
        summary="Store a newly rotated DAST integrator token",
        request=DastTokenRotationSerializer,
        responses={200: OrgIntegrationSerializer, 400: OpenApiResponse(description="Invalid token")},
    )
    def post(self, request, integration_id: int):
        integration = self.resolve(pk=integration_id)
        if integration.integration_type != OrgIntegrationType.DAST:
            raise Http404
        serializer = DastTokenRotationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        integration.secret = serializer.validated_data["token"]
        integration.save(update_fields=["secret", "updated"])
        schedule_dast_validation(integration)
        audit_event(
            "dast_token_rotated",
            context=AuditContext(
                organization_id=integration.organization_id,
                integration_id=integration.pk,
                actor_id=request.user.pk,
            ),
        )
        return Response(OrgIntegrationSerializer(integration).data)
