"""Independent Claude transcript watcher.

Hooks are fast but not guaranteed to run when a host fails or a usage limit
cuts a turn short. This watcher observes transcript writes directly and refreshes
the same checkpoint without calling any model.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .checkpoint import checkpoint


def _cwd_for(transcript: Path) -> str | None:
    """Read a small tail and use the newest host-supplied cwd when available."""
    try:
        with transcript.open("rb") as source:
            source.seek(max(0, transcript.stat().st_size - 262_144))
            lines = source.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            item = json.loads(line)
            if isinstance(item.get("cwd"), str):
                return item["cwd"]
    except (OSError, json.JSONDecodeError):
        pass
    return None


def scan(projects: Path, seen: dict[Path, tuple[int, int]]) -> int:
    refreshed = 0
    for transcript in projects.rglob("*.jsonl"):
        try:
            stat = transcript.stat()
        except OSError:
            continue
        marker = (stat.st_mtime_ns, stat.st_size)
        if seen.get(transcript) == marker:
            continue
        seen[transcript] = marker
        checkpoint(
            {
                "session_id": transcript.stem,
                "transcript_path": str(transcript),
                "cwd": _cwd_for(transcript),
                "hook_event_name": "TranscriptWatch",
            }
        )
        refreshed += 1
    return refreshed


def main() -> int:
    parser = argparse.ArgumentParser(prog="context-handoff-watch")
    parser.add_argument(
        "--projects", type=Path, default=Path.home() / ".claude" / "projects"
    )
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    seen: dict[Path, tuple[int, int]] = {}
    while True:
        if args.projects.is_dir():
            scan(args.projects, seen)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
