"""Storage and project-version helpers for manual report imports."""
from __future__ import annotations

import hashlib
import logging
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from django.core.files.storage import default_storage
from django.db import transaction

from aist.models import AISTProjectVersion, VersionType
from aist.models.projects import ERR_INVALID_GIT_REF, is_valid_git_ref

logger = logging.getLogger(__name__)


class ReportImportError(Exception):

    """Raised when a report import cannot be mapped onto the selected project."""


def parse_report_tests(parser, scan_type: str, parser_inputs) -> list:
    """
    The tests ``parser`` reads from every input; any failure of the parser is a ``ReportImportError``.

    Parsers report invalid content with ``ValueError``, whose message the caller sees; any other failure
    is logged in full and the caller learns only that the report could not be read.
    """
    try:
        return [test for parser_input in parser_inputs for test in parser.get_tests(scan_type, parser_input)]
    except ReportImportError:
        raise
    except ValueError as exc:
        reason = str(exc).strip()
        msg = f"The report could not be parsed as {scan_type}" + (f": {reason}" if reason else ".")
        raise ReportImportError(msg) from exc
    except Exception as exc:
        logger.warning("Parsing an uploaded %s report failed", scan_type, exc_info=True)
        msg = f"The report could not be parsed as {scan_type}."
        raise ReportImportError(msg) from exc


def resolve_import_version(project, commit_hash: str) -> AISTProjectVersion:
    """Resolve the canonical ``GIT_HASH`` project version for an import."""
    if project.repository is None:
        msg = f"Project '{project}' has no linked repository; cannot resolve a report import version."
        raise ReportImportError(msg)

    if not commit_hash:
        msg = "commit_hash is required to resolve which project version to attach findings to."
        raise ReportImportError(msg)
    if not is_valid_git_ref(commit_hash):
        raise ReportImportError(ERR_INVALID_GIT_REF)

    with transaction.atomic():
        version, _created = (
            AISTProjectVersion.objects
            .select_for_update()
            .get_or_create(project=project, version=commit_hash, version_type=VersionType.GIT_HASH)
        )
    return version


def store_uploaded_report(uploaded_file) -> tuple[str, str]:
    """Persist an upload for Celery and return ``(storage_name, sha256_hex)``."""
    digest = hashlib.sha256()
    for chunk in uploaded_file.chunks():
        digest.update(chunk)
    uploaded_file.seek(0)
    suffix = Path(uploaded_file.name).suffix
    storage_name = default_storage.save(f"report_imports/{uuid4().hex}{suffix}", uploaded_file)
    return storage_name, digest.hexdigest()


def discard_uploaded_report(storage_name: str) -> None:
    """Delete a stored report upload."""
    with suppress(OSError):
        default_storage.delete(storage_name)
