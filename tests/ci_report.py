"""Controller checks and aggregate timings for the fixed-size CI test jobs."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Sequence

    from xdist.workermanage import WorkerController


class CIReport:
    def __init__(self, workers: int, *, covered: bool) -> None:
        self.workers = workers
        self.covered = covered
        self.started: set[str] = set()
        self.collected: set[str] = set()
        self.stopped: set[str] = set()
        self.items: tuple[str, ...] = ()
        self.outcomes: Counter[str] = Counter()
        self.finished: Counter[str] = Counter()
        self.seconds: defaultdict[str, float] = defaultdict(float)
        self.errors: set[str] = set()

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: WorkerController) -> None:
        worker = node.gateway.id
        if worker in self.started:
            self.errors.add("duplicate worker")
        self.started.add(worker)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(
        self, node: WorkerController, ids: Sequence[str]
    ) -> None:
        worker = node.gateway.id
        if worker in self.collected or not ids or (self.items and self.items != tuple(ids)):
            self.errors.add("inconsistent worker collection")
        self.collected.add(worker)
        self.items = tuple(ids)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: WorkerController, error: object | None) -> None:
        worker = node.gateway.id
        if worker in self.stopped:
            self.errors.add("duplicate worker exit")
        self.stopped.add(worker)
        if error is not None or not getattr(node, "workeroutput", None):
            self.errors.add("abnormal worker exit")
            return
        if node.workeroutput.get("exitstatus") != 0:
            self.errors.add("unsuccessful worker")
        # pytest-cov 7.1 acknowledges a local save here, before the controller combines data.
        if self.covered and node.workeroutput.get("cov_worker_node_id") != worker:
            self.errors.add("missing or mismatched coverage acknowledgement")

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        module = report.nodeid.partition("::")[0]
        if re.fullmatch(r"tests/(?:[A-Za-z0-9_]+/)*test_[A-Za-z0-9_]+\.py", module):
            self.seconds[module] += report.duration
        if report.when == "call" or (report.when == "setup" and not report.passed):
            self.outcomes[report.nodeid] += 1

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.finished[nodeid] += 1

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if not self.workers:
            return
        if len(self.started) != self.workers or not self.started == self.collected == self.stopped:
            self.errors.add("worker count or identity mismatch")
        # A worker can die during collection before xdist has a test to mark failed.
        if not self.items or not Counter(self.items) == self.outcomes == self.finished:
            self.errors.add("collected and completed tests differ")
        if self.errors and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        if self.errors:
            terminalreporter.write_line("incomplete CI test run: " + ", ".join(sorted(self.errors)))
        terminalreporter.write_sep("=", "slowest test modules (summed worker-seconds)")
        for module, duration in sorted(self.seconds.items(), key=lambda pair: -pair[1])[:10]:
            terminalreporter.write_line(f"{duration:8.2f}s {module}")
