"""Reproduce the provider-free minimality claim, power and complete-phase costs."""

# Assertions are research checks; optimized execution is refused below.
# ruff: noqa: S101

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from math import comb, isclose, nextafter
from pathlib import Path

from ithrl.execution.budget import (
    SamplingAttemptCost,
    sampling_freshness_refusal,
    sampling_remaining_seconds,
)
from ithrl.experiment import MAX_SAMPLING_FRESHNESS_SECONDS
from ithrl.results.validation import loads_json
from ithrl.statistics import BinomialSample

from .examples import run_examples
from .inference import Plan, confirm, endpoints, family_power, gate_power, independent_endpoint

REFERENCE = Path(__file__).with_name("results.json")
ALPHA = 0.025
ALLOCATIONS = (
    (20, 20, 20),
    (40, 40, 40),
    (80, 80, 80),
    (120, 120, 120),
    (240, 240, 240),
    (20, 120, 20),
    (40, 120, 40),
    (80, 240, 40),
    (20, 320, 20),
    (80, 320, 80),
)
SCENARIOS = {
    "stable-strong-loss": (0.99, 0.99, 0.20),
    "variable-strong-loss": (0.95, 0.95, 0.20),
    "stable-near-margin": (0.99, 0.99, 0.85),
}

if not __debug__:
    raise SystemExit("Minimality study requires assertions; do not use Python optimization.")


def run_numerical_checks() -> dict:
    """Independent endpoint inversion, finite sums, coverage and exact boundary checks."""

    errors = []
    for n in (1, 4, 12, 40):
        for gamma in (ALPHA / 2, ALPHA / 18):
            low, high = endpoints(n, gamma)
            errors.extend(
                abs(values[x] - independent_endpoint(x, n, gamma, lower=lower))
                for values, lower in ((low, True), (high, False))
                for x in range(n + 1)
            )
    assert max(errors) < 1e-11
    finite_sum_error = 0.0
    for preservation in (True, False):
        for no, nt in ((8, 12), (12, 8)):
            gamma = ALPHA / 2
            lt, ut = endpoints(nt, gamma)
            lo, uo = endpoints(no, gamma)
            accepted = []
            for x in range(nt + 1):
                for y in range(no + 1):
                    bound = lt[x] - uo[y] if preservation else ut[x] - lo[y]
                    if bound >= -0.1 if preservation else bound < -0.1:
                        accepted.append((x, y))
            assert 0 < len(accepted) < (nt + 1) * (no + 1)
            for po, pt in ((0.0, 1.0), (0.3, 0.8), (1.0, 0.0), (0.8, 0.3)):
                brute = sum(
                    comb(nt, x)
                    * pt**x
                    * (1 - pt) ** (nt - x)
                    * comb(no, y)
                    * po**y
                    * (1 - po) ** (no - y)
                    for x, y in accepted
                )
                actual = gate_power(
                    n_tested=nt,
                    n_original=no,
                    tested_rate=pt,
                    original_rate=po,
                    gamma=gamma,
                    margin=0.1,
                    preservation=preservation,
                )
                if 0 < po < 1 and 0 < pt < 1:
                    assert 0 < actual < 1
                finite_sum_error = max(finite_sum_error, abs(brute - actual))
    assert finite_sum_error < 1e-12

    # Directly enumerate one-sided endpoint coverage at a fixed probability grid.
    from scipy.stats import binom

    coverage = []
    for n in (3, 12, 40):
        lo, hi = endpoints(n, ALPHA / 2)
        for p in (0, 0.1, 0.3, 0.5, 0.9, 1):
            lower_miss = sum(float(binom.pmf(x, n, p)) for x in range(n + 1) if lo[x] > p)
            upper_miss = sum(float(binom.pmf(x, n, p)) for x in range(n + 1) if hi[x] < p)
            assert max(lower_miss, upper_miss) <= ALPHA / 2 + 1e-12
            coverage.append(max(lower_miss, upper_miss))

    plan = Plan(1, 120, 120, 120, alpha=ALPHA)
    pairs = (
        (BinomialSample(120, 120), BinomialSample(120, 120)),
        (BinomialSample(0, 120), BinomialSample(120, 120)),
    )
    lb = confirm(plan, pairs)["marginal_bounds"][0]
    boundary = -lb
    preservation = []
    for margin in (nextafter(boundary, 0), boundary, nextafter(boundary, 1)):
        preservation.append(
            confirm(Plan(1, 120, 120, 120, alpha=ALPHA, margin=margin), pairs)["numerical_gates"][0]
        )
    assert preservation == [False, True, True]
    ub = confirm(plan, pairs)["marginal_bounds"][1]
    loss_boundary = -ub
    loss = []
    for margin in (nextafter(loss_boundary, 0), loss_boundary, nextafter(loss_boundary, 1)):
        loss.append(
            confirm(Plan(1, 120, 120, 120, alpha=ALPHA, margin=margin), pairs)["numerical_gates"][1]
        )
    assert loss == [True, False, False]
    incomplete = (pairs[0], (BinomialSample(0, 119), pairs[1][1]))
    assert confirm(plan, incomplete)["marginal_bounds"] is None
    assert confirm(plan, pairs, eligible=False)["verdict"] == "unresolved"

    # A false conjunction can have just one false component. These are pointwise
    # numerical regressions; the containment proof supplies the general guarantee.
    false_claims = []
    for k in (1, 2, 4, 8):
        # Dyadic margin and boundary rates avoid decimal null-boundary drift.
        p = Plan(k, 40, 120, 40, alpha=ALPHA, margin=0.125)
        for name, po, pc, pn in (
            ("candidate-does-not-preserve", 0.8, 0.6, 0.1),
            ("neighbor-at-margin", 1.0, 1.0, 0.875),
            ("neighbor-preserves", 0.8, 0.99, 0.8),
        ):
            rates = (pn,) + (0.1,) * (k - 1)
            row = family_power(p, original=po, candidate=pc, neighbors=rates)
            false_power = (
                row["candidate_gate_power"]
                if name.startswith("candidate-")
                else row["neighbor_gate_powers"][0]
            )
            companions = (
                row["neighbor_gate_powers"]
                if name.startswith("candidate-")
                else (row["candidate_gate_power"], *row["neighbor_gate_powers"][1:])
            )
            assert all(power > 0.8 for power in companions)
            assert 0 < false_power <= ALPHA + 1e-12
            assert row["conditional_family_power"] <= false_power + 1e-12
            assert row["conditional_family_power"] <= ALPHA + 1e-12
            false_claims.append(
                {
                    "case": name,
                    "allocation": asdict(p),
                    "rates_original_candidate_first_neighbor": (po, pc, pn),
                    "remaining_neighbor_rate": 0.1,
                    "false_component_gate_power": false_power,
                    "minimum_companion_gate_power": min(companions),
                    "false_confirmation_probability": row["conditional_family_power"],
                }
            )
    return {
        "maximum_endpoint_error": max(errors),
        "maximum_finite_sum_error": finite_sum_error,
        "maximum_grid_endpoint_miscoverage": max(coverage),
        "weak_preservation_adjacent_float_gates": preservation,
        "strict_nonpreservation_adjacent_float_gates": loss,
        "false_conjunction_checks": false_claims,
    }


def phase_cost(plan: Plan, *, request_cap: int = 1, delay: int = 0) -> dict:
    """Complete postselection-phase reservation, not expected latency or search cost."""

    attempt_timeout_seconds = 120
    cancellation_grace_seconds = 3
    cost = SamplingAttemptCost(
        provider_calls=request_cap,
        runner_seconds=attempt_timeout_seconds + cancellation_grace_seconds,
    )
    calibration = 6 * (plan.neighbors + 1)
    confirmation = plan.confirmation_attempts
    controls = 2 * (plan.neighbors + 2)
    total = calibration + confirmation
    # Current family admission reserves a full pause before each future attempt.
    confirmation_seconds = sampling_remaining_seconds(
        remaining_attempts=confirmation,
        attempt_cost=cost,
        initial_pause_seconds=delay,
        inter_attempt_delay_seconds=delay,
    )
    model_seconds = sampling_remaining_seconds(
        remaining_attempts=total,
        attempt_cost=cost,
        initial_pause_seconds=delay,
        inter_attempt_delay_seconds=delay,
    )
    # The frozen deterministic target predicate classifies every observation. Human
    # allowance reviews all calibration outputs and a fixed 3 outputs/arm in the
    # final evidence, not every confirmatory response or outcome-selected examples.
    final_review_outputs = sum(min(3, size) for pair in plan.targets for size in pair)
    review_outputs = calibration + final_review_outputs
    output_review_seconds = review_outputs * 60
    # Two independent reviewers each receive five minutes before collection and
    # five after it for the debugging question, frozen predicate and conclusion.
    independent_review_seconds = 1200
    review_seconds = output_review_seconds + independent_review_seconds
    setup_seconds = 600
    control_seconds = controls * cost.runner_seconds
    run_seconds = (
        model_seconds
        + setup_seconds
        + control_seconds
        + calibration * 60
        + independent_review_seconds // 2
    )
    complete_seconds = model_seconds + setup_seconds + control_seconds + review_seconds
    return {
        "neighbors": plan.neighbors,
        "confirmation_attempts": confirmation,
        "calibration_attempts": calibration,
        "provider_attempt_ceiling": total,
        "zero_forwarding_control_invocations": controls,
        "provider_call_ceiling": total * request_cap,
        "provider_calls_per_attempt_ceiling": request_cap,
        "attempt_timeout_seconds": attempt_timeout_seconds,
        "cancellation_grace_seconds": cancellation_grace_seconds,
        "inter_attempt_delay_seconds": delay,
        "confirmation_runner_and_pacing_seconds": confirmation_seconds,
        "model_runner_and_pacing_seconds": model_seconds,
        "setup_allowance_seconds": setup_seconds,
        "control_runner_seconds": control_seconds,
        "human_review_outputs": review_outputs,
        "output_review_allowance_seconds": output_review_seconds,
        "independent_question_conclusion_review_allowance_seconds": independent_review_seconds,
        "human_review_allowance_seconds": review_seconds,
        "run_clock_reservation_seconds": run_seconds,
        "complete_phase_reservation_seconds": complete_seconds,
        "eight_hour_freshness_refusal": sampling_freshness_refusal(
            remaining_attempts=confirmation,
            attempt_cost=cost,
            remaining_seconds=28800,
            initial_pause_seconds=delay,
            inter_attempt_delay_seconds=delay,
        ),
        "contract_ceiling_freshness_refusal": sampling_freshness_refusal(
            remaining_attempts=confirmation,
            attempt_cost=cost,
            remaining_seconds=MAX_SAMPLING_FRESHNESS_SECONDS,
            initial_pause_seconds=delay,
            inter_attempt_delay_seconds=delay,
        ),
        "prior_candidate_acquisition_cost": None,
        "monetary_cost": None,
        "human_review_and_local_overhead_measured": False,
    }


def report() -> dict:
    numerical = run_numerical_checks()
    assert phase_cost(Plan(1, 1, 1, 1))["human_review_outputs"] == 16
    pareto = []
    allocation_count = 0
    # Keep design-time groups together; allocation is never chosen from observations.
    for policy in ("conjunction", "simultaneous"):
        for k in (1, 2, 4, 8):
            for name, (po, pc, pn) in SCENARIOS.items():
                rows = []
                for no, nc, nn in ALLOCATIONS:
                    plan = Plan(k, no, nc, nn, alpha=ALPHA, policy=policy)
                    powers = family_power(plan, original=po, candidate=pc, neighbors=(pn,) * k)
                    rows.append(
                        {
                            **asdict(plan),
                            "scenario": name,
                            "candidate_gate_power": powers["candidate_gate_power"],
                            "one_neighbor_gate_power": powers["neighbor_gate_powers"][0],
                            "conditional_family_power": powers["conditional_family_power"],
                            "confirmation_attempts": plan.confirmation_attempts,
                        }
                    )
                allocation_count += len(rows)
                rows.sort(
                    key=lambda r: (r["confirmation_attempts"], -r["conditional_family_power"]),
                )
                best = -1.0
                for row in rows:
                    if row["conditional_family_power"] > best:
                        pareto.append(row)
                        best = row["conditional_family_power"]
    proposal = Plan(2, 20, 120, 20, alpha=ALPHA)
    stable = family_power(proposal, original=0.99, candidate=0.99, neighbors=(0.2, 0.2))
    assert stable["conditional_family_power"] > 0.9
    costs = [
        phase_cost(Plan(k, 20, 120, 20, alpha=ALPHA), request_cap=cap, delay=delay)
        for k in (1, 2, 4, 8)
        for cap in (1, 3)
        for delay in (0, 1)
    ]
    assert all(
        r["provider_attempt_ceiling"] == r["calibration_attempts"] + r["confirmation_attempts"]
        for r in costs
    )
    return {
        "schema_version": 1,
        "scope": "provider-free design; no production implementation or native qualification",
        "primary_policy": "conjunction",
        "alpha_per_prospective_harness_family": ALPHA,
        "margin_for_declared_scenarios": 0.1,
        "examples": run_examples(),
        "numerical_checks": numerical,
        "allocation_grid": ALLOCATIONS,
        "scenario_rates_original_candidate_neighbor": SCENARIOS,
        "allocations_evaluated": allocation_count,
        "power_frontier": pareto,
        "complete_postselection_phase_costs": costs,
        "proposed_small_ordinary_family": {
            "allocation": asdict(proposal),
            "strong_pattern_power": stable,
            "codex_cap_three": phase_cost(proposal, request_cap=3),
            "copilot_cap_one": phase_cost(proposal, request_cap=1),
        },
        "runner_duration_sensitivity": [
            {
                "seconds_per_attempt": seconds,
                "confirmation_runner_seconds": proposal.confirmation_attempts * seconds,
            }
            for seconds in (2.5, 10, 30, 123)
        ],
        "strict_completion_sensitivity": [
            {
                "independent_constant_validity": q,
                "probability_all_confirmation_attempts_valid": q**proposal.confirmation_attempts,
            }
            for q in (0.99, 0.995, 0.999, 0.9995)
        ],
        "limits": [
            "power conditions on complete independent stationary eligible samples after frozen selection",
            "IUT error control does not require independence between component tests",
            "simultaneous policy is prespecified sensitivity only; no post-outcome policy choice",
            "timeout reservations and duration sensitivities are not measured expected completion times",
            "historical short Codex spike does not predict ordinary Codex or Copilot latency",
            "previous candidate acquisition and unmeasured preparation/local/review effort remain explicit",
            "freshness bounds elapsed collection; it does not prove stationarity",
            "no provider requests, native probes, execution approval or public qualification",
        ],
    }


def rounded(value):
    if isinstance(value, float):
        return float(format(value, ".12g"))
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [rounded(v) for v in value]
    return value


def reference_matches(actual, expected) -> bool:
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            reference_matches(v, expected[k]) for k, v in actual.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            reference_matches(a, b) for a, b in zip(actual, expected, strict=True)
        )
    if type(actual) is float and type(expected) is float:
        return isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-12)
    return type(actual) is type(expected) and actual == expected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--verify", action="store_true", help="recompute and check the frozen reference"
    )
    group.add_argument(
        "--output", type=Path, help="write a new report without overwriting existing output"
    )
    args = parser.parse_args()
    result = rounded(report())
    if args.verify:
        expected = loads_json(REFERENCE.read_text(encoding="utf-8"), label="minimality reference")
        if not reference_matches(result, expected):
            raise SystemExit("Minimality reference differs from recomputed results.")
        print("Minimality design checks verified.")  # noqa: T201
    elif args.output:
        with args.output.open("x", encoding="utf-8") as destination:
            json.dump(result, destination, indent=2, allow_nan=False)
            destination.write("\n")
    else:
        print(json.dumps(result, indent=2, allow_nan=False))  # noqa: T201


if __name__ == "__main__":
    main()
