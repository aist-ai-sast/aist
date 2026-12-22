from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.models import Organization, OrgIntegrationType, ScmGerritBinding, ScmType
from aist.scm_import import (
    ScmBindingCredentials,
    ScmImportRequest,
    analyzer_languages,
    fetch_scm_import_source,
    import_scm_project,
)
from aist.tasks.integrations import fetch_gerrit_project_info


class OptionalIntField(serializers.IntegerField):
    def to_internal_value(self, data):
        if data in {None, ""}:
            return None
        return super().to_internal_value(data)


class ImportGerritRequestSerializer(serializers.Serializer):
    # Gerrit project is a slash-path, e.g. "platform/build/soong".
    project_path = serializers.CharField(required=True, allow_blank=False, max_length=255)
    organization_id = OptionalIntField(required=True, allow_null=False)
    auto_analyze = serializers.BooleanField(default=False, required=False)


class ImportGerritResponseSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    product_name = serializers.CharField()
    aist_project_id = serializers.IntegerField()
    repository_id = serializers.IntegerField()
    repo_full = serializers.CharField()


class ImportProjectFromGerritAPI(AISTAPIView):

    """
    Create Product + RepositoryInfo(GERRIT) + ScmGerritBinding + AISTProject
    from a Gerrit project path.

    Gerrit-specific concerns only (request shape, metadata fetch via the Gerrit
    Celery task); the generic creation workflow shared by every SCM provider
    lives in ``aist.scm_import.import_scm_project``.
    """

    authz = ResourcePolicy(
        resource=Organization,
        read=Action.PROJECT_CREATE,
        write=Action.PROJECT_CREATE,
        audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(
        request=ImportGerritRequestSerializer,
        responses={201: OpenApiResponse(ImportGerritResponseSerializer)},
        tags=[AISTApiTag.GERRIT.value],
        summary="Import project from Gerrit",
        description="Creates Product and AISTProject from a Gerrit project path.",
    )
    def post(self, request, *args, **kwargs):
        serializer = ImportGerritRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project_path = serializer.validated_data["project_path"].strip().strip("/")
        if not project_path:
            return Response({"detail": "project_path is required."}, status=status.HTTP_400_BAD_REQUEST)

        organization = self.resolve(pk=serializer.validated_data.get("organization_id"))
        source = fetch_scm_import_source(
            organization=organization,
            integration_type=OrgIntegrationType.GERRIT,
            fetch_task=fetch_gerrit_project_info,
            reference=project_path,
        )
        aist_project, repo_full = import_scm_project(ScmImportRequest(
            request_user=request.user,
            organization=organization,
            scm_type=ScmType.GERRIT,
            binding_model=ScmGerritBinding,
            credentials=ScmBindingCredentials(org_integration=source.integration),
            repo_owner=source.repo_owner,
            repo_name=source.repo_name,
            description=source.metadata.description,
            inferred_base=source.metadata.inferred_base,
            # Gerrit reports no language statistics; the administrator assigns languages after import.
            supported_languages=analyzer_languages(source.metadata.langs_raw),
            auto_analyze=serializer.validated_data.get("auto_analyze", False),
            default_branch=source.metadata.default_branch,
        ))

        out = ImportGerritResponseSerializer(
            {
                "product_id": aist_project.product_id,
                "product_name": aist_project.product.name,
                "aist_project_id": aist_project.id,
                "repository_id": aist_project.repository_id,
                "repo_full": repo_full,
            },
        )
        return Response(out.data, status=status.HTTP_201_CREATED)
