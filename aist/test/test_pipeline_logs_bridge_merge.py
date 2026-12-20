"""
Tests for the merged celeryworker + aist-triage-bridge log API surface.

Background: claude-bridge runs as the unprivileged ``claude`` user; on Linux
it cannot append to a ``<pipeline_id>.log`` file owned by ``root`` (which
is the case when celeryworker creates it first). The bridge therefore
writes to its own ``<pipeline_id>.bridge.log`` and the API merges both
on read. These tests pin both sides of the contract: the merge logic
in ``pipeline_logs_full_response`` / ``pipeline_logs_progressive_response``
and the path resolution in ``get_pipeline_bridge_log_path``.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.urls import reverse

from aist.logging_transport import (
    _aist_log_dir,
    get_pipeline_bridge_log_path,
    get_pipeline_log_path,
    install_pipeline_logging,
    uninstall_pipeline_file_logging,
)
from aist.models import AISTPipeline, AISTStatus
from aist.test.test_api import AISTApiBase


class AistLogDirResolutionTests(AISTApiBase):

    """Verify env var > Django setting > MEDIA_ROOT/aist_logs precedence."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="aist-log-dir-tests-")
        self._base_dir = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()
        super().tearDown()

    def test_env_variable_wins_over_settings(self):
        env_dir = self._base_dir / "from-env"
        settings_dir = self._base_dir / "from-settings"
        with patch.dict(os.environ, {"AIST_LOG_DIR": str(env_dir)}, clear=False), \
             self.settings(AIST_LOG_DIR=str(settings_dir)):
            self.assertEqual(str(_aist_log_dir()), str(env_dir))

    def test_settings_wins_over_media_root(self):
        env_without = {k: v for k, v in os.environ.items() if k != "AIST_LOG_DIR"}
        settings_dir = self._base_dir / "from-settings"
        with patch.dict(os.environ, env_without, clear=True), \
             self.settings(AIST_LOG_DIR=str(settings_dir)):
            self.assertEqual(str(_aist_log_dir()), str(settings_dir))

    def test_falls_back_to_media_root(self):
        env_without = {k: v for k, v in os.environ.items() if k != "AIST_LOG_DIR"}
        media_root = self._base_dir / "media-test-root"
        with patch.dict(os.environ, env_without, clear=True), \
             self.settings(AIST_LOG_DIR="", MEDIA_ROOT=str(media_root)):
            self.assertEqual(str(_aist_log_dir()), str(media_root / "aist_logs"))

    def test_bridge_path_uses_same_dir_as_main_path(self):
        # Bridge and celeryworker MUST write to the same shared volume —
        # otherwise the merged read sees only one side.
        main = get_pipeline_log_path("pipe-bridge-paths")
        bridge = get_pipeline_bridge_log_path("pipe-bridge-paths")
        self.assertEqual(main.parent, bridge.parent)
        self.assertEqual(main.name, "pipe-bridge-paths.log")
        self.assertEqual(bridge.name, "pipe-bridge-paths.bridge.log")


class PipelineLogsFullMergeTests(AISTApiBase):

    """`pipeline_logs_full_response` merges both files chronologically."""

    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-merge-full",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        self.main_path = get_pipeline_log_path(self.pipeline.id)
        self.bridge_path = get_pipeline_bridge_log_path(self.pipeline.id)
        self.main_path.parent.mkdir(parents=True, exist_ok=True)

    def _write_both(self, main: str, bridge: str) -> None:
        self.main_path.write_text(main, encoding="utf-8")
        self.bridge_path.write_text(bridge, encoding="utf-8")

    def _get(self) -> str:
        resp = self.client.get(
            reverse("aist_api:pipeline_logs_full", kwargs={"pipeline_id": self.pipeline.id}),
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode("utf-8")

    def test_redis_stream_filters_backlog_and_keeps_live_message_fallbacks(self):
        redis = MagicMock()
        redis.xrevrange.return_value = [
            ("3-0", {"pipeline_id": "other-pipeline", "message": "foreign message"}),
            ("2-0", {"pipeline_id": self.pipeline.id, "message": "second", "level": "INFO"}),
            ("1-0", {"pipeline_id": self.pipeline.id, "message": "first"}),
        ]
        pubsub = redis.pubsub.return_value
        pubsub.listen.return_value = iter([
            {"type": "subscribe", "data": 1},
            {"type": "message", "data": '{"level":"INFO","message":"live"}'},
            {"type": "message", "data": "raw log line"},
        ])
        with patch("aist.services.pipeline_logs.get_redis", return_value=redis):
            response = self.client.get(reverse("aist_api:pipeline_logs_stream_redis", args=[self.pipeline.id]))
            self.assertEqual(response.status_code, 200)
            body = b"".join(response.streaming_content).decode()
        self.assertNotIn("foreign message", body)
        self.assertLess(body.index("first"), body.index("second"))
        self.assertIn("data: INFO live\n\n", body)
        self.assertIn("data: raw log line\n\n", body)
        pubsub.close.assert_called_once()

    def test_file_stream_preserves_multiline_log_events(self):
        for newline in ("\n", "\r\n", "\r"):
            with self.subTest(newline=repr(newline)):
                self._write_both(newline.join(["Traceback", "  File fixture.py", "", "ValueError", ""]), "")
                response = self.client.get(reverse("aist_api:pipeline_logs_stream", args=[self.pipeline.id]))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b"".join(response.streaming_content), (
                    b"data: Traceback\ndata:   File fixture.py\ndata: \ndata: ValueError\ndata: \n\n"
                    b"event: done\ndata: FINISHED\n\n"
                ))

    def test_redis_stream_preserves_multiline_backlog_and_live_events(self):
        for newline in ("\n", "\r\n", "\r"):
            with self.subTest(newline=repr(newline)):
                message = newline.join(["Traceback", "  File fixture.py", "", "ValueError", ""])
                redis = MagicMock()
                redis.xrevrange.return_value = [("1-0", {"pipeline_id": self.pipeline.id, "message": message})]
                redis.pubsub.return_value.listen.return_value = iter([
                    {"type": "message", "data": json.dumps({"message": message})},
                ])
                with patch("aist.services.pipeline_logs.get_redis", return_value=redis):
                    response = self.client.get(reverse("aist_api:pipeline_logs_stream_redis", args=[self.pipeline.id]))
                    self.assertEqual(response.status_code, 200)
                    body = b"".join(response.streaming_content)
                event = b"data: Traceback\ndata:   File fixture.py\ndata: \ndata: ValueError\ndata: \n\n"
                self.assertEqual(body, event + b": connected\n\n" + event)

    def test_file_stream_polls_both_sources_without_repeating_old_lines(self):
        self.pipeline.status = AISTStatus.EXECUTING
        self.pipeline.save(update_fields=["status"])
        self._write_both("first\n", "")
        response = self.client.get(reverse("aist_api:pipeline_logs_stream", args=[self.pipeline.id]))
        events = iter(response.streaming_content)
        self.assertEqual(next(events), b"data: first\ndata: \n\n")
        self._write_both("first\nsecond\n", "bridge result\n")
        self.pipeline.status = AISTStatus.FINISHED
        self.pipeline.save(update_fields=["status"])
        with patch("aist.services.pipeline_logs.time.sleep"):
            remaining = list(events)
        self.assertEqual(remaining, [b"data: second\ndata: [bridge] bridge result\n\n", b"event: done\ndata: FINISHED\n\n"])

    def test_merges_in_timestamp_order(self):
        self._write_both(
            main=(
                "2026-04-29 10:00:00,000 [INFO] pipeline started\n"
                "2026-04-29 10:00:05,000 [INFO] pipeline finished\n"
            ),
            bridge=(
                "2026-04-29 10:00:02,000 [INFO] bridge invocation begin\n"
                "2026-04-29 10:00:03,000 [INFO] claude exited\n"
            ),
        )
        body = self._get()
        # Order MUST be: pipeline started → bridge begin → claude exited → pipeline finished
        idx_start = body.index("pipeline started")
        idx_bridge_begin = body.index("bridge invocation begin")
        idx_bridge_end = body.index("claude exited")
        idx_pipe_end = body.index("pipeline finished")
        self.assertLess(idx_start, idx_bridge_begin)
        self.assertLess(idx_bridge_begin, idx_bridge_end)
        self.assertLess(idx_bridge_end, idx_pipe_end)

    def test_bridge_lines_are_prefixed(self):
        self._write_both(
            main="2026-04-29 10:00:00,000 [INFO] hello\n",
            bridge="2026-04-29 10:00:01,000 [INFO] from-bridge\n",
        )
        body = self._get()
        self.assertIn("[bridge] 2026-04-29 10:00:01,000 [INFO] from-bridge", body)
        # Main line is NOT prefixed.
        self.assertIn("\n2026-04-29 10:00:00,000 [INFO] hello", "\n" + body)
        self.assertNotIn("[bridge] 2026-04-29 10:00:00,000 [INFO] hello", body)

    def test_main_only_returns_main_content(self):
        self._write_both(main="2026-04-29 10:00:00,000 [INFO] x\n", bridge="")
        body = self._get()
        self.assertIn("[INFO] x", body)
        self.assertNotIn("[bridge]", body)

    def test_bridge_only_returns_prefixed_content(self):
        self._write_both(main="", bridge="2026-04-29 10:00:00,000 [INFO] y\n")
        body = self._get()
        self.assertIn("[bridge] 2026-04-29 10:00:00,000 [INFO] y", body)

    def test_continuation_lines_stay_with_their_record(self):
        # Multi-line bridge message — the indented traceback lines must remain
        # attached to their header in the merged output, not float to the top.
        self._write_both(
            main="2026-04-29 10:00:00,000 [INFO] before\n2026-04-29 10:00:10,000 [INFO] after\n",
            bridge=(
                "2026-04-29 10:00:05,000 [ERROR] bridge failed\n"
                "  Traceback (most recent call last):\n"
                "    File 'a.py', line 1\n"
                "  RuntimeError: boom\n"
            ),
        )
        body = self._get()
        bridge_block_start = body.index("[bridge] 2026-04-29 10:00:05,000")
        traceback_pos = body.index("Traceback (most recent call last)")
        runtime_err_pos = body.index("RuntimeError: boom")
        after_pos = body.index("[INFO] after")
        self.assertLess(bridge_block_start, traceback_pos)
        self.assertLess(traceback_pos, runtime_err_pos)
        self.assertLess(runtime_err_pos, after_pos, "continuation lines must precede later main lines")


class PipelineLogsProgressiveMergeTests(AISTApiBase):

    """
    Progressive endpoint serves merged delta + per-source size headers.

    The progressive endpoint renders records for reading, so its bodies carry
    ``HH:MM:SS,mmm`` without the date -- see
    ``PipelineLogsProgressiveDayRenderingTests``.
    """

    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-merge-prog",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        self.main_path = get_pipeline_log_path(self.pipeline.id)
        self.bridge_path = get_pipeline_bridge_log_path(self.pipeline.id)
        self.main_path.parent.mkdir(parents=True, exist_ok=True)
        self.url = reverse(
            "aist_api:pipeline_logs_progressive",
            kwargs={"pipeline_id": self.pipeline.id},
        )

    def _write(self, *, main: str = "", bridge: str = "") -> None:
        self.main_path.write_text(main, encoding="utf-8")
        self.bridge_path.write_text(bridge, encoding="utf-8")

    def test_returns_two_size_headers(self):
        self._write(
            main="2026-04-29 10:00:00,000 [INFO] m\n",
            bridge="2026-04-29 10:00:01,000 [INFO] b\n",
        )
        resp = self.client.get(self.url, data={"tail": 100})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(int(resp["X-Log-Size"]), self.main_path.stat().st_size)
        self.assertEqual(int(resp["X-Bridge-Log-Size"]), self.bridge_path.stat().st_size)

    def test_initial_tail_merges_both_sources(self):
        self._write(
            main="2026-04-29 10:00:00,000 [INFO] m1\n",
            bridge="2026-04-29 10:00:00,500 [INFO] b1\n",
        )
        resp = self.client.get(self.url, data={"tail": 100})
        body = resp.content.decode("utf-8")
        self.assertIn("[INFO] m1", body)
        self.assertIn("[bridge] 10:00:00,500 [INFO] b1", body)

    def test_delta_uses_independent_offsets(self):
        # Step 1: client receives initial tail.
        self._write(
            main="2026-04-29 10:00:00,000 [INFO] m1\n",
            bridge="2026-04-29 10:00:01,000 [INFO] b1\n",
        )
        first = self.client.get(self.url, data={"tail": 100})
        main_off = int(first["X-Log-Size"])
        bridge_off = int(first["X-Bridge-Log-Size"])

        # Step 2: both sides append. Delta poll must return only new content.
        with self.main_path.open("a", encoding="utf-8") as f:
            f.write("2026-04-29 10:00:02,000 [INFO] m2\n")
        with self.bridge_path.open("a", encoding="utf-8") as f:
            f.write("2026-04-29 10:00:03,000 [INFO] b2\n")

        delta = self.client.get(self.url, data={"start": main_off, "bridge_start": bridge_off})
        body = delta.content.decode("utf-8")
        self.assertIn("[INFO] m2", body)
        self.assertIn("[bridge] 10:00:03,000 [INFO] b2", body)
        # Old lines MUST NOT reappear in the delta — that's the duplication
        # guarantee the per-source offsets buy us.
        self.assertNotIn("[INFO] m1", body)
        self.assertNotIn("[INFO] b1", body)

    def test_delta_with_only_bridge_appended(self):
        self._write(
            main="2026-04-29 10:00:00,000 [INFO] m1\n",
            bridge="",
        )
        first = self.client.get(self.url, data={"tail": 100})
        main_off = int(first["X-Log-Size"])
        bridge_off = int(first["X-Bridge-Log-Size"])
        # Bridge writes its first line AFTER the initial tail.
        self.bridge_path.write_text(
            "2026-04-29 10:00:05,000 [INFO] late-bridge\n", encoding="utf-8",
        )
        delta = self.client.get(self.url, data={"start": main_off, "bridge_start": bridge_off})
        body = delta.content.decode("utf-8")
        self.assertIn("[bridge] 10:00:05,000 [INFO] late-bridge", body)
        # Main file unchanged → no main delta.
        self.assertNotIn("[INFO] m1", body)
        # X-Log-Size unchanged; X-Bridge-Log-Size grew.
        self.assertEqual(int(delta["X-Log-Size"]), main_off)
        self.assertGreater(int(delta["X-Bridge-Log-Size"]), bridge_off)

    def test_missing_bridge_file_is_treated_as_empty(self):
        # Bridge has never run for this pipeline — file does not exist.
        self.main_path.write_text(
            "2026-04-29 10:00:00,000 [INFO] only-main\n", encoding="utf-8",
        )
        if self.bridge_path.exists():
            self.bridge_path.unlink()
        resp = self.client.get(self.url, data={"tail": 100})
        body = resp.content.decode("utf-8")
        self.assertIn("[INFO] only-main", body)
        self.assertNotIn("[bridge]", body)
        self.assertEqual(int(resp["X-Bridge-Log-Size"]), 0)


class PipelineLogsFullRotatedMergeTests(AISTApiBase):

    """
    Full/Download endpoints must read ``{pid}.log.N…log.1, .log`` and
    ``{pid}.bridge.log.N…bridge.log.1, .bridge.log`` — RotatingFileHandler
    pushes older content to numbered backups, and the merge must include
    them, otherwise the UI shows a truncated tail after the first 10MB.
    """

    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-merge-rotated",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        self.main_path = get_pipeline_log_path(self.pipeline.id)
        self.bridge_path = get_pipeline_bridge_log_path(self.pipeline.id)
        self.main_path.parent.mkdir(parents=True, exist_ok=True)
        self._written: list[Path] = []

    def tearDown(self):
        for path in self._written:
            path.unlink(missing_ok=True)
        super().tearDown()

    def _write(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        self._written.append(path)

    def _full_url(self) -> str:
        return reverse(
            "aist_api:pipeline_logs_full",
            kwargs={"pipeline_id": self.pipeline.id},
        )

    def _download_url(self) -> str:
        return reverse(
            "aist_api:pipeline_logs_download",
            kwargs={"pipeline_id": self.pipeline.id},
        )

    def _seed_six_rotated_lines(self) -> None:
        # RotatingFileHandler convention: newest rotation is .1, oldest is .N.
        # Chronological order therefore is .2, .1, live for both streams.
        self._write(
            self.main_path.with_name(self.main_path.name + ".2"),
            "2025-01-01 00:00:00 [INFO] old-main\n",
        )
        self._write(
            self.main_path.with_name(self.main_path.name + ".1"),
            "2025-01-01 00:00:02 [INFO] mid-main\n",
        )
        self._write(
            self.main_path,
            "2025-01-01 00:00:04 [INFO] new-main\n",
        )
        self._write(
            self.bridge_path.with_name(self.bridge_path.name + ".2"),
            "2025-01-01 00:00:01 [INFO] old-bridge\n",
        )
        self._write(
            self.bridge_path.with_name(self.bridge_path.name + ".1"),
            "2025-01-01 00:00:03 [INFO] mid-bridge\n",
        )
        self._write(
            self.bridge_path,
            "2025-01-01 00:00:05 [INFO] new-bridge\n",
        )

    def test_full_response_includes_all_rotated_lines_in_order(self):
        self._seed_six_rotated_lines()
        resp = self.client.get(self._full_url())
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        for marker in ("old-main", "mid-main", "new-main",
                       "old-bridge", "mid-bridge", "new-bridge"):
            self.assertIn(marker, body, f"missing line: {marker}")
        # Order is strict chronological by leading timestamp:
        # 00 old-main → 01 old-bridge → 02 mid-main → 03 mid-bridge →
        # 04 new-main → 05 new-bridge.
        positions = [body.index(m) for m in (
            "old-main", "old-bridge", "mid-main",
            "mid-bridge", "new-main", "new-bridge",
        )]
        self.assertEqual(positions, sorted(positions))
        # Bridge-origin lines MUST carry the [bridge] prefix; main lines MUST NOT.
        self.assertIn("[bridge] 2025-01-01 00:00:01 [INFO] old-bridge", body)
        self.assertIn("[bridge] 2025-01-01 00:00:03 [INFO] mid-bridge", body)
        self.assertIn("[bridge] 2025-01-01 00:00:05 [INFO] new-bridge", body)
        self.assertNotIn("[bridge] 2025-01-01 00:00:00 [INFO] old-main", body)
        self.assertNotIn("[bridge] 2025-01-01 00:00:02 [INFO] mid-main", body)
        self.assertNotIn("[bridge] 2025-01-01 00:00:04 [INFO] new-main", body)

    def test_download_response_includes_all_rotated_lines(self):
        self._seed_six_rotated_lines()
        resp = self.client.get(self._download_url())
        self.assertEqual(resp.status_code, 200)
        self.assertIn(
            f'attachment; filename="pipeline-{self.pipeline.id}.log"',
            resp["Content-Disposition"],
        )
        body = resp.content.decode("utf-8")
        for marker in ("old-main", "mid-main", "new-main",
                       "old-bridge", "mid-bridge", "new-bridge"):
            self.assertIn(marker, body, f"missing line in download: {marker}")

    def test_no_rotated_files_matches_pre_rotation_behavior(self):
        # Regression guard: when only the live file exists the body must be
        # byte-identical to a direct read of that file (no extra newlines,
        # no synthetic separators introduced by the rotated-aware reader).
        main_text = "2025-01-01 00:00:00 [INFO] solo-main\n"
        bridge_text = "2025-01-01 00:00:01 [INFO] solo-bridge\n"
        self._write(self.main_path, main_text)
        self._write(self.bridge_path, bridge_text)
        resp = self.client.get(self._full_url())
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("[INFO] solo-main", body)
        self.assertIn("[bridge] 2025-01-01 00:00:01 [INFO] solo-bridge", body)
        # No leakage from prior pipelines or rotated siblings.
        self.assertNotIn(".log.1", body)
        self.assertNotIn(".log.2", body)


class PipelineLogsProgressiveDayRenderingTests(AISTApiBase):

    """
    What an operator watching the Logs panel actually sees.

    The date is identical on every record of a run that virtually always fits
    inside one day, and it cost ~11 characters of every line in a panel that is
    already too wide to read. The backend therefore strips it and announces the
    day instead; the page only echoes ``X-Log-Day`` back. The files keep their
    full timestamps -- ``_merge_log_chunks`` sorts on them and the byte offsets
    index the files verbatim -- which is why ``Full log`` and ``Download`` must
    keep serving them unchanged.
    """

    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-log-day",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        self.main_path = get_pipeline_log_path(self.pipeline.id)
        self.bridge_path = get_pipeline_bridge_log_path(self.pipeline.id)
        self.main_path.parent.mkdir(parents=True, exist_ok=True)
        self.url = reverse(
            "aist_api:pipeline_logs_progressive",
            kwargs={"pipeline_id": self.pipeline.id},
        )

    def _write(self, *, main: str = "", bridge: str = "") -> None:
        self.main_path.write_text(main, encoding="utf-8")
        self.bridge_path.write_text(bridge, encoding="utf-8")

    def test_opening_the_panel_announces_the_day_once_and_drops_it_from_records(self):
        self._write(
            main=(
                "2026-10-04 18:25:00,885 [INFO] [dast][run] run admitted\n"
                "2026-10-04 18:25:10,247 [INFO] [dast][p0] launch resolved\n"
            ),
            bridge="2026-10-04 18:25:05,000 [INFO] skill invoked\n",
        )
        resp = self.client.get(self.url, data={"tail": 100})
        body = resp.content.decode("utf-8")

        self.assertEqual(body.count("──────── 2026-10-04 ────────"), 1)
        self.assertNotIn("2026-10-04 18:25", body)
        self.assertIn("18:25:00,885 [INFO] [dast][run] run admitted", body)
        self.assertIn("18:25:10,247 [INFO] [dast][p0] launch resolved", body)
        # The bridge tag sits BEFORE the timestamp and must survive the strip.
        self.assertIn("[bridge] 18:25:05,000 [INFO] skill invoked", body)
        self.assertEqual(resp["X-Log-Day"], "2026-10-04")

    def test_poll_does_not_repeat_a_day_the_client_already_has(self):
        self._write(main="2026-10-04 18:25:00,885 [INFO] first\n")
        first = self.client.get(self.url, data={"tail": 100})
        offset = int(first["X-Log-Size"])
        day = first["X-Log-Day"]

        with self.main_path.open("a", encoding="utf-8") as handle:
            handle.write("2026-10-04 18:25:30,100 [INFO] second\n")

        delta = self.client.get(
            self.url,
            data={"start": offset, "bridge_start": 0, "day": day},
        )
        body = delta.content.decode("utf-8")
        self.assertNotIn("────", body)
        self.assertIn("18:25:30,100 [INFO] second", body)
        self.assertEqual(delta["X-Log-Day"], "2026-10-04")

    def test_a_run_crossing_midnight_announces_the_new_day(self):
        self._write(main="2026-10-04 23:59:59,900 [INFO] before midnight\n")
        first = self.client.get(self.url, data={"tail": 100})
        offset = int(first["X-Log-Size"])

        with self.main_path.open("a", encoding="utf-8") as handle:
            handle.write("2026-10-05 00:00:01,100 [INFO] after midnight\n")

        delta = self.client.get(
            self.url,
            data={"start": offset, "bridge_start": 0, "day": first["X-Log-Day"]},
        )
        body = delta.content.decode("utf-8")
        self.assertIn("──────── 2026-10-05 ────────", body)
        self.assertIn("00:00:01,100 [INFO] after midnight", body)
        self.assertEqual(delta["X-Log-Day"], "2026-10-05")

    def test_continuation_lines_of_a_multiline_record_are_untouched(self):
        self._write(
            main=(
                "2026-10-04 18:25:00,885 [ERROR] job failed\n"
                "  Traceback (most recent call last):\n"
                "  RuntimeError: boom\n"
            ),
        )
        body = self.client.get(self.url, data={"tail": 100}).content.decode("utf-8")
        self.assertIn("\n  Traceback (most recent call last):\n", body)
        self.assertIn("\n  RuntimeError: boom", body)

    def test_full_log_and_download_still_carry_the_date(self):
        self._write(
            main="2026-10-04 18:25:00,885 [INFO] keep my date\n",
            bridge="2026-10-04 18:25:01,000 [INFO] bridge keeps it too\n",
        )
        for name in ("pipeline_logs_full", "pipeline_logs_download"):
            with self.subTest(endpoint=name):
                resp = self.client.get(
                    reverse(f"aist_api:{name}", kwargs={"pipeline_id": self.pipeline.id}),
                )
                body = resp.content.decode("utf-8")
                self.assertIn("2026-10-04 18:25:00,885 [INFO] keep my date", body)
                self.assertIn("[bridge] 2026-10-04 18:25:01,000 [INFO] bridge keeps it too", body)
                self.assertNotIn("────", body)

    def test_a_malformed_day_is_rejected_instead_of_silently_ignored(self):
        self._write(main="2026-10-04 18:25:00,885 [INFO] x\n")
        resp = self.client.get(self.url, data={"start": 0, "day": "yesterday"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("day", resp.json())


class PipelineLogSourceTaggingTests(AISTApiBase):

    """
    Every line in a pipeline log names where it came from.

    A containerised step tags its own lines with the analyzer's catalog name before they
    reach this file (``[dast] …``, from ``pipeline.docker_utils``); the platform's own
    lines had nothing, so two analyzers and the worker were indistinguishable once their
    output interleaved.
    """

    def setUp(self):
        super().setUp()
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-log-source",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        self.log_path = get_pipeline_log_path(self.pipeline.id)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        # The handler appends, and the log dir outlives the test database.
        self.log_path.write_text("", encoding="utf-8")
        self.addCleanup(uninstall_pipeline_file_logging, self.pipeline.id)

    def _written_lines(self) -> list[str]:
        return [line for line in self.log_path.read_text(encoding="utf-8").splitlines() if line]

    def test_a_platform_record_names_the_platform(self):
        logger = install_pipeline_logging(self.pipeline.id)
        logger.info("deduplication finished: 12 findings")

        line, = self._written_lines()
        self.assertIn("[INFO] [aist] deduplication finished: 12 findings", line)

    def test_a_record_that_already_names_its_source_is_left_alone(self):
        logger = install_pipeline_logging(self.pipeline.id)
        logger.info("[dast][p8/publish] triage board -> reports/triage.html")

        line, = self._written_lines()
        self.assertIn("[INFO] [dast][p8/publish] triage board -> reports/triage.html", line)
        self.assertNotIn("[aist]", line)

    def test_two_pipelines_sharing_the_logger_do_not_double_tag(self):
        """Concurrent pipelines each add a handler to the shared ``pipeline`` logger."""
        other = AISTPipeline.objects.create(
            id="pipe-log-source-2",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        other_path = get_pipeline_log_path(other.id)
        other_path.write_text("", encoding="utf-8")
        self.addCleanup(uninstall_pipeline_file_logging, other.id)
        install_pipeline_logging(self.pipeline.id)
        install_pipeline_logging(other.id)

        logging.getLogger("pipeline").info("uploading results")

        for path in (self.log_path, other_path):
            with self.subTest(log=path.name):
                line, = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln]
                self.assertIn("[aist] uploading results", line)
                self.assertNotIn("[aist] [aist]", line)
