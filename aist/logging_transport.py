# aist/logging_transport.py

import logging
import os
from collections.abc import Generator
from contextlib import contextmanager, suppress
from logging.handlers import RotatingFileHandler
from pathlib import Path

import redis
from django.conf import settings

from aist.utils.secrets import get_sensitive_log_filter

REDIS_URL = getattr(settings, "CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
PUBSUB_CHANNEL_TPL = "aist:pipeline:{pipeline_id}:logs"
STREAM_KEY = "aist:logs"
BACKLOG_COUNT = 200

# Rotating-file-handler backup count for per-pipeline log files. Keep this
# value in sync with the mirror constant in ``tools/aist-triage-bridge/main.py``
# (separate container, no shared import path) — the log-merge reader in
# ``aist/services/pipeline_logs.py`` iterates exactly this many numbered backups.
LOG_ROTATION_BACKUP_COUNT = 5
LOG_ROTATION_MAX_BYTES = 10 * 1024 * 1024

_logger = logging.getLogger(__name__)


def get_redis():
    return redis.Redis.from_url(REDIS_URL, decode_responses=True)


def _aist_log_dir() -> Path:
    """
    Resolve the per-pipeline log directory.

    Honors the ``AIST_LOG_DIR`` env var first (the bridge container reads it
    too — keeping celeryworker and the bridge pointed at the same shared
    volume), then ``settings.AIST_LOG_DIR``, then ``MEDIA_ROOT/aist_logs`` as
    the historical default.
    """
    env_dir = os.environ.get("AIST_LOG_DIR")
    if env_dir:
        return Path(env_dir)
    settings_dir = getattr(settings, "AIST_LOG_DIR", "")
    if settings_dir:
        return Path(settings_dir)
    media_root = getattr(settings, "MEDIA_ROOT", "media")
    return Path(media_root) / "aist_logs"


def get_pipeline_log_path(pipeline_id: str) -> Path:
    """
    Returns the absolute filesystem path to the pipeline log file.
    Used both by logging setup and by log reading APIs in views.
    """
    log_dir = _aist_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{pipeline_id}.log"


def get_pipeline_bridge_log_path(pipeline_id: str) -> Path:
    """
    Returns the absolute filesystem path to the aist-triage-bridge log file.

    The bridge container writes here from the ``claude`` user; the primary
    pipeline log (``get_pipeline_log_path``) is owned by ``root`` because
    celeryworker runs as root. Splitting the files avoids a Linux UID
    ownership clash that silently dropped bridge log lines.

    The file may not exist if the bridge has never been invoked for the
    pipeline (no skill executions). Callers must handle missing files.
    """
    log_dir = _aist_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{pipeline_id}.bridge.log"


class PipelineSourceFormatter(logging.Formatter):

    """
    Formats a pipeline record, naming its source when the record does not name one.

    A containerised step tags its own lines with the analyzer's catalog name
    (``[dast] …``); everything else in the file comes from the platform.
    """

    source = "[aist]"

    def formatMessage(self, record: logging.LogRecord) -> str:
        if not record.message.startswith("["):
            record.message = f"{self.source} {record.message}"
        return super().formatMessage(record)


def install_pipeline_logging(pipeline_id: str, level=logging.INFO) -> logging.Logger:
    def _attach_handler(logger: logging.Logger, handler: logging.Handler) -> None:
        """
        Attach handler to logger only if a RotatingFileHandler
        pointing to the same log file is not already attached.
        """
        if not any(
                isinstance(h, RotatingFileHandler)
                and getattr(h, "pipeline_id", None) == pipeline_id
                for h in logger.handlers
        ):
            logger.addHandler(handler)
        logger.setLevel(level)

    fmt = PipelineSourceFormatter("%(asctime)s [%(levelname)s] %(message)s")

    # Build log file path
    log_path = get_pipeline_log_path(pipeline_id)

    # Create rotating file handler
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=LOG_ROTATION_MAX_BYTES,
        backupCount=LOG_ROTATION_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.pipeline_id = pipeline_id
    file_handler.setLevel(level)
    file_handler.setFormatter(fmt)
    file_handler.addFilter(get_sensitive_log_filter())

    plog = logging.getLogger("pipeline")
    plog.propagate = True
    _attach_handler(plog, file_handler)

    root = logging.getLogger(f"aist.pipeline.{pipeline_id}")
    _attach_handler(root, file_handler)

    return root


def uninstall_pipeline_file_logging(pipeline_id: str):
    plog = logging.getLogger("pipeline")
    root = logging.getLogger(f"aist.pipeline.{pipeline_id}")

    for logger in (plog, root):
        for h in list(logger.handlers):
            if getattr(h, "pipeline_id", None) == pipeline_id:
                logger.removeHandler(h)
                with suppress(Exception):
                    h.close()


@contextmanager
def scoped_pipeline_logging(pipeline_id: str, level=logging.INFO) -> Generator[logging.Logger]:
    """The pipeline's logger for the duration of the block; its file handlers are removed afterwards."""
    try:
        yield install_pipeline_logging(pipeline_id, level)
    finally:
        uninstall_pipeline_file_logging(pipeline_id)
