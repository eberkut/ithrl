"""Missing dependencies may skip local tests but must fail the full Linux CI suite."""

from __future__ import annotations

import sys
from importlib import import_module
from pathlib import Path

import pytest

import prerequisites


def _require_numerical_dependencies() -> None:
    if prerequisites.linux_ci():
        # Numerical modules can skip at collection, before their fixtures run.
        import_module("scipy")


def test_numerical_dependencies_are_installed_in_ci() -> None:
    _require_numerical_dependencies()


@pytest.fixture(params=[None, "CI", "GITHUB_ACTIONS"])
def linux_host(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    if request.param:
        monkeypatch.setenv(request.param, "true")
    return bool(request.param)


def test_missing_scipy_cannot_silently_exclude_numerical_tests_in_ci(
    linux_host: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "scipy", None)
    with pytest.raises(pytest.skip.Exception):
        pytest.importorskip("scipy")
    if linux_host:
        with pytest.raises(ModuleNotFoundError, match="scipy"):
            _require_numerical_dependencies()
    else:
        _require_numerical_dependencies()


@pytest.mark.parametrize("missing", ["git", "bwrap", "python3.12", "host storage"])
def test_missing_host_prerequisite(
    linux_host: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setattr(prerequisites, "_SYSTEM_BIN", tmp_path)
    for name in ("git", "bwrap", "python3.12"):
        if name != missing:
            tool = tmp_path / name
            tool.touch(mode=0o700)

    expected = pytest.fail.Exception if linux_host else pytest.skip.Exception
    if missing == "host storage":
        with pytest.raises(expected, match="writable /var/tmp"):
            prerequisites.require_host_storage(tmp_path / "missing")
    else:
        with pytest.raises(expected, match="Python" if missing == "python3.12" else missing):
            prerequisites.grading_python()
        if missing == "python3.12":
            with pytest.raises(expected, match="versioned system Python"):
                prerequisites.benchmark_python()


def test_benchmark_prefers_pin_then_resolves_system_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prerequisites, "_SYSTEM_BIN", tmp_path)
    fallback = tmp_path / "python3.14"
    fallback.touch(mode=0o700)
    (tmp_path / "python3").symlink_to(fallback)
    assert prerequisites.benchmark_python() == fallback
    pinned = tmp_path / "python3.12"
    pinned.touch(mode=0o700)
    assert prerequisites.benchmark_python() == pinned
