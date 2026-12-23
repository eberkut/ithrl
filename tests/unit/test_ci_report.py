"""Controller invariants independent of worker timing and scheduling."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock, call

import pytest

from ci_report import CIReport

if TYPE_CHECKING:
    from xdist.workermanage import WorkerController

FIRST = "tests/unit/test_one.py::test_a[first::parameter]"
SECOND = "tests/unit/test_two.py::test_b"


def test_quick_selection_contains_only_explicit_test_modules() -> None:
    root = Path(__file__).resolve().parents[2]
    paths = (root / "tests/quick.txt").read_text().splitlines()
    assert paths
    assert paths == sorted(set(paths))
    for entry in paths:
        path = Path(entry)
        assert path.parts[:2] in {("tests", layer) for layer in ("unit", "contract", "integration")}
        assert ".." not in path.parts
        assert path.as_posix() == entry
        assert path.match("test_*.py")
        assert (root / path).is_file()
        assert (root / path).resolve() == root / path


def worker(name: str) -> WorkerController:
    return cast(
        "WorkerController",
        SimpleNamespace(
            gateway=SimpleNamespace(id=name),
            workeroutput={"exitstatus": 0, "cov_worker_node_id": name},
        ),
    )


def finish(report: CIReport, status: pytest.ExitCode = pytest.ExitCode.OK) -> pytest.ExitCode:
    session = cast("pytest.Session", SimpleNamespace(exitstatus=status))
    report.pytest_sessionfinish(session)
    return pytest.ExitCode(session.exitstatus)


def complete(report: CIReport) -> None:
    for name in ("gw0", "gw1"):
        node = worker(name)
        report.pytest_configure_node(node)
        report.pytest_xdist_node_collection_finished(node, [FIRST, SECOND])
        report.pytest_testnodedown(node, None)
    for nodeid in (SECOND, FIRST):
        report.pytest_runtest_logreport(Mock(nodeid=nodeid, when="call", duration=1.0))
        report.pytest_runtest_logfinish(nodeid)


def test_timing_aggregates_interleaved_phases_without_exposing_parameters() -> None:
    report = CIReport(0, covered=True)
    for nodeid, phase in (
        (FIRST, "setup"),
        (SECOND, "call"),
        (FIRST, "call"),
        (FIRST, "teardown"),
        ("tests/../test_secret.py::test_x", "call"),
        ("tests/test_bad\n.py", "call"),
    ):
        report.pytest_runtest_logreport(Mock(nodeid=nodeid, when=phase, duration=0.5))
    terminal = Mock()
    report.pytest_terminal_summary(terminal)
    assert terminal.write_line.call_args_list == [
        call("    1.50s tests/unit/test_one.py"),
        call("    0.50s tests/unit/test_two.py"),
    ]
    assert finish(report) == pytest.ExitCode.OK


@pytest.mark.parametrize("covered", [True, False])
def test_each_worker_collects_every_item_and_the_pool_executes_each_once(covered: bool) -> None:
    report = CIReport(2, covered=covered)
    complete(report)
    assert finish(report) == pytest.ExitCode.OK


@pytest.mark.parametrize("stage", ["outcomes", "finished"])
@pytest.mark.parametrize("items", [(FIRST,), (FIRST, FIRST), (FIRST, FIRST, SECOND)])
def test_missing_duplicate_or_substituted_execution_fails(
    stage: str, items: tuple[str, ...]
) -> None:
    report = CIReport(2, covered=False)
    complete(report)
    counts = getattr(report, stage)
    counts.clear()
    counts.update(items)
    assert finish(report) == pytest.ExitCode.TESTS_FAILED
    assert finish(report, pytest.ExitCode.INTERRUPTED) == pytest.ExitCode.INTERRUPTED


@pytest.mark.parametrize("event", ["start", "collection", "stop"])
def test_worker_events_must_be_unique(event: str) -> None:
    report = CIReport(2, covered=False)
    complete(report)
    node = worker("gw0")
    if event == "start":
        report.pytest_configure_node(node)
    elif event == "collection":
        report.pytest_xdist_node_collection_finished(node, [FIRST, SECOND])
    else:
        report.pytest_testnodedown(node, None)
    assert finish(report) == pytest.ExitCode.TESTS_FAILED


def test_missing_worker_fails_even_with_complete_test_reports() -> None:
    report = CIReport(3, covered=True)
    complete(report)
    assert finish(report) == pytest.ExitCode.TESTS_FAILED


def completed_worker(report: CIReport) -> WorkerController:
    node = worker("gw0")
    report.pytest_configure_node(node)
    report.pytest_xdist_node_collection_finished(node, [FIRST])
    report.pytest_runtest_logreport(Mock(nodeid=FIRST, when="setup", passed=False, duration=0.1))
    report.pytest_runtest_logfinish(FIRST)
    return node


@pytest.mark.parametrize("ack", [None, "gw1"])
@pytest.mark.parametrize("covered", [True, False])
def test_coverage_acknowledgement_is_worker_specific(ack: str | None, covered: bool) -> None:
    report = CIReport(1, covered=covered)
    node = completed_worker(report)
    node.workeroutput["cov_worker_node_id"] = ack
    report.pytest_testnodedown(node, None)
    assert finish(report) == (pytest.ExitCode.TESTS_FAILED if covered else pytest.ExitCode.OK)


@pytest.mark.parametrize("fault", ["none", "missing-output", "crash", "nonzero"])
def test_worker_exit_after_complete_reports(fault: str) -> None:
    report = CIReport(1, covered=False)
    node = completed_worker(report)
    if fault == "missing-output":
        del node.workeroutput
    elif fault == "nonzero":
        node.workeroutput["exitstatus"] = 1
    report.pytest_testnodedown(node, "crashed" if fault == "crash" else None)
    assert finish(report) == (
        pytest.ExitCode.OK if fault == "none" else pytest.ExitCode.TESTS_FAILED
    )
