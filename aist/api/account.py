from __future__ import annotations

from functools import cached_property

from allauth.account.adapter import get_adapter
from django.contrib.auth import authenticate, get_user_model, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.utils.decorators import method_decorator
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.csrf import csrf_protect
from dojo.models import UserContactInfo
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.api.throttling import SharedScopedRateThrottle
from aist.authentication import SESSION_ONLY_AUTHENTICATION
from aist.authz import PUBLIC, AISTAPIView, manageable_integration_types
from aist.authz.accounts import (
    account_actions,
    can_manage_password,
    password_allowed,
    profile_editable,
)
from aist.authz.permissions import is_administrator
from aist.authz.policy import ResourceActions
from aist.members.accounts import end_credentials
from aist.queries import organization_memberships

User = get_user_model()


class AISTOrganizationMembershipSerializer(serializers.Serializer):
    organization_id = serializers.IntegerField()
    organization_name = serializers.CharField()
    role_id = serializers.IntegerField(allow_null=True)
    role_name = serializers.CharField()
    allowed_actions = serializers.SerializerMethodField()

    def get_allowed_actions(self, membership):
        return self.context["actions"].for_resource(membership.organization_id)


class AISTMeSerializer(serializers.ModelSerializer):
    allowed_actions = serializers.SerializerMethodField()
    organization_memberships = serializers.SerializerMethodField()
    account_label = serializers.SerializerMethodField()
    manageable_integration_types = serializers.SerializerMethodField(
        help_text="Integration types this account may create where it manages an organization's integrations.",
    )

    class Meta:
        model = User
        fields = (
            "username",
            "first_name",
            "last_name",
            "email",
            "account_label",
            "allowed_actions",
            "organization_memberships",
            "manageable_integration_types",
        )
        read_only_fields = ("account_label", "email")
        extra_kwargs = {
            "username": {"required": False},
            "first_name": {"required": False, "allow_blank": True},
            "last_name": {"required": False, "allow_blank": True},
        }

    @cached_property
    def actions(self):
        return ResourceActions.organizations(self.instance)

    def get_account_label(self, user) -> str:
        return "Admin" if is_administrator(user) else "Client"

    def get_allowed_actions(self, user) -> list[str]:
        return [*account_actions(user), *self.actions.navigation()]

    def get_manageable_integration_types(self, user) -> list[str]:
        return sorted(manageable_integration_types(user))

    def get_organization_memberships(self, obj) -> list[dict]:
        memberships = organization_memberships(obj)
        return AISTOrganizationMembershipSerializer(memberships, many=True, context={"actions": self.actions}).data

    def validate(self, attrs):
        user = self.instance or self.context["request"].user
        if not profile_editable(user):
            msg = "Profile editing is disabled by policy."
            raise serializers.ValidationError(msg)
        if "email" in self.initial_data:
            raise serializers.ValidationError({"email": "Email can only be changed in AIST Admin."})
        return attrs

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save(update_fields=list(validated_data))
        return instance


# Map Django password errors to API field names.
_FORM_FIELD_TO_SERIALIZER_FIELD = {
    "old_password": "current_password",
    "new_password1": "new_password",
    "new_password2": "new_password_confirm",
}


def _password_form_errors(form) -> dict[str, list[str]]:
    remapped: dict[str, list[str]] = {}
    for field, errors in form.errors.as_data().items():
        key = _FORM_FIELD_TO_SERIALIZER_FIELD.get(field, field)
        for error in errors:
            messages = ["New passwords do not match."] if error.code == "password_mismatch" else error.messages
            remapped.setdefault(key, []).extend(messages)
    return remapped


class AISTChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = User.objects.select_for_update().get(pk=self.context["request"].user.pk)
        if not can_manage_password(user):
            msg = "This account uses Google sign-in."
            raise serializers.ValidationError(msg)
        form = PasswordChangeForm(
            user=user,
            data={
                "old_password": attrs["current_password"],
                "new_password1": attrs["new_password"],
                "new_password2": attrs["new_password_confirm"],
            },
        )
        if not form.is_valid():
            raise serializers.ValidationError(_password_form_errors(form))
        self.context["password_form"] = form
        return attrs

    def save(self, **kwargs):
        request = self.context["request"]
        form: PasswordChangeForm = self.context["password_form"]
        user = form.save()
        update_session_auth_hash(request, user)
        end_credentials(user, keep_session_key=request.session.session_key)
        return user


class AISTAuthLoginSerializer(serializers.Serializer):
    username = serializers.CharField(trim_whitespace=True)
    password = serializers.CharField(trim_whitespace=False, write_only=True)


class AISTSetPasswordSerializer(serializers.Serializer):

    """Validate a reset token and set the user's chosen password."""

    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = self._user_from_uid(attrs["uid"])
        if user is None or not user.is_active or not password_allowed(user) or not default_token_generator.check_token(user, attrs["token"]):
            msg = "This link is invalid or has expired."
            raise serializers.ValidationError({"token": msg})
        form = SetPasswordForm(
            user=user,
            data={"new_password1": attrs["new_password"], "new_password2": attrs["new_password_confirm"]},
        )
        if not form.is_valid():
            raise serializers.ValidationError(_password_form_errors(form))
        self.context["set_password_form"] = form
        self.context["target_user"] = user
        return attrs

    @staticmethod
    def _user_from_uid(uid: str):
        try:
            pk = force_str(urlsafe_base64_decode(uid))
            return User.objects.select_for_update().get(pk=pk)
        except (User.DoesNotExist, ValueError, TypeError, OverflowError):
            return None

    def save(self, **kwargs):
        user = self.context["target_user"]
        self.context["set_password_form"].save()
        # A password set from a reset link replaces whatever was possibly compromised.
        end_credentials(user)
        # The user has now set their own password; clear any forced-reset flag.
        contact_info, _ = UserContactInfo.objects.get_or_create(user=user)
        if contact_info.force_password_reset:
            contact_info.force_password_reset = False
            contact_info.save(update_fields=["force_password_reset"])
        return user


class AISTMeAPI(AISTAPIView):
    authz = PUBLIC

    @extend_schema(
        tags=[AISTApiTag.PROFILE.value],
        summary="Current user account",
        responses={200: AISTMeSerializer},
    )
    def get(self, request):
        serializer = AISTMeSerializer(request.user, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        tags=[AISTApiTag.PROFILE.value],
        summary="Update current user account",
        request=AISTMeSerializer,
        responses={200: AISTMeSerializer},
    )
    def patch(self, request):
        serializer = AISTMeSerializer(
            request.user,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_200_OK)


class AISTMeChangePasswordAPI(AISTAPIView):
    authz = PUBLIC
    authentication_classes = SESSION_ONLY_AUTHENTICATION
    throttle_classes = [SharedScopedRateThrottle]
    throttle_scope = "aist_change_password"

    @extend_schema(
        tags=[AISTApiTag.PROFILE.value],
        summary="Change current user password",
        request=AISTChangePasswordSerializer,
        responses={200: OpenApiResponse(description="Password changed")},
    )
    @transaction.atomic
    def post(self, request):
        serializer = AISTChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({"ok": True}, status=status.HTTP_200_OK)


@method_decorator(csrf_protect, name="dispatch")
class AISTAuthLoginAPI(AISTAPIView):
    authz = PUBLIC
    permission_classes = [AllowAny]
    authentication_classes = SESSION_ONLY_AUTHENTICATION
    throttle_classes = [SharedScopedRateThrottle]
    throttle_scope = "aist_auth_login"

    @extend_schema(
        tags=[AISTApiTag.AUTH.value],
        summary="Login current client session",
        request=AISTAuthLoginSerializer,
        responses={204: OpenApiResponse(description="Logged in")},
    )
    def post(self, request):
        serializer = AISTAuthLoginSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        # The Django request, so a lockout recorded during authentication reaches the lockout middleware.
        user = authenticate(
            request=request._request,
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
        if user is None:
            return Response({"detail": "Invalid username or password."}, status=status.HTTP_401_UNAUTHORIZED)
        if not user.is_active:
            return Response({"detail": "User account is disabled."}, status=status.HTTP_401_UNAUTHORIZED)
        get_adapter(request).login(request, user, password_login=True)
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(csrf_protect, name="dispatch")
class AISTSetPasswordAPI(AISTAPIView):

    """Anonymous endpoint: set a password from an emailed reset link."""

    authz = PUBLIC
    permission_classes = [AllowAny]
    authentication_classes = SESSION_ONLY_AUTHENTICATION
    throttle_classes = [SharedScopedRateThrottle]
    throttle_scope = "aist_auth_set_password"

    @extend_schema(
        tags=[AISTApiTag.AUTH.value],
        summary="Set password from a reset link",
        request=AISTSetPasswordSerializer,
        responses={204: OpenApiResponse(description="Password set")},
    )
    @transaction.atomic
    def post(self, request):
        serializer = AISTSetPasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AISTAuthLogoutAPI(AISTAPIView):
    authz = PUBLIC
    authentication_classes = SESSION_ONLY_AUTHENTICATION

    @extend_schema(
        tags=[AISTApiTag.AUTH.value],
        summary="Logout current session",
        request=None,
        responses={204: OpenApiResponse(description="Logged out")},
    )
    def post(self, request):
        raw_request = getattr(request, "_request", request)
        if hasattr(raw_request, "session"):
            logout(raw_request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AISTAuthLogoutAllAPI(AISTAPIView):
    authz = PUBLIC
    authentication_classes = SESSION_ONLY_AUTHENTICATION

    @extend_schema(
        tags=[AISTApiTag.AUTH.value],
        summary="Logout all sessions and revoke all API tokens of the current user",
        request=None,
        responses={204: OpenApiResponse(description="Logged out from all sessions; API tokens revoked")},
    )
    def post(self, request):
        end_credentials(request.user)
        raw_request = getattr(request, "_request", request)
        if hasattr(raw_request, "session"):
            logout(raw_request)
        return Response(status=status.HTTP_204_NO_CONTENT)
