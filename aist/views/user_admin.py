"""Session-only platform operations. Tenant additions use the scoped members endpoint."""

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from dojo.decorators import dojo_ratelimit
from dojo.forms import ConfigurationPermissionsForm
from dojo.models import Dojo_User, Product_Type_Member
from dojo.user.authentication import reset_token_for_user
from dojo.user.ui.forms import EditDojoUserForm, UserContactInfoForm
from rest_framework.exceptions import APIException
from rest_framework.parsers import JSONParser

from aist.api.members import (
    AdminInvitationQuerySerializer,
    InvitationActionSerializer,
    InvitationIssuedSerializer,
    PlatformInviteSerializer,
    invitation_page,
)
from aist.authz.members import managed_organizations
from aist.authz.permissions import require_administrator
from aist.members.accounts import lock_address, release_tenant_memberships
from aist.members.email import send_action_email
from aist.members.invitations import add_user, manage_invitation, revoke_pending
from aist.models import GoogleAccountPolicy, Invitation, OrgMembershipHistory
from aist.models.organizations import GoogleLoginMode
from aist.sso.config import instance_google_enabled
from aist.utils.urls import public_url


@require_http_methods(["GET"])
def user_workspace(request, mode):
    require_administrator(request.user)
    return render(request, "dojo/add_user.html", {"mode": mode})


@csrf_protect
@require_http_methods(["GET", "POST"])
@dojo_ratelimit(key="ip")
def platform_invitations(request, *, create=False):
    require_administrator(request.user)
    records = Invitation.objects.all()
    try:
        if request.method == "GET":
            return JsonResponse(invitation_page(records, AdminInvitationQuerySerializer(data=request.GET), actor=request.user))
        payload = JSONParser().parse(request)
        if create:
            serializer = PlatformInviteSerializer(data=payload)
            serializer.is_valid(raise_exception=True)
            issued = add_user(actor=request.user, organization=None, proposal=Invitation(**serializer.validated_data))
            return JsonResponse(InvitationIssuedSerializer(issued).data, status=201)
        serializer = InvitationActionSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        manage_invitation(records, actor=request.user, **serializer.validated_data)
    except APIException as exc:
        return JsonResponse(exc.detail, safe=False, status=exc.status_code)
    return JsonResponse({"ok": True})


def _change_address(user, old_email):
    revoke_pending(Invitation.objects.filter(email__in=[old_email.lower(), user.email]))
    GoogleAccountPolicy.objects.filter(user=user, link_expires_at__isnull=False).delete()
    for address in {old_email, user.email} - {""}:
        transaction.on_commit(lambda recipient=address: send_action_email(
            recipient, "Your AIST email changed", heading="Account email updated",
            intro=f"An administrator changed the email on your AIST account from {old_email} to {user.email}. "
                  "Contact your administrator immediately if this was unexpected.",
            cta="Sign in to AIST", action_url=public_url(reverse("client_login")),
        ), robust=True)


class AccountForm(EditDojoUserForm):
    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.policy = getattr(self.instance, "google_policy", None)
        if self.policy and not self.policy.organization_id and not self.policy.link_expires_at:
            self.fields["sign_in_policy"] = forms.ModelChoiceField(
                label="Google policy after removal of superuser access", required=False,
                queryset=managed_organizations(actor).filter(
                    product_type_id__in=Product_Type_Member.objects.filter(user=self.instance).values("product_type_id"),
                ).exclude(google_login_mode=GoogleLoginMode.DISABLED),
                help_text="Choose a membership for an active account when removing platform access.",
            )

    def clean(self):
        values = super().clean()
        if not self.policy or not values.get("is_active"):
            return values
        if values.get("is_superuser"):
            if not self.instance.is_superuser and not self.policy.link_expires_at and not instance_google_enabled():
                self.add_error("is_superuser", "Configure the platform Google client first to keep sign-in available.")
        elif (
            "sign_in_policy" in self.fields
            and self.fields["sign_in_policy"].queryset.exists()
            and not values.get("sign_in_policy")
        ):
            # A demoted administrator with no membership has nothing to choose yet; the choice is asked
            # for once one is assigned.
            self.add_error("sign_in_policy", "Choose the organization that will manage Google sign-in.")
        return values

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if email != self.instance.email and not self.data.get("confirm_email"):
            msg = "Confirm the email change below."
            raise ValidationError(msg)
        if Dojo_User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            msg = "Another account uses this email."
            raise ValidationError(msg)
        return email


def _save_account(request, profile, contact, old_email):
    user = profile.instance
    if user.email != old_email:
        _change_address(user, old_email)
    if not user.is_superuser and (organization := profile.cleaned_data.get("sign_in_policy")):
        profile.policy.organization = organization
        profile.policy.save(update_fields=["organization"])
    profile.save()
    if user.is_superuser:
        release_tenant_memberships(user)
    contact.instance.user = user
    contact.save()
    if contact.cleaned_data.get("reset_api_token"):
        try:
            with transaction.atomic():
                reset_token_for_user(acting_user=request.user, target_user=user)
        except APIException as exc:
            messages.warning(request, f"Token reset failed. {exc.detail}")
    messages.success(request, "Account saved.")


@csrf_protect
@require_http_methods(["GET", "POST"])
@dojo_ratelimit(key="ip")
@transaction.atomic
def user_card(request, uid):
    require_administrator(request.user)
    users = Dojo_User.objects.all()
    data = request.POST if request.method == "POST" else None
    if data is not None:
        previous = get_object_or_404(users.only("email"), pk=uid).email
        addresses = {previous.lower(), data.get("email", "").strip().lower()} - {""}
        for address in sorted(addresses):
            lock_address(address)
        users = users.select_for_update()
    user = get_object_or_404(users, pk=uid)
    if data is not None and user.email != previous:
        messages.error(request, "This account changed during editing. Check the address and retry.")
        return redirect("view_user", uid=uid)
    old_email = user.email
    profile = AccountForm(data, instance=user, actor=request.user)
    contact = UserContactInfoForm(data, instance=getattr(user, "usercontactinfo", None), user=user)
    contact.fields["language"].help_text = "Preferred language for AIST Admin."
    if data is not None and profile.is_valid() and contact.is_valid():
        if user.pk == request.user.pk and (not user.is_active or not user.is_superuser):
            profile.add_error(None, "You cannot disable your own administrator access.")
        else:
            _save_account(request, profile, contact, old_email)
            return redirect("view_user", uid=uid)
    return render(request, "dojo/view_user.html", {
        "target_user": user, "profile": profile, "contact": contact, "old_email": old_email,
        "configuration": None if user.is_superuser else ConfigurationPermissionsForm(user=user),
        "membership_history": OrgMembershipHistory.objects.filter(target_user_id=uid).select_related("organization", "actor").order_by("-pk"),
    })
