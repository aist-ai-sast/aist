from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

from celery.schedules import crontab

from aist.utils.cache import QUEUE_CACHE_ALIAS, shared_cache_location

PRODUCT_BASE_DIR = Path(__file__).resolve().parent.parent
VENDOR_BASE_DIR = PRODUCT_BASE_DIR / "vendor" / "defectdojo"

if str(VENDOR_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_BASE_DIR))

from dojo.settings.settings import *  # noqa: F403,E402

# Core Django wiring for the product.
ROOT_URLCONF = "aist_site.urls"
WSGI_APPLICATION = "aist_site.wsgi.application"
ASGI_APPLICATION = "aist_site.asgi.application"

# Keep the configured backend order and enforce AIST policy on both local identifiers. The
# lockout backend runs first, so every password channel that calls authenticate() is counted.
AUTHENTICATION_BACKENDS = ("axes.backends.AxesStandaloneBackend", *(
    backend
    for configured in AUTHENTICATION_BACKENDS  # noqa: F405
    for backend in (("aist.auth_backends.EmailBackend", "aist.sso.backends.PasswordBackend")
                    if configured == "django.contrib.auth.backends.ModelBackend" else (configured,))
))
# An account is locked after AXES_FAILURE_LIMIT failed passwords, counted per account (whichever
# username or email spelling was typed) across every channel, and unlocks after AXES_COOLOFF_TIME
# (or when an administrator resets it).
AXES_FAILURE_LIMIT = 10
AXES_LOCKOUT_PARAMETERS = ["username"]
AXES_USERNAME_CALLABLE = "aist.members.accounts.lockout_username"
AXES_COOLOFF_TIME = timedelta(minutes=int(os.environ.get("DD_AIST_LOGIN_LOCKOUT_MINUTES", "30")))
AXES_RESET_ON_SUCCESS = True
# The lockout is per account by design; per-address limits are the login throttle's job.
SILENCED_SYSTEM_CHECKS = [*SILENCED_SYSTEM_CHECKS, "axes.W006"]  # noqa: F405


for _middleware in reversed(
    (
        "aist_site.middleware.AistTokenScopeMiddleware",
        "aist_site.middleware.AistFindingBulkLockMiddleware",
        "aist_site.middleware.AistNoStoreHtmlMiddleware",
        "aist_site.middleware.AistResponseMaskingMiddleware",
    ),
):
    if _middleware not in MIDDLEWARE:  # noqa: F405
        middleware = list(MIDDLEWARE)  # noqa: F405
        middleware.insert(0, _middleware)
        MIDDLEWARE = middleware

# Guard DefectDojo UI from non-superusers while keeping API access intact.
if "aist_site.middleware.AistAdminGuardMiddleware" not in MIDDLEWARE:
    middleware = list(MIDDLEWARE)
    try:
        auth_index = middleware.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    except ValueError:
        auth_index = len(middleware) - 1
    middleware.insert(auth_index + 1, "aist_site.middleware.AistAdminGuardMiddleware")
    MIDDLEWARE = middleware

# Register AIST app.
extra_apps = [
    app for app in ("django_vite", "django_github_app", "aist.apps.AistConfig") if app not in INSTALLED_APPS  # noqa: F405
]
if extra_apps:
    INSTALLED_APPS = [*extra_apps, *INSTALLED_APPS]  # noqa: F405
INSTALLED_APPS = [*INSTALLED_APPS, "axes"]
# Turns a lockout recorded during authenticate() into its response; it belongs last.
MIDDLEWARE = [*MIDDLEWARE, "axes.middleware.AxesMiddleware"]

# Organization OAuth clients live in encrypted integrations. Env credentials are
# the instance fallback for personal Gmail addresses without an organization client.
INSTALLED_APPS += ["allauth", "allauth.account", "allauth.socialaccount", "allauth.socialaccount.providers.google"]
MIDDLEWARE.insert(MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1, "allauth.account.middleware.AccountMiddleware")
ACCOUNT_ADAPTER = "aist.sso.adapters.AccountAdapter"
SOCIALACCOUNT_ADAPTER = "aist.sso.adapters.GoogleAdmissionAdapter"
ACCOUNT_EMAIL_VERIFICATION = "none"
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_LOGIN_ON_GET = False
AIST_GOOGLE_CLIENT_ID = env("AIST_GOOGLE_CLIENT_ID", default="")  # noqa: F405
AIST_GOOGLE_CLIENT_SECRET = env("AIST_GOOGLE_CLIENT_SECRET", default="")  # noqa: F405
AIST_INVITATION_DAYS = env.int("AIST_INVITATION_DAYS", default=7)  # noqa: F405
AIST_GOOGLE_LINK_TTL = env.int("AIST_GOOGLE_LINK_TTL", default=86400)  # noqa: F405
AIST_GOOGLE_SESSION_AGE = env.int("AIST_GOOGLE_SESSION_AGE", default=28800)  # noqa: F405
SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "SCOPE": ["openid", "email", "profile"],
        "AUTH_PARAMS": {"access_type": "online", "prompt": "select_account"},
        "OAUTH_PKCE_ENABLED": True,
    },
}

# AIST paths and feature flags.
AIST_PIPELINE_CODE_PATH = env(  # noqa: F405
    "AIST_PIPELINE_CODE_PATH",
    default=str(PRODUCT_BASE_DIR / "sast-combinator" / "sast-pipeline"),
)

DJANGO_VITE = {
    "default": {
        "dev_mode": env.bool("AIST_DJANGO_VITE_DEV_MODE", default=False),  # noqa: F405
        "app_client_class": "aist.vite.AistDjangoViteAppClient",
        "manifest_path": Path(
            env("AIST_DJANGO_VITE_MANIFEST_PATH", default="/app/client-ui/dist/assets/manifest.json"),  # noqa: F405
        ),
        "dev_server_protocol": env("AIST_DJANGO_VITE_DEV_SERVER_PROTOCOL", default="http"),  # noqa: F405
        "dev_server_host": env("AIST_DJANGO_VITE_DEV_SERVER_HOST", default="localhost"),  # noqa: F405
        "dev_server_port": env.int("AIST_DJANGO_VITE_DEV_SERVER_PORT", default=5173),  # noqa: F405
        "static_url_prefix": "/",
    },
}

# Ensure admin auth redirects stay within the protected prefix.
LOGIN_URL = "/aist-admin/login"
LOGIN_REDIRECT_URL = "/aist-admin/"

AIST_PROJECTS_BUILD_DIR = env("AIST_PROJECTS_BUILD_DIR", default="/tmp/aist/projects")  # noqa: F405,S108
# Root of the local triage completion markers, one directory per pipeline and batch beneath it. The bridge's
# ``_watch_result_file`` polls the marker, so a finished session ends without waiting for
# ``AIST_LOCAL_TRIAGE_TIMEOUT``.
AIST_TRIAGE_OUTPUT_DIR = env("AIST_TRIAGE_OUTPUT_DIR", default="/tmp/aist/triage-output")  # noqa: F405,S108
# Tagged, not :latest — the image is built only when absent, so a changed readiness contract needs
# a new tag or an existing deployment keeps the old entrypoint.
AIST_VPN_SIDECAR_IMAGE = env("AIST_VPN_SIDECAR_IMAGE", default="aist-vpn-sidecar:v3")  # noqa: F405

# Manual report import accepts every registered scan_type. Registered parsers validate
# their report format, while this setting bounds the upload payload size.
PIPELINE_IMPORT_MAX_SIZE_BYTES = env.int("AIST_PIPELINE_IMPORT_MAX_SIZE_BYTES", default=15 * 1024 * 1024)  # noqa: F405

AIST_DAST_ALLOWED_PRIVATE_NETWORKS = env.list("AIST_DAST_ALLOWED_PRIVATE_NETWORKS", default=[])  # noqa: F405
AIST_PIPELINE_TASK_TIME_LIMIT = env.int("AIST_PIPELINE_TASK_TIME_LIMIT", default=0)  # noqa: F405
if AIST_PIPELINE_TASK_TIME_LIMIT < 0:
    msg = "AIST_PIPELINE_TASK_TIME_LIMIT must be non-negative (0 disables the limit)."
    raise ValueError(msg)
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", default=SITE_URL)  # noqa: F405
AIST_EMAIL_LOGO_URL = env("AIST_EMAIL_LOGO_URL", default="")  # noqa: F405
AIST_AI_TRIAGE_WEBHOOK_URL = env(  # noqa: F405
    "AIST_AI_TRIAGE_WEBHOOK_URL",
    default="",
)
AIST_AI_TRIAGE_SECRET = ""

# Local AI triage via Claude CLI bridge
AIST_LOCAL_TRIAGE_BRIDGE_SOCKET = env(  # noqa: F405
    "AIST_LOCAL_TRIAGE_BRIDGE_SOCKET",
    default="/run/claude-bridge/bridge.sock",
)
AIST_LOCAL_TRIAGE_TIMEOUT = int(env("AIST_LOCAL_TRIAGE_TIMEOUT", default="1800"))  # noqa: F405
# Findings per local triage session. A pipeline's findings are triaged in batches of this size, one bridge
# session at a time, so a large pipeline gets the same per-finding analysis as a small one.
AIST_LOCAL_TRIAGE_BATCH_SIZE = env.int("AIST_LOCAL_TRIAGE_BATCH_SIZE", default=10)  # noqa: F405
# A local triage batch task acknowledges its message only when it ends, so the broker must not hand an
# unacknowledged message to another worker before a session's timeout has passed. A visibility_timeout in
# DD_CELERY_BROKER_TRANSPORT_OPTIONS overrides this default; check aist.E010 refuses one that is too short.
# The timeout applies to every task: any message a lost worker held is redelivered only after it.
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": AIST_LOCAL_TRIAGE_TIMEOUT + 600,
    **globals().get("CELERY_BROKER_TRANSPORT_OPTIONS", {}),
}
AIST_WORKING_DIR = env("AIST_WORKING_DIR", default="/app/aist")  # noqa: F405

# Directory where per-pipeline `<id>.log` (celeryworker) and
# `<id>.bridge.log` (claude-bridge) files live. Must point at the same
# shared volume both containers mount — see docker-compose.yml. Empty
# string falls back to MEDIA_ROOT/aist_logs.
AIST_LOG_DIR = env("AIST_LOG_DIR", default="")  # noqa: F405

# Diffs exceeding either claude-diff-security limit enter the "truncated"
# code path, which marks
# the pipeline FINISHED_WITH_WARNINGS instead of analyzing partial data.
CLAUDE_DIFF_MAX_FILES = int(env("CLAUDE_DIFF_MAX_FILES", default="200"))  # noqa: F405
CLAUDE_DIFF_MAX_BYTES = int(env("CLAUDE_DIFF_MAX_BYTES", default="1000000"))  # noqa: F405

# Limits for full-project agent analyzers (e.g. claude-full-security). Per-project
# overrides live in AISTProject.profile.agent_analyzers.full_security; these are
# the global defaults used when no override is set.
AGENT_FULL_MAX_FILES = int(env("AGENT_FULL_MAX_FILES", default="1500"))  # noqa: F405
AGENT_FULL_MAX_BYTES = int(env("AGENT_FULL_MAX_BYTES", default="8000000"))  # noqa: F405
AGENT_FULL_MAX_FILE_BYTES = int(env("AGENT_FULL_MAX_FILE_BYTES", default="200000"))  # noqa: F405
AGENT_FULL_MAX_FINDINGS = int(env("AGENT_FULL_MAX_FINDINGS", default="50"))  # noqa: F405

# AIST's templates win over the vendor's own, whichever directories it lists.
_AIST_TEMPLATE_DIR = str(Path(__file__).resolve().parent.parent / "aist" / "templates")
# Mutated in place: the vendor shares this list object with its filesystem loader.
if _AIST_TEMPLATE_DIR not in TEMPLATES[0]["DIRS"]:  # noqa: F405
    TEMPLATES[0]["DIRS"].insert(0, _AIST_TEMPLATE_DIR)  # noqa: F405

# DefectDojo's membership tables are managed=False, so a plain flush leaves them behind.
TEST_RUNNER = "aist.test_runner.AistDiscoverRunner"

REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"] += ("rest_framework.permissions.IsAuthenticated",)  # noqa: F405
# Wraps the vendor handler to keep its status-code mapping and drop its `pro` upsell.
REST_FRAMEWORK["EXCEPTION_HANDLER"] = "aist.api.exception_handler.aist_exception_handler"  # noqa: F405
# The OpenAPI schema and its Swagger page carry AIST's name; every other schema setting is the vendor's.
SPECTACULAR_SETTINGS = {
    **globals()["SPECTACULAR_SETTINGS"],
    "TITLE": "AIST API v2",
    "DESCRIPTION": "AIST REST API. Prefetch related parameters/responses not yet in the schema.",
}
# No API accepts a password on every request: HTTP Basic is not an authentication method.
REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"] = tuple(  # noqa: F405
    authenticator for authenticator in REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]  # noqa: F405
    if authenticator != "dojo.user.authentication.DojoBasicAuthentication"
)
# AIST scoped personal access tokens. Added LAST so it only runs after the stock
# Session/Token authenticators decline — the internal superuser service
# token (stock DRF Token) is never shadowed. Read/write scope is enforced by
# AistTokenScopeMiddleware (not a DRF permission, which AIST views override).
REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"] += ("aist.authentication.ScopedTokenAuthentication",)  # noqa: F405
# nginx reaches uWSGI over the uwsgi protocol and passes the client address as REMOTE_ADDR, so no
# X-Forwarded-For hop is trusted for throttling; set it to the number of proxies in front of nginx.
REST_FRAMEWORK["NUM_PROXIES"] = int(os.environ.get("DD_AIST_NUM_PROXIES", "0"))  # noqa: F405
# The longest a personal access token may live; a token created without an expiry gets this one.
AIST_API_TOKEN_MAX_LIFETIME = timedelta(days=365)
AIST_AUTH_LOGIN_THROTTLE_RATE = env("DD_AIST_AUTH_LOGIN_THROTTLE_RATE", default="10/min")  # noqa: F405
# Set-password has its own IP-keyed bucket, so failed logins from one address cannot spend
# its budget, and the reverse.
AIST_AUTH_SET_PASSWORD_THROTTLE_RATE = env("DD_AIST_AUTH_SET_PASSWORD_THROTTLE_RATE", default="10/min")  # noqa: F405
# Authenticated actions below are keyed by user (DRF's ScopedRateThrottle falls back to
# IP only when unauthenticated), so these bound each actor's own usage:
# - invite/reset-password emails: bounds how many emails one admin can fire at arbitrary
#   addresses per hour (mail-bombing any invitee/member).
# - change-password: bounds current-password brute-force attempts from a hijacked session.
AIST_INVITE_EMAIL_THROTTLE_RATE = env("DD_AIST_INVITE_EMAIL_THROTTLE_RATE", default="20/hour")  # noqa: F405
AIST_RESET_PASSWORD_EMAIL_THROTTLE_RATE = env("DD_AIST_RESET_PASSWORD_EMAIL_THROTTLE_RATE", default="20/hour")  # noqa: F405
AIST_CHANGE_PASSWORD_THROTTLE_RATE = env("DD_AIST_CHANGE_PASSWORD_THROTTLE_RATE", default="10/min")  # noqa: F405
# Report import (any registered scan_type) fans out to DefaultImporter + Celery and
# creates Test/Finding/AISTProjectVersion rows plus a storage write per call — bound how
# many imports one user can fire per hour. One shared scope covers the preview and the
# confirmed import, which require the same right.
AIST_PIPELINE_IMPORT_THROTTLE_RATE = env("DD_AIST_PIPELINE_IMPORT_THROTTLE_RATE", default="20/hour")  # noqa: F405
# Writing a DAST connection, validating it, or synchronizing its catalog each reaches out to a
# tenant-supplied gateway URL. Without a bound, an organization admin could loop a cheap write
# (toggling is_active is enough) and turn this installation into a traffic source aimed at that
# host. Scheduling already debounces bursts; this bounds the sustained rate.
AIST_DAST_GATEWAY_PROBE_THROTTLE_RATE = env("DD_AIST_DAST_GATEWAY_PROBE_THROTTLE_RATE", default="60/hour")  # noqa: F405
# Reading a run's queue is served from a short-lived cache, but an operator's Refresh bypasses it and
# every command reaches the gateway, so the queue surface carries its own bound. Sized for a page
# that re-reads itself once a minute per open pipeline, with room for several operators at once.
AIST_DAST_QUEUE_THROTTLE_RATE = env("DD_AIST_DAST_QUEUE_THROTTLE_RATE", default="240/hour")  # noqa: F405
# Collecting a command's answer reaches no gateway at all -- it reads the cache the worker wrote --
# and a page collects one answer about twenty times while the worker is out. Sharing the bound above
# would let an operator's own polling spend the budget their next command needs.
AIST_DAST_QUEUE_POLL_THROTTLE_RATE = env("DD_AIST_DAST_QUEUE_POLL_THROTTLE_RATE", default="1200/hour")  # noqa: F405
# A project tag write copies the tags onto every engagement, test and finding of that product, one
# save each, so the bound is sized against the work it starts rather than the request. A Maintainer
# editing a handful of cards stays far below it.
AIST_PROJECT_TAGS_THROTTLE_RATE = env("DD_AIST_PROJECT_TAGS_THROTTLE_RATE", default="60/hour")  # noqa: F405
# A finding tag write is one row, but each one invalidates the tag vocabulary cached for every user.
# Sized for triage: a tag every few seconds for an hour fits, a script does not.
AIST_FINDING_TAGS_THROTTLE_RATE = env("DD_AIST_FINDING_TAGS_THROTTLE_RATE", default="600/hour")  # noqa: F405
# Listing an organization's SCM projects holds a web worker on the Celery result for up to
# 350 seconds and reaches that organization's own GitLab/Gerrit/Gitea host through the VPN
# sidecar. The import modal lists as soon as an organization is chosen, so a held key or a
# loop in a script turns that into sustained outbound traffic and occupied workers. Keyed by
# organization, because that is what the cost falls on; sized for an operator working through
# several organizations' repositories in one sitting.
AIST_SCM_PROJECT_LISTING_THROTTLE_RATE = env("DD_AIST_SCM_PROJECT_LISTING_THROTTLE_RATE", default="60/hour")  # noqa: F405
# Only command/create writes consume this budget; conversation and receipt polling do not.
# Sized for interactive editing and uploads, configurable for automated onboarding clients.
AIST_DAST_ONBOARDING_WRITE_THROTTLE_RATE = env("DD_AIST_DAST_ONBOARDING_WRITE_THROTTLE_RATE", default="240/hour")  # noqa: F405
# Listing a tracker project's issue types and priorities reaches the tenant-supplied tracker URL, through the
# provider's VPN sidecar when one is bound. Sized for an operator choosing an issue type and its priorities.
AIST_TRACKER_PROBE_THROTTLE_RATE = os.environ.get("DD_AIST_TRACKER_PROBE_THROTTLE_RATE", "120/hour")
REST_FRAMEWORK.setdefault("DEFAULT_THROTTLE_RATES", {}).update({  # noqa: F405
    "aist_dast_gateway_probe": AIST_DAST_GATEWAY_PROBE_THROTTLE_RATE,
    "aist_tracker_probe": AIST_TRACKER_PROBE_THROTTLE_RATE,
    "aist_dast_onboarding_write": AIST_DAST_ONBOARDING_WRITE_THROTTLE_RATE,
    "aist_dast_queue": AIST_DAST_QUEUE_THROTTLE_RATE,
    "aist_dast_queue_poll": AIST_DAST_QUEUE_POLL_THROTTLE_RATE,
    "aist_auth_login": AIST_AUTH_LOGIN_THROTTLE_RATE,
    "aist_auth_set_password": AIST_AUTH_SET_PASSWORD_THROTTLE_RATE,
    "aist_invite_email": AIST_INVITE_EMAIL_THROTTLE_RATE,
    "aist_reset_password_email": AIST_RESET_PASSWORD_EMAIL_THROTTLE_RATE,
    "aist_change_password": AIST_CHANGE_PASSWORD_THROTTLE_RATE,
    "aist_pipeline_import": AIST_PIPELINE_IMPORT_THROTTLE_RATE,
    "aist_project_tags": AIST_PROJECT_TAGS_THROTTLE_RATE,
    "aist_finding_tags": AIST_FINDING_TAGS_THROTTLE_RATE,
    "aist_scm_project_listing": AIST_SCM_PROJECT_LISTING_THROTTLE_RATE,
})

# ------------------------------------------------------------------------------
# CACHE
# ------------------------------------------------------------------------------
# A DAST queue command is sent by a Celery worker, while its receipt -- or the gateway's refusal,
# naming the field that was wrong -- is collected by the web process that accepted the click. Per-
# process memory writes that answer where nobody can read it, so the queue surface gets a cache of
# its own on the Valkey this deployment already runs as the Celery broker. See `aist.utils.cache`
# for why this is a second alias rather than the platform's default cache.
AIST_CACHE_URL = env("DD_AIST_CACHE_URL", default="") or shared_cache_location(CELERY_BROKER_URL)  # noqa: F405

_LOCAL_MEMORY_CACHE = {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
CACHES = {
    # Django's own default, written out because declaring CACHES replaces it.
    "default": _LOCAL_MEMORY_CACHE,
    QUEUE_CACHE_ALIAS: {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": AIST_CACHE_URL,
        "KEY_PREFIX": "aist",
        # A cache read sits in front of an operator's request, so an unreachable Valkey has to fail
        # quickly rather than hold the process for the length of a TCP timeout.
        "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2, "retry_on_timeout": True},
    } if AIST_CACHE_URL else dict(_LOCAL_MEMORY_CACHE, LOCATION="aist-dast-queue"),
}

GITHUB_APP = {
    "WEBHOOK_SECRET": env("WEBHOOK_SECRET", default=""),  # noqa: F405
    "APP_ID": env("GITHUB_APP_ID", default=""),  # noqa: F405
    "CLIENT_ID": env("GITHUB_CLIENT_ID", default=""),  # noqa: F405
    "NAME": env("GITHUB_APP_NAME", default=""),  # noqa: F405
    "WEBHOOK_TYPE": env("WEBHOOK_TYPE", default=""),  # noqa: F405
    "PRIVATE_KEY": env("PRIVATE_KEY", default=""),  # noqa: F405
}

# TODO: must be overridden in production.
FIELD_ENCRYPTION_KEY = env(  # noqa: F405
    "FIELD_ENCRYPTION_KEY",
    default="8fXhDgOkQXCi2TjuPcomS0swNpj6ynTVuT3H2QrwZlk=",
)

LOGIN_EXEMPT_URLS += (  # noqa: F405
    r"^aist/pipelines/[^/]+/callback/?$",
    r"^aist/github_hook/",
    r"^(?!aist-admin/|api/|projects_version/|aist/).*$",
)

CELERY_TASK_IGNORE_RESULT = False
CELERY_TASK_CONTEXT_MANAGERS = [
    *CELERY_TASK_CONTEXT_MANAGERS,  # noqa: F405
    "aist.history.task_history_context",
]
AIST_PIPELINE_DISPATCH_BATCH_SIZE = env.int("AIST_PIPELINE_DISPATCH_BATCH_SIZE", default=50)  # noqa: F405
AIST_EXECUTION_LEASE_TTL_SECONDS = env.int("AIST_EXECUTION_LEASE_TTL_SECONDS", default=900)  # noqa: F405
AIST_EXECUTION_LEASE_HEARTBEAT_GRACE_SECONDS = env.int(  # noqa: F405
    "AIST_EXECUTION_LEASE_HEARTBEAT_GRACE_SECONDS",
    default=60,
)
AIST_EXECUTION_RECONCILIATION_INTERVAL_SECONDS = env.int(  # noqa: F405
    "AIST_EXECUTION_RECONCILIATION_INTERVAL_SECONDS",
    default=600,
)

# Age at which an unowned VPN sidecar is swept up. A live pipeline's sidecar is never eligible,
# so this is not an execution time limit.
AIST_VPN_ORPHAN_MAX_AGE_MINUTES = env.int(  # noqa: F405
    "AIST_VPN_ORPHAN_MAX_AGE_MINUTES",
    default=240,
)

# Add AIST Celery schedules.
AIST_DAST_ONBOARDING_POLL_SECONDS = env.int("AIST_DAST_ONBOARDING_POLL_SECONDS", default=10)  # noqa: F405
AIST_DAST_ONBOARDING_LEASE_SECONDS = env.int("AIST_DAST_ONBOARDING_LEASE_SECONDS", default=120)  # noqa: F405
CELERY_BEAT_SCHEDULE.update(  # noqa: F405
    {
        "aist-reconcile-dast-target-onboarding": {
            "task": "aist.tasks.dast_target_onboarding.reconcile_dast_target_onboarding",
            "schedule": timedelta(seconds=AIST_DAST_ONBOARDING_POLL_SECONDS),
        },
        "reconcile-deduplication": {
            "task": "aist.reconcile_deduplication",
            "schedule": crontab(minute="*/2"),
            "kwargs": {"batch_size": 200, "max_runtime_s": 50},
        },
        "aist-schedule-launches": {
            "task": "aist.tasks.launch_schedule.process_launch_schedules",
            "schedule": timedelta(minutes=1),
        },
        "aist-dispatch-queued": {
            "task": "aist.tasks.pipeline_dispatcher.dispatch_queued_pipelines",
            "schedule": timedelta(minutes=1),
            "kwargs": {"batch_size": AIST_PIPELINE_DISPATCH_BATCH_SIZE},
        },
        "aist-reconcile-orphans-safety-net": {
            "task": "aist.tasks.reconciliation.reconcile_recent_orphans",
            "schedule": timedelta(seconds=AIST_EXECUTION_RECONCILIATION_INTERVAL_SECONDS),
            "kwargs": {"hours": 24, "batch_size": 200, "dry_run": False},
        },
        # Launch readiness rejects a DAST binding once its catalog passes the 24h freshness
        # window, so the catalog has to be refreshed by something other than an operator
        # remembering to press a button. The task itself decides which integrations are due.
        "aist-refresh-dast-capability-catalogs": {
            "task": "aist.tasks.validate.refresh_dast_capability_catalogs",
            "schedule": timedelta(hours=1),
        },
        "aist-sync-work-item-providers": {
            "task": "aist.tasks.work_items.sync_all_work_item_providers",
            "schedule": timedelta(minutes=15),
        },
        # No kwargs: the age comes from AIST_VPN_ORPHAN_MAX_AGE_MINUTES, so there is one copy of it.
        "aist-cleanup-orphaned-vpn-containers": {
            "task": "aist.tasks.work_items.cleanup_orphaned_vpn_containers",
            "schedule": timedelta(hours=1),
        },
        "aist-reap-warm-egress": {
            "task": "aist.tasks.egress.reap_egress",
            "schedule": timedelta(minutes=5),
        },
    },
)

# Logging extensions for GitHub App.
LOGGING["loggers"].setdefault(  # noqa: F405
    "github_app",
    {"handlers": [f"{LOGGING_HANDLER}"], "level": str(LOG_LEVEL), "propagate": True},  # noqa: F405
)
LOGGING["loggers"].setdefault(  # noqa: F405
    "django_github_app",
    {"handlers": [f"{LOGGING_HANDLER}"], "level": str(LOG_LEVEL), "propagate": True},  # noqa: F405
)

# Ensure cloud banner is disabled by default in the product.
CREATE_CLOUD_BANNER = env.bool("DD_CREATE_CLOUD_BANNER", False)  # noqa: F405

# Allow concurrent sessions for the same user across devices/browsers.
SINGLE_USER_SESSION = env.bool("DD_SINGLE_USER_SESSION", False)  # noqa: F405

# Keep regular logout local to the current browser session.
LOGOUT_ALL_SESSIONS = env.bool("DD_LOGOUT_ALL_SESSIONS", False)  # noqa: F405

# The SPA reads the CSRF cookie via JS to send X-CSRFToken on every mutating
# request.  DefectDojo defaults this to True (server-rendered UI doesn't need
# JS-readable cookies), but that breaks session-based SPAs: after login(),
# Django rotates the CSRF token, the new cookie value is unreadable by JS, so
# every subsequent POST (including logout) fails with 403.
CSRF_COOKIE_HTTPONLY = False

# Explicitly control SMTP TLS/SSL from env. In this fork DD_EMAIL_URL parsing does
# not reliably map TLS flag into EMAIL_USE_TLS, so keep a deterministic override.
EMAIL_USE_TLS = env.bool("DD_EMAIL_USE_TLS", default=bool(globals().get("EMAIL_USE_TLS", False)))  # noqa: F405
EMAIL_USE_SSL = env.bool("DD_EMAIL_USE_SSL", default=bool(globals().get("EMAIL_USE_SSL", False)))  # noqa: F405

AIST_CANONICAL_DEDUPE_SCAN_TYPES = (
    "Snyk Code Scan",
    "SnykCode Scan (Snyk Code Scan)",
    "Semgrep JSON Report",
    "Horusec Scan",
    "Bearer CLI",
    # Claude agent-bridge analyzers — imported via "Generic Findings Import"
    # parser but renamed to these test_type names by aist/internal_upload.py
    # so canonical dedupe handles them as a first-class scan type.
    "Claude Diff Security",
    "Claude Full Security",
    "Claude Intake Review",
    "Claude Intake Diff",
    # DAST findings never carry file_path/line (dynamic, not static), so they never
    # pass canonical dedupe's own eligibility gate (aist/dedupe/canonical.py
    # score_signatures hard-gates on both) and always land in custom.py's
    # fallback-for-ineligible-targets path. Registering the scan type here is what
    # makes that fallback use unique_id_from_tool_or_hash_code instead of the
    # DEDUPE_ALGO_LEGACY default (title/CWE matching with no scan-type awareness) —
    # DAST already emits a stable, cross-run-deterministic unique_id_from_tool
    # (see dast/engine/dastlib/aist_export.py in the DAST repo), so this is a precise
    # match instead of a coincidental CWE/title collision with an unrelated finding.
    "DAST Autonomous Scan",
)
AIST_CANONICAL_HASH_FIELDS = ["vuln_id_from_tool", "file_path", "line", "cwe"]

DEDUPLICATION_ALGORITHM_PER_PARSER = dict(globals().get("DEDUPLICATION_ALGORITHM_PER_PARSER", {}))
for _scan_type in AIST_CANONICAL_DEDUPE_SCAN_TYPES:
    DEDUPLICATION_ALGORITHM_PER_PARSER[_scan_type] = "unique_id_from_tool_or_hash_code"

HASHCODE_FIELDS_PER_SCANNER = dict(globals().get("HASHCODE_FIELDS_PER_SCANNER", {}))
for _scan_type in AIST_CANONICAL_DEDUPE_SCAN_TYPES:
    HASHCODE_FIELDS_PER_SCANNER[_scan_type] = AIST_CANONICAL_HASH_FIELDS

HASHCODE_ALLOWS_NULL_CWE = dict(globals().get("HASHCODE_ALLOWS_NULL_CWE", {}))
HASHCODE_ALLOWS_NULL_CWE["Horusec Scan"] = True
# Claude analyzers may emit findings without a CWE (e.g. when the model declines
# to assign one). Allow the vendor fallback to dedup such findings via
# (vuln_id_from_tool, file_path, line) without filtering them out for null CWE.
HASHCODE_ALLOWS_NULL_CWE["Claude Diff Security"] = True
HASHCODE_ALLOWS_NULL_CWE["Claude Full Security"] = True
HASHCODE_ALLOWS_NULL_CWE["Claude Intake Review"] = True
HASHCODE_ALLOWS_NULL_CWE["Claude Intake Diff"] = True
# aist-report-format.md does not require "cwe" in the DAST export draft (only
# title/severity/description are mandatory) — allow the hash fallback to still
# match these findings instead of silently excluding every CWE-less one.
HASHCODE_ALLOWS_NULL_CWE["DAST Autonomous Scan"] = True

AIST_CANONICAL_AUTO_DUPLICATE_THRESHOLD = env.int("DD_AIST_CANONICAL_AUTO_DUPLICATE_THRESHOLD", default=2)  # noqa: F405
AIST_CANONICAL_CANDIDATE_MIN_SCORE = env.int("DD_AIST_CANONICAL_CANDIDATE_MIN_SCORE", default=1)  # noqa: F405

FINDING_DEDUPE_METHOD = "aist.dedupe.custom.custom_dedupe_finding"
FINDING_DEDUPE_BATCH_METHOD = "aist.dedupe.custom.custom_dedupe_batch"
