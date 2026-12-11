"""Interrupted interaction families retain exact dispatch and frozen final authority."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, override

import pytest

from ithrl.execution import CapabilityProfile
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.interactions.contracts import InteractionError, InteractionState
from ithrl.interactions.engine import _Campaign, snapshot_interaction
from ithrl.interactions.results import InteractionEvidence, load_interaction_result
from ithrl.interactions.storage import InteractionStateFile
from ithrl.run_state import SampledRunStateFile
from native_support.comparison import CountedFixtureRunner
from native_support.interaction import campaign, run


def test_process_loss_keeps_unresolved_dispatch_and_never_redispatches_it(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path)
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        run(fixture, state)
    assert len(fixture.runner.attempts) == 1
    fixture.runner.power_loss = False
    result = run(fixture, InteractionStateFile.open(state.path.parent), "resume")
    assert result.state.phase == "calibration"
    assert result.state.refusal == "unresolved-dispatch"
    assert len(fixture.runner.attempts) == 1
    pending = [child for child in result.runs if child.pending is not None]
    assert len(pending) == 1
    assert len(result.blocks) == 1
    assert result.blocks[0].attempts == ()
    usage = SampledRunStateFile._usage(pending[0], (), result.blocks, now=result.recorded_at)
    assert usage.pending_runner_seconds == 1
    assert result.confirmation().confirmed is None


def test_recorded_observation_is_reconciled_without_repeating_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.sampling as sampling

    fixture, _, state = campaign(tmp_path)
    observe = sampling.observe_once
    interrupted = False

    async def lose_process(**kwargs: Any) -> Any:
        nonlocal interrupted
        observation = await observe(**kwargs)
        if not interrupted:
            interrupted = True
            raise SystemExit("loss after durable observation")
        return observation

    monkeypatch.setattr(sampling, "observe_once", lose_process)
    with pytest.raises(SystemExit, match="loss after durable observation"):
        run(fixture, state)
    assert len(fixture.runner.attempts) == 1
    attempt_id = fixture.runner.attempts[0].attempt_id
    monkeypatch.setattr(sampling, "observe_once", observe)
    result = run(fixture, InteractionStateFile.open(state.path.parent), "resume")
    assert result.state.phase == "review"
    assert len(fixture.runner.attempts) == 12
    assert sum(attempt.attempt_id == attempt_id for attempt in fixture.runner.attempts) == 1
    assert all(child.pending is None for child in result.runs)
    assert sum(len(block.attempts) for block in result.blocks) == 12


def test_complete_calibration_survives_review_publication_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, state = campaign(tmp_path)
    update = _Campaign.update

    def interrupt(owned: _Campaign, **changes: object) -> None:
        if changes.get("phase") == "review":
            raise SystemExit("loss before review publication")
        update(owned, **changes)

    monkeypatch.setattr(_Campaign, "update", interrupt)
    with pytest.raises(SystemExit, match="loss before review publication"):
        run(fixture, state)
    assert len(fixture.runner.attempts) == 12
    monkeypatch.setattr(_Campaign, "update", update)
    assert run(fixture, state, "resume").state.phase == "review"
    assert len(fixture.runner.attempts) == 12


@pytest.mark.parametrize("after", [False, True])
def test_final_manifest_is_durable_before_any_child_selection_or_final_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    fixture, _, state = campaign(tmp_path)
    assert run(fixture, state).state.phase == "review"
    select = SampledRunStateFile.select_family_candidate
    interrupted = False

    def interrupt(file: SampledRunStateFile, *args: Any, **kwargs: Any) -> Any:
        nonlocal interrupted
        if interrupted:
            return select(file, *args, **kwargs)
        interrupted = True
        if after:
            select(file, *args, **kwargs)
        raise SystemExit("loss at child selection")

    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", interrupt)
    with pytest.raises(SystemExit, match="loss at child selection"):
        run(fixture, state, "confirm")
    with state.acquire_lock():
        committed = state.load(fixture.store)
    assert committed.phase == "confirmation"
    assert len(committed.confirmation_plans) == 2
    assert committed.confirmation_opened_at is not None
    assert len(fixture.runner.attempts) == 12
    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", select)
    result = run(fixture, InteractionStateFile.open(state.path.parent), "resume")
    assert result.state.phase == "complete"
    assert result.state.confirmation_plans == committed.confirmation_plans
    assert result.state.confirmation_opened_at == committed.confirmation_opened_at
    assert len(fixture.runner.attempts) == 40
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == 40


@pytest.mark.parametrize("phase", ["review", "confirmation", "complete"])
@pytest.mark.parametrize("after", [False, True])
def test_parent_write_failure_reports_only_committed_state_and_reuses_completed_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, after: bool
) -> None:
    fixture, profile, state = campaign(tmp_path)
    if phase != "review":
        assert run(fixture, state).state.phase == "review"
    write = InteractionStateFile.write
    interrupted = False

    def interrupt(file: InteractionStateFile, incoming: InteractionState) -> None:
        nonlocal interrupted
        if incoming.phase != phase or interrupted:
            write(file, incoming)
            return
        interrupted = True
        if after:
            write(file, incoming)
        raise OSError("private parent write failure")

    monkeypatch.setattr(InteractionStateFile, "write", interrupt)
    with pytest.raises(OSError, match="private parent write failure"):
        run(fixture, state, "calibrate" if phase == "review" else "confirm")
    assert interrupted
    monkeypatch.setattr(InteractionStateFile, "write", write)
    with state.acquire_lock():
        committed = state.load(fixture.store)
    assert committed.phase == (
        phase
        if after
        else {"review": "calibration", "confirmation": "review", "complete": "confirmation"}[phase]
    )
    saved = load_interaction_result(
        profile.case_path / "results" / f"{committed.run_id}.json",
        case_evidence=fixture.evidence,
    )
    assert saved.state == committed
    count = len(fixture.runner.attempts)
    result = run(fixture, InteractionStateFile.open(state.path.parent), "resume")
    if committed.phase in {"calibration", "review"}:
        assert result.state.phase == "review"
        assert len(fixture.runner.attempts) == count
        result = run(fixture, state, "confirm")
    assert result.state.phase == "complete"
    assert len(fixture.runner.attempts) == 40
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == 40


def test_second_child_is_not_given_a_new_confirmation_freshness_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, state = campaign(tmp_path, freshness_seconds=100, wall_seconds=1000)
    assert run(fixture, state).state.phase == "review"
    collect = _Campaign.collect

    async def lose_after_first(owned: _Campaign, child: Any, plan: Any) -> Any:
        result = await collect(owned, child, plan)
        if plan.role == "confirmation" and child.slot == "cells-1":
            raise SystemExit("loss after first final child")
        return result

    monkeypatch.setattr(_Campaign, "collect", lose_after_first)
    with pytest.raises(SystemExit, match="loss after first final child"):
        run(fixture, state, "confirm")
    with state.acquire_lock():
        committed = state.load(fixture.store)
    assert committed.confirmation_opened_at is not None
    count = len(fixture.runner.attempts)
    confirmation_opened_at = committed.confirmation_opened_at
    assert count == 26
    monkeypatch.setattr(_Campaign, "collect", collect)
    result = run(
        fixture,
        state,
        "resume",
        clock=lambda: confirmation_opened_at + timedelta(seconds=87),
    )
    assert result.state.phase == "confirmation"
    assert result.state.refusal == "freshness-expired"
    assert result.state.confirmation_opened_at == committed.confirmation_opened_at
    assert len(fixture.runner.attempts) == count
    assert result.confirmation().confirmed is None
    assert result.confirmation().estimate is None
    assert result.confirmation().lower_bound is None


@pytest.mark.parametrize("error", [None, RuntimeError("execution"), SystemExit("process loss")])
def test_snapshot_failure_preserves_the_primary_execution_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException | None
) -> None:
    fixture, _, state = campaign(tmp_path)
    snapshot = _Campaign.snapshot
    executed = False
    failure = OSError("private snapshot failure")

    async def calibrate(_owned: _Campaign) -> None:
        nonlocal executed
        executed = True
        if error is not None:
            raise error

    def publish(owned: _Campaign) -> InteractionEvidence:
        if executed:
            raise failure
        return snapshot(owned)

    monkeypatch.setattr(_Campaign, "calibrate", calibrate)
    monkeypatch.setattr(_Campaign, "snapshot", publish)
    expected = failure if error is None else error
    with pytest.raises(type(expected)) as captured:
        run(fixture, state)
    assert captured.value is expected
    if error is not None:
        assert captured.value.__cause__ is failure


@pytest.mark.parametrize("partial", [False, True])
def test_child_creation_recovers_a_real_process_exit_without_claiming_staging_progress(
    tmp_path: Path, partial: bool
) -> None:
    fixture, profile, state = campaign(tmp_path)
    script = """
import os
import sys
from pathlib import Path
from ithrl.interactions.contracts import InteractionState
from ithrl.interactions.storage import InteractionStateFile
from ithrl.families.storage import read_private_json
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.observations import ObservationStore
import ithrl.run_state as sampled

parent = InteractionStateFile.open(Path(sys.argv[1]))
temporary = sampled.tempfile.mkstemp
def interrupt(*args, **kwargs):
    descriptor, name = temporary(*args, **kwargs)
    if kwargs.get("prefix") == ".sampled-state-":
        if sys.argv[2] == "partial":
            os.write(descriptor, b'{"schema_version":')
            os.fsync(descriptor)
        os._exit(73)
    return descriptor, name
sampled.tempfile.mkstemp = interrupt
with parent.acquire_lock():
    state = InteractionState.model_validate_json(read_private_json(parent.path))
    store = ObservationStore(state.observation_store)
    parent.ensure_child(state, state.members[0], store,
                        cost=SamplingAttemptCost(provider_calls=0, runner_seconds=1))
raise AssertionError("child publication did not reach temporary creation")
"""
    result = subprocess.run(  # noqa: S603 - fixed interpreter, fixture script and private paths.
        [sys.executable, "-c", script, str(state.path), "partial" if partial else "empty"],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 73, result.stderr.decode()
    with state.acquire_lock():
        parent = state.load(fixture.store)
        directory = profile.case_path / ".runs" / parent.members[0].run_id
        remnants = tuple(directory.glob(".sampled-state-*"))
        assert len(remnants) == 1
        remnant = remnants[0].read_bytes()
        assert bool(remnant) == partial
        assert not (directory / "sampled-state.json").exists()
        child = state.ensure_child(
            parent,
            parent.members[0],
            fixture.store,
            cost=sampling_attempt_cost(
                profile.execution_plan.capability, profile.execution_plan.resource_limits
            ),
        )
        with child.acquire_lock(fixture.store):
            restored = child.load(fixture.store)
        assert restored.blocks == ()
        assert restored.pending is None
        assert restored.original_candidate_digest == parent.members[0].reference.digest
    assert remnants[0].read_bytes() == remnant
    assert run(fixture, state, "resume").state.phase == "review"
    assert len(fixture.runner.attempts) == 12


def test_another_process_cannot_acquire_the_owned_parent_or_change_progress(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path)
    before = state.path.read_bytes()
    script = """
import sys
from pathlib import Path
from ithrl.interactions.contracts import InteractionError
from ithrl.interactions.storage import InteractionStateFile
parent = InteractionStateFile.open(Path(sys.argv[1]))
try:
    with parent.acquire_lock():
        raise AssertionError("a second process acquired the owned parent")
except InteractionError as error:
    assert error.code == "interaction-parent-busy"
"""
    with state.acquire_lock():
        process = subprocess.run(  # noqa: S603 - fixed interpreter, fixture script and private path.
            [sys.executable, "-c", script, str(state.path)],
            capture_output=True,
            check=False,
            timeout=15,
        )
    assert process.returncode == 0, process.stderr.decode()
    assert state.path.read_bytes() == before
    assert fixture.runner.attempts == []
    assert run(fixture, state, "resume").state.phase == "review"
    assert len(fixture.runner.attempts) == 12


def test_replaced_observation_store_cannot_authorize_a_single_attempt(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path)
    store = fixture.store.path
    replacement = store.with_suffix(".replacement")
    replacement.write_bytes(store.read_bytes())
    replacement.chmod(0o600)
    replacement.replace(store)
    before = state.path.read_bytes()
    with pytest.raises(InteractionError, match="interaction-observation-store-replaced"):
        run(fixture, state, "resume")
    assert state.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_unresolved_request_retains_its_full_possible_charge_and_blocks_both_children(
    tmp_path: Path,
) -> None:
    fixture, _, state = campaign(tmp_path, runner=CountedFixtureRunner())
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        run(fixture, state)
    fixture.runner.power_loss = False
    result = run(fixture, state, "resume")
    pending = next(child for child in result.runs if child.pending is not None)
    usage = SampledRunStateFile._usage(pending, (), result.blocks, now=result.recorded_at)
    assert usage.pending_provider_calls == 1
    assert usage.charged_provider_calls == 1
    assert usage.actual_provider_calls == 0
    assert usage.possible_provider_calls == 0
    assert len(fixture.runner.attempts) == 1
    with state.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: result.recorded_at
        )
        sibling = owned.state.members[1]
        file = owned.child(sibling)
        plan = owned.calibration_plan(sibling)
        with file.acquire_lock(fixture.store):
            assert (
                owned.authority.admit(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=result.recorded_at,
                    remaining_attempts=6,
                    attempt_cost=owned.cost,
                ).refusal
                == "interaction-unresolved-dispatch"
            )
    assert len(fixture.runner.attempts) == 1


@pytest.mark.parametrize("runner_seconds", [1, 3, 5])
def test_snapshot_and_live_authority_reject_pending_time_that_differs_from_the_frozen_cost(
    tmp_path: Path, runner_seconds: int
) -> None:
    class CleanupBoundRunner(CountedFixtureRunner):
        @property
        @override
        def capability_profile(self) -> CapabilityProfile:
            return super().capability_profile.model_copy(update={"cancellation_grace_seconds": 3})

    fixture, _, state = campaign(tmp_path, runner=CleanupBoundRunner())
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        run(fixture, state)
    snapshot = snapshot_interaction(state, fixture.store)
    assert snapshot.runs[0].pending is not None
    assert snapshot.runs[0].pending.runner_seconds == 4
    payload = snapshot.model_dump(mode="json")
    payload["runs"][0]["pending"]["runner_seconds"] = runner_seconds
    with pytest.raises(ValueError, match="interaction pending dispatch conflicts"):
        InteractionEvidence.model_validate_json(json.dumps(payload))

    with state.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        child = owned.child(owned.state.members[0])
        plan = owned.calibration_plan(owned.state.members[0])
        with child.acquire_lock(fixture.store):
            payload = json.loads(child.path.read_text())
            payload["pending"]["runner_seconds"] = runner_seconds
            child.path.write_text(json.dumps(payload))
            with pytest.raises(InteractionError, match="interaction-pending-cost-mismatch"):
                owned.authority.validate(
                    state_file=child, store=fixture.store, plan=plan, now=datetime.now(UTC)
                )
    with pytest.raises(ValueError, match="interaction pending dispatch conflicts"):
        snapshot_interaction(state, fixture.store)
    assert len(fixture.runner.attempts) == 1
