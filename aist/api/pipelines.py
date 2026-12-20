from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 -- drf-spectacular resolves serializer type hints at runtime
from typing import TYPE_CHECKING

from django.db import close_old_connections
from django.db.models import Count
from django_filters import rest_framework as django_filters
from dojo.models import Test
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import generics, serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.settings import api_settings

from aist.ai_filter import AIFilterError
from aist.api.bootstrap import _import_sast_pipeline_package  # noqa: F401
from aist.api.launch_requests import (
    LaunchRequestResponseSerializer,
    enqueue_requested_launch,
    launch_request_response,
)
from aist.api.schema import AISTApiTag
from aist.authz import INTERNAL_SERVICE, Action, AISTAPIView, AISTAuthzMixin, ResourcePolicy, queryset_for_action
from aist.launch_data import AIMode, PipelineLaunchData
from aist.logging_transport import (
    get_redis,
)
from aist.models import AISTPipeline, AISTProjectVersion, AISTStatus, DastExecutionState, TestDeduplicationProgress
from aist.pipeline_args import PipelineArguments
from aist.progress import EnrichProgress, progress_percent
from aist.services.dast_outcomes import public_dast_outcome_code
from aist.services.dast_run_metadata import dast_run_coverage, dast_run_detail
from aist.services.pipeline_lifecycle import delete_released_pipeline, pipelines_with_released_sources
from aist.services.pipeline_logs import (
    pipeline_logs_download_response,
    pipeline_logs_full_response,
    pipeline_logs_progressive_response,
    stream_logs_sse_redis_response,
    stream_logs_sse_response,
)
from aist.utils.export import export_ai_results_response
from aist.utils.http import sse_response
from aist.utils.pipeline import (
    is_terminal_pipeline_status,
    stop_pipeline,
)

if TYPE_CHECKING:
    from django.http import StreamingHttpResponse

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PipelineApiChoices:
    status: list[str]
    ordering: list[str]


PIPELINE_API_CHOICES = PipelineApiChoices(
    status=[status for status, _label in AISTStatus.choices],
    ordering=["created", "-created", "updated", "-updated"],
)


class PipelineStartRequestSerializer(serializers.Serializer):
    project_version_id = serializers.PrimaryKeyRelatedField(
        queryset=AISTProjectVersion.objects.none(),
        write_only=True,
    )
    ai_filter = serializers.JSONField(required=False, allow_null=True)

    def to_internal_value(self, data):
        unknown = set(data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError(dict.fromkeys(sorted(unknown), "Unknown field."))
        return super().to_internal_value(data)

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if request and getattr(request, "user", None) and request.user.is_authenticated:
            fields["project_version_id"].queryset = queryset_for_action(
                resource=AISTProjectVersion,
                action=Action.PROJECT_OPERATE,
                user=request.user,
            )
        return fields


class PipelineResponseSerializer(serializers.Serializer):
    id = serializers.CharField()
    execution_type = serializers.CharField()
    status = serializers.CharField()
    run_task_id = serializers.CharField(allow_null=True)
    external_run_id = serializers.SerializerMethodField()
    external_log_cursor = serializers.SerializerMethodField()
    external_execution_outcome = serializers.SerializerMethodField()
    dast_outcome_code = serializers.SerializerMethodField()
    external_cancel_requested_at = serializers.SerializerMethodField()
    response_from_ai = serializers.JSONField(allow_null=True)
    created = serializers.DateTimeField()
    updated = serializers.DateTimeField()

    def get_dast_outcome_code(self, obj: AISTPipeline) -> str | None:
        return public_dast_outcome_code(obj)

    @staticmethod
    def _dast_state(obj: AISTPipeline):
        try:
            return obj.dast_execution_state
        except DastExecutionState.DoesNotExist:
            return None

    def get_external_run_id(self, obj: AISTPipeline) -> str | None:
        state = self._dast_state(obj)
        return state.run_id if state is not None else None

    def get_external_log_cursor(self, obj: AISTPipeline) -> int:
        state = self._dast_state(obj)
        return state.log_cursor if state is not None else 0

    def get_external_execution_outcome(self, obj: AISTPipeline) -> str:
        state = self._dast_state(obj)
        return state.outcome if state is not None else ""

    def get_external_cancel_requested_at(self, obj: AISTPipeline) -> datetime | None:
        state = self._dast_state(obj)
        return state.cancel_requested_at if state is not None else None


class PipelineStopResponseSerializer(serializers.Serializer):
    ok = serializers.BooleanField()
    state = serializers.CharField()


class ExportAIResultsRequestSerializer(serializers.Serializer):
    format = serializers.ChoiceField(choices=["csv", "xlsx"], required=False)
    columns = serializers.ListField(child=serializers.CharField(), required=False)
    ignore_false_positives = serializers.BooleanField(required=False, default=True)
    export_all = serializers.BooleanField(required=False, default=False)
    max_findings = serializers.IntegerField(required=False, min_value=1, allow_null=True)

    def to_internal_value(self, data):
        mutable = data.copy() if hasattr(data, "copy") else dict(data)
        if hasattr(mutable, "getlist"):
            list_columns = [token.strip() for token in mutable.getlist("columns") if token.strip()]
            if len(list_columns) > 1:
                mutable.setlist("columns", list_columns)
            elif len(list_columns) == 1 and "," in list_columns[0]:
                mutable.setlist("columns", [token.strip() for token in list_columns[0].split(",") if token.strip()])
        else:
            columns = mutable.get("columns")
            if isinstance(columns, str):
                mutable["columns"] = [token.strip() for token in columns.split(",") if token.strip()]
        return super().to_internal_value(mutable)


class PipelineLogsProgressiveQuerySerializer(serializers.Serializer):
    start = serializers.IntegerField(required=False, min_value=0)
    tail = serializers.IntegerField(required=False, min_value=0)
    # Independent offset into <pipeline_id>.bridge.log; the response carries
    # both X-Log-Size (main) and X-Bridge-Log-Size headers so the client can
    # advance each cursor without losing byte stability per source.
    bridge_start = serializers.IntegerField(required=False, min_value=0)
    # The day the client has already been told about. The response strips the
    # repeated date from every record and announces the day once (see
    # ``_render_log_days``); echoing it back is what lets a delta poll know the
    # announcement is still standing.
    day = serializers.DateField(required=False)


class PipelineStartAPI(AISTAPIView):

    """Queue a new AIST pipeline launch request."""

    authz = ResourcePolicy(resource=AISTProjectVersion, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        request=PipelineStartRequestSerializer,
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                type=str,
                location=OpenApiParameter.HEADER,
                required=False,
            ),
        ],
        responses={
            202: OpenApiResponse(LaunchRequestResponseSerializer, description="Launch request queued"),
            404: OpenApiResponse(description="Project version not found"),
        },
        examples=[
            OpenApiExample(
                "Start by version id",
                value={
                    "project_version_id": 123,
                    "ai_filter": {"severity": [
                        {"comparison": "EQUALS", "value": "High"},
                        {"comparison": "EQUALS", "value": "Critical"},
                    ]},
                },
                request_only=True,
            ),
        ],
        tags=[AISTApiTag.PIPELINES.value],
        summary="Queue pipeline launch",
        description="Queues a durable SAST launch request for an existing AISTProjectVersion.",
    )
    def post(self, request, *args, **kwargs) -> Response:
        if api_settings.URL_FORMAT_OVERRIDE:
            setattr(request, api_settings.URL_FORMAT_OVERRIDE, None)

        serializer = PipelineStartRequestSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        project_version = serializer.validated_data["project_version_id"]
        project = project_version.project
        raw = {
            "ai_mode": AIMode.AUTO_DEFAULT,
            "ai_filter_snapshot": serializer.validated_data.get("ai_filter") or None,
            "project_version": project_version.as_dict(),
        }
        try:
            arguments = PipelineArguments.for_sast(project=project, raw_params=raw)
        except AIFilterError as exc:
            return Response({"ai_filter": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        launch_request = enqueue_requested_launch(request, arguments=arguments)
        return Response(launch_request_response(launch_request), status=status.HTTP_202_ACCEPTED)


class PipelineListAPI(AISTAuthzMixin, generics.ListAPIView):

    """Paginated list of pipelines with simple filtering."""

    serializer_class = PipelineResponseSerializer
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    class FilterSet(django_filters.FilterSet):
        project_id = django_filters.NumberFilter(field_name="project_id")
        status = django_filters.ChoiceFilter(field_name="status", choices=AISTStatus.choices)
        created_gte = django_filters.IsoDateTimeFilter(field_name="created", lookup_expr="gte")
        created_lte = django_filters.IsoDateTimeFilter(field_name="created", lookup_expr="lte")
        ordering = django_filters.OrderingFilter(
            fields=(
                ("created", "created"),
                ("updated", "updated"),
            ),
        )

        class Meta:
            model = AISTPipeline
            fields = ("project_id", "status", "created_gte", "created_lte", "ordering")

    @extend_schema(
        tags=[AISTApiTag.PIPELINES.value],
        summary="List pipelines",
        description=(
            "Returns a paginated list of AIST pipelines. "
            "Filters: project_id, status, created_gte/lte (ISO8601). "
            "Ordering: created, -created, updated, -updated."
        ),
        parameters=[
            OpenApiParameter(name="project_id", location=OpenApiParameter.QUERY, description="Filter by AISTProject id", required=False, type=int),
            OpenApiParameter(name="status", location=OpenApiParameter.QUERY, required=False, type=str, enum=PIPELINE_API_CHOICES.status),
            OpenApiParameter(name="created_gte", location=OpenApiParameter.QUERY, description="Created >= (ISO8601)", required=False, type=str),
            OpenApiParameter(name="created_lte", location=OpenApiParameter.QUERY, description="Created <= (ISO8601)", required=False, type=str),
            OpenApiParameter(name="ordering", location=OpenApiParameter.QUERY, required=False, type=str, enum=PIPELINE_API_CHOICES.ordering),
            # Pagination params from LimitOffsetPagination:
            OpenApiParameter(name="limit", location=OpenApiParameter.QUERY, required=False, type=int),
            OpenApiParameter(name="offset", location=OpenApiParameter.QUERY, required=False, type=int),
        ],
        responses={200: PipelineResponseSerializer(many=True)},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        filterset = self.FilterSet(
            data=self.request.query_params,
            queryset=(
                self.authorized_queryset()
                .select_related("project", "project_version", "dast_execution_state")
                .order_by("-created")
            ),
            request=self.request,
        )
        if not filterset.is_valid():
            raise ValidationError(filterset.errors)
        return filterset.qs


class PipelineAPI(AISTAPIView):

    """Retrieve or delete a pipeline by id."""

    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: PipelineResponseSerializer, 404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="Get pipeline status",
        description="Returns pipeline status and AI response.",
    )
    def get(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        pipeline = self.resolve(id=pipeline_id)
        out = PipelineResponseSerializer(pipeline)
        return Response(out.data, status=status.HTTP_200_OK)

    @extend_schema(
        responses={204: OpenApiResponse(description="Pipeline deleted"),
                   400: OpenApiResponse(description="The pipeline has not finished, or its local triage has not ended"),
                   404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="Delete pipeline",
        description="Deletes a finished pipeline whose local triage has ended.",
    )
    def delete(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        p = self.resolve(id=pipeline_id)
        if not delete_released_pipeline(p.pk):
            return Response(status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PipelineDastCoverageAPI(AISTAPIView):

    """Client-visible coverage of the accepted DAST report."""

    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PRODUCT_READ)
    token_read_only = True

    @extend_schema(
        responses={200: OpenApiResponse(description="An envelope with dast_run coverage, or null")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="Get DAST run coverage",
    )
    def get(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        pipeline = self.resolve(id=pipeline_id)
        return Response({"dast_run": dast_run_coverage(pipeline)}, status=status.HTTP_200_OK)


class PipelineDastRunAPI(AISTAPIView):

    """Provider-reported run metadata of the DAST report accepted onto this pipeline."""

    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PRODUCT_READ)
    token_read_only = True

    @extend_schema(
        responses={
            200: OpenApiResponse(description="An envelope whose dast_run field is the metadata, or null"),
            404: OpenApiResponse(description="Not found"),
        },
        tags=[AISTApiTag.PIPELINES.value],
        summary="Get DAST run metadata",
        description=(
            "Coverage and agent token usage as reported by the accepted DAST report, for both "
            "autonomous runs and operator uploads. Unreported counters and optional metadata are null, "
            "and `dast_run` itself is null for a pipeline "
            "with no accepted DAST report. Wrapped in an envelope so absence is still a valid "
            "JSON body rather than an empty response."
        ),
    )
    def get(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        pipeline = self.resolve(id=pipeline_id)
        return Response({"dast_run": dast_run_detail(pipeline)}, status=status.HTTP_200_OK)


def pipeline_status_stream_response(pipeline_id: str) -> StreamingHttpResponse:
    def event_stream():
        last_status = None
        last_updated = None
        done_at = None
        heartbeat_every = 3
        last_heartbeat = 0.0

        try:
            while True:
                close_old_connections()
                obj = (
                    AISTPipeline.objects
                    .only("id", "status", "updated")
                    .filter(id=pipeline_id)
                    .first()
                )

                if obj is None:
                    yield "event: done\ndata: deleted\n\n"
                    break

                if obj.status != last_status:
                    last_status = obj.status
                    last_updated = obj.updated
                    yield f"event: status\ndata: {last_status}\n\n"
                    if is_terminal_pipeline_status(last_status):
                        done_at = time.time() + 6
                elif last_status is not None and obj.updated != last_updated:
                    last_updated = obj.updated
                    yield f"event: status\ndata: {last_status}\n\n"

                now_ts = time.time()
                if now_ts - last_heartbeat >= heartbeat_every:
                    last_heartbeat = now_ts
                    yield f": heartbeat {int(now_ts)}\n\n"

                if done_at and now_ts >= done_at:
                    yield "event: done\ndata: finished\n\n"
                    break

                time.sleep(1)
        finally:
            close_old_connections()

    return sse_response(event_stream())


def deduplication_progress_payload(pipeline: AISTPipeline, *, user) -> dict:
    tests = (
        queryset_for_action(resource=Test, action=Action.TEST_READ, user=user)
        .filter(aist_pipelines=pipeline)
        .select_related("engagement")
        .annotate(total_findings=Count("finding", distinct=True))
        .order_by("id")
    )

    tests_payload = []
    overall_total = 0
    overall_processed = 0

    for t in tests:
        prog, _ = TestDeduplicationProgress.objects.get_or_create(test=t)
        prog.refresh_pending_tasks()

        total = getattr(t, "total_findings", 0)
        pending = prog.pending_tasks
        processed = max(total - pending, 0)
        pct = progress_percent(processed, total)

        overall_total += total
        overall_processed += processed

        tests_payload.append(
            {
                "test_id": t.id,
                "test_name": getattr(t, "title", None) or f"Test #{t.id}",
                "total_findings": total,
                "processed": processed,
                "pending": pending,
                "percent": pct,
                "completed": bool(prog.deduplication_complete),
            },
        )

    overall_pct = progress_percent(overall_processed, overall_total)
    return {
        "status": pipeline.status,
        "overall": {
            "total_findings": overall_total,
            "processed": overall_processed,
            "pending": max(overall_total - overall_processed, 0),
            "percent": overall_pct,
        },
        "tests": tests_payload,
    }


def pipeline_enrich_progress_response(pipeline_id: str) -> StreamingHttpResponse:
    redis = get_redis()

    def event_stream():
        last = None
        last_ping = time.monotonic()
        while True:
            try:
                progress = EnrichProgress.read(redis, pipeline_id)
            except Exception:
                logger.exception("Cannot read enrich progress (pipeline_id=%s)", pipeline_id)
                yield "event: unavailable\ndata: progress unavailable\n\n"
                return

            payload = (
                {"total": 0, "done": 0, "percent": 0}
                if progress is None
                else {"total": progress.total, "done": progress.done, "percent": progress.percent}
            )
            now = (payload["total"], payload["done"])
            if now != last:
                yield f"data: {json.dumps(payload)}\n\n"
                last = now

            if time.monotonic() - last_ping > 25:
                yield ": ping\n\n"
                last_ping = time.monotonic()

            if progress is not None and progress.finished:
                yield "event: done\ndata: ok\n\n"
                return

            time.sleep(1)

    return sse_response(event_stream())


class PipelineStopAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        request=None,
        responses={200: PipelineStopResponseSerializer},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def post(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        stop_pipeline(pipeline)
        pipeline.refresh_from_db(fields=["status"])
        execution_state = getattr(pipeline, "dast_execution_state", None)
        return Response({
            "ok": True,
            "state": (execution_state.outcome if execution_state is not None else "") or pipeline.status,
        })


class ExportAIResultsAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PRODUCT_READ)
    token_read_only = True

    @extend_schema(
        request=ExportAIResultsRequestSerializer,
        responses={
            200: OpenApiResponse(description="Export file"),
            400: OpenApiResponse(description="No AI responses available for export"),
        },
        tags=[AISTApiTag.PIPELINES.value],
    )
    def post(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        serializer = ExportAIResultsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return export_ai_results_response(
            pipeline=pipeline,
            params=serializer.validated_data,
        )


class PipelineLogsProgressiveAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Log chunk")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        serializer = PipelineLogsProgressiveQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        return pipeline_logs_progressive_response(
            pipeline=pipeline,
            start=serializer.validated_data.get("start"),
            tail=serializer.validated_data.get("tail"),
            bridge_start=serializer.validated_data.get("bridge_start"),
            day=serializer.validated_data.get("day"),
        )


class PipelineLogsFullAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Full log")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        return pipeline_logs_full_response(pipeline)


class PipelineLogsDownloadAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Log download")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        return pipeline_logs_download_response(pipeline)


class PipelineLogsStreamAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="SSE stream")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        return stream_logs_sse_response(pipeline)


class PipelineLogsStreamRedisAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="SSE stream (redis)")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.authorized_queryset().only("id").filter(id=pipeline_id).first()
        if not pipeline:
            return Response({"detail": "Pipeline not found"}, status=status.HTTP_404_NOT_FOUND)
        return stream_logs_sse_redis_response(pipeline)


class PipelineStatusStreamAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Status SSE stream")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        if not self.authorized_queryset().filter(id=pipeline_id).exists():
            return Response({"detail": "Pipeline not found"}, status=status.HTTP_404_NOT_FOUND)
        return pipeline_status_stream_response(pipeline_id)


class PipelineDeduplicationProgressAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Deduplication progress")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        pipeline = self.resolve(id=pipeline_id)
        return Response(deduplication_progress_payload(pipeline, user=request.user))


class PipelineEnrichProgressAPI(AISTAPIView):
    authz = ResourcePolicy(resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE)

    @extend_schema(
        responses={200: OpenApiResponse(description="Enrichment SSE stream")},
        tags=[AISTApiTag.PIPELINES.value],
    )
    def get(self, request, pipeline_id: str):
        if not self.authorized_queryset().filter(id=pipeline_id).exists():
            return Response({"detail": "Pipeline not found"}, status=status.HTTP_404_NOT_FOUND)
        return pipeline_enrich_progress_response(pipeline_id)


class PipelineSourceInfoSerializer(serializers.Serializer):
    pipeline_id = serializers.CharField()
    status = serializers.CharField()
    project_path = serializers.CharField()
    project_name = serializers.CharField()
    languages = serializers.ListField(child=serializers.CharField())


class PipelineSourceInfoAPI(AISTAPIView):

    """Internal endpoint for MCP services to resolve pipeline source path."""

    authz = INTERNAL_SERVICE

    @extend_schema(
        responses={
            200: PipelineSourceInfoSerializer,
            404: OpenApiResponse(description="Pipeline not found"),
            409: OpenApiResponse(description="Sources not available"),
        },
        tags=[AISTApiTag.PIPELINES.value],
        summary="Get pipeline source info (internal)",
        description=(
            "Returns the on-disk source path for a running pipeline, or for a finished one "
            "while its local triage batches are pending or running. "
            "Used by context-extractor and filesystem MCP servers."
        ),
    )
    def get(self, request, pipeline_id: str):
        pipeline = (
            queryset_for_action(resource=AISTPipeline, action=Action.PRODUCT_READ, user=request.user)
            .select_related("project__product")
            .filter(id=pipeline_id)
            .first()
        )
        if pipeline is None:
            return Response({"detail": "Pipeline not found"}, status=status.HTTP_404_NOT_FOUND)

        if pipelines_with_released_sources().filter(pk=pipeline.pk).exists():
            return Response(
                {"detail": "Pipeline is in terminal status, sources no longer available"},
                status=status.HTTP_409_CONFLICT,
            )

        ld = PipelineLaunchData(pipeline.launch_data)
        if not ld.project_path:
            return Response(
                {"detail": "Source path not yet available"},
                status=status.HTTP_409_CONFLICT,
            )

        source_root = pipeline.source_root

        return Response({
            "pipeline_id": pipeline.id,
            "status": pipeline.status,
            "project_path": source_root,
            "project_name": getattr(pipeline.project.product, "name", ""),
            "languages": ld.languages or [],
        })
