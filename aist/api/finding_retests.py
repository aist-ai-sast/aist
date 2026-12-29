"""Re-testing findings. Platform administrators only."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import transaction
from django.urls import reverse
from dojo.models import Finding
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from aist.api.launch_requests import LaunchRequestResponseSerializer, enqueue_requested_launch, launch_request_response
from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.launch_data import PipelineLaunchData
from aist.models import AISTPipeline, AISTProjectVersion, FindingRetest
from aist.services.dast_queue_state import CommandState, command_outcome, mark_queued, names_one_question
from aist.services.dast_retests import DastRetestSource
from aist.services.finding_retests import RetestChoice, RetestRequestError, RetestSource
from aist.services.open_retests import open_retests, open_retests_besides
from aist.services.retest_sources import retest_source, retest_source_of
from aist.tasks.dast_retests import preview_dast_retest

if TYPE_CHECKING:
    from collections.abc import Container

    from aist.retest_contracts import RetestRequest

_FINDING_POLICY = ResourcePolicy(
    resource=Finding, read=Action.FINDING_READ, write=Action.FINDING_EDIT, audience=Audience.PLATFORM_ADMIN,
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


class RetestPreviewRowSerializer(serializers.Serializer):
    finding = serializers.IntegerField()
    title = serializers.CharField()
    severity = serializers.CharField()
    #: The affected address; blank for a finding with none.
    found_at = serializers.CharField(allow_blank=True)
    #: Where it would be checked: an address, or the file and line of a finding in the source.
    address = serializers.CharField(allow_blank=True)


class RetestPreviewSerializer(serializers.Serializer):
    project = serializers.CharField()
    #: The source version that would be scanned; blank for findings re-tested against a running system.
    version = serializers.CharField(allow_blank=True)
    #: Why the launch would wait for its turn; blank when it would start at once.
    queue_notice = serializers.CharField(allow_blank=True)
    findings = RetestPreviewRowSerializer(many=True)
    outcome_url = serializers.CharField(allow_null=True)


class PipelineRetestsSerializer(serializers.Serializer):
    #: The findings that can be re-tested now.
    candidates = RetestCandidateSerializer(many=True)
    #: What this pipeline answered, when it is itself a re-test.
    answers = FindingRetestSerializer(many=True)


class FindingRetestsSerializer(serializers.Serializer):
    #: Whether a re-test of this finding can be asked for.
    available = serializers.BooleanField()
    history = FindingRetestSerializer(many=True)


def _answers(retests):
    return retests.select_related("finding", "note", "pipeline")


class PipelineRetestAPI(AISTAPIView):

    """What can be re-tested in a pipeline, and what it answered when it is itself a re-test."""

    authz = ResourcePolicy(
        resource=AISTPipeline, read=Action.PRODUCT_READ, write=Action.PROJECT_OPERATE,
        audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(
        responses={200: PipelineRetestsSerializer, 404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.PIPELINES.value],
        summary="List what can be re-tested in a pipeline",
    )
    def get(self, request, pipeline_id: str, *args, **kwargs) -> Response:
        try:
            source = retest_source(self.resolve(id=pipeline_id))
        except RetestRequestError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc
        return Response(PipelineRetestsSerializer({
            "candidates": source.candidates(), "answers": _answers(source.pipeline.finding_retests),
        }).data)


class _RetestRequestView(AISTAPIView):

    """A view that reads which findings to re-test, and where."""

    authz = _FINDING_POLICY

    def source(self, choices: list[dict]) -> RetestSource:
        """The launch that can re-test these findings, all of them and its pipeline within the caller's reach."""
        asked = {choice["finding"] for choice in choices}
        findings = list(self.authorized_queryset(action=Action.FINDING_EDIT).filter(pk__in=asked))
        if len(findings) != len(asked):
            raise serializers.ValidationError({"detail": "Some of these findings do not exist."})
        try:
            source = retest_source_of(findings)
        except RetestRequestError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc
        if not self.authorized_queryset(
                resource=AISTPipeline, action=Action.PROJECT_OPERATE).filter(pk=source.pipeline.pk).exists():
            raise NotFound
        return source

    @staticmethod
    def requested(source: RetestSource, data: dict) -> RetestRequest:
        try:
            return source.request(
                [RetestChoice(**choice) for choice in data["findings"]], tier=data["tier"], stand=data["stand"])
        except RetestRequestError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc

    @staticmethod
    def refuse_repeated(retest: RetestRequest, under_way: Container[int]) -> None:
        repeated = {subject.finding for subject in retest.subjects if subject.finding in under_way}
        if repeated:
            titles = Finding.objects.filter(pk__in=repeated).order_by("pk").values_list("title", flat=True)
            raise serializers.ValidationError({"detail": f"Already being re-tested: {'; '.join(titles)}."})


class FindingsRetestAPI(_RetestRequestView):

    """The launch of a re-test."""

    @extend_schema(
        request=RetestRequestSerializer,
        responses={
            202: LaunchRequestResponseSerializer,
            400: OpenApiResponse(description="These findings cannot be re-tested as asked"),
        },
        tags=[AISTApiTag.FINDINGS.value],
        summary="Re-test findings",
        description=(
            "Queues one run that re-tests the chosen findings; its answers settle them. DAST findings of one target "
            "are re-tested against the running system, SAST findings of one project by the analyzers that found "
            "them. A finding that is already being re-tested is refused."
        ),
    )
    def post(self, request, *args, **kwargs) -> Response:
        body = RetestRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        source = self.source(body.validated_data["findings"])
        launch_data = PipelineLaunchData()
        launch_data.retest = self.requested(source, body.validated_data)
        try:
            arguments = source.arguments(
                launch_data.retest, self._version(source, body.validated_data["trigger_project_version"]))
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc
        with transaction.atomic():
            launch = enqueue_requested_launch(request, arguments=arguments, initial_launch_data=launch_data.as_dict())
            # Queueing took the project's lock, so of two requests about one finding the later sees the earlier here.
            self.refuse_repeated(launch_data.retest, open_retests_besides(launch))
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


class FindingsRetestPreviewAPI(_RetestRequestView):

    """What a re-test would check, asked before it is launched."""

    throttle_scope = "aist_dast_queue"
    throttle_classes = [SharedScopedRateThrottle]

    @extend_schema(
        request=RetestPreviewRequestSerializer,
        responses={202: RetestPreviewSerializer, 400: OpenApiResponse(description="These cannot be re-tested")},
        tags=[AISTApiTag.FINDINGS.value],
        summary="Preview a re-test",
        description=(
            "Lists what would be checked and whether the launch would wait for its turn. For DAST findings a worker "
            "also asks DAST where each one can be checked, which environments the target declares and what would be "
            "refused; `outcome_url` returns that answer as a DAST queue command's outcome, its `receipt` holding "
            "one row per row of `findings`, in the same order. It is null for findings re-tested in the source."
        ),
    )
    def post(self, request, *args, **kwargs) -> Response:
        body = RetestPreviewRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        source = self.source(body.validated_data["findings"])
        retest = self.requested(source, body.validated_data)
        self.refuse_repeated(retest, open_retests())
        try:
            version = source.source_version(retest)
        except RetestRequestError as exc:
            raise serializers.ValidationError({"detail": str(exc)}) from exc
        asked = isinstance(source, DastRetestSource)
        if asked:
            self._ask_dast(source, retest, body.validated_data["request_id"])
        findings = Finding.objects.in_bulk({subject.finding for subject in retest.subjects})
        return Response(RetestPreviewSerializer({
            "project": source.pipeline.project.product.name,
            "version": version,
            "queue_notice": source.queue_notice(),
            "findings": [{
                "finding": subject.finding, "title": findings[subject.finding].title,
                "severity": findings[subject.finding].severity,
                "found_at": subject.found_at, "address": subject.address,
            } for subject in retest.subjects],
            "outcome_url": reverse("aist_admin_api:pipeline_dast_queue_command_outcome", kwargs={
                "pipeline_id": source.pipeline.pk, "request_id": body.validated_data["request_id"],
            }) if asked else None,
        }).data, status=status.HTTP_202_ACCEPTED)

    def _ask_dast(self, source: DastRetestSource, retest: RetestRequest, request_id: str) -> None:
        exchange = {"request_id": request_id, "actor": self.request.user.get_username()}
        if not names_one_question(source.pipeline.pk, question=retest.as_wire(), **exchange):
            raise serializers.ValidationError({"request_id": "This id already names another question."})
        # An unanswered question may be asked again: it changes nothing, and its worker may have been lost.
        if command_outcome(source.pipeline, **exchange).state != CommandState.DONE:
            preview_dast_retest.delay(
                source.pipeline.pk, parameters=source.parameters(), retest=retest.as_wire(), **exchange)
            mark_queued(source.pipeline.pk, **exchange)


class FindingRetestAPI(AISTAPIView):

    """One finding's re-tests, and whether another can be asked for."""

    authz = _FINDING_POLICY

    @extend_schema(
        responses={200: FindingRetestsSerializer, 404: OpenApiResponse(description="Not found")},
        tags=[AISTApiTag.FINDINGS.value],
        summary="List a finding's re-tests",
    )
    def get(self, request, finding_id: int, *args, **kwargs) -> Response:
        finding = self.resolve(id=finding_id)
        return Response(FindingRetestsSerializer(
            {"available": self._available(finding), "history": _answers(finding.aist_retests)}).data)

    @staticmethod
    def _available(finding: Finding) -> bool:
        try:
            retest_source_of([finding]).chosen([RetestChoice(finding.pk)])
        except RetestRequestError:
            return False
        return finding.pk not in open_retests()
