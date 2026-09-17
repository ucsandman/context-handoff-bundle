__all__ = ["__version__"]

# Read from installed metadata so pyproject.toml stays the only place a release
# bumps. Hardcoding it here shipped 0.5.0 reporting --version 0.4.0.
from importlib.metadata import PackageNotFoundError, version as _version

try:
    __version__ = _version("context-handoff-bundle")
except PackageNotFoundError:  # running from a source tree with no install
    __version__ = "0.0.0.dev0"
