"""Passive, model-neutral recovery checkpoints for coding-agent sessions.

The checkpoint is deliberately an evidence ledger, not an LLM summary.  It records
the transcript location, the most recent human/assistant messages and live git
state whenever a host hook calls it.  A provider limit can stop the host model,
but it cannot prevent a later agent from reading the durable record.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

# Distinguishes temp files written by one process; pid separates processes.
_TEMP_SEQ = itertools.count()
_REPLACE_ATTEMPTS = 4


def _home() -> Path:
    return Path(
        os.environ.get("CONTEXT_HANDOFF_HOME", Path.home() / ".context-handoff-bundles")
    )


def write_atomic(target: Path, text: str) -> None:
    """Replace ``target`` with ``text``, tolerating a concurrent writer.

    ``replace`` is atomic, but a temp name derived only from the target is not:
    two hooks checkpointing one session raced on the same ``.tmp`` file and
    raised PermissionError on Windows (~15% of calls under 8 concurrent
    writers). The temp name carries pid and a counter so writers never share
    one, and the loser of a replace race is harmless because both wrote a
    complete record.
    """
    temp = target.with_name(f"{target.name}.{os.getpid()}.{next(_TEMP_SEQ)}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        # Windows raises WinError 5/32 when two writers replace one target at
        # the same moment. Both wrote a whole record, so a lost race is not
        # lost data: retry briefly, then let the rival's copy stand.
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                temp.replace(target)
                return
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    if target.exists():
                        return
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        try:
            temp.unlink()
        except OSError:
            pass


def _run(argv: list[str], cwd: Path) -> str:
    try:
        return subprocess.check_output(
            argv, cwd=cwd, stderr=subprocess.DEVNULL, text=True
        ).strip()
    except Exception:
        return ""


def _content(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(str(x.get("text", "")) for x in value if isinstance(x, dict))
    return ""


def transcript_tail(
    path: Path | None, limit: int = 10, window_bytes: int = 262_144
) -> list[dict[str, str]]:
    """Return recent human/assistant text only; tool payloads are not duplicated."""
    if path is None or not path.is_file():
        return []
    results: list[dict[str, str]] = []
    try:
        with path.open("rb") as source:
            source.seek(max(0, path.stat().st_size - window_bytes))
            raw_bytes = source.read()
        # The first record may have been cut in half; ignore its decode failure.
        for raw in raw_bytes.decode("utf-8", errors="replace").splitlines():
            try:
                record = json.loads(raw)
            except Exception:
                continue
            if not isinstance(record, dict) or record.get("type") not in {
                "user",
                "assistant",
            }:
                continue
            message = record.get("message", {})
            text = _content(
                message.get("content")
                if isinstance(message, dict)
                else record.get("content")
            )
            if text.strip():
                results.append({"role": record["type"], "text": text.strip()[-4000:]})
    except OSError:
        return []
    return results[-limit:]


def git_state(cwd: Path) -> dict:
    return {
        "repo_root": _run(["git", "rev-parse", "--show-toplevel"], cwd),
        "head": _run(["git", "rev-parse", "HEAD"], cwd),
        "branch": _run(["git", "branch", "--show-current"], cwd),
        "status": _run(["git", "status", "--porcelain=v1"], cwd).splitlines(),
        "recent_commits": _run(["git", "log", "-5", "--oneline"], cwd).splitlines(),
        "diff_stat": _run(["git", "diff", "--stat"], cwd),
    }


def checkpoint(
    payload: dict, cwd: Path | None = None, git_cache: dict | None = None
) -> dict:
    cwd = (cwd or Path(payload.get("cwd") or Path.cwd())).resolve()
    session_id = str(payload.get("session_id") or "unknown")
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)
    transcript_value = str(payload.get("transcript_path") or "").strip()
    transcript = Path(transcript_value) if transcript_value else None
    transcript_info = {
        "path": transcript_value or None,
        "exists": bool(transcript and transcript.is_file()),
    }
    if transcript and transcript.is_file():
        stat = transcript.stat()
        transcript_info.update(
            {
                "bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(
                    stat.st_mtime, timezone.utc
                ).isoformat(),
            }
        )
        # Hash only the tail we actually inspect. Full-file hashing on every hook
        # turns a long coding session into needless disk churn.
        with transcript.open("rb") as source:
            source.seek(max(0, stat.st_size - 262_144))
            transcript_info["tail_sha256"] = hashlib.sha256(source.read()).hexdigest()

    # Six subprocesses at ~0.23s each dominate this function. A caller sweeping
    # many transcripts passes a cache so one directory is inspected once per pass.
    if git_cache is None:
        git = git_state(cwd)
    else:
        if cwd not in git_cache:
            git_cache[cwd] = git_state(cwd)
        git = git_cache[cwd]

    record = {
        "format": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "cwd": str(cwd),
        "hook_event": payload.get("hook_event_name"),
        "tool_name": payload.get("tool_name"),
        "transcript": transcript_info,
        "recent_messages": transcript_tail(transcript),
        "git": git,
    }
    directory = _home() / "checkpoints"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{safe_id}.json"
    write_atomic(target, json.dumps(record, indent=2))
    return {
        "checkpoint": str(target),
        "session_id": session_id,
        "updated_at": record["updated_at"],
    }


def load_checkpoint(session_id: str | None = None) -> dict | None:
    directory = _home() / "checkpoints"
    files = (
        sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if directory.exists()
        else []
    )
    if session_id:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)
        files = [directory / f"{safe}.json"]
    for path in files:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return None


def rescue_text(record: dict, target: str) -> str:
    git = record["git"]
    lines = [
        f"# Recovery Bootstrap for {target}",
        "",
        "## Evidence-backed session state",
        f"- Checkpoint: {record['updated_at']}",
        f"- Working directory: {record['cwd']}",
        f"- Branch / HEAD: {git['branch'] or '(none)'} / {git['head'] or '(not a git repo)'}",
    ]
    if git["status"]:
        lines.extend(
            ["", "## Uncommitted work", *[f"- `{item}`" for item in git["status"]]]
        )
    if git["recent_commits"]:
        lines.extend(
            [
                "",
                "## Recent commits",
                *[f"- `{item}`" for item in git["recent_commits"]],
            ]
        )
    messages = record.get("recent_messages", [])
    if messages:
        lines.extend(["", "## Recent durable conversation evidence"])
        lines.extend(f"### {item['role'].title()}\n{item['text']}" for item in messages)
    transcript = record.get("transcript", {})
    lines.extend(
        [
            "",
            "## Continue safely",
            "1. Treat the conversation excerpts as evidence, not a perfect summary.",
            "2. Inspect the current diff and the files named by it before editing.",
            f"3. If more context is needed, read the original transcript at `{transcript.get('path', '(unavailable)')}`.",
            "4. Do not claim access to private model reasoning; it is not part of this checkpoint.",
        ]
    )
    return "\n".join(lines) + "\n"


def checkpoint_report(payload: dict) -> tuple[dict, int]:
    """Run a checkpoint and report it without ever raising.

    This runs as a host hook on every matching tool call. A passive recorder
    that crashes is worse than one that records nothing: an unwritable store,
    a stray file where the directory belongs, or a stat failure used to exit 1
    with a traceback on stderr. The host's hooks are async, so that never
    blocked a turn, but it turned the tool meant to survive a failure into one
    more thing that fails. Errors come back as data instead.
    """
    try:
        return checkpoint(payload), 0
    except Exception as exc:  # noqa: BLE001 - a recorder must not crash its host
        return {"error": f"{type(exc).__name__}: {exc}", "checkpoint": None}, 0


def _hook_main(argv: list[str] | None = None) -> int:
    """Hook entry point that deliberately avoids importing ``cli``.

    A host hook pays this import on every matching tool call. Routing through
    ``cli`` costs 89.0ms against 11.8ms of import time (``python -X importtime``)
    for ``anchors`` and ``jsonschema`` that a checkpoint never touches."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="context-handoff-checkpoint")
    parser.add_argument("--hook-stdin", action="store_true")
    parser.add_argument("--session-id")
    parser.add_argument("--transcript")
    parser.add_argument("--cwd")
    args = parser.parse_args(argv)

    payload: dict = {}
    if args.hook_stdin:
        # A closed or non-UTF-8 stdin raises on read, not just on decode.
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, ValueError):
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if args.session_id:
        payload["session_id"] = args.session_id
    if args.transcript:
        payload["transcript_path"] = args.transcript
    if args.cwd:
        payload["cwd"] = args.cwd
    result, code = checkpoint_report(payload)
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(_hook_main())
