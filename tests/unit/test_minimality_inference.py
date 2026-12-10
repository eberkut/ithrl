"""Statistical regressions for the checkout-only minimality design."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

from ithrl.statistics import BinomialSample, exact_binomial_bound

_spec = importlib.util.spec_from_file_location(
    "minimality_design_inference", Path(__file__).parents[2] / "research/minimality/inference.py"
)
assert _spec is not None
assert _spec.loader is not None
_inference = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _inference
_spec.loader.exec_module(_inference)
Plan = _inference.Plan
confirm = _inference.confirm
family_power = _inference.family_power


def _pairs() -> tuple[tuple[BinomialSample, BinomialSample], ...]:
    return (
        (BinomialSample(120, 120), BinomialSample(120, 120)),
        (BinomialSample(0, 120), BinomialSample(120, 120)),
    )


@pytest.mark.parametrize("target", [True, 1.0], ids=["bool", "float"])
@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
def test_endpoint_target_validation_is_independent_of_cache_history(
    target: object, warm: bool
) -> None:
    _inference.endpoints.cache_clear()
    if warm:
        _inference.endpoints(1, 0.0125)
    with pytest.raises(ValueError, match="endpoint target outside the bounded research grid"):
        _inference.endpoints(target, 0.0125)


def test_complete_conjunction_requires_positive_loss_evidence_for_every_neighbor() -> None:
    plan = Plan(2, 120, 120, 120)
    preserving, losing = _pairs()
    success = confirm(plan, (preserving, losing, losing))
    assert success["verdict"] == "minimality-confirmed"
    assert success["numerical_gates"] == (True, True, True)
    unresolved = confirm(plan, (preserving, losing, preserving))
    assert unresolved["verdict"] == "unresolved"
    assert unresolved["numerical_gates"] == (True, True, False)
    # A passing numerical gate is retained only as a marginal diagnostic.
    assert "confirmed_neighbors" not in unresolved


def test_partial_or_ineligible_family_releases_no_inferential_bounds() -> None:
    plan = Plan(1, 120, 120, 120)
    preserving, losing = _pairs()
    partial = (BinomialSample(0, 119), losing[1])
    for result in (confirm(plan, (preserving, partial)), confirm(plan, _pairs(), eligible=False)):
        assert result["verdict"] == "unresolved"
        assert result["marginal_bounds"] is None
        assert result["numerical_gates"] is None


def test_candidate_boundary_is_weak_and_neighbor_boundary_is_strict() -> None:
    gamma = 0.05 / 2
    all_matches, zero_matches = BinomialSample(120, 120), BinomialSample(0, 120)
    original_lower = exact_binomial_bound(all_matches, tail_error=gamma, side="lower")
    lower = original_lower - 1
    upper = exact_binomial_bound(zero_matches, tail_error=gamma, side="upper") - original_lower
    candidate_margin, neighbor_margin = -lower, -upper
    for margin, expected in (
        (math.nextafter(candidate_margin, 0), False),
        (candidate_margin, True),
        (math.nextafter(candidate_margin, 1), True),
    ):
        assert (
            confirm(Plan(1, 120, 120, 120, margin=margin), _pairs())["numerical_gates"][0]
            is expected
        )
    for margin, expected in (
        (math.nextafter(neighbor_margin, 0), True),
        (neighbor_margin, False),
        (math.nextafter(neighbor_margin, 1), False),
    ):
        assert (
            confirm(Plan(1, 120, 120, 120, margin=margin), _pairs())["numerical_gates"][1]
            is expected
        )


@pytest.mark.parametrize(
    "settings",
    [
        {"neighbors": 0},
        {"neighbors": True},
        {"original": 0},
        {"candidate": 1.5},
        {"alpha": 0},
        {"alpha": float("nan")},
        {"alpha": 1e-300},
        {"margin": True},
        {"margin": float("inf")},
        {"margin": -0.1},
        {"policy": "choose-after-outcomes"},
    ],
)
def test_invalid_prospective_plan_is_refused(settings: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"bounded integer|finite|range|unknown|representable"):
        Plan(**({"neighbors": 1, "original": 20, "candidate": 120, "neighbor": 20} | settings))


def test_missing_neighbors_and_excess_observations_are_refused() -> None:
    with pytest.raises(ValueError, match="complete declared neighborhood"):
        confirm(Plan(2, 120, 120, 120), _pairs())
    with pytest.raises(ValueError, match="exceed frozen targets"):
        confirm(Plan(1, 20, 20, 20), _pairs())


def test_iut_and_simultaneous_policies_have_distinct_predeclared_error_allocations() -> None:
    primary = Plan(8, 20, 120, 20, alpha=0.025)
    simultaneous = Plan(8, 20, 120, 20, alpha=0.025, policy="simultaneous")
    assert primary.tail_error == 0.025 / 2
    assert simultaneous.tail_error == 0.025 / 18
    rates = {"original": 0.99, "candidate": 0.99, "neighbors": (0.2,) * 8}
    assert family_power(primary, **rates)["conditional_family_power"] > 0.8
    assert family_power(simultaneous, **rates)["conditional_family_power"] < 0.1


def test_candidate_relative_degradation_does_not_establish_preservation_minimality() -> None:
    # Neighbor .85 is worse than candidate 1, but still preserves original .8.
    power = family_power(Plan(1, 80, 120, 80), original=0.8, candidate=1, neighbors=(0.85,))
    assert power["candidate_gate_power"] > 0.99
    assert power["conditional_family_power"] < 0.05
