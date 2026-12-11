"""Recorded native reconstruction remains pure and uses the runtime identity owners."""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import Literal

import pytest

from ithrl.case import CaseEvidence
from ithrl.execution import ResolvedExecutionPlan
from ithrl.experiment import (
    ExperimentDefinition,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
)
from ithrl.native_materialization import recorded_candidate_materialization
from ithrl.runner import prepare_candidate
from ithrl.runner.codex.materialize import codex_materialization_digest, materialize_codex_attempt
from ithrl.runner.copilot.materialize import (
    copilot_materialization_digest,
    materialize_copilot_attempt,
)
from unit.runner.codex.test_materialize import _attempt as codex_attempt
from unit.runner.codex.test_materialize import _evidence as codex_evidence
from unit.runner.copilot.test_materialize import _attempt as copilot_attempt
from unit.runner.copilot.test_materialize import _direct_records
from unit.runner.copilot.test_materialize import _evidence as copilot_evidence


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_recorded_native_materialization_never_constructs_runner_or_reads_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: Literal["codex", "copilot"]
) -> None:
    if harness == "codex":
        evidence = codex_evidence(tmp_path)
        attempt = codex_attempt(evidence)
        expected = codex_materialization_digest(materialize_codex_attempt(attempt))
    else:
        evidence = copilot_evidence(tmp_path, _direct_records())
        attempt = copilot_attempt(evidence)
        expected = copilot_materialization_digest(materialize_copilot_attempt(attempt))
    original = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=original.target,
        oracle=original.oracle,
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
        runner=NativeRunnerConfig(
            type=harness, required_capability_digest=attempt.execution_plan.capability.digest
        ),
    )
    plan = attempt.execution_plan.model_copy(update={"experiment_digest": experiment.digest})
    candidate = prepare_candidate(evidence, plan)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("recorded preparation performed runtime operation")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr("ithrl.runner.codex.runner.CodexRunner.__init__", forbidden)
    monkeypatch.setattr("ithrl.runner.copilot.runner.CopilotRunner.__init__", forbidden)
    monkeypatch.setattr("ithrl.runner.runtime.ProtectedOutputStore.open", forbidden)
    assert recorded_candidate_materialization(evidence, experiment, plan, candidate) == expected
    assert evidence.digest == candidate.case_digest
    from ithrl.ablation.preparation import _fixed_input, _preparation_budget

    assert len(_fixed_input(evidence)) == 1
    budget = _preparation_budget(evidence)
    assert budget.input_bytes == sum(
        len(artifact.content) for artifact in evidence.source_artifacts
    )
    budget.reconstruction()
    assert budget.examined_bytes == budget.input_bytes
    with pytest.raises(ValueError, match="recorded-materialization-execution-mismatch"):
        recorded_candidate_materialization(evidence, original, plan, candidate)


def _recorded_codex_profile(
    tmp_path: Path,
) -> tuple[CaseEvidence, SampledExperimentDefinition, ResolvedExecutionPlan]:
    evidence = codex_evidence(tmp_path)
    attempt = codex_attempt(evidence)
    original = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=original.target,
        oracle=original.oracle,
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=attempt.execution_plan.capability.digest
        ),
    )
    plan = ResolvedExecutionPlan.model_validate(
        {**attempt.execution_plan.model_dump(), "experiment_digest": experiment.digest}
    )
    return evidence, experiment, plan


def test_recorded_materialization_refuses_valid_candidate_from_another_runner_profile(
    tmp_path: Path,
) -> None:
    evidence, experiment, plan = _recorded_codex_profile(tmp_path)
    foreign = ResolvedExecutionPlan.model_validate(
        {**plan.model_dump(), "runner_fingerprint": "another-recorded-runner"}
    )
    candidate = prepare_candidate(evidence, foreign)
    assert candidate.execution_plan_digest == foreign.digest
    assert candidate.case_digest == evidence.digest
    with pytest.raises(ValueError, match="recorded-materialization-candidate-mismatch"):
        recorded_candidate_materialization(evidence, experiment, plan, candidate)


def test_recorded_materialization_refuses_valid_plan_for_another_experiment(tmp_path: Path) -> None:
    from ithrl.behavior import FinalResponseTarget
    from ithrl.execution import resolve_execution_plan

    evidence, experiment, plan = _recorded_codex_profile(tmp_path)
    foreign_experiment = SampledExperimentDefinition.model_validate(
        {**experiment.model_dump(), "target": FinalResponseTarget(text_contains="another-target")}
    )
    resolved = resolve_execution_plan(
        plan.capability,
        foreign_experiment,
        evidence=evidence,
        runner_fingerprint=plan.runner_fingerprint,
        safety_policy=plan.safety_policy,
        resource_limits=plan.resource_limits,
    )
    assert resolved.ready
    foreign = resolved.plan
    assert foreign is not None
    candidate = prepare_candidate(evidence, foreign)
    with pytest.raises(ValueError, match="recorded-materialization-execution-mismatch"):
        recorded_candidate_materialization(evidence, experiment, foreign, candidate)
