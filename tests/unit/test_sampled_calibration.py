"""Credential-free sampled calibration contract tests."""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import AsyncMock

import pytest

import ithrl.calibration as calibration_module
from ithrl.calibration import (
    CalibrationBusyError,
    CalibrationInFlightError,
    CalibrationWallTimeBudgetError,
    SampledCalibrationResult,
    run_sampled_calibration,
    save_sampled_calibration_result,
)
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli.shrink import prepare_shrink
from ithrl.execution import CapabilityProfile
from ithrl.experiment import (
    ExperimentDefinition,
    FakeRunnerConfig,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
)
from ithrl.measurement import RunnerExecutionError, observe_once
from ithrl.observations import (
    ObservationArm,
    ObservationOutcome,
    ObservationRole,
    ObservationStore,
    ObservationStoreError,
)
from ithrl.runner import (
    AttemptEvidence,
    PreparedAttempt,
    ProviderAcceptanceState,
    RunAccounting,
    RunnerCancelled,
    RunnerError,
    RunnerErrorCode,
    RunnerRegistry,
    RunResult,
    ToolCall,
    prepare_candidate,
)
from ithrl.synthetic import extract_inference
from ithrl.workflow import PreflightRefusedError, WorkflowError, prepare_experiment, run_phases

FIXTURE = Path(__file__).parents[1] / "fixtures/synthetic-trace.json"


@pytest.mark.parametrize(
    ("content", "mode", "message"),
    [
        (b"{}", 0o644, "unsafe"),
        (b"x" * 65_537, 0o600, "exceeds its limit"),
        (b"{", 0o600, "invalid"),
    ],
)
def test_inflight_marker_refusals_preserve_unresolved_evidence(
    tmp_path: Path, content: bytes, mode: int, message: str
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    marker = calibration_module._inflight_path(store)
    marker.write_bytes(content)
    marker.chmod(mode)
    with pytest.raises(CalibrationInFlightError, match=message):
        calibration_module._read_inflight(store)
    assert marker.read_bytes() == content


def test_calibration_lock_rejects_hard_link_without_modifying_store(tmp_path: Path) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    original = store.path.read_bytes()
    lock_path = store.path.with_name(f"{store.path.name}.calibration.lock")
    os.link(store.path, lock_path)

    with (
        pytest.raises(ObservationStoreError, match="exactly one link"),
        calibration_module._calibration_lock(store),
    ):
        pytest.fail("hard-linked database was accepted as a lock")

    assert store.path.read_bytes() == lock_path.read_bytes() == original
    lock_path.unlink()
    store.initialize()


class SequenceRunner:
    def __init__(
        self, outcomes: tuple[bool | RunnerErrorCode, ...], *, tool_name: str, command: str | None
    ) -> None:
        self.outcomes = outcomes
        self.tool_name = tool_name
        self.command = command
        self.calls = 0
        self._profile = CapabilityProfile.deterministic_fake().model_copy(
            update={"runner_type": "codex", "deterministic": False}
        )

    @property
    def capability_profile(self) -> CapabilityProfile:
        return self._profile

    @property
    def fingerprint(self) -> str:
        return "credential-free-sampled-v1"

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, RunnerErrorCode):
            error = RunnerError(
                outcome,
                "sanitized simulated failure",
                provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
                accounting=RunAccounting(),
                effective_policy_digest=attempt.safety_policy.digest,
            )
            if outcome is RunnerErrorCode.CANCELLED:
                raise RunnerCancelled(error)
            raise error
        tool_calls = (
            (ToolCall(name=self.tool_name, arguments={"command": self.command or ""}),)
            if outcome
            else ()
        )
        return RunResult(
            attempt_id=attempt.attempt_id,
            effective_policy_digest=attempt.safety_policy.digest,
            tool_calls=tool_calls,
            final_text="sampled response",
            model_requested=attempt.execution_plan.model_requested,
            model_returned=attempt.execution_plan.model_requested,
            provider="fake",
            accounting=RunAccounting(
                actions_requested=len(tool_calls), actions_denied=len(tool_calls)
            ),
        )


def _prepared(
    tmp_path: Path,
    *,
    outcomes: tuple[bool | RunnerErrorCode, ...],
    required_valid: int,
    minimum_matches: int,
    max_attempts: int,
):
    evidence = extract_inference(
        FIXTURE,
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    ).load()
    deterministic = ExperimentDefinition.from_toml(evidence.default_experiment)
    assert isinstance(deterministic.runner, FakeRunnerConfig)
    assert deterministic.runner.tool_name is not None
    runner = SequenceRunner(
        outcomes,
        tool_name=deterministic.runner.tool_name,
        command=deterministic.runner.command,
    )
    sampled = SampledExperimentDefinition(
        schema_version=1,
        target=deterministic.target,
        oracle=deterministic.oracle,
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=runner.capability_profile.digest
        ),
        calibration=SampledCalibrationPhase(
            required_valid=required_valid,
            minimum_matches=minimum_matches,
            max_attempts=max_attempts,
        ),
    )
    case = CaseEvidence(
        manifest=evidence.manifest,
        request=evidence.request,
        context=evidence.context,
        default_experiment=sampled.to_toml(),
        decision=evidence.decision,
    )
    prepared = prepare_experiment(
        case, registry=RunnerRegistry({"codex": lambda _config, _evidence: runner})
    )
    return case, prepared, runner


def test_command_admission_runs_before_each_calibration_reservation(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path, outcomes=(True, True), required_valid=2, minimum_matches=2, max_attempts=2
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    admitted: list[int] = []

    def admit() -> None:
        assert not calibration_module._inflight_path(store).exists()
        admitted.append(runner.calls)

    result = run_sampled_calibration(
        evidence=case, prepared=prepared, store=store, before_attempt=admit
    )
    assert result.outcome == "measurable"
    assert admitted == [0, 1]
    assert runner.calls == 2
    cached = run_sampled_calibration(
        evidence=case, prepared=prepared, store=store, before_attempt=admit
    )
    assert cached == result
    assert admitted == [0, 1]
    assert runner.calls == 2


@pytest.mark.parametrize("allowed", [0, 1])
def test_command_admission_refusal_preserves_exact_calibration_prefix(
    tmp_path: Path, allowed: int
) -> None:
    case, prepared, runner = _prepared(
        tmp_path, outcomes=(True, True), required_valid=2, minimum_matches=2, max_attempts=2
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    def admit() -> None:
        if runner.calls == allowed:
            raise ValueError("command budget exhausted")

    with pytest.raises(ValueError, match="command budget exhausted"):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store, before_attempt=admit)
    candidate = prepare_candidate(case, prepared.execution_plan)
    observations = store.list_compatible(
        prepared.identity,
        candidate_digest=candidate.digest,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
    )
    assert len(observations) == runner.calls == allowed
    assert not calibration_module._inflight_path(store).exists()
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    assert result.outcome == "measurable"
    assert result.observations[:allowed] == observations
    assert runner.calls == 2


@pytest.mark.parametrize("allowed", [0, 1])
def test_wall_time_admission_stop_saves_partial_counts_and_allows_compatible_continuation(
    tmp_path: Path, allowed: int
) -> None:
    case, prepared, runner = _prepared(
        tmp_path, outcomes=(True, True), required_valid=2, minimum_matches=2, max_attempts=2
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    def admit() -> None:
        if runner.calls == allowed:
            raise CalibrationWallTimeBudgetError()

    result = run_sampled_calibration(
        evidence=case, prepared=prepared, store=store, before_attempt=admit
    )
    snapshot = save_sampled_calibration_result(
        workspace=CaseWorkspace(tmp_path / "case"),
        evidence=case,
        prepared=prepared,
        store=store,
        result=result,
    )
    assert result.outcome == snapshot.summary.outcome == "incomplete"
    assert result.stop_reason == snapshot.summary.stop_reason == "wall-time-budget"
    assert runner.calls == len(result.observations) == allowed
    assert snapshot.summary.matches == allowed
    assert snapshot.summary.no_matches == snapshot.summary.runner_errors == 0
    assert not calibration_module._inflight_path(store).exists()
    completed = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    assert completed.outcome == "measurable"
    assert completed.observations[:allowed] == result.observations
    assert runner.calls == 2


def test_sampled_calibration_collects_exact_valid_block_and_reuses_it(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True, False, True),
        required_valid=3,
        minimum_matches=2,
        max_attempts=4,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    again = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == "measurable"
    assert result.stop_reason == "valid-sample-limit"
    assert result.matches == 2
    assert result.no_matches == 1
    assert [item.attempt for item in result.observations] == [1, 2, 3]
    assert again == result
    assert runner.calls == 3


def test_shrink_preparation_accepts_an_injected_sampled_runner_registry(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(),
        required_valid=1,
        minimum_matches=1,
        max_attempts=2,
    )
    workspace = CaseWorkspace.create(
        tmp_path / "sampled-case",
        manifest=case.manifest,
        request=case.request,
        nodes=case.context.nodes,
        default_experiment=case.default_experiment,
        decision=case.decision,
    )

    loaded_workspace, loaded_case, selected, previous, checkpoint, run_state, _limit = (
        prepare_shrink(
            source=workspace.root,
            resume=False,
            max_candidates=None,
            registry=RunnerRegistry({"codex": lambda _config, _evidence: runner}),
            safety_policy=prepared.safety_policy,
            resource_limits=prepared.resource_limits,
        )
    )

    assert loaded_workspace.root == workspace.root
    assert loaded_case.digest == case.digest
    assert selected.identity == prepared.identity
    assert previous is checkpoint is run_state is None
    assert runner.calls == 0


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [((False, False, False), "not-measurable"), ((True, False, False), "inconclusive")],
)
def test_sampled_calibration_distinguishes_nonmatching_and_inconclusive_blocks(
    tmp_path: Path, outcomes: tuple[bool, ...], expected: str
) -> None:
    case, prepared, _runner = _prepared(
        tmp_path,
        outcomes=outcomes,
        required_valid=3,
        minimum_matches=2,
        max_attempts=3,
    )

    result = run_sampled_calibration(
        evidence=case, prepared=prepared, store=ObservationStore(tmp_path / "observations.sqlite")
    )

    assert result.outcome == expected


def test_retry_safe_operational_error_is_persisted_then_replaced(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(RunnerErrorCode.PREPARATION, True),
        required_valid=1,
        minimum_matches=1,
        max_attempts=2,
    )

    result = run_sampled_calibration(
        evidence=case, prepared=prepared, store=ObservationStore(tmp_path / "observations.sqlite")
    )

    assert result.outcome == "measurable"
    assert [item.outcome for item in result.observations] == [
        ObservationOutcome.RUNNER_ERROR,
        ObservationOutcome.MATCH,
    ]
    assert result.observations[0].attempt_evidence.automatic_retry_safe
    assert runner.calls == 2


@pytest.mark.parametrize("max_attempts", [1, 3])
def test_safety_failure_refuses_without_a_second_attempt(tmp_path: Path, max_attempts: int) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(RunnerErrorCode.SAFETY,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=max_attempts,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    again = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == "refused"
    assert result.stop_reason == "safety-refusal"
    assert again == result
    assert runner.calls == 1


def test_safety_classified_invalid_observation_can_be_saved(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    candidate = prepare_candidate(case, prepared.execution_plan)
    store.record_attempt(
        identity=prepared.identity,
        candidate_digest=candidate.digest,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
        outcome=ObservationOutcome.INVALID_OBSERVATION,
        error_category="safety",
        attempt_evidence=AttemptEvidence(
            attempt_id="attempt-" + "0" * 32,
            attempt_digest="0" * 64,
            termination_reason="failed",
            provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
            effective_policy_digest=prepared.safety_policy.digest,
            accounting=RunAccounting(),
        ),
    )

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    snapshot = save_sampled_calibration_result(
        workspace=CaseWorkspace(tmp_path / "case"),
        evidence=case,
        prepared=prepared,
        store=store,
        result=result,
    )

    assert runner.calls == 0
    assert result.outcome == "refused"
    assert snapshot.summary.stop_reason == "safety-refusal"
    assert snapshot.summary.terminal_error_category == "safety"


@pytest.mark.parametrize(
    ("acceptance", "possible", "started"),
    [
        (ProviderAcceptanceState.UNKNOWN, 1, 0),
        (ProviderAcceptanceState.ACCEPTED, 0, 1),
    ],
)
def test_over_plan_provider_evidence_is_saved_as_safety_refusal(
    tmp_path: Path,
    acceptance: ProviderAcceptanceState,
    possible: int,
    started: int,
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    assert prepared.execution_plan.capability.provider_calls_per_attempt == 0
    store = ObservationStore(tmp_path / "observations.sqlite")
    candidate = prepare_candidate(case, prepared.execution_plan)
    store.record_attempt(
        identity=prepared.identity,
        candidate_digest=candidate.digest,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
        outcome=ObservationOutcome.RUNNER_ERROR,
        error_category="safety",
        attempt_evidence=AttemptEvidence(
            attempt_id="attempt-" + "0" * 32,
            attempt_digest="0" * 64,
            termination_reason="failed",
            provider_acceptance_state=acceptance,
            provider_calls_possible=possible,
            effective_policy_digest=prepared.safety_policy.digest,
            accounting=RunAccounting(provider_calls_started=started),
        ),
    )

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    snapshot = save_sampled_calibration_result(
        workspace=CaseWorkspace(tmp_path / "case"),
        evidence=case,
        prepared=prepared,
        store=store,
        result=result,
    )

    assert runner.calls == 0
    assert result.outcome == "refused"
    assert snapshot.summary.provider_calls_may_have_started == 1
    assert snapshot.summary.terminal_error_category == "safety"


def test_invalid_observation_is_recorded_but_does_not_count_as_behavior_loss(
    tmp_path: Path,
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=2,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    candidate = prepare_candidate(case, prepared.execution_plan)
    store.record_attempt(
        identity=prepared.identity,
        candidate_digest=candidate.digest,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
        outcome=ObservationOutcome.INVALID_OBSERVATION,
        error_category="oracle-incomplete",
        attempt_evidence=AttemptEvidence(
            attempt_id="attempt-" + "0" * 32,
            attempt_digest="0" * 64,
            termination_reason="completed",
            provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
            effective_policy_digest=prepared.safety_policy.digest,
            accounting=RunAccounting(),
        ),
    )

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == "measurable"
    assert [item.outcome for item in result.observations] == [
        ObservationOutcome.INVALID_OBSERVATION,
        ObservationOutcome.MATCH,
    ]
    assert runner.calls == 1


def test_sampled_experiment_cannot_enter_deterministic_search(tmp_path: Path) -> None:
    case, prepared, _runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    with pytest.raises(WorkflowError, match="cannot enter deterministic search"):
        run_phases(
            evidence=case,
            prepared=prepared,
            store=ObservationStore(tmp_path / "observations.sqlite"),
            reducer=None,  # ty: ignore[invalid-argument-type] -- the guard runs before dereferencing it.
            calibrate_only=False,
        )


def test_sampled_preflight_refuses_a_changed_capability_profile(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    runner._profile = runner.capability_profile.model_copy(update={"runner_version": "changed"})

    with pytest.raises(PreflightRefusedError) as refused:
        prepare_experiment(
            case, registry=RunnerRegistry({"codex": lambda _config, _evidence: runner})
        )

    assert {issue.code for issue in refused.value.report.issues} == {"capability-profile-mismatch"}
    assert prepared.execution_plan.capability.digest != runner.capability_profile.digest


def test_cancelled_attempt_is_saved_and_calibration_remains_incomplete(tmp_path: Path) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(RunnerErrorCode.CANCELLED,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=2,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == "incomplete"
    assert result.stop_reason == "user-interrupt"
    assert [item.error_category for item in result.observations] == ["cancelled"]
    assert runner.calls == 1


@pytest.mark.parametrize(
    ("matched", "outcome", "can_continue"),
    [(True, "measurable", True), (False, "not-measurable", False)],
)
def test_interruption_after_final_observation_keeps_completed_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    matched: bool,
    outcome: str,
    can_continue: bool,
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(matched,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    original = calibration_module.observe_once

    async def interrupted_after_record(**kwargs: Any) -> None:
        await original(**kwargs)
        raise asyncio.CancelledError

    monkeypatch.setattr(calibration_module, "observe_once", interrupted_after_record)
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == outcome
    assert result.stop_reason == "valid-sample-limit"
    assert result.command_stop_reason == "user-interrupt"
    assert result.can_continue is can_continue
    assert len(result.observations) == 1
    snapshot = save_sampled_calibration_result(
        workspace=CaseWorkspace(tmp_path / "case"),
        evidence=case,
        prepared=prepared,
        store=store,
        result=result,
    )
    assert snapshot.summary.outcome == outcome
    assert snapshot.summary.stop_reason == "valid-sample-limit"
    assert runner.calls == 1


def test_concurrent_calibration_cannot_start_an_extra_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    entered = Event()
    release = Event()
    original = runner.run

    async def blocking_run(attempt: PreparedAttempt) -> RunResult:
        entered.set()
        if not await asyncio.to_thread(release.wait, 10):
            raise RuntimeError("test runner was not released")
        return await original(attempt)

    monkeypatch.setattr(runner, "run", blocking_run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run_sampled_calibration, evidence=case, prepared=prepared, store=store)
        assert entered.wait(5)
        try:
            with pytest.raises(CalibrationBusyError, match="another calibration"):
                run_sampled_calibration(evidence=case, prepared=prepared, store=store)
        finally:
            release.set()
        result = first.result(timeout=10)

    assert result.outcome == "measurable"
    assert runner.calls == 1
    assert len(result.observations) == 1


@pytest.mark.parametrize("interrupt", [False, True])
def test_unrecorded_attempt_blocks_automatic_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt: bool
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True, True),
        required_valid=1,
        minimum_matches=1,
        max_attempts=2,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    def fail_append(**_kwargs: Any) -> None:
        raise OSError("simulated observation write failure")

    monkeypatch.setattr(store, "record_attempt", fail_append)
    if interrupt:
        from storage_support import interrupt_calibration

        interrupt_calibration(monkeypatch, "marker", 1)
    with pytest.raises(KeyboardInterrupt if interrupt else CalibrationInFlightError):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    assert runner.calls == 1
    assert calibration_module._inflight_path(store).is_file()

    with pytest.raises(CalibrationInFlightError, match="without a saved observation"):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    assert runner.calls == 1


def test_unobserved_runner_error_preserves_reservation_and_refuses_automatic_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, prepared, runner = _prepared(
        tmp_path, outcomes=(True,), required_valid=1, minimum_matches=1, max_attempts=1
    )
    store = ObservationStore(tmp_path / "observations.sqlite")

    no_observation = AsyncMock(
        side_effect=RunnerExecutionError("observation unavailable", attempt_started=True)
    )
    monkeypatch.setattr(calibration_module, "observe_once", no_observation)
    with pytest.raises(CalibrationInFlightError, match="without a saved observation"):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    marker = calibration_module._inflight_path(store)
    reservation = marker.read_bytes()

    with pytest.raises(CalibrationInFlightError, match="without a saved observation"):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    no_observation.assert_awaited_once()
    assert marker.read_bytes() == reservation
    assert runner.calls == 0
    assert (
        store.list_compatible(
            prepared.identity,
            candidate_digest=prepare_candidate(case, prepared.execution_plan).digest,
            role=ObservationRole.CALIBRATION,
            arm=ObservationArm.BASELINE,
        )
        == ()
    )


def test_reservation_collision_preserves_existing_marker(tmp_path: Path) -> None:
    case, prepared, _runner = _prepared(
        tmp_path, outcomes=(), required_valid=1, minimum_matches=1, max_attempts=1
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    reservation = calibration_module._InFlightAttempt(
        identity=prepared.identity,
        candidate_digest=prepare_candidate(case, prepared.execution_plan).digest,
        attempt=1,
    )
    calibration_module._reserve_attempt(store, reservation)
    marker = calibration_module._inflight_path(store)
    original = marker.read_bytes()

    with pytest.raises(CalibrationInFlightError, match="unresolved"):
        calibration_module._reserve_attempt(store, reservation)

    assert marker.read_bytes() == original


def test_symlink_marker_refusal_preserves_target(tmp_path: Path) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    target = tmp_path / "private-marker"
    target.write_bytes(b"private unresolved evidence")
    target.chmod(0o600)
    marker = calibration_module._inflight_path(store)
    marker.symlink_to(target)

    with pytest.raises(CalibrationInFlightError, match="unavailable"):
        calibration_module._read_inflight(store)

    assert marker.is_symlink()
    assert target.read_bytes() == b"private unresolved evidence"


@pytest.mark.parametrize(
    ("max_attempts", "message"),
    [
        (1, "exceed or break"),
        (2, "after a complete sample block"),
    ],
)
def test_calibration_refuses_store_sequences_beyond_its_stopping_rule(
    tmp_path: Path,
    max_attempts: int,
    message: str,
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True, True),
        required_valid=1,
        minimum_matches=1,
        max_attempts=max_attempts,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    candidate = prepare_candidate(case, prepared.execution_plan)

    # The shared measurement API may have been used outside calibration. Its durable rows
    # remain valid evidence, but cannot bypass calibration's earlier stopping decision.
    async def record_external_attempts() -> None:
        for _ in range(2):
            await observe_once(
                runner=runner,
                identity=prepared.identity,
                store=store,
                attempt=PreparedAttempt(
                    evidence=case,
                    candidate=candidate,
                    target=prepared.experiment.target,
                    execution_plan=prepared.execution_plan,
                    safety_policy=prepared.safety_policy,
                    resource_limits=prepared.resource_limits,
                    phase="calibration",
                    arm="baseline",
                ),
            )

    asyncio.run(record_external_attempts())
    observations = store.list_compatible(
        prepared.identity,
        candidate_digest=candidate.digest,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
    )
    with pytest.raises(ValueError, match=message):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert runner.calls == 2
    assert (
        store.list_compatible(
            prepared.identity,
            candidate_digest=candidate.digest,
            role=ObservationRole.CALIBRATION,
            arm=ObservationArm.BASELINE,
        )
        == observations
    )
    assert not calibration_module._inflight_path(store).exists()


def test_committed_attempt_with_stale_marker_is_reconciled_without_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, prepared, runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    original = calibration_module._reconcile_inflight

    def interrupted_before_marker_clear(_store: ObservationStore) -> None:
        if calibration_module._inflight_path(_store).exists():
            raise RuntimeError("simulated process exit after observation commit")

    monkeypatch.setattr(calibration_module, "_reconcile_inflight", interrupted_before_marker_clear)
    with pytest.raises(RuntimeError, match="after observation commit"):
        run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    assert calibration_module._inflight_path(store).is_file()

    monkeypatch.setattr(calibration_module, "_reconcile_inflight", original)
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    assert result.outcome == "measurable"
    assert runner.calls == 1
    assert not calibration_module._inflight_path(store).exists()


def test_calibration_snapshot_rejects_claimed_outcome_not_supported_by_rows(tmp_path: Path) -> None:
    case, prepared, _runner = _prepared(
        tmp_path,
        outcomes=(True,),
        required_valid=1,
        minimum_matches=1,
        max_attempts=1,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    forged = SampledCalibrationResult("refused", "safety-refusal", result.observations)

    with pytest.raises(ValueError, match="outcome does not match"):
        save_sampled_calibration_result(
            workspace=CaseWorkspace(tmp_path / "case"),
            evidence=case,
            prepared=prepared,
            store=store,
            result=forged,
        )


@pytest.mark.parametrize("mismatch", ["workspace", "observations"])
def test_calibration_snapshot_refuses_mismatched_case_or_observation_prefix(
    tmp_path: Path, mismatch: str
) -> None:
    case, prepared, runner = _prepared(
        tmp_path, outcomes=(True,), required_valid=1, minimum_matches=1, max_attempts=1
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)
    workspace = CaseWorkspace(tmp_path / "case")
    if mismatch == "workspace":
        workspace = CaseWorkspace.create(
            tmp_path / "other-case",
            manifest=case.manifest.model_copy(update={"captured_at": "2026-09-02T10:00:00+00:00"}),
            request=case.request,
            nodes=case.context.nodes,
            default_experiment=case.default_experiment,
            decision=case.decision,
        )
        assert workspace.load().digest != case.digest
        message = "case does not match its workspace"
    else:
        result = SampledCalibrationResult(result.outcome, result.stop_reason, ())
        message = "observations changed"

    with pytest.raises(ValueError, match=message):
        save_sampled_calibration_result(
            workspace=workspace,
            evidence=case,
            prepared=prepared,
            store=store,
            result=result,
        )

    assert not (workspace.root / "results").exists()
    assert runner.calls == 1


def test_sampled_calibration_persists_a_private_versioned_snapshot(tmp_path: Path) -> None:
    case, prepared, _runner = _prepared(
        tmp_path,
        outcomes=(True, False, True),
        required_valid=3,
        minimum_matches=2,
        max_attempts=3,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    result = run_sampled_calibration(evidence=case, prepared=prepared, store=store)

    snapshot = save_sampled_calibration_result(
        workspace=CaseWorkspace(tmp_path / "case"),
        evidence=case,
        prepared=prepared,
        store=store,
        result=result,
    )

    assert snapshot.summary.schema_version == 1
    assert snapshot.summary.kind == "calibration"
    assert snapshot.summary.outcome == "measurable"
    assert snapshot.summary.matches == 2
    assert snapshot.summary.no_matches == 1
    assert snapshot.summary.calibration_observation_ids == tuple(
        item.observation_id for item in result.observations
    )
    assert snapshot.experiment.digest == prepared.experiment.digest
    assert snapshot.execution_plan.digest == prepared.execution_plan.digest
    assert (snapshot.root / "summary.json").stat().st_mode & 0o777 == 0o600
