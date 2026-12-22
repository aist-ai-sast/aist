"""
Best-effort static analysis of a shell script via the ``shellcheck`` binary.

Advisory only: a build script is platform-administrator configuration and is not
screened for what it does. ``shellcheck`` is installable as ``shellcheck-py`` from
PyPI; when the binary is absent the check returns an empty list.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# shellcheck wrapper (requires shellcheck-py or system shellcheck)
# ---------------------------------------------------------------------------

_SHELLCHECK_SEVERITIES = frozenset({"error", "warning", "info", "style"})
_MIN_SEVERITY = "warning"


def validate_with_shellcheck(
    content: str,
    *,
    severity: str = _MIN_SEVERITY,
    shell: str = "bash",
) -> list[str]:
    """
    Run ``shellcheck`` against *content* and return a list of human-readable
    issue strings.

    Returns an empty list when:
    - no issues are found, OR
    - ``shellcheck`` binary is not available (degrades gracefully).

    Install ``shellcheck-py`` via pip to make this check available in all
    environments without a system-level dependency.

    :param content: Shell script source to validate.
    :param severity: Minimum shellcheck severity level to report.
    :param shell: Shell dialect passed to shellcheck ``--shell``.
    :raises ValueError: If *severity* is not a recognised level.
    """
    if severity not in _SHELLCHECK_SEVERITIES:
        msg = f"Unknown severity {severity!r}; expected one of {sorted(_SHELLCHECK_SEVERITIES)}"
        raise ValueError(msg)

    shellcheck_bin = shutil.which("shellcheck")
    if shellcheck_bin is None:
        _logger.warning(
            "shellcheck binary not found; skipping script validation. "
            "Install shellcheck-py (pip) to enable static analysis of entrypoint scripts.",
        )
        return []

    with tempfile.NamedTemporaryFile(suffix=".sh", mode="w", encoding="utf-8", delete=False) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)

    try:
        result = subprocess.run(
            [shellcheck_bin, f"--severity={severity}", f"--shell={shell}", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _logger.warning("shellcheck timed out; skipping validation.")
        return []
    except OSError:
        _logger.exception("shellcheck execution failed; skipping validation.")
        return []
    finally:
        tmp_path.unlink(missing_ok=True)

    if result.returncode == 0:
        return []

    return [line for line in result.stdout.splitlines() if line.strip()]
