"""Give every test run its own home folder, before any Deck module reads the real one.

Windows ignores HOME: Python uses USERPROFILE, and tools such as gh keep their logins under APPDATA. Without this a test
that writes a login replaces the real one.
"""
import os
import shutil
import tempfile
from pathlib import Path

import pytest

REAL_HOME = Path.home()
_root = Path(tempfile.mkdtemp(prefix="deck-tests-")).resolve()
_FOLDERS = {"HOME": "", "USERPROFILE": "", "APPDATA": "AppData/Roaming", "LOCALAPPDATA": "AppData/Local"}
# Unset, so each falls back to the home folder, which a test can replace with its own.
_UNSET = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
          "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
           "HF_HOME", "HF_TOKEN")


def _isolate() -> None:
    # Tests that start uv themselves still use the real download cache.
    if "UV_CACHE_DIR" not in os.environ and (local := os.environ.get("LOCALAPPDATA")):
        os.environ["UV_CACHE_DIR"] = str(Path(local) / "uv" / "cache")
    if "UV_PYTHON_INSTALL_DIR" not in os.environ and (roaming := os.environ.get("APPDATA")):
        os.environ["UV_PYTHON_INSTALL_DIR"] = str(Path(roaming) / "uv" / "python")
    for _name, _folder in _FOLDERS.items():
        (_root / _folder).mkdir(parents=True, exist_ok=True)
        os.environ[_name] = str(_root / _folder)
    for _name in _UNSET:
        os.environ.pop(_name, None)
    for _name in [n for n in os.environ if n.startswith("DECK_") and n != "DECK_MSYS"]:
        del os.environ[_name]
    os.environ["DECK_DATA"] = str(_root / "data")
    os.environ["DECK_INVENTORY"] = str(_root / "inventory.toml")


# The live tests talk to the real agents, so they need the real logins.
if not os.environ.get("DECK_LIVE_TMUX"):
    _isolate()


@pytest.fixture(scope="session")
def real_home() -> Path:
    return REAL_HOME


def pytest_unconfigure() -> None:
    shutil.rmtree(_root, ignore_errors=True)
