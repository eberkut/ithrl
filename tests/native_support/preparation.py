"""Construct native preparation receipts without harness discovery or provider access."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
from ithrl.experiment import (
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.preparation import NativePreparationReceipt
from native_support import codex, copilot


@dataclass(frozen=True)
class ReceiptInputs:
    workspace: CaseWorkspace
    original: Path
    receipt: Path
    experiment: Path
    evidence: CaseEvidence

    @property
    def remove(self) -> str:
        return self.evidence.editable_text()[0].context_id


def recorded_receipt(
    root: Path, harness: str, calibration: SampledCalibrationPhase
) -> ReceiptInputs:
    """Record constructed native facts using pure resolution, without runtime discovery."""

    root.mkdir(mode=0o700)
    if harness == "codex":
        workspace, evidence = codex._case(root, context_sensitive=True)
        capability = copilot._capability("final-response").model_copy(
            update={
                "runner_type": "codex",
                "harness": "codex",
                "source_schema": "codex-rollout-jsonl",
                "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
                "provider_calls_per_attempt": 4,
            }
        )
    else:
        _, workspace, evidence = copilot._case(root, "final-response", context_sensitive=True)
        capability = copilot._capability("final-response")
    original = root / "original"
    original.mkdir(mode=0o700)
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex" if harness == "codex" else "copilot",
            required_capability_digest=capability.digest,
        ),
        calibration=calibration,
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="constructed-receipt-facts",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(
            max_provider_calls=capability.provider_calls_per_attempt,
            max_wall_time_seconds=120,
            max_disposable_state_bytes=1024 * 1024,
        ),
    )
    assert report.ready
    assert report.plan is not None
    receipt = root / "receipt.json"
    atomic_write(
        receipt,
        NativePreparationReceipt.create(report.plan, experiment, original).model_dump_json(),
    )
    exact = root / "experiment.toml"
    atomic_write(exact, experiment.to_toml())
    return ReceiptInputs(workspace, original, receipt, exact, evidence)


@pytest.fixture(params=["codex", "copilot"])
def native_receipt(tmp_path: Path, request: pytest.FixtureRequest) -> ReceiptInputs:
    return recorded_receipt(
        tmp_path / "recorded",
        request.param,
        SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
