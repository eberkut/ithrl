"""Four-cell collection uses neutral calibration and one reviewed fresh holdout."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, Self, cast, override

import pytest

from ithrl.execution import ResourceLimits
from ithrl.interactions.contracts import InteractionError, InteractionState
from ithrl.interactions.engine import _Campaign, create_interaction_run, prepare_interaction
from ithrl.interactions.results import InteractionEvidence, load_interaction_result
from ithrl.interactions.storage import InteractionStateFile
from ithrl.observations import ObservationStore
from ithrl.runner import PreparedAttempt
from native_support.interaction import campaign, run
from storage_support import change_observation_facts


def test_archived_collection_reuses_evidence_without_republishing_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.members[0]
        plan = owner.calibration_plan(child)
        first = asyncio.run(owner.collect(child, plan))
        before = tuple(fixture.runner.attempts)
        snapshots = 0
        snapshot = owner.snapshot

        def counted_snapshot() -> InteractionEvidence:
            nonlocal snapshots
            snapshots += 1
            return snapshot()

        monkeypatch.setattr(owner, "snapshot", counted_snapshot)
        reused = asyncio.run(owner.collect(child, plan))
        assert reused.evidence == first.evidence
        assert tuple(fixture.runner.attempts) == before
        assert snapshots == 0


@pytest.mark.parametrize("failure", [False, True])
def test_injected_clock_also_dates_recorded_observations_without_global_patching(
    tmp_path: Path, failure: bool
) -> None:
    future = datetime.now(UTC) + timedelta(days=1)

    def clock() -> datetime:
        return future

    fixture, _, parent = campaign(tmp_path, clock=clock)
    fixture.runner.fail = failure
    result = run(fixture, parent, clock=clock)
    assert result.state.phase == ("calibration" if failure else "review")
    assert result.state.refusal == ("ineligible-block" if failure else None)
    assert all(child.pending is None for child in result.runs)
    observations = [item.observation for block in result.blocks for item in block.attempts]
    assert len(observations) == (1 if failure else 12)
    assert all(observation.recorded_at == future for observation in observations)


@pytest.mark.parametrize("accounting_available", [False, True])
@pytest.mark.parametrize("error_type", [ValueError, RuntimeError])
@pytest.mark.parametrize("execution_stopped", [False, True])
def test_post_execution_report_failure_preserves_durable_or_unknown_accounting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    accounting_available: bool,
    error_type: type[Exception],
    execution_stopped: bool,
) -> None:
    from unittest.mock import Mock

    import typer

    from ithrl.cli.interactions import _execute
    from ithrl.cli.output import ExitCode, OutputFormat
    from ithrl.runner import RunResult
    from native_support.comparison import CountedFixtureRunner

    class RecordedCalls(CountedFixtureRunner):
        @override
        async def run(
            self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
        ) -> RunResult:
            result = await super().run(attempt, runtime_deadline=runtime_deadline)
            calls = attempt.execution_plan.capability.provider_calls_per_attempt
            return result.model_copy(
                update={
                    "provider": attempt.execution_plan.capability.provider,
                    "endpoint": attempt.execution_plan.capability.endpoint,
                    "accounting": result.accounting.model_copy(
                        update={
                            "provider_calls_started": calls,
                            "provider_calls_completed": calls,
                        }
                    ),
                }
            )

    fixture, profile, parent = campaign(tmp_path, runner=RecordedCalls())
    if execution_stopped:
        from ithrl.interactions.engine import run_interaction

        async def stopped_after_saving(**kwargs: Any) -> None:
            await run_interaction(**kwargs)
            raise InteractionError("interaction-execution-stopped")

        monkeypatch.setattr("ithrl.interactions.engine.run_interaction", stopped_after_saving)
    monkeypatch.setattr(
        "ithrl.interactions.results.interaction_report",
        Mock(side_effect=error_type("PRIVATE_REPORT_FAILURE")),
    )
    if not accounting_available:
        monkeypatch.setattr(
            "ithrl.families.results.family_usage",
            Mock(side_effect=RuntimeError("PRIVATE_ACCOUNTING_FAILURE")),
        )
    with pytest.raises(typer.Exit) as caught:
        _execute(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action="calibrate",
            output_format=OutputFormat.JSON,
        )
    assert caught.value.exit_code == (ExitCode.USAGE if execution_stopped else ExitCode.INTERNAL)
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["run_id"] == parent.path.parent.name
    assert report["provider_call_accounting"] == ("durable" if accounting_available else "unknown")
    assert "provider_calls" not in report
    assert "PRIVATE_" not in output
    assert str(tmp_path) not in output
    if accounting_available:
        assert report["error_code"] == (
            "interaction-execution-stopped"
            if execution_stopped
            else "interaction-report-unavailable"
        )
        assert (
            report["usage"]["actual_provider_calls"]
            == report["usage"]["charged_provider_calls"]
            == 12
        )
    else:
        assert report["error_code"] == "interaction-recovery-required"
    saved = load_interaction_result(profile.case_path / "results" / (report["run_id"] + ".json"))
    assert saved.state.phase == "review"
    assert len(fixture.runner.attempts) == 12


@pytest.mark.parametrize(
    ("pattern", "matches"),
    [
        ("joint", (3, 0, 0, 0)),
        ("redundancy", (3, 3, 3, 0)),
        ("flat", (3, 3, 3, 3)),
        ("zero", (0, 0, 0, 0)),
    ],
)
def test_calibration_accepts_three_eligible_observations_per_cell_regardless_of_rate(
    tmp_path: Path,
    pattern: Literal["joint", "redundancy", "flat", "zero"],
    matches: tuple[int, ...],
) -> None:
    fixture, _, state = campaign(tmp_path, pattern=pattern)
    reviewed = run(fixture, state)

    assert reviewed.state.phase == "review"
    assert reviewed.state.refusal is None
    assert len(fixture.runner.attempts) == 12
    assert all(attempt.phase == "calibration" for attempt in fixture.runner.attempts)
    counts = tuple(
        counts
        for block in reviewed.blocks
        for counts in (block.original_counts, block.candidate_counts)
    )
    assert tuple(count.matches for count in counts) == matches
    assert tuple(count.valid for count in counts) == (3, 3, 3, 3)
    assert reviewed.confirmation().confirmed is None
    assert reviewed.confirmation().estimate is None
    assert reviewed.confirmation().lower_bound is None


@pytest.mark.parametrize(("pattern", "estimate"), [("joint", 1.0), ("redundancy", -1.0)])
def test_reviewed_complete_fresh_family_confirms_the_prespecified_direction(
    tmp_path: Path, pattern: Literal["joint", "redundancy"], estimate: float
) -> None:
    # Thirteen per cell confirms this deterministic contrast at the fixed 0.1 threshold.
    fixture, profile, state = campaign(tmp_path, pattern=pattern, samples=13)
    assert run(fixture, state).state.phase == "review"
    before = len(fixture.runner.attempts)
    resumed = run(fixture, InteractionStateFile.open(state.path.parent), "resume")
    assert resumed.state.phase == "review"
    assert len(fixture.runner.attempts) == before

    completed = run(fixture, InteractionStateFile.open(state.path.parent), "confirm")
    assert completed.state.phase == "complete"
    assert completed.confirmation().confirmed is True
    assert completed.confirmation().estimate == estimate
    # Analytic all/zero-success Clopper-Pearson endpoints, independent of SciPy.
    assert completed.confirmation().lower_bound == pytest.approx(3 * (0.05 / 4) ** (1 / 13) - 2)
    assert len(fixture.runner.attempts) == 64
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == 64
    assert sum(attempt.phase == "confirmation" for attempt in fixture.runner.attempts) == 52
    finals = [block for block in completed.blocks if block.plan.role == "confirmation"]
    assert tuple(
        counts.valid
        for block in finals
        for counts in (block.original_counts, block.candidate_counts)
    ) == (13, 13, 13, 13)
    final_ids = {item.observation.observation_id for block in finals for item in block.attempts}
    calibration_ids = {
        item.observation.observation_id
        for block in completed.blocks
        if block.plan.role == "calibration"
        for item in block.attempts
    }
    assert final_ids.isdisjoint(calibration_ids)
    assert completed.state.confirmation_opened_at is not None
    assert all(block.plan.frozen_at == completed.state.confirmation_opened_at for block in finals)
    saved = load_interaction_result(
        profile.case_path / "results" / f"{completed.state.run_id}.json",
        case_evidence=fixture.evidence,
    )
    assert saved == completed


def test_actual_attempts_deliver_the_frozen_four_cells_with_identical_background(
    tmp_path: Path,
) -> None:
    fixture, profile, state = campaign(tmp_path, common_omissions=True, paragraph_background=True)
    before = fixture.evidence.request
    assert run(fixture, state).state.phase == "review"
    completed = run(fixture, state, "confirm")
    expected = {cell.candidate.digest: cell for cell in profile.cells}
    assert set(expected) == {attempt.candidate.digest for attempt in fixture.runner.attempts}
    assert Counter(
        attempt.candidate.digest for attempt in fixture.runner.attempts
    ) == dict.fromkeys(expected, 10)
    for child in completed.state.members:
        attempts = [
            attempt
            for attempt in fixture.runner.attempts
            if attempt.candidate.digest in (child.reference.digest, child.candidate.digest)
        ]
        assert all(
            attempt.candidate == (child.reference if attempt.arm == "baseline" else child.candidate)
            for attempt in attempts
        )
    for attempt in fixture.runner.attempts:
        assert attempt.candidate.mutation == profile.configuration.background
        assert set(profile.configuration.common_removed_context_ids) <= set(
            attempt.candidate.removed_context_ids
        )
        delivered = fixture.evidence.materialize(
            attempt.candidate.removed_context_ids, mutation=attempt.candidate.mutation
        )
        assert delivered["tools"] == before["tools"]
        assert delivered["model"] == before["model"]
    assert fixture.evidence.request == before
    from ithrl.interactions.results import interaction_report

    report = interaction_report(completed, cell="10")
    assert report["common_omissions"] == len(profile.configuration.common_removed_context_ids) == 1
    assert report["background_edit"] == "paragraph-removal"
    assert [cell["cell"] for cell in report["cells"]] == ["10"]
    rendered = json.dumps(report)
    assert all(node.id not in rendered for node in fixture.evidence.context.nodes)


def test_confirm_before_review_refuses_without_attempts(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path)
    with pytest.raises(InteractionError, match="interaction-calibration-review-required"):
        run(fixture, state, "confirm")
    before = state.path.read_bytes()
    with state.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        with pytest.raises(InteractionError, match="interaction-calibration-review-required"):
            owned.open_confirmation()
    assert state.path.read_bytes() == before
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("fault", ["missing-calibration", "unarchived-calibration"])
def test_review_rechecks_saved_child_calibration_before_committing_confirmation(
    tmp_path: Path, fault: str
) -> None:
    from ithrl.run_state import SampledRunState

    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    before = parent.path.read_bytes()
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        file = owned.child(owned.state.members[0])
        with file.acquire_lock(fixture.store, recover_store=False):
            payload = json.loads(file.path.read_text())
            if fault == "missing-calibration":
                payload["blocks"] = []
            else:
                payload["blocks"][0]["archived"] = False
            altered = SampledRunState.model_validate_json(json.dumps(payload))
            file.path.write_text(altered.model_dump_json())
        reason = (
            "interaction-orphan-observations"
            if fault == "missing-calibration"
            else "interaction-calibration-review-required"
        )
        with pytest.raises(InteractionError, match=reason):
            owned.open_confirmation()
    assert parent.path.read_bytes() == before
    assert len(fixture.runner.attempts) == 12


def test_confirmation_refuses_a_child_bound_to_a_different_checkpoint_before_dispatch(
    tmp_path: Path,
) -> None:
    from ithrl.run_state import SampledFinalSelection, SampledRunState

    fixture, _, parent = campaign(tmp_path)
    assert run(fixture, parent).state.phase == "review"
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        owned.open_confirmation()
        child, plan = owned.state.members[0], owned.state.confirmation_plans[0]
        file = owned.child(child)
        with file.acquire_lock(fixture.store, recover_store=False):
            payload = json.loads(file.path.read_text())
            payload["selection"] = SampledFinalSelection(
                checkpoint_digest="f" * 64, selected_at=owned.state.selected_at, plan=plan
            ).model_dump(mode="json")
            altered = SampledRunState.model_validate_json(json.dumps(payload))
            file.path.write_text(altered.model_dump_json())
        import asyncio

        with pytest.raises(InteractionError, match="interaction-child-selection-mismatch"):
            asyncio.run(owned.confirm())
    assert len(fixture.runner.attempts) == 12


@pytest.mark.parametrize("failure", ["fail", "model_drift"])
@pytest.mark.parametrize("phase", ["calibration", "confirmation"])
def test_ineligible_attempts_receive_no_behavioral_credit_or_further_dispatch(
    tmp_path: Path, failure: str, phase: str
) -> None:
    fixture, _, state = campaign(tmp_path)
    before = 0
    if phase == "confirmation":
        assert run(fixture, state).state.phase == "review"
        before = len(fixture.runner.attempts)
    setattr(fixture.runner, failure, True)
    result = run(fixture, state, "confirm" if phase == "confirmation" else "calibrate")
    assert result.state.phase == phase
    assert result.state.refusal == "ineligible-block"
    assert len(fixture.runner.attempts) == before + 1
    block = next(
        block for block in result.blocks if block.plan.role == phase and not block.eligible
    )
    assert not block.eligible
    assert block.original_counts.valid + block.candidate_counts.valid == 0
    assert block.original_counts.matches + block.candidate_counts.matches == 0
    assert block.original_counts.runner_errors + block.candidate_counts.runner_errors == 1
    if failure == "model_drift":
        assert block.attempts[0].observation.attempt_evidence.reason_code == "model-mismatch"
    assert result.confirmation().confirmed is None
    assert result.confirmation().estimate is None
    assert result.confirmation().lower_bound is None
    resumed = run(fixture, state, "resume")
    assert resumed.state.refusal == "ineligible-block"
    assert len(fixture.runner.attempts) == before + 1


def test_complete_counts_with_no_directional_evidence_remain_unresolved(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path, pattern="flat")
    assert run(fixture, state).state.phase == "review"
    result = run(fixture, state, "confirm")
    assert result.state.phase == "complete"
    assert result.confirmation().confirmed is False
    assert result.confirmation().estimate == 0


def test_insufficient_complete_budget_refuses_before_dispatch(tmp_path: Path) -> None:
    fixture, profile, _ = campaign(tmp_path)
    limits = profile.configuration.limits.model_copy(update={"max_wall_time_seconds": 39})
    bounded = profile.model_copy(
        update={"configuration": profile.configuration.model_copy(update={"limits": limits})}
    )
    with pytest.raises(InteractionError, match="interaction-time-budget-insufficient"):
        prepare_interaction(fixture.evidence, fixture.prepared, bounded)
    assert fixture.runner.attempts == []


def test_parent_admission_reserves_both_children_and_all_future_pacing(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path, wall_seconds=200, pacing_seconds=2)
    with state.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        child = owned.child(owned.state.members[0])
        plan = owned.calibration_plan(owned.state.members[0])
        # Forty attempts plus 39 two-second pauses consume 118 seconds.
        # This is the entire family, rather than only the current six-attempt block.
        with child.acquire_lock(fixture.store):
            for elapsed, expected in ((82, None), (83, "interaction-wall-time-budget")):
                assert (
                    owned.authority.admit(
                        state_file=child,
                        store=fixture.store,
                        plan=plan,
                        now=owned.state.started_at + timedelta(seconds=elapsed),
                        remaining_attempts=6,
                        attempt_cost=owned.cost,
                    ).refusal
                    == expected
                )
    assert fixture.runner.attempts == []


def test_global_pacing_covers_child_and_review_boundaries_without_real_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = datetime.now(UTC)
    waits: list[float] = []

    class FrozenTime(datetime):
        @classmethod
        @override
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(current.timestamp(), tz)

    async def advance(seconds: float) -> None:
        nonlocal current
        waits.append(seconds)
        current += timedelta(seconds=seconds)

    monkeypatch.setattr("ithrl.observations.datetime", FrozenTime)
    monkeypatch.setattr("ithrl.sampling.asyncio.sleep", advance)
    fixture, _, state = campaign(tmp_path, pacing_seconds=2, clock=lambda: current)
    reviewed = run(fixture, state, clock=lambda: current)
    assert reviewed.state.phase == "review"
    completed = run(fixture, state, "confirm", clock=lambda: current)
    assert completed.state.phase == "complete"
    attempts = sorted(
        (attempt.observation for block in completed.blocks for attempt in block.attempts),
        key=lambda observation: observation.recorded_at,
    )
    assert len(attempts) == 40
    assert waits == [2] * 39
    assert all(
        later.recorded_at - earlier.recorded_at == timedelta(seconds=2)
        for earlier, later in pairwise(attempts)
    )
    assert completed.recorded_at - completed.state.started_at == timedelta(seconds=78)


@pytest.mark.parametrize("phase", ["calibration", "review"])
def test_elapsed_parent_budget_includes_waiting_for_review(tmp_path: Path, phase: str) -> None:
    fixture, _, state = campaign(tmp_path)
    with state.acquire_lock():
        initial = state.load(fixture.store)
    if phase == "review":
        assert run(fixture, state).state.phase == "review"
    before = len(fixture.runner.attempts)
    result = run(
        fixture,
        state,
        "confirm" if phase == "review" else "resume",
        clock=lambda: initial.started_at + timedelta(seconds=1001),
    )
    assert result.state.refusal == "wall-time-budget"
    assert len(fixture.runner.attempts) == before
    assert result.confirmation().confirmed is None


def test_clock_rollback_cannot_open_confirmation_before_calibration(tmp_path: Path) -> None:
    fixture, _, state = campaign(tmp_path)
    reviewed = run(fixture, state)
    before = state.path.read_bytes()
    count = len(fixture.runner.attempts)
    with state.acquire_lock():
        owned = _Campaign(
            fixture.evidence,
            fixture.prepared,
            state,
            fixture.store,
            lambda: reviewed.state.started_at + timedelta(microseconds=1),
        )
        with pytest.raises(InteractionError, match="interaction-clock-precedes-progress"):
            owned.open_confirmation()
    assert state.path.read_bytes() == before
    assert len(fixture.runner.attempts) == count
    assert run(fixture, state, "confirm").state.phase == "complete"


def test_terminal_resume_returns_identical_published_evidence_without_replay(
    tmp_path: Path,
) -> None:
    fixture, profile, state = campaign(tmp_path)
    run(fixture, state)
    completed = run(fixture, state, "confirm")
    result_path = profile.case_path / "results" / f"{completed.state.run_id}.json"
    published = result_path.read_bytes()
    attempts = len(fixture.runner.attempts)
    for action in ("resume", "confirm"):
        assert (
            run(fixture, state, action, clock=lambda: completed.recorded_at + timedelta(days=2))
            == completed
        )
        assert result_path.read_bytes() == published
    assert len(fixture.runner.attempts) == attempts

    observation = completed.blocks[-1].attempts[-1].observation
    change_observation_facts(fixture.store.path, observation, change_outcome=True)
    with pytest.raises(InteractionError, match="interaction-terminal-evidence-changed"):
        run(fixture, state, "resume")
    change_observation_facts(fixture.store.path, observation, change_outcome=False)
    with pytest.raises(InteractionError, match="interaction-terminal-evidence-changed"):
        run(fixture, state, "confirm")
    assert len(fixture.runner.attempts) == attempts


def test_creation_and_campaign_admission_reconstruct_each_input_once_without_cross_call_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.interactions.engine as engine

    fixture, profile, _ = campaign(tmp_path)
    materialize = engine.candidate_materialization
    observed: list[str] = []

    def counted(*args: Any, **kwargs: Any) -> str:
        candidate = args[2]
        observed.append(candidate.digest)
        return materialize(*args, **kwargs)

    monkeypatch.setattr(engine, "candidate_materialization", counted)
    state = create_interaction_run(
        case_path=profile.case_path,
        evidence=fixture.evidence,
        prepared=fixture.prepared,
        profile=profile,
        store=fixture.store,
    )
    expected = [profile.original.digest, *(cell.candidate.digest for cell in profile.cells)]
    assert observed == expected
    with state.acquire_lock():
        _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        assert observed == expected * 2
        _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        assert observed == expected * 3
    assert fixture.runner.attempts == []


def test_current_execution_limits_must_match_the_frozen_profile_before_reconstruction(
    tmp_path: Path,
) -> None:
    fixture, profile, _ = campaign(tmp_path)
    changed = replace(fixture.prepared, resource_limits=ResourceLimits(max_wall_time_seconds=2))
    admissions = len(fixture.runner.admissions)
    with pytest.raises(InteractionError, match="interaction-current-execution-mismatch"):
        prepare_interaction(fixture.evidence, changed, profile)
    assert len(fixture.runner.admissions) == admissions
    assert fixture.runner.attempts == []


def test_run_creation_cannot_publish_the_frozen_case_under_another_location(tmp_path: Path) -> None:
    fixture, profile, _ = campaign(tmp_path)
    paths = set(profile.case_path.rglob("*"))
    with pytest.raises(InteractionError, match="interaction-case-location-mismatch"):
        create_interaction_run(
            case_path=tmp_path / "other-case",
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            profile=profile,
            store=fixture.store,
        )
    assert not (tmp_path / "other-case").exists()
    assert set(profile.case_path.rglob("*")) == paths
    assert fixture.runner.attempts == []


def test_live_continuation_refuses_changed_materialization_metadata_before_dispatch(
    tmp_path: Path,
) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
        payload = state.model_dump(mode="json")
        payload["members"][0]["reference_materialization_digest"] = "f" * 64
        parent.write(InteractionState.model_validate_json(json.dumps(payload)))
    before = parent.path.read_bytes()
    with pytest.raises(InteractionError, match="interaction-current-materialization-mismatch"):
        run(fixture, parent, "resume")
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_unsupported_programmatic_action_cannot_open_or_change_a_campaign(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    before = parent.path.read_bytes()
    with pytest.raises(InteractionError, match="interaction-action-invalid"):
        run(fixture, parent, cast(Literal["calibrate", "confirm", "resume"], "restart"))
    assert parent.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_native_reconstruction_that_collapses_cells_is_refused_without_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unit.test_interaction_native_materialization import _files, _setup

    runner, prepared, profile, evidence, _, _, before = _setup(tmp_path, "codex")

    def collapsed(_attempt: PreparedAttempt) -> str:
        return "f" * 64

    monkeypatch.setattr(runner, "candidate_materialization_digest", collapsed)
    with pytest.raises(InteractionError, match="interaction-materialization-collision"):
        prepare_interaction(evidence, prepared, profile)
    assert _files(tmp_path) == before


def test_child_disappearing_after_parent_validation_never_reinitializes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, parent = campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.members[0]
        file = owner.child(child)
        load = parent.load

        def lose_child(store: ObservationStore) -> InteractionState:
            state = load(store)
            file.path.unlink()
            return state

        monkeypatch.setattr(parent, "load", lose_child)
        with pytest.raises(InteractionError, match="interaction-initialized-child-missing"):
            owner.child(child)
        assert not file.path.exists()
    assert not fixture.runner.attempts
