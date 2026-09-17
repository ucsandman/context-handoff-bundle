from __future__ import annotations

import json
from context_handoff_bundle.checkpoint import load_checkpoint
from context_handoff_bundle.watcher import scan


def test_watcher_refreshes_new_transcript(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    transcript = tmp_path / "projects" / "example" / "watch-me.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": str(tmp_path),
                "message": {"content": "continue work"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert scan(tmp_path / "projects", {}) == 1
    assert load_checkpoint("watch-me")["cwd"] == str(tmp_path)
