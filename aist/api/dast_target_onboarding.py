"""Project-scoped conversation API; all provider traffic runs in Celery workers."""

from django.db import IntegrityError, transaction
from django.db.models import TextField, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import MD5, Cast, Concat
from django.utils.crypto import salted_hmac
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import APIException
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.integrations.dast_target_onboarding_contract import TargetOnboardingContractError
from aist.models import (
    AISTApiToken,
    AISTProject,
    DastOnboardingCommandState,
    DastTargetOnboarding,
    DastTargetOnboardingCommand,
    OrgIntegration,
    OrgIntegrationType,
)
from aist.services.dast_target_onboarding import DELETE_ACTION, OnboardingCommandError, enqueue_command
from aist.tasks.dast_target_onboarding import process_dast_target_onboarding

_PLATFORM_ONBOARDING_POLICY = ResourcePolicy(
    resource=DastTargetOnboarding,
    read=Action.PRODUCT_READ,
    write=Action.PROJECT_OPERATE,
    audience=Audience.PLATFORM_ADMIN,
)


class OnboardingConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "This onboarding task changed; reload before continuing."


class OnboardingSerializer(serializers.ModelSerializer):
    deleting = serializers.SerializerMethodField()

    def get_deleting(self, task) -> bool:
        return task.provider_state == "deleting" or task.commands.filter(
            action=DELETE_ACTION, state=DastOnboardingCommandState.PENDING,
        ).exists()

    class Meta:
        model = DastTargetOnboarding
        fields = ["id", "project", "integration", "provider_task_id", "provider_revision", "provider_state",
                  "document", "binding_results", "error_code", "fetched_at", "created", "updated", "deleting"]
        read_only_fields = fields


class OnboardingSummarySerializer(OnboardingSerializer):

    """A task in the list; `document_version` changes with its document, which is read from the task itself."""

    title = serializers.CharField(read_only=True, allow_null=True)
    status = serializers.CharField(read_only=True, allow_null=True)
    document_version = serializers.CharField(read_only=True)

    class Meta(OnboardingSerializer.Meta):
        fields = ["title", "status", "document_version", *(name for name in OnboardingSerializer.Meta.fields if name != "document")]
        read_only_fields = fields


class CreateTaskSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    integration_id = serializers.IntegerField(min_value=1)


class CommandSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    action = serializers.CharField(max_length=128)
    descriptor_digest = serializers.CharField(max_length=96)
    values = serializers.DictField(child=serializers.JSONField(), default=dict)
    context = serializers.DictField(child=serializers.JSONField(), default=dict)


class CommandReceiptSerializer(serializers.Serializer):
    request_id = serializers.UUIDField(source="pk")
    state = serializers.CharField()
    error_code = serializers.CharField(allow_blank=True)


class DeleteTaskSerializer(CommandSerializer):
    action = serializers.ChoiceField(choices=[DELETE_ACTION], default=DELETE_ACTION)
    descriptor_digest = serializers.CharField(max_length=96, allow_blank=True, default="")


class UploadCommandSerializer(serializers.Serializer):
    command = serializers.JSONField()
    attachment = serializers.FileField(required=False)
    attachments = serializers.ListField(child=serializers.FileField(), required=False, default=list)

    def validate(self, attrs):
        if attrs.get("attachment") is not None and attrs["attachments"]:
            msg = "Use one advertised upload transport."
            raise serializers.ValidationError(msg)
        return attrs


def _dispatch(task):
    transaction.on_commit(lambda: process_dast_target_onboarding.delay(str(task.pk)), robust=True)


class OnboardingWriteThrottleMixin:
    throttle_classes = [SharedScopedRateThrottle]

    @property
    def throttle_scope(self):
        return "aist_dast_onboarding_write" if self.request.method in {"POST", "DELETE"} else None


@method_decorator(never_cache, name="dispatch")
class ProjectDastOnboardingAPI(OnboardingWriteThrottleMixin, AISTAPIView):
    authz = ResourcePolicy(
        resource=AISTProject,
        read=Action.PRODUCT_READ,
        write=Action.PROJECT_OPERATE,
        audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS], responses={200: OnboardingSummarySerializer(many=True)})
    def get(self, request, project_id):
        project = self.resolve(pk=project_id)
        tasks = self.authorized_queryset(resource=DastTargetOnboarding).filter(project=project).annotate(
            title=KeyTextTransform("title", "document"),
            status=KeyTextTransform("status", "document"),
            # Salted, so the version cannot confirm a guess about a value the document itself masks.
            document_version=MD5(Concat(
                Value(salted_hmac("aist.dast-onboarding", str(project.pk)).hexdigest()),
                Cast("document", TextField()), output_field=TextField())),
        ).defer("document")
        return Response(OnboardingSummarySerializer(tasks, many=True).data)

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS], request=CreateTaskSerializer,
                   responses={202: OnboardingSerializer})
    def post(self, request, project_id):
        project = self.resolve(pk=project_id)
        serializer = CreateTaskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        integration = self.resolve(
            resource=OrgIntegration, action=Action.ORG_MANAGE, pk=values["integration_id"],
            organization_id=project.organization_id, integration_type=OrgIntegrationType.DAST, is_active=True,
        )
        try:
            with transaction.atomic():
                task, _created = self.authorized_queryset(resource=DastTargetOnboarding).get_or_create(
                    pk=values["id"], defaults={"project": project, "integration": integration},
                )
                if task.project_id != project.pk or task.integration_id != integration.pk:
                    raise OnboardingConflict
                _dispatch(task)
        except IntegrityError as error:
            raise OnboardingConflict from error
        return Response(OnboardingSerializer(task).data, status=status.HTTP_202_ACCEPTED)


@method_decorator(never_cache, name="dispatch")
class DastOnboardingTaskAPI(OnboardingWriteThrottleMixin, AISTAPIView):
    authz = _PLATFORM_ONBOARDING_POLICY

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS], responses={200: OnboardingSerializer})
    def get(self, request, task_id):
        task = self.resolve(pk=task_id)
        return Response(OnboardingSerializer(task).data)

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS], request=DeleteTaskSerializer,
                   responses={202: CommandReceiptSerializer})
    def delete(self, request, task_id):
        task = self.resolve(pk=task_id)
        self.resolve(resource=OrgIntegration, action=Action.ORG_MANAGE, pk=task.integration_id,
                     organization_id=task.project.organization_id)
        serializer = DeleteTaskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._enqueue(request, task, serializer.validated_data)

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS],
                   request={"application/json": CommandSerializer, "multipart/form-data": UploadCommandSerializer},
                   responses={202: CommandReceiptSerializer})
    def post(self, request, task_id):
        task = self.resolve(pk=task_id)
        self.resolve(resource=OrgIntegration, action=Action.ORG_MANAGE, pk=task.integration_id,
                     organization_id=task.project.organization_id)
        attachment = None
        attachments = None
        data = request.data
        if request.content_type.startswith("multipart/form-data"):
            upload = UploadCommandSerializer(data=data)
            upload.is_valid(raise_exception=True)
            data = upload.validated_data["command"]
            attachment = upload.validated_data.get("attachment")
            attachments = upload.validated_data["attachments"] if attachment is None else None
        serializer = CommandSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        return self._enqueue(request, task, serializer.validated_data, attachment=attachment, attachments=attachments)

    def _enqueue(self, request, task, values, *, attachment=None, attachments=None):
        try:
            command = enqueue_command(
                task, requester=request.user,
                api_token=request.auth if isinstance(request.auth, AISTApiToken) else None,
                attachment=attachment,
                attachments=attachments,
                **values,
            )
        except (OnboardingCommandError, TargetOnboardingContractError) as error:
            raise OnboardingConflict(str(error)) from error
        _dispatch(task)
        return Response(CommandReceiptSerializer(command).data,
                        status=status.HTTP_202_ACCEPTED)


@method_decorator(never_cache, name="dispatch")
class DastOnboardingCommandAPI(AISTAPIView):
    authz = _PLATFORM_ONBOARDING_POLICY

    @extend_schema(tags=[AISTApiTag.INTEGRATIONS], responses={200: CommandReceiptSerializer})
    def get(self, request, task_id, request_id):
        task = self.resolve(pk=task_id)
        command = self.resolve(resource=DastTargetOnboardingCommand, pk=request_id, task=task, requester=request.user)
        return Response(CommandReceiptSerializer(command).data)
