import subprocess
import sys
import tomllib
from pathlib import Path

from context_handoff_bundle import __version__

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_version_matches_pyproject():
    """Catch the drift the --version test cannot: it compares __version__ to
    itself, so a stale hardcoded number passed while shipping the wrong one."""
    declared = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"][
        "version"
    ]
    assert __version__ == declared


def test_version_flag_prints_package_version():
    out = subprocess.run(
        [sys.executable, "-m", "context_handoff_bundle", "--version"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0
    assert out.stdout.strip() == f"context-handoff-bundle {__version__}"
