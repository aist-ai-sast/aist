"""
REST API for organization member & per-project access management.

The organization policy scopes reads and writes. Invitations propose access.
OrganizationMembershipService applies it to active accounts.
"""
from __future__ import annotations

from django.core.paginator import Paginator
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response

from aist.api.common import StrictInput
from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authz import Action, AISTAPIView, ResourcePolicy
from aist.authz.members import InvitationAccess, InvitationAction, MemberAction
from aist.members.invitations import (
    EXPIRED,
    INVITE_COLUMNS,
    InvitationScope,
    add_user,
    list_invitations,
    manage_invitation,
    role_label,
)
from aist.members.service import OrganizationMembershipService
from aist.models import Invitation, Organization
from aist.utils.ordering import ordering_choices

# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------


class AISTProjectGrantSerializer(serializers.Serializer):
    project_id = serializers.IntegerField()
    product_id = serializers.IntegerField()
    project_name = serializers.CharField()
    role_id = serializers.IntegerField()
    role_name = serializers.CharField()


class AISTMemberSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()
    username = serializers.CharField()
    email = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    allowed_actions = serializers.ListField(child=serializers.ChoiceField(choices=list(MemberAction)), read_only=True)
    is_active = serializers.BooleanField()
    role_id = serializers.IntegerField(allow_null=True)
    role_name = serializers.CharField()
    membership_type = serializers.CharField()
    has_token = serializers.BooleanField()
    token_count = serializers.IntegerField()
    project_grants = AISTProjectGrantSerializer(many=True)
    denied_project_ids = serializers.ListField(child=serializers.IntegerField())


class AISTProjectGrantWriteSerializer(StrictInput):
    project_id = serializers.IntegerField()
    role_id = serializers.IntegerField()


class PlatformInviteSerializer(StrictInput):
    email = serializers.EmailField(max_length=254)
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")


class MembershipAssignmentSerializer(StrictInput):
    role_id = serializers.IntegerField(required=False, allow_null=True)
    project_grants = AISTProjectGrantWriteSerializer(many=True, required=False)


class AISTMemberInviteSerializer(PlatformInviteSerializer, MembershipAssignmentSerializer):
    pass


class AISTMemberRoleSerializer(serializers.Serializer):
    role_id = serializers.IntegerField()


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


class InvitationIssuedSerializer(serializers.Serializer):

    """The invitation an add-user request issued."""

    invitation_id = serializers.IntegerField()
    email = serializers.EmailField()


class _OrgMembersBaseAPI(AISTAPIView):

    """
    Resolves the managed organization and builds the membership service.

    The declared organization policy is the single management gate: an org the
    actor cannot manage yields 404.
    """

    authz = ResourcePolicy(resource=Organization, read=Action.ORG_MANAGE_READ, write=Action.ORG_MANAGE)

    def _service(self, request, org_id: int) -> OrganizationMembershipService:
        organization = self.resolve(pk=org_id)
        return OrganizationMembershipService(organization, request.user)


class _InvitationWriteAPI(_OrgMembersBaseAPI):
    throttle_scope = "aist_invite_email"

    def get_throttles(self):
        return [SharedScopedRateThrottle()] if self.request.method == "POST" else []


class AISTOrgMemberListCreateAPI(_InvitationWriteAPI):
    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="List organization members",
        parameters=[OpenApiParameter("org_id", int, OpenApiParameter.PATH)],
        responses={200: AISTMemberSerializer(many=True)},
    )
    def get(self, request, org_id: int):
        service = self._service(request, org_id)
        return Response(AISTMemberSerializer(service.list_members(), many=True).data)

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Invite / add an organization member",
        parameters=[OpenApiParameter("org_id", int, OpenApiParameter.PATH)],
        request=AISTMemberInviteSerializer,
        responses={201: InvitationIssuedSerializer},
    )
    def post(self, request, org_id: int):
        organization = self.resolve(pk=org_id)
        serializer = AISTMemberInviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        issued = add_user(actor=request.user, organization=organization, proposal=Invitation(**serializer.validated_data))
        return Response(InvitationIssuedSerializer(issued).data, status=status.HTTP_201_CREATED)


class AccessOptionsQuery(StrictInput):
    user_id = serializers.IntegerField(required=False, min_value=1)


class RoleOptionSerializer(serializers.Serializer):
    id = serializers.IntegerField(source="value")
    name = serializers.CharField()


class ProjectOptionSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    role_id = serializers.IntegerField(allow_null=True)
    allowed_actions = serializers.ListField(child=serializers.CharField())
    role_ids = serializers.ListField(child=serializers.IntegerField())


class MembershipOptionsSerializer(serializers.Serializer):
    roles = RoleOptionSerializer(many=True)
    default_role_id = serializers.IntegerField()
    role_ids = serializers.ListField(child=serializers.IntegerField())
    projects = ProjectOptionSerializer(many=True)


class AISTOrgMemberOptionsAPI(_OrgMembersBaseAPI):
    @extend_schema(tags=[AISTApiTag.MEMBERS.value], parameters=[AccessOptionsQuery], responses={200: MembershipOptionsSerializer})
    def get(self, request, org_id):
        service = self._service(request, org_id)
        query = AccessOptionsQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(MembershipOptionsSerializer(service.access_options(**query.validated_data)).data)


class InvitationQuerySerializer(StrictInput):
    q = serializers.CharField(required=False, max_length=254, allow_blank=True)
    status = serializers.ChoiceField(choices=[*Invitation.Status.values, EXPIRED], required=False, allow_blank=True)
    ordering = serializers.ChoiceField(choices=ordering_choices(INVITE_COLUMNS), required=False)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.ChoiceField(choices=[25, 50, 100], default=25)


class AdminInvitationQuerySerializer(InvitationQuerySerializer):
    scope = serializers.ChoiceField(choices=[scope.value for scope in InvitationScope], required=False, allow_blank=True)


class InvitationActionSerializer(StrictInput):
    invitation_id = serializers.IntegerField(min_value=1)
    revision = serializers.IntegerField(min_value=1)
    action = serializers.ChoiceField(choices=[action.value for action in InvitationAction])


class InvitationSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    revision = serializers.IntegerField()
    email = serializers.EmailField()
    invited_by = serializers.CharField(source="invited_by.username", default="")
    decided_by = serializers.CharField(source="decided_by.username", default="")
    decided_at = serializers.DateTimeField(allow_null=True)
    access = serializers.CharField()
    scope = serializers.CharField(source="scope_name")
    project_grants = serializers.SerializerMethodField()

    allowed_actions = serializers.SerializerMethodField()

    def get_allowed_actions(self, invite) -> list[str]:
        return list(self.context["access"].allowed_actions(invite))

    def get_project_grants(self, invite) -> list[dict]:
        names = self.context["access"].projects
        return [
            {"project_id": grant.project_id, "role_id": grant.role_id, "role_name": role_label(grant.role_id),
             "name": names[invite.organization_id, grant.project_id]}
            for grant in invite.access_proposal.project_grants
            if (invite.organization_id, grant.project_id) in names
        ]

    created = serializers.DateTimeField()
    expires_at = serializers.DateTimeField()
    status = serializers.CharField(source="state")
    delivery = serializers.CharField()


def invitation_page(records, query, *, actor):
    query.is_valid(raise_exception=True)
    params = dict(query.validated_data)
    page_size, number = params.pop("page_size"), params.pop("page")
    page = Paginator(list_invitations(records, **params), page_size).get_page(number)
    context = {"access": InvitationAccess(actor, page)}
    results = InvitationSerializer(page, many=True, context=context).data
    return {"count": page.paginator.count, "page": page.number, "results": results}


class AISTOrgInvitationsAPI(_InvitationWriteAPI):
    @extend_schema(tags=[AISTApiTag.MEMBERS.value], parameters=[InvitationQuerySerializer],
                   responses={200: OpenApiResponse(description="Paginated invitations")})
    def get(self, request, org_id):
        records = self.resolve(pk=org_id).invitations.all()
        return Response(invitation_page(records, InvitationQuerySerializer(data=request.query_params), actor=request.user))

    @extend_schema(tags=[AISTApiTag.MEMBERS.value], request=InvitationActionSerializer, responses={204: None})
    def post(self, request, org_id):
        records = self.resolve(pk=org_id).invitations.all()
        serializer = InvitationActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        manage_invitation(records, actor=request.user, **serializer.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AISTOrgMemberDetailAPI(_OrgMembersBaseAPI):

    @extend_schema(operation_id="aist_organizations_members_assign", tags=[AISTApiTag.MEMBERS.value],
                   request=MembershipAssignmentSerializer, responses={204: None})
    def post(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        serializer = MembershipAssignmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        service.assign_by_id(user_id, **serializer.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Change an organization member's role",
        request=AISTMemberRoleSerializer,
        responses={200: OpenApiResponse(description="Role updated")},
    )
    def patch(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        serializer = AISTMemberRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        service.change_role(user_id=user_id, role_id=serializer.validated_data["role_id"])
        return Response({"ok": True})

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Remove a member from the organization",
        responses={204: OpenApiResponse(description="Member removed")},
    )
    def delete(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        service.remove_member(user_id=user_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AISTOrgMemberResetPasswordAPI(_OrgMembersBaseAPI):
    throttle_classes = [SharedScopedRateThrottle]
    throttle_scope = "aist_reset_password_email"

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Email a member a set-password link",
        request=None,
        responses={200: OpenApiResponse(description="Reset email sent")},
    )
    def post(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        service.reset_password(user_id=user_id)
        return Response({"ok": True})


class AISTOrgMemberResetAccessAPI(_OrgMembersBaseAPI):

    """
    Explicit, deliberate way back to full org access for a restricted member.

    The only path that clears ``OrgMemberAccessScope.restricted`` — narrowing
    happens implicitly via grant/revoke, but broadening back to "sees every
    project" always requires this dedicated action, never a side effect of
    an emptied grant list.
    """

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Reset a restricted member to full organization access",
        request=None,
        responses={200: OpenApiResponse(description="Member reset to full access")},
    )
    def post(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        service.reset_to_full_access(user_id=user_id)
        return Response({"ok": True})


class AISTOrgMemberProjectGrantListCreateAPI(_OrgMembersBaseAPI):

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="List a member's per-project grants",
        responses={200: AISTProjectGrantSerializer(many=True)},
    )
    def get(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        grants = service.list_project_grants(user_id)
        return Response(AISTProjectGrantSerializer(grants, many=True).data)

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Grant a member access to a project",
        request=AISTProjectGrantWriteSerializer,
        responses={200: OpenApiResponse(description="Grant created")},
    )
    def post(self, request, org_id: int, user_id: int):
        service = self._service(request, org_id)
        serializer = AISTProjectGrantWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        service.grant_project(
            user_id=user_id,
            project_id=serializer.validated_data["project_id"],
            role_id=serializer.validated_data["role_id"],
        )
        return Response({"ok": True})


class AISTOrgMemberProjectGrantDetailAPI(_OrgMembersBaseAPI):

    @extend_schema(
        tags=[AISTApiTag.MEMBERS.value],
        summary="Revoke a member's access to a project",
        responses={204: OpenApiResponse(description="Grant revoked")},
    )
    def delete(self, request, org_id: int, user_id: int, project_id: int):
        service = self._service(request, org_id)
        service.revoke_project(user_id=user_id, project_id=project_id)
        return Response(status=status.HTTP_204_NO_CONTENT)
