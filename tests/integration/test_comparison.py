"""Directed comparisons use two frozen contexts and independent confirmation evidence."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, override

import pytest

from ithrl.case import CaseEvidence
from ithrl.cli.comparison_output import result_report
from ithrl.comparison import engine as comparison_engine
from ithrl.comparison.contracts import (
    BoundComparison,
    ComparisonCalibration,
    ComparisonConfiguration,
    ComparisonConfirmation,
    ComparisonLimits,
    ComparisonOutcome,
)
from ithrl.comparison.engine import (
    prepare_comparison,
    run_comparison,
)
from ithrl.comparison.results import (
    ComparisonEvidence,
    load_comparison_result,
    validate_comparison_source,
    write_comparison_result,
)
from ithrl.context import content_digest
from ithrl.execution import (
    CapabilityProfile,
    ResolvedExecutionPlan,
    ResourceLimits,
    SafetyPolicy,
    resolve_execution_plan,
)
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.experiment import (
    CodexReplayConfig,
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    SamplingArmTarget,
    StructuralOracleConfig,
)
from ithrl.mutation import ContextSelection, MutationError, TextAppend, TextMutation
from ithrl.observations import SamplingBlockEvidence
from ithrl.run_state import RunStateError, SampledRunState
from ithrl.runner import (
    Candidate,
    NativeOutputReference,
    PreparedAttempt,
    ProviderAcceptanceState,
    RunAccounting,
    RunResult,
    prepare_candidate,
)
from ithrl.runner.contracts import RunnerError, RunnerErrorCode
from ithrl.tool_output_text import ToolOutputTextSpanRemoval
from ithrl.workflow import prepare_experiment
from native_support.comparison import (
    CountingRunner,
    _fixture,
    _tool_output_text_fixture,
)


class OverloadRunner(CountingRunner):
    """Simulate accounted provider observations without native or network execution."""

    def __init__(self, phase: str, harness: Literal["codex", "copilot"]) -> None:
        super().__init__()
        self.harness = harness
        self.overload_phase = phase
        self.overloaded = False

    @property
    @override
    def capability_profile(self) -> CapabilityProfile:
        return CapabilityProfile.model_validate(
            {
                **super().capability_profile.model_dump(),
                "runner_type": self.harness,
                "deterministic": False,
                "provider_transport": "required",
                "provider_calls_per_attempt": 1,
                "provider": "fixture-provider",
                "endpoint": "https://example.invalid/responses",
                "protected_state_enforcement": "preventive",
            }
        )

    @override
    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        if attempt.phase == self.overload_phase and not self.overloaded:
            self.overloaded = True
            self.attempts.append(attempt)
            raise RunnerError(
                RunnerErrorCode.PROVIDER_OVERLOADED,
                "Fixture overload.",
                provider_acceptance_state=ProviderAcceptanceState.UNKNOWN,
                model_requested=attempt.execution_plan.model_requested,
                provider=self.capability_profile.provider,
                endpoint=self.capability_profile.endpoint,
                effective_policy_digest=attempt.safety_policy.digest,
                behavior_output_observed=False,
                native_output=NativeOutputReference(
                    artifact_id="fixture-overload",
                    sha256="a" * 64,
                    media_type="application/json",
                    size_bytes=100,
                ),
                accounting=RunAccounting(
                    provider_calls_started=1,
                    native_output_bytes=100,
                    process_outcome="exited",
                    cleanup_outcome="verified",
                ),
            )
        result = await super().run(attempt, runtime_deadline=runtime_deadline)
        return result.model_copy(
            update={
                "provider": self.capability_profile.provider,
                "endpoint": self.capability_profile.endpoint,
                "accounting": RunAccounting(
                    provider_calls_started=1,
                    provider_calls_completed=1,
                ),
            }
        )


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("common_removal", [False, True])
def test_tool_span_comparison_persists_calibration_confirmation_and_terminal_resume(
    tmp_path: Path, harness: Literal["codex", "copilot"], common_removal: bool
) -> None:
    fixture = _tool_output_text_fixture(tmp_path, harness=harness, common_removal=common_removal)
    before = fixture.evidence.digest, tuple(a.content for a in fixture.evidence.source_artifacts)
    pilot = fixture.run(calibration_only=True)
    assert pilot.calibration is not None
    assert pilot.calibration.complete
    assert pilot.confirmation is None
    assert len(fixture.runner.attempts) == 2
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.CONFIRMED_DEGRADATION
    assert result.confirmation is not None
    assert len(result.confirmation.attempts) == 14
    path = write_comparison_result(tmp_path / "result.json", result)
    loaded = load_comparison_result(path, case_evidence=fixture.evidence)
    assert loaded == result
    assert fixture.run().blocks == result.blocks
    assert len(fixture.runner.attempts) == 16
    assert (
        fixture.evidence.digest,
        tuple(a.content for a in fixture.evidence.source_artifacts),
    ) == before


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_tool_span_comparison_refuses_different_record_partitions_before_dispatch(
    tmp_path: Path, harness: Literal["codex", "copilot"]
) -> None:
    fixture = _tool_output_text_fixture(tmp_path, harness=harness)
    removed = fixture.evidence.editable_text()[0].context_id
    candidate = fixture.configuration.candidate.model_copy(
        update={"removed_context_ids": (removed,)}
    )
    configuration = ComparisonConfiguration.model_validate(
        {
            **fixture.configuration.model_dump(),
            "candidate": candidate,
        }
    )
    with pytest.raises(ValueError, match="identical record partitions"):
        prepare_comparison(fixture.evidence, fixture.prepared, configuration)
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_tool_span_candidate_requires_its_source_node_to_be_retained(
    tmp_path: Path, harness: Literal["codex", "copilot"]
) -> None:
    fixture = _tool_output_text_fixture(tmp_path, harness=harness)
    candidate = fixture.admission.binding.candidate
    assert Candidate.model_validate_json(candidate.model_dump_json()) == candidate
    edited_node = candidate.mutation.edits[0].context_id
    payload = candidate.model_dump()
    payload["retained_context_ids"] = tuple(
        node_id for node_id in candidate.retained_context_ids if node_id != edited_node
    )
    with pytest.raises(ValueError, match="mutation must address a retained context node"):
        Candidate.model_validate(payload)
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_tool_span_comparison_refuses_tampered_source_binding_and_saved_results(
    tmp_path: Path, harness: Literal["codex", "copilot"]
) -> None:
    fixture = _tool_output_text_fixture(tmp_path, harness=harness)
    edit = fixture.configuration.candidate.mutation.edits[0]
    assert isinstance(edit, ToolOutputTextSpanRemoval)
    changed = edit.model_copy(update={"removed_text_digest": "f" * 64})
    candidate = fixture.configuration.candidate.model_copy(
        update={"mutation": TextMutation(edits=(changed,))}
    )
    configuration = ComparisonConfiguration.model_validate(
        {
            **fixture.configuration.model_dump(),
            "candidate": candidate,
        }
    )
    with pytest.raises(MutationError, match="original field and span"):
        prepare_comparison(fixture.evidence, fixture.prepared, configuration)
    assert fixture.runner.attempts == []
    result = fixture.run()
    path = write_comparison_result(tmp_path / "tampered-result.json", result)
    raw = path.read_text()
    assert edit.removed_text_digest in raw
    path.write_text(raw.replace(edit.removed_text_digest, "f" * 64))
    with pytest.raises(ValueError, match="comparison"):
        load_comparison_result(path, case_evidence=fixture.evidence)
    assert len(fixture.runner.attempts) == 16


@pytest.mark.parametrize("objective", ["repair", "degradation"])
@pytest.mark.parametrize("both_nonfull", [False, True])
def test_directed_effect_and_completed_resume(
    tmp_path: Path, objective: Literal["repair", "degradation"], both_nonfull: bool
) -> None:
    fixture = _fixture(tmp_path, objective=objective, both_nonfull=both_nonfull)
    result = fixture.run()
    assert result.outcome == (
        ComparisonOutcome.CONFIRMED_IMPROVEMENT
        if objective == "repair"
        else ComparisonOutcome.CONFIRMED_DEGRADATION
    )
    assert result.difference == 1
    assert result.lower_bound is not None
    assert result.lower_bound > 0.1
    assert result.calibration is not None
    assert len(result.calibration.attempts) == 2
    assert result.confirmation is not None
    assert len(result.confirmation.attempts) == 14
    assert result.selected_at is not None
    assert all(
        attempt.observation.recorded_at >= result.selected_at
        for attempt in result.confirmation.attempts
    )
    assert len(fixture.runner.attempts) == 16
    result.validate_for_case(fixture.evidence)
    repeated = fixture.run()
    assert repeated.blocks == result.blocks
    assert len(fixture.runner.attempts) == 16


def test_failed_calibration_never_selects_or_confirms(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, indistinguishable=True)
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.CALIBRATION_FAILED
    assert result.selected_at is None
    assert result.confirmation is None
    assert result.difference is result.lower_bound is None
    assert len(fixture.runner.attempts) == 2
    assert fixture.run().outcome is ComparisonOutcome.CALIBRATION_FAILED
    assert len(fixture.runner.attempts) == 2


def test_calibration_only_stops_before_selection_and_can_resume_confirmation(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    pilot = fixture.run(calibration_only=True)
    assert pilot.outcome is ComparisonOutcome.INCOMPLETE
    assert pilot.stop_reason == "calibration-only"
    assert pilot.calibration is not None
    assert pilot.calibration.complete
    assert pilot.state.selection is None
    assert pilot.confirmation is None
    assert pilot.state.comparison_progress is not None
    assert pilot.state.comparison_progress.terminal is None
    assert len(fixture.runner.attempts) == 2
    repeated = fixture.run(calibration_only=True)
    assert repeated.blocks == pilot.blocks
    assert repeated.state.approvals == pilot.state.approvals
    assert len(fixture.runner.attempts) == 2
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.CONFIRMED_IMPROVEMENT
    assert result.state.approvals == pilot.state.approvals
    assert len(fixture.runner.attempts) == 16


def test_calibration_only_refuses_selected_confirmation_without_dispatch(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.run()
    with pytest.raises(RunStateError, match="cannot continue selected confirmation"):
        fixture.run(calibration_only=True)
    assert len(fixture.runner.attempts) == 16


def test_confirmation_after_pilot_keeps_the_original_wall_time_allowance(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    pilot = fixture.run(calibration_only=True)
    late = datetime.now(UTC) + timedelta(hours=1)

    def clock() -> datetime:
        nonlocal late
        late += timedelta(microseconds=1)
        return late

    result = fixture.run(clock=clock)
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "wall-time-exhausted"
    assert result.state.approvals == pilot.state.approvals
    assert len(fixture.runner.attempts) == 2
    assert result.state.comparison_progress is not None
    assert result.state.comparison_progress.terminal is ComparisonOutcome.INCOMPLETE
    assert result.state.comparison_progress.stopped_at is not None
    assert fixture.run(clock=clock).blocks == result.blocks
    assert len(fixture.runner.attempts) == 2


@pytest.mark.parametrize("dispatched", [False, True])
def test_selected_confirmation_expiry_is_terminal_without_reselection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispatched: bool
) -> None:
    fixture = _fixture(tmp_path)
    collect = comparison_engine._collect_sampling_block_owned

    async def interrupt_before_confirmation(**kwargs: Any):
        if kwargs["plan"].role == "confirmation":
            raise KeyboardInterrupt
        return await collect(**kwargs)

    def interrupt_partial(block: SamplingBlockEvidence) -> None:
        if block.plan.role == "confirmation" and len(block.attempts) == 1:
            raise KeyboardInterrupt

    if dispatched:
        with pytest.raises(KeyboardInterrupt):
            fixture.run(on_progress=interrupt_partial)
    else:
        with monkeypatch.context() as scoped:
            scoped.setattr(
                comparison_engine, "_collect_sampling_block_owned", interrupt_before_confirmation
            )
            with pytest.raises(KeyboardInterrupt):
                fixture.run()
    with fixture.state.acquire_lock(fixture.store):
        state = fixture.state.load(fixture.store)
    assert state.selection is not None
    assert state.pending is None
    count = len(fixture.runner.attempts)
    expired = state.selection.plan.expires_at + timedelta(seconds=1)
    result = fixture.run(clock=lambda: expired)
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "freshness-expired"
    assert result.state.selection == state.selection
    assert result.state.comparison_progress is not None
    assert result.state.comparison_progress.terminal is ComparisonOutcome.INCOMPLETE
    assert result.state.comparison_progress.stopped_at == expired
    assert len(fixture.runner.attempts) == count
    assert fixture.run(clock=lambda: expired).blocks == result.blocks
    assert len(fixture.runner.attempts) == count
    destination = tmp_path / "evidence" / "expired.json"
    write_comparison_result(destination, result)
    assert load_comparison_result(destination, fixture.evidence) == result
    payload = result.model_dump(mode="json")
    payload["state"]["comparison_progress"]["stopped_at"] = (
        state.selection.plan.expires_at - timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(ValueError, match="terminal incompleteness"):
        ComparisonEvidence.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("declared", [True, False])
def test_declared_replay_mismatch_refuses_before_candidate_admission(
    tmp_path: Path, declared: bool
) -> None:
    from dataclasses import replace

    fixture = _fixture(tmp_path)
    replay = CodexReplayConfig(provider="openai", model="declared-model")
    configuration = fixture.configuration.model_copy(
        update={"model": replay.model} if declared else {}
    )
    prepared = fixture.prepared
    if not declared:
        prepared = replace(
            prepared,
            execution_plan=prepared.execution_plan.model_copy(update={"codex_replay": replay}),
        )
    admitted = len(fixture.runner.admissions)
    with pytest.raises(ValueError, match=r"model differs|replay differs"):
        prepare_comparison(fixture.evidence, prepared, configuration)
    assert len(fixture.runner.admissions) == admitted
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ("timeout", "timeout differs"),
        ("fingerprint", "runner differs"),
        ("capability", "runner differs"),
        ("reasoning-effort", "reasoning effort differs"),
        ("provider", "provider differs"),
    ],
)
def test_comparison_refuses_execution_drift_before_admitting_candidates(
    tmp_path: Path, changed: str, message: str
) -> None:
    fixture = _fixture(tmp_path)
    prepared, configuration = fixture.prepared, fixture.configuration
    if changed == "timeout":
        prepared = replace(
            prepared,
            resource_limits=prepared.resource_limits.model_copy(
                update={"max_wall_time_seconds": 2}
            ),
        )
    elif changed in {"fingerprint", "capability"}:
        change = (
            {"runner_fingerprint": "different-runner"}
            if changed == "fingerprint"
            else {
                "capability": prepared.execution_plan.capability.model_copy(
                    update={"runner_version": "different-version"}
                )
            }
        )
        prepared = replace(
            prepared, execution_plan=prepared.execution_plan.model_copy(update=change)
        )
    else:
        change = (
            {"reasoning_effort": "low"}
            if changed == "reasoning-effort"
            else {"provider": "different-provider"}
        )
        configuration = configuration.model_copy(update=change)
    admitted = len(fixture.runner.admissions)
    with pytest.raises(ValueError, match=message):
        prepare_comparison(fixture.evidence, prepared, configuration)
    assert len(fixture.runner.admissions) == admitted
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(
    ("limit", "provider_calls", "reason"),
    [
        ("max_provider_calls", 1, "provider-call-budget"),
        ("max_wall_time_seconds", 0, "wall-time-budget"),
    ],
)
def test_comparison_budget_reserves_confirmation_before_calibration(
    tmp_path: Path, limit: str, provider_calls: int, reason: str
) -> None:
    fixture = _fixture(tmp_path)
    configuration = fixture.configuration.model_copy(
        update={"limits": fixture.configuration.limits.model_copy(update={limit: 1})}
    )
    assert (
        comparison_engine.comparison_budget_refusal(
            configuration,
            SamplingAttemptCost(provider_calls=provider_calls, runner_seconds=1),
        )
        == reason
    )
    assert fixture.runner.attempts == []


def test_calibration_does_not_supply_confirmation_credit(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.lose_effect = True
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCONCLUSIVE
    assert result.difference == 0
    assert result.lower_bound is not None
    assert result.lower_bound < 0
    assert result.confirmation is not None
    assert result.confirmation.original_counts.matches == 7
    assert result.confirmation.candidate_counts.matches == 7


def test_explicit_text_intervention_is_bound_and_reconstructed(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, objective="degradation", append=True)
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.CONFIRMED_DEGRADATION
    assert result.binding.reference.mutation.edits == ()
    assert len(result.binding.candidate.mutation.edits) == 1
    candidate_attempts = [a for a in fixture.runner.attempts if a.arm == "candidate"]
    assert len(candidate_attempts) == 8
    assert all(a.candidate == result.binding.candidate for a in candidate_attempts)
    result.validate_for_case(fixture.evidence)


def test_recorded_runner_error_is_not_a_behavioral_loss(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.fail = True
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.confirmation is None
    assert result.calibration is not None
    assert (
        sum(
            count.matches + count.no_matches
            for count in (result.calibration.original_counts, result.calibration.candidate_counts)
        )
        == 0
    )
    assert len(result.calibration.attempts) == len(fixture.runner.attempts) == 1
    assert result.usage.actual_provider_calls == 0
    assert result.usage.possible_provider_calls == result.usage.unknown_provider_attempts == 1


def test_comparison_model_drift_stops_without_behavioral_sample_credit(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.model_drift = True
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.confirmation is None
    assert result.calibration is not None
    assert len(result.calibration.attempts) == 1
    observation = result.calibration.attempts[0].observation
    assert not observation.valid
    assert observation.attempt_evidence.reason_code == "model-mismatch"
    assert (
        observation.attempt_evidence.model_requested
        == fixture.prepared.execution_plan.model_requested
    )
    assert observation.attempt_evidence.model_returned == "different-model"
    assert observation.attempt_evidence.accounting is not None
    assert (
        result.calibration.original_counts.valid == result.calibration.candidate_counts.valid == 0
    )


def test_large_comparison_bindings_refuse_before_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _fixture(tmp_path)
    monkeypatch.setattr(comparison_engine, "MAX_COMPARISON_RESULT_BYTES", 1024)
    with pytest.raises(comparison_engine.ComparisonCapacityError, match="storage capacity"):
        prepare_comparison(fixture.evidence, fixture.prepared, fixture.configuration)
    assert fixture.runner.attempts == []


def test_partial_confirmation_resumes_without_replaying_samples(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)

    def interrupt(block: SamplingBlockEvidence) -> None:
        if block.plan.role == "confirmation" and len(block.attempts) == 3:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        fixture.run(on_progress=interrupt)
    assert len(fixture.runner.attempts) == 5
    identities = {attempt.attempt_id for attempt in fixture.runner.attempts}
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.CONFIRMED_IMPROVEMENT
    assert len(fixture.runner.attempts) == 16
    assert len({attempt.attempt_id for attempt in fixture.runner.attempts}) == 16
    assert identities <= {attempt.attempt_id for attempt in fixture.runner.attempts}


def test_completed_confirmation_classifies_after_interrupted_final_reconcile(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)

    def interrupt(block: SamplingBlockEvidence) -> None:
        if block.plan.role == "confirmation" and block.complete:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        fixture.run(on_progress=interrupt)
    assert len(fixture.runner.attempts) == 16
    late = datetime.now(UTC) + timedelta(days=1)
    result = fixture.run(clock=lambda: late)
    assert result.outcome is ComparisonOutcome.CONFIRMED_IMPROVEMENT
    assert len(fixture.runner.attempts) == 16
    assert result.recorded_at == late


def test_cancelled_runner_persists_eligibility_refusal_and_interrupts_invocation(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.cancel = True
    with pytest.raises(asyncio.CancelledError):
        fixture.run()
    fixture.runner.cancel = False
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "ineligible-exclusion"
    assert result.calibration is not None
    assert len(result.calibration.attempts) == 1
    counts = result.calibration.original_counts, result.calibration.candidate_counts
    assert sum(count.valid for count in counts) == 0
    assert result.usage.charged_provider_calls == 0
    assert result.usage.unknown_runner_attempts == 1
    assert len(fixture.runner.attempts) == 1


@pytest.mark.parametrize("tamper", ["outcome", "policy", "selection"])
def test_private_offline_evidence_recomputes_and_rejects_tampering(
    tmp_path: Path, tamper: str
) -> None:
    fixture = _fixture(tmp_path, both_nonfull=True)
    result = fixture.run()
    destination = tmp_path / "evidence" / "comparison.json"
    write_comparison_result(destination, result)
    assert destination.stat().st_mode & 0o777 == 0o600
    loaded = load_comparison_result(destination, case_evidence=fixture.evidence)
    assert loaded == result
    assert loaded.outcome is ComparisonOutcome.CONFIRMED_IMPROVEMENT
    assert loaded.usage == result.usage
    with pytest.raises(ValueError, match="refusing to overwrite"):
        write_comparison_result(destination, result)
    payload = json.loads(destination.read_text())
    if tamper == "outcome":
        payload["state"]["comparison_progress"]["terminal"] = "confirmed-degradation"
    elif tamper == "policy":
        payload["state"]["comparison_progress"]["binding"]["procedure"]["minimum_effect"] = 0.0
    else:
        payload["state"]["selection"]["checkpoint_digest"] = "0" * 64
    destination.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="cannot load private comparison evidence"):
        load_comparison_result(destination)


def test_fixed_trigger_and_foreign_nodes_refuse_before_dispatch(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    last = next(node.id for node in fixture.evidence.context.nodes if node.path == "/input/6")
    for removed in ((last,), ("foreign-context-node",)):
        configuration = fixture.configuration.model_copy(
            update={"candidate": ContextSelection(removed_context_ids=removed)}
        )
        with pytest.raises((MutationError, ValueError)):
            prepare_comparison(fixture.evidence, fixture.prepared, configuration)
    assert fixture.runner.attempts == []


def test_dependency_closed_no_op_refuses_before_dispatch(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    pair = tuple(node.id for node in fixture.evidence.context.nodes[:2])
    configuration = fixture.configuration.model_copy(
        update={
            "reference": ContextSelection(removed_context_ids=pair),
            "candidate": ContextSelection(removed_context_ids=tuple(reversed(pair))),
        }
    )
    with pytest.raises(ValueError, match="same candidate"):
        prepare_comparison(fixture.evidence, fixture.prepared, configuration)
    assert fixture.runner.attempts == []


def test_calibration_admission_preserves_the_whole_confirmation_reserve(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, wall_seconds=15)
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.calibration is None
    assert result.confirmation is None
    assert result.stop_reason == "wall-time-budget"
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(("freshness", "pacing"), [(14, 0), (40, 3)])
def test_unfinishable_confirmation_refuses_before_calibration(
    tmp_path: Path, freshness: int, pacing: int
) -> None:
    fixture = _fixture(tmp_path, freshness_seconds=freshness, pacing_seconds=pacing)
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "sampling-freshness-too-small"
    assert result.blocks == ()
    assert fixture.runner.attempts == []


def test_prepared_pair_reuses_admission_and_direct_execution_still_admits(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    assert len(fixture.runner.admissions) == 2
    fixture.run()
    fixture.run()
    assert len(fixture.runner.admissions) == 2
    asyncio.run(
        run_comparison(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            configuration=fixture.configuration,
            state_file=fixture.state,
            store=fixture.store,
        )
    )
    assert len(fixture.runner.admissions) == 3
    assert len(fixture.runner.attempts) == 16


def test_prepared_pair_refuses_a_changed_runtime_before_dispatch(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.final_text = "CHANGED"
    with pytest.raises(ValueError, match="admission differs"):
        fixture.run()
    assert fixture.runner.attempts == []


def test_unresolved_dispatch_is_charged_and_never_replayed(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    fixture.runner.power_loss = True
    with pytest.raises(SystemExit, match="simulated process loss"):
        fixture.run()
    fixture.runner.power_loss = False
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "unresolved-dispatch"
    assert result.state.pending is not None
    assert result.state.comparison_progress is not None
    assert result.state.comparison_progress.terminal is None
    assert result.usage.pending_runner_seconds == 1
    assert len(fixture.runner.attempts) == 1
    assert fixture.run().state.pending == result.state.pending
    assert len(fixture.runner.attempts) == 1


@pytest.fixture(scope="module")
def completed_evidence(tmp_path_factory: pytest.TempPathFactory) -> ComparisonEvidence:
    return _fixture(tmp_path_factory.mktemp("comparison-evidence")).run()


@pytest.fixture(scope="module", params=["codex", "copilot"])
def native_append_pair(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[CaseEvidence, ResolvedExecutionPlan, ComparisonConfiguration]:
    from native_support.codex import _case as codex_case
    from native_support.copilot import _case

    root = tmp_path_factory.mktemp(f"native-append-{request.param}")
    if request.param == "codex":
        _, evidence = codex_case(root, context_sensitive=True)
    else:
        _, _, evidence = _case(root, "final-response", context_sensitive=True)
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(),
            "harness": request.param,
            "source_schema": evidence.manifest.source_schema,
            "supported_capture_types": ("logical-session",),
            "supported_materializations": ("source-backed",),
            "reconstruction_method": "offline-source-validation-fixture-v1",
        }
    )
    assert evidence.decision is not None
    experiment = SampledExperimentDefinition(
        target=evidence.decision.selected_target,
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(
            required_markers=("unused",), final_text=evidence.decision.observation.final_response
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="native-append-source-check",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits(max_provider_calls=0, max_wall_time_seconds=1),
    )
    assert report.ready
    assert report.plan is not None
    site = evidence.editable_text()[0]
    reference_edit = TextAppend(
        context_id=site.context_id,
        content_index=site.content_index,
        original_text_digest=content_digest(site.original_text),
        text="Reference addition.",
    )
    candidate_edit = TextAppend.model_validate(
        {**reference_edit.model_dump(), "text": "Candidate addition."}
    )
    reference = TextMutation(edits=(reference_edit,))
    candidate = TextMutation(edits=(candidate_edit,))
    one = SamplingArmTarget(required_valid=1, max_attempts=1)
    configuration = ComparisonConfiguration(
        objective="repair",
        reference=ContextSelection(mutation=reference),
        candidate=ContextSelection(mutation=candidate),
        calibration=ComparisonCalibration(
            reference=one, candidate=one, positive_minimum_matches=1, negative_maximum_matches=0
        ),
        confirmation=ComparisonConfirmation(reference=one, candidate=one, alpha=0.05),
        minimum_effect=0.1,
        seed=1,
        eligibility_policy="independent-safe-preaccept-only",
        freshness_seconds=60,
        limits=ComparisonLimits(
            max_provider_calls=0, max_wall_time_seconds=4, attempt_timeout_seconds=1
        ),
    )
    return evidence, report.plan, configuration


@pytest.mark.parametrize("defect", [None, "partition", "missing-field", "stale-digest"])
def test_native_append_source_validation_rechecks_saved_partitions_and_fields(
    native_append_pair: tuple[CaseEvidence, ResolvedExecutionPlan, ComparisonConfiguration],
    defect: str | None,
) -> None:
    evidence, plan, configuration = native_append_pair
    binding = BoundComparison(
        procedure=configuration.procedure,
        reference=prepare_candidate(evidence, plan, mutation=configuration.reference.mutation),
        candidate=prepare_candidate(evidence, plan, mutation=configuration.candidate.mutation),
    )
    before = binding.model_dump_json()
    validate_comparison_source(binding, plan.inspection_metadata, evidence)
    if defect is None:
        assert binding.model_dump_json() == before
        return
    payload = binding.model_dump()
    if defect == "partition":
        payload["reference"]["retained_context_ids"] = payload["reference"]["retained_context_ids"][
            :-1
        ]
        message = "comparison context differs from its immutable source"
    else:
        settings = configuration.model_dump()
        edit = settings["candidate"]["mutation"]["edits"][0]
        edit["content_index" if defect == "missing-field" else "original_text_digest"] = (
            999 if defect == "missing-field" else "0" * 64
        )
        changed_configuration = ComparisonConfiguration.model_validate(settings)
        payload["procedure"] = changed_configuration.procedure
        payload["candidate"]["mutation"] = changed_configuration.candidate.mutation
        message = "comparison append differs from its source field"
    changed = BoundComparison.model_validate(payload)
    with pytest.raises(ValueError, match=message):
        validate_comparison_source(changed, plan.inspection_metadata, evidence)
    assert binding.model_dump_json() == before


@pytest.mark.parametrize("overrun", [0, 1], ids=["exact-limit", "one-byte-over"])
def test_comparison_result_size_limit_precedes_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    completed_evidence: ComparisonEvidence,
    overrun: int,
) -> None:
    size = len((completed_evidence.model_dump_json(indent=2) + "\n").encode())
    monkeypatch.setattr("ithrl.comparison.results._MAX_BYTES", size - overrun)
    path = tmp_path / "private" / "comparison.json"
    if overrun:
        with pytest.raises(ValueError, match="comparison result exceeds its size limit"):
            write_comparison_result(path, completed_evidence)
        assert not path.parent.exists()
    else:
        assert write_comparison_result(path, completed_evidence) == path
        assert path.stat().st_size == size
        assert load_comparison_result(path) == completed_evidence


@pytest.mark.parametrize("role", ["calibration", "confirmation"])
@pytest.mark.parametrize("refusal", ["partial", "stale"])
def test_frozen_comparison_verdict_requires_complete_eligible_evidence(
    completed_evidence: ComparisonEvidence, role: str, refusal: str
) -> None:
    block = completed_evidence.blocks[0 if role == "calibration" else 1]
    payload = block.model_dump()
    if refusal == "partial":
        payload["attempts"] = payload["attempts"][:1]
    else:
        for index, attempt in enumerate(payload["attempts"]):
            attempt["observation"]["recorded_at"] = block.plan.expires_at + timedelta(
                microseconds=index
            )
    refused = SamplingBlockEvidence.model_validate(payload)
    if refusal == "stale":
        assert refused.complete
        assert refused.eligibility_refusal == "stale-observation"
    else:
        assert not refused.complete
        assert refused.eligible
    if role == "calibration":
        assert comparison_engine.calibration_passes(refused) is None
    else:
        assert comparison_engine.confirm_comparison(refused) == (
            ComparisonOutcome.INCOMPLETE,
            None,
            None,
        )


def test_calibration_and_confirmation_blocks_cannot_exchange_purposes(
    completed_evidence: ComparisonEvidence,
) -> None:
    calibration, confirmation = completed_evidence.blocks
    with pytest.raises(ValueError, match="exact calibration block"):
        comparison_engine.calibration_passes(confirmation)
    with pytest.raises(ValueError, match="selected confirmation block"):
        comparison_engine.confirm_comparison(calibration)


def test_completed_eligible_confirmation_keeps_its_verdict_after_expiry(
    completed_evidence: ComparisonEvidence,
) -> None:
    confirmation = completed_evidence.blocks[-1]
    expired = confirmation.plan.expires_at + timedelta(seconds=1)
    assert (
        comparison_engine._timing_refusal(
            completed_evidence.state, completed_evidence.blocks, expired
        )
        is None
    )
    assert comparison_engine.confirm_comparison(confirmation)[0] is completed_evidence.outcome


def test_unstarted_comparison_has_only_the_approved_wall_time_deadline(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    with fixture.state.acquire_lock(fixture.store):
        state = fixture.state.load(fixture.store)
    assert comparison_engine._timing_refusal(state, (), state.started_at) is None
    exhausted = state.started_at + timedelta(seconds=state.allowance.max_wall_time_seconds + 1)
    assert comparison_engine._timing_refusal(state, (), exhausted) == "wall-time-exhausted"
    assert fixture.runner.attempts == []


def test_comparison_requires_a_sampled_execution_experiment(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    deterministic = prepare_experiment(fixture.evidence)
    with pytest.raises(ValueError, match="requires a sampled experiment"):
        prepare_comparison(fixture.evidence, deterministic, fixture.configuration)
    with pytest.raises(ValueError, match="requires a sampled experiment"):
        comparison_engine.bind_comparison(
            fixture.evidence,
            deterministic.experiment,  # ty: ignore[invalid-argument-type] - Exercise the runtime refusal.
            deterministic.execution_plan,
            fixture.configuration,
        )
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ("resource-limits", "resource limits differ"),
        ("context-removal", "does not support context removal"),
        ("bound-timeout", "timeout differs"),
    ],
)
def test_comparison_binding_refuses_incompatible_execution_contracts(
    tmp_path: Path, changed: str, message: str
) -> None:
    fixture = _fixture(tmp_path)
    prepared = fixture.prepared
    experiment = prepared.experiment
    assert isinstance(experiment, SampledExperimentDefinition)
    plan = prepared.execution_plan
    if changed == "resource-limits":
        prepared = replace(
            prepared,
            resource_limits=prepared.resource_limits.model_copy(update={"max_input_tokens": 100}),
        )
    else:
        if changed == "context-removal":
            capability = plan.capability.model_copy(update={"supported_context_operations": ()})
            plan = plan.model_copy(update={"capability": capability})
        else:
            plan = plan.model_copy(
                update={
                    "resource_limits": plan.resource_limits.model_copy(
                        update={"max_wall_time_seconds": 2}
                    )
                }
            )
    admitted = len(fixture.runner.admissions)
    if changed == "resource-limits":
        with pytest.raises(ValueError, match=message):
            prepare_comparison(fixture.evidence, prepared, fixture.configuration)
    else:
        with pytest.raises(ValueError, match=message):
            comparison_engine.bind_comparison(
                fixture.evidence, experiment, plan, fixture.configuration
            )
    assert len(fixture.runner.admissions) == admitted
    assert fixture.runner.attempts == []


@pytest.mark.parametrize(
    "defect",
    [
        "boolean-schema",
        "naive-time",
        "early-time",
        "metadata",
        "missing-block",
        "missing-progress",
        "late-stop",
        "reference-count",
        "reference",
        "effective-policy",
        "refusal",
    ],
)
def test_offline_result_rejects_inconsistent_persisted_evidence(
    tmp_path: Path, completed_evidence: ComparisonEvidence, defect: str
) -> None:
    payload = completed_evidence.model_dump(mode="json")
    if defect == "boolean-schema":
        payload["schema_version"] = True
    elif defect == "naive-time":
        payload["recorded_at"] = "2026-01-01T00:00:00"
    elif defect == "early-time":
        payload["recorded_at"] = "2000-01-01T00:00:00Z"
    elif defect == "metadata":
        payload["execution_metadata"]["plan_content_digest"] = "0" * 64
    elif defect == "missing-block":
        payload["blocks"] = payload["blocks"][:-1]
    elif defect == "missing-progress":
        payload["state"].update(blocks=(), selection=None, pending=None, comparison_progress=None)
        payload["blocks"] = ()
        # A generic run state may have no comparison; comparison evidence may not.
        SampledRunState.model_validate_json(json.dumps(payload["state"]))
    elif defect == "late-stop":
        payload["state"]["comparison_progress"].update(
            terminal="incomplete",
            stop_reason="wall-time-exhausted",
            stopped_at="2099-01-01T00:00:00Z",
        )
    elif defect == "reference-count":
        payload["state"]["blocks"][0]["observations"] = []
    elif defect == "reference":
        payload["state"]["blocks"][0]["observations"][0]["observation_id"] = "different-observation"
    elif defect == "effective-policy":
        payload["blocks"][0]["attempts"][0]["observation"]["attempt_evidence"][
            "effective_policy_digest"
        ] = "0" * 64
    else:
        payload["refusal"] = "unresolved-dispatch"
    boundary_messages = {
        "late-stop": "stop follows its evidence snapshot",
        "reference-count": "references omit recorded attempts",
        "missing-progress": "comparison progress is missing",
    }
    if defect in boundary_messages:
        with pytest.raises(ValueError, match=boundary_messages[defect]):
            ComparisonEvidence.model_validate_json(json.dumps(payload))
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(payload))
    path.chmod(0o600)
    with pytest.raises(ValueError, match="cannot load private comparison evidence"):
        load_comparison_result(path)


@pytest.mark.parametrize(
    "defect",
    ["case", "fixed-input", "append-digest"],
)
def test_offline_result_revalidates_saved_pair_against_source(tmp_path: Path, defect: str) -> None:
    fixture = (
        _tool_output_text_fixture(tmp_path)
        if defect == "fixed-input"
        else _fixture(tmp_path, append=defect == "append-digest")
    )
    result = fixture.run()
    if defect == "case":
        binding = result.binding.model_copy(
            update={
                "reference": result.binding.reference.model_copy(update={"case_digest": "0" * 64})
            }
        )
        with pytest.raises(ValueError, match="different case evidence"):
            validate_comparison_source(binding, result.execution_metadata, fixture.evidence)
        return
    if defect == "fixed-input":
        from ithrl.adapters.registry import decision_input_node_id
        from ithrl.extraction import validate_extracted_case

        decision = fixture.evidence.decision
        session = validate_extracted_case(fixture.evidence)
        assert decision is not None
        assert session is not None
        trigger_id = decision_input_node_id(
            session, decision.selector, fixture.evidence.context, records=session.records
        )
        assert trigger_id is not None
        procedure = result.binding.procedure.model_copy(
            update={"candidate": ContextSelection(removed_context_ids=(trigger_id,))}
        )
        candidate = result.binding.candidate.model_copy(
            update={"removed_context_ids": (trigger_id,)}
        )
        binding = result.binding.model_copy(update={"procedure": procedure, "candidate": candidate})
        with pytest.raises(ValueError, match="fixed decision input"):
            validate_comparison_source(binding, result.execution_metadata, fixture.evidence)
        return
    if defect == "append-digest":
        edit = result.binding.candidate.mutation.edits[0].model_copy(
            update={"original_text_digest": "0" * 64}
        )
        mutation = TextMutation(edits=(edit,))
        procedure = result.binding.procedure.model_copy(
            update={"candidate": ContextSelection(mutation=mutation)}
        )
        candidate = result.binding.candidate.model_copy(update={"mutation": mutation})
        binding = result.binding.model_copy(update={"procedure": procedure, "candidate": candidate})
        with pytest.raises(ValueError, match="original text digest does not match"):
            validate_comparison_source(binding, result.execution_metadata, fixture.evidence)
        return


@pytest.mark.parametrize("defect", ["permissions", "hard-link"])
def test_saved_comparison_requires_private_single_link_file(tmp_path: Path, defect: str) -> None:
    fixture = _fixture(tmp_path)
    result = fixture.run()
    path = tmp_path / "private" / "comparison.json"
    write_comparison_result(path, result)
    if defect == "permissions":
        path.chmod(0o644)
    else:
        (tmp_path / "linked-copy.json").hardlink_to(path)
    with pytest.raises(ValueError, match="cannot load private comparison evidence"):
        load_comparison_result(path)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing-progress", "progress is missing"),
        ("stop-on-live", "cannot carry a terminal refusal"),
        ("bad-terminal", "calibration outcome differs"),
        ("selection-before-samples", "must follow all calibration observations"),
        ("bad-plan", "block differs from its frozen contexts"),
    ],
)
def test_comparison_progress_rejects_forged_state(
    completed_evidence: ComparisonEvidence, defect: str, message: str
) -> None:
    from ithrl.comparison.engine import validate_comparison_progress

    result = completed_evidence
    state = result.state
    blocks = result.blocks
    if defect == "missing-progress":
        state = state.model_copy(update={"comparison_progress": None})
    elif defect == "stop-on-live":
        progress = state.comparison_progress
        assert progress is not None
        state = state.model_copy(
            update={
                "comparison_progress": progress.model_copy(
                    update={"terminal": None, "stop_reason": "fake-refusal"}
                )
            }
        )
    elif defect == "bad-terminal":
        progress = state.comparison_progress
        assert progress is not None
        state = state.model_copy(
            update={
                "comparison_progress": progress.model_copy(
                    update={"terminal": ComparisonOutcome.CALIBRATION_FAILED}
                )
            }
        )
    elif defect == "selection-before-samples":
        progress = state.comparison_progress
        selection = state.selection
        assert progress is not None
        assert selection is not None
        earlier = state.started_at
        progress = progress.model_copy(update={"selected_at": earlier})
        selection = selection.model_copy(
            update={
                "checkpoint_digest": progress.selection_digest,
                "selected_at": earlier,
                "plan": selection.plan.model_copy(update={"selected_at": earlier}),
            }
        )
        state = state.model_copy(update={"comparison_progress": progress, "selection": selection})
        confirmation = blocks[1]
        blocks = (
            blocks[0],
            confirmation.model_copy(
                update={"plan": confirmation.plan.model_copy(update={"selected_at": earlier})}
            ),
        )
    else:
        progress = state.comparison_progress
        assert progress is not None
        changed = blocks[0].model_copy(
            update={"plan": blocks[0].plan.model_copy(update={"candidate_digest": "0" * 64})}
        )
        blocks = (changed, *blocks[1:])
    with pytest.raises(RunStateError, match=message):
        validate_comparison_progress(state, (), blocks)


def test_historical_inspection_survives_implementation_change_but_resume_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _fixture(tmp_path)
    result = fixture.run()
    path = tmp_path / "evidence" / "comparison.json"
    write_comparison_result(path, result)
    monkeypatch.setattr(comparison_engine, "comparison_implementation_digest", lambda: "f" * 64)
    assert load_comparison_result(path, fixture.evidence) == result
    with pytest.raises(RunStateError, match="frozen source and purpose"):
        fixture.run()
    assert len(fixture.runner.attempts) == 16


@pytest.mark.parametrize("phase", ["calibration", "confirmation"])
@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_exhausted_eligible_comparison_is_terminal_and_never_redispatched(
    tmp_path: Path, phase: str, harness: Literal["codex", "copilot"]
) -> None:
    runner = OverloadRunner(phase, harness)
    fixture = _fixture(tmp_path, runner=runner)
    result = fixture.run()
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "attempt-limit"
    progress = result.state.comparison_progress
    assert progress is not None
    assert progress.terminal is ComparisonOutcome.INCOMPLETE
    block = result.blocks[-1]
    assert block.plan.role == phase
    assert block.eligible
    assert not block.complete
    assert block.next_schedule_position is None
    assert sum(a.observation.safe_provider_overload for a in block.attempts) == 1
    assert result.usage.actual_provider_calls == len(runner.attempts)
    assert result.usage.pending_provider_calls == 0
    assert result.usage.unknown_token_attempts >= 1
    report = result_report(result)
    assert report.next_command is None
    assert report.next_action is not None
    assert "new" in report.next_action.lower()
    count = len(runner.attempts)
    resumed = fixture.run()
    assert resumed.outcome is ComparisonOutcome.INCOMPLETE
    assert resumed.stop_reason == "attempt-limit"
    assert resumed.blocks == result.blocks
    assert len(runner.attempts) == count
    path = tmp_path / "evidence" / "comparison.json"
    write_comparison_result(path, result)
    assert load_comparison_result(path, fixture.evidence) == result
    # Terminal exhaustion is invalid if a frozen slot remains available.
    payload = result.model_dump(mode="json")
    payload["blocks"][-1]["attempts"].pop()
    payload["state"]["blocks"][-1]["observations"].pop()
    with pytest.raises(ValueError, match="terminal incompleteness"):
        ComparisonEvidence.model_validate_json(json.dumps(payload))


def test_exhaustion_wins_when_freshness_expires_after_the_final_attempt(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, runner=OverloadRunner("calibration", "copilot"))
    expired = False

    def progress(block: SamplingBlockEvidence) -> None:
        nonlocal expired
        if block.attempts and not block.complete and block.next_schedule_position is None:
            expired = True

    def clock() -> datetime:
        now = datetime.now(UTC)
        return now + timedelta(hours=1) if expired else now

    result = fixture.run(clock=clock, on_progress=progress)
    assert result.outcome is ComparisonOutcome.INCOMPLETE
    assert result.stop_reason == "attempt-limit"
    assert result.state.comparison_progress is not None
    assert result.state.comparison_progress.stop_reason == "attempt-limit"
    count = len(fixture.runner.attempts)
    assert fixture.run().blocks == result.blocks
    assert len(fixture.runner.attempts) == count
