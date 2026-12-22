from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.models import Organization, OrgIntegrationType, ScmGiteaBinding, ScmType
from aist.scm_import import (
    ScmBindingCredentials,
    ScmImportRequest,
    analyzer_languages,
    fetch_scm_import_source,
    import_scm_project,
)
from aist.tasks.integrations import fetch_gitea_project_info


class OptionalIntField(serializers.IntegerField):
    def to_internal_value(self, data):
        if data in {None, ""}:
            return None
        return super().to_internal_value(data)


class ImportGiteaRequestSerializer(serializers.Serializer):
    # Gitea project is "owner/repo" (no arbitrary nested subgroups, unlike GitLab).
    repo_full_name = serializers.CharField(required=True, allow_blank=False, max_length=255)
    organization_id = OptionalIntField(required=True, allow_null=False)
    auto_analyze = serializers.BooleanField(default=False, required=False)


class ImportGiteaResponseSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    product_name = serializers.CharField()
    aist_project_id = serializers.IntegerField()
    repository_id = serializers.IntegerField()
    repo_full = serializers.CharField()


class ImportProjectFromGiteaAPI(AISTAPIView):

    """
    Create Product + RepositoryInfo(GITEA) + ScmGiteaBinding + AISTProject
    from a Gitea "owner/repo" full name.

    Gitea-specific concerns only (request shape, integration resolution,
    metadata fetch via the Gitea Celery task); the generic Product/AISTProject
    creation workflow shared by every SCM provider lives in
    ``aist.scm_import.import_scm_project``.
    """

    authz = ResourcePolicy(
        resource=Organization,
        read=Action.PROJECT_CREATE,
        write=Action.PROJECT_CREATE,
        audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(
        request=ImportGiteaRequestSerializer,
        responses={201: OpenApiResponse(ImportGiteaResponseSerializer)},
        tags=[AISTApiTag.GITEA.value],
        summary="Import project from Gitea",
        description="Creates Product and AISTProject from a Gitea 'owner/repo' full name.",
    )
    def post(self, request, *args, **kwargs):
        serializer = ImportGiteaRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        repo_full_name = serializer.validated_data["repo_full_name"].strip().strip("/")
        if not repo_full_name or "/" not in repo_full_name:
            return Response({"detail": "repo_full_name must be 'owner/repo'."}, status=status.HTTP_400_BAD_REQUEST)

        organization = self.resolve(pk=serializer.validated_data.get("organization_id"))
        source = fetch_scm_import_source(
            organization=organization,
            integration_type=OrgIntegrationType.GITEA,
            fetch_task=fetch_gitea_project_info,
            reference=repo_full_name,
        )
        aist_project, repo_full = import_scm_project(ScmImportRequest(
            request_user=request.user,
            organization=organization,
            scm_type=ScmType.GITEA,
            binding_model=ScmGiteaBinding,
            credentials=ScmBindingCredentials(org_integration=source.integration),
            repo_owner=source.repo_owner,
            repo_name=source.repo_name,
            description=source.metadata.description,
            inferred_base=source.metadata.inferred_base,
            supported_languages=analyzer_languages(source.metadata.langs_raw),
            auto_analyze=serializer.validated_data.get("auto_analyze", False),
            default_branch=source.metadata.default_branch,
        ))

        out = ImportGiteaResponseSerializer(
            {
                "product_id": aist_project.product_id,
                "product_name": aist_project.product.name,
                "aist_project_id": aist_project.id,
                "repository_id": aist_project.repository_id,
                "repo_full": repo_full,
            },
        )
        return Response(out.data, status=status.HTTP_201_CREATED)
