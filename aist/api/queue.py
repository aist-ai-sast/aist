from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters import rest_framework as django_filters
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, serializers, status
from rest_framework.filters import SearchFilter
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, AISTAuthzMixin, Audience, ResourcePolicy
from aist.execution.cancellation import CANCELLABLE_STATES, cancel_launch_request
from aist.models import (
    AISTStatus,
    PipelineExecutionType,
    PipelineLaunchOrigin,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
)
from aist.utils.ordering import TableOrderingFilter, TablePagination, choice_label
from aist.utils.pipeline import stop_pipeline

# The launch queue is part of launching pipelines: platform administrators only.
_LAUNCH_REQUEST_POLICY = ResourcePolicy(
    resource=PipelineLaunchRequest,
    read=Action.PRODUCT_READ,
    write=Action.PROJECT_OPERATE,
    audience=Audience.PLATFORM_ADMIN,
)

# A request in one of these states is actively being worked by the claim/plan/dispatch
# pipeline right now; deleting it out from under that machinery would desync the
# worker. PENDING has
# never been claimed and DISPATCHED has already handed off to the pipeline object, so
# both are safe to remove directly once any lease they hold has been released.
_DELETE_BLOCKED_STATES = frozenset({
    PipelineLaunchRequestState.CLAIMED,
    PipelineLaunchRequestState.PLANNED,
    PipelineLaunchRequestState.PUBLISHED,
})


class LaunchRequestQueueRowSerializer(serializers.ModelSerializer):

    """One launch request as the launch dashboard lists it, with its choices' display labels."""

    project_id = serializers.IntegerField(read_only=True)
    project_name = serializers.CharField(source="project.product.name", read_only=True)
    schedule_id = serializers.IntegerField(read_only=True, allow_null=True)
    launch_config_id = serializers.IntegerField(read_only=True, allow_null=True)
    origin_label = serializers.CharField(source="get_origin_display", read_only=True)
    execution_type_label = serializers.CharField(source="get_execution_type_display", read_only=True)
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    dispatched = serializers.BooleanField(read_only=True)
    pipeline_id = serializers.CharField(read_only=True, allow_null=True)
    age_seconds = serializers.SerializerMethodField()

    class Meta:
        model = PipelineLaunchRequest
        fields = [
            "id",
            "created",
            "project_id",
            "project_name",
            "schedule_id",
            "launch_config_id",
            "origin",
            "origin_label",
            "execution_type",
            "execution_type_label",
            "state",
            "state_label",
            "not_before",
            "expires_at",
            "capacity_retry_count",
            "failure_code",
            "dispatched",
            "dispatched_at",
            "pipeline_id",
            "age_seconds",
        ]
        read_only_fields = fields

    def get_age_seconds(self, launch_request: PipelineLaunchRequest) -> int:
        return max(0, int((self.context["now"] - launch_request.created).total_seconds()))


def _blocked_from_delete(request: PipelineLaunchRequest) -> bool:
    if request.state in _DELETE_BLOCKED_STATES:
        return True
    return request.execution_leases.filter(released_at__isnull=True).exists()


class PipelineLaunchRequestListAPI(AISTAuthzMixin, generics.ListAPIView):

    """The Launch Scheduling page's queue table: one filtered, searched, ordered page of launch requests."""

    authz = _LAUNCH_REQUEST_POLICY
    serializer_class = LaunchRequestQueueRowSerializer
    pagination_class = TablePagination
    filter_backends = (django_filters.DjangoFilterBackend, SearchFilter)
    # The text the table shows: names, the pipeline id and the labels of origin, type and state.
    search_fields = (
        "project__product__name", "launch_config__name", "pipeline__id",
        "origin_label", "execution_type_label", "state_label",
    )

    class FilterSet(django_filters.FilterSet):
        only_pending = django_filters.BooleanFilter(method="filter_only_pending")
        ordering = TableOrderingFilter(
            fields=(
                ("created", "created"),
                ("project__product__name", "project"),
                ("schedule_id", "schedule"),
                ("launch_config_id", "launch_config"),
                ("origin", "origin"),
                ("execution_type", "execution_type"),
                ("state", "state"),
                ("pipeline_id", "pipeline"),
                ("created", "age"),
            ),
            # The oldest request has the greatest age.
            reversed_keys=("age",),
        )

        class Meta:
            model = PipelineLaunchRequest
            fields = ("only_pending", "ordering")

        def filter_only_pending(self, queryset, name, value):
            return queryset.filter(state=PipelineLaunchRequestState.PENDING) if value else queryset

    filterset_class = FilterSet

    def get_queryset(self):
        return (
            self.authorized_queryset_for_request()
            .select_related("project__product", "schedule", "launch_config", "pipeline")
            .annotate(
                origin_label=choice_label("origin", PipelineLaunchOrigin),
                execution_type_label=choice_label("execution_type", PipelineExecutionType),
                state_label=choice_label("state", PipelineLaunchRequestState),
            )
            .order_by("-created", "-pk")
        )

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "now": timezone.now()}

    @extend_schema(tags=[AISTApiTag.LAUNCH_REQUESTS.value], summary="List pipeline launch requests")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class PipelineLaunchRequestClearSerializer(serializers.Serializer):
    days = serializers.IntegerField(min_value=1, max_value=365)


class PipelineLaunchRequestClearDispatchedAPI(AISTAPIView):

    """Safe maintenance endpoint: delete dispatched launch requests older than X days."""

    authz = _LAUNCH_REQUEST_POLICY

    @extend_schema(
        tags=[AISTApiTag.LAUNCH_REQUESTS.value],
        summary="Delete dispatched launch requests older than X days",
        request=PipelineLaunchRequestClearSerializer,
        responses={200: OpenApiResponse(description="Deleted count")},
    )
    def post(self, request, *args, **kwargs):
        s = PipelineLaunchRequestClearSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        days = s.validated_data["days"]

        cutoff = timezone.now() - timezone.timedelta(days=days)

        # POST → write action → Product_Edit-scoped queryset.
        # Excludes rows still holding an open lease: cascading their deletion would
        # silently drop the capacity-accounting record for a slot that may still be in
        # use (e.g. a dispatched run reconciliation hasn't caught up with yet).
        matched = (
            self.authorized_queryset_for_request()
            .filter(state=PipelineLaunchRequestState.DISPATCHED)
            .filter(
                Q(dispatched_at__lt=cutoff)
                | Q(dispatched_at__isnull=True, created__lt=cutoff),
            )
            .exclude(execution_leases__released_at__isnull=True)
        )
        # Report the request count, not the cascade total: deleting a request's own
        # (already-released) lease rows alongside it shouldn't inflate what an admin
        # reads as "N requests cleared".
        deleted = matched.count()
        matched.delete()
        return Response({"deleted": deleted, "days": days}, status=status.HTTP_200_OK)


class PipelineLaunchRequestDetailAPI(AISTAPIView):
    authz = _LAUNCH_REQUEST_POLICY

    @extend_schema(
        tags=[AISTApiTag.LAUNCH_REQUESTS.value],
        summary="Read one pipeline launch request by id",
        responses={200: LaunchRequestQueueRowSerializer, 404: OpenApiResponse(description="Not found")},
    )
    def get(self, request, request_id: int, *args, **kwargs):
        launch_request = self.resolve(id=request_id)
        return Response(LaunchRequestQueueRowSerializer(launch_request, context={"now": timezone.now()}).data)

    @extend_schema(
        tags=[AISTApiTag.LAUNCH_REQUESTS.value],
        summary="Delete a pipeline launch request by id",
        responses={
            204: OpenApiResponse(description="Deleted"),
            404: OpenApiResponse(description="Not found"),
            409: OpenApiResponse(description="Request is mid-flight or still holds an open execution lease"),
        },
    )
    def delete(self, request, request_id: int, *args, **kwargs):
        # DELETE → write action → resolve enforces Product_Edit on the item's product,
        # tenant-scoped and 404-on-miss before we ever take a row lock.
        self.resolve(id=request_id)
        # Re-check under a row lock in the same transaction as the delete: acquiring an
        # execution lease (leases.py) and claiming a request (claiming.py) both take this
        # same select_for_update() on the request row first, so this serializes against
        # them instead of racing a lease into existence between an unlocked check and the
        # delete (which would otherwise cascade-delete it unnoticed).
        with transaction.atomic():
            locked = PipelineLaunchRequest.objects.select_for_update().filter(pk=request_id).first()
            if locked is None:
                return Response(status=status.HTTP_204_NO_CONTENT)
            if _blocked_from_delete(locked):
                return Response(
                    {"detail": "Cancel the request before deleting it while it is in progress."},
                    status=status.HTTP_409_CONFLICT,
                )
            locked.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PipelineLaunchRequestCancelAPI(AISTAPIView):

    """Cancel an unstarted request, or request a stop for an execution including recovery."""

    authz = _LAUNCH_REQUEST_POLICY

    @extend_schema(
        tags=[AISTApiTag.LAUNCH_REQUESTS.value],
        summary="Cancel a pipeline launch request",
        request=None,
        responses={
            200: OpenApiResponse(description="Cancelled or stop requested"),
            404: OpenApiResponse(description="Not found"),
            409: OpenApiResponse(description="Request already reached a terminal state"),
        },
    )
    def post(self, request, request_id: int, *args, **kwargs):
        # Dispatch and reconciliation lock the request too: PUBLISHED may be a recovery
        # of a running pipeline, whose cancellation must still reach its provider.
        with transaction.atomic():
            obj = get_object_or_404(
                self.authorized_queryset_for_request().select_for_update(of=("self",)), pk=request_id,
            )
            recovering = (
                obj.state in CANCELLABLE_STATES
                and obj.pipeline_id is not None
                and obj.pipeline.status != AISTStatus.ADMITTED
            )
            if obj.state == PipelineLaunchRequestState.DISPATCHED or recovering:
                if obj.pipeline_id is None:
                    return Response({"detail": "Dispatched request has no pipeline to stop."}, status=status.HTTP_409_CONFLICT)
                stop_pipeline(obj.pipeline)
                return Response({"state": obj.state, "stopped_pipeline_id": obj.pipeline_id}, status=status.HTTP_200_OK)

            cancelled = cancel_launch_request(request_id=obj.pk)
        if not cancelled:
            return Response(
                {"detail": "Request already left a cancellable state."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({"state": PipelineLaunchRequestState.CANCELLED}, status=status.HTTP_200_OK)
