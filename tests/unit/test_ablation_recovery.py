"""Durable ablation family boundaries never renew or replay observation authority."""

from __future__ import annotations

import sys
from contextlib import closing, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.ablation.engine import _Campaign
from ithrl.ablation.storage import AblationStateFile
from ithrl.run_state import SampledRunStateFile
from native_support.ablation import campaign, run

linux_publication = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)


def test_parent_fingerprint_includes_fake_runner_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl
    from ithrl.ablation.contracts import AblationError

    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
    source = Path(ithrl.__file__).parent / "runner" / "fake.py"
    read = Path.read_bytes

    def changed(path: Path) -> bytes:
        data = read(path)
        return data + b"\n# changed fake predicate\n" if path == source else data

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", changed)
        with parent.acquire_lock():
            with pytest.raises(AblationError, match="ablation-implementation-changed"):
                parent.load(fixture.store)
            assert parent.load(fixture.store, require_current_implementation=False) == state
    with parent.acquire_lock():
        assert parent.load(fixture.store) == state
    assert not fixture.runner.attempts


@linux_publication
def test_child_initialization_retry_requires_directory_durability_before_its_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.storage as storage
    import ithrl.run_state as run_state
    from native_support.ablation import now

    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        child = owner.state.members[0]
        file = parent.child_file(owner.state, child)
        before = parent.path.read_bytes()
        sync = run_state._sync_directory

        def lose_after_rename(path: Path) -> None:
            if path == file.path.parent and file.path.exists():
                raise OSError("child directory sync failed")
            sync(path)

        with monkeypatch.context() as patch:
            patch.setattr(run_state, "_sync_directory", lose_after_rename)
            with pytest.raises(OSError, match="child directory sync failed"):
                owner.child(child)
        assert file.path.exists()
        assert parent.path.read_bytes() == before

        def refuse_retry(path: Path) -> None:
            assert path == file.path.parent
            raise OSError("child retry sync failed")

        with monkeypatch.context() as patch:
            patch.setattr(storage, "sync_directory", refuse_retry)
            with pytest.raises(OSError, match="child retry sync failed"):
                owner.child(child)
        assert parent.path.read_bytes() == before
        assert not parent.load(fixture.store).initialized_children
        assert not fixture.runner.attempts

        events = []
        write = parent.write

        def synced(path: Path) -> None:
            events.append("sync")
            storage_sync(path)

        def marked(state: Any) -> None:
            events.append("marker")
            write(state)

        storage_sync = storage.sync_directory
        with monkeypatch.context() as patch:
            patch.setattr(storage, "sync_directory", synced)
            patch.setattr(parent, "write", marked)
            owner.child(child)
        assert events == ["sync", "marker"]
        assert parent.load(fixture.store).initialized_children == (child.slot,)


@linux_publication
@pytest.mark.parametrize("boundary", ["parent", "last-selection"])
def test_active_retry_syncs_all_visible_authority_before_any_sibling_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    import json

    import ithrl.ablation.engine as engine
    import ithrl.run_state as run_state

    fixture, _, parent = campaign(tmp_path)
    review = run(fixture, parent)
    assert review.state.phase == "review"
    with parent.acquire_lock():
        last = parent.child_file(review.state, review.state.members[-1])
    retry_root = parent.path.parent if boundary == "parent" else last.path.parent
    with monkeypatch.context() as patch:
        if boundary == "parent":
            publish = parent.publish_json

            def refuse_sync(_path: Path) -> None:
                raise OSError("canonical directory sync failed")

            def lose_parent(state: Any) -> None:
                publish(state, sync=refuse_sync)

            patch.setattr(parent, "publish_json", lose_parent)
        else:
            sync = run_state._sync_directory

            def lose_last_selection(path: Path) -> None:
                if path == retry_root and json.loads(last.path.read_text())["selection"]:
                    raise OSError("canonical directory sync failed")
                sync(path)

            patch.setattr(run_state, "_sync_directory", lose_last_selection)
        with pytest.raises(OSError, match="canonical directory sync failed"):
            run(fixture, parent, "confirm")
    with parent.acquire_lock():
        frozen = parent.load(fixture.store)
    assert frozen.phase == "confirmation"
    assert len(fixture.runner.attempts) == 18
    before = parent.path.read_bytes(), fixture.store.path.read_bytes()
    engine_sync = engine.sync_directory

    def refuse_continuation(path: Path) -> None:
        if path == retry_root:
            raise OSError("continuation sync failed")
        engine_sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "sync_directory", refuse_continuation)
        with pytest.raises(OSError, match="continuation sync failed"):
            run(fixture, parent, "resume")
    assert (parent.path.read_bytes(), fixture.store.path.read_bytes()) == before
    assert len(fixture.runner.attempts) == 18
    events: list[Path | str] = []

    def synced(path: Path) -> None:
        events.append(path)
        engine_sync(path)

    async def stop_before_dispatch(*_args: Any, **_kwargs: Any) -> Any:
        events.append("dispatch")
        raise SystemExit("validated entry")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "sync_directory", synced)
        patch.setattr(_Campaign, "collect", stop_before_dispatch)
        with pytest.raises(SystemExit, match="validated entry"):
            run(fixture, parent, "resume")
    with parent.acquire_lock():
        expected = [
            parent.path.parent,
            *(parent.child_file(frozen, child).path.parent for child in frozen.members),
            "dispatch",
        ]
    assert events == expected
    assert len(fixture.runner.attempts) == 18


@linux_publication
def test_process_loss_keeps_unresolved_dispatch_without_redispatch(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        run(fixture, parent)
    assert len(fixture.runner.attempts) == 1
    fixture.runner.power_loss = False
    result = run(fixture, AblationStateFile.open(parent.path.parent), "resume")
    assert result.state.refusal == "unresolved-dispatch"
    assert len(fixture.runner.attempts) == 1
    assert sum(child.pending is not None for child in result.runs) == 1
    assert result.confirmation().marginal_bounds is None


@linux_publication
def test_durable_observation_reconciles_once_after_lost_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.sampling as sampling

    fixture, _, parent = campaign(tmp_path)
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
        run(fixture, parent)
    identifier = fixture.runner.attempts[0].attempt_id
    monkeypatch.setattr(sampling, "observe_once", observe)
    result = run(fixture, AblationStateFile.open(parent.path.parent), "resume")
    assert result.state.phase == "review"
    assert len(fixture.runner.attempts) == 18
    assert sum(attempt.attempt_id == identifier for attempt in fixture.runner.attempts) == 1
    assert all(child.pending is None for child in result.runs)


@linux_publication
def test_complete_calibration_is_reused_after_review_publication_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, parent = campaign(tmp_path)
    update = _Campaign.update

    def lose_review(owner: _Campaign, **changes: object) -> None:
        if changes.get("phase") == "review":
            raise SystemExit("loss before review publication")
        update(owner, **changes)

    monkeypatch.setattr(_Campaign, "update", lose_review)
    with pytest.raises(SystemExit, match="loss before review publication"):
        run(fixture, parent)
    assert len(fixture.runner.attempts) == 18
    monkeypatch.setattr(_Campaign, "update", update)
    assert run(fixture, parent, "resume").state.phase == "review"
    assert len(fixture.runner.attempts) == 18


@pytest.mark.parametrize("after", [False, True])
@linux_publication
def test_complete_final_manifest_precedes_all_child_selections_and_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    fixture, profile, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    select = SampledRunStateFile.select_family_candidate
    interrupted = False

    def lose_selection(file: SampledRunStateFile, *args: Any, **kwargs: Any) -> Any:
        nonlocal interrupted
        if interrupted:
            return select(file, *args, **kwargs)
        interrupted = True
        if after:
            select(file, *args, **kwargs)
        raise SystemExit("loss at selection")

    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", lose_selection)
    with pytest.raises(SystemExit, match="loss at selection"):
        run(fixture, parent, "confirm")
    with parent.acquire_lock():
        frozen = parent.load(fixture.store)
    assert frozen.phase == "confirmation"
    assert len(frozen.confirmation_plans) == len(profile.neighbors) + 1
    assert len(fixture.runner.attempts) == 18
    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", select)
    result = run(fixture, AblationStateFile.open(parent.path.parent), "resume")
    assert result.state.phase == "complete"
    assert result.state.confirmation_plans == frozen.confirmation_plans
    assert result.state.confirmation_opened_at == frozen.confirmation_opened_at
    assert len(fixture.runner.attempts) == profile.maximum_attempts
    assert (
        len({attempt.attempt_id for attempt in fixture.runner.attempts}) == profile.maximum_attempts
    )


@linux_publication
def test_resuming_final_family_cannot_renew_its_freshness_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    select = SampledRunStateFile.select_family_candidate

    def lose_selection(*args: Any, **kwargs: Any) -> None:
        raise SystemExit("loss before selection")

    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", lose_selection)
    with pytest.raises(SystemExit):
        run(fixture, parent, "confirm")
    with parent.acquire_lock():
        frozen = parent.load(fixture.store)
    opened = frozen.confirmation_opened_at
    assert opened is not None
    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", select)
    late = opened + timedelta(seconds=frozen.profile.configuration.freshness_seconds)
    result = run(fixture, parent, "resume", clock=lambda: late)
    assert result.state.confirmation_opened_at == opened
    assert result.confirmation().marginal_bounds is None
    assert len(fixture.runner.attempts) == 18


@linux_publication
def test_child_initialization_marker_is_monotone_and_allows_precommit_mkdir_recovery(
    tmp_path: Path,
) -> None:
    from ithrl.ablation.contracts import AblationError

    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        empty = parent.load(fixture.store)
        child = parent.child_file(empty, empty.members[0])
        child.path.parent.mkdir(mode=0o700)
    reviewed = run(fixture, parent)
    assert reviewed.state.initialized_children == tuple(
        child.slot for child in reviewed.state.members
    )
    assert len(fixture.runner.attempts) == 18
    with (
        parent.acquire_lock(),
        pytest.raises(AblationError, match="ablation-child-initialization-regressed"),
    ):
        parent.write(empty)


@pytest.mark.parametrize("recorded", [False, True])
@linux_publication
def test_missing_initialized_child_never_erases_paid_or_unresolved_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    import ithrl.sampling as sampling
    from ithrl.ablation.contracts import AblationError
    from ithrl.ablation.engine import snapshot_ablation
    from native_support.comparison import CountedFixtureRunner

    fixture, _, parent = campaign(tmp_path, runner=CountedFixtureRunner())
    empty = snapshot_ablation(parent, fixture.store)
    result_path = empty.state.profile.case_path / "results" / (empty.state.run_id + ".json")
    stale_result = result_path.read_bytes()
    observe = sampling.observe_once
    from ithrl.measurement import RunnerExecutionError

    async def lose_after_record(**kwargs: Any) -> Any:
        # This counted fixture has no native safety proof. Its recorded
        # error still consumes the conservatively reserved provider call.
        with suppress(RunnerExecutionError):
            await observe(**kwargs)
        raise SystemExit("loss after durable observation")

    if recorded:
        monkeypatch.setattr(sampling, "observe_once", lose_after_record)
    else:
        fixture.runner.power_loss = True
    with pytest.raises(SystemExit):
        run(fixture, parent)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
        assert state.initialized_children == ("preservation",)
        child = parent.child_file(state, state.members[0])
        with child.acquire_lock(fixture.store, recover_store=False):
            pending = child.load(fixture.store).pending
        assert pending is not None
        assert pending.provider_calls == 1
    rows = fixture.store.read_snapshot(
        case_digest=empty.state.profile.original.case_digest,
        experiment_digest=empty.state.profile.experiment.digest,
    )
    assert len(rows) == int(recorded)
    child.path.unlink()
    # Neither a lost result nor an older clean result may restore empty authority.
    if recorded:
        result_path.write_bytes(stale_result)
    else:
        result_path.unlink()
    monkeypatch.setattr(sampling, "observe_once", observe)
    fixture.runner.power_loss = False
    with pytest.raises(AblationError, match="ablation-initialized-child-missing"):
        run(fixture, parent, "resume")
    assert len(fixture.runner.attempts) == 1
    assert not child.path.exists()


@linux_publication
def test_orphan_observations_cannot_be_adopted_as_an_empty_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.sampling as sampling
    from ithrl.ablation.contracts import AblationError

    fixture, _, parent = campaign(tmp_path)
    untouched_parent = parent.path.read_bytes()
    observe = sampling.observe_once

    async def lose_after_record(**kwargs: Any) -> Any:
        await observe(**kwargs)
        raise SystemExit("loss after durable observation")

    monkeypatch.setattr(sampling, "observe_once", lose_after_record)
    with pytest.raises(SystemExit):
        run(fixture, parent)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
        child = parent.child_file(state, state.members[0])
    child.path.unlink()
    # Simulate externally restored parent metadata: the identity-specific row is
    # still authoritative even though no child initialization is recorded.
    parent.path.write_bytes(untouched_parent)
    with (
        parent.acquire_lock(),
        pytest.raises(AblationError, match="ablation-orphan-observations"),
    ):
        parent.load(fixture.store)
    assert len(fixture.runner.attempts) == 1
    assert not child.path.exists()

    from ithrl.observations import Observation, ObservationStoreError

    row = fixture.store.read_snapshot(
        case_digest=state.profile.original.case_digest,
        experiment_digest=state.profile.experiment.digest,
    )[0]
    assert fixture.store.compatible_observation_ids(row.identity, limit=1) == {row.observation_id}
    unrelated = Observation.model_validate(
        {
            **row.model_dump(),
            "observation_id": "unrelated-family",
            "algorithm_digest": "other-family",
        }
    )
    fixture.store.append(unrelated)
    assert fixture.store.compatible_observation_ids(row.identity, limit=1) == {row.observation_id}
    extra = Observation.model_validate(
        {**row.model_dump(), "observation_id": "unreferenced-attempt", "attempt": row.attempt + 1}
    )
    fixture.store.append(extra)
    with pytest.raises(
        ObservationStoreError, match="compatible observation inventory exceeds its bounds"
    ):
        fixture.store.compatible_observation_ids(row.identity, limit=1)
    assert fixture.store.compatible_observation_ids(row.identity, limit=2) == {
        row.observation_id,
        extra.observation_id,
    }


@linux_publication
def test_completed_canonical_resume_revalidates_current_observation_facts(
    tmp_path: Path,
) -> None:
    import json
    import sqlite3

    from ithrl.ablation.contracts import AblationError
    from ithrl.ablation.results import AblationEvidence

    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    complete = run(fixture, parent, "confirm")
    observation = complete.blocks[-1].attempts[-1].observation
    before = len(fixture.runner.attempts)

    def mutate(sql: str, values: tuple[object, ...]) -> None:
        # External file corruption can retain the exact schema and reference
        # identities. Restore the append-only trigger in the same transaction.
        with closing(sqlite3.connect(fixture.store.path)) as connection, connection:
            trigger = connection.execute(
                "SELECT sql FROM sqlite_schema WHERE name = 'observations_no_update'"
            ).fetchone()[0]
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DROP TRIGGER observations_no_update")
            connection.execute(sql, values)
            connection.execute(trigger)

    mutate(
        "UPDATE observations SET outcome = ? WHERE observation_id = ?",
        (
            "match" if observation.outcome.value == "no_match" else "no_match",
            observation.observation_id,
        ),
    )
    with pytest.raises(AblationError, match="ablation-terminal-evidence-changed"):
        run(fixture, parent, "resume")
    mutate(
        "UPDATE observations SET outcome = ? WHERE observation_id = ?",
        (observation.outcome.value, observation.observation_id),
    )
    evidence = observation.attempt_evidence.model_dump(mode="json")
    evidence["accounting"]["elapsed_milliseconds"] += 1
    mutate(
        "UPDATE observations SET attempt_evidence = ? WHERE observation_id = ?",
        (json.dumps(evidence), observation.observation_id),
    )
    with pytest.raises(AblationError, match="ablation-terminal-evidence-changed"):
        run(fixture, parent, "confirm")
    assert len(fixture.runner.attempts) == before
    # A complete lifecycle cannot be rehydrated with a missing final block, even
    # if its incomplete projection would formerly have yielded no verdict.
    data = complete.model_dump()
    last = data["runs"][-1]
    last["blocks"] = last["blocks"][:-1]
    data["blocks"] = data["blocks"][:-1]
    with pytest.raises(
        ValueError, match="complete ablation requires all archived eligible final evidence"
    ):
        AblationEvidence.model_validate(data)


def test_bound_hot_store_recovery_precedes_full_child_inventory_validation(tmp_path: Path) -> None:
    from ithrl.ablation.contracts import AblationError
    from storage_support import leave_hot_journal

    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        expected = parent.load(fixture.store)
    leave_hot_journal(fixture.store.path)
    journal = fixture.store.path.with_name(fixture.store.path.name + "-journal")
    frozen = (fixture.store.path.read_bytes(), journal.read_bytes())
    with parent.acquire_lock():
        with pytest.raises(AblationError, match="ablation-orphan-observations"):
            parent.load(fixture.store)
        state = parent.load_for_recovery(fixture.store)
        assert state == expected
        assert (fixture.store.path.read_bytes(), journal.read_bytes()) == frozen
        fixture.store.recover_existing(expected_identity=state.observation_store_identity)
        assert parent.load(fixture.store) == expected
    assert not journal.exists()
    assert len(fixture.runner.attempts) == 0


@pytest.mark.parametrize("snapshot", ["missing", "lagging"])
@linux_publication
def test_rolled_back_initialized_progress_cannot_hide_compatible_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, snapshot: str
) -> None:
    import ithrl.sampling as sampling
    from ithrl.ablation.contracts import AblationError
    from ithrl.ablation.engine import snapshot_ablation
    from ithrl.ablation.storage import initial_child_state
    from ithrl.execution.budget import sampling_attempt_cost
    from storage_support import leave_hot_journal

    fixture, _, parent = campaign(tmp_path)
    stale_result = snapshot_ablation(parent, fixture.store).model_dump_json()
    with parent.acquire_lock():
        initial = parent.load(fixture.store)
        child = parent.child_file(initial, initial.members[0])
        empty = initial_child_state(
            initial,
            initial.members[0],
            cost=sampling_attempt_cost(
                initial.profile.execution_plan.capability,
                initial.profile.execution_plan.resource_limits,
            ),
        )
    observe = sampling.observe_once

    async def lose_after_record(**kwargs: Any) -> Any:
        await observe(**kwargs)
        raise SystemExit("loss after durable observation")

    monkeypatch.setattr(sampling, "observe_once", lose_after_record)
    with pytest.raises(SystemExit):
        run(fixture, parent)
    # The canonical initialization marker survives, but an older valid child
    # state omits the already recorded row and its unresolved reservation.
    child.path.write_text(empty.model_dump_json())
    result_path = initial.profile.case_path / "results" / (initial.run_id + ".json")
    if snapshot == "missing":
        result_path.unlink()
    else:
        result_path.write_text(stale_result)
    with (
        parent.acquire_lock(),
        pytest.raises(AblationError, match="ablation-orphan-observations"),
    ):
        parent.load(fixture.store)
    leave_hot_journal(fixture.store.path)
    with parent.acquire_lock():
        bound = parent.load_for_recovery(fixture.store)
        fixture.store.recover_existing(expected_identity=bound.observation_store_identity)
        with pytest.raises(AblationError, match="ablation-orphan-observations"):
            parent.load(fixture.store)
    monkeypatch.setattr(sampling, "observe_once", observe)
    with pytest.raises(AblationError, match="ablation-orphan-observations"):
        run(fixture, parent, "resume")
    assert len(fixture.runner.attempts) == 1
