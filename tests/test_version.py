import re
import subprocess
import sys
from pathlib import Path

from context_handoff_bundle import __version__

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def _declared_version() -> str:
    """Read the version without tomllib, which is 3.11+ while this package
    supports 3.10. A regex beats adding a tomli dependency for one line."""
    text = PYPROJECT.read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "no version line in pyproject.toml"
    return match.group(1)


def test_version_matches_pyproject():
    """Catch the drift the --version test cannot: it compares __version__ to
    itself, so a stale hardcoded number passed while shipping the wrong one."""
    assert __version__ == _declared_version()


def test_version_flag_prints_package_version():
    out = subprocess.run(
        [sys.executable, "-m", "context_handoff_bundle", "--version"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0
    assert out.stdout.strip() == f"context-handoff-bundle {__version__}"
