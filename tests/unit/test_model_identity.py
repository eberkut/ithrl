"""Fixed-profile identity preserves facts while denying rerouted sample credit."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ithrl.execution import CapabilityProfile
from ithrl.runner import PreparedAttempt, RunAccounting, RunResult, prepare_candidate
from ithrl.runner.contracts import (
    NativeOutputReference,
    ProviderAcceptanceState,
    RunnerError,
    RunnerErrorCode,
    TokenUsage,
)
from ithrl.runner.model_identity import FixedModelRunner
from native_support.comparison import _fixture


class ResultRunner:
    """Return one frozen normalized result without a process or network boundary."""

    def __init__(self, result: RunResult) -> None:
        self.result = result
        self.received: tuple[PreparedAttempt, float | None] | None = None

    @property
    def fingerprint(self) -> str:
        return "identity-test-runner"

    @property
    def capability_profile(self) -> CapabilityProfile:
        return CapabilityProfile.deterministic_fake(runner_version="3")

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        self.received = (attempt, runtime_deadline)
        return self.result


def _attempt(tmp_path: Path, requested: str | None) -> PreparedAttempt:
    fixture = _fixture(tmp_path)
    prepared = fixture.prepared
    plan = prepared.execution_plan.model_copy(update={"model_requested": requested})
    return PreparedAttempt(
        evidence=fixture.evidence,
        candidate=prepare_candidate(fixture.evidence, plan),
        target=prepared.experiment.target,
        execution_plan=plan,
        safety_policy=prepared.safety_policy,
        resource_limits=prepared.resource_limits,
        phase="calibration",
        arm="baseline",
    )


@pytest.mark.parametrize(
    ("requested", "returned"),
    [("fixed-model", "fixed-model"), ("fixed-model", None), (None, "observed-model"), (None, None)],
)
def test_matching_or_unknown_model_identity_returns_original_result(
    tmp_path: Path, requested: str | None, returned: str | None
) -> None:
    attempt = _attempt(tmp_path, requested)
    result = RunResult(
        attempt_id=attempt.attempt_id,
        effective_policy_digest=attempt.safety_policy.digest,
        model_requested=requested,
        model_returned=returned,
        final_text="sanitized observation",
        accounting=RunAccounting(),
    )
    runner = ResultRunner(result)
    guarded = FixedModelRunner(runner)

    observed = asyncio.run(guarded.run(attempt, runtime_deadline=123.0))

    assert observed is result
    assert runner.received == (attempt, 123.0)
    assert guarded.fingerprint == runner.fingerprint
    assert guarded.capability_profile == runner.capability_profile


@pytest.mark.parametrize("started", [0, 1])
@pytest.mark.parametrize(
    ("reported_requested", "returned"),
    [("fixed-model", "rerouted-model"), ("different-request", "fixed-model")],
)
def test_known_model_mismatch_retains_normalized_accounting_and_evidence(
    tmp_path: Path, started: int, reported_requested: str, returned: str
) -> None:
    attempt = _attempt(tmp_path, "fixed-model")
    native = NativeOutputReference(
        artifact_id="sanitized-native-output",
        sha256="a" * 64,
        media_type="application/json",
        size_bytes=32,
    )
    accounting = RunAccounting(
        provider_calls_started=started,
        provider_calls_completed=started,
        actions_requested=1,
        actions_denied=1,
        elapsed_milliseconds=17,
        native_output_bytes=32,
    )
    usage = TokenUsage(input_tokens=11, output_tokens=5, cached_input_tokens=3)
    result = RunResult(
        attempt_id=attempt.attempt_id,
        effective_policy_digest=attempt.safety_policy.digest,
        model_requested=reported_requested,
        model_returned=returned,
        provider="sanitized-provider",
        endpoint="https://example.invalid/inference",
        service_tier="sanitized-tier",
        usage=usage,
        accounting=accounting,
        native_output=native,
    )

    with pytest.raises(RunnerError) as caught:
        asyncio.run(FixedModelRunner(ResultRunner(result)).run(attempt))

    error = caught.value
    assert error.code is RunnerErrorCode.CONTRACT
    assert error.reason_code == "model-mismatch"
    assert error.provider_acceptance_state is (
        ProviderAcceptanceState.ACCEPTED if started else ProviderAcceptanceState.NOT_STARTED
    )
    assert error.model_requested == "fixed-model"
    assert error.model_returned == returned
    assert error.provider == result.provider
    assert error.endpoint == result.endpoint
    assert error.service_tier == result.service_tier
    assert error.usage == usage
    assert error.accounting == accounting
    assert error.native_output == native
    assert error.effective_policy_digest == attempt.safety_policy.digest
