import django_filters
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.providers.base import AuthProcess
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from dojo.decorators import dojo_ratelimit
from rest_framework.exceptions import APIException

from aist.authz.policy import Action, queryset_for_action
from aist.models import Organization
from aist.models.google_access import GoogleAccessRequest, GoogleRequestStatus
from aist.sso.config import discover_google_client, google_enabled
from aist.sso.decisions import GoogleAccessMode, GoogleDecision
from aist.sso.forms import (
    GoogleApprovalForm,
    GoogleDecisionForm,
    GoogleIntegrationForm,
    GoogleOrganizationForm,
    GooglePreparationForm,
    GoogleRequestFilterForm,
    GoogleStartForm,
)
from aist.sso.service import approve_request, prepare_account, reject_request, require_administrator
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
            request.aist_google_route = route
            provider = get_adapter(request).get_provider(request, "google")
            return provider.redirect(request, process=AuthProcess.LOGIN, data=route,
                                     auth_params={**provider.get_auth_params(), "login_hint": route["email"]})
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
    # No separate mail throttle: only superusers can decide a saved, single-use
    # request. Retries cannot send another approval or choose another recipient.
    require_administrator(request.user)
    application = get_object_or_404(GoogleAccessRequest, pk=pk)
    form = GoogleApprovalForm(request.POST if request.method == "POST" else None, actor=request.user,
                              initial={"organization": application.organization_id, "access": GoogleAccessMode.FULL})
    if request.method == "POST":
        decision = GoogleDecisionForm(request.POST)
        if decision.is_valid():
            try:
                if decision.cleaned_data["decision"] == GoogleDecision.REJECT:
                    reject_request(pk, actor=request.user)
                    return redirect("google_access_requests")
                if decision.cleaned_data["decision"] == GoogleDecision.PROJECTS:
                    # Preview choices without validating or making an access decision.
                    form = GoogleApprovalForm(actor=request.user, initial={field.name: field.value() for field in form})
                elif form.is_valid():
                    user = approve_request(pk, actor=request.user, approval=form.approval())
                    messages.success(request, "Access approved. The user can now sign in with Google.")
                    return redirect("view_user", uid=user.pk)
            except (ValueError, ValidationError, PermissionDenied, APIException) as exc:
                form.add_error(None, str(exc))
        else:
            form.add_error(None, "Choose approve, reject or load projects.")
    existing = get_user_model().objects.filter(email__iexact=application.email).first()
    return render(request, "aist/sso/review.html", {
        "application": application, "form": form, "existing": existing,
        "pending": application.status == GoogleRequestStatus.PENDING,
        "decisions": GoogleDecision,
    })


@require_http_methods(["GET", "POST"])
def prepare_user(request, uid):
    require_administrator(request.user)
    user = get_object_or_404(get_user_model(), pk=uid)
    form = GooglePreparationForm(request.POST if request.method == "POST" else None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            prepare_account(user, actor=request.user, organization=form.cleaned_data["organization"])
        except (ValueError, ValidationError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Google connection approved for this email for a limited time. Share the sign-in link with the user.")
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
    integration_post = request.method == "POST" and request.POST.get("section") == "integration"
    form = GoogleOrganizationForm(request.POST if request.method == "POST" and not integration_post else None, instance=organization)
    integration_form = GoogleIntegrationForm(request.POST if integration_post else None, organization=organization)
    if integration_post and integration_form.is_valid():
        try:
            with transaction.atomic():
                integration_form.save(request.user)
        except IntegrityError as exc:
            if "one_google_auth_integration_per_org" not in str(exc):
                raise
            integration_form.add_error(None, "A Google Auth integration was just created. Reload this page to edit it.")
        else:
            messages.success(request, "Google Auth integration saved.")
            return redirect("google_organization_policy", pk=pk)
    if request.method == "POST" and not integration_post and form.is_valid():
        form.save()
        messages.success(request, "Organization Google sign-in policy saved.")
        return redirect("google_organization_policy", pk=pk)
    return render(request, "aist/sso/organization.html", {
        "organization": organization, "form": form, "integration_form": integration_form,
        "request_url": request.build_absolute_uri(reverse("google_access_start")),
        "callback_url": request.build_absolute_uri(reverse("google_callback")),
    })
