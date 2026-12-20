"""Private interaction authority refuses unbound metadata before any dispatch."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from ithrl.case.filesystem import atomic_write
from ithrl.context import content_digest
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.interactions.contracts import (
    InteractionChild,
    InteractionConfiguration,
    InteractionError,
    InteractionProfile,
    InteractionState,
)
from ithrl.interactions.engine import _Campaign
from ithrl.interactions.storage import InteractionStateFile, replace_state
from ithrl.mutation import TextAppend, TextMutation
from ithrl.observations import ObservationStore
from native_support.comparison import ComparisonFixture, CountedFixtureRunner
from native_support.interaction import campaign, run

type Family = tuple[ComparisonFixture, InteractionProfile, InteractionStateFile, InteractionState]


@pytest.fixture
def family(tmp_path: Path) -> Family:
    fixture, profile, parent = campaign(tmp_path)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
    return fixture, profile, parent, state


@pytest.fixture(scope="module")
def manifest(tmp_path_factory: pytest.TempPathFactory) -> Family:
    fixture, profile, parent = campaign(tmp_path_factory.mktemp("interaction-manifest"))
    assert run(fixture, parent).state.phase == "review"
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        owned.open_confirmation()
        state = parent.load(fixture.store)
    assert len(fixture.runner.attempts) == 12
    return fixture, profile, parent, state


@pytest.mark.parametrize("operation", ["load", "write", "child"])
def test_parent_authority_is_required_for_every_persistence_operation(
    family: Family, operation: str
) -> None:
    fixture, profile, parent, state = family
    before = parent.path.read_bytes()
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    actions = {
        "load": lambda: parent.load(fixture.store),
        "write": lambda: parent.write(state),
        "child": lambda: parent.ensure_child(state, state.members[0], fixture.store, cost=cost),
    }
    with pytest.raises(InteractionError, match="interaction-parent-not-owned"):
        actions[operation]()
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("field", ["started_at", "confirmation_opened_at"])
@pytest.mark.parametrize("value", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_parent_timestamps_refuse_unrepresentable_utc_values(
    manifest: Family, field: str, value: str
) -> None:
    payload = manifest[3].model_dump(mode="json")
    payload[field] = value
    with pytest.raises(ValidationError, match="cannot be represented in UTC"):
        InteractionState.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("field", ["started_at", "confirmation_opened_at"])
def test_parent_timestamps_normalize_nonzero_offsets(manifest: Family, field: str) -> None:
    state = manifest[3]
    payload = state.model_dump(mode="json")
    expected = getattr(state, field)
    assert expected is not None
    payload[field] = expected.astimezone(timezone(timedelta(hours=2))).isoformat()
    assert InteractionState.model_validate_json(json.dumps(payload)) == state


@pytest.mark.parametrize(
    "source",
    [
        "measurement.py",
        "behavior.py",
        "extraction.py",
        "adapters/registry.py",
        "adapters/codex/context.py",
        "adapters/copilot/context.py",
        "runner/copilot/protocol/parser.py",
        "runner/copilot/worker.py",
    ],
)
def test_changed_family_dependencies_block_resume_but_not_offline_inspection(
    manifest: Family, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    import ithrl
    from ithrl.interactions.results import load_interaction_result

    fixture, profile, parent, _ = manifest
    changed = Path(ithrl.__file__).parent / source
    read = Path.read_bytes

    def replacement(path: Path) -> bytes:
        data = read(path)
        return data + b"\n# changed implementation\n" if path == changed else data

    monkeypatch.setattr(Path, "read_bytes", replacement)
    before = len(fixture.runner.attempts)
    with pytest.raises(InteractionError, match="interaction-implementation-changed"):
        run(fixture, parent, "resume")
    saved = load_interaction_result(
        profile.case_path / "results" / (parent.path.parent.name + ".json"), fixture.evidence
    )
    assert saved.state.phase == "confirmation"
    assert len(fixture.runner.attempts) == before


@pytest.mark.parametrize(
    "corruption", ["duplicate-schema", "wrong-schema", "unknown-field", "missing-file"]
)
def test_parent_loader_refuses_malformed_private_state_without_repairing_it(
    family: Family, corruption: str
) -> None:
    fixture, _, parent, _ = family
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
            if corruption == "wrong-schema":
                payload["schema_version"] = True
            else:
                payload["private-source-text"] = "PRIVATE-STATE-CONTENT"
            source = json.dumps(payload)
        parent.path.write_text(source)
        before = parent.path.read_bytes()
    with (
        parent.acquire_lock(),
        pytest.raises(InteractionError, match="interaction-state-invalid") as captured,
    ):
        parent.load(fixture.store)
    assert "PRIVATE-STATE-CONTENT" not in str(captured.value)
    assert (parent.path.read_bytes() if parent.path.exists() else None) == before
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("mismatch", ["parent-path", "store-path"])
def test_loaded_parent_must_bind_its_canonical_file_and_exact_store(
    family: Family, tmp_path: Path, mismatch: str
) -> None:
    fixture, _, parent, _ = family
    before = parent.path.read_bytes()
    if mismatch == "parent-path":
        foreign = tmp_path / "foreign"
        foreign.mkdir(mode=0o700)
        atomic_write(foreign / "interaction-state.json", before.decode())
        selected = InteractionStateFile.open(foreign)
        store = fixture.store
    else:
        selected = parent
        store = ObservationStore(tmp_path / "another.sqlite")
        store.initialize()
    with (
        selected.acquire_lock(),
        pytest.raises(InteractionError, match="interaction-state-location-mismatch"),
    ):
        selected.load(store)
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_writer_cannot_publish_the_same_parent_at_another_location(
    family: Family, tmp_path: Path
) -> None:
    fixture, _, parent, state = family
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    selected = InteractionStateFile(foreign / "interaction-state.json")
    before = parent.path.read_bytes()
    with (
        selected.acquire_lock(),
        pytest.raises(InteractionError, match="interaction-state-location-mismatch"),
    ):
        selected.write(state)
    assert not selected.path.exists()
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_missing_store_is_an_explicit_refusal_and_is_never_recreated(family: Family) -> None:
    fixture, _, parent, _ = family
    fixture.store.path.unlink()
    before = parent.path.read_bytes()
    with (
        parent.acquire_lock(),
        pytest.raises(InteractionError, match="interaction-observation-store-unavailable"),
    ):
        parent.load(fixture.store)
    assert not fixture.store.path.exists()
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_implementation_drift_allows_explicit_inspection_but_cannot_authorize_continuation(
    family: Family,
) -> None:
    fixture, _, parent, state = family
    payload = state.model_dump(mode="json")
    payload["implementation_digest"] = "f" * 64
    parent.path.write_text(json.dumps(payload))
    before = parent.path.read_bytes()
    with parent.acquire_lock():
        with pytest.raises(InteractionError, match="interaction-implementation-changed"):
            parent.load(fixture.store)
        inspected = parent.load(fixture.store, require_current_implementation=False)
        assert inspected.implementation_digest == "f" * 64
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_foreign_child_and_uncommitted_parent_intent_cannot_create_a_child(family: Family) -> None:
    fixture, profile, parent, state = family
    foreign = InteractionChild.model_validate(
        {**state.members[0].model_dump(), "run_id": "int-" + "f" * 32 + "-cells-1"}
    )
    changed = replace_state(state, refusal="user-interrupt")
    with parent.acquire_lock():
        with pytest.raises(InteractionError, match="interaction-foreign-child"):
            parent.child_file(state, foreign)
        with pytest.raises(InteractionError, match="interaction-child-intent-not-committed"):
            parent.ensure_child(
                changed,
                changed.members[0],
                fixture.store,
                cost=sampling_attempt_cost(
                    profile.execution_plan.capability, profile.execution_plan.resource_limits
                ),
            )
        assert not parent.child_file(state, state.members[0]).path.exists()
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("case_path", "relative/case"),
        ("original_workspace", "/private/../workspace"),
    ],
)
def test_profile_paths_are_absolute_and_do_not_traverse(
    family: Family, field: str, value: str
) -> None:
    payload = family[1].model_dump(mode="json")
    payload[field] = value
    with pytest.raises(ValidationError, match="paths must be absolute without traversal"):
        InteractionProfile.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("corruption", ["common-omission", "cell-source", "cell-partition"])
def test_saved_profile_cannot_change_its_background_or_source_bound_cell_partition(
    family: Family, corruption: str
) -> None:
    _, profile, _, _ = family
    payload = profile.model_dump(mode="json")
    if corruption == "common-omission":
        payload["configuration"]["common_removed_context_ids"] = [
            profile.original.retained_context_ids[4]
        ]
        message = "components differ from their common background"
    elif corruption == "cell-source":
        payload["cells"][0]["candidate"]["source_artifact_digests"] = ["f" * 64]
        message = "cells must preserve their source and background"
    else:
        payload["cells"][1]["candidate"]["retained_context_ids"] = list(
            reversed(payload["cells"][1]["candidate"]["retained_context_ids"])
        )
        message = "cells must preserve their source and background"
    with pytest.raises(ValidationError, match=message):
        InteractionProfile.model_validate_json(json.dumps(payload))


def test_native_profile_requires_its_frozen_original_workspace(tmp_path: Path) -> None:
    fixture, profile, _ = campaign(tmp_path, runner=CountedFixtureRunner())
    payload = profile.model_dump(mode="json")
    payload["original_workspace"] = None
    with pytest.raises(ValidationError, match="native settings differ from their recorded profile"):
        InteractionProfile.model_validate_json(json.dumps(payload))
    assert fixture.runner.attempts == []


def test_append_edits_cannot_be_substituted_for_the_frozen_paragraph_background(
    family: Family,
) -> None:
    _, profile, _, _ = family
    background = TextMutation(
        edits=(
            TextAppend(
                context_id=profile.configuration.component_a_context_ids[0],
                content_index=0,
                original_text_digest=content_digest("A"),
                text="Additional context.",
            ),
        )
    )
    with pytest.raises(
        ValidationError, match="background permits only one frozen paragraph removal"
    ):
        InteractionConfiguration.model_validate(
            {**profile.configuration.model_dump(), "background": background}
        )


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("naive-time", "timestamps require an offset"),
        ("relative-store", "observation store must be absolute"),
        ("foreign-parent", "child differs from the frozen four-cell mapping"),
        ("foreign-procedure", "child differs from the frozen four-cell mapping"),
        ("pair-collision", "child must bind its distinct declared cell pair"),
        ("cross-pair-collision", "cells require four distinct delivered contexts"),
        ("partial-manifest", "confirmation requires one complete reviewed manifest"),
    ],
)
def test_parent_contract_refuses_invalid_private_state_without_bypassing_child_validation(
    family: Family, corruption: str, message: str
) -> None:
    payload = family[3].model_dump(mode="json")
    if corruption == "naive-time":
        payload["started_at"] = family[3].started_at.replace(tzinfo=None).isoformat()
    elif corruption == "relative-store":
        payload["observation_store"] = "observations.sqlite"
    elif corruption == "foreign-parent":
        payload["run_id"] = "interaction-" + "f" * 32
    elif corruption == "foreign-procedure":
        payload["members"][1]["procedure"]["family_digest"] = "0" * 64
    elif corruption == "pair-collision":
        payload["members"][0]["materialization_digest"] = payload["members"][0][
            "reference_materialization_digest"
        ]
    elif corruption == "cross-pair-collision":
        payload["members"][1]["reference_materialization_digest"] = payload["members"][0][
            "reference_materialization_digest"
        ]
    else:
        payload["phase"] = "confirmation"
    with pytest.raises(ValidationError, match=message):
        InteractionState.model_validate_json(json.dumps(payload))


def test_confirmation_clock_must_follow_the_frozen_selection(manifest: Family) -> None:
    payload = manifest[3].model_dump(mode="json")
    payload["confirmation_opened_at"] = payload["started_at"]
    with pytest.raises(ValidationError, match="confirmation must follow frozen selection"):
        InteractionState.model_validate_json(json.dumps(payload))


def test_calibration_cannot_reopen_after_the_complete_final_manifest_is_committed(
    manifest: Family,
) -> None:
    fixture, _, parent, state = manifest
    before = parent.path.read_bytes()
    with pytest.raises(InteractionError, match="interaction-calibration-closed"):
        run(fixture, parent, "calibrate")
    assert parent.path.read_bytes() == before
    assert len(fixture.runner.attempts) == 12
    assert state.phase == "confirmation"


def test_staging_file_disappearing_after_enumeration_refuses_before_child_publication(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, profile, parent, state = family
    import ithrl.families.storage as storage

    original = storage.os.scandir
    with parent.acquire_lock():
        child = parent.child_file(state, state.members[0])
        child.path.parent.mkdir(mode=0o700)
        staging = child.path.parent / ".sampled-state-vanishes"
        atomic_write(staging, "private incomplete staging")
        before = parent.path.read_bytes()
        cost = sampling_attempt_cost(
            profile.execution_plan.capability, profile.execution_plan.resource_limits
        )

        def disappearing(directory: Path) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
            if directory != child.path.parent:
                return original(directory)
            with original(directory) as entries:
                captured = list(entries)
            staging.unlink()
            return nullcontext(iter(captured))

        with monkeypatch.context() as patch:
            patch.setattr(storage.os, "scandir", disappearing)
            with pytest.raises(InteractionError, match="interaction-child-creation-conflict"):
                parent.ensure_child(state, state.members[0], fixture.store, cost=cost)
        assert not child.path.exists()
        assert not staging.exists()
        assert parent.path.read_bytes() == before
        # A retry may recreate only the same committed empty intent, with no
        # progress or evidence recovered from the vanished staging file.
        recovered = parent.ensure_child(state, state.members[0], fixture.store, cost=cost)
        with recovered.acquire_lock(fixture.store):
            loaded = recovered.load(fixture.store)
        assert loaded.run_id == state.members[0].run_id
        assert loaded.blocks == ()
        assert loaded.pending is None
    assert fixture.runner.attempts == []
