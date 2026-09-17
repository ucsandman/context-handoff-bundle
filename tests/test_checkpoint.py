from __future__ import annotations

import json
from pathlib import Path

from context_handoff_bundle.checkpoint import checkpoint, load_checkpoint, rescue_text


def test_checkpoint_preserves_observable_state_and_rescues(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {"type": "user", "message": {"content": "Implement recovery."}}
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"text": "I will add the hook."}]},
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )
    result = checkpoint(
        {
            "session_id": "abc",
            "transcript_path": str(transcript),
            "cwd": str(tmp_path),
            "hook_event_name": "PostToolUse",
        }
    )
    assert Path(result["checkpoint"]).is_file()
    saved = load_checkpoint("abc")
    assert saved and saved["recent_messages"][-1]["text"] == "I will add the hook."
    resume = rescue_text(saved, "codex")
    assert "Implement recovery." in resume
    assert "private model reasoning" in resume


def test_checkpoint_does_not_treat_missing_transcript_as_current_directory(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    result = checkpoint({"session_id": "without-transcript", "cwd": str(tmp_path)})
    saved = json.loads(Path(result["checkpoint"]).read_text(encoding="utf-8"))
    assert saved["transcript"] == {"path": None, "exists": False}


def test_transcript_tail_reads_recent_records_without_full_file(tmp_path):
    from context_handoff_bundle.checkpoint import transcript_tail

    transcript = tmp_path / "session.jsonl"
    old = json.dumps({"type": "user", "message": {"content": "old"}})
    recent = json.dumps({"type": "assistant", "message": {"content": "recent"}})
    transcript.write_text((old + "\n") * 20_000 + recent + "\n", encoding="utf-8")
    assert transcript_tail(transcript, window_bytes=512)[-1]["text"] == "recent"
