"""Fixed-profile model identity at the runner result boundary."""

from __future__ import annotations

from dataclasses import dataclass

from ithrl.execution import CapabilityProfile
from ithrl.runner.contracts import (
    PreparedAttempt,
    ProviderAcceptanceState,
    Runner,
    RunnerError,
    RunnerErrorCode,
    RunResult,
)


@dataclass(frozen=True, slots=True)
class FixedModelRunner:
    """Retain charges but refuse sample credit after a known model reroute."""

    runner: Runner

    @property
    def fingerprint(self) -> str:
        return self.runner.fingerprint

    @property
    def capability_profile(self) -> CapabilityProfile:
        return self.runner.capability_profile

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        result = await self.runner.run(attempt, runtime_deadline=runtime_deadline)
        requested = attempt.execution_plan.model_requested
        if requested is not None and any(
            reported is not None and reported != requested
            for reported in (result.model_requested, result.model_returned)
        ):
            raise RunnerError(
                RunnerErrorCode.CONTRACT,
                "reported model differs from the fixed execution profile",
                reason_code="model-mismatch",
                provider_acceptance_state=(
                    ProviderAcceptanceState.ACCEPTED
                    if result.accounting.provider_calls_started
                    else ProviderAcceptanceState.NOT_STARTED
                ),
                model_requested=requested,
                model_returned=result.model_returned,
                provider=result.provider,
                endpoint=result.endpoint,
                service_tier=result.service_tier,
                usage=result.usage,
                accounting=result.accounting,
                native_output=result.native_output,
                effective_policy_digest=result.effective_policy_digest,
            )
        return result
