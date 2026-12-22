"""Organizations and their integrations."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import contextmanager

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import DomainNameValidator
from django.db import models, transaction
from dojo.models import Product_Type
from encrypted_model_fields.fields import EncryptedCharField

from aist.integrations.dast_config import (
    DastConfigError,
    DastIntegrationConfig,
)
from aist.integrations.google import validate_google_credentials
from aist.integrations.outbound import DESTINATION_NOT_PERMITTED, OutboundError, check_destination, outbound_session
from aist.integrations.resolver import ResolvedIntegration

logger = logging.getLogger(__name__)


class GoogleLoginMode(models.TextChoices):
    DISABLED = "disabled", "Disabled"
    WORKSPACE = "workspace", "Selected Google Workspaces"
    EMAILS = "emails", "Selected email addresses"
    ANY = "any", "Any Google account (approval required)"


class Organization(models.Model):

    """
    Simple organization/group entity for AIST projects.

    Project ownership is derived through the organization's Product_Type;
    AISTProject intentionally has no duplicated organization foreign key.
    """

    created = models.DateTimeField(auto_now_add=True, editable=False)
    updated = models.DateTimeField(auto_now=True)

    name = models.CharField(max_length=255, unique=True)
    description = models.TextField(blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    product_type = models.OneToOneField(
        Product_Type,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aist_organization",
    )

    ai_default_filter = models.JSONField(null=True, blank=True, default=None)
    google_login_mode = models.CharField(max_length=16, choices=GoogleLoginMode.choices, default=GoogleLoginMode.DISABLED)
    google_workspace_domains = ArrayField(
        models.CharField(max_length=253, validators=[DomainNameValidator()]), default=list, blank=True,
    )
    google_allowed_emails = ArrayField(models.EmailField(), default=list, blank=True)
    google_accept_requests = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def clean(self):
        super().clean()
        if self.google_login_mode == GoogleLoginMode.WORKSPACE and not self.google_workspace_domains:
            raise ValidationError({"google_workspace_domains": "Enter at least one Workspace domain."})
        if self.google_login_mode == GoogleLoginMode.EMAILS and not self.google_allowed_emails:
            raise ValidationError({"google_allowed_emails": "Enter at least one email address."})

    def ensure_product_type(self) -> Product_Type:
        if self.product_type_id:
            return self.product_type
        product_type, _ = Product_Type.objects.get_or_create(name=self.name)
        self.product_type = product_type
        self.save(update_fields=["product_type"])
        return product_type


class OrgIntegrationType(models.TextChoices):
    GITLAB = "GITLAB", "GitLab"
    GITHUB = "GITHUB", "GitHub"
    SLACK = "SLACK", "Slack"
    EMAIL = "EMAIL", "Email"
    VPN = "VPN", "VPN"
    CLAUDE_CODE = "CLAUDE_CODE", "Claude Code"
    GERRIT = "GERRIT", "Gerrit"
    GITEA = "GITEA", "Gitea"
    DAST = "DAST", "DAST"
    BUILD_ENV = "BUILD_ENV", "Build environment"
    GOOGLE_AUTH = "GOOGLE_AUTH", "Google Auth"

    @classmethod
    def platform_administered(cls) -> frozenset[OrgIntegrationType]:
        """Types whose rows only a platform administrator may create, change, validate or remove."""
        return frozenset({cls.DAST, cls.BUILD_ENV})

    @classmethod
    def project_overridable(cls) -> frozenset[OrgIntegrationType]:
        """Types a project may override; Google sign-in belongs to the organization only."""
        return frozenset(cls) - {cls.GOOGLE_AUTH}

    @property
    def connection_fields(self) -> tuple[str, ...]:
        """
        The config keys that name the system this type's secret is sent to.

        Changing one, or the VPN route, needs the secret again (a GitHub API address cannot
        change at all), and no project override may set one. A DAST connection is replaced only
        as a whole provider bundle, so it has none here.
        """
        return _CONNECTION_FIELDS.get(self, ())


_CONNECTION_FIELDS: dict[OrgIntegrationType, tuple[str, ...]] = {
    OrgIntegrationType.GITLAB: ("base_url",),
    OrgIntegrationType.GITEA: ("base_url",),
    OrgIntegrationType.GERRIT: ("base_url",),
    OrgIntegrationType.GITHUB: ("base_api_url",),
}
# Where a type's requests go when its config names no address.
GITHUB_API_URL = "https://api.github.com"
_DEFAULT_CONNECTION_URLS: dict[OrgIntegrationType, str] = {
    OrgIntegrationType.GITLAB: "https://gitlab.com",
    OrgIntegrationType.GITHUB: GITHUB_API_URL,
    OrgIntegrationType.CLAUDE_CODE: "https://api.anthropic.com",
}


class IntegrationConnectionError(ValueError):

    """A change of the system an integration's secret is sent to, without that secret."""


class IntegrationDestinationError(IntegrationConnectionError):

    """A connection address that is malformed or names the platform itself."""


def _address_value(value: object) -> str:
    """A connection address as stored text; raises IntegrationDestinationError for anything but text."""
    if value is None:
        return ""
    if not isinstance(value, str):
        msg = "A connection address must be text."
        raise IntegrationDestinationError(msg)
    return value.strip()


def bind_connection(
    *,
    previous: Mapping[str, object],
    new: Mapping[str, object],
    addresses: tuple[str, ...],
    stored_secret: str,
    new_secret: str | None,
) -> str:
    """
    The secret to store once a connection moves from ``previous`` to ``new``.

    ``new_secret`` None keeps the stored secret, "" clears it, any other value replaces it. Every
    key of ``new`` that names an address (``addresses``) must be text a configuration may point at.
    Raises IntegrationDestinationError for such an address, and IntegrationConnectionError when a
    connection value changes while the stored secret would be kept: a stored secret is never sent
    to a system it was not entered for.
    """
    for field in addresses:
        url = _address_value(new.get(field))
        if url:
            try:
                check_destination(url)
            except OutboundError as exc:
                raise IntegrationDestinationError(DESTINATION_NOT_PERMITTED) from exc

    def normalized(values: Mapping[str, object], field: str) -> object:
        value = values.get(field)
        return _address_value(value).rstrip("/") if field in addresses else value

    changed = any(normalized(new, field) != normalized(previous, field) for field in new.keys() | previous.keys())
    if changed and new_secret is None and (stored_secret or "").strip():
        msg = "Changing where this integration connects requires entering the secret again."
        raise IntegrationConnectionError(msg)
    return stored_secret if new_secret is None else new_secret


class TlsKeyType(models.TextChoices):

    """The OpenVPN inline block a VPN's TLS key belongs in; the tag is the value."""

    TLS_AUTH = "tls-auth", "tls-auth"
    TLS_CRYPT = "tls-crypt", "tls-crypt"
    TLS_CRYPT_V2 = "tls-crypt-v2", "tls-crypt-v2"


class VpnLinkViolation(models.TextChoices):
    NOT_VPN = "NOT_VPN", "The selected integration is not a VPN integration."
    OTHER_ORGANIZATION = "OTHER_ORGANIZATION", "VPN integration must belong to the same organization."
    INACTIVE = "INACTIVE", "The selected VPN integration is disabled."


def vpn_link_violations(vpn: OrgIntegration, *, organization_id: int | None) -> tuple[VpnLinkViolation, ...]:
    """
    Every reason ``vpn`` cannot route the traffic of something owned by ``organization_id``.

    A VPN link must point to an active VPN-type integration of the same organization; an empty
    result means it does.
    """
    violations = []
    if vpn.integration_type != OrgIntegrationType.VPN:
        violations.append(VpnLinkViolation.NOT_VPN)
    if organization_id is None or vpn.organization_id != organization_id:
        violations.append(VpnLinkViolation.OTHER_ORGANIZATION)
    if not vpn.is_active:
        violations.append(VpnLinkViolation.INACTIVE)
    return tuple(violations)


def resolve_bound_vpn(vpn: OrgIntegration | None, *, organization_id: int | None) -> ResolvedIntegration | None:
    """``vpn`` ready for the sidecar when it may route ``organization_id``'s traffic, else None."""
    if vpn is None:
        return None
    violations = vpn_link_violations(vpn, organization_id=organization_id)
    if violations:
        logger.warning(
            "VPN link ignored (%s): vpn=%s organization=%s",
            ", ".join(violations), vpn.pk, organization_id,
        )
        return None
    return ResolvedIntegration(integration=vpn, config=dict(vpn.config or {}))


class OrgIntegration(models.Model):

    """
    Org-level credential/config store for external integrations.

    ``secret`` is encrypted at rest and never returned by the API.
    ``config`` holds non-secret settings (base_url, channel, from_email …).
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="integrations")
    integration_type = models.CharField(max_length=32, choices=OrgIntegrationType.choices)
    name = models.CharField(max_length=255)
    config = models.JSONField(default=dict, blank=True)
    secret = EncryptedCharField(max_length=4096, blank=True, default="")
    is_active = models.BooleanField(default=True)
    vpn_integration = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        limit_choices_to={"integration_type": "VPN"},
        related_name="dependent_integrations",
        help_text=(
            "VPN integration to route this integration's requests through. "
            "Must be a VPN-type integration in the same organization."
        ),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("organization", "integration_type", "name")]
        ordering = ["organization", "integration_type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization"], condition=models.Q(integration_type="GOOGLE_AUTH"),
                name="one_google_auth_integration_per_org",
            ),
            # Claude integrations are single-credential per org by design
            # (OAuth-token model with one active subscription). Other
            # integration types intentionally allow multiple active rows
            # per org (e.g. several GitHub PATs bound to different repos),
            # so the constraint is partial and scoped to CLAUDE_CODE only.
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(integration_type="CLAUDE_CODE", is_active=True),
                name="one_active_claude_integration_per_org",
            ),
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(integration_type="DAST", is_active=True),
                name="one_active_dast_integration_per_org",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.organization.name} / {self.integration_type} / {self.name}"

    def clean(self):
        super().clean()
        errors = {}
        if self.integration_type == OrgIntegrationType.GOOGLE_AUTH:
            validate_google_credentials(self.config, self.secret)
            if self.vpn_integration_id is not None:
                errors["vpn_integration"] = "Google Auth does not use a project VPN."
        if self.integration_type == OrgIntegrationType.DAST:
            try:
                DastIntegrationConfig.from_snapshot(self.config or {})
            except DastConfigError as exc:
                errors["config"] = str(exc)
        if self.vpn_integration_id is not None:
            violations = vpn_link_violations(self.vpn_integration, organization_id=self.organization_id)
            if violations:
                errors["vpn_integration"] = violations[0].label
        if errors:
            raise ValidationError(errors)

    def replace_build_env(self, variables: Mapping[str, str | None]) -> None:
        """Make ``variables`` the whole set of build-environment variables; a ``None`` value keeps the stored one."""
        with transaction.atomic():
            # Concurrent replacements of one set are serialized on this integration's row.
            type(self).objects.select_for_update().filter(pk=self.pk).first()
            for name, value in variables.items():
                if value is not None:
                    self.build_env_vars.update_or_create(name=name, defaults={"value": value})
            self.build_env_vars.exclude(name__in=list(variables)).delete()

    def get_dast_config(self) -> DastIntegrationConfig:
        if self.integration_type != OrgIntegrationType.DAST:
            msg = "DAST config requested for a non-DAST integration."
            raise DastConfigError(msg)
        return DastIntegrationConfig.from_snapshot(self.config or {})

    def connection_url(self) -> str | None:
        """The address this integration's requests go to, or None for a type that makes none."""
        itype = OrgIntegrationType(self.integration_type)
        if itype == OrgIntegrationType.DAST:
            return self.get_dast_config().gateway_url
        for field in itype.connection_fields:
            value = (self.config or {}).get(field)
            value = value.strip() if isinstance(value, str) else ""
            if value:
                return value.rstrip("/")
        return _DEFAULT_CONNECTION_URLS.get(itype)

    def apply_connection(self, config: object, secret: str | None, *, vpn_integration_id: int | None) -> None:
        """
        Take ``config``, ``secret`` and the VPN route as this integration's connection; see :func:`bind_connection`.

        For a type with connection fields, the VPN route counts as one: moving the secret onto
        another route needs it again. A GitHub API address never changes, because its credential
        is the App installation's token, which no one can enter again here. Raises
        IntegrationDestinationError for a config that is not an object or names a refused address.
        """
        if not isinstance(config, Mapping):
            msg = "The configuration must be an object."
            raise IntegrationDestinationError(msg)
        itype = OrgIntegrationType(self.integration_type)
        addresses = itype.connection_fields
        previous = {field: (self.config or {}).get(field) for field in addresses}
        new = {field: config.get(field) for field in addresses}
        if addresses:
            previous["vpn_integration"] = self.vpn_integration_id
            new["vpn_integration"] = vpn_integration_id
        if itype == OrgIntegrationType.GITHUB and self.pk and any(
            _address_value(new[field]).rstrip("/") != _address_value(previous[field]).rstrip("/") for field in addresses
        ):
            msg = "The GitHub API address of an integration cannot change; create a new integration instead."
            raise IntegrationConnectionError(msg)
        self.secret = bind_connection(
            previous=previous, new=new, addresses=addresses, stored_secret=self.secret or "", new_secret=secret,
        )
        self.config = dict(config)
        self.vpn_integration_id = vpn_integration_id

    @contextmanager
    def scoped_session(self, execution_id: str):
        """
        Yield a session that sends only to this integration's connection address.

        Requests go through the organization's VPN sidecar when a VPN may route this
        integration, otherwise directly; see :func:`aist.integrations.outbound.outbound_session`.
        Must run in a Celery worker (Docker socket access required for VPN sidecar).
        """
        from aist.utils.vpn import vpn_sidecar_context  # noqa: PLC0415

        url = self.connection_url()
        if url is None:
            msg = f"A {self.integration_type} integration makes no outbound requests."
            raise IntegrationConnectionError(msg)
        vpn_resolved = resolve_bound_vpn(self.vpn_integration, organization_id=self.organization_id)
        with vpn_sidecar_context(vpn_resolved, execution_id=execution_id) as (_, proxy_url), outbound_session(
            url, proxy_url=proxy_url,
        ) as session:
            yield session


class OrgIntegrationVPNSecret(models.Model):

    """
    Encrypted VPN credentials for an OrgIntegration of type VPN.

    Kept in a separate model so that each credential component is independently
    updatable and VPN-type-specific fields don't pollute OrgIntegration (which is
    shared by all integration types).

    ``ovpn_content`` is the primary field and accepts a full .ovpn file including
    inline <ca>/<cert>/<key> blocks.  The separate cert fields are optional extras:
    the sidecar entrypoint appends them only if the corresponding block is NOT already
    present in ``ovpn_content``, supporting both upload styles without user error.
    """

    integration = models.OneToOneField(
        OrgIntegration,
        on_delete=models.CASCADE,
        related_name="vpn_secret",
    )
    # Full .ovpn file — may already contain inline <ca>/<cert>/<key> blocks.
    # max_length=16384 accommodates enterprise configs with embedded certs.
    ovpn_content = EncryptedCharField(max_length=16384, blank=True, default="")
    # Optional separate PEM blocks (appended only if not already inline in ovpn_content)
    ca_cert = EncryptedCharField(max_length=8192, blank=True, default="")
    client_cert = EncryptedCharField(max_length=8192, blank=True, default="")
    client_key = EncryptedCharField(max_length=8192, blank=True, default="")
    tls_auth_key = EncryptedCharField(max_length=4096, blank=True, default="")
    # Which OpenVPN inline block holds tls_auth_key. Not sensitive; the sidecar writes the key back
    # under this tag, and the server drops packets when it is the wrong one.
    tls_key_type = models.CharField(max_length=16, choices=TlsKeyType.choices, default=TlsKeyType.TLS_AUTH)
    # Optional auth-user-pass credentials
    vpn_username = EncryptedCharField(max_length=512, blank=True, default="")
    vpn_password = EncryptedCharField(max_length=512, blank=True, default="")

    def __str__(self) -> str:
        return f"VPNSecret for {self.integration}"


class OrgIntegrationBuildEnvVar(models.Model):

    """One builder environment variable of a BUILD_ENV integration; ``value`` is encrypted at rest."""

    integration = models.ForeignKey(
        OrgIntegration,
        on_delete=models.CASCADE,
        related_name="build_env_vars",
    )
    name = models.CharField(max_length=128)
    value = EncryptedCharField(max_length=4096)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["integration", "name"], name="unique_build_env_var_name"),
        ]

    def __str__(self) -> str:
        return f"{self.integration} / {self.name}"
