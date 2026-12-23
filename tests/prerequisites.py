"""Host prerequisites for the ordinary Linux CI suite."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Never

import pytest

_SYSTEM_BIN = Path("/usr/bin")


def linux_ci() -> bool:
    return sys.platform == "linux" and bool(
        os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")
    )


def unavailable(reason: str) -> Never:
    if linux_ci():
        pytest.fail(reason)
    pytest.skip(reason)


def require_host_storage(parent: Path) -> None:
    try:
        with TemporaryDirectory(prefix="ithrl-test-", dir=parent):
            pass
    except OSError as error:
        unavailable(
            "real Bubblewrap host-view test requires writable /var/tmp: "
            f"{error.strerror or type(error).__name__}"
        )


def grading_python() -> Path:
    for tool in ("git", "bwrap"):
        if not os.access(_SYSTEM_BIN / tool, os.X_OK):
            unavailable(f"executable system {tool} required")
    for minor in (14, 13, 12):
        python = _SYSTEM_BIN / f"python3.{minor}"
        if python.is_file() and os.access(python, os.X_OK):
            return python
    unavailable("system Python 3.12-3.14 required")


def benchmark_python() -> Path:
    """Prefer the research pin, then use a supported, versioned system interpreter."""
    python = _SYSTEM_BIN / "python3.12"
    if not python.is_file():
        python = (_SYSTEM_BIN / "python3").resolve()
    if (
        python not in {_SYSTEM_BIN / f"python3.{minor}" for minor in (12, 13, 14)}
        or not python.is_file()
        or not os.access(python, os.X_OK)
    ):
        unavailable("supported versioned system Python required")
    return python
