from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.project_scripts import AISTProjectResolvedScriptSerializer
from aist.api.schema import AISTApiTag
from aist.authz import Action, AISTAPIView, Audience, ResourcePolicy
from aist.models import AISTProject, AISTProjectScript, AISTProjectVersion
from aist.models.projects import ScriptSource


class AISTProjectVersionScriptUpdateSerializer(serializers.Serializer):
    script_id = serializers.IntegerField(allow_null=True)

    def validate_script_id(self, value):
        if value is None:
            return None
        project = self.context["project"]
        # Only project-scoped scripts are allowed; shared singleton must never be
        # set directly on a version (org isolation + historicity contract).
        allowed = AISTProjectScript.objects.filter(
            project=project,
            is_shared=False,
            pk=value,
        )
        if not allowed.exists():
            msg = (
                "Script not found or not accessible for this project. "
                "Only project-scoped scripts may be assigned to a version."
            )
            raise serializers.ValidationError(msg)
        return value


class ProjectVersionScriptUpdateAPI(AISTAPIView):

    """GET/PATCH endpoint for a project version's entrypoint script."""

    authz = ResourcePolicy(
        resource=AISTProject,
        read=Action.PRODUCT_READ,
        write=Action.PROJECT_OPERATE,
        audience=Audience.PLATFORM_ADMIN,
    )

    @extend_schema(
        methods=["get"],
        responses={
            200: AISTProjectResolvedScriptSerializer,
            404: OpenApiResponse(description="Project or version not found"),
        },
        tags=[AISTApiTag.PROJECTS.value],
        summary="Get version script",
        description=(
            "Returns the script used for a specific project version. "
            "If the version has no own script, returns the shared default — exactly "
            "what a pipeline for this version runs. The response "
            "includes `inherited` and `source` flags so the UI can label the script."
        ),
    )
    def get(self, request, project_id, version_id):
        project = self.resolve(id=project_id)

        try:
            version = AISTProjectVersion.objects.select_related("script").get(
                pk=version_id, project=project,
            )
        except AISTProjectVersion.DoesNotExist:
            return Response({"detail": "Version not found."}, status=status.HTTP_404_NOT_FOUND)

        source = ScriptSource.VERSION if version.script_id else ScriptSource.SHARED_DEFAULT
        return Response(AISTProjectResolvedScriptSerializer(
            version.effective_script, context={"source": source},
        ).data)

    @extend_schema(
        methods=["patch"],
        request=AISTProjectVersionScriptUpdateSerializer,
        responses={
            200: OpenApiResponse(description="Script updated"),
            400: OpenApiResponse(description="Validation failed"),
            404: OpenApiResponse(description="Project or version not found"),
        },
        tags=[AISTApiTag.PROJECTS.value],
        summary="Set version script override",
        description=(
            "Set or clear the script override for a specific project version. "
            "Pass script_id=null to clear the override (the version then runs the shared default)."
        ),
    )
    def patch(self, request, project_id, version_id):
        project = self.resolve(pk=project_id)

        try:
            version = AISTProjectVersion.objects.get(pk=version_id, project=project)
        except AISTProjectVersion.DoesNotExist:
            return Response({"detail": "Version not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = AISTProjectVersionScriptUpdateSerializer(
            data=request.data,
            context={"project": project},
        )
        serializer.is_valid(raise_exception=True)

        script_id = serializer.validated_data["script_id"]
        version.script_id = script_id
        version.save(update_fields=["script", "updated"])

        return Response({"script_id": version.script_id}, status=status.HTTP_200_OK)
