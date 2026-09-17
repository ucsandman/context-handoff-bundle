import subprocess
import sys

from context_handoff_bundle import __version__


def test_version_flag_prints_package_version():
    out = subprocess.run(
        [sys.executable, "-m", "context_handoff_bundle", "--version"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0
    assert out.stdout.strip() == f"context-handoff-bundle {__version__}"
