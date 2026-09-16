"""from_events: a bundle from runtime events, no model call, nothing invented."""

from __future__ import annotations

import json
from pathlib import Path

from context_handoff_bundle import from_events


def _ev(seq, kind, data, agent_id=None):
    row = {
        "seq": seq,
        "t": 1789590000000 + seq,
        "kind": kind,
        "source": "test",
        "data": data,
    }
    if agent_id:
        row["agentId"] = agent_id
    return row


def _events(tmp_path: Path):
    target = tmp_path / "a.txt"
    target.write_text("alpha\n", encoding="utf8")
    p = str(target).replace("\\", "/")
    return [
        _ev(1, "SessionStarted", {"cwd": str(tmp_path), "model": "claude-sonnet-5"}),
        _ev(
            2,
            "PromptSubmitted",
            {"origin": "composer", "chars": 20, "preview": "x", "turnId": "t1"},
        ),
        _ev(3, "TurnStarted", {"turnId": "t1"}),
        _ev(
            4,
            "ModelStep",
            {
                "model": "claude-sonnet-5",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        ),
        _ev(
            5,
            "ToolRequested",
            {"tool": "Read", "tool_use_id": "u1", "args": {"file_path": p}},
        ),
        _ev(6, "FileObserved", {"tool": "Read", "path": p, "tool_use_id": "u1"}),
        _ev(
            7,
            "ToolCompleted",
            {
                "tool": "Read",
                "tool_use_id": "u1",
                "ms": 5,
                "denied": None,
                "isError": False,
                "textChars": 6,
                "preview": "x",
            },
        ),
        _ev(
            8,
            "ToolRequested",
            {
                "tool": "Edit",
                "tool_use_id": "u2",
                "args": {"file_path": p, "old_string": "alpha", "new_string": "beta"},
            },
        ),
        _ev(9, "FileModified", {"tool": "Edit", "path": p, "tool_use_id": "u2"}),
        _ev(
            10,
            "ToolCompleted",
            {
                "tool": "Edit",
                "tool_use_id": "u2",
                "ms": 7,
                "denied": None,
                "isError": False,
                "textChars": 0,
                "preview": "",
            },
        ),
        # a clipped args payload (the adapter clips long args to a string) must not crash
        _ev(
            11,
            "ToolRequested",
            {"tool": "Bash", "tool_use_id": "u3", "args": "cd C:/x && npm test …"},
        ),
        _ev(
            12,
            "ToolCompleted",
            {
                "tool": "Bash",
                "tool_use_id": "u3",
                "ms": 900,
                "denied": "blocked by a guard",
                "isError": True,
                "textChars": 0,
                "preview": "",
            },
        ),
        _ev(
            13,
            "SubagentStarted",
            {
                "childAgentId": "c1",
                "type": "haiku-scout",
                "model": "claude-haiku-4-5",
                "requestedModel": "opus",
                "parentModel": "claude-sonnet-5",
            },
        ),
        _ev(
            14,
            "SubagentCompleted",
            {
                "type": "haiku-scout",
                "model": "claude-haiku-4-5",
                "reason": "answer",
                "durationMs": 900,
                "usage": {"input_tokens": 1},
            },
            agent_id="c1",
        ),
        _ev(
            15,
            "TurnCompleted",
            {
                "turnId": "t1",
                "reason": "answer",
                "durationMs": 5000,
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        ),
        _ev(
            16,
            "UsageChanged",
            {
                "context": {"tokens": 64114, "window": 1000000, "percent": 6},
                "rateLimits": [{"kind": "five_hour", "percentUsed": 77}],
                "cost": {"usd": 0.21},
            },
        ),
    ]


def test_extract_is_structured_and_never_invents(tmp_path):
    ev = from_events.extract_event_evidence(
        _events(tmp_path), task="probe", reason="test"
    )
    text = json.dumps(ev)
    p = str(tmp_path / "a.txt").replace("\\", "/")
    assert p in text, "the modified/observed file is anchored by path"
    assert "claude-sonnet-5" in text, "current model comes from the main-loop ModelStep"
    assert "haiku-scout" in text, "subagents are listed"
    assert "blocked by a guard" in text or "denied" in text, (
        "a denied call is recorded as an action or decision anchor"
    )
    assert "percent" in text or "6" in text, "usage pressure comes from UsageChanged"
    # nothing invented: a Read without offset/limit yields no line range
    for rng in ev.get("line_ranges", []) or []:
        assert rng.get("start") is None or "offset" in json.dumps(rng), (
            "no line range without an offset in the args"
        )


def test_clipped_args_do_not_crash(tmp_path):
    events = _events(tmp_path)
    assert from_events._tool_target("cd C:/x && npm test …") is None
    from_events.extract_event_evidence(events, task="probe", reason="test")


def test_main_writes_a_bundle_the_store_lists(tmp_path):
    events_path = tmp_path / "events.jsonl"
    events_path.write_text(
        "\n".join(json.dumps(e) for e in _events(tmp_path)) + "\n", encoding="utf8"
    )
    out = tmp_path / "store"
    code = from_events.main(
        [
            "--events",
            str(events_path),
            "--task",
            "probe task",
            "--reason",
            "test",
            "--out-dir",
            str(out),
        ]
    )
    assert code == 0
    dirs = [d for d in out.iterdir() if d.is_dir()]
    assert len(dirs) == 1, "exactly one bundle written"
    md = (dirs[0] / "CONTEXT_HANDOFF.md").read_text(encoding="utf8")
    assert "probe task" in md
    assert "Runtime Event Evidence" in md
    assert (dirs[0] / "event_evidence.json").exists()
    assert (out / "index.json").exists(), "the store index lists the bundle"
    raw = (dirs[0] / "event_evidence.json").read_text(encoding="utf8")
    assert '"seq"' not in raw or raw.count('"seq"') < 5, (
        "the bundle is evidence, not an event dump"
    )
