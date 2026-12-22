"""Shared family mechanisms preserve real parent ownership and private publication."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ithrl.families.authority import resolve_family_runs
from ithrl.families.collection import candidate_materialization, collect_family_block
from ithrl.families.results import (
    validate_family_extension,
    validate_family_observations,
    validate_initialized_runs,
    write_family_snapshot,
)
from ithrl.interactions.contracts import InteractionError
from ithrl.interactions.engine import _Campaign
from ithrl.interactions.storage import initial_child_state
from ithrl.observations import ObservationStore, SamplingBlockEvidence
from ithrl.run_state import SampledRunState, SampledRunStateFile
from ithrl.sampling import SamplingCollectionResult
from native_support.interaction import campaign, run
from unit.test_interaction_native_materialization import _setup


def test_snapshot_item_limit_preserves_last_readable_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "private" / "snapshot.json"
    monkeypatch.setattr("ithrl.families.storage.MAX_JSON_ITEMS", 3)

    def publish(content: str) -> None:
        write_family_snapshot(destination, content, max_bytes=100, validate_previous=lambda _: None)

    publish('{"items":[1,2]}')
    with pytest.raises(ValueError, match="size limit"):
        publish('{"items":[1,2,3]}')
    assert destination.read_text() == '{"items":[1,2]}'


def test_snapshot_byte_limit_counts_utf8_and_preserves_previous_evidence(tmp_path: Path) -> None:
    destination = tmp_path / "private" / "snapshot.json"
    original = '{"label":"é"}'
    # The second string has the same character count but spends an extra UTF-8 byte.
    max_bytes = len(original.encode("utf-8"))
    write_family_snapshot(
        destination, original, max_bytes=max_bytes, validate_previous=lambda _: None
    )

    with pytest.raises(ValueError, match="size limit"):
        write_family_snapshot(
            destination, '{"label":"界"}', max_bytes=max_bytes, validate_previous=lambda _: None
        )

    assert destination.read_bytes() == original.encode("utf-8")
    assert not list(destination.parent.glob(".*.tmp"))


@pytest.mark.parametrize("archive_in_callback", [False, True])
def test_parent_owned_collection_archives_and_reuses_evidence(
    tmp_path: Path,
    archive_in_callback: bool,
) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.members[0]
        plan = owner.calibration_plan(child)
        file = owner.child(child)
        published: list[int] = []
        archives = 0

        def publish(
            runs: tuple[SampledRunState, ...], blocks: tuple[SamplingBlockEvidence, ...]
        ) -> None:
            nonlocal archives
            assert tuple(run.run_id for run in runs) == (child.run_id,)
            assert runs[0].pending is None
            assert tuple(block.observation_ids for block in blocks) == tuple(
                tuple(item.observation_id for item in progress.observations)
                for progress in runs[0].blocks
            )
            published.append(sum(len(block.attempts) for block in blocks))
            if blocks and blocks[-1].complete and not runs[0].blocks[-1].archived:
                # The callback runs under the collector's existing child/store lock.
                file.archive_block(fixture.store)
                archives += 1

        def collect(
            *,
            family_files: tuple[SampledRunStateFile, ...] = (file,),
            max_wall_time_seconds: int = 1000,
        ) -> SamplingCollectionResult:
            return asyncio.run(
                collect_family_block(
                    evidence=fixture.evidence,
                    prepared=fixture.prepared,
                    candidate=child.candidate,
                    plan=plan,
                    state_file=file,
                    family_files=family_files,
                    store=fixture.store,
                    authority=owner.authority,
                    started_at=owner.state.started_at,
                    max_wall_time_seconds=max_wall_time_seconds,
                    clock=lambda: datetime.now(UTC),
                    error=ValueError,
                    on_progress=publish if archive_in_callback else None,
                )
            )

        with pytest.raises(ValueError, match="foreign-child"):
            collect(family_files=())
        assert fixture.runner.attempts == []
        # Listing a planned sibling must not initialize it or publish phantom progress.
        sibling = parent.child_file(owner.state, owner.state.members[1])
        assert not sibling.path.exists()
        result = collect(family_files=(file, sibling))
        assert not sibling.path.exists()
        assert result.complete
        assert len(fixture.runner.attempts) == 6
        with file.acquire_lock(fixture.store, recover_store=False):
            assert file.load(fixture.store).blocks[0].archived
        assert archives == int(archive_in_callback)
        assert published == (list(range(7)) if archive_in_callback else [])
        before_replay = published.copy()
        assert collect().evidence == result.evidence
        assert published == before_replay
        with pytest.raises(ValueError, match="completion-outside-budget"):
            collect(max_wall_time_seconds=0)
        assert len(fixture.runner.attempts) == 6


def test_archived_incomplete_child_cannot_be_treated_as_collected(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.members[0]
        plan = owner.calibration_plan(child)
        file = owner.child(child)
        with file.acquire_lock(fixture.store, recover_store=False):
            file.admit_block(fixture.store, plan)
            file.archive_block(fixture.store)
        with pytest.raises(ValueError, match="archived-block-incomplete"):
            asyncio.run(
                collect_family_block(
                    evidence=fixture.evidence,
                    prepared=fixture.prepared,
                    candidate=child.candidate,
                    plan=plan,
                    state_file=file,
                    family_files=(file,),
                    store=fixture.store,
                    authority=owner.authority,
                    started_at=owner.state.started_at,
                    max_wall_time_seconds=1000,
                    clock=lambda: datetime.now(UTC),
                    error=ValueError,
                )
            )
        assert fixture.runner.attempts == []


@pytest.mark.parametrize("failure", [NotImplementedError, FileExistsError])
def test_snapshot_publication_failure_preserves_destination_and_removes_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    destination = tmp_path / "private" / "snapshot.json"

    def refuse(source: Path, target: Path) -> None:
        assert source.read_text() == "new snapshot"
        if failure is FileExistsError:
            target.write_text("concurrent snapshot")
        raise failure

    monkeypatch.setattr("ithrl.families.results.rename_noreplace", refuse)
    expected = "unsupported" if failure is NotImplementedError else "already exists"
    with pytest.raises(ValueError, match=expected):
        write_family_snapshot(
            destination,
            "new snapshot",
            max_bytes=100,
            validate_previous=lambda _: pytest.fail("destination was initially absent"),
        )
    assert not list(destination.parent.glob("*.tmp"))
    assert not list(destination.parent.glob(".*.tmp"))
    if failure is FileExistsError:
        assert destination.read_text() == "concurrent snapshot"
    else:
        assert not destination.exists()


def test_source_backed_materialization_requires_runner_owned_pure_identity(tmp_path: Path) -> None:
    _, prepared, profile, evidence, _, _, _ = _setup(tmp_path, "codex")
    # This runner has no native identity hook; the source-backed evidence cannot
    # fall back to request materialization or start native preparation.
    from dataclasses import replace

    from native_support.comparison import CountingRunner

    with pytest.raises(ValueError, match="materialization-identity-unavailable"):
        candidate_materialization(
            evidence,
            replace(prepared, runner=CountingRunner()),
            profile.cells[0].candidate,
            error=ValueError,
        )


def test_family_snapshot_cannot_omit_persisted_child_references(tmp_path: Path) -> None:
    fixture, profile, parent = campaign(tmp_path)
    result = run(fixture, parent)
    with pytest.raises(ValueError, match="loses child progress"):
        validate_family_extension(result.runs, result.blocks, result.runs[1:], result.blocks)
    data = json.loads(result.runs[0].model_dump_json())
    data["blocks"][0]["observations"] = []
    missing_references = SampledRunState.model_validate_json(json.dumps(data))
    with pytest.raises(InteractionError, match="interaction-child-evidence-invalid"):
        resolve_family_runs(
            ((result.state.members[0], result.runs[0]),),
            store=ObservationStore(tmp_path / "missing.sqlite"),
            error=InteractionError,
            runner_seconds=profile.configuration.limits.attempt_timeout_seconds,
            prefix="interaction",
        )
    with pytest.raises(ValueError, match="persisted references"):
        validate_family_observations(
            (missing_references, *result.runs[1:]),
            result.blocks,
            started_at=result.state.started_at,
            recorded_at=result.recorded_at,
            policy_digest=profile.execution_plan.safety_policy.digest,
            runner_seconds=profile.configuration.limits.attempt_timeout_seconds,
        )
    with pytest.raises(ValueError, match="child run differs from its parent authority"):
        validate_family_observations(
            result.runs,
            result.blocks,
            started_at=result.recorded_at,
            recorded_at=result.recorded_at,
            policy_digest=profile.execution_plan.safety_policy.digest,
            runner_seconds=profile.configuration.limits.attempt_timeout_seconds,
        )


def test_comparison_run_cannot_supply_a_family_child(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    with fixture.state.acquire_lock(fixture.store):
        unrelated = fixture.state.load(fixture.store)
    with pytest.raises(ValueError, match="lacks a child procedure"):
        validate_initialized_runs((), (unrelated,))
    with parent.acquire_lock():
        state = parent.load(fixture.store)
        file = parent.child_file(state, state.members[0])
        with pytest.raises(InteractionError, match="child-intent-mismatch"):
            parent.validate_collection_child(file, unrelated, fixture.store, initialized=False)
        with pytest.raises(InteractionError, match="child-intent-mismatch"):
            parent.initialize_collection_child(state, file, unrelated, fixture.store)
        assert not file.path.exists()


def test_interrupted_initialization_can_only_adopt_the_exact_empty_child(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        initial = owner.state
        child = initial.members[0]
        expected = initial_child_state(initial, child, cost=owner.cost)
        validate_initialized_runs((), (expected,))
        plan = owner.calibration_plan(child)
        file = owner.child(child)
        with file.acquire_lock(fixture.store):
            file.admit_block(fixture.store, plan)
        with pytest.raises(InteractionError, match="uninitialized-child-progress"):
            parent.initialize_collection_child(initial, file, expected, fixture.store)
