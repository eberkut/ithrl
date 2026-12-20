"""Live family authority rechecks canonical parent, clocks and frozen child plans."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from ithrl.ablation.authority import AblationAuthority
from ithrl.ablation.contracts import AblationChild, AblationError, AblationState
from ithrl.ablation.engine import _Campaign
from ithrl.ablation.storage import AblationStateFile, replace_state
from ithrl.families.collection import make_confirmation_plan
from ithrl.observations import ObservationStore, SamplingBlockPlan
from ithrl.run_state import SampledRunStateFile, SamplingDispatchReservation
from native_support.ablation import campaign, now, run
from native_support.comparison import ComparisonFixture

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)


@dataclass
class AuthorityFixture:
    fixture: ComparisonFixture
    owner: _Campaign
    child: SampledRunStateFile
    plan: SamplingBlockPlan


@pytest.fixture
def authority(tmp_path: Path) -> Iterator[AuthorityFixture]:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        plan = owner.calibration_plan(owner.state.members[0])
        child = parent.child_file(owner.state, owner.state.members[0])
        yield AuthorityFixture(fixture, owner, child, plan)
    assert not fixture.runner.attempts


def test_authority_constructor_requires_exact_attempt_reservation(
    authority: AuthorityFixture,
) -> None:
    owner, store = authority.owner, authority.fixture.store
    wrong = replace(owner.cost, runner_seconds=owner.cost.runner_seconds + 1)
    with pytest.raises(AblationError, match="ablation-attempt-cost-mismatch"):
        AblationAuthority(owner.file, store, cost=wrong)
    owner.authority.cost = wrong
    with pytest.raises(AblationError, match="ablation-attempt-cost-mismatch"):
        owner.authority._state_and_runs()
    with pytest.raises(AblationError, match="ablation-child-intent-mismatch"):
        owner.file.ensure_child(owner.state, owner.state.members[1], store, cost=wrong)


@pytest.mark.parametrize("clock", ["naive", "before-start", "before-plan"])
def test_authority_refuses_clocks_that_precede_its_authority(
    authority: AuthorityFixture, clock: str
) -> None:
    owner, store, plan = authority.owner, authority.fixture.store, authority.plan
    if clock == "naive":
        timestamp = owner.state.started_at.replace(tzinfo=None)
    elif clock == "before-start":
        timestamp = owner.state.started_at - timedelta(microseconds=1)
    else:
        timestamp = plan.frozen_at - timedelta(microseconds=1)
    with (
        authority.child.acquire_lock(store, recover_store=False),
        pytest.raises(AblationError, match=r"ablation-clock-(invalid|precedes-plan)"),
    ):
        owner.authority.validate(state_file=authority.child, store=store, plan=plan, now=timestamp)


@pytest.mark.parametrize(
    "binding", ["store", "child", "uninitialized", "candidate", "calibration-id", "phase"]
)
def test_authority_refuses_foreign_or_unfrozen_collection(
    authority: AuthorityFixture, tmp_path: Path, binding: str
) -> None:
    owner, store, child, plan = (
        authority.owner,
        authority.fixture.store,
        authority.child,
        authority.plan,
    )
    supplied_store = store
    if binding == "store":
        supplied_store = ObservationStore(tmp_path / "other.sqlite")
        message = "ablation-observation-store-mismatch"
    elif binding == "child":
        child = authority.fixture.state
        message = "ablation-foreign-child"
    elif binding == "uninitialized":
        child = owner.file.child_file(owner.state, owner.state.members[1])
        child.path.parent.mkdir(mode=0o700)
        message = "ablation-child-intent-mismatch"
    elif binding == "candidate":
        plan = SamplingBlockPlan.model_validate({**plan.model_dump(), "candidate_digest": "f" * 64})
        message = "ablation-plan-binding-mismatch"
    elif binding == "calibration-id":
        plan = SamplingBlockPlan.model_validate(
            {**plan.model_dump(), "block_id": "other-calibration"}
        )
        message = "ablation-calibration-plan-mismatch"
    else:
        owner.file.write(replace_state(owner.state, phase="stopped"))
        message = "ablation-calibration-phase-mismatch"
    with (
        child.acquire_lock(store, recover_store=False),
        pytest.raises(AblationError, match=message),
    ):
        owner.authority.validate(state_file=child, store=supplied_store, plan=plan, now=now())


def test_authority_refuses_replacing_a_durably_admitted_plan(authority: AuthorityFixture) -> None:
    owner, store, child, plan = (
        authority.owner,
        authority.fixture.store,
        authority.child,
        authority.plan,
    )
    with child.acquire_lock(store, recover_store=False):
        child.admit_block(store, plan)
        changed = SamplingBlockPlan.model_validate(
            {**plan.model_dump(), "frozen_at": plan.frozen_at + timedelta(microseconds=1)}
        )
        with pytest.raises(AblationError, match="ablation-frozen-plan-changed"):
            owner.authority.validate(state_file=child, store=store, plan=changed, now=now())


@pytest.mark.parametrize("refusal", ["attempt-cost", "pending", "previous-member", "wall-time"])
def test_admission_reserves_the_complete_family_before_dispatch(
    authority: AuthorityFixture, refusal: str
) -> None:
    owner, store, child, plan = (
        authority.owner,
        authority.fixture.store,
        authority.child,
        authority.plan,
    )
    cost = owner.cost
    timestamp = now()
    if refusal == "previous-member":
        plan = owner.calibration_plan(owner.state.members[1])
        child = owner.file.child_file(owner.state, owner.state.members[1])
        timestamp = now()
    elif refusal == "wall-time":
        timestamp = owner.state.started_at + timedelta(
            seconds=owner.state.profile.configuration.limits.max_wall_time_seconds - 1
        )
    elif refusal == "attempt-cost":
        cost = replace(cost, runner_seconds=cost.runner_seconds + 1)
    with child.acquire_lock(store, recover_store=False):
        if refusal == "pending":
            child.admit_block(store, plan)
            child.reserve_dispatch(
                store,
                SamplingDispatchReservation(
                    block_id=plan.block_id,
                    block_digest=plan.digest,
                    schedule_position=0,
                    arm=plan.schedule[0],
                    attempt=1,
                    attempt_id="attempt-" + uuid4().hex,
                    attempt_digest="f" * 64,
                    reserved_at=timestamp,
                    provider_calls=cost.provider_calls,
                    runner_seconds=cost.runner_seconds,
                ),
            )
        if refusal == "attempt-cost":
            with pytest.raises(AblationError, match="ablation-attempt-cost-mismatch"):
                owner.authority.admit(
                    state_file=child,
                    store=store,
                    plan=plan,
                    now=timestamp,
                    remaining_attempts=6,
                    attempt_cost=cost,
                )
        else:
            expected = {
                "pending": "ablation-unresolved-dispatch",
                "previous-member": "ablation-earlier-member-incomplete",
                "wall-time": "ablation-wall-time-budget",
            }[refusal]
            assert (
                owner.authority.admit(
                    state_file=child,
                    store=store,
                    plan=plan,
                    now=timestamp,
                    remaining_attempts=6,
                    attempt_cost=cost,
                ).refusal
                == expected
            )


def test_confirmation_is_closed_until_reviewed_parent_phase(authority: AuthorityFixture) -> None:
    owner, store = authority.owner, authority.fixture.store
    member = owner.state.members[0]
    with authority.child.acquire_lock(store, recover_store=False):
        child_state = authority.child.load(store)
        final = make_confirmation_plan(
            run_id=member.run_id,
            procedure=member.procedure,
            identity=child_state.original_identity,
            reference_candidate_digest=member.reference.digest,
            candidate_digest=member.candidate.digest,
            selected_at=owner.state.selected_at,
            frozen_at=now(),
            provider_calls_per_attempt=owner.cost.provider_calls,
        )
        with pytest.raises(AblationError, match="ablation-confirmation-phase-mismatch"):
            owner.authority.validate(state_file=authority.child, store=store, plan=final, now=now())


def test_reviewed_confirmation_requires_every_selection_and_the_exact_receipt(
    tmp_path: Path,
) -> None:
    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        owner.open_confirmation()
        frozen = owner.state
        member, plan = frozen.members[0], frozen.confirmation_plans[0]
        child = parent.child_file(frozen, member)
        with child.acquire_lock(fixture.store, recover_store=False):
            assert (
                owner.authority.admit(
                    state_file=child,
                    store=fixture.store,
                    plan=plan,
                    now=now(),
                    remaining_attempts=len(plan.schedule),
                    attempt_cost=owner.cost,
                ).refusal
                == "ablation-confirmation-not-ready"
            )
            # A sibling lost its archive marker after the review was frozen.
            sibling = parent.child_file(frozen, frozen.members[1])
            saved = sibling.path.read_bytes()
            payload = json.loads(saved)
            payload["blocks"][0]["archived"] = False
            sibling.path.write_text(json.dumps(payload), encoding="utf-8")
            with pytest.raises(AblationError, match="ablation-confirmation-manifest-invalid"):
                owner.authority.validate(
                    state_file=child, store=fixture.store, plan=plan, now=now()
                )
            sibling.path.write_bytes(saved)
            parent.write(replace_state(frozen, calibration_review_digest="f" * 64))
            with pytest.raises(AblationError, match="ablation-calibration-review-mismatch"):
                owner.authority.validate(
                    state_file=child, store=fixture.store, plan=plan, now=now()
                )
            parent.write(frozen)
            altered = SamplingBlockPlan.model_validate(
                {**plan.model_dump(), "frozen_at": plan.frozen_at + timedelta(microseconds=1)}
            )
            with pytest.raises(AblationError, match="ablation-confirmation-plan-mismatch"):
                owner.authority.validate(
                    state_file=child, store=fixture.store, plan=altered, now=now()
                )
    assert len(fixture.runner.attempts) == 18


@pytest.mark.parametrize(
    "corruption",
    [
        "parent-json",
        "store-replaced",
        "store-missing",
        "implementation",
        "child-missing",
        "child-json",
        "child-intent",
        "uncommitted-child-progress",
    ],
)
def test_canonical_state_load_refuses_changed_private_authority(
    authority: AuthorityFixture, corruption: str
) -> None:
    owner, store, child = authority.owner, authority.fixture.store, authority.child
    if corruption == "parent-json":
        owner.file.path.write_text("{", encoding="utf-8")
        message = "ablation-state-invalid"
    elif corruption == "store-replaced":
        store.path.rename(store.path.with_suffix(".old"))
        store.initialize()
        message = "ablation-observation-store-replaced"
    elif corruption == "store-missing":
        store.path.unlink()
        message = "ablation-observation-store-unavailable"
    elif corruption == "implementation":
        owner.file.write(replace_state(owner.state, implementation_digest="f" * 64))
        message = "ablation-implementation-changed"
    elif corruption == "child-missing":
        child.path.unlink()
        message = "ablation-initialized-child-missing"
    elif corruption == "child-json":
        child.path.write_text("{", encoding="utf-8")
        message = "ablation-child-progress-invalid"
    elif corruption == "child-intent":
        payload = json.loads(child.path.read_text(encoding="utf-8"))
        payload["source_case"] = str(owner.state.profile.case_path.parent / "foreign")
        child.path.write_text(json.dumps(payload), encoding="utf-8")
        message = "ablation-child-intent-mismatch"
    else:
        with child.acquire_lock(store, recover_store=False):
            child.admit_block(store, authority.plan)
        payload = owner.state.model_dump(mode="json")
        payload["initialized_children"] = []
        owner.file.path.write_text(json.dumps(payload), encoding="utf-8")
        message = "ablation-uninitialized-child-progress"
    with pytest.raises(AblationError, match=message):
        owner.file.load(store)


def test_child_initialization_is_monotone_and_requires_current_parent(
    authority: AuthorityFixture,
) -> None:
    owner, store = authority.owner, authority.fixture.store
    current = owner.state
    with pytest.raises(AblationError, match="ablation-child-initialization-regressed"):
        owner.file.write(replace_state(current, initialized_children=()))
    stale = replace_state(current, refusal="user-interrupt")
    with pytest.raises(AblationError, match="ablation-child-intent-not-committed"):
        owner.file.ensure_child(stale, stale.members[1], store, cost=owner.cost)
    foreign = AblationChild.model_validate(
        {**current.members[0].model_dump(), "run_id": "abl-" + "f" * 32 + "-preservation"}
    )
    with pytest.raises(AblationError, match="ablation-foreign-child"):
        owner.file.child_file(current, foreign)


def test_parent_state_is_bound_to_its_canonical_file(
    authority: AuthorityFixture, tmp_path: Path
) -> None:
    owner, store = authority.owner, authority.fixture.store
    foreign = AblationStateFile(tmp_path / "misplaced.json")
    with foreign.acquire_lock():
        with pytest.raises(AblationError, match="ablation-state-location-mismatch"):
            foreign.write(owner.state)
        foreign.path.write_text(owner.state.model_dump_json(), encoding="utf-8")
        foreign.path.chmod(0o600)
        with pytest.raises(AblationError, match="ablation-state-location-mismatch"):
            foreign.load(store)


def test_initialized_child_lost_after_parent_validation(
    authority: AuthorityFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = authority.owner
    load = owner.file.load

    def lose_child(store: ObservationStore) -> AblationState:
        state = load(store)
        authority.child.path.unlink()
        return state

    monkeypatch.setattr(owner.file, "load", lose_child)
    with pytest.raises(AblationError, match="ablation-initialized-child-missing"):
        owner.child(owner.state.members[0])
    assert not authority.child.path.exists()


def test_child_progress_before_initialization_marker_is_refused(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        initial = parent.path.read_bytes()
        member = owner.state.members[0]
        plan = owner.calibration_plan(member)
        # Reproduce an interrupted initialization with a visible child and no marker.
        parent.path.write_bytes(initial)
        owner.state = parent.load(fixture.store)
        file = parent.child_file(owner.state, member)
        with file.acquire_lock(fixture.store, recover_store=False):
            file.admit_block(fixture.store, plan)
        with pytest.raises(AblationError, match="ablation-uninitialized-child-progress"):
            owner.child(member)
        assert parent.path.read_bytes() == initial
