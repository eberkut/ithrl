"""Run synthetic pytest cases with the repository's hooks and independent child state."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_TESTS = Path(__file__).resolve().parents[1]


def run_pytest(
    root: Path,
    *args: str,
    hooks: str = "",
    addopts: str = "",
) -> subprocess.CompletedProcess[str]:
    """Use a fresh private root per invocation. Never inherit parent coverage or options."""
    conftest = (_TESTS / "conftest.py").read_text(encoding="utf-8")
    (root / "conftest.py").write_text(f"{conftest}\n{hooks}", encoding="utf-8")
    (root / "pytest.ini").write_text(
        "[pytest]\nmarkers = native_smoke(profile): synthetic opt-in check\n",
        encoding="utf-8",
    )
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ}
    env.update(
        PYTHONPATH=str(_TESTS),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTEST_ADDOPTS=addopts,
        COVERAGE_FILE=str(root / ".coverage"),
        TMPDIR=str(root),
    )
    return subprocess.run(  # noqa: S603 - fixed interpreter and synthetic pytest cases.
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "xdist.plugin",
            "-p",
            "xdist.looponfail",
            "-p",
            "pytest_cov.plugin",
            "--basetemp=tmp",
            "-q",
            *args,
        ],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    )
