"""Real private persistence, committed child intents and interrupted publication."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ithrl.alternatives.contracts import (
    MAX_ALTERNATIVES_BYTES,
    AlternativesConfiguration,
    AlternativesError,
    AlternativesLimits,
    AlternativesState,
    FamilyChild,
    alternatives_implementation_digest,
)
from ithrl.alternatives.preparation import bind_alternatives_profile
from ithrl.alternatives.storage import (
    AlternativesStateFile,
    read_private_json,
    replace_state,
)
from ithrl.case.filesystem import atomic_write, atomic_write_bytes
from ithrl.comparison.contracts import project_comparison_experiment
from ithrl.context import MAX_JSON_DEPTH, content_digest, validate_json_limits
from ithrl.execution import ResourceLimits
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.experiment import SampledFamilyCollectionPlan, parse_experiment_toml
from ithrl.observations import ObservationStore
from ithrl.path_safety import UnsafePathError
from ithrl.run_state import SampledRunStateFile
from ithrl.synthetic import extract_inference
from ithrl.workflow import prepare_experiment

_START = datetime(2026, 11, 30, tzinfo=UTC)
_COST = SamplingAttemptCost(provider_calls=0, runner_seconds=1)
type Family = tuple[AlternativesState, ObservationStore]


def test_family_directory_entries_are_durable_before_create_returns(
    family: Family,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ithrl.alternatives.storage as storage

    state, _ = family
    original = storage.sync_directory
    synced: list[Path] = []

    def sync(path: Path) -> None:
        original(path)
        synced.append(path)

    monkeypatch.setattr(storage, "sync_directory", sync)
    parent = AlternativesStateFile.create(state)
    assert synced == [state.profile.case_path, parent.path.parent, parent.path.parent.parent]
    assert parent.path.is_file()


@pytest.mark.parametrize("existing_directory", [False, True])
@pytest.mark.parametrize("sync_fails", [False, True])
def test_child_parent_sync_precedes_state_publication_even_after_interrupted_mkdir(
    family: Family,
    monkeypatch: pytest.MonkeyPatch,
    existing_directory: bool,
    sync_fails: bool,
) -> None:
    import ithrl.alternatives.storage as storage

    state, store = family
    parent = AlternativesStateFile.create(state)
    directory = state.profile.case_path / ".runs" / state.discovery.run_id
    if existing_directory:
        directory.mkdir(mode=0o700)
    events: list[str] = []
    original_sync, original_write = storage.sync_directory, SampledRunStateFile._write

    def sync(path: Path) -> None:
        assert path == directory.parent
        events.append("sync")
        if sync_fails:
            raise OSError("directory sync failed")
        original_sync(path)

    def write(file: SampledRunStateFile, value: Any) -> None:
        events.append("write")
        original_write(file, value)

    monkeypatch.setattr(storage, "sync_directory", sync)
    monkeypatch.setattr(SampledRunStateFile, "_write", write)
    with parent.acquire_lock():
        if sync_fails:
            with pytest.raises(OSError, match="directory sync failed"):
                parent.ensure_child(state, state.discovery, store, cost=_COST)
            assert events == ["sync"]
            assert not (directory / "sampled-state.json").exists()
        else:
            child = parent.ensure_child(state, state.discovery, store, cost=_COST)
            assert events == ["sync", "write"]
            assert child.path.is_file()


@pytest.fixture
def family(tmp_path: Path) -> Family:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    experiment = project_comparison_experiment(parse_experiment_toml(evidence.default_experiment))
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    configuration = AlternativesConfiguration(
        margin=0.4,
        alpha=0.05,
        original_samples=20,
        candidate_samples=20,
        seed=1,
        freshness_seconds=3600,
        limits=AlternativesLimits(
            max_provider_calls=0, max_wall_time_seconds=1000, attempt_timeout_seconds=1
        ),
    )
    profile = bind_alternatives_profile(
        evidence,
        case_path=workspace.root,
        original_workspace=None,
        experiment=experiment,
        execution_plan=prepared.execution_plan,
        configuration=configuration,
    )
    run_id = "alternatives-" + "1" * 32
    three = {"required_valid": 3, "max_attempts": 3}
    twenty = {"required_valid": 20, "max_attempts": 20}
    procedure = SampledFamilyCollectionPlan.model_validate(
        {
            "family_digest": content_digest({"run_id": run_id, "profile_digest": profile.digest}),
            "slot": "discovery",
            "mode": "discovery",
            "calibration": {
                "original": three,
                "candidate": {"required_valid": 0, "max_attempts": 0},
            },
            "search": {"original": three, "candidate": three},
            "confirmation": {"original": twenty, "candidate": twenty},
            "freshness_seconds": 3600,
        }
    )
    store = ObservationStore(tmp_path / "observations" / "observations.sqlite3")
    store.initialize()
    return (
        AlternativesState(
            run_id=run_id,
            profile=profile,
            observation_store=store.path,
            observation_store_identity=(store.path.stat().st_dev, store.path.stat().st_ino),
            started_at=_START,
            implementation_digest=alternatives_implementation_digest(),
            discovery=FamilyChild(
                slot="discovery",
                run_id="alt-" + "1" * 32 + "-discovery",
                candidate=profile.original,
                materialization_digest=content_digest(profile.original.model_dump(mode="json")),
                procedure=procedure,
            ),
        ),
        store,
    )


def test_parent_and_child_round_trip_are_private_owned_and_idempotent(family: Family) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    with pytest.raises(AlternativesError, match="parent-not-owned"):
        parent.load(store)
    with parent.acquire_lock():
        assert parent.load(store) == state
        child = parent.ensure_child(state, state.discovery, store, cost=_COST)
        before = child.path.read_bytes()
        assert parent.ensure_child(state, state.discovery, store, cost=_COST).path == child.path
        assert child.path.read_bytes() == before
        with child.acquire_lock(store):
            child_state = child.load(store)
            assert child_state.family_collection == state.discovery.procedure
    for path in (
        parent.path,
        parent.path.with_name("family.lock"),
        child.path,
        child.path.with_name("run.lock"),
    ):
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


def test_child_creation_retries_after_empty_directory_or_prepublication_failure(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    with parent.acquire_lock():
        child = parent.child_file(state, state.discovery)
        child.path.parent.mkdir(mode=0o700)
        original = SampledRunStateFile._write

        def interrupt(*args: Any) -> None:
            raise OSError("disposable interrupted publisher")

        with monkeypatch.context() as patch:
            patch.setattr(SampledRunStateFile, "_write", interrupt)
            with pytest.raises(OSError, match="interrupted publisher"):
                parent.ensure_child(state, state.discovery, store, cost=_COST)
        assert not child.path.exists()
        assert SampledRunStateFile._write is original
        parent.ensure_child(state, state.discovery, store, cost=_COST)
        assert child.path.exists()


@pytest.mark.parametrize("partial_write", [False, True])
def test_child_creation_recovers_actual_process_exit_after_temporary_creation(
    family: Family, partial_write: bool
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    before = {
        path.relative_to(state.profile.case_path): path.read_bytes()
        for path in state.profile.case_path.rglob("*")
        if path.is_file() and ".runs" not in path.relative_to(state.profile.case_path).parts
    }
    script = """
import os
import sys
from pathlib import Path
from ithrl.alternatives.contracts import AlternativesState
from ithrl.alternatives.storage import AlternativesStateFile, read_private_json
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.observations import ObservationStore
import ithrl.run_state as sampled

parent = AlternativesStateFile.open(Path(sys.argv[1]))
create_temporary = sampled.tempfile.mkstemp
def interrupt(*args, **kwargs):
    descriptor, name = create_temporary(*args, **kwargs)
    if kwargs.get("prefix") == ".sampled-state-":
        if sys.argv[2] == "partial":
            os.write(descriptor, b'{"schema_version":')
            os.fsync(descriptor)
        os._exit(73)
    return descriptor, name

sampled.tempfile.mkstemp = interrupt
with parent.acquire_lock():
    state = AlternativesState.model_validate_json(read_private_json(parent.path))
    store = ObservationStore(state.observation_store)
    parent.ensure_child(state, state.discovery, store,
                        cost=SamplingAttemptCost(provider_calls=0, runner_seconds=1))
raise AssertionError("the child publisher did not reach temporary creation")
"""
    process = subprocess.run(  # noqa: S603 - fixed interpreter, fixture script and private fixture paths.
        [sys.executable, "-c", script, str(parent.path), "partial" if partial_write else "empty"],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert process.returncode == 73, process.stderr.decode()
    child_directory = state.profile.case_path / ".runs" / state.discovery.run_id
    remnants = tuple(child_directory.glob(".sampled-state-*"))
    assert len(remnants) == 1
    remnant_bytes = remnants[0].read_bytes()
    assert bool(remnant_bytes) == partial_write
    assert not (child_directory / "sampled-state.json").exists()
    with parent.acquire_lock():
        child = parent.ensure_child(state, state.discovery, store, cost=_COST)
        with child.acquire_lock(store):
            restored = child.load(store)
        assert restored.run_id == state.discovery.run_id
        assert restored.original_candidate_digest == state.profile.original.digest
        assert restored.family_collection == state.discovery.procedure
        assert restored.blocks == ()
        assert restored.pending is None
        published = child.path.read_bytes()
        parent.ensure_child(state, state.discovery, store, cost=_COST)
        assert child.path.read_bytes() == published
    # Recovery ignores and preserves incomplete staging; no evidence comes from it.
    assert remnants[0].read_bytes() == remnant_bytes
    assert before == {
        path.relative_to(state.profile.case_path): path.read_bytes()
        for path in state.profile.case_path.rglob("*")
        if path.is_file() and ".runs" not in path.relative_to(state.profile.case_path).parts
    }


@pytest.mark.parametrize(
    "unsafe", ["symlink", "hardlink", "public", "directory", "foreign-name", "oversize"]
)
def test_interrupted_child_refuses_unsafe_staging_without_mutating_it(
    family: Family, tmp_path: Path, unsafe: str
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    protected = tmp_path / "protected.json"
    atomic_write(protected, "{}")
    with parent.acquire_lock():
        child = parent.child_file(state, state.discovery)
        child.path.parent.mkdir(mode=0o700)
        staging = child.path.parent / ".sampled-state-abcdefgh"
        if unsafe == "symlink":
            staging.symlink_to(protected)
        elif unsafe == "hardlink":
            os.link(protected, staging)
        elif unsafe == "directory":
            staging.mkdir(mode=0o700)
        else:
            if unsafe == "foreign-name":
                staging = child.path.parent / "foreign-file"
            atomic_write(staging, "{}")
            if unsafe == "public":
                staging.chmod(0o644)
            elif unsafe == "oversize":
                with staging.open("r+b") as stream:
                    stream.truncate(MAX_ALTERNATIVES_BYTES + 1)
        before = staging.lstat()
        with pytest.raises(AlternativesError, match="creation-conflict"):
            parent.ensure_child(state, state.discovery, store, cost=_COST)
        after = staging.lstat()
        assert (before.st_ino, before.st_mode, before.st_nlink, before.st_size) == (
            after.st_ino,
            after.st_mode,
            after.st_nlink,
            after.st_size,
        )
        assert protected.read_text() == "{}"
        assert not child.path.exists()


def test_interrupted_child_staging_scan_is_bounded(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    monkeypatch.setattr("ithrl.alternatives.storage._MAX_CHILD_STAGING_FILES", 1)
    with parent.acquire_lock():
        child = parent.child_file(state, state.discovery)
        child.path.parent.mkdir(mode=0o700)
        for suffix in ("first", "second"):
            atomic_write(child.path.parent / f".sampled-state-{suffix}", "{}")
        with pytest.raises(AlternativesError, match="creation-conflict"):
            parent.ensure_child(state, state.discovery, store, cost=_COST)
        assert len(tuple(child.path.parent.glob(".sampled-state-*"))) == 2
        assert not child.path.exists()


def test_child_intents_must_be_committed_and_match_existing_authority(family: Family) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    with parent.acquire_lock():
        uncommitted = replace_state(state, phase="discovery")
        with pytest.raises(AlternativesError, match="intent-not-committed"):
            parent.ensure_child(uncommitted, uncommitted.discovery, store, cost=_COST)
        child = parent.ensure_child(state, state.discovery, store, cost=_COST)
        before = child.path.read_bytes()
        with pytest.raises(AlternativesError, match="intent-mismatch"):
            parent.ensure_child(
                state,
                state.discovery,
                store,
                cost=SamplingAttemptCost(provider_calls=1, runner_seconds=1),
            )
        assert child.path.read_bytes() == before


def test_child_creation_refuses_nonempty_interrupted_directory(family: Family) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    with parent.acquire_lock():
        child = parent.child_file(state, state.discovery)
        child.path.parent.mkdir(mode=0o700)
        protected = child.path.parent / "unrelated.json"
        atomic_write(protected, "{}")
        with pytest.raises(AlternativesError, match="creation-conflict"):
            parent.ensure_child(state, state.discovery, store, cost=_COST)
        assert protected.read_text() == "{}"
        assert not child.path.exists()


def test_parent_rejects_invalid_creation_before_touching_filesystem(family: Family) -> None:
    state, _store = family
    with pytest.raises(AlternativesError, match="state-invalid"):
        AlternativesStateFile.create(state.model_copy(update={"run_id": "../outside"}))
    assert not (state.profile.case_path / ".runs").exists()
    assert not (state.profile.case_path / "outside").exists()


def test_parent_ownership_is_exclusive_and_nonreentrant(family: Family) -> None:
    state, _store = family
    parent = AlternativesStateFile.create(state)
    other = AlternativesStateFile.open(parent.path.parent)
    with parent.acquire_lock():
        with pytest.raises(AlternativesError, match="already-owned"), parent.acquire_lock():
            pass
        with pytest.raises(AlternativesError, match="parent-busy"), other.acquire_lock():
            pass
    with other.acquire_lock():
        other.require_lock()


def test_parent_load_binds_location_store_and_implementation(
    family: Family, tmp_path: Path
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    copied = foreign / "alternatives-state.json"
    atomic_write(copied, parent.path.read_text())
    copied_parent = AlternativesStateFile.open(copied)
    with copied_parent.acquire_lock(), pytest.raises(AlternativesError, match="location-mismatch"):
        copied_parent.load(store)
    with parent.acquire_lock():
        with pytest.raises(AlternativesError, match="location-mismatch"):
            parent.load(ObservationStore(tmp_path / "other.sqlite3"))
        changed = replace_state(state, implementation_digest="0" * 64)
        parent.write(changed)
        with pytest.raises(AlternativesError, match="implementation-changed"):
            parent.load(store)
        assert parent.load(store, require_current_implementation=False) == changed


@pytest.mark.parametrize("source", ["measurement.py", "behavior.py"])
def test_parent_fingerprint_includes_measurement_and_target_evaluation(
    family: Family, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    import ithrl

    state, store = family
    parent = AlternativesStateFile.create(state)
    changed = Path(ithrl.__file__).parent / source
    read = Path.read_bytes

    def replacement(path: Path) -> bytes:
        data = read(path)
        return data + b"\n# changed implementation\n" if path == changed else data

    monkeypatch.setattr(Path, "read_bytes", replacement)
    with parent.acquire_lock():
        with pytest.raises(AlternativesError, match="implementation-changed"):
            parent.load(store)
        assert parent.load(store, require_current_implementation=False) == state


@pytest.mark.parametrize("corruption", ["duplicate-schema", "wrong-schema", "missing-file"])
def test_parent_load_refuses_invalid_private_metadata_without_repairing_it(
    family: Family, corruption: str
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    if corruption == "missing-file":
        parent.path.unlink()
        before = None
    else:
        source = parent.path.read_text()
        if corruption == "duplicate-schema":
            source = source.replace(
                '"schema_version": 1', '"schema_version": 2, "schema_version": 1', 1
            )
        else:
            payload = json.loads(source)
            payload["schema_version"] = True
            source = json.dumps(payload)
        parent.path.write_text(source)
        before = parent.path.read_bytes()
    with parent.acquire_lock(), pytest.raises(AlternativesError, match="alternative-state-invalid"):
        parent.load(store)
    assert (parent.path.read_bytes() if parent.path.exists() else None) == before


def test_parent_load_never_recreates_a_missing_bound_observation_store(family: Family) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    store.path.unlink()
    before = parent.path.read_bytes()
    with (
        parent.acquire_lock(),
        pytest.raises(AlternativesError, match="alternative-observation-store-unavailable"),
    ):
        parent.load(store)
    assert not store.path.exists()
    assert parent.path.read_bytes() == before


def test_parent_cannot_be_written_under_a_different_canonical_path(
    family: Family, tmp_path: Path
) -> None:
    state, _ = family
    parent = AlternativesStateFile.create(state)
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    selected = AlternativesStateFile(foreign / "alternatives-state.json")
    before = parent.path.read_bytes()
    with (
        selected.acquire_lock(),
        pytest.raises(AlternativesError, match="alternative-state-location-mismatch"),
    ):
        selected.write(state)
    assert not selected.path.exists()
    assert parent.path.read_bytes() == before


def test_foreign_child_intent_cannot_create_a_run(family: Family) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    foreign = state.discovery.model_copy(update={"run_id": "alt-" + "2" * 32 + "-discovery"})
    with parent.acquire_lock(), pytest.raises(AlternativesError, match="foreign-child"):
        parent.ensure_child(state, foreign, store, cost=_COST)
    assert not (state.profile.case_path / ".runs" / foreign.run_id).exists()


@pytest.mark.parametrize("link_kind", ["hardlink", "symlink"])
def test_parent_lock_refuses_links_without_mutating_their_target(
    family: Family, tmp_path: Path, link_kind: str
) -> None:
    state, _store = family
    parent = AlternativesStateFile.create(state)
    protected = tmp_path / "protected.json"
    atomic_write(protected, "{}")
    lock = parent.path.with_name("family.lock")
    lock.unlink()
    if link_kind == "hardlink":
        os.link(protected, lock)
    else:
        lock.symlink_to(protected)
    with pytest.raises(UnsafePathError), parent.acquire_lock():
        pass
    assert protected.read_text() == "{}"


@pytest.mark.parametrize("boundary", ["before-replace", "after-replace"])
def test_parent_atomic_publication_preserves_complete_old_or_new_state(
    family: Family, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    state, store = family
    parent = AlternativesStateFile.create(state)
    before = parent.path.read_bytes()
    updated = replace_state(state, phase="discovery")
    replace = Path.replace

    def interrupt(source: Path, destination: Path) -> None:
        if boundary == "after-replace":
            replace(source, destination)
        raise OSError("disposable interrupted publisher")

    with parent.acquire_lock():
        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", interrupt)
            with pytest.raises(OSError, match="interrupted publisher"):
                parent.write(updated)
        assert parent.load(store) == (state if boundary == "before-replace" else updated)
        if boundary == "before-replace":
            assert parent.path.read_bytes() == before
        parent.write(updated)
        assert parent.load(store) == updated
    assert list(parent.path.parent.glob(".alternative-state-*")) == []


def test_parent_write_refuses_invalid_forged_state_and_capacity_before_replacing(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, _store = family
    parent = AlternativesStateFile.create(state)
    before = parent.path.read_bytes()
    with parent.acquire_lock():
        with pytest.raises(AlternativesError, match="state-invalid"):
            parent.write(state.model_copy(update={"phase": "unknown"}))
        with monkeypatch.context() as limits:
            items = validate_json_limits(json.loads(before))
            limits.setattr("ithrl.families.storage.MAX_JSON_ITEMS", items - 1)
            with pytest.raises(AlternativesError, match="state-capacity"):
                parent.write(state)
        monkeypatch.setattr("ithrl.alternatives.storage.MAX_ALTERNATIVES_BYTES", 1)
        with pytest.raises(AlternativesError, match="state-capacity"):
            parent.write(state)
    assert parent.path.read_bytes() == before


@pytest.mark.parametrize("layout", ["public", "hardlink", "symlink", "dangling-symlink"])
def test_private_input_and_parent_publication_refuse_unsafe_existing_files(
    family: Family, tmp_path: Path, layout: str
) -> None:
    state, _store = family
    parent = AlternativesStateFile.create(state)
    original = parent.path.read_bytes()
    protected = tmp_path / "protected.json"
    atomic_write(protected, "{}")
    if layout == "public":
        parent.path.chmod(0o644)
    elif layout == "hardlink":
        os.link(parent.path, tmp_path / "alias.json")
    else:
        parent.path.unlink()
        parent.path.symlink_to(protected if layout == "symlink" else tmp_path / "missing")
    with pytest.raises(AlternativesError):
        read_private_json(parent.path)
    with parent.acquire_lock(), pytest.raises(AlternativesError):
        parent.write(state)
    assert protected.read_text() == "{}"
    if layout in {"public", "hardlink"}:
        assert parent.path.read_bytes() == original
    else:
        assert parent.path.is_symlink()


@pytest.mark.parametrize(
    "source",
    [
        b'{"x":1,"x":2}',
        b'{"x":NaN}',
        b"[" * (MAX_JSON_DEPTH + 1) + b"0" + b"]" * (MAX_JSON_DEPTH + 1),
        b"\xff",
    ],
)
def test_private_json_refuses_malformed_content_without_exposing_it(
    tmp_path: Path, source: bytes
) -> None:
    path = tmp_path / "input.json"
    atomic_write_bytes(path, source)
    with pytest.raises(AlternativesError, match=r"^alternative-input-invalid$"):
        read_private_json(path)


def test_private_json_enforces_size_and_detects_replacement_during_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "input.json"
    atomic_write(path, "{}")
    assert read_private_json(path, max_bytes=2) == "{}"
    with pytest.raises(AlternativesError, match="input-invalid"):
        read_private_json(path, max_bytes=1)

    def replace_during_read(*args: Any, **kwargs: Any) -> bytes:
        replacement = path.with_name("replacement.json")
        atomic_write(replacement, '{"changed":true}')
        replacement.replace(path)
        return b"{}"

    monkeypatch.setattr("ithrl.alternatives.storage.read_safe_bytes", replace_during_read)
    with pytest.raises(AlternativesError, match="input-changed"):
        read_private_json(path)
