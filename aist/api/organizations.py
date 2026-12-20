from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.response import Response  # noqa: TC002

from aist.api.schema import AISTApiTag
from aist.authz import PUBLIC, Action, AISTAuthzMixin, queryset_for_action
from aist.authz.permissions import require_administrator
from aist.models import Organization
from aist.queries import get_visible_aist_organizations


class AISTOrganizationSerializer(serializers.ModelSerializer):

    """Serializer for Organization model used in AIST UI."""

    product_type_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Organization
        fields = ("id", "name", "description", "metadata", "product_type_id", "created", "updated")

    def create(self, validated_data):
        organization = super().create(validated_data)
        organization.ensure_product_type()
        organization.refresh_from_db()
        return organization


class OrganizationCreateAPI(AISTAuthzMixin, generics.ListCreateAPIView):

    """Create an Organization whose Product_Type owns its AIST projects."""

    authz = PUBLIC
    serializer_class = AISTOrganizationSerializer
    queryset = Organization.objects.all()

    def get_queryset(self):
        manage = self.request.query_params.get("manage", "").lower() == "true"
        if manage:
            return queryset_for_action(
                resource=Organization,
                action=Action.ORG_MANAGE,
                user=self.request.user,
            ).order_by("name")
        # Listing (non-manage) drives navigation, so it must include restricted
        # members who only hold per-project grants in the organization.
        return get_visible_aist_organizations(user=self.request.user).order_by("name")

    @extend_schema(
        tags=[AISTApiTag.ORGANIZATIONS.value],
        summary="Create organization",
        description="Creates an organization and its canonical project-owning product type.",
        request=AISTOrganizationSerializer,
        responses={201: OpenApiResponse(AISTOrganizationSerializer, description="Organization created")},
    )
    def post(self, request, *args, **kwargs) -> Response:
        require_administrator(request.user)
        return super().post(request, *args, **kwargs)

    @extend_schema(
        tags=[AISTApiTag.ORGANIZATIONS.value],
        summary="List organizations",
        description="Returns organizations available to the current user.",
        responses={200: OpenApiResponse(AISTOrganizationSerializer(many=True), description="Organizations list")},
    )
    def get(self, request, *args, **kwargs) -> Response:
        return super().get(request, *args, **kwargs)
