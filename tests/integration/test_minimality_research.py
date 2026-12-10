"""The checkout-only research entry point remains reproducible and provider-free."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_minimality_main_verifies_without_network_or_process_dispatch() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys

def forbid_dispatch(event, args):
    if event in {
        "socket.__new__", "subprocess.Popen", "os.system",
        "os.posix_spawn", "os.fork", "os.exec",
    }:
        raise AssertionError("research attempted network or process dispatch")

sys.addaudithook(forbid_dispatch)
sys.argv = ["minimality-study", "--verify"]
from research.minimality import study
study.main()
""",
        ],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Minimality design checks verified.\n"
