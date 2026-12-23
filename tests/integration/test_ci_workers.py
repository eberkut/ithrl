"""Exercise the actual pytest controller and workers against disposable suites."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from coverage import CoverageData

from native_support.pytest_child import run_pytest

_SMOKE = """
from pathlib import Path

import pytest

@pytest.mark.native_smoke("codex-final")
def test_live():
    Path("dispatched").touch()
    pytest.fail("unexpected native dispatch")
"""


@pytest.mark.parametrize("mode", ["preflight", "run"])
@pytest.mark.parametrize(
    ("args", "addopts"),
    [
        (("-n", "2"), ""),
        ((), "-n 2 --dist=each"),
        (("--dist=each", "--tx=2*popen"), ""),
        (("--looponfail",), ""),
        ((), "-f"),
    ],
    ids=["workers", "inherited", "transports", "watch", "inherited-watch"],
)
def test_repeated_or_distributed_smoke_refused_before_validation(
    tmp_path: Path, mode: str, args: tuple[str, ...], addopts: str
) -> None:
    (tmp_path / "test_smoke.py").write_text(_SMOKE, encoding="utf-8")
    tripwire = """
def reject_validation(*args, **kwargs):
    Path("validated").touch()
    raise AssertionError("unexpected native option validation")

SmokeOptions.validate = reject_validation
"""
    result = run_pytest(tmp_path, "--native-smoke", mode, *args, addopts=addopts, hooks=tripwire)
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert "native smoke requires serial execution" in result.stdout
    assert not (tmp_path / "validated").exists()
    assert not (tmp_path / "dispatched").exists()


def test_serial_smoke_still_validates_options(tmp_path: Path) -> None:
    result = run_pytest(tmp_path, "--native-smoke", "preflight", "-n", "0")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert "select one explicit native profile" in result.stdout


# Hold gw1 until the controller has accepted gw0's collection. No item has been
# assigned yet, so xdist cannot report a failed item for this worker's death.
_COLLECTION_CRASH = """
import time

def pytest_xdist_node_collection_finished(node, ids):
    Path("collected").touch()

@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    if os.environ.get("PYTEST_XDIST_WORKER") == "gw1":
        deadline = time.monotonic() + 15
        while not Path("collected").exists():
            if time.monotonic() >= deadline:
                pytest.fail("peer collection timed out")
            time.sleep(0.01)
        Path("crashed").touch()
        os._exit(17)
"""
_EXECUTION_CRASH = """
def pytest_runtest_call(item):
    Path("crashed").touch()
    os._exit(17)
"""
_MISSING_ACK = """
def pytest_sessionfinish(session):
    if os.environ.get("PYTEST_XDIST_WORKER") == "gw1":
        assert session.config.workeroutput.pop("cov_worker_node_id") == "gw1"
        Path("removed").touch()
"""

_WORKERS = ("--ci-test-report", "-n", "2", "--max-worker-restart=0")


@pytest.mark.parametrize("scheduler", ["load", "loadfile"])
@pytest.mark.parametrize("phase", ["collection", "execution"])
def test_worker_death_fails_ci(tmp_path: Path, scheduler: str, phase: str) -> None:
    (tmp_path / "test_case.py").write_text("def test_case(): pass\n", encoding="utf-8")
    hooks = _COLLECTION_CRASH if phase == "collection" else _EXECUTION_CRASH
    result = run_pytest(tmp_path, *_WORKERS, f"--dist={scheduler}", "--no-cov", hooks=hooks)
    assert (tmp_path / "crashed").exists(), result.stdout
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
    if phase == "collection":
        assert "incomplete CI test run" in result.stdout
    else:
        assert "crashed while running" in result.stdout


@pytest.mark.parametrize(
    ("scheduler", "covered", "remove_ack"),
    [("load", False, False), ("loadfile", True, False), ("loadfile", True, True)],
    ids=["package", "ordinary", "missing-ack"],
)
def test_worker_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheduler: str, covered: bool, remove_ack: bool
) -> None:
    # A covered child must not erase or combine files from the parent's run.
    parent = tmp_path / ".coverage"
    monkeypatch.setenv("COVERAGE_FILE", str(parent))
    monkeypatch.setenv("PYTEST_ADDOPTS", "--invalid-parent-option")
    originals = {}
    for path in (parent, tmp_path / ".coverage.worker"):
        data = CoverageData(basename=str(path))
        data.add_lines({"outer.py": {1}})
        data.write()
        originals[path] = path.read_bytes()

    root = tmp_path / "child"
    root.mkdir()
    (root / "synthetic.py").write_text("answer = 42\n", encoding="utf-8")
    (root / "test_case.py").write_text(
        "def test_case():\n    import synthetic\n    assert synthetic.answer == 42\n",
        encoding="utf-8",
    )
    (root / "test_smoke.py").write_text(_SMOKE, encoding="utf-8")
    options = (
        ("--cov=synthetic", "--cov-report=json", "--cov-fail-under=100")
        if covered
        else ("--no-cov",)
    )
    result = run_pytest(
        root, *_WORKERS, f"--dist={scheduler}", *options, hooks=_MISSING_ACK if remove_ack else ""
    )
    assert result.returncode == (pytest.ExitCode.TESTS_FAILED if remove_ack else 0), result.stdout
    assert "1 passed, 1 skipped" in result.stdout
    assert not (root / "dispatched").exists()
    assert {path: path.read_bytes() for path in originals} == originals
    if covered:
        report = json.loads((root / "coverage.json").read_text(encoding="utf-8"))
        assert set(report["files"]) == {"synthetic.py"}
        assert report["totals"]["percent_covered"] == 100
    if remove_ack:
        assert (root / "removed").exists()
        assert "incomplete CI test run" in result.stdout
