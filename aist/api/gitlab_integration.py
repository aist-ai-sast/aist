from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.models import Organization, OrgIntegrationType, ScmGitlabBinding, ScmType
from aist.scm_import import (
    ScmBindingCredentials,
    ScmImportRequest,
    analyzer_languages,
    fetch_scm_import_source,
    import_scm_project,
)
from aist.tasks.integrations import fetch_gitlab_project_info


class OptionalIntField(serializers.IntegerField):
    def to_internal_value(self, data):
        if data in {None, ""}:
            return None
        return super().to_internal_value(data)


class ImportGitlabRequestSerializer(serializers.Serializer):
    # GitLab numeric project id
    project_id = serializers.IntegerField(required=True)
    organization_id = OptionalIntField(required=True, allow_null=False)
    auto_analyze = serializers.BooleanField(default=False, required=False)


class ImportGitlabResponseSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    product_name = serializers.CharField()
    aist_project_id = serializers.IntegerField()
    repository_id = serializers.IntegerField()
    repo_full = serializers.CharField()


class ImportProjectFromGitlabAPI(AISTAPIView):

    """
    Create Product + RepositoryInfo(GITLAB) + ScmGitlabBinding + AISTProject
    from a GitLab project id.

    GitLab-specific concerns only (request shape, metadata fetch via the GitLab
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
        request=ImportGitlabRequestSerializer,
        responses={201: OpenApiResponse(ImportGitlabResponseSerializer)},
        tags=[AISTApiTag.GITLAB.value],
        summary="Import project from GitLab",
        description="Creates Product and AISTProject from GitLab project id (MVP).",
    )
    def post(self, request, *args, **kwargs):
        serializer = ImportGitlabRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = self.resolve(pk=serializer.validated_data.get("organization_id"))
        source = fetch_scm_import_source(
            organization=organization,
            integration_type=OrgIntegrationType.GITLAB,
            fetch_task=fetch_gitlab_project_info,
            reference=serializer.validated_data["project_id"],
        )
        aist_project, repo_full = import_scm_project(ScmImportRequest(
            request_user=request.user,
            organization=organization,
            scm_type=ScmType.GITLAB,
            binding_model=ScmGitlabBinding,
            credentials=ScmBindingCredentials(org_integration=source.integration),
            repo_owner=source.repo_owner,
            repo_name=source.repo_name,
            description=source.metadata.description,
            inferred_base=source.metadata.inferred_base,
            supported_languages=analyzer_languages(source.metadata.langs_raw),
            auto_analyze=serializer.validated_data.get("auto_analyze", False),
            default_branch=source.metadata.default_branch,
        ))

        out = ImportGitlabResponseSerializer(
            {
                "product_id": aist_project.product_id,
                "product_name": aist_project.product.name,
                "aist_project_id": aist_project.id,
                "repository_id": aist_project.repository_id,
                "repo_full": repo_full,
            },
        )
        return Response(out.data, status=status.HTTP_201_CREATED)
