"""Reproduce provider-free alternative-family and interaction design checks."""

# Assertions verify research invariants; optimization is refused below.
# ruff: noqa: S101

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ithrl.comparison.contracts import (
    ComparisonCalibration,
    ComparisonConfiguration,
    ComparisonConfirmation,
    ComparisonLimits,
)
from ithrl.comparison.engine import comparison_budget_bounds, comparison_budget_refusal
from ithrl.execution.budget import SamplingAttemptCost, sampling_freshness_refusal
from ithrl.experiment import MAX_SAMPLING_FRESHNESS_SECONDS, SamplingArmTarget
from ithrl.mutation import ContextSelection
from ithrl.results.validation import loads_json

from .examples import run_examples
from .inference import run_statistics
from .lifecycle import run_lifecycle

REFERENCE = Path(__file__).with_name("results.json")
COUNTS = (20, 40, 60, 80, 120, 160)
TIMEOUTS = (30, 60, 120)
FRESHNESS_SECONDS = 14_400

if not __debug__:
    raise SystemExit("Explanation study requires assertions; do not use Python optimization.")


def _count_only_configuration(
    original: int,
    candidate: int,
    cost: SamplingAttemptCost,
    *,
    alpha: float,
    freshness: int,
) -> ComparisonConfiguration:
    """Reuse budget arithmetic; this is not either proposed family's inference or calibration."""

    calibration = SamplingArmTarget(required_valid=3, max_attempts=3)
    return ComparisonConfiguration(
        objective="degradation",
        reference=ContextSelection(),
        candidate=ContextSelection(removed_context_ids=("cost-only-unit",)),
        calibration=ComparisonCalibration(
            reference=calibration,
            candidate=calibration,
            positive_minimum_matches=1,
            negative_maximum_matches=3,
        ),
        confirmation=ComparisonConfirmation(
            reference=SamplingArmTarget(required_valid=original, max_attempts=original),
            candidate=SamplingArmTarget(required_valid=candidate, max_attempts=candidate),
            alpha=alpha,
        ),
        minimum_effect=0,
        seed=62,
        eligibility_policy="independent-safe-preaccept-only",
        freshness_seconds=freshness,
        limits=ComparisonLimits(
            max_provider_calls=(6 + original + candidate) * cost.provider_calls,
            max_wall_time_seconds=(6 + original + candidate) * cost.runner_seconds + 300,
            attempt_timeout_seconds=cost.runner_seconds - 3,
        ),
    )


def _family_cost(
    kind: str,
    original: int,
    candidate: int,
    *,
    timeout: int,
    request_cap: int,
    screens: int = 8,
    freshness: int = FRESHNESS_SECONDS,
) -> dict[str, Any]:
    """Sum disjoint raw two-arm blocks and check one complete-family freshness window."""

    cost = SamplingAttemptCost(provider_calls=request_cap, runner_seconds=timeout + 3)
    child = _count_only_configuration(original, candidate, cost, alpha=0.0125, freshness=freshness)
    bounds = comparison_budget_bounds(child, cost)
    prefix = 3 + screens * 6 if kind == "alternatives" else 0
    attempts = prefix + 2 * bounds.planned_attempts
    confirmation = 2 * bounds.confirmation_attempts
    assert attempts == (
        15 + 6 * screens + 2 * (original + candidate) if prefix else 12 + 4 * candidate
    )
    return {
        "kind": kind,
        "original_per_child": original,
        "candidate_per_child": candidate,
        "attempt_timeout_seconds": timeout,
        "cleanup_seconds": 3,
        "provider_calls_per_attempt": request_cap,
        "screening_comparison_ceiling": screens if prefix else 0,
        "discovery_attempt_ceiling": prefix,
        "postselection_calibration_attempts": 2 * bounds.calibration_attempts,
        "confirmation_attempts": confirmation,
        "total_attempt_ceiling": attempts,
        "provider_call_ceiling": attempts * cost.provider_calls,
        "runner_seconds": attempts * cost.runner_seconds,
        "confirmation_runner_seconds": confirmation * cost.runner_seconds,
        "freshness_seconds": freshness,
        "whole_family_freshness_refusal": sampling_freshness_refusal(
            remaining_attempts=confirmation,
            attempt_cost=cost,
            remaining_seconds=freshness,
        ),
        "count_surrogate_child_budget_refusal": comparison_budget_refusal(child, cost),
        "one_child_arithmetic": asdict(bounds),
    }


def _qualification_package(kind: str, cap: int) -> dict[str, Any]:
    """An unapproved prospective package, including controls and independent review."""

    original, candidate = (20, 120) if kind == "alternatives" else (40, 40)
    freshness = 43_200 if kind == "alternatives" else 28_800
    budget = _family_cost(
        kind, original, candidate, timeout=120, request_cap=cap, freshness=freshness
    )
    # Two independent reviewers, 60 seconds per output each. This is an allowance,
    # not measured human effort; final review follows terminal model collection.
    calibration_outputs = budget["postselection_calibration_attempts"] + (
        3 if kind == "alternatives" else 0
    )
    calibration_review = calibration_outputs * 120
    final_review = budget["confirmation_attempts"] * 120
    control_count = 6 if kind == "alternatives" else 8
    control_seconds = control_count * 123
    setup_operations, setup_seconds = 4, 600
    run_clock = 57_600 if kind == "alternatives" else 28_800
    operator_window = 100_800 if kind == "alternatives" else 57_600
    # Selected-context/undo controls follow discovery. Charge every control to
    # the same elapsed clock conservatively, including controls run before inference.
    charged_run_clock = (
        budget["runner_seconds"] + calibration_review + setup_seconds + control_seconds
    )
    total = charged_run_clock + final_review
    refusals = []
    if budget["whole_family_freshness_refusal"]:
        refusals.append("whole-family-freshness")
    if charged_run_clock >= run_clock:
        refusals.append("comparison-clock")
    if total >= operator_window:
        refusals.append("operator-window")
    return {
        **budget,
        "uses_existing_120_second_attempt_bound": True,
        "freshness_contract_ceiling_seconds": MAX_SAMPLING_FRESHNESS_SECONDS,
        "alpha_per_harness_family": 0.025,
        "combined_two_harness_family_alpha": 0.05,
        "margin": 0.10 if kind == "alternatives" else None,
        "interaction_threshold": 0.10 if kind == "interaction" else None,
        "setup_operations": setup_operations,
        "setup_allotment_seconds": setup_seconds,
        "zero_forwarding_control_invocations": control_count,
        "control_runner_seconds": control_seconds,
        "calibration_blind_review_seconds": calibration_review,
        "calibration_outputs_for_review": calibration_outputs,
        "final_blind_review_seconds": final_review,
        "comparison_clock_seconds": run_clock,
        "model_controls_setup_calibration_review_seconds": charged_run_clock,
        "operator_window_seconds": operator_window,
        "model_controls_setup_reviews_seconds": total,
        "local_overhead_allowance_seconds": operator_window - total,
        "clock_overhead_allowance_seconds": run_clock - charged_run_clock,
        "static_refusals": refusals,
        "statistically_or_operationally_qualified": False,
        "provider_execution_authorized": False,
    }


def run_costs() -> dict[str, Any]:
    rows = [
        _family_cost(kind, n, n, timeout=timeout, request_cap=cap)
        for kind in ("alternatives", "interaction")
        for timeout in TIMEOUTS
        for cap in (3, 1)
        for n in COUNTS
    ]
    prototypes = [
        _qualification_package(kind, cap)
        for kind in ("alternatives", "interaction")
        for cap in (3, 1)
    ]
    assert all(not row["static_refusals"] for row in prototypes)
    assert all(row["freshness_seconds"] <= MAX_SAMPLING_FRESHNESS_SECONDS for row in prototypes)
    rejected_allocations = [
        _family_cost(
            "alternatives",
            no,
            nc,
            timeout=120,
            request_cap=cap,
            freshness=MAX_SAMPLING_FRESHNESS_SECONDS,
        )
        for no, nc in ((80, 320), (20, 480))
        for cap in (3, 1)
    ]
    assert all(
        row["whole_family_freshness_refusal"] == "freshness-budget" for row in rejected_allocations
    )
    completion = [
        {
            "kind": kind,
            "confirmation_attempts": n,
            "independent_constant_attempt_validity": q,
            "probability_all_confirmation_attempts_valid": q**n,
        }
        for kind, n in (("alternatives", 280), ("interaction", 160))
        for q in (0.99, 0.995, 0.999, 0.9995, 0.9999)
    ]
    required_validity = [
        {
            "kind": kind,
            "confirmation_attempts": n,
            "desired_completion_probability": probability,
            "required_independent_constant_attempt_validity": probability ** (1 / n),
        }
        for kind, n in (("alternatives", 280), ("interaction", 160))
        for probability in (0.8, 0.9)
    ]
    assert all(
        abs(
            row["required_independent_constant_attempt_validity"] ** row["confirmation_attempts"]
            - row["desired_completion_probability"]
        )
        < 1e-12
        for row in required_validity
    )
    for n in COUNTS:
        row = next(
            r
            for r in rows
            if r["kind"] == "alternatives"
            and r["candidate_per_child"] == n
            and r["attempt_timeout_seconds"] == 120
            and r["provider_calls_per_attempt"] == 3
        )
        assert row["total_attempt_ceiling"] == 63 + 4 * n
        assert row["provider_call_ceiling"] == (63 + 4 * n) * 3
    return {
        "scope": "prospective arithmetic; no runtime, source profile or provider execution",
        "owners": [
            "comparison_budget_bounds",
            "comparison_budget_refusal",
            "SamplingAttemptCost",
            "sampling_freshness_refusal",
        ],
        "count_only_comparison_surrogates_are_not_family_calibration_or_inference": True,
        "strict_eligibility": True,
        "replacement_slots": 0,
        "inter_attempt_delay_seconds": 0,
        "balanced_frontier": rows,
        "proposed_qualification_packages": prototypes,
        "equal_tail_grid_power_targets_refused_at_existing_freshness_ceiling": rejected_allocations,
        "confirmation_completion_sensitivity": {
            "assumptions": "independent constant per-attempt validity; no replacement; fixed confirmation counts",
            "observed_validity_rates": None,
            "rows": completion,
            "required_validity": required_validity,
            "excludes_discovery_calibration_review_and_behavioral_confirmation": True,
            "not_multiplied_by_conditional_behavioral_power": True,
        },
        "limits": [
            "primary proposals use the existing 120-second attempt bound plus three-second cleanup",
            "30/60-second rows are sensitivity calculations, not dependencies or qualified profiles",
            "revised freshness and run/operator windows are proposals, not stationarity evidence",
            "timeout changes alter the execution profile; errors never become behavioral losses",
            "freshness and clocks are full-family bounds, not renewed at child boundaries",
            "review and setup are allotted, not measured or enforced by this research prototype",
            "exact native process counts, aggregate tokens, monetary cost and human effort are unknown",
            "passing static arithmetic supplies neither practical power nor execution approval",
        ],
    }


def _rounded(value: Any) -> Any:
    if isinstance(value, float):
        return float(format(value, ".12g"))
    if isinstance(value, dict):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_rounded(item) for item in value]
    return value


def _reference_matches(actual: Any, expected: Any, key: str = "") -> bool:
    # Residuals from independent solvers are numerical diagnostics. Recheck their
    # declared tolerance instead of freezing platform-dependent rounding noise.
    if key in {"maximum_absolute_error", "absolute_error"}:
        tolerance = 1e-11 if key == "maximum_absolute_error" else 1e-12
        return all(
            type(value) in {float, int} and 0 <= value < tolerance for value in (actual, expected)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _reference_matches(actual[name], expected[name], name) for name in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _reference_matches(a, b, key) for a, b in zip(actual, expected, strict=True)
        )
    return type(actual) is type(expected) and actual == expected


def _check_reference_validation() -> None:
    """Reject malformed frozen values as well as failed recomputed diagnostics."""

    for key in ("maximum_absolute_error", "absolute_error"):
        for invalid in (None, True, False, -1, 1, float("nan"), float("inf")):
            assert not _reference_matches(0.0, invalid, key)
            assert not _reference_matches(invalid, 0.0, key)
        assert _reference_matches(0.0, 1e-14, key)
    assert not _reference_matches(False, 0)
    assert not _reference_matches(0, False)
    assert not _reference_matches({"value": False}, {"value": 0})
    assert _reference_matches({"value": False}, {"value": False})
    for malformed in ('{"schema_version": 2, "schema_version": 1}', '{"value": NaN}'):
        try:
            loads_json(malformed, label="explanation reference")
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous or nonfinite reference accepted")


def report() -> dict[str, Any]:
    _check_reference_validation()
    statistics = run_statistics()
    assert statistics["verification"]["passed"]
    return _rounded(
        {
            "schema_version": 1,
            "kind": "explanation-family-design-study",
            "actual_provider_calls": 0,
            "native_harnesses_started": 0,
            "production_feature_implemented": False,
            "examples": run_examples(),
            "statistics": statistics,
            "lifecycle": run_lifecycle(),
            "costs": run_costs(),
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Check the frozen reference results.")
    parser.add_argument("--output", type=Path, help="Write a new report, refusing existing files.")
    options = parser.parse_args()
    if options.verify and options.output is not None:
        parser.error("--verify and --output are separate operations")
    value = report()
    encoded = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if options.verify:
        if not _reference_matches(
            value,
            loads_json(REFERENCE.read_text(encoding="utf-8"), label="explanation reference"),
        ):
            raise SystemExit("Explanation study differs from results.json")
        print(  # noqa: T201
            "Verified explanation examples, exact bounds/power, lifecycle and complete cost proposals."
        )
    elif options.output is not None:
        with options.output.open("x", encoding="utf-8") as stream:
            stream.write(encoded)
    else:
        print(encoded, end="")  # noqa: T201


if __name__ == "__main__":
    main()
