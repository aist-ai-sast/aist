from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from operator import itemgetter
from urllib.parse import quote

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django_github_app.models import Installation
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from aist.api.schema import AISTApiTag
from aist.authz import PLATFORM_ADMIN, Action, AISTAPIView, Audience, ResourcePolicy, queryset_for_action
from aist.authz.permissions import require_administrator
from aist.integrations.scm import repository_server_url
from aist.models import (
    AISTProject,
    Organization,
    ScmGithubBinding,
    ScmType,
)
from aist.scm_import import (
    ScmBindingCredentials,
    ScmImportConflictError,
    ScmImportRequest,
    analyzer_languages,
    import_scm_project,
)

STATE_SALT = "aist.github.connect"
STATE_MAX_AGE_SECONDS = 600
STATE_SESSION_NONCES_KEY = "aist_github_connect_nonces"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GithubConnectState:

    """The signed state of one administrator's "connect GitHub, then import into this organization" round trip."""

    user_id: int
    nonce: str
    organization_id: int | None = None

    def to_payload(self) -> dict[str, str | int | None]:
        return {
            "user_id": self.user_id,
            "nonce": self.nonce,
            "organization_id": self.organization_id,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> GithubConnectState:
        return cls(
            user_id=int(payload.get("user_id") or 0),
            nonce=str(payload.get("nonce") or ""),
            organization_id=_coerce_optional_int(payload.get("organization_id")),
        )


# Importing a repository creates a project whose source the platform builds: platform administrators only.
_PLATFORM_IMPORT_POLICY = ResourcePolicy(
    resource=Organization,
    read=Action.PROJECT_CREATE,
    write=Action.PROJECT_CREATE,
    audience=Audience.PLATFORM_ADMIN,
)


class GithubConnectStartImportSerializer(serializers.Serializer):
    organization_id = serializers.IntegerField()


class GithubConnectStartResponseSerializer(serializers.Serializer):
    redirect_url = serializers.URLField()


class GithubConnectCallbackSerializer(serializers.Serializer):
    state = serializers.CharField()
    installation_id = serializers.IntegerField(min_value=1)
    setup_action = serializers.CharField(required=False, allow_blank=True)


class GithubRepositorySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    private = serializers.BooleanField()
    default_branch = serializers.CharField(allow_blank=True)


class GithubRepositoriesResponseSerializer(serializers.Serializer):
    installation_id = serializers.IntegerField()
    repositories = GithubRepositorySerializer(many=True)


class GithubImportRepositoriesQuerySerializer(serializers.Serializer):
    organization_id = serializers.IntegerField()
    installation_id = serializers.IntegerField(required=False, min_value=1)


class GithubImportExecuteSerializer(serializers.Serializer):
    organization_id = serializers.IntegerField()
    installation_id = serializers.IntegerField(min_value=1)
    repositories = serializers.ListField(
        child=serializers.RegexField(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"),
        min_length=1,
    )
    auto_analyze = serializers.BooleanField(default=False, required=False)


class GithubImportResultItemSerializer(serializers.Serializer):
    repo = serializers.CharField()
    aist_project_id = serializers.IntegerField(required=False)
    reason = serializers.CharField(required=False)
    detail = serializers.CharField(required=False)


class GithubImportExecuteResponseSerializer(serializers.Serializer):
    imported = GithubImportResultItemSerializer(many=True)
    skipped = GithubImportResultItemSerializer(many=True)
    failed = GithubImportResultItemSerializer(many=True)


class GithubImportConnectStartAPI(AISTAPIView):
    authz = _PLATFORM_IMPORT_POLICY

    @extend_schema(
        tags=[AISTApiTag.GITHUB.value],
        request=GithubConnectStartImportSerializer,
        responses={200: GithubConnectStartResponseSerializer},
        summary="Start GitHub import connect",
    )
    def post(self, request, *args, **kwargs):
        serializer = GithubConnectStartImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        org = self.resolve(id=serializer.validated_data["organization_id"])
        state = _create_state(
            GithubConnectState(
                user_id=request.user.id,
                nonce=_create_nonce(request),
                organization_id=org.id,
            ),
        )
        response = GithubConnectStartResponseSerializer({"redirect_url": _build_install_redirect_url(state)})
        return Response(response.data)


class GithubConnectCallbackAPI(AISTAPIView):
    # GitHub redirects the administrator who started the import back here (the App's Setup URL).
    authz = PLATFORM_ADMIN

    @extend_schema(
        tags=[AISTApiTag.GITHUB.value],
        parameters=[GithubConnectCallbackSerializer],
        responses={302: OpenApiResponse(description="Redirect to AIST admin page")},
        summary="GitHub connect callback",
    )
    def get(self, request, *args, **kwargs):
        serializer = GithubConnectCallbackSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)

        state = _load_state(serializer.validated_data["state"])
        if state.user_id != request.user.id:
            raise PermissionDenied(_("GitHub connect state does not belong to current user."))
        _consume_nonce_or_raise(request, state.nonce)

        installation_id = serializer.validated_data["installation_id"]
        _ensure_installation_exists(installation_id)

        if state.organization_id is None:
            raise serializers.ValidationError({"state": "organization_id is required."})
        _get_organization_for_import_or_403(request.user, state.organization_id)
        cache.set(_import_installation_cache_key(request.user.id, state.organization_id), installation_id, timeout=1800)
        target = reverse("aist:aist_project_list")
        query = f"organization_id={state.organization_id}&github_installation_id={installation_id}"
        return redirect(f"{target}?{query}")


class GithubImportRepositoriesAPI(AISTAPIView):
    authz = _PLATFORM_IMPORT_POLICY

    @extend_schema(
        tags=[AISTApiTag.GITHUB.value],
        parameters=[GithubImportRepositoriesQuerySerializer],
        responses={200: GithubRepositoriesResponseSerializer},
        summary="List GitHub repositories for import",
    )
    def get(self, request, *args, **kwargs):
        serializer = GithubImportRepositoriesQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)

        org = self.resolve(id=serializer.validated_data["organization_id"])
        installation_id = serializer.validated_data.get("installation_id")
        if installation_id is None:
            installation_id = cache.get(_import_installation_cache_key(request.user.id, org.id))
        if not installation_id:
            raise serializers.ValidationError({"installation_id": "GitHub installation is not connected."})

        repos = _list_installation_repositories(int(installation_id))
        response = GithubRepositoriesResponseSerializer(
            {
                "installation_id": int(installation_id),
                "repositories": repos,
            },
        )
        return Response(response.data)


class GithubImportExecuteAPI(AISTAPIView):
    authz = _PLATFORM_IMPORT_POLICY

    @extend_schema(
        tags=[AISTApiTag.GITHUB.value],
        request=GithubImportExecuteSerializer,
        responses={200: GithubImportExecuteResponseSerializer},
        summary="Execute GitHub import",
    )
    def post(self, request, *args, **kwargs):
        serializer = GithubImportExecuteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        org = self.resolve(id=serializer.validated_data["organization_id"])
        installation_id = serializer.validated_data["installation_id"]
        requested_repos = serializer.validated_data["repositories"]

        repos_by_name = {repo["full_name"]: repo for repo in _list_installation_repositories(installation_id)}
        result: dict[str, list[dict[str, str | int]]] = {"imported": [], "skipped": [], "failed": []}

        auto_analyze = serializer.validated_data.get("auto_analyze", False)

        for repo_full in requested_repos:
            repo = repos_by_name.get(repo_full)
            if repo is None:
                result["failed"].append({"repo": repo_full, "reason": "repository_not_in_installation"})
                continue
            try:
                aist_project = _import_github_repository(
                    request_user=request.user,
                    installation_id=installation_id,
                    organization=org,
                    repo_full=repo_full,
                    auto_analyze=auto_analyze,
                )
            except ScmImportConflictError as exc:
                result["skipped"].append({"repo": repo_full, "reason": str(exc.detail)})
                continue
            except Exception as exc:
                logger.exception("GitHub import failed for repository %s", repo_full)
                result["failed"].append({"repo": repo_full, "reason": "import_failed", "detail": str(exc)})
                continue
            result["imported"].append({"repo": repo_full, "aist_project_id": aist_project.id})

        return Response(GithubImportExecuteResponseSerializer(result).data)


def _coerce_optional_int(value: object) -> int | None:
    if value in {None, ""}:
        return None
    return int(value)


def _import_installation_cache_key(user_id: int, organization_id: int) -> str:
    return f"aist:github:import_installation:{user_id}:{organization_id}"


def _create_nonce(request) -> str:
    nonce = secrets.token_urlsafe(24)
    nonces = request.session.get(STATE_SESSION_NONCES_KEY, [])
    nonces.append(nonce)
    request.session[STATE_SESSION_NONCES_KEY] = nonces[-20:]
    request.session.modified = True
    return nonce


def _consume_nonce_or_raise(request, nonce: str) -> None:
    nonces = request.session.get(STATE_SESSION_NONCES_KEY, [])
    if nonce not in nonces:
        raise serializers.ValidationError({"state": "Expired or already used state token."})
    nonces.remove(nonce)
    request.session[STATE_SESSION_NONCES_KEY] = nonces
    request.session.modified = True


def _create_state(state: GithubConnectState) -> str:
    return signing.dumps(state.to_payload(), salt=STATE_SALT)


def _load_state(raw_state: str) -> GithubConnectState:
    try:
        payload = signing.loads(raw_state, salt=STATE_SALT, max_age=STATE_MAX_AGE_SECONDS)
    except signing.BadSignature as exc:
        raise serializers.ValidationError({"state": "Invalid state token."}) from exc
    return GithubConnectState.from_payload(payload)


def _build_install_redirect_url(state: str) -> str:
    app_slug = ((settings.GITHUB_APP or {}).get("NAME") or "").strip()
    if not app_slug:
        raise serializers.ValidationError({"detail": "GitHub App name is not configured."})
    return f"https://github.com/apps/{quote(app_slug)}/installations/new?state={quote(state)}"


def _get_authorized_organizations_for_import(user):
    return queryset_for_action(resource=Organization, action=Action.PROJECT_CREATE, user=user)


def _get_organization_for_import_or_403(user, organization_id: int) -> Organization:
    org = get_object_or_404(
        _get_authorized_organizations_for_import(user),
        id=organization_id,
    )

    if org.product_type_id is None:
        require_administrator(user)
        org.ensure_product_type()

    return org


def _ensure_installation_exists(installation_id: int) -> Installation:
    installation, _ = Installation.objects.get_or_create(
        installation_id=installation_id,
        defaults={"data": {"app_slug": ((settings.GITHUB_APP or {}).get("NAME") or "")}},
    )
    return installation


def _list_installation_repositories(installation_id: int) -> list[dict[str, str | bool | int]]:
    installation = _ensure_installation_exists(installation_id)
    repos = async_to_sync(_alist_installation_repositories)(installation)
    return sorted(
        [
            {
                "id": int(repo.get("id") or 0),
                "full_name": str(repo.get("full_name") or ""),
                "private": bool(repo.get("private", False)),
                "default_branch": str(repo.get("default_branch") or ""),
            }
            for repo in repos
            if repo.get("full_name")
        ],
        key=itemgetter("full_name"),
    )


async def _alist_installation_repositories(installation: Installation) -> list[dict]:
    return await installation.aget_repos(params={"per_page": 100})


def _fetch_repository_details(installation_id: int, repo_full: str) -> tuple[dict, dict]:
    installation = _ensure_installation_exists(installation_id)
    return async_to_sync(_afetch_repository_details)(installation, repo_full)


async def _afetch_repository_details(installation: Installation, repo_full: str) -> tuple[dict, dict]:
    owner, name = repo_full.split("/", 1)
    async with installation.get_gh_client() as gh:
        details = await gh.getitem(f"/repos/{owner}/{name}")
        languages = await gh.getitem(f"/repos/{owner}/{name}/languages")
    return details, languages


def _import_github_repository(
    *,
    request_user,
    installation_id: int,
    organization: Organization,
    repo_full: str,
    auto_analyze: bool = False,
) -> AISTProject:
    """Import one repository of a GitHub App installation through the shared SCM import workflow."""
    owner, name = repo_full.split("/", 1)
    details, languages = _fetch_repository_details(installation_id, repo_full)
    html_url = (details.get("html_url") or f"https://github.com/{repo_full}").rstrip("/")
    aist_project, _ = import_scm_project(ScmImportRequest(
        request_user=request_user,
        organization=organization,
        scm_type=ScmType.GITHUB,
        binding_model=ScmGithubBinding,
        credentials=ScmBindingCredentials(installation_id=installation_id),
        repo_owner=owner,
        repo_name=name,
        description=details.get("description") or "",
        inferred_base=repository_server_url(html_url, repo_full, fallback="https://github.com"),
        supported_languages=analyzer_languages(languages),
        auto_analyze=auto_analyze,
        default_branch=details.get("default_branch") or "",
    ))
    return aist_project
