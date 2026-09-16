"""Build a context handoff bundle directly from Claude Code runtime events.

No model call: the runtime adapter writes one JSONL line per event for a
session (``{seq, t, kind, agentId?, source, data}``) at
``~/.claude/mods/state/events/<sessionId>.jsonl``. This module reads that
log and produces the same bundle files ``save`` produces, through the same
storage/scoring primitives, so the result lists and loads exactly like any
other bundle.

This is deliberately an evidence ledger, not a summary: findings and
recommendations are left empty because deciding *why* something matters is
the model's job (the CLI genuinely cannot see the conversation). What this
module fills is *what happened*, verified against the filesystem: modified
and observed files, the current sha256 of every modified file, the active
model, subagent activity, recent tool calls, and usage pressure. Anchors
are machine-written directly (path + hash) and never go through
``anchors.parse_anchor`` -- there is no free-form prose to parse here.

Run as:
    py -3.12 -m context_handoff_bundle.from_events --events <jsonl> \\
        [--session <id>] [--task "<text>"] [--reason "<text>"] \\
        [--out-dir <dir>]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

from .anchors import repo_relative
from .cli import (
    REQUIRED_FILES,
    build_bundle_metadata,
    build_open_questions,
    render_markdown,
    slugify,
    write_json,
)
from .quality import score_bundle
from .storage import BundleStore, _git_info, resolve_store, save_bundle
from .tokens import bundle_tokens, estimate_reread_tokens

MAX_FILES = 40
MAX_ACTIONS = 12
# Keep-it-simple decision detector: a substring match on prompt previews and
# denied tool-call text. It will over- and under-match real decisions; that
# is an accepted limitation, not a semantic classifier.
DECISION_KEYWORDS = ("decide", "decision", "chose")


def _iter_events(jsonl_path: Path):
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _dedupe(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def _sha256_file(path_str: str) -> str | None:
    """Full sha256 hex of the file's current content, or None when the
    path does not exist on disk. Never guessed from event data."""
    p = Path(path_str)
    try:
        if not p.is_file():
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def _tool_target(args: dict) -> str | None:
    # ToolRequested.args is clipped to a string by the adapter when it is long (safe()); no target then.
    if not isinstance(args, dict):
        return None
    for key in ("file_path", "path", "command"):
        value = args.get(key)
        if value:
            return value
    return None


def extract_event_evidence(
    events: list[dict],
    task: str | None = None,
    reason: str | None = None,
) -> dict:
    """Turn parsed event dicts into structured, machine-verified evidence.

    Never invents a value: a field with nothing in the events to derive it
    from is left None/empty rather than guessed.
    """
    session_cwd: str | None = None
    last_prompt_preview: str | None = None
    last_turn_completed: dict | None = None
    requested_ids: set[str] = set()
    completed_ids: set[str] = set()
    request_by_id: dict[str, dict] = {}
    modified_files: list[str] = []
    observed_files: list[str] = []
    line_ranges: list[dict] = []
    tool_completions: list[dict] = []
    last_model_main: str | None = None
    subagents_completed: list[dict] = []
    subagents_started: dict[str, dict] = {}
    decision_anchors: list[dict] = []
    last_usage_changed: dict | None = None

    for ev in events:
        kind = ev.get("kind")
        data = ev.get("data") or {}
        agent_id = ev.get("agentId")

        if kind == "SessionStarted":
            session_cwd = data.get("cwd", session_cwd)

        elif kind == "PromptSubmitted":
            preview = data.get("preview") or ""
            last_prompt_preview = preview
            if any(k in preview.lower() for k in DECISION_KEYWORDS):
                decision_anchors.append({"kind": "prompt", "text": preview})

        elif kind == "TurnCompleted":
            last_turn_completed = data

        elif kind == "ToolRequested":
            tool_use_id = data.get("tool_use_id")
            if tool_use_id:
                requested_ids.add(tool_use_id)
                request_by_id[tool_use_id] = data
            tool = data.get("tool")
            args = data.get("args") or {}
            if tool in ("Read", "Edit"):
                path = args.get("file_path")
                if path:
                    entry = {"tool": tool, "path": path}
                    if "offset" in args:
                        entry["offset"] = args["offset"]
                    if "limit" in args:
                        entry["limit"] = args["limit"]
                    if "old_string" in args:
                        entry["has_old_string"] = True
                    line_ranges.append(entry)

        elif kind == "ToolCompleted":
            tool_use_id = data.get("tool_use_id")
            if tool_use_id:
                completed_ids.add(tool_use_id)
            req_args = (request_by_id.get(tool_use_id) or {}).get("args") or {}
            target = _tool_target(req_args)
            denied = data.get("denied")
            entry = {
                "tool": data.get("tool"),
                "target": target,
                "denied": denied,
                "isError": data.get("isError"),
            }
            tool_completions.append(entry)
            if denied:
                decision_anchors.append(
                    {
                        "kind": "denied",
                        "tool": data.get("tool"),
                        "target": target,
                        "text": denied,
                    }
                )

        elif kind == "FileModified":
            path = data.get("path")
            if path:
                modified_files.append(path)

        elif kind == "FileObserved":
            path = data.get("path")
            if path:
                observed_files.append(path)

        elif kind == "ModelStep":
            if agent_id is None:
                last_model_main = data.get("model")

        elif kind == "SubagentStarted":
            child = data.get("childAgentId")
            if child:
                subagents_started[child] = data

        elif kind == "SubagentCompleted":
            subagents_completed.append(
                {
                    "type": data.get("type"),
                    "model": data.get("model"),
                    "reason": data.get("reason"),
                    "usage": data.get("usage"),
                }
            )
            subagents_started.pop(agent_id, None)

        elif kind == "UsageChanged":
            last_usage_changed = data

    modified_unique = _dedupe(modified_files)
    modified_capped = modified_unique[:MAX_FILES]
    modified_cut = max(0, len(modified_unique) - MAX_FILES)

    observed_unique = _dedupe(observed_files)
    observed_capped = observed_unique[:MAX_FILES]
    observed_cut = max(0, len(observed_unique) - MAX_FILES)

    recent_actions = tool_completions[-MAX_ACTIONS:]
    actions_cut = max(0, len(tool_completions) - MAX_ACTIONS)

    modified_hashes = [{"path": p, "sha256": _sha256_file(p)} for p in modified_capped]

    pending_tools = requested_ids - completed_ids
    turn_boundary = {
        "turn_id": (last_turn_completed or {}).get("turnId"),
        "reason": (last_turn_completed or {}).get("reason"),
        "tool_in_flight": bool(pending_tools),
    }

    usage_pressure = None
    if last_usage_changed:
        context = last_usage_changed.get("context") or {}
        rate_limits = last_usage_changed.get("rateLimits") or []
        five_hour = next(
            (r.get("percentUsed") for r in rate_limits if r.get("kind") == "five_hour"),
            None,
        )
        cost = last_usage_changed.get("cost") or {}
        usage_pressure = {
            "context_percent": context.get("percent"),
            "five_hour_percent": five_hour,
            "cost_usd": cost.get("usd"),
        }

    return {
        "task": task or last_prompt_preview,
        "session_cwd": session_cwd,
        "turn_boundary": turn_boundary,
        "modified_files": {
            "paths": modified_capped,
            "count": len(modified_unique),
            "cut": modified_cut,
        },
        "observed_files": {
            "paths": observed_capped,
            "count": len(observed_unique),
            "cut": observed_cut,
        },
        "line_ranges": line_ranges,
        "modified_file_hashes": modified_hashes,
        "current_model": last_model_main,
        "subagents": {
            "completed": subagents_completed,
            "in_progress_count": len(subagents_started),
        },
        "recent_actions": {"actions": recent_actions, "cut": actions_cut},
        "decision_anchors": decision_anchors,
        # Explicit placeholder, never fabricated from --task: the next
        # agent (or a model pass) fills this in from event_evidence.json.
        "remaining_work": "not yet determined -- fill in before handoff",
        "usage_pressure": usage_pressure,
        "handoff_reason": reason or "turn boundary",
    }


def _decision_questions(decision_anchors: list[dict]) -> list[str]:
    questions = []
    for d in decision_anchors:
        if d["kind"] == "denied":
            questions.append(
                f"Tool denied: {d.get('tool')} on {d.get('target') or 'unknown target'} "
                f"-- {d.get('text')}"
            )
        else:
            questions.append(f"Prompt mentions a decision: {d.get('text')}")
    return questions


def build_evidence_index(evidence: dict, repo_root: str | None) -> list[dict]:
    """Machine-written evidence anchors for modified files: path + current
    sha256, built directly (never through anchors.parse_anchor -- there is
    no free-form string to parse, the path and hash are already known)."""
    index: list[dict] = []
    for h in evidence["modified_file_hashes"]:
        resolved_path = h["path"]
        if repo_root:
            rel = repo_relative(Path(h["path"]).resolve(), repo_root)
            if rel:
                resolved_path = rel
        index.append(
            {
                "path": h["path"],
                "role": "modified",
                "used_for": ["session finding support"],
                "confidence": "high" if h["sha256"] else "low",
                "review_status": "referenced",
                "anchor_kind": "file",
                "resolved_path": resolved_path,
                "line_start": None,
                "line_end": None,
                "content_hash": h["sha256"][:16] if h["sha256"] else None,
                "verified_at_save": h["sha256"] is not None,
            }
        )
    return index


def build_bundle_dir(
    bundle_dir: Path,
    evidence: dict,
    title: str,
    jsonl_path: Path,
    repo_root: str | None,
) -> None:
    evidence_index = build_evidence_index(evidence, repo_root)
    open_questions = build_open_questions(
        _decision_questions(evidence["decision_anchors"])
    )

    summary = {
        "title": title,
        "date": date.today().isoformat(),
        "generated_by": {
            "tool": "context-handoff-bundle",
            "model": evidence["current_model"] or "unknown",
        },
        "purpose": evidence["task"]
        or f"Handoff generated from runtime events ({jsonl_path.name})",
        "scope": {
            "repos": [],
            "folders": [evidence["session_cwd"]] if evidence["session_cwd"] else [],
            "inputs": [str(jsonl_path)],
            "excluded": [],
            "artifacts_created": list(REQUIRED_FILES) + ["event_evidence.json"],
        },
        "executive_summary": (
            "Machine-built handoff from runtime events, no model call. "
            f"Handoff reason: {evidence['handoff_reason']}. "
            f"{evidence['modified_files']['count']} file(s) modified, "
            f"{evidence['observed_files']['count']} file(s) observed. "
            "Findings and recommendations are intentionally empty -- the "
            "next session fills those in from event_evidence.json."
        ),
        "findings": [],
        "recommendations": [],
        "resume_instructions": {
            "read_first": [
                "CONTEXT_HANDOFF.md",
                "event_evidence.json",
                "evidence_index.json",
            ],
            "assumptions_to_continue_from": [],
            "must_reverify": [evidence["remaining_work"]],
        },
    }

    parsed_for_markdown = {
        "scope": evidence["task"] or "",
        "projects": [],
        "findings": [],
        "opportunities": [],
        "open_questions": _decision_questions(evidence["decision_anchors"]),
        "evidence_anchors": [h["path"] for h in evidence["modified_file_hashes"]],
    }

    write_json(bundle_dir / "summary.json", summary)
    write_json(bundle_dir / "entities.json", [])
    write_json(bundle_dir / "relations.json", [])
    write_json(bundle_dir / "evidence_index.json", evidence_index)
    write_json(bundle_dir / "open_questions.json", open_questions)
    write_json(bundle_dir / "event_evidence.json", evidence)

    markdown = render_markdown(title, parsed_for_markdown)
    markdown += (
        "\n## 11. Runtime Event Evidence\n"
        f"- Source events: {jsonl_path}\n"
        f"- Turn boundary: {evidence['turn_boundary']}\n"
        f"- Modified files: {evidence['modified_files']['count']} "
        f"(showing {len(evidence['modified_files']['paths'])}, cut {evidence['modified_files']['cut']})\n"
        f"- Observed files: {evidence['observed_files']['count']} "
        f"(showing {len(evidence['observed_files']['paths'])}, cut {evidence['observed_files']['cut']})\n"
        f"- Recent actions shown: {len(evidence['recent_actions']['actions'])} "
        f"(cut {evidence['recent_actions']['cut']})\n"
        f"- Subagents: {len(evidence['subagents']['completed'])} completed, "
        f"{evidence['subagents']['in_progress_count']} in progress\n"
        f"- Usage pressure: {evidence['usage_pressure']}\n"
        "- Full structured evidence: event_evidence.json\n"
    )
    (bundle_dir / "CONTEXT_HANDOFF.md").write_text(markdown, encoding="utf-8")

    (bundle_dir / "resume_prompt.txt").write_text(
        f"# Resume: {title}\n\n"
        "Read CONTEXT_HANDOFF.md and event_evidence.json first.\n"
        f"Handoff reason: {evidence['handoff_reason']}.\n"
        f"Turn boundary: {evidence['turn_boundary']}.\n"
        "This bundle was built from runtime events, no model call -- "
        "findings, recommendations, and remaining-work analysis still need "
        "a model pass before this is a complete handoff.\n",
        encoding="utf-8",
    )


def build_and_save(
    events_path: Path,
    session: str | None = None,
    task: str | None = None,
    reason: str | None = None,
    out_dir: str | None = None,
) -> dict:
    events = list(_iter_events(events_path))
    evidence = extract_event_evidence(events, task=task, reason=reason)

    title = evidence["task"] or (
        f"Session {session}" if session else "Untitled Handoff"
    )
    slug = slugify(title)

    cwd = Path(evidence["session_cwd"]) if evidence["session_cwd"] else Path.cwd()
    git_info = _git_info(cwd)
    repo_root = git_info.get("repo_root") or str(cwd)

    store = BundleStore(Path(out_dir)) if out_dir else resolve_store("auto", cwd)

    tmp = Path(tempfile.mkdtemp(prefix="chb-events-"))
    bundle_dir = tmp / f"{date.today().isoformat()}-{slug}"
    bundle_dir.mkdir(parents=True)

    try:
        build_bundle_dir(bundle_dir, evidence, title, events_path, repo_root)

        reread = estimate_reread_tokens(
            Path(repo_root), evidence["modified_files"]["paths"]
        )
        metadata = build_bundle_metadata(
            mode="from-events",
            source_inputs=[str(events_path)],
            notes=f"Built from runtime events for session {session or 'unknown'}",
        )
        metadata["token_estimates"] = {
            "bundle_tokens": bundle_tokens(bundle_dir),
            "source_reread_tokens": reread["total"],
            "source_files_counted": reread["files_counted"],
            "heuristic": "chars/4",
        }
        write_json(bundle_dir / "bundle_metadata.json", metadata)

        quality = score_bundle(bundle_dir)

        entry = save_bundle(
            bundle_dir=bundle_dir,
            store=store,
            title=title,
            slug=slug,
            tags=["from-events"],
            repo_root=repo_root,
            quality_score=quality,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return {
        "saved": True,
        "bundle_id": entry["id"],
        "title": title,
        "slug": slug,
        "path": entry["path"],
        "storage_mode": entry["storage_mode"],
        "quality": quality["overall"],
        "score": quality["score"],
        "warnings": quality["warnings"],
        "modified_files": evidence["modified_files"],
        "observed_files": evidence["observed_files"],
        "recent_actions_cut": evidence["recent_actions"]["cut"],
        "token_estimates": metadata["token_estimates"],
    }


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to cp1252, which crashes on bundle content
    # containing Unicode (arrows, multiplication signs, etc.).
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="context_handoff_bundle.from_events",
        description=(
            "Build a context handoff bundle directly from runtime JSONL "
            "events, no model call."
        ),
    )
    parser.add_argument(
        "--events",
        required=True,
        help="path to the session's runtime events JSONL file",
    )
    parser.add_argument(
        "--session", help="session id, used for labeling when --task is absent"
    )
    parser.add_argument(
        "--task", help="task description; defaults to the last PromptSubmitted preview"
    )
    parser.add_argument("--reason", help="handoff reason; defaults to 'turn boundary'")
    parser.add_argument(
        "--out-dir",
        help="bundle store directory; defaults to the normal save location "
        "(auto-resolved global/repo-local store)",
    )
    args = parser.parse_args(argv)

    events_path = Path(args.events).expanduser().resolve()
    if not events_path.is_file():
        print(json.dumps({"error": f"events file not found: {events_path}"}))
        return 1

    result = build_and_save(
        events_path,
        session=args.session,
        task=args.task,
        reason=args.reason,
        out_dir=args.out_dir,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
