"""Shared observation and recovery fixtures for workflow tests."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, Never

import pytest

from ithrl import calibration
from ithrl.measurement import observe_once
from ithrl.observations import Observation, ObservationStore
from ithrl.run_state import SampledRunState, SampledRunStateFile
from ithrl.runner import (
    NativeOutputReference,
    PreparedAttempt,
    ProviderAcceptanceState,
    RunAccounting,
    RunnerError,
    RunnerErrorCode,
)


def provider_overload(attempt: PreparedAttempt) -> RunnerError:
    return RunnerError(
        RunnerErrorCode.PROVIDER_OVERLOADED,
        "Synthetic overload.",
        provider_acceptance_state=ProviderAcceptanceState.UNKNOWN,
        effective_policy_digest=attempt.safety_policy.digest,
        model_requested=attempt.execution_plan.model_requested,
        provider=attempt.safety_policy.allowed_provider,
        endpoint=attempt.safety_policy.allowed_endpoint,
        behavior_output_observed=False,
        native_output=NativeOutputReference(
            artifact_id="fixture-overload",
            sha256="a" * 64,
            media_type="application/json",
            size_bytes=100,
        ),
        accounting=RunAccounting(
            provider_calls_started=1,
            native_output_bytes=100,
            process_outcome="exited",
            cleanup_outcome="verified",
        ),
    )


def interrupt_calibration(monkeypatch: pytest.MonkeyPatch, boundary: str, attempts: int) -> None:
    """Interrupt once at the final SQLite commit or either side of state publication."""
    if boundary == "record":

        async def cancel_after_record(**kwargs: Any) -> Observation:
            observation = await observe_once(**kwargs)
            if observation.attempt == attempts:
                raise asyncio.CancelledError
            return observation

        monkeypatch.setattr(calibration, "observe_once", cancel_after_record)
        return
    if boundary == "marker":
        reconcile = calibration._reconcile_inflight

        def stop_before_clear(store: ObservationStore) -> None:
            marker = calibration._read_inflight(store)
            if marker is not None and marker.attempt == attempts:
                monkeypatch.setattr(calibration, "_reconcile_inflight", reconcile)
                raise KeyboardInterrupt
            reconcile(store)

        monkeypatch.setattr(calibration, "_reconcile_inflight", stop_before_clear)
        return

    write = SampledRunStateFile._write

    def stop_at_write(file: SampledRunStateFile, state: SampledRunState) -> None:
        if len(state.calibration_observation_ids) == attempts:
            monkeypatch.setattr(SampledRunStateFile, "_write", write)
            if boundary == "exit":
                raise SystemExit(70)
            if boundary == "write-error":
                raise OSError("calibration publication failed")
            if boundary == "after":
                write(file, state)
            raise KeyboardInterrupt
        write(file, state)

    monkeypatch.setattr(SampledRunStateFile, "_write", stop_at_write)


async def lose_after_record(**kwargs: Any) -> Never:
    """Stop after SQLite commits the observation, before the child records its reference."""
    await observe_once(**kwargs)
    raise SystemExit("loss after durable observation")


def interrupt_child_creation(
    path: Path, family: Literal["alternatives", "interactions"], *, partial: bool
) -> None:
    """Exit after creating the first child state file, before publishing it."""
    script = """
import os, sys, tempfile
from pathlib import Path
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.observations import ObservationStore

if sys.argv[2] == "alternatives":
    from ithrl.alternatives.contracts import AlternativesState as State
    from ithrl.alternatives.storage import AlternativesStateFile as StateFile, read_private_json
else:
    from ithrl.interactions.contracts import InteractionState as State
    from ithrl.interactions.storage import InteractionStateFile as StateFile
    from ithrl.families.storage import read_private_json

mkstemp = tempfile.mkstemp
def interrupt(*args, **kwargs):
    descriptor, name = mkstemp(*args, **kwargs)
    if kwargs.get("prefix") == ".sampled-state-":
        if sys.argv[3] == "partial":
            os.write(descriptor, b'{"schema_version":')
            os.fsync(descriptor)
        os._exit(73)
    return descriptor, name

tempfile.mkstemp = interrupt
parent = StateFile.open(Path(sys.argv[1]))
with parent.acquire_lock():
    state = State.model_validate_json(read_private_json(parent.path))
    child = state.discovery if sys.argv[2] == "alternatives" else state.members[0]
    parent.ensure_child(state, child, ObservationStore(state.observation_store),
                        cost=SamplingAttemptCost(provider_calls=0, runner_seconds=1))
"""
    result = subprocess.run(  # noqa: S603 - fixed interpreter, fixture script and private path.
        [sys.executable, "-c", script, str(path), family, "partial" if partial else "empty"],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 73, result.stderr.decode()


def leave_hot_journal(path: Path) -> None:
    """Crash a disposable transaction after spilling pages; retain real SQLite recovery."""
    subprocess.run(  # noqa: S603 - Fixed interpreter/script and disposable generated fixture path.
        [
            sys.executable,
            "-c",
            """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA cache_size=1')
connection.execute('BEGIN IMMEDIATE')
connection.execute('CREATE TABLE crash_spill (value BLOB)')
connection.executemany('INSERT INTO crash_spill VALUES (zeroblob(4096))', [()] * 64)
os._exit(0)
""",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    assert path.with_name(path.name + "-journal").is_file()


def change_observation_facts(path: Path, observation: Observation, *, change_outcome: bool) -> None:
    """Simulate a restored store with matching IDs but different outcome or accounting."""
    evidence = observation.attempt_evidence.model_dump(mode="json")
    outcome = observation.outcome.value
    if change_outcome:
        outcome = "match" if outcome == "no_match" else "no_match"
    else:
        evidence["accounting"]["elapsed_milliseconds"] += 1
    with closing(sqlite3.connect(path)) as connection, connection:
        trigger = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE name = 'observations_no_update'"
        ).fetchone()[0]
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DROP TRIGGER observations_no_update")
        connection.execute(
            "UPDATE observations SET outcome = ?, attempt_evidence = ? WHERE observation_id = ?",
            (outcome, json.dumps(evidence), observation.observation_id),
        )
        connection.execute(trigger)
