"""Live four-cell authority refuses foreign, changed and premature dispatch plans."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.context import content_digest
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.families.collection import make_confirmation_plan
from ithrl.interactions.authority import InteractionAuthority
from ithrl.interactions.contracts import InteractionError
from ithrl.interactions.engine import _Campaign
from ithrl.interactions.storage import replace_state
from ithrl.observations import ObservationStore, SamplingBlockPlan, sampling_schedule
from native_support.comparison import ComparisonFixture
from native_support.interaction import campaign, run


def _source(fixture: ComparisonFixture) -> dict[Path, bytes]:
    root = fixture.state.path.parents[2]
    return {
        path: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not {".runs", "results"}.intersection(path.relative_to(root).parts)
    }


def _plan(plan: SamplingBlockPlan, **changes: Any) -> SamplingBlockPlan:
    return SamplingBlockPlan.model_validate_json(plan.model_copy(update=changes).model_dump_json())


@pytest.mark.parametrize("boundary", ["construct", "refresh", "admit"])
def test_authority_requires_the_recorded_attempt_cost(tmp_path: Path, boundary: str) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    wrong = SamplingAttemptCost(provider_calls=0, runner_seconds=2)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        if boundary == "construct":
            with pytest.raises(InteractionError, match="interaction-attempt-cost-mismatch"):
                InteractionAuthority(parent, fixture.store, cost=wrong)
        elif boundary == "refresh":
            owned.authority.cost = wrong
            with pytest.raises(InteractionError, match="interaction-attempt-cost-mismatch"):
                owned.authority._state_and_runs()
            with pytest.raises(InteractionError, match="interaction-child-intent-mismatch"):
                parent.ensure_child(owned.state, owned.state.members[0], fixture.store, cost=wrong)
        else:
            child = owned.state.members[0]
            plan = owned.calibration_plan(child)
            file = owned.child(child)
            with (
                file.acquire_lock(fixture.store),
                pytest.raises(InteractionError, match="interaction-attempt-cost-mismatch"),
            ):
                owned.authority.admit(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=datetime.now(UTC),
                    remaining_attempts=6,
                    attempt_cost=wrong,
                )
    assert fixture.runner.attempts == []
    assert _source(fixture) == before


@pytest.mark.parametrize(
    "refusal", ["foreign-store", "foreign-child", "uninitialized", "missing-child", "invalid-child"]
)
def test_authority_resolves_only_the_bound_private_child_and_store(
    tmp_path: Path, refusal: str
) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owned.state.members[0]
        plan = owned.calibration_plan(child)
        file, store = owned.child(child), fixture.store
        code = {
            "foreign-store": "interaction-observation-store-mismatch",
            "foreign-child": "interaction-foreign-child",
            "missing-child": "interaction-initialized-child-missing",
            "uninitialized": "interaction-child-intent-mismatch",
            "invalid-child": "interaction-child-progress-invalid",
        }[refusal]
        if refusal == "foreign-store":
            store = ObservationStore(tmp_path / "other.sqlite")
            store.initialize()
        elif refusal == "foreign-child":
            file = fixture.state
        elif refusal == "uninitialized":
            file = parent.child_file(owned.state, owned.state.members[1])
            file.path.parent.mkdir(mode=0o700)
        with file.acquire_lock(store):
            if refusal == "missing-child":
                file.path.unlink()
            elif refusal == "invalid-child":
                file.path.write_text("{")
            with pytest.raises(InteractionError, match=code):
                owned.authority.validate(
                    state_file=file, store=store, plan=plan, now=datetime.now(UTC)
                )
    assert fixture.runner.attempts == []
    assert _source(fixture) == before


@pytest.mark.parametrize("clock", ["naive", "before-start", "before-plan"])
def test_authority_rejects_clock_rollback_before_dispatch(tmp_path: Path, clock: str) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owned.state.members[0]
        plan, file = owned.calibration_plan(child), owned.child(child)
        if clock == "naive":
            now = datetime.now(UTC).replace(tzinfo=None)
        elif clock == "before-start":
            now = owned.state.started_at - timedelta(microseconds=1)
        else:
            now = plan.frozen_at - timedelta(microseconds=1)
        with (
            file.acquire_lock(fixture.store),
            pytest.raises(InteractionError, match="interaction-clock"),
        ):
            owned.authority.validate(state_file=file, store=fixture.store, plan=plan, now=now)
    assert fixture.runner.attempts == []
    assert _source(fixture) == before


@pytest.mark.parametrize("changed", ["binding", "block-id", "schedule", "frozen-plan", "phase"])
def test_calibration_dispatch_preserves_the_exact_parent_plan(tmp_path: Path, changed: str) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owned.state.members[0]
        plan, file = owned.calibration_plan(child), owned.child(child)
        if changed == "phase":
            owned.child(owned.state.members[1])
        code = "interaction-calibration-plan-mismatch"
        with file.acquire_lock(fixture.store):
            if changed == "binding":
                plan = _plan(plan, candidate_digest="f" * 64)
                code = "interaction-plan-binding-mismatch"
            elif changed == "block-id":
                plan = _plan(plan, block_id="calibration-unrelated")
            elif changed == "schedule":
                seed = plan.schedule_seed ^ 1
                plan = _plan(plan, schedule_seed=seed, schedule=sampling_schedule(3, 3, seed))
            elif changed == "frozen-plan":
                file.admit_block(fixture.store, plan)
                plan = _plan(plan, frozen_at=plan.frozen_at + timedelta(microseconds=1))
                code = "interaction-frozen-plan-changed"
            else:
                parent.write(replace_state(owned.state, phase="review"))
                code = "interaction-calibration-phase-mismatch"
            with pytest.raises(InteractionError, match=code):
                owned.authority.validate(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=max(datetime.now(UTC), plan.frozen_at),
                )
    assert fixture.runner.attempts == []
    assert _source(fixture) == before


@pytest.mark.parametrize("failure", ["phase", "missing-calibration"])
def test_confirmation_manifest_cannot_invent_calibration_or_open_its_own_phase(
    tmp_path: Path, failure: str
) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        opened = datetime.now(UTC)
        plans = []
        files = []
        for child in owned.state.members:
            file = owned.child(child)
            files.append(file)
            with file.acquire_lock(fixture.store):
                current = file.load(fixture.store)
            plans.append(
                make_confirmation_plan(
                    run_id=child.run_id,
                    procedure=child.procedure,
                    identity=current.original_identity,
                    reference_candidate_digest=child.reference.digest,
                    candidate_digest=child.candidate.digest,
                    selected_at=owned.state.selected_at,
                    frozen_at=opened,
                    provider_calls_per_attempt=owned.cost.provider_calls,
                )
            )
        if failure == "missing-calibration":
            parent.write(
                replace_state(
                    owned.state,
                    phase="confirmation",
                    confirmation_plans=tuple(plans),
                    confirmation_opened_at=opened,
                    calibration_review_digest=content_digest([]),
                )
            )
        file = files[0]
        with (
            file.acquire_lock(fixture.store),
            pytest.raises(
                InteractionError,
                match="interaction-confirmation-"
                + ("phase-mismatch" if failure == "phase" else "manifest-invalid"),
            ),
        ):
            owned.authority.validate(
                state_file=file, store=fixture.store, plan=plans[0], now=opened
            )
    assert fixture.runner.attempts == []
    assert _source(fixture) == before


def test_review_and_every_child_selection_precede_final_admission(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        owned.open_confirmation()
        child = owned.state.members[0]
        file, final = owned.child(child), owned.state.confirmation_plans[0]
        with file.acquire_lock(fixture.store):
            assert (
                owned.authority.admit(
                    state_file=file,
                    store=fixture.store,
                    plan=final,
                    now=datetime.now(UTC),
                    remaining_attempts=len(final.schedule),
                    attempt_cost=owned.cost,
                ).refusal
                == "interaction-confirmation-not-ready"
            )
            changed = _plan(final, frozen_at=final.frozen_at + timedelta(microseconds=1))
            with pytest.raises(InteractionError, match="interaction-confirmation-plan-mismatch"):
                owned.authority.validate(
                    state_file=file, store=fixture.store, plan=changed, now=datetime.now(UTC)
                )
            parent.write(replace_state(owned.state, calibration_review_digest="f" * 64))
            with pytest.raises(InteractionError, match="interaction-calibration-review-mismatch"):
                owned.authority.validate(
                    state_file=file, store=fixture.store, plan=final, now=datetime.now(UTC)
                )
    assert len(fixture.runner.attempts) == 12
    assert _source(fixture) == before


def test_later_child_does_not_dispatch_before_earlier_calibration(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = _source(fixture)
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        owned.child(owned.state.members[0])
        child = owned.state.members[1]
        plan, file = owned.calibration_plan(child), owned.child(child)
        with file.acquire_lock(fixture.store):
            assert (
                owned.authority.admit(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=datetime.now(UTC),
                    remaining_attempts=6,
                    attempt_cost=owned.cost,
                ).refusal
                == "interaction-earlier-member-incomplete"
            )
    assert fixture.runner.attempts == []
    assert _source(fixture) == before
