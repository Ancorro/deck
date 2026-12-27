import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUN_SH = REPO / "tests" / "run.sh"


def _git_bash() -> str | None:
    if sys.platform == "win32":
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files (x86)"):
            cand = Path(root) / "Git" / "bin" / "bash.exe"
            if cand.exists():
                return str(cand)
    return shutil.which("bash")


def test_run_sh_syntax_and_windows_cygpath():
    text = RUN_SH.read_text(encoding="utf-8")
    assert "cygpath -m" in text
    assert "live=$(mktemp_dir)" in text
    assert "tmp=$(mktemp_dir)" in text
    bash = _git_bash()
    if bash:
        r = subprocess.run([bash, "-n", str(RUN_SH)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Git Bash path conversion test")
def test_run_sh_handles_msys_no_pathconv(tmp_path):
    bash = _git_bash()
    if not bash:
        pytest.skip("Git Bash not found")
    probe = tmp_path / "test_probe_pathconv.py"
    probe.write_text(
        "import os\n"
        "def test_paths(tmp_path):\n"
        "    assert tmp_path.is_dir()\n"
        "    for key in ('DECK_DATA', 'TMUX_TMPDIR', 'HOME', 'LOCALAPPDATA'):\n"
        "        val = os.environ[key]\n"
        "        assert not val.startswith('/tmp/'), f'{key}={val}'\n"
        "        assert ':' in val[:3], f'{key}={val}'\n"
        "    assert os.path.isdir(os.environ['TMUX_TMPDIR'])\n"
        "    (tmp_path / 'ok.txt').write_text('ok', encoding='utf-8')\n",
        encoding="utf-8",
    )
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run(
        [bash, str(RUN_SH), str(probe)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    assert re.search(r"1 passed", r.stdout), r.stdout


def test_run_sh_live_group_collects_and_cleans_up():
    bash = _git_bash()
    if not bash:
        pytest.skip("bash not found")
    outer = {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"}
    env = {k: v for k, v in os.environ.items() if k.upper() not in outer}
    env["DECK_LIVE_AGENTS"] = "none"
    r = subprocess.run(
        [bash, str(RUN_SH), "live", "--collect-only"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    out = f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    assert r.returncode == 0, out
    assert "live_agents.py::" in r.stdout, out
    assert "bridge cleanup failed" not in r.stderr, out
