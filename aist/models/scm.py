"""Source-control repositories, their per-host bindings, and pull requests."""

from __future__ import annotations

import base64
import binascii
import logging
from urllib.parse import quote, urlsplit

import gitlab
from asgiref.sync import async_to_sync
from django.core.validators import RegexValidator
from django.db import models
from django_github_app.models import Installation

from aist.integrations.outbound import outbound_session
from aist.integrations.scm_errors import ScmFetchError, SourceUnreadableError
from aist.models.organizations import GITHUB_API_URL

SCM_FILE_TIMEOUT_SECONDS = 10
_GITHUB_WEB = "https://github.com"
_GITHUB_RAW_CONTENT = "https://raw.githubusercontent.com"
_GITHUB_RAW_HEADERS = {"Accept": "application/vnd.github.raw"}


def _github_contents_url(api_url: str, repo_full: str, ref: str, path: str) -> str:
    """The contents API address of `path` at `ref` of `repo_full` on the GitHub API at `api_url`."""
    return f"{api_url}/repos/{repo_full}/contents/{quote(path.lstrip('/'), safe='/')}?ref={quote(ref, safe='')}"


_repo_part_validator = RegexValidator(
    regex=r"^[A-Za-z0-9._/\-]+$",
    message="Only letters, digits, dot, underscore, hyphen and slash are allowed.",
)


class ScmType(models.TextChoices):
    GITHUB = "GITHUB", "Github"
    GITLAB = "GITLAB", "Gitlab"
    GERRIT = "GERRIT", "Gerrit"
    GITEA = "GITEA", "Gitea"


class RepositoryInfo(models.Model):
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    type = models.CharField(max_length=64, choices=ScmType.choices, default=ScmType.GITHUB)
    repo_owner = models.CharField(max_length=100, validators=[_repo_part_validator])
    repo_name = models.CharField(max_length=100, validators=[_repo_part_validator])
    base_url = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["repo_owner", "repo_name", "type"])]

    def get_binding(self):
        mapping = {
            ScmType.GITHUB: "github_binding",
            ScmType.GITLAB: "gitlab_binding",
            ScmType.GERRIT: "gerrit_binding",
            ScmType.GITEA: "gitea_binding",
        }
        attr = mapping.get(self.type)
        return getattr(self, attr, None) if attr else None

    @property
    def clone_url(self) -> str:
        """
        The address a build or analysis clones from: the binding's integration server, with its credential when set.

        An unbound repository is cloned only from github.com. Raises SourceUnreadableError when no
        integration names the server; the repository's own ``base_url`` is never cloned from.
        """
        binding = self.get_binding()
        if binding is None:
            if self.is_public_github():
                return f"{_GITHUB_WEB}/{self.repo_full}.git"
            raise SourceUnreadableError
        url = binding.build_clone_url(self)
        if url:
            return url
        server = binding.server_url()
        if not server:
            raise SourceUnreadableError
        return f"{server}/{self.repo_full}.git"

    @property
    def repo_full(self) -> str:
        return f"{self.repo_owner}/{self.repo_name}"

    def is_public_github(self) -> bool:
        """Whether this is a github.com repository, the one host AIST reads without an integration."""
        return self.type == ScmType.GITHUB and self.base_url.strip().rstrip("/") in {"", _GITHUB_WEB}

    def host(self) -> str:
        """The repository's web address, used only for links opened in a browser."""
        if self.base_url:
            return self.base_url.rstrip("/")
        return _GITHUB_WEB if self.type == ScmType.GITHUB else "https://gitlab.com"

    @property
    def web_url(self) -> str:
        """The repository's browser address, without credentials; recorded on findings, never requested."""
        return f"{self.host()}/{self.repo_full}"

    def read_file(self, ref: str, path: str, *, proxy_url: str | None = None) -> bytes | None:
        """
        Return the bytes of `path` at `ref`, or None when the repository has no such file.

        `path` is relative to the repository root. A bound repository is read by its binding from the
        integration's own address with its credentials; an unbound repository only when it is a
        github.com repository, anonymously from github.com's raw-content host. The repository's own
        `base_url` is never requested. Raises SourceUnreadableError when no integration names a server
        to read from, ScmFetchError for any other failure status; connection errors, timeouts and
        refused destinations (OutboundError) propagate.
        """
        binding = self.get_binding()
        if binding is not None:
            return binding.read_file(self, ref, path, proxy_url=proxy_url)
        if not self.is_public_github():
            raise SourceUnreadableError
        url = f"{_GITHUB_RAW_CONTENT}/{self.repo_full}/{quote(ref, safe='')}/{quote(path.lstrip('/'), safe='/')}"
        return _read_scm_file(url, {}, proxy_url=proxy_url)


def _read_scm_file(url: str, headers: dict[str, str], *, proxy_url: str | None) -> bytes | None:
    """GET `url` without following a redirect: its body, None for 404, ScmFetchError for any other failure status."""
    response = outbound_session(url, proxy_url=proxy_url).get(
        url, headers=headers, timeout=SCM_FILE_TIMEOUT_SECONDS, allow_redirects=False,
    )
    if response.status_code == 404:
        return None
    if response.status_code >= 300:
        raise ScmFetchError(response.status_code)
    return response.content


def _inject_creds(host: str, creds: str) -> str:
    """
    Insert ``creds@`` right after the scheme of an ``https://`` or ``http://`` URL; any other value is returned as is.

    Self-hosted SCM instances are often reachable only over plain ``http://`` on an internal network.
    """
    for scheme in ("https://", "http://"):
        if host.startswith(scheme):
            return f"{scheme}{creds}@{host[len(scheme):]}"
    return host


class ScmGithubBinding(models.Model):

    """GitHub-specific binding for RepositoryInfo."""

    scm = models.OneToOneField(RepositoryInfo, on_delete=models.CASCADE, related_name="github_binding")
    installation_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    org_integration = models.ForeignKey(
        "OrgIntegration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"integration_type": "GITHUB"},
        related_name="+",
    )

    def api_url(self) -> str:
        """The GitHub API this installation's token belongs to: its integration's connection address, or github.com's."""
        return (self.org_integration.connection_url() if self.org_integration else None) or GITHUB_API_URL

    def server_url(self) -> str:
        """
        The GitHub web server of :meth:`api_url`.

        GitHub Enterprise Server serves its API under ``/api/v3``; GitHub Enterprise Cloud with data
        residency serves it on the ``api.`` subdomain of its ``ghe.com`` host.
        """
        api = self.api_url()
        if api == GITHUB_API_URL:
            return _GITHUB_WEB
        parsed = urlsplit(api)
        hostname = parsed.hostname or ""
        if hostname.startswith("api.") and hostname.endswith(".ghe.com"):
            return f"{parsed.scheme}://{hostname.removeprefix('api.')}"
        return api.removesuffix("/v3").removesuffix("/api")

    def host(self, scm: RepositoryInfo) -> str:
        return scm.host()

    def read_file(self, scm: RepositoryInfo, ref: str, path: str, *, proxy_url: str | None = None) -> bytes | None:
        """The bytes of `path` at `ref`, read through the installation's contents API with its token."""
        url = _github_contents_url(self.api_url(), scm.repo_full, ref, path)
        return _read_scm_file(url, {**self.get_auth_headers(), **_GITHUB_RAW_HEADERS}, proxy_url=proxy_url)

    def build_clone_url(self, scm: RepositoryInfo) -> str | None:
        logger = logging.getLogger("aist")
        if not self.installation_id:
            logger.warning("No installation ID for GitHub binding")
            return None
        inst = Installation.objects.filter(installation_id=self.installation_id).first()
        if not inst:
            logger.warning("No installation object for GitHub binding")
            return None
        token = async_to_sync(_aget_installation_access_token)(inst)
        if not token:
            logger.warning("No access token for GitHub binding installation_id=%s", self.installation_id)
            return None
        return f"{_inject_creds(self.server_url(), 'x-access-token:' + token)}/{scm.repo_full}.git"

    def build_blob_url(self, scm: RepositoryInfo, ref: str, path: str) -> str:
        # https://github.com/owner/repo/blob/<ref>/<path>
        fp = path.lstrip("/").replace("\\", "/")
        return f"{self.host(scm).rstrip('/')}/{scm.repo_full}/blob/{ref}/{fp}"

    def get_auth_headers(self) -> dict[str, str]:
        if not self.installation_id:
            return {}
        inst = Installation.objects.filter(installation_id=self.installation_id).first()
        if not inst:
            return {}
        token = async_to_sync(_aget_installation_access_token)(inst)
        if not token:
            return {}
        return {"Authorization": f"token {token}"}

    def get_project_info(self, scm: RepositoryInfo):
        logger = logging.getLogger("aist")

        owner = scm.repo_owner
        name = scm.repo_name

        if not self.installation_id:
            logger.warning("No installation ID for GitHub binding")
            return None
        installation = Installation.objects.filter(installation_id=self.installation_id).first()
        if not installation:
            logger.warning("No installation object for GitHub binding")
            return None

        try:
            data = async_to_sync(_aget_github_repo_info)(installation, owner, name)
        except Exception:
            logger.exception("Failed to fetch repo data from GitHub API for %s/%s", owner, name)
            return None

        return data


async def _aget_github_repo_info(installation: Installation, owner: str, name: str) -> dict:
    async with installation.get_gh_client() as gh:
        return await gh.getitem(f"/repos/{owner}/{name}")


async def _aget_installation_access_token(installation: Installation) -> str | None:
    async with installation.get_gh_client() as gh:
        return await installation.aget_access_token(gh)


class ScmGitlabBinding(models.Model):

    """GitLab-specific binding for RepositoryInfo."""

    scm = models.OneToOneField(RepositoryInfo, on_delete=models.CASCADE, related_name="gitlab_binding")
    org_integration = models.ForeignKey(
        "OrgIntegration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"integration_type": "GITLAB"},
        related_name="+",
    )

    def _token(self) -> str:
        """Personal access token from org integration."""
        if self.org_integration:
            return (self.org_integration.secret or "").strip()
        return ""

    def server_url(self) -> str:
        """The GitLab instance AIST's requests go to: the integration's ``base_url``, or gitlab.com."""
        return (self.org_integration.connection_url() if self.org_integration else None) or "https://gitlab.com"

    def host(self, scm: RepositoryInfo) -> str:
        return scm.host()

    def build_clone_url(self, scm: RepositoryInfo) -> str | None:
        token = self._token()
        if not token:
            return None
        # GitLab HTTPS clone with PAT: https://oauth2:<PAT>@gitlab.com/owner/repo.git
        return f"{_inject_creds(self.server_url(), 'oauth2:' + token)}/{scm.repo_full}.git"

    def build_blob_url(self, scm: RepositoryInfo, ref: str, path: str) -> str:
        # https://gitlab.com/group/repo/-/blob/<ref>/<path>
        fp = path.lstrip("/").replace("\\", "/")
        return f"{self.host(scm).rstrip('/')}/{scm.repo_full}/-/blob/{ref}/{fp}"

    def get_auth_headers(self) -> dict[str, str]:
        """Return API auth header for GitLab."""
        tok = self._token()
        return {"PRIVATE-TOKEN": tok} if tok else {}

    @staticmethod
    def _client(base: str, token: str | None, proxy_url: str | None, **options) -> gitlab.Gitlab:
        """
        Return a GitLab API client that sends only to `base`, authenticated by `token`, through `proxy_url` when set.

        Pagination keeps `base` even when GitLab names its own external address in the next-page links.
        """
        options["session"] = outbound_session(base, proxy_url=proxy_url)
        return gitlab.Gitlab(base, private_token=token or None, keep_base_url=True, **options)

    @staticmethod
    def _fetch_gitlab_project(base: str, token: str | None, repo_full: str, proxy_url: str | None):
        return ScmGitlabBinding._client(base, token, proxy_url).projects.get(repo_full)

    def read_file(self, scm: RepositoryInfo, ref: str, path: str, *, proxy_url: str | None = None) -> bytes | None:
        """
        The bytes of `path` at `ref`, read from the integration's GitLab with its token; None when there is no such file.

        Any other failure status raises ScmFetchError; connection errors and timeouts propagate.
        """
        client = self._client(self.server_url(), self._token(), proxy_url, timeout=SCM_FILE_TIMEOUT_SECONDS)
        try:
            return client.projects.get(scm.repo_full, lazy=True).files.raw(
                file_path=path, ref=ref, obey_rate_limit=False,
            )
        except gitlab.exceptions.GitlabError as exc:
            if exc.response_code == 404:
                return None
            raise ScmFetchError(exc.response_code or 502) from exc

    def get_project_info(self, scm: RepositoryInfo, *, proxy_url: str | None = None):
        logger = logging.getLogger("aist")
        base = self.server_url()
        token = self._token()

        try:
            project = self._fetch_gitlab_project(base, token, scm.repo_full, proxy_url)
        except gitlab.exceptions.GitlabGetError as exc:
            logger.warning(
                "GitLab API %s returned %s when requesting default branch for %s",
                base,
                exc.response_code,
                scm.repo_full,
            )
            return None
        except Exception:
            logger.exception("Failed to query GitLab API for default branch of %s", scm.repo_full)
            return None

        return project.attributes


class ScmGerritBinding(models.Model):

    """
    Gerrit-specific binding for RepositoryInfo.

    Gerrit has no owner/repo split: a project is a slash-path
    (e.g. ``platform/build/soong``). The import splits it by the last ``/`` so
    that ``scm.repo_full`` (``repo_owner`` + ``/`` + ``repo_name``)
    reconstructs the full project path loss-lessly. Authenticated REST and
    clone use the ``/a/`` path prefix with an HTTP password (Gerrit "HTTP
    credentials"); the HTTP user lives in ``org_integration.config["username"]``
    and the password in ``org_integration.secret``.
    """

    scm = models.OneToOneField(RepositoryInfo, on_delete=models.CASCADE, related_name="gerrit_binding")
    org_integration = models.ForeignKey(
        "OrgIntegration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"integration_type": "GERRIT"},
        related_name="+",
    )

    def _username(self) -> str:
        if self.org_integration:
            return ((self.org_integration.config or {}).get("username") or "").strip()
        return ""

    def _password(self) -> str:
        if self.org_integration:
            return (self.org_integration.secret or "").strip()
        return ""

    @staticmethod
    def _project_path(scm: RepositoryInfo) -> str:
        """
        Full Gerrit project path.

        Import splits the path by the last ``/`` into ``repo_owner``/``repo_name``;
        single-segment projects (e.g. ``All-Projects``) have an empty owner, so
        fall back to ``repo_name`` to avoid a leading slash in ``repo_full``.
        """
        return scm.repo_full if scm.repo_owner else scm.repo_name

    def server_url(self) -> str | None:
        """The Gerrit server AIST's requests go to: the integration's ``base_url``, or None without one."""
        return self.org_integration.connection_url() if self.org_integration else None

    def host(self, scm: RepositoryInfo) -> str:
        return scm.host()

    def build_clone_url(self, scm: RepositoryInfo) -> str | None:
        user = self._username()
        pw = self._password()
        server = self.server_url()
        if not user or not pw or not server:
            return None
        creds = f"{quote(user, safe='')}:{quote(pw, safe='')}"
        # Authenticated Gerrit HTTP clone: https://user:pass@host/a/<full/project/path>
        return f"{_inject_creds(server, creds)}/a/{self._project_path(scm)}"

    def build_blob_url(self, scm: RepositoryInfo, ref: str, path: str) -> str:
        # Gitiles browse URL: https://host/plugins/gitiles/<project>/+/<ref>/<path>
        fp = path.lstrip("/").replace("\\", "/")
        return f"{self.host(scm).rstrip('/')}/plugins/gitiles/{self._project_path(scm)}/+/{ref}/{fp}"

    def file_url(self, scm: RepositoryInfo, ref: str, path: str) -> str | None:
        """The Gerrit REST content endpoint of `path` at `ref` on the integration's server; its body is base64."""
        server = self.server_url()
        if not server:
            return None
        proj = quote(self._project_path(scm), safe="")
        ref_q = quote(ref or "master", safe="")
        fp = quote(path.lstrip("/").replace("\\", "/"), safe="")
        return f"{server}/a/projects/{proj}/branches/{ref_q}/files/{fp}/content"

    def read_file(self, scm: RepositoryInfo, ref: str, path: str, *, proxy_url: str | None = None) -> bytes | None:
        """
        The bytes of `path` at `ref`, read from the integration's Gerrit with its HTTP credentials.

        Gerrit answers the content base64-encoded. Raises SourceUnreadableError without an integration server.
        """
        url = self.file_url(scm, ref, path)
        if url is None:
            raise SourceUnreadableError
        content = _read_scm_file(url, self.get_auth_headers(), proxy_url=proxy_url)
        if content is None:
            return None
        try:
            return base64.b64decode(content)
        except binascii.Error as exc:
            raise ScmFetchError(502) from exc

    def get_auth_headers(self) -> dict[str, str]:
        user = self._username()
        pw = self._password()
        if not user or not pw:
            return {}
        token = base64.b64encode(f"{user}:{pw}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def get_project_info(self, scm: RepositoryInfo, *, proxy_url: str | None = None):
        import pygerrit2  # noqa: PLC0415

        logger = logging.getLogger("aist")
        base = self.server_url()
        if not base:
            return None
        user = self._username()
        pw = self._password()
        proj = quote(self._project_path(scm), safe="")
        try:
            auth = pygerrit2.HTTPBasicAuth(user, pw) if user and pw else None
            rest = pygerrit2.GerritRestAPI(url=base, auth=auth)
            rest.session = outbound_session(base, proxy_url=proxy_url)
            head = rest.get(f"/projects/{proj}/HEAD")
        except Exception:
            logger.exception("Failed to query Gerrit API for default branch of %s", scm.repo_full)
            return None

        default_branch = str(head or "").removeprefix("refs/heads/").strip() or "master"
        return {"default_branch": default_branch}


class ScmGiteaBinding(models.Model):

    """
    Gitea-specific binding for RepositoryInfo.

    Gitea projects are ``owner/repo`` like GitHub/GitLab (no arbitrary nested
    subgroups), so the import splits on the last ``/`` the same way GitLab
    paths do. Auth is a personal access token stored in
    ``org_integration.secret``, sent as ``Authorization: token <PAT>`` (Gitea's
    documented header format — not Bearer, not Basic). No dedicated Gitea
    Python client is vendored in this project, so REST calls use ``requests``
    directly against Gitea's stable ``/api/v1`` surface, same as the ad-hoc
    Gerrit raw-content fetch already does.
    """

    scm = models.OneToOneField(RepositoryInfo, on_delete=models.CASCADE, related_name="gitea_binding")
    org_integration = models.ForeignKey(
        "OrgIntegration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"integration_type": "GITEA"},
        related_name="+",
    )

    def _token(self) -> str:
        if self.org_integration:
            return (self.org_integration.secret or "").strip()
        return ""

    def server_url(self) -> str | None:
        """The Gitea server AIST's requests go to: the integration's ``base_url``, or None without one."""
        return self.org_integration.connection_url() if self.org_integration else None

    def host(self, scm: RepositoryInfo) -> str:
        return scm.host()

    def file_url(self, scm: RepositoryInfo, ref: str, path: str) -> str | None:
        """The raw-file API address of `path` at `ref` on the integration's server."""
        server = self.server_url()
        if not server:
            return None
        return f"{server}/api/v1/repos/{scm.repo_full}/raw/{quote(path, safe='')}?ref={quote(ref, safe='')}"

    def read_file(self, scm: RepositoryInfo, ref: str, path: str, *, proxy_url: str | None = None) -> bytes | None:
        """The bytes of `path` at `ref`, read from the integration's Gitea with its token; raises SourceUnreadableError without a server."""
        url = self.file_url(scm, ref, path)
        if url is None:
            raise SourceUnreadableError
        return _read_scm_file(url, self.get_auth_headers(), proxy_url=proxy_url)

    def build_clone_url(self, scm: RepositoryInfo) -> str | None:
        token = self._token()
        server = self.server_url()
        if not token or not server:
            return None
        # Gitea documented HTTPS clone with a personal access token as the
        # username: https://<token>@gitea.example.com/owner/repo.git
        return f"{_inject_creds(server, quote(token, safe=''))}/{scm.repo_full}.git"

    def build_blob_url(self, scm: RepositoryInfo, ref: str, path: str) -> str:
        # Gitea web UI browse URL: https://host/owner/repo/src/branch/<ref>/<path>
        fp = path.lstrip("/").replace("\\", "/")
        return f"{self.host(scm).rstrip('/')}/{scm.repo_full}/src/branch/{ref}/{fp}"

    def get_auth_headers(self) -> dict[str, str]:
        token = self._token()
        return {"Authorization": f"token {token}"} if token else {}

    def get_project_info(self, scm: RepositoryInfo, *, proxy_url: str | None = None):
        logger = logging.getLogger("aist")
        base = self.server_url()
        if not base:
            return None
        try:
            resp = outbound_session(base, proxy_url=proxy_url).get(
                f"{base}/api/v1/repos/{scm.repo_full}",
                headers=self.get_auth_headers(),
                timeout=15,
                allow_redirects=False,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            logger.exception("Failed to query Gitea API for default branch of %s", scm.repo_full)
            return None

        return {"default_branch": data.get("default_branch") or "master"}


class PullRequest(models.Model):
    project_version = models.ForeignKey(
        "AISTProjectVersion",
        on_delete=models.CASCADE,
        related_name="pull_requests",
    )

    repository = models.ForeignKey(
        RepositoryInfo,
        on_delete=models.CASCADE,
        related_name="pull_requests",
    )

    pr_number = models.PositiveIntegerField()

    base_ref = models.CharField(max_length=255, blank=True)
    head_ref = models.CharField(max_length=255, blank=True)
    is_from_fork = models.BooleanField(default=False)

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project_version", "repository", "pr_number"],
                name="uniq_pr_per_project_version",
            ),
        ]
        indexes = [
            models.Index(fields=["repository", "pr_number"]),
        ]

    def __str__(self):
        return f"{self.repository.repo_full}#{self.pr_number}->PV:{self.project_version_id}"
