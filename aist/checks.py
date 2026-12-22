"""Django checks for AIST security and execution-runtime invariants."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import yaml
from django.conf import settings
from django.core.checks import Error, Tags, register
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, ProgrammingError
from dojo.checks import SHIPPED_CREDENTIAL_KEYS, SHIPPED_SECRET_KEYS
from dojo.models import Global_Role

from aist.execution.contracts import PipelineExecutionKind
from aist.execution.leases import DEFAULT_EXECUTION_LEASE_POLICY
from aist.execution.registry import execution_driver_registry
from aist.models import PipelineExecutionLease
from aist.utils.bridge_client_factory import bridge_sync_timeout_seconds
from aist.utils.settings_values import positive_int_setting

AIST_EXECUTION_CHECK_TAG = "aist_execution"


@register(Tags.security)
def forbid_non_superuser_global_roles(app_configs, **kwargs):
    """AIST tenant isolation recognizes only ``is_superuser`` as a global bypass."""
    try:
        forbidden = Global_Role.objects.filter(
            group__isnull=False,
            role__isnull=False,
        ).exists() or Global_Role.objects.filter(
            role__isnull=False,
            user__is_superuser=False,
        ).exists()
    except (OperationalError, ProgrammingError):
        # The vendor table may not exist yet during first-install migration checks.
        return []
    if not forbidden:
        return []
    return [
        Error(
            "AIST forbids DefectDojo global roles for non-superusers and groups.",
            hint="Remove the Global_Role row; grant organization membership instead.",
            id="aist.E001",
        ),
    ]


# Kombu's Redis transport hands an unacknowledged message to another worker after this long by default.
_KOMBU_DEFAULT_VISIBILITY_TIMEOUT = 3600


@register(AIST_EXECUTION_CHECK_TAG)
def validate_local_triage_settings(app_configs, **kwargs):
    """
    Refuse to start with a local triage batch size that cannot split findings into sessions, or with a broker that
    would hand a batch whose session still runs to a second worker.
    """
    errors = []
    try:
        positive_int_setting("AIST_LOCAL_TRIAGE_BATCH_SIZE")
    except ValueError as exc:
        errors.append(Error(str(exc), id="aist.E009"))
    transport_options = getattr(settings, "CELERY_BROKER_TRANSPORT_OPTIONS", None) or {}
    visibility_timeout = transport_options.get("visibility_timeout", _KOMBU_DEFAULT_VISIBILITY_TIMEOUT)
    if visibility_timeout <= bridge_sync_timeout_seconds():
        errors.append(Error(
            f"The broker visibility_timeout ({visibility_timeout}s) does not exceed a local triage session "
            f"({bridge_sync_timeout_seconds()}s), so a batch still being triaged would be triaged again.",
            hint="Raise visibility_timeout in DD_CELERY_BROKER_TRANSPORT_OPTIONS, or remove it to use AIST's default.",
            id="aist.E010",
        ))
    return errors


@register(AIST_EXECUTION_CHECK_TAG, deploy=True)
def validate_execution_runtime(app_configs, **kwargs):
    """Fail deployment when the generic DAST runtime is incomplete or misdeclared."""
    pipeline_root = Path(getattr(settings, "AIST_PIPELINE_CODE_PATH", ""))
    required_paths = (
        pipeline_root / "pipeline" / "execution.py",
        pipeline_root / "pipeline" / "dast" / "executor.py",
        pipeline_root / "Dockerfiles" / "dast_connector" / "Dockerfile",
    )
    missing_paths = [str(path) for path in required_paths if not path.is_file()]
    if missing_paths:
        return [
            Error(
                "AIST generic execution runtime is incomplete.",
                hint=f"Missing required files: {', '.join(missing_paths)}",
                id="aist.E002",
            ),
        ]

    catalog_path = pipeline_root / "pipeline" / "config" / "analyzers.yaml"
    try:
        catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [
            Error(
                "AIST analyzer catalog cannot be loaded.",
                hint=str(exc),
                id="aist.E003",
            ),
        ]

    analyzers = catalog.get("analyzers", []) if isinstance(catalog, dict) else []
    dast_entries = [entry for entry in analyzers if isinstance(entry, dict) and entry.get("name") == "dast"]
    if len(dast_entries) != 1:
        return [
            Error(
                "The shared analyzer catalog must contain exactly one DAST provider.",
                id="aist.E004",
            ),
        ]
    dast = dast_entries[0]
    if dast.get("execution_type") != "dast" or dast.get("type") != "standalone" or not dast.get("image"):
        return [
            Error(
                "The shared DAST provider must be a standalone generic execution with a connector image.",
                id="aist.E005",
            ),
        ]

    lease_constraints = {constraint.name for constraint in PipelineExecutionLease._meta.constraints}
    if "uniq_active_execution_lease_slot" not in lease_constraints:
        return [
            Error(
                "The generic execution lease uniqueness constraint is missing.",
                id="aist.E006",
            ),
        ]
    reconciliation_interval = timedelta(
        seconds=getattr(settings, "AIST_EXECUTION_RECONCILIATION_INTERVAL_SECONDS", 600),
    )
    if DEFAULT_EXECUTION_LEASE_POLICY.ttl <= (
        reconciliation_interval + DEFAULT_EXECUTION_LEASE_POLICY.heartbeat_grace
    ):
        return [
            Error(
                "Execution lease TTL must exceed reconciliation cadence plus heartbeat grace.",
                id="aist.E007",
            ),
        ]
    try:
        for execution_type in PipelineExecutionKind:
            execution_driver_registry.resolve(execution_type)
    except LookupError as exc:
        return [
            Error(
                "AIST execution driver registry is incomplete.",
                hint=str(exc),
                id="aist.E008",
            ),
        ]
    return []


AIST_DEPLOYMENT_CHECK_TAG = "aist_deployment"

# Values published with AIST beyond the embedded platform's own shipped keys: the field-encryption key in
# its settings and the database password the Compose files used to fall back to.
_PUBLISHED_FIELD_ENCRYPTION_KEYS = frozenset({"8fXhDgOkQXCi2TjuPcomS0swNpj6ynTVuT3H2QrwZlk="})
_PUBLISHED_DATABASE_PASSWORDS = frozenset({"defectdojo"})


def _configured_secret(name: str) -> str:
    """A secret setting's value; reading an empty SECRET_KEY raises, so that reads as empty."""
    try:
        return getattr(settings, name, "") or ""
    except ImproperlyConfigured:
        return ""


@register(AIST_DEPLOYMENT_CHECK_TAG, deploy=True)
def refuse_published_secrets(app_configs, **kwargs):
    """Fail deployment while a key or the database password is empty or published, or a configured GitHub App has no webhook secret."""
    secrets = (
        ("DD_SECRET_KEY", _configured_secret("SECRET_KEY"), SHIPPED_SECRET_KEYS),
        ("DD_CREDENTIAL_AES_256_KEY", _configured_secret("CREDENTIAL_AES_256_KEY"), SHIPPED_CREDENTIAL_KEYS),
        ("FIELD_ENCRYPTION_KEY", _configured_secret("FIELD_ENCRYPTION_KEY"), _PUBLISHED_FIELD_ENCRYPTION_KEYS),
        ("DD_DATABASE_PASSWORD", settings.DATABASES["default"].get("PASSWORD") or "", _PUBLISHED_DATABASE_PASSWORDS),
    )
    errors = [
        Error(
            f"{name} is empty or a value published with AIST.",
            hint=f"Set a unique random {name} in the deployment environment.",
            id="aist.E011",
        )
        for name, value, published in secrets
        if not value or value in published
    ]
    github_app = getattr(settings, "GITHUB_APP", None) or {}
    if github_app.get("APP_ID") and not github_app.get("WEBHOOK_SECRET"):
        errors.append(Error(
            "The GitHub App is configured without WEBHOOK_SECRET, so its webhook cannot be authenticated.",
            hint="Set WEBHOOK_SECRET to the secret configured on the GitHub App.",
            id="aist.E012",
        ))
    return errors
