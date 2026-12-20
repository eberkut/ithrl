"""Family admission binds parent authority, global reserves and final chronology."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Literal, cast

import pytest

from ithrl.alternatives.authority import FamilyAuthority
from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesError,
    AlternativesState,
    FamilyChild,
    Slot,
    alternatives_implementation_digest,
)
from ithrl.alternatives.preparation import bind_alternatives_profile
from ithrl.alternatives.search import CandidateSelection, DiscoveryProposal
from ithrl.alternatives.storage import AlternativesStateFile, replace_state
from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import file_identity
from ithrl.context import content_digest
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.experiment import SampledFamilyCollectionPlan
from ithrl.observations import (
    ObservationIdentity,
    ObservationStore,
    SamplingBlockPlan,
    sampling_schedule,
)
from ithrl.run_state import SampledFinalSelection, SampledRunStateFile
from ithrl.runner import Candidate, prepare_candidate
from ithrl.sampling import collect_sampling_block
from ithrl.synthetic import extract_inference
from native_support.comparison import FIXTURE, ComparisonFixture, CountedFixtureRunner, _fixture


def _family(
    tmp_path: Path,
    *,
    counted: bool = False,
    initialize_discovery: bool = True,
    max_calls: int = 100,
    wall_seconds: int = 1000,
    delay: int = 0,
    freshness: int = 600,
):
    fixture = _fixture(tmp_path, runner=CountedFixtureRunner() if counted else None)
    configuration = AlternativesConfiguration.model_validate(
        {
            "margin": 0.2,
            "alpha": 0.05,
            "original_samples": 1,
            "candidate_samples": 1,
            "seed": 1,
            "freshness_seconds": freshness,
            "limits": {
                "max_provider_calls": max_calls,
                "max_wall_time_seconds": wall_seconds,
                "attempt_timeout_seconds": 1,
                "inter_attempt_delay_seconds": delay,
            },
        }
    )
    profile = bind_alternatives_profile(
        fixture.evidence,
        case_path=tmp_path / "case",
        original_workspace=tmp_path if counted else None,
        experiment=fixture.prepared.experiment,
        execution_plan=fixture.prepared.execution_plan,
        configuration=configuration,
    )
    run_id = "alternatives-" + "1" * 32
    family_digest = content_digest({"run_id": run_id, "profile_digest": profile.digest})

    def child(slot: Slot, removed: tuple[str, ...] = ()) -> FamilyChild:
        three = {"required_valid": 3, "max_attempts": 3}
        one = {"required_valid": 1, "max_attempts": 1}
        procedure = SampledFamilyCollectionPlan.model_validate(
            {
                "family_digest": family_digest,
                "slot": slot,
                "mode": "discovery" if slot == "discovery" else "member",
                "calibration": {
                    "original": three,
                    "candidate": {"required_valid": 0, "max_attempts": 0}
                    if slot == "discovery"
                    else three,
                },
                "search": {"original": three, "candidate": three},
                "confirmation": {"original": one, "candidate": one},
                "freshness_seconds": freshness,
            }
        )
        candidate = prepare_candidate(fixture.evidence, profile.execution_plan, removed)
        return FamilyChild(
            slot=slot,
            run_id="alt-" + "1" * 32 + "-" + slot,
            candidate=candidate,
            materialization_digest=candidate.digest,
            procedure=procedure,
        )

    started = datetime.now(UTC)
    state = AlternativesState(
        run_id=run_id,
        profile=profile,
        observation_store=fixture.store.path.absolute(),
        observation_store_identity=file_identity(fixture.store.path.lstat()),
        started_at=started,
        implementation_digest=alternatives_implementation_digest(),
        discovery=child("discovery"),
    )
    parent = AlternativesStateFile.create(state)
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    if initialize_discovery:
        with parent.acquire_lock():
            parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
            state = parent.load(fixture.store)
    return fixture, parent, state, cost, child


def _plan(
    state: AlternativesState,
    child: FamilyChild,
    role: Literal["calibration", "confirmation", "discovery"],
    *,
    now: datetime,
    candidate: Candidate | None = None,
):
    identity = ObservationIdentity(
        case_digest=state.profile.original.case_digest,
        experiment_digest=state.profile.experiment.digest,
        runner_fingerprint=state.profile.execution_plan.runner_fingerprint,
        execution_plan_digest=state.profile.execution_plan.digest,
        target_digest=state.profile.experiment.target.digest,
        algorithm_digest=child.procedure.digest,
    )
    if role == "confirmation":
        holdout = content_digest({"run_id": child.run_id, "role": role})
        block_id, seed = "confirmation-" + holdout, int(holdout[:16], 16)
        schedule = sampling_schedule(1, 1, seed)
    else:
        block_id = (
            f"discovery-{len(state.trials):02d}"
            if role == "discovery"
            else "calibration-" + child.slot
        )
        seed = int(
            content_digest(
                {
                    "run_id": child.run_id,
                    "block_id": block_id,
                    "seed": state.profile.configuration.seed,
                }
            )[:16],
            16,
        )
        schedule = (
            ("baseline",) * 3
            if child.slot == "discovery" and role == "calibration"
            else sampling_schedule(3, 3, seed)
        )
    return SamplingBlockPlan(
        block_id=block_id,
        role=role,
        procedure=child.procedure,
        original_identity=identity,
        candidate_identity=identity,
        original_candidate_digest=state.profile.original.digest,
        candidate_digest=(candidate or child.candidate).digest,
        frozen_at=now,
        selected_at=state.selected_at if role == "confirmation" else None,
        schedule_seed=seed,
        schedule=schedule,
        provider_calls_per_attempt=state.profile.execution_plan.capability.provider_calls_per_attempt,
    )


def _collect(
    fixture: ComparisonFixture,
    file: SampledRunStateFile,
    authority: FamilyAuthority,
    plan: SamplingBlockPlan,
    child: FamilyChild,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
):
    prepared = replace(fixture.prepared, identity=plan.original_identity)
    return asyncio.run(
        collect_sampling_block(
            evidence=fixture.evidence,
            original=prepared,
            candidate=prepared,
            removed_context_ids=child.candidate.removed_context_ids,
            plan=plan,
            state_file=file,
            store=fixture.store,
            family_authority=authority,
            clock=clock,
        )
    )


def _admit(
    fixture: ComparisonFixture,
    file: SampledRunStateFile,
    authority: FamilyAuthority,
    plan: SamplingBlockPlan,
    *,
    now: datetime,
    remaining_attempts: int,
):
    with file.acquire_lock(fixture.store):
        return authority.admit(
            state_file=file,
            store=fixture.store,
            plan=plan,
            now=now,
            remaining_attempts=remaining_attempts,
            attempt_cost=authority.cost,
        ).refusal


def test_parent_lock_is_required_before_child_authority(tmp_path: Path) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    with pytest.raises(AlternativesError, match="parent-not-owned"):
        FamilyAuthority(parent, fixture.store, cost=cost)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
    with (
        file.acquire_lock(fixture.store),
        pytest.raises(AlternativesError, match="parent-not-owned"),
    ):
        authority.validate(state_file=file, store=fixture.store, plan=plan, now=datetime.now(UTC))


@pytest.mark.parametrize(("seconds_left", "reason"), [(18, "wall-time-budget"), (19, None)])
def test_initial_admission_reserves_both_potential_selected_members(
    tmp_path: Path, seconds_left: int, reason: str | None
) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path, counted=True)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        # The full plan passes preparation. Idle time can still consume the
        # runtime allowance reserved for original calibration and two members.
        elapsed = state.profile.configuration.limits.max_wall_time_seconds - seconds_left
        now = state.started_at + timedelta(seconds=elapsed)
        plan = _plan(state, state.discovery, "calibration", now=now)
        actual = _admit(fixture, file, authority, plan, now=now, remaining_attempts=3)
    assert actual == (None if reason is None else "alternative-" + reason)
    assert fixture.runner.attempts == []


def test_global_elapsed_and_future_pacing_are_included_in_admission(tmp_path: Path) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path, wall_seconds=200, delay=2)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        # All 67 possible attempts and their pauses fit the prepared 200-second cap.
        # 19 required attempts + 18 pauses of two seconds = 55 seconds.
        now = state.started_at + timedelta(seconds=145)
        plan = _plan(state, state.discovery, "calibration", now=now)
        assert _admit(fixture, file, authority, plan, now=now, remaining_attempts=3) is None
        assert (
            _admit(
                fixture,
                file,
                authority,
                plan,
                now=now + timedelta(seconds=1),
                remaining_attempts=3,
            )
            == "alternative-wall-time-budget"
        )


def test_initial_collection_uses_only_original_and_reserves_no_spent_attempts(
    tmp_path: Path,
) -> None:
    fixture, parent, state, cost, child = _family(tmp_path, wall_seconds=67)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        result = _collect(fixture, file, authority, plan, state.discovery)
        assert result.complete
        with file.acquire_lock(fixture.store):
            file.archive_block(fixture.store)
        state = _selected_state(state, child)
        parent.write(state)
        file = parent.ensure_child(state, state.members[0], fixture.store, cost=cost)
        # Completed original calibration leaves exactly 16 mandatory attempts.
        now = state.started_at + timedelta(seconds=51)
        plan = _plan(state, state.members[0], "calibration", now=now)
        assert _admit(fixture, file, authority, plan, now=now, remaining_attempts=6) is None
        assert (
            _admit(
                fixture,
                file,
                authority,
                plan,
                now=now + timedelta(seconds=1),
                remaining_attempts=6,
            )
            == "alternative-wall-time-budget"
        )
    assert len(fixture.runner.attempts) == 3
    assert all(attempt.arm == "baseline" for attempt in fixture.runner.attempts)


def test_discovery_plan_requires_committed_active_proposal_and_exact_partition(
    tmp_path: Path,
) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        first = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        assert _collect(fixture, file, authority, first, state.discovery).complete
        with file.acquire_lock(fixture.store):
            file.archive_block(fixture.store)
        proposal = DiscoveryProposal(
            branch=1,
            base_removals=(),
            requested_removals=(state.profile.catalog[0],),
            phase="chunk",
        )
        state = replace_state(state, phase="discovery", active_proposal=proposal)
        parent.write(state)
        candidate = prepare_candidate(
            fixture.evidence, state.profile.execution_plan, proposal.requested_removals
        )
        plan = _plan(
            state, state.discovery, "discovery", now=datetime.now(UTC), candidate=candidate
        )
        with file.acquire_lock(fixture.store):
            authority.validate(
                state_file=file, store=fixture.store, plan=plan, now=datetime.now(UTC)
            )
            forged = plan.model_copy(update={"candidate_digest": state.profile.original.digest})
            with pytest.raises(AlternativesError, match="plan-binding"):
                authority.validate(
                    state_file=file, store=fixture.store, plan=forged, now=datetime.now(UTC)
                )
            fixed, _ = fixture.evidence.removal_domain()
            task = proposal.model_copy(update={"requested_removals": tuple(fixed)})
            with pytest.raises(AlternativesError, match="plan-binding"):
                authority.proposal_closure(task)


def _selected_state(
    state: AlternativesState,
    child_factory: Callable[[Slot, tuple[str, ...]], FamilyChild],
    *,
    members: int = 2,
    failed_calibration: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
):
    selected_at = clock()
    children = tuple(
        child_factory(
            cast(Slot, f"member-{index + 1}"),
            (state.profile.catalog[0 if failed_calibration else 1 + 2 * index],),
        )
        for index in range(members)
    )
    selections = tuple(
        CandidateSelection(
            removed_context_ids=child.candidate.removed_context_ids,
            retained_context_ids=child.candidate.retained_context_ids,
            candidate_digest=child.candidate.digest,
            materialization_digest=child.materialization_digest,
        )
        for child in children
    )
    return replace_state(
        state, phase="calibration", selected=selections, selected_at=selected_at, members=children
    )


def _selected_family(
    fixture: ComparisonFixture,
    parent: AlternativesStateFile,
    state: AlternativesState,
    cost: SamplingAttemptCost,
    child_factory: Callable[[Slot, tuple[str, ...]], FamilyChild],
    *,
    members: int = 2,
    failed_calibration: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
):
    state = _selected_state(
        state, child_factory, members=members, failed_calibration=failed_calibration, clock=clock
    )
    children = state.members
    parent.write(state)
    authority = FamilyAuthority(parent, fixture.store, cost=cost)
    files = []
    calibration = []
    for child in children:
        file = parent.ensure_child(state, child, fixture.store, cost=cost)
        state = parent.load(fixture.store)
        plan = _plan(state, child, "calibration", now=clock())
        result = _collect(fixture, file, authority, plan, child, clock=clock)
        assert result.complete
        calibration.append(result.evidence.model_dump(mode="json"))
        with file.acquire_lock(fixture.store):
            file.archive_block(fixture.store)
        files.append(file)
    opened = clock()
    plans = tuple(_plan(state, child, "confirmation", now=opened) for child in children)
    state = replace_state(
        state,
        phase="confirmation",
        confirmation_plans=plans,
        confirmation_opened_at=opened,
        calibration_review_digest=content_digest(calibration),
    )
    parent.write(state)
    return state, authority, tuple(files)


def test_no_holdout_dispatch_until_every_member_has_its_committed_selection(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    with parent.acquire_lock():
        state, authority, files = _selected_family(fixture, parent, state, cost, child)
        assert state.selected_at is not None
        for index, file in enumerate(files):
            plan = state.confirmation_plans[index]
            with file.acquire_lock(fixture.store):
                file.select_family_candidate(
                    fixture.store,
                    SampledFinalSelection(
                        checkpoint_digest=state.selection_digest,
                        selected_at=state.selected_at,
                        plan=plan,
                    ),
                    authority=authority,
                    now=datetime.now(UTC),
                )
            if index == 0:
                result = _collect(fixture, file, authority, plan, state.members[index])
                assert result.stop_reason == "alternative-confirmation-not-ready"
                assert len(fixture.runner.attempts) == 12
        result = _collect(
            fixture, files[0], authority, state.confirmation_plans[0], state.members[0]
        )
        assert result.complete
    assert len(fixture.runner.attempts) == 14


def test_global_holdout_freshness_does_not_restart_for_second_member(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path, freshness=10)
    with parent.acquire_lock():
        state, authority, files = _selected_family(fixture, parent, state, cost, child)
        assert state.confirmation_opened_at is not None
        assert state.selected_at is not None
        for file, plan in zip(files, state.confirmation_plans, strict=True):
            with file.acquire_lock(fixture.store):
                file.select_family_candidate(
                    fixture.store,
                    SampledFinalSelection(
                        checkpoint_digest=state.selection_digest,
                        selected_at=state.selected_at,
                        plan=plan,
                    ),
                    authority=authority,
                    now=datetime.now(UTC),
                )
        plan = state.confirmation_plans[0]
        assert (
            _admit(
                fixture,
                files[0],
                authority,
                plan,
                now=state.confirmation_opened_at + timedelta(seconds=5),
                remaining_attempts=2,
            )
            is None
        )
        assert (
            _admit(
                fixture,
                files[0],
                authority,
                plan,
                now=state.confirmation_opened_at + timedelta(seconds=6),
                remaining_attempts=2,
            )
            == "alternative-confirmation-freshness"
        )


@pytest.mark.parametrize("failure", ["review-digest", "calibration-matches"])
def test_changed_review_or_failed_calibration_cannot_authorize_holdout(
    tmp_path: Path, failure: str
) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    with parent.acquire_lock():
        state, authority, files = _selected_family(
            fixture,
            parent,
            state,
            cost,
            child,
            members=1,
            failed_calibration=failure == "calibration-matches",
        )
        if failure == "review-digest":
            state = replace_state(state, calibration_review_digest="f" * 64)
            parent.write(state)
        with (
            files[0].acquire_lock(fixture.store),
            pytest.raises(AlternativesError, match=r"review-mismatch|manifest-invalid"),
        ):
            authority.validate(
                state_file=files[0],
                store=fixture.store,
                plan=state.confirmation_plans[0],
                now=datetime.now(UTC),
            )
    assert len(fixture.runner.attempts) == 6


def test_pending_provider_charge_is_kept_and_never_redispatched(tmp_path: Path) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path, counted=True)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        fixture.runner.power_loss = True
        with pytest.raises(SystemExit, match="simulated process loss"):
            _collect(fixture, file, authority, plan, state.discovery)
        fixture.runner.power_loss = False
        with file.acquire_lock(fixture.store):
            usage = file.usage(fixture.store, now=datetime.now(UTC))
            assert usage.pending_provider_calls == 1
            assert usage.actual_provider_calls == usage.possible_provider_calls == 0
            assert usage.pending_runner_seconds == cost.runner_seconds
        assert (
            _admit(fixture, file, authority, plan, now=datetime.now(UTC), remaining_attempts=2)
            == "alternative-unresolved-dispatch"
        )
        result = _collect(fixture, file, authority, plan, state.discovery)
        assert result.stop_reason == "unresolved-dispatch"
    assert len(fixture.runner.attempts) == 1


def test_global_pacing_uses_latest_observation_across_sibling_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, parent, state, cost, child = _family(tmp_path, delay=2)
    current = state.started_at
    pauses: list[float] = []

    def clock() -> datetime:
        return current

    async def wait(delay: float) -> None:
        nonlocal current
        pauses.append(delay)
        current += timedelta(seconds=delay)

    monkeypatch.setattr("ithrl.sampling.asyncio.sleep", wait)
    with parent.acquire_lock():
        selected, authority, files = _selected_family(
            fixture, parent, state, cost, child, clock=clock
        )
        times = []
        for file in files:
            with file.acquire_lock(fixture.store):
                times.extend(
                    item.observation.recorded_at
                    for item in file.evidence(fixture.store)[-1].attempts
                )
        latest = times[-1]
        assert selected.selected_at is not None
        for file, plan in zip(files, selected.confirmation_plans, strict=True):
            with file.acquire_lock(fixture.store):
                file.select_family_candidate(
                    fixture.store,
                    SampledFinalSelection(
                        checkpoint_digest=selected.selection_digest,
                        selected_at=selected.selected_at,
                        plan=plan,
                    ),
                    authority=authority,
                    now=current,
                )
        with files[0].acquire_lock(fixture.store):
            for offset, expected in ((1, 1.0), (3, 0.0)):
                decision = authority.admit(
                    state_file=files[0],
                    store=fixture.store,
                    plan=selected.confirmation_plans[0],
                    now=latest + timedelta(seconds=offset),
                    remaining_attempts=len(selected.confirmation_plans[0].schedule),
                    attempt_cost=cost,
                )
                assert decision.refusal is None
                assert decision.pacing_delay_seconds == expected
    assert pauses == [2.0] * (len(times) - 1)
    assert all((right - left).total_seconds() == 2 for left, right in pairwise(times))


def test_member_calibration_requires_archived_complete_earlier_member(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    with parent.acquire_lock():
        state = _selected_state(state, child)
        parent.write(state)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        files = tuple(
            parent.ensure_child(parent.load(fixture.store), member, fixture.store, cost=cost)
            for member in state.members
        )
        plans = tuple(
            _plan(state, member, "calibration", now=datetime.now(UTC)) for member in state.members
        )
        result = _collect(fixture, files[1], authority, plans[1], state.members[1])
        assert result.stop_reason == "alternative-earlier-member-incomplete"
        assert fixture.runner.attempts == []

        assert _collect(fixture, files[0], authority, plans[0], state.members[0]).complete
        result = _collect(fixture, files[1], authority, plans[1], state.members[1])
        assert result.stop_reason == "alternative-earlier-member-incomplete"
        assert len(fixture.runner.attempts) == 6

        with files[0].acquire_lock(fixture.store):
            files[0].archive_block(fixture.store)
        assert _collect(fixture, files[1], authority, plans[1], state.members[1]).complete
    assert len(fixture.runner.attempts) == 12


def test_member_holdout_requires_archived_complete_earlier_member(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    with parent.acquire_lock():
        state, authority, files = _selected_family(fixture, parent, state, cost, child)
        assert state.selected_at is not None
        for file, plan in zip(files, state.confirmation_plans, strict=True):
            with file.acquire_lock(fixture.store):
                # All selection publication remains legal before final collection.
                file.select_family_candidate(
                    fixture.store,
                    SampledFinalSelection(
                        checkpoint_digest=state.selection_digest,
                        selected_at=state.selected_at,
                        plan=plan,
                    ),
                    authority=authority,
                    now=datetime.now(UTC),
                )
        result = _collect(
            fixture, files[1], authority, state.confirmation_plans[1], state.members[1]
        )
        assert result.stop_reason == "alternative-earlier-member-incomplete"
        assert len(fixture.runner.attempts) == 12

        assert _collect(
            fixture, files[0], authority, state.confirmation_plans[0], state.members[0]
        ).complete
        result = _collect(
            fixture, files[1], authority, state.confirmation_plans[1], state.members[1]
        )
        assert result.stop_reason == "alternative-earlier-member-incomplete"
        assert len(fixture.runner.attempts) == 14

        with files[0].acquire_lock(fixture.store):
            files[0].archive_block(fixture.store)
        assert _collect(
            fixture, files[1], authority, state.confirmation_plans[1], state.members[1]
        ).complete
    assert len(fixture.runner.attempts) == 16


def _protected_source(fixture: ComparisonFixture) -> dict[Path, bytes]:
    root = fixture.state.path.parents[2]
    return {
        path: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not {".runs", "results"}.intersection(path.relative_to(root).parts)
    }


@pytest.mark.parametrize("boundary", ["construct", "refresh", "admit"])
def test_mismatched_attempt_cost_never_authorizes_discovery(tmp_path: Path, boundary: str) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    before = _protected_source(fixture)
    wrong = SamplingAttemptCost(provider_calls=0, runner_seconds=cost.runner_seconds + 1)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        if boundary == "construct":
            with pytest.raises(AlternativesError, match="alternative-attempt-cost-mismatch"):
                FamilyAuthority(parent, fixture.store, cost=wrong)
        elif boundary == "refresh":
            authority = FamilyAuthority(parent, fixture.store, cost=cost)
            authority.cost = wrong
            with pytest.raises(AlternativesError, match="alternative-attempt-cost-mismatch"):
                authority._state_and_runs()
        else:
            authority = FamilyAuthority(parent, fixture.store, cost=cost)
            plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
            with (
                file.acquire_lock(fixture.store),
                pytest.raises(AlternativesError, match="alternative-attempt-cost-mismatch"),
            ):
                authority.admit(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=datetime.now(UTC),
                    remaining_attempts=3,
                    attempt_cost=wrong,
                )
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


@pytest.mark.parametrize(
    "refusal", ["foreign-store", "foreign-child", "uninitialized", "missing-child", "invalid-child"]
)
def test_discovery_authority_refuses_foreign_or_unavailable_child_inputs(
    tmp_path: Path, refusal: str
) -> None:
    fixture, parent, state, cost, _ = _family(
        tmp_path, initialize_discovery=refusal != "uninitialized"
    )
    before = _protected_source(fixture)
    with parent.acquire_lock():
        file = parent.child_file(state, state.discovery)
        if refusal == "uninitialized":
            file.path.parent.mkdir(mode=0o700)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        store = fixture.store
        if refusal == "foreign-store":
            store = ObservationStore(tmp_path / "other.sqlite")
            store.initialize()
        elif refusal == "foreign-child":
            file = fixture.state
        code = {
            "foreign-store": "alternative-observation-store-mismatch",
            "foreign-child": "alternative-foreign-child",
            "missing-child": "alternative-initialized-child-missing",
            "uninitialized": "alternative-child-intent-mismatch",
            "invalid-child": "alternative-child-progress-invalid",
        }[refusal]
        with file.acquire_lock(store):
            if refusal == "missing-child":
                file.path.unlink()
            elif refusal == "invalid-child":
                file.path.write_text("{")
            with pytest.raises(AlternativesError, match=code):
                authority.validate(state_file=file, store=store, plan=plan, now=datetime.now(UTC))
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


@pytest.mark.parametrize("clock", ["naive", "before-start", "before-plan"])
def test_discovery_authority_refuses_clock_rollback(tmp_path: Path, clock: str) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    before = _protected_source(fixture)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        if clock == "naive":
            now = datetime.now(UTC).replace(tzinfo=None)
        elif clock == "before-start":
            now = state.started_at - timedelta(microseconds=1)
        else:
            now = plan.frozen_at - timedelta(microseconds=1)
        with (
            file.acquire_lock(fixture.store),
            pytest.raises(AlternativesError, match="alternative-clock"),
        ):
            authority.validate(state_file=file, store=fixture.store, plan=plan, now=now)
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


@pytest.mark.parametrize("change", ["identity", "frozen-plan", "discovery-phase"])
def test_discovery_cannot_rebind_a_frozen_plan_or_skip_calibration(
    tmp_path: Path, change: str
) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    before = _protected_source(fixture)
    with parent.acquire_lock():
        file = parent.ensure_child(state, state.discovery, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.discovery, "calibration", now=datetime.now(UTC))
        with file.acquire_lock(fixture.store):
            if change == "identity":
                plan = plan.model_copy(update={"original_candidate_digest": "f" * 64})
                code = "alternative-plan-binding-mismatch"
            elif change == "frozen-plan":
                file.admit_block(fixture.store, plan)
                plan = plan.model_copy(
                    update={"frozen_at": plan.frozen_at + timedelta(microseconds=1)}
                )
                code = "alternative-frozen-plan-changed"
            else:
                plan = _plan(state, state.discovery, "discovery", now=datetime.now(UTC))
                code = "alternative-discovery-phase-mismatch"
            plan = SamplingBlockPlan.model_validate_json(plan.model_dump_json())
            with pytest.raises(AlternativesError, match=code):
                authority.validate(
                    state_file=file,
                    store=fixture.store,
                    plan=plan,
                    now=max(datetime.now(UTC), plan.frozen_at),
                )
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


def test_child_procedure_cannot_replace_the_parent_freshness_policy(tmp_path: Path) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path, initialize_discovery=False)
    before = _protected_source(fixture)
    procedure = state.discovery.procedure.model_copy(
        update={"freshness_seconds": state.profile.configuration.freshness_seconds - 1}
    )
    child = state.discovery.model_copy(update={"procedure": procedure})
    state = replace_state(state, discovery=child)
    with parent.acquire_lock():
        parent.write(state)
        file = parent.ensure_child(state, child, fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, child, "calibration", now=datetime.now(UTC))
        with (
            file.acquire_lock(fixture.store),
            pytest.raises(AlternativesError, match="alternative-child-intent-mismatch"),
        ):
            authority.validate(
                state_file=file, store=fixture.store, plan=plan, now=datetime.now(UTC)
            )
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


@pytest.mark.parametrize("when", ["before-selection", "after-review"])
def test_member_calibration_never_changes_its_selection_boundary(tmp_path: Path, when: str) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    before = _protected_source(fixture)
    with parent.acquire_lock():
        state = _selected_state(state, child)
        parent.write(state)
        file = parent.ensure_child(state, state.members[0], fixture.store, cost=cost)
        if when == "after-review":
            parent.ensure_child(
                parent.load(fixture.store), state.members[1], fixture.store, cost=cost
            )
            parent.write(replace_state(parent.load(fixture.store), phase="review"))
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        assert state.selected_at is not None
        now = (
            state.selected_at - timedelta(microseconds=1)
            if when == "before-selection"
            else datetime.now(UTC)
        )
        plan = _plan(state, state.members[0], "calibration", now=now)
        code = "alternative-calibration-" + (
            "precedes-selection" if when == "before-selection" else "phase-mismatch"
        )
        with file.acquire_lock(fixture.store), pytest.raises(AlternativesError, match=code):
            authority.validate(
                state_file=file, store=fixture.store, plan=plan, now=datetime.now(UTC)
            )
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


def test_source_replacement_cannot_reuse_an_old_family_profile(tmp_path: Path) -> None:
    fixture, parent, state, cost, _ = _family(tmp_path)
    trace = json.loads(FIXTURE.read_text())
    trace["inferences"][0]["request"]["input"][1]["content"] = "Different valid source context."
    path = tmp_path / "different-trace.json"
    path.write_text(json.dumps(trace))
    replacement = extract_inference(
        path, inference_call_id="synthetic-ac-001", case_path=tmp_path / "replacement"
    )
    for source in replacement.root.rglob("*"):
        if source.is_file():
            destination = state.profile.case_path / source.relative_to(replacement.root)
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes(source.read_bytes())
            destination.chmod(source.stat().st_mode & 0o777)
    # The replacement is internally consistent; only its binding to the old family is stale.
    assert CaseWorkspace.open(state.profile.case_path).load().digest != fixture.evidence.digest
    before = _protected_source(fixture)
    with (
        parent.acquire_lock(),
        pytest.raises(AlternativesError, match="alternative-source-changed"),
    ):
        FamilyAuthority(parent, fixture.store, cost=cost)
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


def test_final_plan_does_not_open_confirmation_from_selected_calibration(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    before = _protected_source(fixture)
    with parent.acquire_lock():
        state = _selected_state(state, child)
        parent.write(state)
        file = parent.ensure_child(state, state.members[0], fixture.store, cost=cost)
        authority = FamilyAuthority(parent, fixture.store, cost=cost)
        plan = _plan(state, state.members[0], "confirmation", now=datetime.now(UTC))
        with (
            file.acquire_lock(fixture.store),
            pytest.raises(AlternativesError, match="alternative-confirmation-phase-mismatch"),
        ):
            authority.validate(
                state_file=file, store=fixture.store, plan=plan, now=datetime.now(UTC)
            )
    assert fixture.runner.attempts == []
    assert _protected_source(fixture) == before


def test_reviewed_member_must_keep_the_exact_frozen_final_plan(tmp_path: Path) -> None:
    fixture, parent, state, cost, child = _family(tmp_path)
    before = _protected_source(fixture)
    with parent.acquire_lock():
        state, authority, files = _selected_family(fixture, parent, state, cost, child, members=1)
        plan = state.confirmation_plans[0]
        changed = SamplingBlockPlan.model_validate_json(
            plan.model_copy(
                update={"frozen_at": plan.frozen_at + timedelta(microseconds=1)}
            ).model_dump_json()
        )
        with (
            files[0].acquire_lock(fixture.store),
            pytest.raises(AlternativesError, match="alternative-confirmation-plan-mismatch"),
        ):
            authority.validate(
                state_file=files[0], store=fixture.store, plan=changed, now=datetime.now(UTC)
            )
    assert len(fixture.runner.attempts) == 6
    assert _protected_source(fixture) == before
