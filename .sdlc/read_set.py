"""
Derive the `reuse` read set and cut it into slices, as `.sdlc/review-process.md` "The reuse read set" states.

    python3 .sdlc/read_set.py   the read set as JSON: one entry per slice, with its id, size and files
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from git_query import GitError, changed_paths, git_entries
from route import READ_SET_REVIEWER, ROOT, SCOPE_PATH, Scope

if TYPE_CHECKING:
    from pathlib import Path

SLICE_BYTES = 409_600


@dataclass(frozen=True, slots=True)
class Slice:

    """One pass of the read set; its id is the lowest-sorting path it holds."""

    slice_id: str
    files: tuple[str, ...]
    size: int


def text_paths(root: Path, paths: list[str]) -> frozenset[str]:
    """Classify only candidate diff paths, including new files; do not scan the repository."""
    candidates = [path for path in paths if (root / path).is_file() and not (root / path).is_symlink()]
    if not candidates:
        return frozenset()
    try:
        return frozenset(git_entries(root, "grep", "--untracked", "-I", "--name-only", "-z", "-e", "", "--",
                                     *(f":(literal){path}" for path in candidates)))
    except GitError as exc:
        if exc.returncode == 1:  # All candidates are empty or binary.
            return frozenset()
        raise


def members(scope: Scope, text: frozenset[str]) -> list[str]:
    """Return every file of `text` claimed by a part routed to `reuse`, less that part's `reuse_excludes`."""
    found = []
    for path in text:
        rule = scope.route(path)
        if rule is not None and READ_SET_REVIEWER in rule.reviewers and not rule.excludes_from_reuse(path):
            found.append(path)
    return sorted(found)


def slices(root: Path, read_set: list[str], limit: int = SLICE_BYTES) -> list[Slice]:
    """
    Cut `read_set` into slices of at most `limit` bytes, in sorted path order.

    Only changed files enter the read set. A file is never split, and one larger
    than `limit` is a slice of its own.
    """
    size = {path: (root / path).stat().st_size for path in read_set}
    groups = _pack(sorted(read_set), size, limit)
    return [Slice(slice_id=group[0], files=tuple(group), size=sum(size[p] for p in group)) for group in groups]


def _pack(paths: list[str], size: dict[str, int], limit: int) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for path in paths:
        if current and current_size + size[path] > limit:
            groups.append(current)
            current, current_size = [], 0
        current.append(path)
        current_size += size[path]
    if current:
        groups.append(current)
    return groups


def main() -> int:
    changed = changed_paths(ROOT)
    read_set = members(Scope.load(SCOPE_PATH), text_paths(ROOT, changed))
    cut = slices(ROOT, read_set)
    payload = [{"id": s.slice_id, "size": s.size, "files": list(s.files)} for s in cut]
    sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
