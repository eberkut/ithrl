from __future__ import annotations

from typing import Literal, cast

import pytest

from ithrl.execution.budget import (
    SamplingAttemptCost,
    calibration_budget_bounds,
    sampling_attempt_cost,
    sampling_budget_refusal,
    sampling_freshness_refusal,
)
from ithrl.execution.contracts import CapabilityProfile, ResourceLimits
from ithrl.experiment import SampledCalibrationPhase
from ithrl.observations import SamplingBudgetAllowance


def _allowance(
    *,
    calls: int = 20,
    seconds: int = 100,
    comparisons: int = 3,
    confirmation_calls: int = 4,
    confirmation_seconds: int = 20,
) -> SamplingBudgetAllowance:
    return SamplingBudgetAllowance(
        run_id="run-1",
        max_provider_calls=calls,
        max_wall_time_seconds=seconds,
        max_candidate_comparisons=comparisons,
        confirmation_provider_calls=confirmation_calls,
        confirmation_runner_seconds=confirmation_seconds,
    )


def test_sampling_attempt_cost_includes_cancellation_grace() -> None:
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(mode="python"),
            "deterministic": False,
            "provider_transport": "required",
            "provider_calls_per_attempt": 2,
            "provider": "fixture-provider",
            "endpoint": "https://provider.invalid",
            "cancellation_grace_seconds": 3,
        }
    )

    assert sampling_attempt_cost(
        capability, ResourceLimits(max_provider_calls=2, max_wall_time_seconds=7)
    ) == SamplingAttemptCost(provider_calls=2, runner_seconds=10)


@pytest.mark.parametrize(("seconds", "expected"), [(145, None), (144, "wall-time-budget")])
@pytest.mark.parametrize("wait_completed", [False, True])
def test_pacing_preserves_confirmation_wall_budget(
    seconds: int, expected: str | None, wait_completed: bool
) -> None:
    allowance = _allowance(calls=14, seconds=seconds).model_copy(
        update={"inter_attempt_delay_seconds": 15}
    )
    assert (
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=4,
            elapsed_seconds=35 if wait_completed else 20,
            remaining_attempts=3,
            attempt_cost=SamplingAttemptCost(provider_calls=2, runner_seconds=10),
            confirmation_attempts=2,
            search_blocks=1,
            initial_pause_seconds=0 if wait_completed else 15,
            role="search",
        )
        == expected
    )


@pytest.mark.parametrize(("seconds", "expected"), [(70, None), (69, "wall-time-budget")])
@pytest.mark.parametrize("wait_completed", [False, True])
def test_paced_confirmation_charges_only_remaining_pauses(
    seconds: int, expected: str | None, wait_completed: bool
) -> None:
    allowance = _allowance(calls=8, seconds=seconds).model_copy(
        update={"inter_attempt_delay_seconds": 15}
    )
    assert (
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=4,
            elapsed_seconds=35 if wait_completed else 20,
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=2, runner_seconds=10),
            confirmation_attempts=2,
            search_blocks=1,
            initial_pause_seconds=0 if wait_completed else 15,
            role="confirmation",
        )
        == expected
    )


@pytest.mark.parametrize(("window", "expected"), [(51, None), (50, "freshness-budget")])
@pytest.mark.parametrize("wait_completed", [False, True])
def test_freshness_admission_does_not_charge_a_completed_initial_pause(
    window: int, expected: str | None, wait_completed: bool
) -> None:
    elapsed = 15 if wait_completed else 0
    assert (
        sampling_freshness_refusal(
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=1, runner_seconds=10),
            remaining_seconds=window - elapsed,
            initial_pause_seconds=0 if wait_completed else 15,
            inter_attempt_delay_seconds=15,
        )
        == expected
    )


@pytest.mark.parametrize("pause", [True, -1, float("nan"), float("inf")])
def test_budget_helpers_refuse_invalid_outstanding_pause(pause: float) -> None:
    with pytest.raises(ValueError, match="initial pause must be finite nonnegative"):
        sampling_freshness_refusal(
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=1, runner_seconds=10),
            remaining_seconds=100,
            initial_pause_seconds=pause,
        )


@pytest.mark.parametrize("pause", [0, 15])
def test_completed_confirmation_needs_no_further_pacing_capacity(pause: int) -> None:
    cost = SamplingAttemptCost(provider_calls=2, runner_seconds=10)
    assert (
        sampling_freshness_refusal(
            remaining_attempts=0,
            attempt_cost=cost,
            remaining_seconds=1,
            initial_pause_seconds=pause,
            inter_attempt_delay_seconds=15,
        )
        is None
    )
    assert (
        sampling_budget_refusal(
            allowance=_allowance(seconds=100),
            charged_provider_calls=20,
            elapsed_seconds=100,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=2,
            search_blocks=0,
            role="confirmation",
            initial_pause_seconds=pause,
        )
        is None
    )


def test_search_budget_fits_exact_remaining_cost_and_protected_confirmation() -> None:
    cost = SamplingAttemptCost(provider_calls=2, runner_seconds=10)

    assert (
        sampling_budget_refusal(
            allowance=_allowance(
                calls=14, seconds=70, confirmation_calls=4, confirmation_seconds=20
            ),
            charged_provider_calls=4,
            elapsed_seconds=20,
            remaining_attempts=3,  # Includes any retry or replacement slots.
            attempt_cost=cost,
            confirmation_attempts=2,
            search_blocks=3,
            initial_pause_seconds=0,
            role="search",
        )
        is None
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"calls": 13}, "provider-call-budget"),
        ({"seconds": 69}, "wall-time-budget"),
        ({"confirmation_calls": 3}, "confirmation-call-reserve"),
        ({"confirmation_seconds": 19}, "confirmation-time-reserve"),
    ],
)
def test_search_budget_refuses_insufficient_call_or_time_capacity(
    changes: dict[str, int], expected: str
) -> None:
    assert (
        sampling_budget_refusal(
            allowance=_allowance(**changes),
            charged_provider_calls=4,
            elapsed_seconds=20,
            remaining_attempts=3,
            attempt_cost=SamplingAttemptCost(provider_calls=2, runner_seconds=10),
            confirmation_attempts=2,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
        == expected
    )


def test_confirmation_consumes_reserve_without_double_charging() -> None:
    assert (
        sampling_budget_refusal(
            allowance=_allowance(
                calls=8, seconds=40, confirmation_calls=4, confirmation_seconds=20
            ),
            charged_provider_calls=4,
            elapsed_seconds=20,
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=2, runner_seconds=10),
            confirmation_attempts=2,
            search_blocks=1,
            initial_pause_seconds=0,
            role="confirmation",
        )
        is None
    )


def test_confirmation_fits_remaining_whole_block_after_search_usage() -> None:
    assert (
        sampling_budget_refusal(
            allowance=_allowance(
                calls=7, seconds=50, confirmation_calls=4, confirmation_seconds=20
            ),
            charged_provider_calls=4,
            elapsed_seconds=20,
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=2, runner_seconds=10),
            confirmation_attempts=2,
            search_blocks=1,
            initial_pause_seconds=0,
            role="confirmation",
        )
        == "provider-call-budget"
    )


def test_expired_wall_time_and_comparison_limit_are_refused() -> None:
    cost = SamplingAttemptCost(provider_calls=1, runner_seconds=5)
    assert (
        sampling_budget_refusal(
            allowance=_allowance(seconds=24, confirmation_seconds=5),
            charged_provider_calls=0,
            elapsed_seconds=20,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
        == "wall-time-budget"
    )
    assert (
        sampling_budget_refusal(
            allowance=_allowance(comparisons=1, confirmation_seconds=5),
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=2,
            initial_pause_seconds=0,
            role="search",
        )
        == "candidate-limit"
    )


def test_invalid_budget_arguments_fail_closed() -> None:
    allowance = _allowance(confirmation_seconds=5)
    cost = SamplingAttemptCost(provider_calls=1, runner_seconds=5)
    with pytest.raises(TypeError, match="attempt_cost must be SamplingAttemptCost"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=0,
            attempt_cost=object(),  # ty: ignore[invalid-argument-type]
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
    with pytest.raises(ValueError, match="charged provider calls"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=True,
            elapsed_seconds=0,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
    with pytest.raises(ValueError, match="elapsed seconds"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=0,
            elapsed_seconds=float("inf"),
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
    with pytest.raises(ValueError, match="remaining attempts"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=-1,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
    with pytest.raises(ValueError, match="confirmation attempts"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=0,
            search_blocks=1,
            initial_pause_seconds=0,
            role="search",
        )
    with pytest.raises(ValueError, match="role"):
        sampling_budget_refusal(
            allowance=allowance,
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=0,
            attempt_cost=cost,
            confirmation_attempts=1,
            search_blocks=1,
            initial_pause_seconds=0,
            role=cast(Literal["search", "confirmation"], "unsupported"),
        )


def test_confirmation_can_run_without_any_search_blocks() -> None:
    assert (
        sampling_budget_refusal(
            allowance=_allowance(
                calls=4,
                seconds=20,
                comparisons=1,
                confirmation_calls=2,
                confirmation_seconds=10,
            ),
            charged_provider_calls=0,
            elapsed_seconds=0,
            remaining_attempts=2,
            attempt_cost=SamplingAttemptCost(provider_calls=1, runner_seconds=5),
            confirmation_attempts=2,
            search_blocks=0,
            initial_pause_seconds=0,
            role="confirmation",
        )
        is None
    )


def test_attempt_cost_requires_enforceable_per_attempt_call_limit() -> None:
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(mode="python"),
            "deterministic": False,
            "provider_transport": "required",
            "provider_calls_per_attempt": 2,
            "provider": "fixture-provider",
            "endpoint": "https://provider.invalid",
        }
    )
    with pytest.raises(ValueError, match="provider-call limit"):
        sampling_attempt_cost(capability, ResourceLimits(max_provider_calls=1))
    with pytest.raises(ValueError, match="input-token limit"):
        sampling_attempt_cost(
            capability,
            ResourceLimits(max_provider_calls=2, max_input_tokens=100),
        )


@pytest.mark.parametrize(
    ("provider_calls", "runner_seconds"),
    [(-1, 1), (1, 0), (True, 1), (1, True)],
)
def test_attempt_cost_requires_nonnegative_calls_and_positive_seconds(
    provider_calls: int, runner_seconds: int
) -> None:
    with pytest.raises(ValueError, match="integer"):
        SamplingAttemptCost(provider_calls=provider_calls, runner_seconds=runner_seconds)


def test_credential_free_fake_collection_has_zero_provider_cost() -> None:
    profile = CapabilityProfile.deterministic_fake()
    assert sampling_attempt_cost(
        profile, ResourceLimits(max_wall_time_seconds=1)
    ) == SamplingAttemptCost(provider_calls=0, runner_seconds=1)
    with pytest.raises(ValueError, match="at least one provider call"):
        sampling_attempt_cost(profile.model_copy(update={"deterministic": False}), ResourceLimits())


@pytest.mark.parametrize("phase", ["sampling", "calibration"])
def test_deterministic_collection_cannot_claim_zero_cost_for_provider_transport(phase: str) -> None:
    profile = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(mode="python"),
            "provider_transport": "required",
            "provider_calls_per_attempt": 1,
            "provider": "fixture-provider",
            "endpoint": "https://fixture.invalid",
        }
    )
    if phase == "sampling":
        with pytest.raises(ValueError, match="credential-free fake runner"):
            sampling_attempt_cost(profile, ResourceLimits())
    else:
        calibration = SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1)
        with pytest.raises(ValueError, match="credential-free fake runner"):
            calibration_budget_bounds(calibration, profile, ResourceLimits())
