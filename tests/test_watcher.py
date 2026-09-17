from __future__ import annotations

import json
import os
import time
from context_handoff_bundle.checkpoint import load_checkpoint
from context_handoff_bundle.watcher import load_seen, save_seen, scan


def _transcript(path, cwd, age_seconds=0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"type": "user", "cwd": str(cwd), "message": {"content": "work"}})
        + "\n",
        encoding="utf-8",
    )
    if age_seconds:
        old = time.time() - age_seconds
        os.utime(path, (old, old))
    return path


def test_scan_skips_transcripts_older_than_the_window(tmp_path, monkeypatch):
    """A cold start must not checkpoint every transcript ever written.

    Without a window the first scan hits thousands of dead sessions at roughly
    0.1s each (six git subprocesses per file), which is minutes of work before
    the watcher notices the session that is actually live."""
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    projects = tmp_path / "projects"
    _transcript(projects / "live.jsonl", tmp_path)
    _transcript(projects / "ancient.jsonl", tmp_path, age_seconds=30 * 86400)

    assert scan(projects, {}, max_age_seconds=86400) == 1
    assert load_checkpoint("live") is not None
    assert load_checkpoint("ancient") is None


def test_scan_without_window_still_sees_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    projects = tmp_path / "projects"
    _transcript(projects / "live.jsonl", tmp_path)
    _transcript(projects / "ancient.jsonl", tmp_path, age_seconds=30 * 86400)

    assert scan(projects, {}, max_age_seconds=None) == 2


def test_seen_state_survives_a_restart(tmp_path, monkeypatch):
    """Re-scanning unchanged files after a restart repeats the whole cold start."""
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    projects = tmp_path / "projects"
    _transcript(projects / "live.jsonl", tmp_path)

    seen = load_seen()
    assert scan(projects, seen) == 1
    save_seen(seen)

    # A fresh process loads the same state and finds nothing new to do.
    assert scan(projects, load_seen()) == 0


def test_seen_state_still_detects_a_changed_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    projects = tmp_path / "projects"
    transcript = _transcript(projects / "live.jsonl", tmp_path)

    seen = load_seen()
    scan(projects, seen)
    save_seen(seen)

    time.sleep(0.01)
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"type": "assistant", "message": {"content": "more"}}) + "\n"
        )

    assert scan(projects, load_seen()) == 1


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


def test_cwd_survives_a_partial_final_line(tmp_path, monkeypatch):
    """A live session is mid-append, so the newest line is often truncated.

    `_cwd_for` walks newest-first and used to abort the whole scan on the first
    undecodable record, returning None. A None cwd makes the checkpoint fall
    back to the watcher daemon's own directory, so the recorded git branch,
    HEAD and diff describe the wrong repository.
    """
    from context_handoff_bundle.watcher import _cwd_for

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "cwd": "C:/real/session/dir"}) + "\n"
        + '{"type": "assistant", "cw',  # truncated mid-write
        encoding="utf-8",
    )

    assert _cwd_for(transcript) == "C:/real/session/dir"


def test_cwd_ignores_non_object_records(tmp_path):
    """A bare JSON scalar parses fine but has no .get; it must not raise."""
    from context_handoff_bundle.watcher import _cwd_for

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"cwd": "C:/real/dir"}) + "\n" + '"just a string"\n' + "42\n",
        encoding="utf-8",
    )

    assert _cwd_for(transcript) == "C:/real/dir"
