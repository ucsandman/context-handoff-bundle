from __future__ import annotations

import json
import os
from pathlib import Path

import context_handoff_bundle.checkpoint as checkpoint_module
from context_handoff_bundle.checkpoint import checkpoint, load_checkpoint, rescue_text


def test_git_state_is_cached_per_directory(tmp_path, monkeypatch):
    """Transcripts overwhelmingly share a handful of working directories.

    Each checkpoint shells out six times to git at ~0.23s per call, so without
    a cache a scan repeats identical commands once per transcript: measured at
    0.785s per file across a real tree."""
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    calls: list[tuple[str, ...]] = []
    real_run = checkpoint_module._run

    def counting_run(argv, cwd):
        calls.append(tuple(argv))
        return real_run(argv, cwd)

    monkeypatch.setattr(checkpoint_module, "_run", counting_run)

    cache: dict = {}
    for session in ("a", "b", "c"):
        checkpoint_module.checkpoint(
            {"session_id": session, "cwd": str(tmp_path)}, git_cache=cache
        )

    # Six git commands for the first checkpoint, zero for the two that follow.
    assert len(calls) == 6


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


def test_hook_entry_point_runs_without_importing_cli(tmp_path):
    """The hook fires on live sessions, so its import cost is paid per tool call.

    Going through cli.py pulls in anchors and jsonschema for nothing: measured
    at ~339ms versus ~166ms importing checkpoint alone."""
    import subprocess
    import sys

    payload = json.dumps({"session_id": "hookrun", "cwd": str(tmp_path)})
    env = dict(os.environ, CONTEXT_HANDOFF_HOME=str(tmp_path / "store"))
    result = subprocess.run(
        [sys.executable, "-m", "context_handoff_bundle.checkpoint", "--hook-stdin"],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["session_id"] == "hookrun"
    assert "context_handoff_bundle.cli" not in result.stderr

    # Guard the reason this entry point exists.
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, context_handoff_bundle.checkpoint;"
            "print('context_handoff_bundle.cli' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert probe.stdout.strip() == "False"


def test_transcript_tail_reads_recent_records_without_full_file(tmp_path):
    from context_handoff_bundle.checkpoint import transcript_tail

    transcript = tmp_path / "session.jsonl"
    old = json.dumps({"type": "user", "message": {"content": "old"}})
    recent = json.dumps({"type": "assistant", "message": {"content": "recent"}})
    transcript.write_text((old + "\n") * 20_000 + recent + "\n", encoding="utf-8")
    assert transcript_tail(transcript, window_bytes=512)[-1]["text"] == "recent"


def test_concurrent_checkpoints_do_not_raise(tmp_path, monkeypatch):
    """Overlapping hooks checkpoint one session at once.

    A temp name derived only from the target meant every writer opened the same
    `.tmp` file: 31 of 200 calls raised PermissionError on Windows, and the
    hook entry point does not catch it. Windows also fails the replace itself
    when two writers land together, which a retry absorbs.
    """
    import threading

    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))
    errors: list[str] = []

    def hammer() -> None:
        for _ in range(25):
            try:
                checkpoint({"session_id": "shared", "cwd": str(tmp_path)})
            except Exception as exc:  # noqa: BLE001 - the assertion is "none"
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []

    store = tmp_path / "store" / "checkpoints"
    record = json.loads((store / "shared.json").read_text(encoding="utf-8"))
    assert record["session_id"] == "shared"
    assert list(store.glob("*.tmp")) == []


def test_write_atomic_leaves_no_temp_file(tmp_path):
    from context_handoff_bundle.checkpoint import write_atomic

    target = tmp_path / "out.json"
    write_atomic(target, '{"a": 1}')

    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    assert list(tmp_path.glob("*.tmp")) == []


def test_checkpoint_report_never_raises(tmp_path, monkeypatch):
    """The hook runs on every tool call; a recorder must not crash its host.

    An unwritable store used to exit 1 with a traceback on stderr, turning the
    tool meant to survive a failure into another source of them.
    """
    from context_handoff_bundle.checkpoint import checkpoint_report

    store = tmp_path / "store"
    store.mkdir()
    # Occupy the directory name with a file so mkdir must fail.
    (store / "checkpoints").write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(store))

    result, code = checkpoint_report({"session_id": "s", "cwd": str(tmp_path)})

    assert code == 0
    assert result["checkpoint"] is None
    assert "FileExistsError" in result["error"] or "NotADirectoryError" in result["error"]


def test_checkpoint_report_still_writes_when_healthy(tmp_path, monkeypatch):
    """The failure wrapper must not swallow the working path."""
    from context_handoff_bundle.checkpoint import checkpoint_report

    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(tmp_path / "store"))

    result, code = checkpoint_report({"session_id": "healthy", "cwd": str(tmp_path)})

    assert code == 0
    assert result.get("error") is None
    assert Path(result["checkpoint"]).is_file()
