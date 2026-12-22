from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from dojo.models import Finding
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.common import VpnLinkField
from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import Action, AISTAPIView, ResourcePolicy, queryset_for_action
from aist.models import (
    IntegrationConnectionError,
    IntegrationDestinationError,
    Organization,
    TicketCreationSettings,
    WorkItemLink,
    WorkItemProvider,
    WorkItemProviderType,
    WorkItemStatusCategory,
)
from aist.task_reports import TASK_FAILED_DETAIL, VALIDATION_FAILED, TaskPurpose, TaskSubject, read_task_report
from aist.tasks.validate import list_work_item_provider_ticket_options, validate_work_item_provider
from aist.tasks.work_items import sync_work_item_link, sync_work_item_provider
from aist.work_items.backends.base import web_url
from aist.work_items.backends.registry import creates_issues
from aist.work_items.creation import TicketOptions

# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------


def _project_key_field(**kwargs) -> serializers.RegexField:
    return serializers.RegexField(
        r"^[A-Z][A-Z0-9_]*$",
        max_length=64,
        error_messages={"invalid": "Use the tracker's project key, e.g. SI."},
        **kwargs,
    )


class TicketCreationSettingsSerializer(serializers.ModelSerializer):

    """Whether and where the provider files a ticket for each eligible finding of a finished pipeline."""

    project_key = _project_key_field(required=False, allow_blank=True)
    issue_type = serializers.CharField(max_length=255, required=False, allow_blank=True, trim_whitespace=True)
    priority_by_severity = serializers.DictField(
        child=serializers.CharField(max_length=255, allow_blank=True, trim_whitespace=True),
        required=False,
    )

    class Meta:
        model = TicketCreationSettings
        fields = ["enabled", "project_key", "issue_type", "priority_by_severity", "link_created_tickets"]

    def validate_priority_by_severity(self, value: dict[str, str]) -> dict[str, str]:
        """A severity given no priority is left out: its tickets keep the tracker's default."""
        return {severity: priority for severity, priority in value.items() if priority}


class TicketOptionsRequestSerializer(serializers.Serializer):

    """The tracker project, and optionally its issue type, whose ticket options to list."""

    project_key = _project_key_field()
    issue_type = serializers.CharField(max_length=255, required=False, allow_blank=True, trim_whitespace=True)


class WorkItemProviderSerializer(serializers.ModelSerializer):

    """Full serializer for creating / updating providers. api_token is write-only."""

    api_token = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        default="",
        help_text="API token / personal access token. Omit to leave unchanged on PATCH.",
        style={"input_type": "password"},
    )
    provider_type_display = serializers.CharField(source="get_provider_type_display", read_only=True)
    has_token = serializers.SerializerMethodField(
        help_text="True when an API token is stored (token value is never returned).",
    )
    can_create_tickets = serializers.SerializerMethodField(
        help_text="True when the provider type's tracker integration can file tickets.",
    )

    # VPN integration FK — nullable, must belong to the same organization
    vpn_integration = VpnLinkField(
        allow_null=True,
        required=False,
        help_text="Optional active VPN OrgIntegration (type=VPN) of the same organization required to reach this provider.",
    )
    ticket_creation = TicketCreationSettingsSerializer(
        required=False,
        help_text="Ticket creation for findings of finished pipelines; off by default.",
    )

    class Meta:
        model = WorkItemProvider
        fields = [
            "id",
            "organization",
            "provider_type",
            "provider_type_display",
            "name",
            "base_url",
            "api_token",
            "has_token",
            "can_create_tickets",
            "provider_config",
            "sync_enabled",
            "is_active",
            "vpn_integration",
            "ticket_creation",
            "created",
            "updated",
        ]
        read_only_fields = ["id", "organization", "created", "updated"]

    def get_has_token(self, obj) -> bool:
        return bool(obj.api_token)

    @staticmethod
    def _stored_ticket_creation(provider: WorkItemProvider | None) -> TicketCreationSettings:
        if provider is not None and provider.pk:
            stored = TicketCreationSettings.objects.filter(provider=provider).first()
            if stored is not None:
                return stored
        return TicketCreationSettings(provider=provider)

    def get_can_create_tickets(self, obj) -> bool:
        return creates_issues(obj.provider_type)

    def _apply_connection(self, attrs) -> None:
        """
        Settle the address, token and VPN route this request leaves the provider with.

        :meth:`WorkItemProvider.apply_connection` owns the rule; ``attrs`` then carries the address
        and the token to store. A token absent from the request keeps the stored one.
        """
        current = self.instance
        candidate = WorkItemProvider(
            pk=current.pk if current else None,
            base_url=current.base_url if current else "",
            api_token=current.api_token if current else "",
            vpn_integration_id=current.vpn_integration_id if current else None,
        )
        token = attrs.get("api_token") if current is None or "api_token" in self.initial_data else None
        vpn = attrs.get("vpn_integration", candidate.vpn_integration)
        try:
            candidate.apply_connection(
                attrs.get("base_url", candidate.base_url), token, vpn_integration_id=vpn.pk if vpn else None,
            )
        except IntegrationDestinationError as exc:
            raise serializers.ValidationError({"base_url": str(exc)}) from exc
        except IntegrationConnectionError as exc:
            raise serializers.ValidationError({"api_token": str(exc)}) from exc
        attrs["base_url"] = candidate.base_url
        attrs["api_token"] = candidate.api_token

    def validate(self, attrs):
        """
        Settle the connection, and keep ticket creation enabled only on a provider type that creates tickets.

        Ticket creation is checked whichever of the provider type or the ticket settings changes.
        """
        attrs = super().validate(attrs)
        self._apply_connection(attrs)
        requested = attrs.get("ticket_creation") or {}
        merged = self._stored_ticket_creation(self.instance)
        for field_name, value in requested.items():
            setattr(merged, field_name, value)
        provider_type = attrs.get("provider_type") or getattr(self.instance, "provider_type", "")
        if merged.enabled and not creates_issues(provider_type):
            raise serializers.ValidationError({"ticket_creation": "This provider type cannot create tickets."})
        try:
            merged.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"ticket_creation": exc.messages}) from exc
        return attrs

    def _save_ticket_creation(self, provider: WorkItemProvider, requested: dict | None) -> None:
        if requested is None:
            return
        TicketCreationSettings.objects.update_or_create(provider=provider, defaults=requested)

    def create(self, validated_data):
        requested = validated_data.pop("ticket_creation", None)
        provider = super().create(validated_data)
        self._save_ticket_creation(provider, requested)
        return provider

    def update(self, instance, validated_data):
        requested = validated_data.pop("ticket_creation", None)
        provider = super().update(instance, validated_data)
        self._save_ticket_creation(provider, requested)
        return provider

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["ticket_creation"] = TicketCreationSettingsSerializer(self._stored_ticket_creation(instance)).data
        return data


class WorkItemLinkSerializer(serializers.ModelSerializer):

    """Serializer for creating / reading WorkItemLinks."""

    status_category_display = serializers.CharField(source="get_status_category_display", read_only=True)
    provider_name = serializers.SerializerMethodField()
    provider_type = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemLink
        fields = [
            "id",
            "finding",
            "provider",
            "provider_name",
            "provider_type",
            "external_id",
            "external_key",
            "external_url",
            "title",
            "raw_status",
            "status_category",
            "status_category_display",
            "last_synced_at",
            "sync_error",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = [
            "id",
            "last_synced_at",
            "sync_error",
            "created_by",
            "created",
            "updated",
        ]

    def get_provider_name(self, obj) -> str | None:
        return obj.provider.name if obj.provider_id else None

    def get_provider_type(self, obj) -> str | None:
        return obj.provider.provider_type if obj.provider_id else None


class WorkItemLinkInlineSerializer(serializers.ModelSerializer):

    """Lightweight read-only serializer embedded in Finding list responses."""

    provider_name = serializers.SerializerMethodField()
    provider_type = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemLink
        fields = [
            "id",
            "external_key",
            "external_url",
            "title",
            "status_category",
            "provider_name",
            "provider_type",
        ]

    def get_provider_name(self, obj) -> str | None:
        return obj.provider.name if obj.provider_id else None

    def get_provider_type(self, obj) -> str | None:
        return obj.provider.provider_type if obj.provider_id else None


class WorkItemLinkCreateSerializer(serializers.ModelSerializer):

    """Serializer for POST /findings/<id>/work-items/."""

    class Meta:
        model = WorkItemLink
        fields = [
            "provider",
            "external_id",
            "external_key",
            "external_url",
            "title",
        ]

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if request is not None and request.user.is_authenticated:
            fields["provider"].queryset = queryset_for_action(
                resource=WorkItemProvider,
                action=Action.ORG_READ,
                user=request.user,
            )
        else:
            fields["provider"].queryset = WorkItemProvider.objects.none()
        return fields

    def validate_external_url(self, value):
        """A ticket link is kept only as an absolute http(s) address."""
        if value and not web_url(value):
            msg = "Enter an absolute http(s) address."
            raise serializers.ValidationError(msg)
        return value

    def validate(self, attrs):
        provider = attrs.get("provider")
        request = self.context["request"]
        finding = self.context["finding"]
        finding_organization_id = (
            Organization.objects
            .filter(product_type_id=finding.test.engagement.product.prod_type_id)
            .values_list("id", flat=True)
            .first()
        )
        if provider is not None:
            if provider.organization_id != finding_organization_id:
                raise serializers.ValidationError({
                    "provider": "Provider must belong to the finding's organization.",
                })
        elif attrs.get("external_url"):
            provider = queryset_for_action(
                resource=WorkItemProvider, action=Action.ORG_READ, user=request.user,
            ).filter(organization_id=finding_organization_id).for_url(attrs["external_url"])
            if provider is not None:
                attrs["provider"] = provider
        external_key = attrs.get("external_key", "")
        # For manual links (no provider) external_url is mandatory.
        if not provider and not attrs.get("external_url"):
            raise serializers.ValidationError(
                {"external_url": "external_url is required when no provider is set."},
            )
        # Uniqueness for manual links (provider=None) is not enforced by the DB
        # unique_together (NULL != NULL in SQL), so we guard here.
        if not provider and external_key:
            if WorkItemLink.objects.filter(finding=finding, provider__isnull=True, external_key=external_key).exists():
                raise serializers.ValidationError(
                    {"external_key": "A manual link with this external_key already exists for this finding."},
                )
        return attrs

    def create(self, validated_data):
        validated_data["finding"] = self.context["finding"]
        validated_data["created_by"] = self.context["request"].user
        return super().create(validated_data)


class WorkItemLinkUpdateSerializer(serializers.ModelSerializer):

    """Serializer for PATCH /findings/<id>/work-items/<lid>/."""

    class Meta:
        model = WorkItemLink
        fields = [
            "external_key",
            "external_url",
            "title",
            "raw_status",
            "status_category",
        ]


# ---------------------------------------------------------------------------
# Provider views
# ---------------------------------------------------------------------------


class WorkItemProviderListCreateAPI(AISTAPIView):

    """
    GET  /organizations/<org_id>/work-item-providers/   — list providers for an org
    POST /organizations/<org_id>/work-item-providers/   — create a new provider
    """

    # Scoped by organization: GET needs Product_View, POST (create) needs Manage_Members.
    authz = ResourcePolicy(resource=Organization, read=Action.PRODUCT_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="List work-item providers for an organization",
        parameters=[
            OpenApiParameter("org_id", int, OpenApiParameter.PATH),
        ],
        responses={200: WorkItemProviderSerializer(many=True)},
    )
    def get(self, request, org_id: int):
        org = self.resolve(pk=org_id)
        qs = org.work_item_providers.all()
        return Response(WorkItemProviderSerializer(qs, many=True).data)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Create a work-item provider",
        parameters=[
            OpenApiParameter("org_id", int, OpenApiParameter.PATH),
        ],
        request=WorkItemProviderSerializer,
        responses={
            201: WorkItemProviderSerializer,
            400: OpenApiResponse(description="Validation error"),
            403: OpenApiResponse(description="Forbidden"),
        },
    )
    def post(self, request, org_id: int):
        org = self.resolve(pk=org_id)
        serializer = WorkItemProviderSerializer(data=request.data, context={"organization": org})
        serializer.is_valid(raise_exception=True)
        serializer.save(organization=org)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class WorkItemProviderDetailAPI(AISTAPIView):

    """
    GET    /work-item-providers/<provider_id>/
    PATCH  /work-item-providers/<provider_id>/
    DELETE /work-item-providers/<provider_id>/
    """

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    def _get_provider(self, provider_id: int) -> WorkItemProvider:
        return self.resolve(pk=provider_id)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Retrieve a work-item provider",
        responses={200: WorkItemProviderSerializer},
    )
    def get(self, request, provider_id: int):
        provider = self._get_provider(provider_id)
        return Response(WorkItemProviderSerializer(provider).data)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Update a work-item provider",
        request=WorkItemProviderSerializer,
        responses={200: WorkItemProviderSerializer, 400: OpenApiResponse(description="Validation error")},
    )
    def patch(self, request, provider_id: int):
        provider = self._get_provider(provider_id)
        serializer = WorkItemProviderSerializer(
            provider,
            data=request.data,
            partial=True,
            context={"organization": provider.organization},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Delete a work-item provider",
        responses={204: None},
    )
    def delete(self, request, provider_id: int):
        self._get_provider(provider_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkItemProviderValidateAPI(AISTAPIView):

    """
    POST /work-item-providers/<provider_id>/validate/

    Dispatches credential validation to a Celery worker (which has Docker socket
    access for VPN-routed validation).  Returns 202 with a task_id to poll.
    """

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Validate provider credentials (async)",
        request=None,
        responses={
            202: {"type": "object", "properties": {"task_id": {"type": "string"}}},
        },
    )
    def post(self, request, provider_id: int):
        provider = self.resolve(pk=provider_id)
        result = validate_work_item_provider.delay(provider.pk)
        return Response({"task_id": result.id}, status=status.HTTP_202_ACCEPTED)


class WorkItemProviderValidateStatusAPI(AISTAPIView):

    """
    GET /work-item-providers/<provider_id>/validate/<task_id>/

    Polls the result of a validation task dispatched by WorkItemProviderValidateAPI; a task_id of another provider
    or another kind of task reads as PENDING.
    """

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Poll validation task status",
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
    def get(self, request, provider_id: int, task_id: str):
        provider = self.resolve(pk=provider_id)
        subject = TaskSubject(purpose=TaskPurpose.PROVIDER_VALIDATION, object_id=provider.pk)
        return Response(read_task_report(task_id, subject, VALIDATION_FAILED).body())


class WorkItemProviderTicketOptionsAPI(AISTAPIView):

    """
    POST /work-item-providers/<provider_id>/ticket-options/

    Dispatches listing what a ticket in a tracker project may be — its issue types and, for a given issue type,
    its priorities — to a Celery worker (which has Docker socket access for VPN-routed calls). Returns 202 with
    a task_id to poll.
    """

    # Each listing reaches the tenant-supplied tracker URL; bound how often one actor can drive that.
    throttle_scope = "aist_tracker_probe"
    throttle_classes = [SharedScopedRateThrottle]

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="List the ticket options of a tracker project (async)",
        request=TicketOptionsRequestSerializer,
        responses={
            202: {"type": "object", "properties": {"task_id": {"type": "string"}}},
        },
    )
    def post(self, request, provider_id: int):
        provider = self.resolve(pk=provider_id)
        serializer = TicketOptionsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not creates_issues(provider.provider_type):
            return Response({"detail": "This provider type does not file tickets."}, status=status.HTTP_400_BAD_REQUEST)
        result = list_work_item_provider_ticket_options.delay(
            provider.pk, serializer.validated_data["project_key"], serializer.validated_data.get("issue_type", ""),
        )
        return Response({"task_id": result.id}, status=status.HTTP_202_ACCEPTED)


class WorkItemProviderTicketOptionsStatusAPI(AISTAPIView):

    """
    GET /work-item-providers/<provider_id>/ticket-options/<task_id>/

    Polls the result of a listing dispatched by WorkItemProviderTicketOptionsAPI; a task_id of another provider
    reads as PENDING.
    """

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Poll a ticket options listing",
        responses={
            200: {
                "type": "object",
                "properties": {
                    "state": {"type": "string"},
                    "done": {"type": "boolean"},
                    "issue_types": {"type": "array", "items": {"type": "string"}},
                    "priorities_for": {"type": "string"},
                    "priorities": {"type": "array", "items": {"type": "string"}},
                    "priority_settable": {"type": "boolean"},
                    "detail": {"type": "string"},
                },
            },
        },
    )
    def get(self, request, provider_id: int, task_id: str):
        provider = self.resolve(pk=provider_id)
        subject = TaskSubject(purpose=TaskPurpose.PROVIDER_TICKET_OPTIONS, object_id=provider.pk)
        return Response(read_task_report(task_id, subject, TicketOptions(detail=TASK_FAILED_DETAIL)).body())


class WorkItemProviderSyncAPI(AISTAPIView):

    """
    POST /work-item-providers/<provider_id>/sync/

    Manually triggers a status-sync task for the provider.
    The task runs asynchronously; returns 202 immediately.
    """

    authz = ResourcePolicy(resource=WorkItemProvider, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Trigger a manual status sync for a provider",
        request=None,
        responses={
            202: {"type": "object", "properties": {"queued": {"type": "boolean"}}},
        },
    )
    def post(self, request, provider_id: int):
        provider = self.resolve(pk=provider_id)
        sync_work_item_provider.delay(provider.pk)
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


# ---------------------------------------------------------------------------
# Link views
# ---------------------------------------------------------------------------


class FindingWorkItemListCreateAPI(AISTAPIView):

    """
    GET  /findings/<finding_id>/work-items/   — list all links for a finding
    POST /findings/<finding_id>/work-items/   — create a new link
    """

    # G-1: attaching/editing work-item links is a finding write (Writer+), not a read.
    authz = ResourcePolicy(resource=Finding, read=Action.FINDING_READ, write=Action.FINDING_EDIT)

    def _get_finding(self, finding_id: int):
        return self.resolve(pk=finding_id)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="List work-item links for a finding",
        parameters=[OpenApiParameter("finding_id", int, OpenApiParameter.PATH)],
        responses={200: WorkItemLinkSerializer(many=True)},
    )
    def get(self, request, finding_id: int):
        finding = self._get_finding(finding_id)
        links = WorkItemLink.objects.filter(finding=finding).select_related("provider")
        return Response(WorkItemLinkSerializer(links, many=True).data)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Create a work-item link for a finding",
        parameters=[OpenApiParameter("finding_id", int, OpenApiParameter.PATH)],
        request=WorkItemLinkCreateSerializer,
        responses={
            201: WorkItemLinkSerializer,
            400: OpenApiResponse(description="Validation error"),
            403: OpenApiResponse(description="Forbidden"),
        },
    )
    def post(self, request, finding_id: int):
        finding = self._get_finding(finding_id)

        serializer = WorkItemLinkCreateSerializer(
            data=request.data,
            context={"finding": finding, "request": request},
        )
        serializer.is_valid(raise_exception=True)
        link = serializer.save()
        if link.provider_id:
            sync_work_item_link.delay(link.pk)
        return Response(
            WorkItemLinkSerializer(link).data,
            status=status.HTTP_201_CREATED,
        )


class FindingWorkItemDetailAPI(AISTAPIView):

    """
    PATCH  /findings/<finding_id>/work-items/<link_id>/
    DELETE /findings/<finding_id>/work-items/<link_id>/
    """

    # G-1: attaching/editing work-item links is a finding write (Writer+), not a read.
    authz = ResourcePolicy(resource=Finding, read=Action.FINDING_READ, write=Action.FINDING_EDIT)

    def _get_link(self, finding_id: int, link_id: int) -> WorkItemLink:
        finding = self.resolve(pk=finding_id)
        return get_object_or_404(WorkItemLink, pk=link_id, finding=finding)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Update a work-item link",
        request=WorkItemLinkUpdateSerializer,
        responses={200: WorkItemLinkSerializer, 400: OpenApiResponse(description="Validation error")},
    )
    def patch(self, request, finding_id: int, link_id: int):
        link = self._get_link(finding_id, link_id)
        serializer = WorkItemLinkUpdateSerializer(link, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(WorkItemLinkSerializer(link).data)

    @extend_schema(
        tags=[AISTApiTag.WORK_ITEMS],
        summary="Delete a work-item link",
        responses={204: None},
    )
    def delete(self, request, finding_id: int, link_id: int):
        link = self._get_link(finding_id, link_id)
        link.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# Public API choices for use in schema/docs
WORK_ITEM_PROVIDER_TYPES = [t.value for t in WorkItemProviderType]
WORK_ITEM_STATUS_CATEGORIES = [c.value for c in WorkItemStatusCategory]
