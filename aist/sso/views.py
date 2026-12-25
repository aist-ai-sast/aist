import django_filters
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.password_validation import password_validators_help_texts
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from dojo.decorators import dojo_ratelimit
from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DRFValidationError

from aist.authz.permissions import require_administrator
from aist.authz.policy import Action, queryset_for_action
from aist.members.invitations import (
    accept,
    accept_existing,
    access_label,
    decline,
    from_token,
    has_account,
    invitation_projects,
    is_addressed_to,
    scope_label,
)
from aist.models import Organization, OrgIntegrationType
from aist.models.google_access import GoogleAccessRequest, GoogleRequestStatus
from aist.sso.adapters import start_google
from aist.sso.config import discover_google_client, google_enabled
from aist.sso.decisions import GoogleAccessMode, GoogleDecision, InvitationDecision, InvitationMethod, InvitationPage
from aist.sso.forms import (
    GoogleApprovalForm,
    GoogleDecisionForm,
    GoogleOrganizationForm,
    GooglePreparationForm,
    GoogleRequestFilterForm,
    GoogleStartForm,
)
from aist.sso.service import approve_request, prepare_account, prepare_requested_superuser, reject_request
from aist.utils.ordering import ORDERING_PARAM, TableOrderingFilter, requested_ordering


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
@dojo_ratelimit(key="ip")
def google_start(request):
    if not google_enabled():
        return render(request, "aist/sso/status.html", {"error": "Google sign-in is not configured."}, status=503)
    form = GoogleStartForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            route = discover_google_client(form.cleaned_data["email"])
        except PermissionDenied as exc:
            form.add_error("email", str(exc))
        else:
            if request.user.is_authenticated:
                logout(request)
            return start_google(request, route)
    return render(request, "aist/sso/start.html", {"form": form})


@never_cache
@require_http_methods(["GET"])
def google_status(request):
    application = GoogleAccessRequest.objects.filter(pk=request.session.get("aist_google_request_id")).first()
    return render(request, "aist/sso/status.html", {"application": application})


class AccessRequestFilter(django_filters.FilterSet):

    """The access-requests table's status and email filters and its column order; newest first by default."""

    status = django_filters.ChoiceFilter(choices=GoogleRequestStatus.choices, empty_label="All statuses")
    q = django_filters.CharFilter(
        field_name="email", lookup_expr="icontains", label="Email", max_length=254,
        widget=forms.TextInput(attrs={"placeholder": "Search email"}),
    )
    ordering = TableOrderingFilter(fields=(
        ("email", "email"),
        ("hosted_domain", "workspace"),
        ("organization__name", "organization"),
        ("status", "status"),
        ("created", "requested"),
    ))

    class Meta:
        model = GoogleAccessRequest
        fields = ()


class OrganizationPolicyOrdering(django_filters.FilterSet):

    """The column the organization sign-in table is ordered by; by name when none is asked for."""

    ordering = TableOrderingFilter(fields=(
        ("name", "organization"),
        ("google_login_mode", "policy"),
        ("google_accept_requests", "accepts"),
    ))

    class Meta:
        model = Organization
        fields = ()


@require_http_methods(["GET"])
def access_requests(request):
    require_administrator(request.user)
    filter_data = request.GET.copy()
    filter_data.setdefault("status", GoogleRequestStatus.PENDING)
    filter_data.setdefault("page_size", 25)
    filters = AccessRequestFilter(
        filter_data, queryset=GoogleAccessRequest.objects.select_related("organization", "decided_by"),
    )
    paging = GoogleRequestFilterForm(filter_data)
    page_size = paging.cleaned_data["page_size"] if paging.is_valid() else 25
    # A filter or page size that cannot be read shows nothing rather than everything; an unknown order keeps
    # the default.
    unreadable = paging.errors or filters.form.errors.keys() - {ORDERING_PARAM}
    applications = GoogleAccessRequest.objects.none() if unreadable else filters.qs
    return render(request, "aist/sso/requests.html", {
        "applications": Paginator(applications, page_size).get_page(request.GET.get("page", 1)),
        "filters": filters.form,
        "paging": paging,
        "ordering_param": ORDERING_PARAM, "ordering": requested_ordering(filters, ORDERING_PARAM),
    })


@require_http_methods(["GET", "POST"])
def review_request(request, pk):
    # No separate mail throttle: only superusers decide, and approval mail is sent once, when
    # the request closes, to the account it names.
    require_administrator(request.user)
    application = get_object_or_404(GoogleAccessRequest, pk=pk)
    existing = get_user_model().objects.filter(email__iexact=application.email).first()
    superuser = existing is not None and existing.is_superuser
    data = request.POST if request.method == "POST" else None
    form = GooglePreparationForm(data, actor=request.user, platform=True) if superuser else GoogleApprovalForm(
        data, actor=request.user, initial={"organization": application.organization_id, "access": GoogleAccessMode.FULL})
    if request.method == "POST":
        decision = GoogleDecisionForm(request.POST)
        if decision.is_valid():
            try:
                if decision.cleaned_data["decision"] == GoogleDecision.REJECT:
                    reject_request(pk, actor=request.user)
                    return redirect("google_access_requests")
                if form.is_valid() and superuser:
                    user = prepare_requested_superuser(pk, actor=request.user)
                    messages.success(request, _PREPARED)
                    return redirect("view_user", uid=user.pk)
                if form.is_valid():
                    user = approve_request(pk, actor=request.user, approval=form.approval())
                    messages.success(request, "Access approved. The user can now sign in with Google.")
                    return redirect("view_user", uid=user.pk)
            except APIException as exc:
                form.add_error(None, _first_detail(exc.detail))
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            except (ValueError, PermissionDenied) as exc:
                form.add_error(None, str(exc))
        else:
            form.add_error(None, "Choose approve or reject.")
    return render(request, "aist/sso/review.html", {
        "application": application, "form": form, "existing": existing, "superuser": superuser,
        "pending": application.status == GoogleRequestStatus.PENDING,
        "decisions": GoogleDecision,
    })


_PREPARED = "Google connection approved for this email for a limited time. Share the sign-in link with the user."


@require_http_methods(["GET", "POST"])
def prepare_user(request, uid):
    require_administrator(request.user)
    user = get_object_or_404(get_user_model(), pk=uid)
    form = GooglePreparationForm(request.POST if request.method == "POST" else None, actor=request.user, platform=user.is_superuser)
    if request.method == "POST" and form.is_valid():
        try:
            prepare_account(user, actor=request.user, organization=form.cleaned_data.get("organization"))
        except (ValueError, ValidationError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, _PREPARED)
            return redirect("view_user", uid=user.pk)
    return render(request, "aist/sso/prepare.html", {"target_user": user, "form": form})


@require_http_methods(["GET"])
def organization_policies(request):
    require_administrator(request.user)
    organizations = OrganizationPolicyOrdering(
        request.GET,
        queryset=queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=request.user).order_by("name"),
    ).qs
    return render(request, "aist/sso/organizations.html", {"organizations": organizations, "ordering_param": ORDERING_PARAM})


@require_http_methods(["GET", "POST"])
@transaction.atomic
def organization_policy(request, pk):
    require_administrator(request.user)
    organizations = queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=request.user)
    organization = get_object_or_404(organizations.select_for_update(no_key=True), pk=pk)
    form = GoogleOrganizationForm(request.POST if request.method == "POST" else None, instance=organization)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Organization Google sign-in policy saved.")
        return redirect("google_organization_policy", pk=pk)
    return render(request, "aist/sso/organization.html", {
        "organization": organization, "form": form, "integration": organization.integrations.filter(integration_type=OrgIntegrationType.GOOGLE_AUTH).first(),
        "request_url": request.build_absolute_uri(reverse("google_access_start")),
        "callback_url": request.build_absolute_uri(reverse("google_callback")),
    })


_INVITATION_TEMPLATE = "aist/sso/invitation.html"
_ACCESS_CHANGED = "Access changed. Contact the sender to review this invitation."


def _invitation_page(request, page: InvitationPage, *, status=200, **context):
    return render(request, _INVITATION_TEMPLATE, {**context, "page": page, "pages": InvitationPage}, status=status)


@never_cache
@csrf_protect
@sensitive_post_parameters("token", "new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
@dojo_ratelimit(key="ip")
def accept_invitation(request):
    if request.method == "GET":
        return _invitation_page(request, InvitationPage.OPENING)
    token = request.POST.get("token", "")
    context = {"token": token, "requirements": password_validators_help_texts(), "methods": InvitationMethod,
               "decisions": InvitationDecision}
    try:
        invite = from_token(token)
        context.update(invite=invite, access=access_label(invite), scope=scope_label(invite),
                       projects=invitation_projects([invite], actor=invite.invited_by).values())
        decision = request.POST.get("decision")
        if request.user.is_authenticated and decision == InvitationDecision.SIGN_OUT:
            logout(request)
        if request.user.is_authenticated:
            return _signed_in_invitation(request, context, invite, decision)
        return _anonymous_invitation(request, context, invite)
    except ValidationError as exc:
        return _invitation_page(request, InvitationPage.CHOOSE_METHOD, errors=exc.message_dict, **context)
    except (PermissionDenied, APIException, IntegrityError) as exc:
        message, status = _refusal(exc)
        return _invitation_page(request, InvitationPage.ERROR, status=status, error=message)


def _refusal(exc) -> tuple[str, int]:
    """The message and status an invitation refusal is shown with."""
    if isinstance(exc, PermissionDenied):
        return str(exc), 403
    if isinstance(exc, DRFValidationError):
        return _first_detail(exc.detail), 409
    return _ACCESS_CHANGED, 409


def _anonymous_invitation(request, context, invite):
    """A visitor who is not signed in: an existing account signs in first; a new one chooses a sign-in method."""
    if has_account(invite.email):
        return _invitation_page(request, InvitationPage.EXISTING_ACCOUNT, **context)
    route = _available_google_route(invite)
    method = request.POST.get("method")
    if method == InvitationMethod.GOOGLE and route:
        return start_google(request, route)
    if method is not None and method != InvitationMethod.PASSWORD:
        msg = "Choose an available sign-in method."
        raise PermissionDenied(msg)
    if method == InvitationMethod.PASSWORD:
        _accept_password(invite, request.POST)
        return _invitation_page(request, InvitationPage.ACCEPTED, accepted=invite.email)
    return _invitation_page(request, InvitationPage.CHOOSE_METHOD, google=bool(route), **context)


def _signed_in_invitation(request, context, invite, decision):
    """The signed-in invitee joins or declines; anyone else is asked to sign out."""
    if not is_addressed_to(invite, request.user):
        return _invitation_page(request, InvitationPage.OTHER_ACCOUNT, **context)
    if decision == InvitationDecision.JOIN:
        organization = accept_existing(request.user, invite.pk, invite.revision)
        return _invitation_page(request, InvitationPage.JOINED, joined=organization.name)
    if decision == InvitationDecision.DECLINE:
        decline(request.user, invite.pk, invite.revision)
        return _invitation_page(request, InvitationPage.DECLINED)
    return _invitation_page(request, InvitationPage.MEMBER_CHOICE, **context)


def _first_detail(detail):
    """The first message of a DRF error detail, however it is nested."""
    while isinstance(detail, (dict, list)):
        detail = next(iter(detail.values()), "") if isinstance(detail, dict) else (detail[0] if detail else "")
    return str(detail)


def _available_google_route(invite):
    try:
        return discover_google_client(invite.email, invitation=invite)
    except PermissionDenied:
        return None


def _accept_password(invite, data):
    def set_password(user, invitation):
        form = SetPasswordForm(user, data)
        if not form.is_valid():
            raise ValidationError(form.errors)
        form.save()

    accept(email=invite.email, invitation_id=invite.pk, revision=invite.revision, establish_identity=set_password)
