from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import transaction
from dojo.models import DojoMeta, Product
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied

from aist.authz import Action, queryset_for_action
from aist.default_script import DEFAULT_ENTRYPOINT_SCRIPT
from aist.models import (
    AISTProject,
    AISTProjectScript,
    AISTProjectVersion,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    RepositoryInfo,
    ScmType,
    VersionType,
)
from aist.tasks.integrations import ScmProjectMetadata
from aist.utils.pipeline_imports import _load_analyzers_config

if TYPE_CHECKING:
    from celery import Task
    from django.contrib.auth.base_user import AbstractBaseUser

logger = logging.getLogger(__name__)

# The provider metadata fetch runs in a Celery worker (it can start a VPN sidecar); the view waits this long.
_SOURCE_FETCH_TIMEOUT_SECONDS = 60


class ScmImportError(APIException):

    """A refused import; the API exception handler answers it with its status and detail."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "The repository cannot be imported."
    default_code = "scm_import_refused"


class ScmIntegrationNotFoundError(ScmImportError):

    """The organization has no active integration of the type, or the provider does not know the repository."""

    status_code = status.HTTP_404_NOT_FOUND
    default_code = "scm_import_not_found"


class ScmSourceUnavailableError(ScmImportError):

    """The provider could not be reached, answered with an error, or reported no repository path."""

    status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "scm_import_source_unavailable"


class ScmImportConflictError(ScmImportError):

    """The product, repository or project already belongs elsewhere."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "scm_import_conflict"


@dataclass(frozen=True, slots=True)
class ScmImportSource:

    """
    The organization integration an import goes through and the repository metadata its provider reported.

    ``metadata.path_with_namespace`` is ``[owner/]name`` and is never empty.
    """

    integration: OrgIntegration
    metadata: ScmProjectMetadata

    @classmethod
    def from_task_result(cls, integration: OrgIntegration, result: dict) -> ScmImportSource:
        """Build from a provider fetch task's successful result."""
        metadata = ScmProjectMetadata.from_task_result(result)
        if not metadata.path_with_namespace.strip("/"):
            msg = "The provider reported no repository path."
            raise ScmSourceUnavailableError(msg)
        return cls(integration=integration, metadata=metadata)

    @property
    def repo_owner(self) -> str:
        return self.metadata.path_with_namespace.strip("/").rpartition("/")[0]

    @property
    def repo_name(self) -> str:
        return self.metadata.path_with_namespace.strip("/").rpartition("/")[2]


@dataclass(frozen=True)
class ScmBindingCredentials:

    """What authenticates the platform to the repository: an organization integration or a GitHub App installation."""

    org_integration: OrgIntegration | None = None
    installation_id: int | None = None

    def __post_init__(self):
        if (self.org_integration is None) == (self.installation_id is None):
            msg = "A repository binding takes exactly one of an organization integration or an installation id."
            raise ValueError(msg)


@dataclass(frozen=True)
class ScmImportRequest:

    """
    Everything ``import_scm_project`` needs, resolved by the caller's
    provider-specific view/Celery task before the generic workflow runs.
    """

    request_user: AbstractBaseUser
    organization: Organization
    scm_type: ScmType
    binding_model: type
    credentials: ScmBindingCredentials
    repo_owner: str
    repo_name: str
    description: str
    inferred_base: str
    supported_languages: list[str]
    auto_analyze: bool
    # Default branch resolved by the caller's own VPN-aware fetch (e.g.
    # fetch_gitea_project_info), if any. Threading it through here lets us
    # seed the initial AISTProjectVersion directly — the post_save signal
    # (aist.celery_signals.create_default_master_version) that would
    # otherwise derive it has no VPN/proxy awareness and silently falls back
    # to "master" when the org's SCM integration is only reachable via VPN.
    default_branch: str = ""

    @property
    def repo_full(self) -> str:
        return f"{self.repo_owner}/{self.repo_name}" if self.repo_owner else self.repo_name


def fetch_scm_import_source(
    *,
    organization: Organization,
    integration_type: OrgIntegrationType,
    fetch_task: Task,
    reference: object,
) -> ScmImportSource:
    """
    Resolve the organization's active integration of ``integration_type`` and fetch the repository's metadata.

    ``fetch_task`` runs in a Celery worker, which can reach the provider through the integration's VPN.
    Raises ``ScmIntegrationNotFoundError`` for a missing integration or an unknown repository and
    ``ScmSourceUnavailableError`` for a provider failure.
    """
    label = integration_type.label
    integration = (
        OrgIntegration.objects.filter(organization=organization, integration_type=integration_type, is_active=True)
        .order_by("pk")
        .first()
    )
    if integration is None:
        msg = f"No active {label} integration found for this organization."
        raise ScmIntegrationNotFoundError(msg)
    try:
        result = fetch_task.delay(integration.pk, reference).get(timeout=_SOURCE_FETCH_TIMEOUT_SECONDS)
    except Exception as exc:
        msg = f"{label} fetch timed out or failed."
        raise ScmSourceUnavailableError(msg) from exc
    if not result.get("ok"):
        if result.get("response_code") == status.HTTP_404_NOT_FOUND:
            msg = f"{label} project not found"
            raise ScmIntegrationNotFoundError(msg)
        msg = result.get("error") or f"{label} API error"
        raise ScmSourceUnavailableError(msg)
    return ScmImportSource.from_task_result(integration, result)


def analyzer_languages(raw_languages) -> list[str]:
    """The analyzer language names for a provider's language statistics."""
    return _load_analyzers_config().convert_languages(raw_languages or {})


def seed_imported_project(project: AISTProject, default_branch: str) -> AISTProjectVersion | None:
    """
    Give a newly imported project its initial script and default-branch version.

    Call inside the import transaction, only when the project was just created.
    Seeding the real default branch here — resolved by the caller's VPN-aware
    fetch — pre-empts create_default_master_version's own "master" fallback
    lookup, which has no VPN/proxy awareness. Returns the branch version, or
    ``None`` when the default branch is unknown.
    """
    AISTProjectScript.create_initial_for_project(project, DEFAULT_ENTRYPOINT_SCRIPT)
    if not default_branch:
        return None
    version, _ = AISTProjectVersion.objects.get_or_create(
        project=project,
        version=default_branch,
        version_type=VersionType.GIT_BRANCH,
    )
    return version


def queue_import_auto_analyze(project: AISTProject, version: AISTProjectVersion | None) -> None:
    """
    Queue Claude analysis for the branch version this import created, after commit.

    Without such a version (default branch unknown, or the project already
    existed) nothing is queued: analysis always targets an explicit branch, and
    the user picks one later with Regenerate.
    """
    if version is None:
        logger.warning(
            "Project %s: import created no default-branch version; auto-analyze not queued. "
            "Use Regenerate with a chosen branch.",
            project.id,
        )
        return
    from aist.tasks.claude import analyze_project_after_import  # noqa: PLC0415

    project_id, version_id = project.id, version.id
    transaction.on_commit(lambda: analyze_project_after_import.delay(project_id, version_id))


def import_scm_project(req: ScmImportRequest) -> tuple[AISTProject, str]:
    """
    Shared "import a repo into AIST" workflow for every SCM binding
    (GitHub/GitLab/Gerrit/Gitea/...).

    Providers differ only in *how* they resolve the fields on
    ``ScmImportRequest`` — that part stays in each provider's own
    ``api/<provider>_integration.py`` view alongside its provider-specific
    Celery task. Everything after that (Product / RepositoryInfo / binding /
    AISTProject / DojoMeta creation, org-conflict checks) is identical across
    providers, so it lives here once.

    Returns ``(aist_project, repo_full)``. Raises ``PermissionDenied`` when a product
    of that name exists that the caller may not operate, and ``ScmImportConflictError``
    when the product, repository or project belongs elsewhere. The workflow is one
    transaction: a refused import leaves no product, metadata or binding change.
    """
    repo_full = req.repo_full
    product_type = req.organization.ensure_product_type()

    initial_version = None
    with transaction.atomic():
        product, created_product = Product.objects.get_or_create(
            name=repo_full,
            defaults={"prod_type": product_type, "description": req.description or "Empty description. Admin, fix me"},
        )
        if not created_product:
            editable = queryset_for_action(resource=Product, action=Action.PROJECT_OPERATE, user=req.request_user)
            if not editable.filter(pk=product.pk).exists():
                msg = "You may not import into the existing product of this name."
                raise PermissionDenied(msg)
            if product.prod_type_id != product_type.id:
                msg = "Product already exists under another product type. Move it first or choose another organization."
                raise ScmImportConflictError(msg)

        DojoMeta.objects.update_or_create(
            product=product,
            name="scm-type",
            defaults={"value": req.scm_type.value.lower()},
        )

        repo_info, _ = RepositoryInfo.objects.get_or_create(
            type=req.scm_type,
            repo_owner=req.repo_owner,
            repo_name=req.repo_name,
            defaults={"base_url": req.inferred_base},
        )
        # RepositoryInfo has no organization of its own: a repository another project (in this or another
        # organization) already owns is refused before anything about it changes.
        if AISTProject.objects.filter(repository=repo_info).exclude(product=product).exists():
            msg = "Repository is already linked to another project."
            raise ScmImportConflictError(msg)

        aist_project, project_created = AISTProject.objects.get_or_create(
            product=product,
            defaults={
                "supported_languages": req.supported_languages,
                "compilable": False,
                "profile": {},
                "repository": repo_info,
            },
        )
        if not project_created:
            if aist_project.organization_id and aist_project.organization_id != req.organization.id:
                msg = "Project is already linked to another organization."
                raise ScmImportConflictError(msg)
            _link_repository(aist_project, repo_info)

        # The binding's credentials change only after every conflict check has passed, so a refused
        # import never repoints a repository at this caller's credentials.
        _bind_credentials(req.binding_model.objects.get_or_create(scm=repo_info)[0], req.credentials)

        if project_created:
            initial_version = seed_imported_project(aist_project, req.default_branch)

    if req.auto_analyze and aist_project.repository:
        queue_import_auto_analyze(aist_project, initial_version)

    return aist_project, repo_full


def _link_repository(project: AISTProject, repo_info: RepositoryInfo) -> None:
    """Re-importing an existing project links it to the repository; its languages stay as the administrator set them."""
    if project.repository_id != repo_info.id:
        project.repository = repo_info
        project.save(update_fields=["repository"])


def _bind_credentials(binding, credentials: ScmBindingCredentials) -> None:
    """Point the repository's binding at ``credentials``."""
    updates: list[str] = []
    if credentials.org_integration is not None and binding.org_integration_id != credentials.org_integration.pk:
        binding.org_integration = credentials.org_integration
        updates.append("org_integration")
    if credentials.installation_id is not None and binding.installation_id != credentials.installation_id:
        binding.installation_id = credentials.installation_id
        updates.append("installation_id")
    if updates:
        binding.save(update_fields=updates)
