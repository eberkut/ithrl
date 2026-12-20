"""Dedicated family collection reuses durable dispatch without legacy verdicts."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, Self, override

import pytest

import ithrl.observations as observations
import ithrl.sampling as sampling
from ithrl.context import content_digest
from ithrl.experiment import SampledFamilyCollectionPlan
from ithrl.mutation import ContextSelection
from ithrl.observations import (
    Observation,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    SamplingBudgetAllowance,
    sampling_schedule,
)
from ithrl.run_state import (
    FamilyAdmission,
    RunStateError,
    SampledFinalSelection,
    SampledRunStateFile,
    SamplingBudgetApproval,
)
from ithrl.runner import prepare_candidate
from ithrl.sampling import collect_sampling_block
from native_support.comparison import _fixture


def _procedure(
    mode: Literal["discovery", "member"] = "discovery", *, freshness_seconds: int = 600
) -> SampledFamilyCollectionPlan:
    three = {"required_valid": 3, "max_attempts": 3}
    one = {"required_valid": 1, "max_attempts": 1}
    return SampledFamilyCollectionPlan.model_validate(
        {
            "family_digest": "a" * 64,
            "slot": "discovery" if mode == "discovery" else "member-1",
            "mode": mode,
            "calibration": {
                "original": three,
                "candidate": three
                if mode == "member"
                else {"required_valid": 0, "max_attempts": 0},
            },
            "search": {"original": three, "candidate": three},
            "confirmation": {"original": one, "candidate": one},
            "freshness_seconds": freshness_seconds,
        }
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("absent-arm", "absent family arm"),
        ("slot", "slot differs from its run mode"),
        ("background-binding", "preserve its frozen background"),
        ("calibration", "fixed three-observation arms"),
        ("search", "three observations in each arm"),
        ("confirmation", "no replacement attempts"),
        ("background-kind", "one frozen paragraph removal"),
    ],
)
def test_family_policy_refuses_incoherent_collection_targets(change: str, message: str) -> None:
    from ithrl.mutation import TextAppend, TextMutation

    payload = _procedure().model_dump()
    append = TextMutation(
        edits=(
            TextAppend(
                context_id="prior",
                content_index=0,
                original_text_digest="a" * 64,
                text="extra",
            ),
        )
    )
    if change == "absent-arm":
        payload["calibration"]["candidate"]["max_attempts"] = 1
    elif change == "slot":
        payload["slot"] = "member-1"
    elif change == "background-binding":
        payload.update(
            mode="member",
            slot="cells-1",
            cell_pair=("11", "10"),
            reference=ContextSelection(mutation=append).model_dump(),
        )
    elif change == "background-kind":
        payload["background"] = append.model_dump()
    elif change == "confirmation":
        payload["confirmation"]["original"]["max_attempts"] = 2
    else:
        payload[change]["original"] = {"required_valid": 2, "max_attempts": 2}
    with pytest.raises(ValueError, match=message):
        SampledFamilyCollectionPlan.model_validate(payload)


class ParentAuthority:
    """A trusted test parent checks its owned child before admitting any work."""

    def __init__(self, state: SampledRunStateFile, procedure: SampledFamilyCollectionPlan) -> None:
        self.state = state
        self.procedure = procedure
        self.owned = True
        self.refuse_at: int | None = None
        self.admissions = 0
        self.delay = 0.0

    def validate(self, *, state_file: Any, store: Any, plan: Any, now: Any) -> None:
        if not self.owned or state_file.path != self.state.path:
            raise ValueError("parent does not own this child")
        assert state_file.load(store).family_collection == self.procedure
        assert plan.procedure == self.procedure
        assert now.tzinfo is not None

    def admit(self, **kwargs: Any) -> FamilyAdmission:
        self.validate(
            state_file=kwargs["state_file"],
            store=kwargs["store"],
            plan=kwargs["plan"],
            now=kwargs["now"],
        )
        self.admissions += 1
        if self.admissions == self.refuse_at:
            return FamilyAdmission("family-budget")
        return FamilyAdmission(pacing_delay_seconds=self.pacing_delay(now=kwargs["now"]))

    def pacing_delay(self, *, now: Any) -> float:
        assert now.tzinfo is not None
        return self.delay


def _family(
    tmp_path: Path,
    *,
    mode: Literal["discovery", "member"] = "discovery",
    wall_seconds: int = 1000,
    freshness_seconds: int = 600,
    inter_attempt_delay_seconds: int = 0,
    reference_path: str | None = None,
):
    fixture = _fixture(tmp_path)
    procedure = _procedure(mode, freshness_seconds=freshness_seconds)
    if reference_path is not None:
        node = next(node for node in fixture.evidence.context.nodes if node.path == reference_path)
        procedure = SampledFamilyCollectionPlan.model_validate(
            {
                **procedure.model_dump(),
                "slot": "cells-2",
                "cell_pair": ("01", "00"),
                "reference": ContextSelection(removed_context_ids=(node.id,)),
            }
        )
    identity = type(fixture.prepared.identity).model_validate(
        {**fixture.prepared.identity.model_dump(), "algorithm_digest": procedure.digest}
    )
    prepared = replace(fixture.prepared, identity=identity)
    reference = procedure.reference or ContextSelection()
    original = prepare_candidate(
        fixture.evidence,
        prepared.execution_plan,
        reference.removed_context_ids,
        mutation=reference.mutation,
    )
    candidate = prepare_candidate(fixture.evidence, prepared.execution_plan)
    started = datetime.now(UTC)
    run_id = f"family-{procedure.slot}"
    state = SampledRunStateFile.create(
        case_root=tmp_path / "case",
        run_id=run_id,
        store=fixture.store,
        started_at=started,
        original_identity=identity,
        original_candidate_digest=original.digest,
        provider_calls_per_attempt=0,
        family_collection=procedure,
        approval=SamplingBudgetApproval(
            approval_id="family-test",
            approved_at=started,
            allowance=SamplingBudgetAllowance(
                run_id=run_id,
                max_provider_calls=0,
                max_wall_time_seconds=wall_seconds,
                max_candidate_comparisons=9,
                confirmation_provider_calls=0,
                confirmation_runner_seconds=2,
                inter_attempt_delay_seconds=inter_attempt_delay_seconds,
            ),
        ),
    )
    authority = ParentAuthority(state, procedure)
    plan = SamplingBlockPlan(
        block_id="family-calibration",
        role="calibration",
        procedure=procedure,
        original_identity=identity,
        candidate_identity=identity,
        original_candidate_digest=original.digest,
        candidate_digest=candidate.digest,
        frozen_at=started,
        schedule_seed=1,
        schedule=("baseline",) * 3 if mode == "discovery" else sampling_schedule(3, 3, 1),
        provider_calls_per_attempt=0,
    )
    return fixture, prepared, state, authority, plan


def _collect(fixture: Any, prepared: Any, state: Any, plan: Any, authority: Any, **kwargs: Any):
    return asyncio.run(
        collect_sampling_block(
            evidence=fixture.evidence,
            original=prepared,
            candidate=prepared,
            removed_context_ids=(),
            plan=plan,
            state_file=state,
            store=fixture.store,
            family_authority=authority,
            **kwargs,
        )
    )


def test_initial_family_calibration_collects_exactly_three_original_observations(
    tmp_path: Path,
) -> None:
    fixture, prepared, state, authority, plan = _family(tmp_path)
    result = _collect(fixture, prepared, state, plan, authority)

    assert result.complete
    assert result.evidence.original_counts.valid == 3
    assert result.evidence.candidate_counts.valid == 0
    assert result.evidence.point_difference is None
    assert len(fixture.runner.attempts) == 3
    assert all(attempt.arm == "baseline" for attempt in fixture.runner.attempts)
    assert result.usage.charged_provider_calls == 0


def test_family_cell_reference_is_materialized_instead_of_the_full_original(tmp_path: Path) -> None:
    fixture, prepared, state, authority, plan = _family(
        tmp_path, mode="member", reference_path="/input/0"
    )

    result = _collect(fixture, prepared, state, plan, authority)

    assert result.complete
    assert result.evidence.original_counts.valid == result.evidence.candidate_counts.valid == 3
    assert result.evidence.original_counts.matches == 0
    assert result.evidence.candidate_counts.matches == 3
    assert isinstance(plan.procedure, SampledFamilyCollectionPlan)
    assert plan.procedure.reference is not None
    for attempt in fixture.runner.attempts:
        expected = plan.procedure.reference.removed_context_ids if attempt.arm == "baseline" else ()
        assert attempt.candidate.removed_context_ids == expected


@pytest.mark.parametrize("failure", ["missing", "not-owned", "budget", "late-budget"])
def test_family_collection_refuses_without_parent_dispatch_authority(
    tmp_path: Path, failure: str
) -> None:
    fixture, prepared, state, authority, plan = _family(tmp_path)
    if failure in {"budget", "late-budget"}:
        authority.refuse_at = 1 if failure == "budget" else 2
        result = _collect(fixture, prepared, state, plan, authority)
        assert result.stop_reason == "family-budget"
    else:
        authority.owned = failure != "not-owned"
        with pytest.raises(ValueError, match="parent"):
            _collect(fixture, prepared, state, plan, None if failure == "missing" else authority)
    assert fixture.runner.attempts == []
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).blocks == ()


def test_parent_admission_is_rechecked_between_every_dispatch(tmp_path: Path) -> None:
    fixture, prepared, state, authority, plan = _family(tmp_path)
    authority.refuse_at = 3

    result = _collect(fixture, prepared, state, plan, authority)

    assert result.stop_reason == "family-budget"
    assert len(fixture.runner.attempts) == 1
    assert result.evidence.original_counts.valid == 1
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).pending is None


def test_parent_admission_runs_again_after_global_pacing_before_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, prepared, state, authority, plan = _family(tmp_path)
    authority.delay = 2.0
    authority.refuse_at = 2
    sleeps: list[float] = []

    async def record_wait(delay: float) -> None:
        sleeps.append(delay)
        assert state.load(fixture.store).pending is None

    monkeypatch.setattr("ithrl.sampling.asyncio.sleep", record_wait)
    result = _collect(fixture, prepared, state, plan, authority, clock=lambda: plan.frozen_at)

    assert result.stop_reason == "family-budget"
    assert sleeps == [2.0]
    assert fixture.runner.attempts == []
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).pending is None


@pytest.mark.parametrize("scope", ["child", "parent"])
def test_clock_slew_during_pacing_stops_before_a_new_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    fixture, prepared, state, authority, plan = _family(
        tmp_path, inter_attempt_delay_seconds=5 if scope == "child" else 0
    )
    current = plan.frozen_at
    latest: datetime | None = None
    recovered = False

    def progress(block: SamplingBlockEvidence) -> None:
        nonlocal latest
        if block.attempts:
            latest = block.attempts[-1].observation.recorded_at

    def parent_delay(*, now: datetime) -> float:
        return 0.0 if latest is None else max(0.0, 5 - (now - latest).total_seconds())

    async def wait(seconds: float) -> None:
        nonlocal current
        assert state.load(fixture.store).pending is None
        current += timedelta(seconds=seconds if recovered else seconds / 2)

    if scope == "parent":
        monkeypatch.setattr(authority, "pacing_delay", parent_delay)
    monkeypatch.setattr(sampling.asyncio, "sleep", wait)
    stopped = _collect(
        fixture, prepared, state, plan, authority, clock=lambda: current, on_progress=progress
    )
    assert stopped.stop_reason == "clock-precedes-progress"
    assert stopped.evidence.original_counts.valid == 1
    assert len(fixture.runner.attempts) == 1
    first = fixture.runner.attempts[0].attempt_id
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).pending is None
    assert latest is not None
    recovered = True
    current = latest + timedelta(seconds=5)
    completed = _collect(
        fixture, prepared, state, plan, authority, clock=lambda: current, on_progress=progress
    )
    assert completed.complete
    assert len(fixture.runner.attempts) == 3
    assert sum(attempt.attempt_id == first for attempt in fixture.runner.attempts) == 1
    times = [item.observation.recorded_at for item in completed.evidence.attempts]
    assert all((right - left).total_seconds() >= 5 for left, right in pairwise(times))


@pytest.mark.parametrize(("wall", "freshness"), [(18, 600), (1000, 19)])
def test_family_child_keeps_tight_admission_after_pacing_and_local_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wall: int, freshness: int
) -> None:
    fixture, prepared, state, authority, plan = _family(
        tmp_path, wall_seconds=wall, freshness_seconds=freshness, inter_attempt_delay_seconds=5
    )
    current = plan.frozen_at

    class ClockDateTime(datetime):
        @classmethod
        @override
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(current.timestamp(), tz)

    pauses: list[float] = []

    async def wait(seconds: float) -> None:
        nonlocal current
        assert state.load(fixture.store).pending is None
        pauses.append(seconds)
        current += timedelta(seconds=seconds)

    prepare_attempt = sampling._attempt
    preparations = 0

    def local_preparation(*args: Any, **kwargs: Any):
        nonlocal current, preparations
        preparations += 1
        if preparations == 4:
            current += timedelta(seconds=6)
        return prepare_attempt(*args, **kwargs)

    monkeypatch.setattr(observations, "datetime", ClockDateTime)
    monkeypatch.setattr(sampling.asyncio, "sleep", wait)
    monkeypatch.setattr(sampling, "_attempt", local_preparation)
    result = _collect(fixture, prepared, state, plan, authority, clock=lambda: current)

    assert result.complete
    assert pauses == [5, 5]
    assert len(fixture.runner.attempts) == 3
    assert result.usage.wall_time_seconds == 16
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).pending is None


def test_unresolved_family_reservation_never_replays(tmp_path: Path) -> None:
    fixture, prepared, state, authority, plan = _family(tmp_path)
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        _collect(fixture, prepared, state, plan, authority)
    assert len(fixture.runner.attempts) == 1
    fixture.runner.power_loss = False

    result = _collect(fixture, prepared, state, plan, authority)

    assert result.stop_reason == "unresolved-dispatch"
    assert len(fixture.runner.attempts) == 1
    with state.acquire_lock(fixture.store):
        assert state.load(fixture.store).pending is not None


def test_member_selection_precedes_calibration_but_confirmation_follows_review(
    tmp_path: Path,
) -> None:
    fixture, prepared, state, authority, calibration = _family(tmp_path, mode="member")
    selected_at = calibration.frozen_at
    assert _collect(fixture, prepared, state, calibration, authority).complete
    opened_at = datetime.now(UTC) + timedelta(microseconds=1)
    holdout = content_digest(
        {"run_id": f"family-{authority.procedure.slot}", "role": "confirmation"}
    )
    confirmation = SamplingBlockPlan.model_validate(
        {
            **calibration.model_dump(),
            "block_id": f"confirmation-{holdout}",
            "role": "confirmation",
            "selected_at": selected_at,
            "frozen_at": opened_at,
            "schedule_seed": int(holdout[:16], 16),
            "schedule": sampling_schedule(1, 1, int(holdout[:16], 16)),
        }
    )
    selection = SampledFinalSelection(
        checkpoint_digest="b" * 64, selected_at=selected_at, plan=confirmation
    )
    with state.acquire_lock(fixture.store):
        state.archive_block(fixture.store)
        state.select_family_candidate(fixture.store, selection, authority=authority, now=opened_at)

    result = _collect(fixture, prepared, state, confirmation, authority)
    assert result.complete
    assert len(fixture.runner.attempts) == 8
    assert _collect(fixture, prepared, state, confirmation, authority).complete
    assert len(fixture.runner.attempts) == 8


def test_family_child_allowance_cannot_be_extended(tmp_path: Path) -> None:
    fixture, _prepared, state, _authority, _plan = _family(tmp_path)
    with state.acquire_lock(fixture.store):
        current = state.load(fixture.store)
        approval = SamplingBudgetApproval(
            approval_id="extra", approved_at=datetime.now(UTC), allowance=current.allowance
        )
        with pytest.raises(RunStateError, match="cannot be extended"):
            state.extend_budget(fixture.store, approval)


def _member_confirmation(tmp_path: Path):
    fixture, prepared, state, authority, calibration = _family(
        tmp_path, mode="member", wall_seconds=10
    )
    assert _collect(fixture, prepared, state, calibration, authority).complete
    opened_at = datetime.now(UTC) + timedelta(microseconds=1)
    holdout = content_digest({"run_id": "family-member-1", "role": "confirmation"})
    seed = int(holdout[:16], 16)
    plan = SamplingBlockPlan.model_validate(
        {
            **calibration.model_dump(),
            "block_id": f"confirmation-{holdout}",
            "role": "confirmation",
            "selected_at": calibration.frozen_at,
            "frozen_at": opened_at,
            "schedule_seed": seed,
            "schedule": sampling_schedule(1, 1, seed),
        }
    )
    with state.acquire_lock(fixture.store):
        state.archive_block(fixture.store)
        state.select_family_candidate(
            fixture.store,
            SampledFinalSelection(
                checkpoint_digest="b" * 64,
                selected_at=calibration.frozen_at,
                plan=plan,
            ),
            authority=authority,
            now=opened_at,
        )
    return fixture, prepared, state, authority, plan


@pytest.mark.parametrize("publication", ["before-reconcile", "before-archive"])
def test_delayed_resume_finalizes_recorded_family_holdout_without_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, publication: str
) -> None:
    fixture, prepared, state, authority, plan = _member_confirmation(tmp_path)
    reconcile = SampledRunStateFile.reconcile

    def interrupt_reconcile(self: Any, store: Any, **kwargs: Any):
        current = self.load(store)
        if (
            current.pending is not None
            and current.pending.block_id == plan.block_id
            and current.pending.schedule_position == len(plan.schedule) - 1
        ):
            raise SystemExit("recorded before reconciliation")
        return reconcile(self, store, **kwargs)

    def interrupt_complete(block: Any) -> None:
        if block.complete:
            raise SystemExit("reconciled before archiving")

    with monkeypatch.context() as interrupted:
        if publication == "before-reconcile":
            interrupted.setattr(SampledRunStateFile, "reconcile", interrupt_reconcile)
        with pytest.raises(SystemExit, match="before"):
            _collect(
                fixture,
                prepared,
                state,
                plan,
                authority,
                on_progress=interrupt_complete,
            )
    assert len(fixture.runner.attempts) == 8
    with state.acquire_lock(fixture.store):
        current = state.load(fixture.store)
        assert not current.blocks[-1].archived
        assert (current.pending is not None) == (publication == "before-reconcile")

    reopened = SampledRunStateFile.open(state.path)
    authority.admissions = 0
    authority.refuse_at = 1
    resumed = _collect(
        fixture,
        prepared,
        reopened,
        plan,
        authority,
        clock=lambda: plan.expires_at + timedelta(seconds=1000),
    )

    assert resumed.complete
    assert resumed.evidence.plan == plan
    assert resumed.evidence.original_counts.valid == resumed.evidence.candidate_counts.valid == 1
    assert resumed.usage.wall_time_seconds > 10
    assert authority.admissions == 0
    assert len(fixture.runner.attempts) == 8
    with reopened.acquire_lock(fixture.store):
        current = reopened.load(fixture.store)
        assert current.pending is None
        assert len(current.blocks[-1].observations) == 2


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("freshness", "ineligible-prior-block"),
        ("unsafe", "ineligible-prior-block"),
        ("wall-time", "wall-time-exhausted"),
    ],
)
def test_delayed_family_completion_does_not_promote_late_or_unsafe_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, reason: str
) -> None:
    fixture, prepared, state, authority, plan = _member_confirmation(tmp_path)
    serialize = observations._to_row
    reconcile = SampledRunStateFile.reconcile
    recorded = 0
    selected_at = plan.selected_at
    assert selected_at is not None

    def serialize_observation(observation: Observation):
        nonlocal recorded
        recorded += 1
        if recorded == len(plan.schedule):
            if fault == "unsafe":
                accounting = observation.attempt_evidence.accounting
                assert accounting is not None
                observation = observation.model_copy(
                    update={
                        "attempt_evidence": observation.attempt_evidence.model_copy(
                            update={
                                "accounting": accounting.model_copy(
                                    update={"source_store_effect": "may-change"}
                                )
                            }
                        )
                    }
                )
            else:
                recorded_at = (
                    plan.expires_at if fault == "freshness" else selected_at + timedelta(seconds=11)
                )
                observation = observation.model_copy(update={"recorded_at": recorded_at})
        return serialize(observation)

    def interrupt_reconcile(self: Any, store: Any, **kwargs: Any):
        if recorded == len(plan.schedule):
            raise SystemExit("recorded before reconciliation")
        return reconcile(self, store, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(observations, "_to_row", serialize_observation)
        interrupted.setattr(SampledRunStateFile, "reconcile", interrupt_reconcile)
        with pytest.raises(SystemExit, match="recorded"):
            _collect(fixture, prepared, state, plan, authority)

    reopened = SampledRunStateFile.open(state.path)
    result = _collect(
        fixture,
        prepared,
        reopened,
        plan,
        authority,
        clock=lambda: plan.expires_at + timedelta(seconds=1000),
    )

    assert not result.complete
    assert result.evidence.complete
    assert result.stop_reason == reason
    assert len(fixture.runner.attempts) == 8
    with reopened.acquire_lock(fixture.store):
        assert reopened.load(fixture.store).pending is None


@pytest.mark.parametrize(
    "dependency", ["runner/codex/transcript.py", "runner/validation.py", "reduce/search.py"]
)
def test_resumption_identity_covers_native_result_interpretation(
    monkeypatch: pytest.MonkeyPatch, dependency: str
) -> None:
    from ithrl.execution import implementation

    root = Path(implementation.__file__).parent.parent
    workflows = (root / "comparison", root / "fuzz", root / "families")
    baseline = [implementation.implementation_digest(workflow) for workflow in workflows]
    read = Path.read_bytes

    def changed(path: Path) -> bytes:
        data = read(path)
        return data + b"# changed" if path == root / dependency else data

    monkeypatch.setattr(Path, "read_bytes", changed)
    for workflow, original in zip(workflows, baseline, strict=True):
        assert implementation.implementation_digest(workflow) != original


def test_resumption_identity_refuses_missing_package(tmp_path: Path) -> None:
    from ithrl.execution.implementation import implementation_digest

    with pytest.raises(FileNotFoundError):
        implementation_digest(tmp_path / "missing")
