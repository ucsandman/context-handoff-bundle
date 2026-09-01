"""Smoke tests for the save/load/list/show workflow."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_NOTES = REPO_ROOT / "examples" / "sample-notes.md"


def run_cli(*args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "context_handoff_bundle.cli", *args],
        capture_output=True,
        text=True,
        cwd=cwd or str(REPO_ROOT),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")},
    )


@pytest.fixture(autouse=True)
def tmp_store(tmp_path, monkeypatch):
    """Redirect the global store to a temp dir so tests never pollute
    the real ~/.context-handoff-bundles store."""
    store_dir = tmp_path / "test-store"
    store_dir.mkdir()
    monkeypatch.setenv("CONTEXT_HANDOFF_HOME", str(store_dir))
    return store_dir


class TestSaveCommand:
    def test_save_minimal(self, tmp_store):
        """Save with just a title produces a valid bundle in the temp store."""
        result = run_cli("save", "--title", "Test Bundle", "--global")
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert data["saved"] is True
        assert data["bundle_id"]
        assert data["quality"] in ("strong", "acceptable", "weak")
        assert data["token_estimates"]["bundle_tokens"] > 0
        assert data["token_estimates"]["heuristic"] == "chars/4"
        # Saved into the isolated store, not the real ~/.context-handoff-bundles
        assert Path(data["path"]).parent == tmp_store
        # Clean up
        bundle_path = Path(data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)

    def test_save_with_notes(self):
        """Save from notes file produces richer bundle."""
        if not SAMPLE_NOTES.exists():
            pytest.skip("sample-notes.md not found")
        result = run_cli(
            "save", "--title", "Notes Test", "--notes", str(SAMPLE_NOTES), "--global"
        )
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert data["saved"] is True
        bundle_path = Path(data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)

    def test_findings_get_only_the_anchors_they_cite(self, tmp_path):
        """Per-finding evidence: a finding carries the anchors its text
        mentions, not the first two anchors in the bundle."""
        notes = tmp_path / "notes.md"
        notes.write_text(
            """## Findings
- Auth is validated in src/auth.py
- Billing lives in src/billing.py and is tested
- Nothing cited here
## Evidence anchors
- src/auth.py:10-20 -- validate()
- src/billing.py
""",
            encoding="utf-8",
        )
        result = run_cli("save", "--title", "Linked", "--notes", str(notes), "--global")
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        findings = json.loads((Path(data["path"]) / "summary.json").read_text())[
            "findings"
        ]
        assert [f["evidence"] for f in findings] == [
            ["src/auth.py:10-20 -- validate()"],
            ["src/billing.py"],
            [],
        ]
        assert data["unanchored_findings"] == ["F3"]
        shutil.rmtree(data["path"], ignore_errors=True)

    def test_save_with_tags(self):
        """Tags are preserved in saved bundle."""
        result = run_cli(
            "save", "--title", "Tagged", "--tag", "test", "--tag", "smoke", "--global"
        )
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert data["saved"] is True
        bundle_path = Path(data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)


class TestListCommand:
    def test_list_returns_output(self):
        """List command runs without error."""
        result = run_cli("list", "--global-only")
        assert result.returncode == 0


class TestShowCommand:
    def test_show_latest(self):
        """Show latest bundle works."""
        # Save one first
        save_result = run_cli("save", "--title", "Show Test", "--global")
        if save_result.returncode != 0:
            pytest.skip("Save failed")
        save_data = json.loads(save_result.stdout)

        result = run_cli("show", "latest", "--json")
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert "entry" in data
        assert "quality" in data

        # Clean up
        bundle_path = Path(save_data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)


class TestLoadCommand:
    def test_load_latest(self):
        """Load latest produces resume text."""
        # Save one first
        save_result = run_cli("save", "--title", "Load Test", "--global")
        if save_result.returncode != 0:
            pytest.skip("Save failed")
        save_data = json.loads(save_result.stdout)

        result = run_cli("load", "latest")
        assert result.returncode == 0, result.stderr
        assert "# Resume:" in result.stdout
        assert "[tokens] resume:" in result.stdout

        # Clean up
        bundle_path = Path(save_data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)

    def test_load_by_id(self):
        """Load by exact bundle ID resolves correctly."""
        save_result = run_cli(
            "save", "--title", "ID Test", "--slug", "id-test", "--global"
        )
        if save_result.returncode != 0:
            pytest.skip("Save failed")
        save_data = json.loads(save_result.stdout)
        bundle_id = save_data["bundle_id"]

        result = run_cli("load", bundle_id)
        assert result.returncode == 0, result.stderr
        assert "ID Test" in result.stdout

        # Clean up
        bundle_path = Path(save_data["path"])
        if bundle_path.exists():
            shutil.rmtree(bundle_path)

    def test_load_nonexistent(self):
        """Load with bogus query fails gracefully."""
        result = run_cli("load", "definitely-does-not-exist-xyz123")
        assert result.returncode == 1
        assert "error" in result.stdout.lower() or "no bundle" in result.stdout.lower()


class TestScoreCommand:
    def test_score_example_bundle(self):
        """Score an existing example bundle."""
        example = REPO_ROOT / "examples" / "2026-04-06-public-prototype"
        if not example.exists():
            pytest.skip("Example bundle not found")
        result = run_cli("score", str(example))
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)
        assert "overall" in data
        assert "score" in data
        assert "dimensions" in data


class TestValidateCommand:
    def test_validate_example(self):
        """Validate an existing example bundle."""
        example = REPO_ROOT / "examples" / "2026-04-06-public-prototype"
        if not example.exists():
            pytest.skip("Example bundle not found")
        result = run_cli("validate", str(example))
        assert result.returncode == 0, result.stderr


class TestEndToEnd:
    def test_save_list_show_load_cycle(self):
        """Full save -> list -> show -> load cycle."""
        # Save
        save_result = run_cli(
            "save", "--title", "E2E Test", "--slug", "e2e-test", "--global"
        )
        assert save_result.returncode == 0, save_result.stderr
        save_data = json.loads(save_result.stdout)
        bundle_id = save_data["bundle_id"]

        try:
            # List
            list_result = run_cli("list", "--global-only")
            assert list_result.returncode == 0
            assert (
                "e2e-test" in list_result.stdout.lower()
                or "E2E Test" in list_result.stdout
            )

            # Show
            show_result = run_cli("show", bundle_id, "--json")
            assert show_result.returncode == 0, show_result.stderr
            show_data = json.loads(show_result.stdout)
            assert show_data["entry"]["id"] == bundle_id

            # Load
            load_result = run_cli("load", bundle_id)
            assert load_result.returncode == 0, load_result.stderr
            assert "E2E Test" in load_result.stdout
        finally:
            # Clean up
            bundle_path = Path(save_data["path"])
            if bundle_path.exists():
                shutil.rmtree(bundle_path)
