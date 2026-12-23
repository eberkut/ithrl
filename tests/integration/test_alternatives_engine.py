"""Alternative orchestration uses real private state and credential-free attempts."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.alternatives.contracts import (
    AlternativesError,
    AlternativesState,
)
from ithrl.alternatives.engine import (
    create_alternatives_run,
    prepare_alternatives,
    run_alternatives,
)
from ithrl.alternatives.results import AlternativesEvidence, load_alternatives_result
from ithrl.alternatives.storage import AlternativesStateFile
from native_support.alternatives import campaign as _campaign
from native_support.alternatives import run as _run
from storage_support import change_observation_facts


def test_archived_collection_reuses_evidence_without_republishing_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, parent = _campaign(tmp_path)
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.discovery
        plan = owner._plan(child, child.candidate, "calibration", "calibration-discovery")
        first = asyncio.run(owner.collect(child, child.candidate, plan))
        before = tuple(fixture.runner.attempts)
        snapshots = 0
        snapshot = owner.snapshot

        def counted_snapshot() -> AlternativesEvidence:
            nonlocal snapshots
            snapshots += 1
            return snapshot()

        monkeypatch.setattr(owner, "snapshot", counted_snapshot)
        reused = asyncio.run(owner.collect(child, child.candidate, plan))
        assert reused.evidence == first.evidence
        assert tuple(fixture.runner.attempts) == before
        assert snapshots == 0


def test_post_execution_report_failure_preserves_durable_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from unittest.mock import Mock

    import typer

    from ithrl.cli.alternatives import _execute
    from ithrl.cli.output import ExitCode, OutputFormat

    fixture, profile, parent = _campaign(tmp_path)
    monkeypatch.setattr(
        "ithrl.alternatives.results.alternatives_report",
        Mock(side_effect=ValueError("PRIVATE_REPORT_FAILURE")),
    )
    with pytest.raises(typer.Exit) as caught:
        _execute(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action="discover",
            output_format=OutputFormat.JSON,
        )
    assert caught.value.exit_code == ExitCode.INTERNAL
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["run_id"] == parent.path.parent.name
    assert report["provider_call_accounting"] == "durable"
    assert report["usage"]["charged_provider_calls"] == 0
    assert "provider_calls" not in report
    assert "PRIVATE_" not in output
    saved = load_alternatives_result(profile.case_path / "results" / (report["run_id"] + ".json"))
    assert saved.state.phase == "review"


def test_discovery_stops_for_review_and_fresh_complete_family_confirms(tmp_path: Path) -> None:
    # Two screens reach the first selection. The pivot opens the second branch.
    fixture, profile, state = _campaign(tmp_path, max_proposals=4, samples=7)
    before = fixture.evidence.digest
    discovery = _run(fixture, state)

    assert discovery.state.phase == "review"
    assert len(discovery.state.selected) == 2
    assert len(discovery.state.trials) <= profile.configuration.max_proposals
    assert sum(trial.sampled for trial in discovery.state.trials) <= 4
    assert {trial.proposal.branch for trial in discovery.state.trials} == {1, 2}
    assert all(discovery.member_preservation(index).confirmed is None for index in (1, 2))
    observed = len(fixture.runner.attempts)
    assert not any(attempt.phase == "confirmation" for attempt in fixture.runner.attempts)

    # Resume grants no authority to cross the explicit post-calibration gate.
    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    assert resumed.state.phase == "review"
    assert len(fixture.runner.attempts) == observed

    completed = _run(fixture, AlternativesStateFile.open(state.path.parent), "confirm")
    assert completed.state.phase == "complete"
    assert all(completed.member_preservation(index).confirmed is True for index in (1, 2))
    final = [attempt for attempt in fixture.runner.attempts if attempt.phase == "confirmation"]
    assert len(final) == 2 * (
        profile.configuration.original_samples + profile.configuration.candidate_samples
    )
    assert all(
        not attempt.candidate.removed_context_ids and attempt.candidate.mutation.is_empty
        for attempt in final
        if attempt.arm == "baseline"
    )
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == len(
        fixture.runner.attempts
    )
    assert fixture.evidence.digest == before

    count = len(fixture.runner.attempts)
    assert _run(fixture, state, "resume").state.phase == "complete"
    assert _run(fixture, state, "confirm").state.phase == "complete"
    assert len(fixture.runner.attempts) == count
    saved = load_alternatives_result(
        profile.case_path / "results" / f"{completed.state.run_id}.json",
        case_evidence=fixture.evidence,
    )
    assert saved.state == completed.state
    assert all(saved.member_preservation(index).confirmed is True for index in (1, 2))

    observation = completed.blocks[-1].attempts[-1].observation
    change_observation_facts(fixture.store.path, observation, change_outcome=True)
    with pytest.raises(AlternativesError, match="alternative-terminal-evidence-changed"):
        _run(fixture, state, "resume")
    change_observation_facts(fixture.store.path, observation, change_outcome=False)
    with pytest.raises(AlternativesError, match="alternative-terminal-evidence-changed"):
        _run(fixture, state, "confirm")
    assert len(fixture.runner.attempts) == count


def test_failed_initial_calibration_stops_without_search_or_selection(tmp_path: Path) -> None:
    fixture, _, state = _campaign(tmp_path, original_matches=False)
    result = _run(fixture, state)

    assert result.state.phase == "stopped"
    assert result.state.refusal == "alternatives-calibration-failed"
    assert result.state.trials == ()
    assert result.state.selected == ()
    assert len(fixture.runner.attempts) == 3
    assert all(
        attempt.phase == "calibration" and attempt.arm == "baseline"
        for attempt in fixture.runner.attempts
    )
    assert _run(fixture, state, "resume").state.phase == "stopped"
    assert len(fixture.runner.attempts) == 3


def test_confirm_before_review_refuses_without_attempts(tmp_path: Path) -> None:
    fixture, _, state = _campaign(tmp_path)
    with pytest.raises(AlternativesError, match="calibration-review-required"):
        _run(fixture, state, "confirm")
    assert fixture.runner.attempts == []


def test_clock_rollback_cannot_commit_confirmation_before_calibration(
    tmp_path: Path,
) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, state = _campaign(tmp_path)
    reviewed = _run(fixture, state)
    assert reviewed.state.selected_at is not None
    selected_at = reviewed.state.selected_at
    before = state.path.read_bytes()
    attempts = len(fixture.runner.attempts)
    with state.acquire_lock():
        campaign = _Campaign(
            fixture.evidence,
            fixture.prepared,
            state,
            fixture.store,
            lambda: selected_at + timedelta(microseconds=1),
        )
        with pytest.raises(AlternativesError, match="clock-precedes-progress"):
            campaign.open_confirmation()
    assert state.path.read_bytes() == before
    assert len(fixture.runner.attempts) == attempts
    assert _run(fixture, state, "confirm").state.phase == "complete"


def test_clock_rollback_cannot_commit_selection_before_discovery_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, state = _campaign(tmp_path)
    select = _Campaign.select

    def rolled_back(campaign: _Campaign) -> None:
        before = campaign.file.path.read_bytes()
        clock = campaign.clock
        campaign.clock = lambda: campaign.state.started_at
        try:
            with pytest.raises(AlternativesError, match="clock-precedes-progress"):
                select(campaign)
            assert campaign.file.path.read_bytes() == before
        finally:
            campaign.clock = clock
        raise SystemExit("selection clock rollback")

    monkeypatch.setattr(_Campaign, "select", rolled_back)
    with pytest.raises(SystemExit, match="selection clock rollback"):
        _run(fixture, state)
    before = len([attempt for attempt in fixture.runner.attempts if attempt.phase == "discovery"])
    monkeypatch.setattr(_Campaign, "select", select)
    reviewed = _run(fixture, state, "resume")
    assert reviewed.state.phase == "review"
    assert (
        len([attempt for attempt in fixture.runner.attempts if attempt.phase == "discovery"])
        == before
    )


@pytest.mark.parametrize("execution_error", [None, RuntimeError("execution"), SystemExit("loss")])
def test_snapshot_failure_preserves_the_primary_execution_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    execution_error: BaseException | None,
) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, state = _campaign(tmp_path)
    snapshot = _Campaign.snapshot
    executed = False
    failure = OSError("snapshot publication failed")

    async def discover(_campaign: _Campaign) -> None:
        nonlocal executed
        executed = True
        if execution_error is not None:
            raise execution_error

    def publish(campaign: _Campaign) -> AlternativesEvidence:
        if executed:
            raise failure
        return snapshot(campaign)

    monkeypatch.setattr(_Campaign, "discover", discover)
    monkeypatch.setattr(_Campaign, "snapshot", publish)
    expected = failure if execution_error is None else execution_error
    with pytest.raises(type(expected)) as stopped:
        _run(fixture, state)
    assert stopped.value is expected
    if execution_error is not None:
        assert stopped.value.__cause__ is failure


def test_insufficient_complete_budget_refuses_before_dispatch(tmp_path: Path) -> None:
    fixture, profile, _ = _campaign(tmp_path)
    limits = profile.configuration.limits.model_copy(update={"max_wall_time_seconds": 1})
    bounded = profile.model_copy(
        update={"configuration": profile.configuration.model_copy(update={"limits": limits})}
    )
    with pytest.raises(AlternativesError, match="time-budget-insufficient"):
        prepare_alternatives(fixture.evidence, fixture.prepared, bounded)
    assert fixture.runner.attempts == []


def test_process_loss_leaves_unresolved_dispatch_and_resume_does_not_replay(tmp_path: Path) -> None:
    fixture, _, state = _campaign(tmp_path)
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        _run(fixture, state)
    assert len(fixture.runner.attempts) == 1
    fixture.runner.power_loss = False
    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    assert len(fixture.runner.attempts) == 1
    assert resumed.state.phase == "initial-calibration"
    assert any(run.pending is not None for run in resumed.runs)
    assert not resumed.state.selected
    unmarked = resumed.state.model_copy(update={"initialized_children": ()})
    for changed in (
        resumed.model_copy(update={"runs": (), "blocks": ()}),
        resumed.model_copy(update={"state": unmarked}),
    ):
        with pytest.raises(ValueError, match="child progress"):
            type(changed).model_validate_json(changed.model_dump_json())
        with pytest.raises(ValueError, match="child progress"):
            changed.validate_for_case(fixture.evidence)


def test_elapsed_parent_deadline_refuses_before_first_dispatch(tmp_path: Path) -> None:
    fixture, _, state = _campaign(tmp_path)
    late = datetime.now(UTC) + timedelta(seconds=1001)
    result = asyncio.run(
        run_alternatives(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=state,
            store=fixture.store,
            action="resume",
            clock=lambda: late,
        )
    )

    assert result.state.phase == "initial-calibration"
    assert result.state.refusal == "wall-time-budget"
    assert fixture.runner.attempts == []
    assert not result.state.selected


def test_completed_screen_is_reconciled_after_parent_checkpoint_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.alternatives.engine import _Campaign
    from ithrl.case import CaseEvidence

    domain = CaseEvidence.removal_domain

    def grouped(evidence: CaseEvidence) -> tuple[frozenset[str], dict[str, str]]:
        # Model an indivisible pair across the first chunk boundary in a fake runner.
        a, f = evidence.context.nodes[0].id, evidence.context.nodes[5].id
        return domain(evidence)[0], {a: f, f: a}

    monkeypatch.setattr(CaseEvidence, "removal_domain", grouped)
    fixture, profile, state = _campaign(tmp_path, max_proposals=1)
    publish = _Campaign.update

    def interrupt(self: _Campaign, **changes: object) -> None:
        if "trials" in changes:
            raise SystemExit("interrupted before parent trial publication")
        return publish(self, **changes)

    monkeypatch.setattr(_Campaign, "update", interrupt)
    with pytest.raises(SystemExit, match="parent trial publication"):
        _run(fixture, state)
    count = len(fixture.runner.attempts)
    assert count == 9  # Initial original-only calibration, then one complete 3+3 screen.

    monkeypatch.setattr(_Campaign, "update", publish)
    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    assert resumed.state.phase == "stopped"
    assert resumed.state.refusal == "alternatives-no-selection"
    assert len(resumed.state.trials) == 1
    assert resumed.state.active_proposal is None
    assert len(fixture.runner.attempts) == count
    trial = resumed.state.trials[0]
    sibling = fixture.evidence.context.nodes[5].id
    assert sibling not in profile.catalog
    assert trial.effective_removals == (*trial.proposal.requested_removals, sibling)
    path = profile.case_path / "results" / f"{resumed.state.run_id}.json"
    assert load_alternatives_result(path, fixture.evidence) == resumed
    monkeypatch.setattr(CaseEvidence, "removal_domain", domain)
    with pytest.raises(ValueError, match="source catalog"):
        resumed.validate_for_case(fixture.evidence)


def test_completed_member_calibration_survives_review_publication_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, state = _campaign(tmp_path)
    publish = _Campaign.update

    def interrupt(self: _Campaign, **changes: object) -> None:
        if changes.get("phase") == "review":
            raise SystemExit("interrupted before review publication")
        return publish(self, **changes)

    monkeypatch.setattr(_Campaign, "update", interrupt)
    with pytest.raises(SystemExit, match="review publication"):
        _run(fixture, state)
    count = len(fixture.runner.attempts)

    monkeypatch.setattr(_Campaign, "update", publish)
    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    assert resumed.state.phase == "review"
    assert len(resumed.state.members) == 1
    assert len(fixture.runner.attempts) == count
    assert not any(attempt.phase == "confirmation" for attempt in fixture.runner.attempts)


def test_committed_confirmation_resumes_after_child_selection_publication_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.run_state import SampledRunStateFile

    fixture, profile, state = _campaign(tmp_path)
    assert _run(fixture, state).state.phase == "review"
    before = len(fixture.runner.attempts)
    select = SampledRunStateFile.select_family_candidate

    def interrupt(self: SampledRunStateFile, *args: Any, **kwargs: Any) -> None:
        select(self, *args, **kwargs)
        raise SystemExit("interrupted after child selection publication")

    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", interrupt)
    with pytest.raises(SystemExit, match="child selection publication"):
        _run(fixture, state, "confirm")
    assert len(fixture.runner.attempts) == before

    monkeypatch.setattr(SampledRunStateFile, "select_family_candidate", select)
    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    assert resumed.state.phase == "complete"
    assert len(resumed.state.members) == 1
    assert resumed.member_preservation(1).confirmed is False
    assert len(fixture.runner.attempts) == before + (
        profile.configuration.original_samples + profile.configuration.candidate_samples
    )


@pytest.mark.parametrize("phase", ["calibration", "review", "complete"])
@pytest.mark.parametrize("publication", ["before", "after"])
def test_parent_publication_failure_reports_only_durable_state_and_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    publication: str,
) -> None:
    fixture, profile, state = _campaign(tmp_path)
    if phase == "complete":
        assert _run(fixture, state).state.phase == "review"
    write = AlternativesStateFile.write
    interrupted = False

    def fail(self: AlternativesStateFile, incoming: AlternativesState) -> None:
        nonlocal interrupted
        if self.path != state.path or incoming.phase != phase or interrupted:
            write(self, incoming)
            return
        interrupted = True
        if publication == "after":
            write(self, incoming)
        raise OSError("injected parent publication failure")

    monkeypatch.setattr(AlternativesStateFile, "write", fail)
    with pytest.raises(OSError, match="injected parent publication failure"):
        _run(fixture, state, "confirm" if phase == "complete" else "discover")
    assert interrupted
    monkeypatch.setattr(AlternativesStateFile, "write", write)

    with state.acquire_lock():
        durable = state.load(fixture.store)
    expected_phase = (
        phase
        if publication == "after"
        else {
            "calibration": "discovery",
            "review": "calibration",
            "complete": "confirmation",
        }[phase]
    )
    assert durable.phase == expected_phase
    saved = load_alternatives_result(
        profile.case_path / "results" / f"{durable.run_id}.json",
        case_evidence=fixture.evidence,
    )
    assert saved.state == durable
    count = len(fixture.runner.attempts)
    plans = durable.confirmation_plans

    resumed = _run(fixture, AlternativesStateFile.open(state.path.parent), "resume")
    if phase == "complete":
        assert resumed.state.phase == "complete"
        assert resumed.state.confirmation_plans == plans
        assert len(fixture.runner.attempts) == count
    else:
        assert resumed.state.phase == "review"
        assert not any(attempt.phase == "confirmation" for attempt in fixture.runner.attempts)
        # Selection may still need its first member calibration. Completed screens and
        # completed calibration observations retain their unique original attempt IDs.
        assert len(fixture.runner.attempts) == count + (6 if phase == "calibration" else 0)
        resumed = _run(fixture, state, "confirm")
        assert resumed.state.phase == "complete"
    assert resumed.member_preservation(1).confirmed is False
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == len(
        fixture.runner.attempts
    )
    final_count = sum(attempt.phase == "confirmation" for attempt in fixture.runner.attempts)
    assert (
        final_count
        == profile.configuration.original_samples + profile.configuration.candidate_samples
    )


def test_known_model_reroute_receives_no_valid_credit_or_further_dispatch(tmp_path: Path) -> None:
    fixture, _, state = _campaign(tmp_path)
    fixture.runner.model_drift = True

    result = _run(fixture, state)

    assert result.state.phase == "initial-calibration"
    assert result.state.refusal == "ineligible-block"
    assert len(fixture.runner.attempts) == 1
    assert len(result.blocks) == 1
    block = result.blocks[0]
    assert not block.eligible
    assert block.original_counts.valid == 0
    assert block.candidate_counts.valid == 0
    assert block.original_counts.runner_errors == 1
    attempt = block.attempts[0].observation.attempt_evidence
    assert attempt.reason_code == "model-mismatch"
    assert attempt.model_requested == fixture.prepared.execution_plan.model_requested
    assert attempt.model_returned == "different-model"
    assert attempt.accounting is not None
    assert attempt.accounting.provider_calls_started == 0
    assert result.state.selected == ()

    resumed = _run(fixture, state, "resume")
    assert resumed.state.phase == "initial-calibration"
    assert resumed.state.refusal == "ineligible-block"
    assert len(fixture.runner.attempts) == 1


def test_creation_refuses_a_different_case_location_before_publishing(tmp_path: Path) -> None:
    fixture, profile, _ = _campaign(tmp_path)
    runs_before = set((profile.case_path / ".runs").rglob("*"))
    with pytest.raises(AlternativesError, match="case-location-mismatch"):
        create_alternatives_run(
            case_path=tmp_path / "different-case",
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            profile=profile,
            store=fixture.store,
        )
    assert set((profile.case_path / ".runs").rglob("*")) == runs_before
    assert fixture.runner.attempts == []


def test_preparation_refuses_current_resource_limits_outside_the_frozen_profile(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    fixture, profile, _ = _campaign(tmp_path)
    limits = fixture.prepared.resource_limits
    changed = type(limits).model_validate(
        {**limits.model_dump(), "max_native_output_bytes": limits.max_native_output_bytes + 1}
    )
    with pytest.raises(AlternativesError, match="current-execution-mismatch"):
        prepare_alternatives(
            fixture.evidence, replace(fixture.prepared, resource_limits=changed), profile
        )
    assert fixture.runner.attempts == []


def test_invalid_action_refuses_before_loading_or_dispatching(tmp_path: Path) -> None:
    from typing import cast

    fixture, _, state = _campaign(tmp_path)
    before = state.path.read_bytes()
    with pytest.raises(AlternativesError, match="action-invalid"):
        _run(fixture, state, cast(Any, "approve"))
    assert state.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_examination_requires_a_durably_selected_proposal(tmp_path: Path) -> None:
    from ithrl.alternatives.engine import _Campaign

    fixture, _, state = _campaign(tmp_path)
    with state.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        before = state.path.read_bytes()
        with pytest.raises(AlternativesError, match="proposal-missing"):
            asyncio.run(owner.examine())
        assert state.path.read_bytes() == before
    assert fixture.runner.attempts == []


def test_existing_block_intent_cannot_be_reused_for_another_candidate(tmp_path: Path) -> None:
    from ithrl.alternatives.engine import _Campaign
    from ithrl.runner import prepare_candidate

    fixture, _, state = _campaign(tmp_path)
    with state.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, state, fixture.store, lambda: datetime.now(UTC)
        )
        child = owner.state.discovery
        plan = owner._plan(child, child.candidate, "calibration", "calibration-discovery")
        file = owner.child(child)
        with file.acquire_lock(fixture.store, recover_store=False):
            file.admit_block(fixture.store, plan)
        context_id = next(
            node.id for node in fixture.evidence.context.nodes if node.path == "/input/0"
        )
        changed = prepare_candidate(
            fixture.evidence, fixture.prepared.execution_plan, (context_id,)
        )
        with pytest.raises(AlternativesError, match="block-intent-mismatch"):
            owner._plan(child, changed, "calibration", "calibration-discovery")
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("recorded", [False, True])
def test_child_loss_cannot_reset_dispatch_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    import ithrl.sampling as sampling
    from storage_support import lose_after_record

    fixture, _, parent = _campaign(tmp_path)
    initial = parent.path.read_bytes()
    with monkeypatch.context() as patch:
        if recorded:
            patch.setattr(sampling, "observe_once", lose_after_record)
        else:
            patch.setattr(fixture.runner, "power_loss", True)
        with pytest.raises(SystemExit):
            _run(fixture, parent)
    with parent.acquire_lock():
        state = parent.load(fixture.store)
        child = parent.child_file(state, state.discovery)
        assert state.initialized_children == (state.discovery.slot,)
    child.path.unlink()
    (state.profile.case_path / "results" / (state.run_id + ".json")).unlink()
    if recorded:
        # Even a stale parent cannot erase observations in the bound store.
        parent.path.write_bytes(initial)
    reason = "orphan-observations" if recorded else "initialized-child-missing"
    with pytest.raises(AlternativesError, match=reason):
        _run(fixture, parent, "resume")
    assert len(fixture.runner.attempts) == 1
    assert not child.path.exists()
