"""Read and render pipeline log snapshots and streams for already-authorized callers."""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import suppress
from operator import itemgetter
from typing import TYPE_CHECKING

from django.http import HttpResponse, StreamingHttpResponse

from aist.logging_transport import (
    BACKLOG_COUNT,
    LOG_ROTATION_BACKUP_COUNT,
    PUBSUB_CHANNEL_TPL,
    STREAM_KEY,
    get_pipeline_bridge_log_path,
    get_pipeline_log_path,
    get_redis,
)
from aist.models import AISTPipeline
from aist.utils.http import sse_response
from aist.utils.pipeline import is_terminal_pipeline_status

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date
    from pathlib import Path

logger = logging.getLogger(__name__)

# Leading timestamps keep rotated and bridge records in chronological order.
_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[,.]\d+)?)")


def _iter_rotated_log_paths(base: Path) -> list[Path]:
    """
    Return existing numbered backups oldest-first, then the live file.
    Limit suffixes to LOG_ROTATION_BACKUP_COUNT so unrelated files are excluded.
    """
    ordered: list[Path] = []
    for index in range(LOG_ROTATION_BACKUP_COUNT, 0, -1):
        candidate = base.with_name(f"{base.name}.{index}")
        if candidate.exists():
            ordered.append(candidate)
    if base.exists():
        ordered.append(base)
    return ordered


def _read_file_text(path: Path) -> str:
    """
    Return ``path`` and surviving rotated backups in chronological order.
    Missing files produce an empty string; read failures are logged.
    """
    parts: list[str] = []
    for candidate in _iter_rotated_log_paths(path):
        try:
            parts.append(candidate.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            logger.warning("Could not read pipeline log file %s", candidate, exc_info=True)
            continue
    return "".join(parts)


def _merged_pipeline_log_text(pipeline_id: str) -> str:
    """Full timestamp-merged view of celeryworker + aist-triage-bridge files."""
    return _merge_log_chunks(
        _read_file_text(get_pipeline_log_path(pipeline_id)),
        _read_file_text(get_pipeline_bridge_log_path(pipeline_id)),
    )


def _read_file_chunk(path: Path, *, start: int | None, tail: int | None) -> tuple[str, int]:
    """
    Return ``(text, file_size)`` from ``path`` honoring ``start`` / ``tail``.

    ``start`` reads bytes from that offset to EOF; ``tail`` returns the last N
    lines. Missing file → empty text + size 0.
    """
    if not path.exists():
        return "", 0
    size = path.stat().st_size
    if tail:
        with path.open("rb") as f:
            lines = f.readlines()[-tail:]
        text = "\n".join(ln.decode("utf-8", errors="ignore").rstrip("\r\n") for ln in lines)
    elif start is not None:
        clamped = max(0, min(start, size))
        with path.open("rb") as f:
            f.seek(clamped)
            chunk = f.read()
        text = chunk.decode("utf-8", errors="ignore")
    else:
        text = path.read_text(encoding="utf-8", errors="ignore")
    return text, size


def _merge_log_chunks(main_text: str, bridge_text: str) -> str:
    """
    Merge a main-log chunk and a bridge-log chunk by leading timestamp.

    Each side already arrives in chronological order. We tag bridge lines
    with a ``[bridge]`` prefix so the operator can distinguish them, then
    interleave by parsed timestamp. Lines without a timestamp (continuation
    lines from multi-line messages) inherit the previous line's timestamp
    so they stay glued to their header.
    """
    if not bridge_text:
        return main_text
    if not main_text:
        return _annotate_bridge_lines(bridge_text)

    main_records = _records_with_timestamp(main_text, source_tag="")
    bridge_records = _records_with_timestamp(bridge_text, source_tag="[bridge] ")
    # Stable merge: equal timestamps preserve "main before bridge".
    indexed = [(ts, 0, txt) for ts, txt in main_records] + [(ts, 1, txt) for ts, txt in bridge_records]
    indexed.sort(key=itemgetter(0, 1))
    return "\n".join(txt for _, _, txt in indexed)


def _records_with_timestamp(text: str, *, source_tag: str) -> list[tuple[str, str]]:
    """Split ``text`` into ``(ts, line_block)`` records with continuation folding."""
    records: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        match = _LOG_TS_RE.match(line)
        if match:
            current = [match.group(1), source_tag + line]
            records.append(current)
        elif current is not None:
            current.append(source_tag + line)
        else:
            current = ["", source_tag + line]
            records.append(current)
    return [(rec[0], "\n".join(rec[1:])) for rec in records]


def _annotate_bridge_lines(bridge_text: str) -> str:
    """Prefix every line with ``[bridge] `` so operators can tell sources apart."""
    return "\n".join(f"[bridge] {line}" for line in bridge_text.splitlines())


# Rendering contract for the in-page log viewer. The log files themselves keep the
# full ``YYYY-MM-DD HH:MM:SS,mmm`` timestamp -- ``_merge_log_chunks`` sorts on it and
# the byte offsets index those files verbatim -- so the date is dropped here, on the
# way out, and only for the progressive endpoint the detail page polls. ``Full log``
# and ``Download`` keep serving the file as it is written. A bridge line carries its
# ``[bridge] `` tag BEFORE the timestamp, so the tag is matched and re-emitted.
_LOG_DATE_RE = re.compile(r"^(\[bridge\] )?(\d{4}-\d{2}-\d{2}) (?=\d{2}:\d{2}:\d{2})")

LOG_DAY_SEPARATOR = "──────── {day} ────────"


def _render_log_days(text: str, *, previous_day: str | None) -> tuple[str, str | None]:
    """
    Drop the date repeated on every record and announce the day instead.

    Returns the rendered text and the day of its last dated record. The client
    echoes that day back on the next poll, so a delta only re-announces a day
    that actually changed -- which is what keeps a run crossing midnight
    unambiguous without printing the date 10 000 times. Lines with no leading
    timestamp (continuation lines of a multi-line record) pass through untouched.
    """
    day = previous_day
    rendered: list[str] = []
    for line in text.split("\n"):
        match = _LOG_DATE_RE.match(line)
        if not match:
            rendered.append(line)
            continue
        tag, line_day = match.group(1) or "", match.group(2)
        if line_day != day:
            day = line_day
            rendered.append(LOG_DAY_SEPARATOR.format(day=line_day))
        rendered.append(tag + line[match.end():])
    return "\n".join(rendered), day


def pipeline_logs_progressive_response(
    *,
    pipeline: AISTPipeline,
    start: int | None,
    tail: int | None,
    bridge_start: int | None = None,
    day: date | None = None,
) -> HttpResponse:
    """
    Progressive log read merging celeryworker + aist-triage-bridge files.

    Each source is byte-stable on its own (append-only). The client tracks
    two independent offsets (``start`` for the main file, ``bridge_start``
    for the bridge file) and the response carries two size headers so the
    next poll can resume from the correct byte position in EACH file.

    Body is the timestamp-merged delta of both files since the supplied
    offsets, with bridge lines prefixed ``[bridge] `` so operators can
    distinguish sources at a glance. Initial requests use ``tail=N`` to
    fetch the last N merged lines.

    Records are rendered for reading: the date is stripped off each one and the
    day is announced as a separator whenever it changes against ``day``, the day
    the client was last told about. ``X-Log-Day`` carries the day to echo back.
    """
    main_path = get_pipeline_log_path(pipeline.id)
    bridge_path = get_pipeline_bridge_log_path(pipeline.id)

    if tail:
        main_full, main_size = _read_file_chunk(main_path, start=None, tail=None)
        bridge_full, bridge_size = _read_file_chunk(bridge_path, start=None, tail=None)
        merged = _merge_log_chunks(main_full, bridge_full)
        merged_lines = merged.splitlines()
        body = "\n".join(merged_lines[-tail:]) if tail else merged
    else:
        main_chunk, main_size = _read_file_chunk(main_path, start=start, tail=None)
        bridge_chunk, bridge_size = _read_file_chunk(bridge_path, start=bridge_start, tail=None)
        body = _merge_log_chunks(main_chunk, bridge_chunk)

    body, last_day = _render_log_days(body, previous_day=day.isoformat() if day else None)

    resp = HttpResponse(body, content_type="text/plain; charset=utf-8")
    resp["X-Log-Size"] = str(main_size)
    resp["X-Bridge-Log-Size"] = str(bridge_size)
    resp["X-Log-Day"] = last_day or ""
    return resp


def pipeline_logs_full_response(pipeline: AISTPipeline) -> HttpResponse:
    return HttpResponse(
        _merged_pipeline_log_text(pipeline.id),
        content_type="text/plain; charset=utf-8",
    )


def pipeline_logs_download_response(pipeline: AISTPipeline) -> HttpResponse:
    resp = pipeline_logs_full_response(pipeline)
    resp["Content-Disposition"] = f'attachment; filename="pipeline-{pipeline.id}.log"'
    return resp


def stream_logs_sse_response(pipeline: AISTPipeline, *, still_authorized: Callable[[], bool]) -> StreamingHttpResponse:
    """The pipeline's log stream, sent while ``still_authorized`` answers True."""
    def event_stream():
        start = bridge_start = 0
        for _ in range(60 * 60 * 12):
            p = AISTPipeline.objects.filter(id=pipeline.id).only("status").first()
            if not p:
                break
            main, start = _read_file_chunk(get_pipeline_log_path(pipeline.id), start=start, tail=None)
            bridge, bridge_start = _read_file_chunk(get_pipeline_bridge_log_path(pipeline.id), start=bridge_start, tail=None)
            if chunk := _merge_log_chunks(main, bridge):
                yield _sse_data(chunk)
            if is_terminal_pipeline_status(p.status):
                yield f"event: done\ndata: {p.status}\n\n"
                break
            time.sleep(0.3)

    return sse_response(event_stream(), still_authorized)


def _sse_data(payload: str) -> bytes:
    lines = payload.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return ("".join(f"data: {line}\n" for line in lines) + "\n").encode()


def _redis_backlog(redis, pipeline_id: str):
    try:
        entries = redis.xrevrange(STREAM_KEY, max="+", min="-", count=BACKLOG_COUNT) or []
    except Exception:
        logger.warning("Could not read the pipeline log backlog", exc_info=True)
        return
    for _entry_id, entry_fields in reversed(entries):
        fields = entry_fields or {}
        if fields.get("pipeline_id") != pipeline_id or not fields.get("message"):
            continue
        message = fields["message"]
        level = fields.get("level")
        yield _sse_data(f"{level} {message}" if level else message)


def _redis_message_text(message) -> str:
    raw = message.get("data")
    try:
        data = json.loads(raw)
        text = data.get("message") or ""
        level = data.get("level")
    except (ValueError, TypeError, AttributeError):
        return raw if isinstance(raw, str) else ""
    return f"{level} {text}" if level else text


def _redis_live_events(redis, channel: str):
    pubsub = redis.pubsub()
    pubsub.subscribe(channel)
    last_ping = time.monotonic()
    try:
        yield b": connected\n\n"
        for message in pubsub.listen():
            now = time.monotonic()
            if now - last_ping > 25:
                yield b": ping\n\n"
                last_ping = now
            if message.get("type") != "message":
                continue
            if text := _redis_message_text(message):
                yield _sse_data(text)
    finally:
        with suppress(Exception):
            pubsub.unsubscribe(channel)
            pubsub.close()


def stream_logs_sse_redis_response(
    pipeline: AISTPipeline, *, still_authorized: Callable[[], bool],
) -> StreamingHttpResponse:
    """The pipeline's Redis log backlog and live lines, sent while ``still_authorized`` answers True."""
    redis = get_redis()
    channel = PUBSUB_CHANNEL_TPL.format(pipeline_id=pipeline.id)

    def event_stream():
        yield from _redis_backlog(redis, pipeline.id)
        yield from _redis_live_events(redis, channel)

    return sse_response(event_stream(), still_authorized)
