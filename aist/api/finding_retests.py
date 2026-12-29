"""Re-testing the findings of a pipeline. Platform administrators only."""

from __future__ import annotations

from dojo.models import Finding
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.dast_queue import DastQueueCommandOutcomeSerializer
from aist.api.launch_requests import LaunchRequestResponseSerializer, enqueue_requested_launch, launch_request_response
from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.launch_data import PipelineLaunchData
from aist.models import AISTPipeline, AISTProjectVersion, FindingRetest
from aist.services.dast_queue_state import CommandState, command_outcome, mark_queued, names_one_question
from aist.services.dast_retests import DastRetestSource
from aist.services.finding_retests import RetestChoice, RetestRequestError, RetestSource
from aist.services.retest_sources import retest_source, retest_source_of_finding
from aist.tasks.dast_retests import preview_dast_retest

_PIPELINE_POLICY = ResourcePolicy(
    resource=AISTPipeline,
    read=Action.PRODUCT_READ,
    write=Action.PROJECT_OPERATE,
    audience=Audience.PLATFORM_ADMIN,
)


class RetestChoiceSerializer(serializers.Serializer):
    finding = serializers.IntegerField(min_value=1)
    found_at = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500,
        help_text="The affected instance to re-test; blank takes every instance the finding is still open on.",
    )
    address = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=2048,
        help_text="Where to re-test it when the fix is on another instance; blank keeps `found_at`.",
    )
    note = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=4096, help_text="What is known about the fix.",
    )


class RetestQuestionSerializer(serializers.Serializer):
    findings = RetestChoiceSerializer(many=True, allow_empty=False)
    tier = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=64,
        help_text="The environment to re-test on. Naming production is the permission to test there.",
    )
    stand = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)


class RetestRequestSerializer(RetestQuestionSerializer):
    trigger_project_version = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1,
        help_text="The version that carries the fix; by default the one the findings were found on.",
    )


class RetestPreviewRequestSerializer(RetestQuestionSerializer):
    request_id = serializers.CharField(
        max_length=128, help_text="Names this one question; a repeated id returns its answer instead of asking again.",
    )


class RetestCandidateSerializer(serializers.Serializer):
    finding = serializers.IntegerField(source="finding.pk")
    title = serializers.CharField(source="finding.title")
    severity = serializers.CharField(source="finding.severity")
    verified = serializers.BooleanField(source="finding.verified")
    addresses = serializers.ListField(child=serializers.CharField())


class FindingRetestSerializer(serializers.ModelSerializer):
    finding_title = serializers.CharField(source="finding.title")
    explanation = serializers.CharField(source="note.entry", default="")
    created = serializers.DateTimeField(source="pipeline.created")

    class Meta:
        model = FindingRetest
        fields = ("pipeline", "finding", "finding_title", "address", "outcome", "explanation", "created")


class PipelineRetestsSerializer(serializers.Serializer):
    #: The findings that can be re-tested now.
    candidates = RetestCandidateSerializer(many=True)
    #: What this pipeline answered, when it is itself a re-test.
    answers = FindingRetestSerializer(many=True)


class FindingRetestsSerializer(serializers.Serializer):
    #: The pipeline a re-test of this finding is asked through; null when it cannot be re-tested.
    source_pipeline = serializers.CharField(allow_null=True)
    history = FindingRetestSerializer(many=True)


def _answers(retests):
    return retests.select_related("finding", "note", "pipeline")


class _RetestRequestView(AISTAPIView):

    """A view that reads a re-test request about one pipeline."""

    authz = _PIPELINE_POLICY

    def source(self, pipeline_id: str) -> RetestSource:
        try:
            return retest_source(self.resolve(id=pipeline_id))
        except RetestRequestError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc

    @staticmethod
    def requested(source: RetestSource, data: dict):
        try:
            return source.request(
                [RetestChoice(**choice) for choice in data["findings"]], tier=data["tier"], stand=data["stand"])
        except RetestRequestError as exc:
            raise serializers.ValidationError({"findings": str(exc)}) from exc


class PipelineRetestAPI(_RetestRequestView):

    """What can be re-tested in a pipeline, and the launch of a re-test."""

    @extend_schema(
        responses={200: PipelineRetestsSerializer, 404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="List what can be re-tested in a pipeline",
    )
    def get(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        source = self.source(pipeline_id)
        return Response(PipelineRetestsSerializer({
            "candidates": source.candidates(), "answers": _answers(source.pipeline.finding_retests),
        }).data)

    @extend_schema(
        request=RetestRequestSerializer,
        responses={
            202: LaunchRequestResponseSerializer,
            400: OpenApiResponse(description="These findings cannot be re-tested as asked"),
            404: OpenApiResponse(description="Not found"),
        },
        tags=[AISTApiTag.PIPELINES.value],
        summary="Re-test findings of a pipeline",
        description=(
            "Queues one run that re-tests the chosen findings; its answers settle them. DAST findings are re-tested "
            "against the running system, SAST findings by the analyzers that found them."
        ),
    )
    def post(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        source = self.source(pipeline_id)
        body = RetestRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        launch_data = PipelineLaunchData()
        launch_data.retest = self.requested(source, body.validated_data)
        try:
            arguments = source.arguments(
                launch_data.retest, self._version(source, body.validated_data["trigger_project_version"]))
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc
        launch = enqueue_requested_launch(request, arguments=arguments, initial_launch_data=launch_data.as_dict())
        return Response(launch_request_response(launch), status=status.HTTP_202_ACCEPTED)

    def _version(self, source: RetestSource, version_id: int | None) -> AISTProjectVersion | None:
        if version_id is None:
            return None
        version = self.authorized_queryset(resource=AISTProjectVersion, action=Action.PROJECT_OPERATE).filter(
            pk=version_id, project_id=source.pipeline.project_id,
        ).first()
        if version is None:
            raise serializers.ValidationError({"trigger_project_version": "No such version of this project."})
        return version


class PipelineRetestPreviewAPI(_RetestRequestView):

    """Ask DAST what a re-test request would do before launching it."""

    throttle_scope = "aist_dast_queue"
    throttle_classes = [SharedScopedRateThrottle]

    @extend_schema(
        request=RetestPreviewRequestSerializer,
        responses={202: DastQueueCommandOutcomeSerializer, 400: OpenApiResponse(description="Unreadable request")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="Preview a re-test",
        description=(
            "A worker asks DAST where each finding would be re-tested, where else the same component is served and "
            "what would be refused. The answer is collected as a DAST queue command's outcome is, under the same "
            "`request_id`; its `receipt` is the preview."
        ),
    )
    def post(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        source = self.source(pipeline_id)
        if not isinstance(source, DastRetestSource):
            raise serializers.ValidationError({"detail": "Only a DAST re-test has a preview."})
        body = RetestPreviewRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        retest = self.requested(source, body.validated_data)
        exchange = {"request_id": body.validated_data["request_id"], "actor": request.user.get_username()}
        if not names_one_question(source.pipeline.pk, question=retest.as_wire(), **exchange):
            raise serializers.ValidationError({"request_id": "This id already names another question."})
        # An unanswered question may be asked again: it changes nothing, and its worker may have been lost.
        if command_outcome(source.pipeline, **exchange).state != CommandState.DONE:
            preview_dast_retest.delay(
                source.pipeline.pk, parameters=source.parameters(), retest=retest.as_wire(), **exchange)
            mark_queued(source.pipeline.pk, **exchange)
        outcome = command_outcome(source.pipeline, **exchange)
        return Response(DastQueueCommandOutcomeSerializer(outcome).data, status=status.HTTP_202_ACCEPTED)


class FindingRetestAPI(AISTAPIView):

    """One finding's re-tests, and the pipeline to ask for the next one through."""

    authz = ResourcePolicy(
        resource=Finding, read=Action.FINDING_READ, write=Action.FINDING_EDIT, audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(
        responses={200: FindingRetestsSerializer, 404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.FINDINGS.value],
        summary="List a finding's re-tests",
    )
    def get(self, request, finding_id: int, *args, **kwargs) -> Response:
        finding = self.resolve(id=finding_id)
        return Response(FindingRetestsSerializer(
            {"source_pipeline": self._source_pipeline(finding), "history": _answers(finding.aist_retests)}).data)

    @staticmethod
    def _source_pipeline(finding: Finding) -> str | None:
        try:
            source = retest_source_of_finding(finding)
        except RetestRequestError:
            return None
        offered = any(candidate.finding == finding for candidate in source.candidates())
        return source.pipeline.pk if offered else None
