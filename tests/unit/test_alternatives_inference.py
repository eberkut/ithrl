"""Independent numerical checks for the fixed alternative-family allocation."""

from __future__ import annotations

import math
from typing import Any

import pytest

from ithrl.alternatives.inference import confirm_preservation, validate_preservation_parameters
from ithrl.statistics import BinomialSample, confirm_exact_change, exact_binomial_bound

pytest.importorskip("scipy")


def _tail_bound(matches: int, valid: int, gamma: float, *, lower: bool) -> float:
    if lower and matches == 0:
        return 0.0
    if not lower and matches == valid:
        return 1.0
    left, right = 0.0, 1.0
    for _ in range(48):
        probability = (left + right) / 2
        counts = range(matches, valid + 1) if lower else range(matches + 1)
        tail = math.fsum(
            math.comb(valid, k) * probability**k * (1 - probability) ** (valid - k) for k in counts
        )
        if (tail < gamma) == lower:
            left = probability
        else:
            right = probability
    return (left + right) / 2


@pytest.mark.parametrize("valid", [1, 2, 5, 10, 37])
@pytest.mark.parametrize("gamma", [0.0125, 0.00625])
def test_exact_endpoints_match_independent_finite_binomial_tail_inversion(
    valid: int, gamma: float
) -> None:
    for matches in range(valid + 1):
        sample = BinomialSample(matches, valid)
        for side in ("lower", "upper"):
            bound = exact_binomial_bound(sample, tail_error=gamma, side=side)
            expected = _tail_bound(matches, valid, gamma, lower=side == "lower")
            assert bound == pytest.approx(expected, abs=2e-12)


@pytest.mark.parametrize(
    "sample", [BinomialSample(1, 19), BinomialSample(3, 19), BinomialSample(40, 100)]
)
@pytest.mark.parametrize("gamma", [6e-17, 1e-16, 2e-16, 1e-12, 0.0125])
def test_upper_endpoint_preserves_the_declared_survival_probability_at_tiny_tails(
    sample: BinomialSample, gamma: float
) -> None:
    from scipy.special import betaincc

    upper = exact_binomial_bound(sample, tail_error=gamma, side="upper")
    # ty currently rejects scipy-stubs' scalar ufunc overloads.
    assert betaincc(sample.matches + 1, sample.valid - sample.matches, upper) == pytest.approx(  # ty: ignore[no-matching-overload]
        gamma, rel=2e-12, abs=0
    )


def test_tiny_tail_rounding_cannot_turn_an_unresolved_preservation_bound_into_confirmation() -> (
    None
):
    from scipy.special import betaincc

    alpha = 2.4e-16
    gamma = validate_preservation_parameters(alpha=alpha, margin=0.1)
    result = confirm_preservation(
        BinomialSample(160, 160),
        BinomialSample(1, 19),
        required_candidate=160,
        required_original=19,
        alpha=alpha,
        margin=0.1,
    )
    assert result.candidate_lower_bound == pytest.approx(gamma ** (1 / 160))
    assert result.original_upper_bound is not None
    # ty currently rejects scipy-stubs' scalar ufunc overloads.
    assert betaincc(2, 18, result.original_upper_bound) == pytest.approx(gamma, rel=2e-12, abs=0)  # ty: ignore[no-matching-overload]
    assert result.lower_bound == pytest.approx(-0.10097060, abs=1e-8)
    assert result.confirmed is False


@pytest.mark.parametrize("valid", [1, 3, 7])
@pytest.mark.parametrize("margin", [0.0, 0.2, 0.5, 0.8])
def test_complete_preservation_decisions_match_independent_small_count_grid(
    valid: int, margin: float
) -> None:
    gamma = 0.05 / 4
    lower = [_tail_bound(x, valid, gamma, lower=True) for x in range(valid + 1)]
    upper = [_tail_bound(x, valid, gamma, lower=False) for x in range(valid + 1)]
    for candidate in range(valid + 1):
        for original in range(valid + 1):
            result = confirm_preservation(
                BinomialSample(candidate, valid),
                BinomialSample(original, valid),
                required_candidate=valid,
                required_original=valid,
                alpha=0.05,
                margin=margin,
            )
            assert result.confirmed == (lower[candidate] - upper[original] >= -margin)
            assert result.lower_bound == pytest.approx(lower[candidate] - upper[original])


def test_preservation_boundary_is_inclusive_and_uses_the_fixed_two_member_allocation() -> None:
    sample = BinomialSample(20, 20)
    initial = confirm_preservation(
        sample, sample, margin=0.1, required_candidate=20, required_original=20, alpha=0.05
    )
    assert initial.lower_bound is not None
    margin = -initial.lower_bound
    at_boundary = confirm_preservation(
        sample, sample, margin=margin, required_candidate=20, required_original=20, alpha=0.05
    )
    below = confirm_preservation(
        sample,
        sample,
        margin=math.nextafter(margin, -math.inf),
        required_candidate=20,
        required_original=20,
        alpha=0.05,
    )
    assert at_boundary.confirmed is True
    assert below.confirmed is False
    assert initial.candidate_lower_bound == pytest.approx(0.0125 ** (1 / 20))
    assert initial.original_upper_bound == 1.0
    assert initial.difference == 0


@pytest.mark.parametrize(
    ("candidate", "original"),
    [(BinomialSample(0, 0), BinomialSample(1, 1)), (BinomialSample(1, 1), BinomialSample(0, 0))],
)
def test_partial_members_carry_no_preservation_verdict_or_bound(
    candidate: BinomialSample, original: BinomialSample
) -> None:
    result = confirm_preservation(
        candidate,
        original,
        required_candidate=1,
        required_original=1,
        alpha=0.05,
        margin=0.1,
    )
    assert result.confirmed is None
    assert result.lower_bound is None
    assert result.difference is None


@pytest.mark.parametrize(
    "changes",
    [
        {"alpha": True},
        {"alpha": 0},
        {"alpha": 1},
        {"alpha": 1e-30},
        {"alpha": float("nan")},
        {"alpha": 10**1000},
        {"margin": True},
        {"margin": -0.1},
        {"margin": 1},
        {"margin": float("inf")},
        {"k_max": True},
        {"k_max": 1},
        {"k_max": 3},
        {"required_candidate": 0},
        {"required_original": True},
        {"required_original": 1.0},
    ],
)
def test_preservation_rejects_invalid_frozen_parameters_even_for_partial_samples(
    changes: dict[str, Any],
) -> None:
    arguments: dict[str, Any] = {
        "required_candidate": 1,
        "required_original": 1,
        "alpha": 0.05,
        "margin": 0.1,
        **changes,
    }
    message = (
        "fixed valid-sample targets"
        if any(key.startswith("required_") for key in changes)
        else "maximum family size 2"
        if "k_max" in changes
        else "alpha"
        if "alpha" in changes
        else "margin"
    )
    with pytest.raises(ValueError, match=message):
        confirm_preservation(BinomialSample(0, 0), BinomialSample(0, 0), **arguments)


def test_preservation_refuses_over_target_counts_and_rare_original_is_not_absolute_reliability() -> (
    None
):
    with pytest.raises(ValueError, match="exceed their frozen target"):
        confirm_preservation(
            BinomialSample(2, 2),
            BinomialSample(1, 1),
            required_candidate=1,
            required_original=1,
            alpha=0.05,
            margin=0.1,
        )
    result = confirm_preservation(
        BinomialSample(0, 100),
        BinomialSample(0, 100),
        required_candidate=100,
        required_original=100,
        alpha=0.05,
        margin=0.1,
    )
    assert result.confirmed is True
    assert result.difference == 0


def test_extracting_exact_endpoint_owner_preserves_the_legacy_directed_verdict() -> None:
    positive, negative = BinomialSample(10, 10), BinomialSample(0, 20)
    result = confirm_exact_change(
        positive,
        negative,
        required_positive=10,
        required_negative=20,
        alpha=0.05,
        minimum_effect=0.1,
    )
    assert result.positive_lower_bound == exact_binomial_bound(
        positive, tail_error=0.025, side="lower"
    )
    assert result.negative_upper_bound == exact_binomial_bound(
        negative, tail_error=0.025, side="upper"
    )
    assert result.lower_bound is not None
    assert (
        confirm_exact_change(
            positive,
            negative,
            required_positive=10,
            required_negative=20,
            alpha=0.05,
            minimum_effect=result.lower_bound,
        ).confirmed
        is False
    )


def test_fixed_family_allocation_is_not_recycled() -> None:
    assert validate_preservation_parameters(alpha=0.05, margin=0.1) == 0.0125


@pytest.mark.parametrize("tail_error", [True, 0, 1, 1e-30, float("nan")])
def test_shared_endpoint_rejects_invalid_tail_probabilities(tail_error: Any) -> None:
    with pytest.raises(ValueError, match="tail error"):
        exact_binomial_bound(BinomialSample(1, 1), tail_error=tail_error, side="lower")


def test_shared_endpoint_requires_a_sample_and_valid_direction() -> None:
    with pytest.raises(ValueError, match="positive valid sample"):
        exact_binomial_bound(BinomialSample(0, 0), tail_error=0.05, side="lower")
    invalid_side: Any = "invalid"
    with pytest.raises(ValueError, match="side must be"):
        exact_binomial_bound(BinomialSample(1, 1), tail_error=0.05, side=invalid_side)
