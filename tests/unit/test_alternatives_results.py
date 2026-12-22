"""Private snapshots remain interpretable without SQLite, native tools or providers."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

import ithrl.alternatives.results as results_module
from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesLimits,
    AlternativesProfile,
    AlternativesState,
    FamilyChild,
    Slot,
)
from ithrl.alternatives.results import (
    AlternativesEvidence,
    alternatives_report,
    load_alternatives_result,
    validate_discovery,
    write_alternatives_result,
)
from ithrl.alternatives.search import (
    CandidateSelection,
    DiscoveryTrial,
    next_proposal,
    select_alternatives,
)
from ithrl.case import CaseWorkspace
from ithrl.context import content_digest
from ithrl.experiment import SampledExperimentDefinition, SampledFamilyCollectionPlan
from ithrl.observations import (
    ObservationIdentity,
    ObservationOutcome,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    SamplingBudgetAllowance,
    SamplingRole,
    sampling_schedule,
)
from ithrl.run_state import (
    SampledFinalSelection,
    SampledRunState,
    SamplingBlockProgress,
    SamplingBudgetApproval,
    SamplingDispatchReservation,
    SamplingObservationReference,
)
from ithrl.runner import Candidate, ProviderAcceptanceState, prepare_candidate
from native_support.codex import _case as codex_case
from native_support.comparison import CountingRunner, _fixture
from unit.test_sampling_evidence import _attempts

_START = datetime(2026, 11, 30, tzinfo=UTC)


def _snapshot(tmp_path: Path, *, members: int = 0, samples: int = 20) -> AlternativesEvidence:
    runner = CountingRunner()
    runner.required_markers = frozenset({"A"})
    runner.alternative_marker_sets = (frozenset({"C"}),) if members == 2 else ()
    fixture = _fixture(tmp_path, runner=runner)
    assert isinstance(fixture.prepared.experiment, SampledExperimentDefinition)
    original = prepare_candidate(fixture.evidence, fixture.prepared.execution_plan)
    configuration = AlternativesConfiguration(
        margin=0.4,
        alpha=0.05,
        original_samples=samples,
        candidate_samples=samples,
        seed=1,
        freshness_seconds=600,
        limits=AlternativesLimits(
            max_provider_calls=0, max_wall_time_seconds=1000, attempt_timeout_seconds=1
        ),
    )
    profile = AlternativesProfile(
        case_path=tmp_path / "case",
        configuration=configuration,
        experiment=fixture.prepared.experiment,
        execution_plan=fixture.prepared.execution_plan,
        original=original,
        # Synthetic inputs A through F are removable. G is the fixed task.
        catalog=tuple(node.id for node in fixture.evidence.context.nodes[:6]),
    )
    run_id = f"alternatives-{'1' * 32}"
    family_digest = content_digest({"run_id": run_id, "profile_digest": profile.digest})
    three = {"required_valid": 3, "max_attempts": 3}
    target = {"required_valid": samples, "max_attempts": samples}

    def child(slot: Slot, candidate: Candidate) -> FamilyChild:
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
                "confirmation": {"original": target, "candidate": target},
                "freshness_seconds": 600,
            }
        )
        return FamilyChild(
            slot=slot,
            run_id=f"alt-{'1' * 32}-{slot}",
            candidate=candidate,
            materialization_digest=materialization(candidate),
            procedure=procedure,
        )

    def materialization(candidate: Candidate) -> str:
        return content_digest(
            fixture.evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
        )

    def identity(intent: FamilyChild) -> ObservationIdentity:
        return ObservationIdentity(
            case_digest=original.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=profile.execution_plan.runner_fingerprint,
            execution_plan_digest=profile.execution_plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=intent.procedure.digest,
        )

    def block(
        intent: FamilyChild,
        candidate: Candidate,
        role: SamplingRole,
        block_id: str,
        frozen_at: datetime,
        *,
        matched: bool = True,
        offset_seconds: int = 0,
    ) -> SamplingBlockEvidence:
        holdout = content_digest({"run_id": intent.run_id, "role": "confirmation"})
        seed = int(holdout[:16], 16) if role == "confirmation" else 1
        count = samples if role == "confirmation" else 3
        plan = SamplingBlockPlan(
            block_id=block_id,
            role=role,
            procedure=intent.procedure,
            original_identity=identity(intent),
            candidate_identity=identity(intent),
            original_candidate_digest=original.digest,
            candidate_digest=candidate.digest,
            frozen_at=frozen_at,
            selected_at=_START + timedelta(seconds=400) if role == "confirmation" else None,
            schedule_seed=seed,
            provider_calls_per_attempt=0,
            schedule=("baseline",) * 3
            if role == "calibration" and intent.slot == "discovery"
            else sampling_schedule(count, count, seed),
        )
        attempts = []
        for attempt in _attempts(plan):
            observation = attempt.observation
            assert observation.attempt_evidence.accounting is not None
            key = content_digest({"block": plan.block_id, "position": attempt.schedule_position})
            saved = observation.attempt_evidence.model_copy(
                update={
                    "attempt_id": f"attempt-{key[:32]}",
                    "provider_acceptance_state": ProviderAcceptanceState.NOT_STARTED,
                    "effective_policy_digest": profile.execution_plan.safety_policy.digest,
                    "accounting": observation.attempt_evidence.accounting.model_copy(
                        update={"provider_calls_started": 0, "provider_calls_completed": 0}
                    ),
                }
            )
            observation = observation.model_copy(
                update={
                    "observation_id": key,
                    "attempt_evidence": saved,
                    "recorded_at": observation.recorded_at + timedelta(seconds=offset_seconds),
                    "outcome": ObservationOutcome.MATCH
                    if matched or observation.arm.value == "baseline"
                    else ObservationOutcome.NO_MATCH,
                }
            )
            attempts.append(attempt.model_copy(update={"observation": observation}))
        return SamplingBlockEvidence(plan=plan, attempts=tuple(attempts))

    def progress(frozen: SamplingBlockEvidence) -> SamplingBlockProgress:
        return SamplingBlockProgress(
            plan=frozen.plan,
            archived=True,
            observations=tuple(
                SamplingObservationReference(
                    observation_id=a.observation.observation_id,
                    attempt_id=a.observation.attempt_evidence.attempt_id,
                    attempt_digest=a.observation.attempt_evidence.attempt_digest,
                    schedule_position=a.schedule_position,
                    independence_evidence_digest=a.independence_evidence_digest,
                )
                for a in frozen.attempts
            ),
        )

    discovery = child("discovery", original)
    blocks = [block(discovery, original, "calibration", "calibration-discovery", _START)]
    trials: tuple[DiscoveryTrial, ...] = ()
    accepted: list[CandidateSelection] = []
    seen = {discovery.materialization_digest}
    marker_ids = {node.path: node.id for node in fixture.evidence.context.nodes}
    if members:
        while (proposal := next_proposal(profile.catalog, trials)) is not None:
            candidate = prepare_candidate(
                fixture.evidence,
                profile.execution_plan,
                (*proposal.base_removals, *proposal.requested_removals),
            )
            digest = materialization(candidate)
            if digest in seen:
                trial = DiscoveryTrial(
                    proposal=proposal,
                    status="duplicate",
                    effective_removals=candidate.removed_context_ids,
                    candidate_digest=candidate.digest,
                    materialization_digest=digest,
                )
            else:
                matched = marker_ids["/input/0"] in candidate.retained_context_ids or (
                    members == 2 and marker_ids["/input/2"] in candidate.retained_context_ids
                )
                frozen = block(
                    discovery,
                    candidate,
                    "discovery",
                    f"discovery-{len(trials):02d}",
                    _START + timedelta(seconds=10 * (len(trials) + 1)),
                    matched=matched,
                )
                blocks.append(frozen)
                trial = DiscoveryTrial(
                    proposal=proposal,
                    status="accepted" if matched else "rejected",
                    block_id=frozen.plan.block_id,
                    effective_removals=candidate.removed_context_ids,
                    candidate_digest=candidate.digest,
                    materialization_digest=digest,
                )
                if matched:
                    accepted.append(
                        CandidateSelection(
                            removed_context_ids=candidate.removed_context_ids,
                            retained_context_ids=candidate.retained_context_ids,
                            candidate_digest=candidate.digest,
                            materialization_digest=digest,
                        )
                    )
            trials = (*trials, trial)
            seen.add(digest)
    selected = select_alternatives(accepted, source_order=original.retained_context_ids)
    assert len(selected) == members
    children = [discovery]
    for index, selected_candidate in enumerate(selected, 1):
        children.append(
            child(
                cast(Slot, f"member-{index}"),
                prepare_candidate(
                    fixture.evidence, profile.execution_plan, selected_candidate.removed_context_ids
                ),
            )
        )
    discovery_blocks = tuple(blocks)
    confirmations = []
    for index, intent in enumerate(children[1:], 1):
        blocks.append(
            block(
                intent,
                intent.candidate,
                "calibration",
                f"calibration-{intent.slot}",
                _START + timedelta(seconds=500 + index * 10),
            )
        )
        holdout = content_digest({"run_id": intent.run_id, "role": "confirmation"})
        frozen = block(
            intent,
            intent.candidate,
            "confirmation",
            f"confirmation-{holdout}",
            _START + timedelta(seconds=600),
            offset_seconds=(index - 1) * 2 * samples,
        )
        blocks.append(frozen)
        confirmations.append(frozen.plan)
    state = AlternativesState(
        run_id=run_id,
        profile=profile,
        observation_store=fixture.store.path,
        observation_store_identity=(
            fixture.store.path.stat().st_dev,
            fixture.store.path.stat().st_ino,
        ),
        started_at=_START,
        implementation_digest="f" * 64,
        discovery=discovery,
        phase="complete" if members else "initial-calibration",
        initialized_children=tuple(child.slot for child in children),
        trials=trials,
        selected=selected,
        selected_at=_START + timedelta(seconds=400) if members else None,
        members=tuple(children[1:]),
        confirmation_plans=tuple(confirmations),
        confirmation_opened_at=_START + timedelta(seconds=600) if members else None,
        calibration_review_digest=content_digest(
            [
                frozen.model_dump(mode="json")
                for frozen in blocks
                if frozen.plan.role == "calibration"
                and frozen.plan.procedure != discovery.procedure
            ]
        )
        if members
        else None,
    )
    runs = []
    for intent in children:
        child_blocks = (
            discovery_blocks
            if intent.slot == "discovery"
            else tuple(frozen for frozen in blocks if frozen.plan.procedure == intent.procedure)
        )
        selection = None
        if intent.slot != "discovery":
            selected_at = state.selected_at
            assert selected_at is not None
            selection = SampledFinalSelection(
                checkpoint_digest=state.selection_digest,
                selected_at=selected_at,
                plan=child_blocks[-1].plan,
            )
        runs.append(
            SampledRunState(
                run_id=intent.run_id,
                source_case=str(profile.case_path),
                observation_store=str(fixture.store.path),
                started_at=_START,
                original_identity=identity(intent),
                original_candidate_digest=original.digest,
                provider_calls_per_attempt=0,
                family_collection=intent.procedure,
                approvals=(
                    SamplingBudgetApproval(
                        approval_id="initial-" + intent.slot,
                        approved_at=_START,
                        allowance=SamplingBudgetAllowance(
                            run_id=intent.run_id,
                            max_provider_calls=0,
                            max_wall_time_seconds=1000,
                            max_candidate_comparisons=8 if intent.slot == "discovery" else 1,
                            confirmation_provider_calls=0,
                            confirmation_runner_seconds=1
                            if intent.slot == "discovery"
                            else 2 * samples,
                        ),
                    ),
                ),
                blocks=tuple(progress(frozen) for frozen in child_blocks),
                selection=selection,
            )
        )
    return AlternativesEvidence(
        state=state,
        runs=tuple(runs),
        blocks=tuple(blocks),
        execution_metadata=profile.execution_plan.inspection_metadata,
        recorded_at=_START + timedelta(seconds=1000),
    )


@pytest.fixture(scope="module")
def two_member_json(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Share only serialized evidence so each validation starts from fresh objects."""
    return _snapshot(tmp_path_factory.mktemp("two-member"), members=2).model_dump_json()


def _revalidate(evidence: AlternativesEvidence, **changes: Any) -> AlternativesEvidence:
    return AlternativesEvidence.model_validate_json(
        evidence.model_copy(update=changes).model_dump_json()
    )


def _saved_snapshot(path: Path, evidence: AlternativesEvidence) -> Path:
    """Supply portable private input to loader tests independently of publication."""

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(evidence.model_dump_json())
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("members", [0, 1, 2])
def test_private_result_round_trip_and_content_safe_offline_report(
    tmp_path: Path, members: int
) -> None:
    evidence = _snapshot(tmp_path, members=members)
    path = tmp_path / "private" / "result.json"
    _saved_snapshot(path, evidence)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    loaded = load_alternatives_result(path)
    assert loaded == evidence
    report = alternatives_report(loaded)
    assert report["selected_members"] == members
    assert report["usage"]["charged_provider_calls"] == 0
    assert all(member["status"] == "confirmed" for member in report["members"])
    assert str(tmp_path) not in json.dumps(report)
    assert "BLUE" not in json.dumps(report)
    if members:
        assert len(alternatives_report(loaded, member=1)["members"]) == 1


def test_complete_family_does_not_promote_one_member_from_partial_or_missing_other(
    two_member_json: str,
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    second = evidence.runs[-1]
    last = evidence.blocks[-1]
    partial = last.model_copy(update={"attempts": last.attempts[:-1]})
    progress = second.blocks[-1].model_copy(
        update={"observations": second.blocks[-1].observations[:-1], "archived": False}
    )
    run = second.model_copy(update={"blocks": (*second.blocks[:-1], progress)})
    incomplete = _revalidate(
        evidence, runs=(*evidence.runs[:-1], run), blocks=(*evidence.blocks[:-1], partial)
    )
    assert incomplete.member_preservation(1).confirmed is None
    assert incomplete.member_preservation(2).lower_bound is None
    with pytest.raises(ValueError, match="requires complete passing calibration"):
        _revalidate(evidence, runs=evidence.runs[:-1], blocks=evidence.blocks[:-2])


@pytest.mark.parametrize("members", [1, 2])
def test_complete_confirmation_requires_the_final_progress_to_be_archived(
    tmp_path: Path,
    members: int,
) -> None:
    evidence = _snapshot(tmp_path, members=members)
    unarchived = _changed_block(
        evidence, len(evidence.blocks) - 1, evidence.blocks[-1], archived=False
    )
    assert evidence.blocks[-1].complete
    for member in range(1, members + 1):
        assert evidence.member_preservation(member).confirmed is True
        assert unarchived.member_preservation(member).lower_bound is None


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("arm", ["baseline", "candidate"])
def test_confirmation_requires_both_calibration_arms_to_pass_for_every_member(
    two_member_json: str,
    slot: int,
    arm: str,
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    index = next(
        index
        for index, block in enumerate(evidence.blocks)
        if block.plan.procedure == evidence.state.members[slot].procedure
        and block.plan.role == "calibration"
    )
    block = evidence.blocks[index]
    changed = 0
    attempts = []
    for attempt in block.attempts:
        if attempt.observation.arm.value == arm and changed < 2:
            attempt = attempt.model_copy(
                update={
                    "observation": attempt.observation.model_copy(
                        update={"outcome": ObservationOutcome.NO_MATCH}
                    )
                }
            )
            changed += 1
        attempts.append(attempt)
    failed = block.model_copy(update={"attempts": tuple(attempts)})
    with pytest.raises(ValueError, match="requires complete passing calibration"):
        _changed_block(evidence, index, failed)
    calibration = _calibration_stage(evidence)
    index = next(i for i, block in enumerate(calibration.blocks) if block.plan == failed.plan)
    retained = _changed_block(calibration, index, failed)
    assert retained.state.phase == "calibration"
    assert _revalidate(retained, state=retained.state.model_copy(update={"phase": "stopped"}))


@pytest.mark.parametrize("conflict", ["position", "chronology"])
def test_pending_dispatch_follows_its_resolved_block_progress(
    tmp_path: Path,
    conflict: str,
) -> None:
    evidence = _snapshot(tmp_path)
    block = evidence.blocks[0]
    first, latest, following = block.attempts
    position = 0 if conflict == "position" else 2
    pending = SamplingDispatchReservation(
        block_id=block.plan.block_id,
        block_digest=block.plan.digest,
        schedule_position=position,
        arm=block.plan.schedule[position],
        attempt=3,
        attempt_id=following.observation.attempt_evidence.attempt_id,
        attempt_digest=following.observation.attempt_evidence.attempt_digest,
        reserved_at=latest.observation.recorded_at
        + timedelta(microseconds=1 if conflict == "position" else -1),
        provider_calls=0,
        runner_seconds=1,
    )
    with pytest.raises(ValueError, match="pending dispatch conflicts"):
        _changed_block(
            evidence,
            0,
            block.model_copy(update={"attempts": (first, latest)}),
            archived=False,
            pending=pending,
        )


@pytest.mark.parametrize("activity", ["recorded", "pending", "none"])
def test_confirmation_manifest_cannot_predate_completed_calibration(
    two_member_json: str,
    activity: str,
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    final = next(block for block in evidence.blocks if block.plan.role == "confirmation")
    first = final.attempts[0]
    # The last member has calibrated but its confirmation block is not admitted.
    # Its own next-block timestamp guard cannot establish cross-member ordering yet.
    payload = evidence.model_dump()
    unopened = evidence.state.confirmation_plans[-1].block_id
    payload["blocks"] = tuple(
        block for block in payload["blocks"] if block["plan"]["block_id"] != unopened
    )
    payload["runs"][-1]["blocks"] = payload["runs"][-1]["blocks"][:-1]
    payload["state"]["phase"] = "confirmation"
    if activity != "recorded":
        for run in payload["runs"]:
            for progress in run["blocks"]:
                if progress["plan"]["role"] == "confirmation":
                    progress.update(observations=(), archived=False)
            if activity == "pending" and run["run_id"] == evidence.state.members[0].run_id:
                run["pending"] = SamplingDispatchReservation(
                    block_id=final.plan.block_id,
                    block_digest=final.plan.digest,
                    schedule_position=0,
                    arm=final.plan.schedule[0],
                    attempt=1,
                    attempt_id=first.observation.attempt_evidence.attempt_id,
                    attempt_digest=first.observation.attempt_evidence.attempt_digest,
                    reserved_at=first.observation.recorded_at,
                    provider_calls=0,
                    runner_seconds=1,
                ).model_dump()
        for block in payload["blocks"]:
            if block["plan"]["role"] == "confirmation":
                block["attempts"] = ()
    evidence = AlternativesEvidence.model_validate(payload)
    index = next(
        index
        for index, block in enumerate(evidence.blocks)
        if block.plan.procedure == evidence.state.members[-1].procedure
        and block.plan.role == "calibration"
    )
    block = evidence.blocks[index]
    last = block.attempts[-1]
    opened = evidence.state.confirmation_opened_at
    assert opened is not None
    late = last.model_copy(
        update={
            "observation": last.observation.model_copy(
                update={"recorded_at": opened + timedelta(microseconds=1)}
            )
        }
    )
    with pytest.raises(ValueError, match="frozen sequential collection order"):
        _changed_block(
            evidence, index, block.model_copy(update={"attempts": (*block.attempts[:-1], late)})
        )


@pytest.mark.parametrize(
    "mutation",
    ["reference", "foreign-run", "duplicate-run", "missing-block", "policy", "future", "metadata"],
)
def test_refuses_conflicting_offline_identity(tmp_path: Path, mutation: str) -> None:
    evidence = _snapshot(tmp_path, members=1)
    changes: dict[str, Any] = {}
    if mutation == "reference":
        run = evidence.runs[0]
        progress = run.blocks[0]
        reference = progress.observations[0].model_copy(update={"attempt_digest": "f" * 64})
        changes["runs"] = (
            run.model_copy(
                update={
                    "blocks": (
                        progress.model_copy(
                            update={"observations": (reference, *progress.observations[1:])}
                        ),
                    )
                }
            ),
            *evidence.runs[1:],
        )
    elif mutation == "foreign-run":
        changes["runs"] = (evidence.runs[0].model_copy(update={"run_id": "unowned"}),)
    elif mutation == "duplicate-run":
        changes["runs"] = (*evidence.runs, evidence.runs[0])
    elif mutation == "missing-block":
        changes["blocks"] = evidence.blocks[:-1]
    elif mutation == "policy":
        block = evidence.blocks[0]
        attempt = block.attempts[0]
        saved = attempt.observation.attempt_evidence.model_copy(
            update={"effective_policy_digest": "f" * 64}
        )
        observation = attempt.observation.model_copy(update={"attempt_evidence": saved})
        changes["blocks"] = (
            block.model_copy(
                update={
                    "attempts": (
                        attempt.model_copy(update={"observation": observation}),
                        *block.attempts[1:],
                    )
                }
            ),
            *evidence.blocks[1:],
        )
    elif mutation == "future":
        changes["recorded_at"] = _START
    else:
        changes["execution_metadata"] = evidence.execution_metadata.model_copy(
            update={"plan_content_digest": "f" * 64}
        )
    with pytest.raises(ValueError, match=r"alternative|approval"):
        _revalidate(evidence, **changes)


@pytest.mark.parametrize(
    "raw",
    [
        '{"schema_version":1,"schema_version":1}',
        '{"schema_version":NaN}',
        "[" * 130 + "0" + "]" * 130,
    ],
)
def test_private_loader_rejects_strict_json_failures_without_echoing_content(
    tmp_path: Path, raw: str
) -> None:
    path = tmp_path / "result.json"
    path.write_text(raw)
    path.chmod(0o600)
    with pytest.raises(ValueError, match=r"^cannot load private alternative evidence$"):
        load_alternatives_result(path)


@pytest.mark.parametrize(
    "unsafe",
    [
        pytest.param(
            "public",
            marks=pytest.mark.skipif(os.name != "posix", reason="POSIX private-mode contract"),
        ),
        "symlink",
        "hardlink",
    ],
)
def test_private_loader_refuses_unsafe_files(tmp_path: Path, unsafe: str) -> None:
    evidence = _snapshot(tmp_path)
    original = _saved_snapshot(tmp_path / "private" / "result.json", evidence)
    if unsafe == "public":
        original.chmod(0o644)
        path = original
    elif unsafe == "symlink":
        path = original.with_name("alias.json")
        path.symlink_to(original)
    else:
        path = original.with_name("alias.json")
        os.link(original, path)
    with pytest.raises(ValueError, match="cannot load private"):
        load_alternatives_result(path)


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_snapshot_replacement_preserves_history_and_rejects_foreign_family(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path)
    path = write_alternatives_result(tmp_path / "private" / "result.json", evidence)
    later = _revalidate(evidence, recorded_at=evidence.recorded_at + timedelta(seconds=1))
    write_alternatives_result(path, later)
    assert load_alternatives_result(path) == later
    before = path.read_bytes()
    with pytest.raises(ValueError, match="frozen history"):
        write_alternatives_result(path, evidence)
    changed = evidence.state.profile.model_copy(update={"case_path": tmp_path / "other-case"})
    foreign = evidence.model_copy(
        update={"state": evidence.state.model_copy(update={"profile": changed})}
    )
    with pytest.raises(ValueError, match=r"alternative|children"):
        write_alternatives_result(path, foreign)
    assert path.read_bytes() == before


@pytest.mark.parametrize("failure", ["phase", "ineligible", "small-sample"])
def test_family_conclusion_requires_reviewed_calibration_and_complete_eligible_evidence(
    tmp_path: Path, failure: str
) -> None:
    evidence = _snapshot(tmp_path, members=2, samples=1 if failure == "small-sample" else 20)
    if failure == "phase":
        evidence = _revalidate(
            evidence, state=evidence.state.model_copy(update={"phase": "confirmation"})
        )
    elif failure == "ineligible":
        block_index = next(
            index
            for index, block in enumerate(evidence.blocks)
            if block.plan.procedure == evidence.state.members[-1].procedure
            and block.plan.role == "confirmation"
        )
        block = evidence.blocks[block_index]
        first = block.attempts[0]
        observation = first.observation
        saved = observation.attempt_evidence
        assert saved.accounting is not None
        saved = saved.model_copy(
            update={
                "accounting": saved.accounting.model_copy(
                    update={"source_store_effect": "may-change"}
                )
            }
        )
        changed = first.model_copy(
            update={"observation": observation.model_copy(update={"attempt_evidence": saved})}
        )
        evidence = _changed_block(
            evidence,
            block_index,
            block.model_copy(update={"attempts": (changed, *block.attempts[1:])}),
        )
    results = tuple(evidence.member_preservation(index) for index in (1, 2))
    if failure == "small-sample":
        assert all(
            result.confirmed is False and result.lower_bound is not None for result in results
        )
    else:
        assert all(result.confirmed is None and result.lower_bound is None for result in results)


def test_source_bound_loading_needs_no_observation_store_or_native_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = _snapshot(tmp_path, members=1)
    source = CaseWorkspace(tmp_path / "case").load()
    path = _saved_snapshot(tmp_path / "private" / "result.json", evidence)

    def forbidden(*args: object, **kwargs: object) -> Any:
        pytest.fail("offline interpretation must not open an observation database")

    monkeypatch.setattr("sqlite3.connect", forbidden)
    assert load_alternatives_result(path, source) == evidence


@pytest.mark.parametrize("member", [0, 3, True, "1"])
def test_member_selector_accepts_only_selected_integer_slots(
    two_member_json: str, member: Any
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    with pytest.raises(ValueError, match="selected slot"):
        alternatives_report(evidence, member=member)
    with pytest.raises(ValueError, match="selected slot"):
        evidence.member_preservation(member)


@pytest.mark.parametrize("duplicate", ["observation", "attempt"])
def test_family_rejects_cross_child_evidence_reuse(two_member_json: str, duplicate: str) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    first = next(
        block
        for block in evidence.blocks
        if block.plan.procedure == evidence.state.members[0].procedure
    ).attempts[0]
    block_index = next(
        index
        for index, block in enumerate(evidence.blocks)
        if block.plan.procedure == evidence.state.members[1].procedure
    )
    block = evidence.blocks[block_index]
    attempt = block.attempts[0]
    observation = attempt.observation
    if duplicate == "observation":
        observation = observation.model_copy(
            update={"observation_id": first.observation.observation_id}
        )
    else:
        saved = observation.attempt_evidence.model_copy(
            update={"attempt_id": first.observation.attempt_evidence.attempt_id}
        )
        observation = observation.model_copy(update={"attempt_evidence": saved})
    attempt = attempt.model_copy(update={"observation": observation})
    block = block.model_copy(update={"attempts": (attempt, *block.attempts[1:])})
    run = evidence.runs[-1]
    progress = run.blocks[0]
    reference = progress.observations[0].model_copy(
        update={
            "observation_id": observation.observation_id,
            "attempt_id": observation.attempt_evidence.attempt_id,
        }
    )
    progress = progress.model_copy(update={"observations": (reference, *progress.observations[1:])})
    run = run.model_copy(update={"blocks": (progress, *run.blocks[1:])})
    with pytest.raises(ValueError, match="conflicting identities"):
        _revalidate(
            evidence,
            runs=(*evidence.runs[:-1], run),
            blocks=(*evidence.blocks[:block_index], block, *evidence.blocks[block_index + 1 :]),
        )


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_latest_snapshot_cannot_discard_recorded_observations(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path)
    path = write_alternatives_result(tmp_path / "private" / "result.json", evidence)
    block = evidence.blocks[0].model_copy(update={"attempts": evidence.blocks[0].attempts[:-1]})
    run = evidence.runs[0]
    progress = run.blocks[0].model_copy(update={"observations": run.blocks[0].observations[:-1]})
    shortened = _revalidate(
        evidence,
        blocks=(block,),
        runs=(run.model_copy(update={"blocks": (progress,)}),),
        recorded_at=evidence.recorded_at + timedelta(seconds=1),
    )
    with pytest.raises(ValueError, match="persisted observations"):
        write_alternatives_result(path, shortened)
    assert load_alternatives_result(path) == evidence


@pytest.mark.parametrize("controls", ["missing", "failed", "partial"])
def test_selected_family_cannot_omit_or_bypass_initial_original_controls(
    two_member_json: str, controls: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    if controls == "missing":
        blocks = tuple(
            block
            for block in evidence.blocks
            if block.plan.procedure != evidence.state.discovery.procedure
        )
        changes = {"runs": evidence.runs[1:], "blocks": blocks}
    else:
        initial = evidence.blocks[0]
        if controls == "failed":
            attempts = tuple(
                attempt.model_copy(
                    update={
                        "observation": attempt.observation.model_copy(
                            update={"outcome": ObservationOutcome.NO_MATCH}
                        )
                    }
                )
                if index < 2
                else attempt
                for index, attempt in enumerate(initial.attempts)
            )
            blocks = (initial.model_copy(update={"attempts": attempts}), *evidence.blocks[1:])
            changes = {"blocks": blocks}
        else:
            run = evidence.runs[0]
            initial = initial.model_copy(update={"attempts": initial.attempts[:-1]})
            progress = run.blocks[0].model_copy(
                update={"observations": run.blocks[0].observations[:-1]}
            )
            run = run.model_copy(update={"blocks": (progress, *run.blocks[1:])})
            changes = {"blocks": (initial, *evidence.blocks[1:]), "runs": (run, *evidence.runs[1:])}
    with pytest.raises(ValueError, match="passing initial original controls"):
        _revalidate(evidence, **changes)


@pytest.mark.parametrize("forgery", ["accepted", "rejected", "traversal", "selection"])
def test_offline_family_replays_screening_traversal_and_deterministic_selection(
    two_member_json: str, forgery: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    if forgery in {"accepted", "rejected"}:
        wanted = "rejected" if forgery == "accepted" else "accepted"
        index = next(
            index for index, trial in enumerate(evidence.state.trials) if trial.status == wanted
        )
        trial = evidence.state.trials[index].model_copy(update={"status": forgery})
        state = evidence.state.model_copy(
            update={
                "trials": (
                    *evidence.state.trials[:index],
                    trial,
                ),
                "phase": "discovery",
                "selected": (),
                "selected_at": None,
                "members": (),
                "initialized_children": ("discovery",),
                "confirmation_plans": (),
                "confirmation_opened_at": None,
                "calibration_review_digest": None,
            }
        )
        block_ids = {trial.block_id for trial in state.trials if trial.sampled}
        block_ids.add(evidence.blocks[0].plan.block_id)
        blocks = tuple(block for block in evidence.blocks if block.plan.block_id in block_ids)
        run = evidence.runs[0].model_copy(
            update={
                "blocks": tuple(
                    progress
                    for progress in evidence.runs[0].blocks
                    if progress.plan.block_id in block_ids
                )
            }
        )
        with pytest.raises(ValueError, match="acceptance differs from its screen"):
            _revalidate(evidence, state=state, runs=(run,), blocks=blocks)
        return
    if forgery == "traversal":
        first = evidence.state.trials[0]
        proposal = first.proposal.model_copy(
            update={"requested_removals": first.proposal.requested_removals[:1]}
        )
        first = first.model_copy(update={"proposal": proposal})
        state = evidence.state.model_copy(update={"trials": (first, *evidence.state.trials[1:])})
        message = "deterministic discovery traversal"
    else:
        selected = tuple(reversed(evidence.state.selected))
        members = tuple(
            child.model_copy(
                update={
                    "candidate": evidence.state.members[1 - index].candidate,
                    "materialization_digest": evidence.state.members[
                        1 - index
                    ].materialization_digest,
                }
            )
            for index, child in enumerate(evidence.state.members)
        )
        state = evidence.state.model_copy(update={"selected": selected, "members": members})
        # Validate replay directly: existing child evidence is intentionally irrelevant to
        # whether selection can contradict the deterministic accepted-screen ordering.
        forged = evidence.model_copy(update={"state": state})
        with pytest.raises(ValueError, match="frozen selection differs"):
            validate_discovery(forged)
        return
    with pytest.raises(ValueError, match=message):
        _revalidate(evidence, state=state)


def test_source_binding_rederives_closure_and_exact_materialization(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path, members=1)
    source = CaseWorkspace(tmp_path / "case").load()
    validate_discovery(evidence, case_evidence=source)
    index = next(
        index for index, trial in enumerate(evidence.state.trials) if trial.status == "rejected"
    )
    trial = evidence.state.trials[index].model_copy(update={"materialization_digest": "f" * 64})
    state = evidence.state.model_copy(
        update={
            "trials": (*evidence.state.trials[:index], trial, *evidence.state.trials[index + 1 :])
        }
    )
    changed = _revalidate(evidence, state=state)
    with pytest.raises(ValueError, match="exact reconstructed inputs"):
        validate_discovery(changed, case_evidence=source)


def test_uncreated_initial_child_and_active_partial_screen_remain_valid_audit_evidence(
    tmp_path: Path,
) -> None:
    initial = _snapshot(tmp_path)
    uncreated = initial.state.model_copy(update={"initialized_children": ()})
    assert (
        _revalidate(initial, state=uncreated, runs=(), blocks=()).state.phase
        == "initial-calibration"
    )
    (tmp_path / "selected").mkdir(mode=0o700)
    complete = _snapshot(tmp_path / "selected", members=1)
    trial = complete.state.trials[0]
    run = complete.runs[0]
    block = next(block for block in complete.blocks if block.plan.block_id == trial.block_id)
    partial = block.model_copy(update={"attempts": block.attempts[:2]})
    progress = run.blocks[1].model_copy(
        update={"archived": False, "observations": run.blocks[1].observations[:2]}
    )
    run = run.model_copy(update={"blocks": (run.blocks[0], progress)})
    state = complete.state.model_copy(
        update={
            "phase": "discovery",
            "trials": (),
            "active_proposal": trial.proposal,
            "selected": (),
            "selected_at": None,
            "members": (),
            "initialized_children": ("discovery",),
            "confirmation_plans": (),
            "confirmation_opened_at": None,
            "calibration_review_digest": None,
        }
    )
    partial_evidence = _revalidate(
        complete, state=state, runs=(run,), blocks=(complete.blocks[0], partial)
    )
    validate_discovery(
        partial_evidence, case_evidence=CaseWorkspace(tmp_path / "selected" / "case").load()
    )


def test_late_final_observation_is_preserved_without_any_family_confirmation(
    two_member_json: str,
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    block = evidence.blocks[-1]
    attempt = block.attempts[-1]
    late = attempt.model_copy(
        update={
            "observation": attempt.observation.model_copy(
                update={"recorded_at": _START + timedelta(seconds=1001)}
            )
        }
    )
    block = block.model_copy(update={"attempts": (*block.attempts[:-1], late)})
    late_evidence = _revalidate(
        evidence,
        blocks=(*evidence.blocks[:-1], block),
        recorded_at=_START + timedelta(seconds=1002),
    )
    assert (
        late_evidence.blocks[-1].attempts[-1].observation.recorded_at
        == late.observation.recorded_at
    )
    assert all(late_evidence.member_preservation(member).confirmed is None for member in (1, 2))


_INTERRUPTED_PUBLICATION = """
import signal
import sys
from pathlib import Path
import ithrl.alternatives.results as results

source, destination, boundary = sys.argv[1:]
evidence = results.load_alternatives_result(Path(source))
original = results._publish_noreplace
def barrier(staging, target):
    if boundary == 'before':
        print('READY', flush=True)
        signal.pause()
    original(staging, target)
    if boundary == 'after':
        print('READY', flush=True)
        signal.pause()
results._publish_noreplace = barrier
results.write_alternatives_result(Path(destination), evidence)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("boundary", ["before", "after"])
def test_process_interruption_cannot_leave_a_published_hardlinked_snapshot(
    tmp_path: Path, boundary: str
) -> None:
    evidence = _snapshot(tmp_path)
    source = write_alternatives_result(tmp_path / "private" / "source.json", evidence)
    destination = source.with_name("result.json")
    before = source.read_bytes()
    with subprocess.Popen(  # noqa: S603 - fixed interpreter, barrier and private fixture paths
        [sys.executable, "-c", _INTERRUPTED_PUBLICATION, str(source), str(destination), boundary],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        assert process.stdout is not None
        try:
            ready, _, _ = select.select([process.stdout], (), (), 10)
            assert ready, "disposable publisher did not reach its publication boundary"
            assert process.stdout.readline() == b"READY\n"
        finally:
            process.kill()
            process.communicate(timeout=5)
    assert source.read_bytes() == before
    assert destination.exists() is (boundary == "after")
    for path in destination.parent.glob(".result.json.*.tmp"):
        assert path.stat().st_nlink == 1
        assert path.stat().st_mode & 0o777 == 0o600
    if destination.exists():
        assert destination.stat().st_nlink == 1
        assert load_alternatives_result(destination) == evidence
    write_alternatives_result(destination, evidence)
    assert destination.stat().st_nlink == 1
    assert load_alternatives_result(destination) == evidence


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_first_publication_never_replaces_a_concurrent_foreign_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = _snapshot(tmp_path)
    destination = tmp_path / "private" / "result.json"
    original = results_module._publish_noreplace

    def collide(staging: Path, target: Path) -> None:
        target.write_text("foreign private file")
        target.chmod(0o600)
        original(staging, target)

    monkeypatch.setattr(results_module, "_publish_noreplace", collide)
    with pytest.raises(ValueError, match="destination already exists"):
        write_alternatives_result(destination, evidence)
    assert destination.read_text() == "foreign private file"


def _calibration_stage(evidence: AlternativesEvidence) -> AlternativesEvidence:
    blocks = tuple(block for block in evidence.blocks if block.plan.role != "confirmation")
    runs = tuple(
        run.model_copy(
            update={
                "blocks": tuple(
                    progress for progress in run.blocks if progress.plan.role != "confirmation"
                ),
                "selection": None,
            }
        )
        for run in evidence.runs
    )
    state = evidence.state.model_copy(
        update={
            "phase": "calibration",
            "confirmation_plans": (),
            "confirmation_opened_at": None,
            "calibration_review_digest": None,
        }
    )
    return _revalidate(evidence, state=state, runs=runs, blocks=blocks)


def _changed_block(
    evidence: AlternativesEvidence,
    index: int,
    block: SamplingBlockEvidence,
    *,
    archived: bool | None = None,
    pending: SamplingDispatchReservation | None = None,
) -> AlternativesEvidence:
    runs = []
    for run in evidence.runs:
        progress = tuple(
            item.model_copy(
                update={
                    "archived": item.archived if archived is None else archived,
                    "observations": tuple(
                        SamplingObservationReference(
                            observation_id=attempt.observation.observation_id,
                            attempt_id=attempt.observation.attempt_evidence.attempt_id,
                            attempt_digest=attempt.observation.attempt_evidence.attempt_digest,
                            schedule_position=attempt.schedule_position,
                            independence_evidence_digest=attempt.independence_evidence_digest,
                        )
                        for attempt in block.attempts
                    ),
                }
            )
            if item.plan == block.plan
            else item
            for item in run.blocks
        )
        updates: dict[str, Any] = {"blocks": progress}
        if pending is not None and any(item.plan == block.plan for item in run.blocks):
            updates["pending"] = pending
        runs.append(run.model_copy(update=updates))
    blocks = (*evidence.blocks[:index], block, *evidence.blocks[index + 1 :])
    state = evidence.state
    if state.calibration_review_digest is not None:
        state = state.model_copy(
            update={
                "calibration_review_digest": content_digest(
                    [
                        item.model_dump(mode="json")
                        for child in state.members
                        for item in blocks
                        if item.plan.procedure == child.procedure
                        and item.plan.role == "calibration"
                    ]
                )
            }
        )
    return _revalidate(evidence, state=state, runs=tuple(runs), blocks=blocks)


@pytest.mark.parametrize("role", ["calibration", "confirmation"])
@pytest.mark.parametrize(
    "violation", ["reverse", "overlap", "unfinished", "unarchived", "ineligible"]
)
def test_postselection_members_follow_frozen_sequential_order(
    two_member_json: str, role: str, violation: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    if role == "calibration":
        evidence = _calibration_stage(evidence)
    index = next(
        index
        for index, block in enumerate(evidence.blocks)
        if block.plan.role == role and block.plan.procedure == evidence.state.members[0].procedure
    )
    block = evidence.blocks[index]
    attempts = block.attempts
    if violation in {"reverse", "overlap"}:
        shift = 100 if violation == "reverse" else 8 if role == "calibration" else 10
        attempts = tuple(
            attempt.model_copy(
                update={
                    "observation": attempt.observation.model_copy(
                        update={
                            "recorded_at": attempt.observation.recorded_at
                            + timedelta(seconds=shift)
                        }
                    )
                }
            )
            for attempt in attempts
        )
    elif violation == "unfinished":
        attempts = attempts[:-1]
    elif violation == "ineligible":
        first = attempts[0]
        saved = first.observation.attempt_evidence
        assert saved.accounting is not None
        saved = saved.model_copy(
            update={
                "accounting": saved.accounting.model_copy(
                    update={"source_store_effect": "may-change"}
                )
            }
        )
        attempts = (
            first.model_copy(
                update={
                    "observation": first.observation.model_copy(update={"attempt_evidence": saved})
                }
            ),
            *attempts[1:],
        )
    block = block.model_copy(update={"attempts": attempts})
    with pytest.raises(ValueError, match="frozen sequential collection order"):
        _changed_block(
            evidence, index, block, archived=False if violation == "unarchived" else None
        )


@pytest.mark.parametrize("role", ["calibration", "confirmation"])
def test_later_member_pending_dispatch_must_follow_preceding_member(
    two_member_json: str, role: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    if role == "calibration":
        evidence = _calibration_stage(evidence)
        earlier_index = next(
            index
            for index, block in enumerate(evidence.blocks)
            if block.plan.role == role
            and block.plan.procedure == evidence.state.members[0].procedure
        )
        earlier = evidence.blocks[earlier_index]
        earlier = earlier.model_copy(
            update={
                "attempts": tuple(
                    attempt.model_copy(
                        update={
                            "observation": attempt.observation.model_copy(
                                update={
                                    "recorded_at": attempt.observation.recorded_at
                                    + timedelta(seconds=10)
                                }
                            )
                        }
                    )
                    for attempt in earlier.attempts
                )
            }
        )
        evidence = evidence.model_copy(
            update={
                "blocks": (
                    *evidence.blocks[:earlier_index],
                    earlier,
                    *evidence.blocks[earlier_index + 1 :],
                )
            }
        )
    index = len(evidence.blocks) - 1
    block = evidence.blocks[index].model_copy(update={"attempts": ()})
    previous = next(
        item
        for item in evidence.blocks
        if item.plan.role == role and item.plan.procedure == evidence.state.members[0].procedure
    )
    pending = SamplingDispatchReservation(
        block_id=block.plan.block_id,
        block_digest=block.plan.digest,
        schedule_position=0,
        arm=block.plan.schedule[0],
        attempt=1,
        attempt_id=f"attempt-{'f' * 32}",
        attempt_digest="f" * 64,
        reserved_at=previous.attempts[-1].observation.recorded_at - timedelta(seconds=1),
        provider_calls=0,
        runner_seconds=1,
    )
    with pytest.raises(ValueError, match="frozen sequential collection order"):
        _changed_block(evidence, index, block, archived=False, pending=pending)
    allowed = pending.model_copy(
        update={"reserved_at": previous.attempts[-1].observation.recorded_at}
    )
    partial = _changed_block(evidence, index, block, archived=False, pending=allowed)
    assert partial.runs[-1].pending == allowed


@pytest.mark.parametrize("field", ["model_requested", "model_returned"])
@pytest.mark.parametrize("role", ["initial", "screen", "calibration", "confirmation"])
def test_known_model_mismatch_never_supplies_control_or_family_credit(
    tmp_path: Path, field: str, role: str
) -> None:
    evidence = _snapshot(tmp_path, members=1 if role != "initial" else 0)
    screen_trial = None
    if role == "calibration":
        evidence = _calibration_stage(evidence)
    elif role == "screen":
        screen_trial = evidence.state.trials[0]
        run = evidence.runs[0].model_copy(update={"blocks": evidence.runs[0].blocks[:2]})
        state = evidence.state.model_copy(
            update={
                "phase": "discovery",
                "trials": (),
                "active_proposal": screen_trial.proposal,
                "selected": (),
                "selected_at": None,
                "members": (),
                "initialized_children": ("discovery",),
                "confirmation_plans": (),
                "confirmation_opened_at": None,
                "calibration_review_digest": None,
            }
        )
        evidence = _revalidate(evidence, state=state, runs=(run,), blocks=evidence.blocks[:2])
    index = 0 if role == "initial" else 1 if role == "screen" else len(evidence.blocks) - 1
    block = evidence.blocks[index]
    first_attempt = block.attempts[0]
    saved = first_attempt.observation.attempt_evidence.model_copy(update={field: "different-model"})
    first_attempt = first_attempt.model_copy(
        update={
            "observation": first_attempt.observation.model_copy(update={"attempt_evidence": saved})
        }
    )
    block = block.model_copy(update={"attempts": (first_attempt, *block.attempts[1:])})
    partial = _changed_block(evidence, index, block)
    assert partial.blocks[index].attempts[0].observation.attempt_evidence == saved
    report = alternatives_report(partial)
    report_block = (
        report["discovery"][index]
        if role in {"initial", "screen"}
        else report["members"][0]["blocks"][-1]
    )
    assert report_block["eligible"] is False
    if role == "confirmation":
        assert partial.member_preservation(1).confirmed is None
    elif role == "initial":
        with pytest.raises(ValueError, match="passing initial original controls"):
            _revalidate(partial, state=partial.state.model_copy(update={"phase": "discovery"}))
    elif role == "screen":
        assert screen_trial is not None
        with pytest.raises(ValueError, match="eligible frozen screen"):
            _revalidate(
                partial,
                state=partial.state.model_copy(
                    update={"trials": (screen_trial,), "active_proposal": None}
                ),
            )
    else:
        with pytest.raises(ValueError, match="matching calibration models"):
            _revalidate(partial, state=partial.state.model_copy(update={"phase": "review"}))


@pytest.mark.parametrize("role", ["calibration", "confirmation"])
def test_known_model_mismatch_cannot_precede_later_member_collection(
    two_member_json: str, role: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    if role == "calibration":
        evidence = _calibration_stage(evidence)
    index = next(
        index
        for index, block in enumerate(evidence.blocks)
        if block.plan.role == role and block.plan.procedure == evidence.state.members[0].procedure
    )
    block = evidence.blocks[index]
    attempt = block.attempts[0]
    saved = attempt.observation.attempt_evidence.model_copy(
        update={"model_returned": "different-model"}
    )
    attempt = attempt.model_copy(
        update={"observation": attempt.observation.model_copy(update={"attempt_evidence": saved})}
    )
    block = block.model_copy(update={"attempts": (attempt, *block.attempts[1:])})
    with pytest.raises(ValueError, match="frozen sequential collection order"):
        _changed_block(evidence, index, block)


@pytest.mark.parametrize(
    ("conflict", "message"),
    [
        ("naive-clock", "evidence time requires an offset"),
        ("duplicate-block", "duplicate block identities"),
        ("reference-count", "block differs from its persisted references"),
        ("child-policy", "child differs from its frozen profile"),
        ("discovery-partition", "discovery intent must retain the original partition"),
        ("run-source", "child run differs from its parent authority"),
        ("selection-checkpoint", "child selection lacks frozen parent authority"),
        ("comparable-members", "must remain structurally incomparable"),
        ("partial-final-plans", "final plans require the complete selected family"),
        ("foreign-final-candidate", "final plan differs from its selected member"),
        ("review-hash", "calibration review differs from its recorded evidence"),
    ],
)
def test_offline_snapshot_refuses_distinct_binding_conflicts(
    tmp_path: Path, conflict: str, message: str
) -> None:
    evidence = _snapshot(
        tmp_path,
        members=2
        if conflict
        in {
            "selection-checkpoint",
            "comparable-members",
            "partial-final-plans",
            "foreign-final-candidate",
            "review-hash",
        }
        else 0,
    )
    changes: dict[str, Any] = {}
    if conflict == "naive-clock":
        changes["recorded_at"] = evidence.recorded_at.replace(tzinfo=None)
    elif conflict == "duplicate-block":
        changes["blocks"] = (*evidence.blocks, evidence.blocks[0])
    elif conflict == "reference-count":
        run = evidence.runs[0]
        progress = run.blocks[0].model_copy(
            update={"observations": run.blocks[0].observations[:-1]}
        )
        changes["runs"] = (run.model_copy(update={"blocks": (progress,)}),)
    elif conflict == "child-policy":
        child = evidence.state.discovery
        child = child.model_copy(
            update={
                "procedure": child.procedure.model_copy(
                    update={"freshness_seconds": child.procedure.freshness_seconds + 1}
                )
            }
        )
        changes["state"] = evidence.state.model_copy(update={"discovery": child})
    elif conflict == "discovery-partition":
        candidate = prepare_candidate(
            CaseWorkspace(tmp_path / "case").load(),
            evidence.state.profile.execution_plan,
            (evidence.state.profile.catalog[0],),
        )
        changes["state"] = evidence.state.model_copy(
            update={
                "discovery": evidence.state.discovery.model_copy(update={"candidate": candidate})
            }
        )
    elif conflict == "run-source":
        changes["runs"] = (
            evidence.runs[0].model_copy(update={"source_case": str(tmp_path / "other")}),
        )
    elif conflict == "selection-checkpoint":
        run = evidence.runs[-1]
        assert run.selection is not None
        changes["runs"] = (
            *evidence.runs[:-1],
            run.model_copy(
                update={
                    "selection": run.selection.model_copy(update={"checkpoint_digest": "f" * 64})
                }
            ),
        )
    elif conflict == "comparable-members":
        first, second = evidence.state.members
        second = second.model_copy(
            update={
                "candidate": first.candidate,
                "materialization_digest": first.materialization_digest,
            }
        )
        changes["state"] = evidence.state.model_copy(
            update={
                "members": (first, second),
                "selected": (evidence.state.selected[0], evidence.state.selected[0]),
            }
        )
    elif conflict == "partial-final-plans":
        changes["state"] = evidence.state.model_copy(
            update={"phase": "review", "confirmation_plans": evidence.state.confirmation_plans[:1]}
        )
    elif conflict == "foreign-final-candidate":
        plan = evidence.state.confirmation_plans[0].model_copy(
            update={"candidate_digest": "f" * 64}
        )
        changes["state"] = evidence.state.model_copy(
            update={"confirmation_plans": (plan, *evidence.state.confirmation_plans[1:])}
        )
        changes["runs"] = evidence.runs[:1]
        changes["blocks"] = tuple(
            block
            for block in evidence.blocks
            if block.plan.procedure == evidence.state.discovery.procedure
        )
    else:
        changes["state"] = evidence.state.model_copy(update={"calibration_review_digest": "f" * 64})
    with pytest.raises(ValueError, match=message):
        _revalidate(evidence, **changes)


def test_initial_block_still_binds_unused_candidate_identity(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path)
    plan = evidence.blocks[0].plan.model_copy(update={"candidate_digest": "f" * 64})
    block = evidence.blocks[0].model_copy(update={"plan": plan, "attempts": ()})
    progress = evidence.runs[0].blocks[0].model_copy(update={"plan": plan, "observations": ()})
    run = evidence.runs[0].model_copy(update={"blocks": (progress,)})
    with pytest.raises(ValueError, match="sampling block differs from its child intent"):
        _revalidate(evidence, runs=(run,), blocks=(block,))


@pytest.mark.parametrize("conflict", ["holdout", "schedule", "execution", "provider-budget"])
def test_parent_final_manifest_is_canonical_before_child_selection(
    two_member_json: str, conflict: str
) -> None:
    evidence = AlternativesEvidence.model_validate_json(two_member_json)
    partial = _revalidate(
        evidence,
        state=evidence.state.model_copy(update={"phase": "confirmation"}),
        runs=tuple(
            run
            if run.run_id == evidence.state.discovery.run_id
            else run.model_copy(update={"selection": None, "blocks": run.blocks[:1]})
            for run in evidence.runs
        ),
        blocks=tuple(block for block in evidence.blocks if block.plan.role != "confirmation"),
    )
    plan = partial.state.confirmation_plans[0]
    if conflict == "holdout":
        changes = {"block_id": "confirmation-" + "f" * 64}
    elif conflict == "schedule":
        seed = plan.schedule_seed + 1
        samples = partial.state.profile.configuration.original_samples
        changes = {"schedule_seed": seed, "schedule": sampling_schedule(samples, samples, seed)}
    elif conflict == "execution":
        identity = plan.original_identity.model_copy(update={"execution_plan_digest": "f" * 64})
        changes = {"original_identity": identity, "candidate_identity": identity}
    else:
        changes = {"provider_calls_per_attempt": 1}
    changed = SamplingBlockPlan.model_validate_json(
        plan.model_copy(update=changes).model_dump_json()
    )
    state = partial.state.model_copy(
        update={"confirmation_plans": (changed, *partial.state.confirmation_plans[1:])}
    )
    with pytest.raises(ValueError, match="final plan differs from its selected member"):
        _revalidate(partial, state=state)


@pytest.mark.parametrize("entrypoint", ["case", "discovery"])
def test_offline_source_binding_refuses_a_different_case(tmp_path: Path, entrypoint: str) -> None:
    evidence = _snapshot(tmp_path)
    native = tmp_path / "native"
    native.mkdir(mode=0o700)
    _, source = codex_case(native)
    if entrypoint == "case":
        with pytest.raises(ValueError, match="different case"):
            evidence.validate_for_case(source)
    else:
        with pytest.raises(ValueError, match="different source"):
            validate_discovery(evidence, case_evidence=source)


def _pure_trial(evidence: AlternativesEvidence, **fields: Any) -> AlternativesEvidence:
    proposal = next_proposal(evidence.state.profile.catalog, ())
    assert proposal is not None
    trial = DiscoveryTrial(
        proposal=proposal, status="invalid", refusal="candidate-invalid", **fields
    )
    return _revalidate(
        evidence, state=evidence.state.model_copy(update={"phase": "discovery", "trials": (trial,)})
    )


def test_pure_candidate_refusal_keeps_controls_and_receives_no_sample_credit(
    tmp_path: Path,
) -> None:
    evidence = _pure_trial(_snapshot(tmp_path))
    assert len(evidence.state.trials) == 1
    assert len(evidence.blocks) == 1
    assert evidence.state.trials[0].candidate_digest is None
    assert alternatives_report(evidence)["usage"]["charged_provider_calls"] == 0


@pytest.mark.parametrize(
    ("identity", "message"),
    [
        ("partition", "noncanonical source partition"),
        ("orphan-materialization", "materialization lacks its candidate identity"),
        ("candidate", "differs from its source-bound candidate identity"),
    ],
)
def test_pure_refusal_cannot_carry_conflicting_candidate_metadata(
    tmp_path: Path, identity: str, message: str
) -> None:
    evidence = _snapshot(tmp_path)
    fields: dict[str, Any] = {}
    if identity == "partition":
        fields["effective_removals"] = tuple(reversed(evidence.state.profile.catalog[:2]))
    elif identity == "orphan-materialization":
        fields["materialization_digest"] = "f" * 64
    else:
        fields.update(candidate_digest="f" * 64, materialization_digest="e" * 64)
    with pytest.raises(ValueError, match=message):
        _pure_trial(evidence, **fields)


def test_duplicate_trial_requires_a_previously_seen_materialization(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path)
    proposal = next_proposal(evidence.state.profile.catalog, ())
    assert proposal is not None
    candidate = prepare_candidate(
        CaseWorkspace(tmp_path / "case").load(),
        evidence.state.profile.execution_plan,
        proposal.requested_removals,
    )
    trial = DiscoveryTrial(
        proposal=proposal,
        status="duplicate",
        effective_removals=candidate.removed_context_ids,
        candidate_digest=candidate.digest,
        materialization_digest="f" * 64,
    )
    with pytest.raises(ValueError, match="duplicate lacks a previously reconstructed identity"):
        _revalidate(
            evidence,
            state=evidence.state.model_copy(update={"phase": "discovery", "trials": (trial,)}),
        )


def test_source_binding_checks_claimed_closure_and_background_identity(tmp_path: Path) -> None:
    evidence = _snapshot(tmp_path)
    source = CaseWorkspace(tmp_path / "case").load()
    closure = _pure_trial(evidence, effective_removals=evidence.state.profile.catalog[:-1])
    with pytest.raises(ValueError, match="source dependency closure"):
        validate_discovery(closure, case_evidence=source)
    changed = _revalidate(
        evidence,
        state=evidence.state.model_copy(
            update={
                "discovery": evidence.state.discovery.model_copy(
                    update={"materialization_digest": "f" * 64}
                )
            }
        ),
    )
    with pytest.raises(ValueError, match="background differs from exact reconstructed inputs"):
        changed.validate_for_case(source)


@pytest.mark.parametrize(
    ("history", "message"),
    [
        ("lost-run", "snapshot cannot replace its frozen history"),
        ("child-identity", "snapshot changes its child identity"),
        ("observation-facts", "snapshot changes resolved observations"),
        ("store-identity", "snapshot cannot replace its frozen history"),
    ],
)
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_snapshot_extension_preserves_child_and_resolved_observation_history(
    tmp_path: Path, history: str, message: str
) -> None:
    previous = _snapshot(tmp_path)
    path = write_alternatives_result(tmp_path / "private" / "result.json", previous)
    changes: dict[str, Any] = {"recorded_at": previous.recorded_at + timedelta(seconds=1)}
    if history == "lost-run":
        changes.update(
            state=previous.state.model_copy(update={"initialized_children": ()}), runs=(), blocks=()
        )
    elif history == "child-identity":
        run = previous.runs[0]
        approval = run.approvals[0].model_copy(update={"approval_id": "changed-approval"})
        changes["runs"] = (run.model_copy(update={"approvals": (approval,)}),)
    elif history == "store-identity":
        device, inode = previous.state.observation_store_identity
        changes["state"] = previous.state.model_copy(
            update={"observation_store_identity": (device, inode + 1)}
        )
    else:
        block = previous.blocks[0]
        attempt = block.attempts[0]
        attempt = attempt.model_copy(
            update={
                "observation": attempt.observation.model_copy(
                    update={"outcome": ObservationOutcome.NO_MATCH}
                )
            }
        )
        changes["blocks"] = (block.model_copy(update={"attempts": (attempt, *block.attempts[1:])}),)
    updated = _revalidate(previous, **changes)
    before = path.read_bytes()
    with pytest.raises(ValueError, match=message):
        write_alternatives_result(path, updated)
    assert path.read_bytes() == before
    assert load_alternatives_result(path) == previous


@pytest.mark.parametrize("resolution", ["missing", "valid", "before-reservation", "wrong-ordinal"])
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_snapshot_extension_requires_exact_resolution_of_pending_dispatch(
    tmp_path: Path, resolution: str
) -> None:
    full = _snapshot(tmp_path)
    block = full.blocks[0]
    first = block.attempts[0]
    pending = SamplingDispatchReservation(
        block_id=block.plan.block_id,
        block_digest=block.plan.digest,
        schedule_position=0,
        arm=block.plan.schedule[0],
        attempt=2 if resolution == "wrong-ordinal" else 1,
        attempt_id=first.observation.attempt_evidence.attempt_id,
        attempt_digest=first.observation.attempt_evidence.attempt_digest,
        reserved_at=(
            first.observation.recorded_at + timedelta(microseconds=1)
            if resolution == "before-reservation"
            else block.plan.frozen_at
        ),
        provider_calls=0,
        runner_seconds=1,
    )
    previous = _changed_block(
        full, 0, block.model_copy(update={"attempts": ()}), archived=False, pending=pending
    )
    path = write_alternatives_result(tmp_path / "private" / "result.json", previous)
    run = previous.runs[0]
    progress = run.blocks[0]
    if resolution != "missing":
        block = block.model_copy(update={"attempts": (first,)})
        progress = progress.model_copy(
            update={"observations": full.runs[0].blocks[0].observations[:1]}
        )
    else:
        block = previous.blocks[0]
    run = run.model_copy(update={"pending": None, "blocks": (progress,)})
    updated = _revalidate(
        previous,
        runs=(run,),
        blocks=(block,),
        recorded_at=previous.recorded_at + timedelta(seconds=1),
    )
    if resolution == "valid":
        write_alternatives_result(path, updated)
        assert load_alternatives_result(path) == updated
        assert updated.runs[0].blocks[0].observations[0].attempt_id == pending.attempt_id
    else:
        before = path.read_bytes()
        with pytest.raises(ValueError, match="snapshot loses an unresolved dispatch"):
            write_alternatives_result(path, updated)
        assert path.read_bytes() == before


@pytest.mark.parametrize("refusal", ["capacity", "unsupported-publication"])
def test_publication_refusals_preserve_absence_and_remove_private_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    evidence = _snapshot(tmp_path)
    destination = tmp_path / "private" / "result.json"
    if refusal == "capacity":
        monkeypatch.setattr(results_module, "MAX_ALTERNATIVES_BYTES", 1)
        message = "evidence exceeds its size limit"
    else:

        def unsupported(_staging: Path, _destination: Path) -> None:
            raise NotImplementedError

        monkeypatch.setattr(results_module, "rename_noreplace", unsupported)
        message = "atomic publication is unsupported"
    with pytest.raises(ValueError, match=message):
        write_alternatives_result(destination, evidence)
    assert not destination.exists()
    assert not list(destination.parent.glob("*.tmp"))
