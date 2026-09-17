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

from .checkpoint import _home, checkpoint, write_atomic

# A cold start would otherwise checkpoint every transcript ever written. Each
# one costs about 0.1s in git subprocesses, so a real tree (7,000+ files on the
# machine this was measured on) spends minutes before reaching the live session.
DEFAULT_MAX_AGE_SECONDS = 86400


def _seen_path() -> Path:
    return _home() / "watcher-seen.json"


def load_seen() -> dict[Path, tuple[int, int]]:
    """Restore scan state so a restart does not repeat the cold start."""
    try:
        raw = json.loads(_seen_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        Path(key): (int(value[0]), int(value[1]))
        for key, value in raw.items()
        if isinstance(value, list) and len(value) == 2
    }


def save_seen(seen: dict[Path, tuple[int, int]]) -> None:
    path = _seen_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        write_atomic(
            path, json.dumps({str(key): list(value) for key, value in seen.items()})
        )
    except OSError:
        # Losing scan state costs one redundant pass, never correctness.
        pass


def _cwd_for(transcript: Path) -> str | None:
    """Read a small tail and use the newest host-supplied cwd when available."""
    try:
        with transcript.open("rb") as source:
            source.seek(max(0, transcript.stat().st_size - 262_144))
            lines = source.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            # Per record, never per scan: the newest line is usually a partial
            # write from the session still appending, and the first tail read
            # starts mid-record. Aborting on either discarded every older
            # valid cwd and fell back to the daemon's own directory, so the
            # checkpoint's git state described the wrong repo.
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and isinstance(item.get("cwd"), str):
                return item["cwd"]
    except OSError:
        pass
    return None


def scan(
    projects: Path,
    seen: dict[Path, tuple[int, int]],
    max_age_seconds: float | None = DEFAULT_MAX_AGE_SECONDS,
) -> int:
    refreshed = 0
    cutoff = time.time() - max_age_seconds if max_age_seconds is not None else None
    # Scoped to this pass: the next one must observe fresh git state.
    git_cache: dict = {}
    for transcript in projects.rglob("*.jsonl"):
        try:
            stat = transcript.stat()
        except OSError:
            continue
        if cutoff is not None and stat.st_mtime < cutoff:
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
            },
            git_cache=git_cache,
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
    parser.add_argument(
        "--max-age-days",
        type=float,
        default=DEFAULT_MAX_AGE_SECONDS / 86400,
        help="ignore transcripts untouched for longer than this; 0 scans everything",
    )
    args = parser.parse_args()
    max_age = args.max_age_days * 86400 if args.max_age_days > 0 else None
    seen = load_seen()
    while True:
        if args.projects.is_dir():
            if scan(args.projects, seen, max_age_seconds=max_age):
                save_seen(seen)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
