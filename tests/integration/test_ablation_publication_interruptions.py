"""Real process interruptions expose either no bundle or one complete private bundle.

These are process-crash checks on Linux, not filesystem power-loss durability tests.
The child-only barrier brackets the real atomic rename without production failpoints.
"""

from __future__ import annotations

import os
import select
import signal
import socket
import stat
import subprocess
import sys
from pathlib import Path
from typing import Literal

import pytest
from typer.testing import CliRunner

from integration.test_comparison_preparation_cli import Inputs, arguments, inputs
from ithrl.cli import app
from ithrl.cli.comparison_preparation import (
    load_preparation_report,
    validate_preparation_inputs,
)
from ithrl.cli.output import ExitCode
from ithrl.comparison.contracts import load_comparison_configuration
from ithrl.experiment import parse_experiment_toml
from native_support.smoke import protected_tree

if sys.platform != "linux":
    pytest.skip("Linux publication boundary", allow_module_level=True)

_PUBLISHER = """
import os
import sys

assert not any(name in os.environ for name in (
    "ITHRL_PUBLICATION_TEST_AUTH", "OPENAI_API_KEY", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy"
))

from typer.testing import CliRunner

from ithrl.cli import app
from ithrl.cli import comparison_preparation, native
from ithrl import observations, workflow
from ithrl.runner.fake import FakeRunner

descriptor = int(sys.argv[1])
boundary = sys.argv[2]
publish = comparison_preparation._publish_directory_noreplace

def forbidden(*args, **kwargs):
    raise AssertionError("offline publication invoked an execution boundary")

native.native_selection = forbidden
workflow.prepare_experiment = forbidden
observations.ObservationStore.__init__ = forbidden
FakeRunner.run = forbidden

def barrier():
    os.write(descriptor, b"R")
    os.read(descriptor, 1)
    raise AssertionError("interruption barrier unexpectedly released")

def interrupted_publish(staging, destination):
    if boundary == "before":
        barrier()
    publish(staging, destination)
    if boundary == "after":
        barrier()

comparison_preparation._publish_directory_noreplace = interrupted_publish
result = CliRunner().invoke(app, sys.argv[3:])
sys.exit(result.exit_code)
"""


def _publisher_environment(runtime: Path) -> dict[str, str]:
    """Give the child private operator state without inheriting authentication."""

    environment = {
        name: os.environ[name]
        for name in (
            "LANG",
            "LC_ALL",
            "PATH",
            "TERM",
        )
        if name in os.environ
    }
    for name, directory in (
        ("HOME", "home"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
        ("TMPDIR", "tmp"),
    ):
        path = runtime / directory
        path.mkdir(mode=0o700)
        environment[name] = str(path)
    environment.update(
        NO_COLOR="1",
        PYTHONNOUSERSITE="1",
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
        TEMP=environment["TMPDIR"],
        TMP=environment["TMPDIR"],
    )
    return environment


def _assert_complete_private_bundle(path: Path, source: Inputs) -> None:
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert {child.name for child in path.iterdir()} == {
        "comparison.toml",
        "experiment.toml",
        "ablation.json",
    }
    for child in path.iterdir():
        assert child.is_file()
        assert child.stat().st_nlink == 1
        assert stat.S_IMODE(child.stat().st_mode) == 0o600
    report = load_preparation_report(path / "ablation.json")
    configuration = load_comparison_configuration(path / "comparison.toml")
    experiment = parse_experiment_toml((path / "experiment.toml").read_text())
    validate_preparation_inputs(
        report, source.workspace.root, configuration, experiment, source.original, 0
    )
    assert report.case_digest == source.workspace.load().digest
    assert report.projected_experiment_digest == experiment.digest
    assert configuration.candidate.removed_context_ids == (source.remove,)


@pytest.mark.parametrize("boundary", ["before", "after"])
@pytest.mark.parametrize("interruption", [signal.SIGINT, signal.SIGKILL])
def test_prepare_process_interruption_at_atomic_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: Literal["before", "after"],
    interruption: signal.Signals,
) -> None:
    source_root = tmp_path / "inputs"
    source_root.mkdir(mode=0o700)
    source = inputs(source_root)
    (source.original / "protected.txt").write_text("original workspace sentinel\n")
    before = protected_tree(source_root)
    destination = tmp_path / "output" / "bundle"
    command = arguments(source, destination)
    runtime = tmp_path / "publisher"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("ITHRL_PUBLICATION_TEST_AUTH", "inert-sentinel")
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.setenv(name, "http://inert-user:inert-password@invalid.example")
    child_environment = _publisher_environment(runtime)

    # Readiness proves the child reached the chosen side of the real rename.
    # The second socket direction blocks it there until the parent interrupts it.
    parent_channel, child_channel = socket.socketpair()
    with (
        parent_channel,
        child_channel,
        subprocess.Popen(  # noqa: S603 - Fixed script and generated temporary fixture arguments.
            [
                sys.executable,
                "-c",
                _PUBLISHER,
                str(child_channel.fileno()),
                boundary,
                *command,
            ],
            pass_fds=(child_channel.fileno(),),
            cwd=runtime,
            env=child_environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        ) as process,
    ):
        child_channel.close()
        try:
            assert select.select([parent_channel], [], [], 10)[0], (
                "publisher did not reach its interruption barrier"
            )
            assert parent_channel.recv(1) == b"R", "publisher exited before publication"
            process.send_signal(interruption)
            _, stderr = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=10)
    assert not stderr
    if interruption == signal.SIGKILL:
        assert process.returncode == -signal.SIGKILL
    else:
        assert process.returncode == ExitCode.CANCELLED
    assert protected_tree(source_root) == before

    staging = list(destination.parent.glob(".bundle-*"))
    if boundary == "before":
        assert not destination.exists()
        if interruption == signal.SIGKILL:
            # SIGKILL cannot run finally: complete private staging is an expected leftover.
            assert len(staging) == 1
            _assert_complete_private_bundle(staging[0], source)
        else:
            assert staging == []
        retried = CliRunner().invoke(app, command)
        assert retried.exit_code == ExitCode.SUCCESS, retried.output
    else:
        # The rename has committed; interruption cannot expose a partial destination.
        assert staging == []
        _assert_complete_private_bundle(destination, source)
        committed = protected_tree(destination)
        retried = CliRunner().invoke(app, command)
        assert retried.exit_code == ExitCode.USAGE, retried.output
        assert protected_tree(destination) == committed

    _assert_complete_private_bundle(destination, source)
    assert protected_tree(source_root) == before
    assert list(destination.parent.glob(".bundle-*")) == staging
