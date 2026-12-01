"""Independent numerical checks of the declared four-cell interaction contrast."""

from __future__ import annotations

import itertools
import math
from typing import Any

import pytest

from ithrl.interactions.inference import (
    InteractionDirection,
    confirm_interaction,
    interaction_attainable_bound,
    validate_interaction_parameters,
)
from ithrl.statistics import BinomialSample, confirm_exact_change

pytest.importorskip("scipy")


def _tail_bound(matches: int, valid: int, gamma: float, *, lower: bool) -> float:
    """Invert finite binomial sums independently of the beta-inverse implementation."""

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


@pytest.mark.parametrize("direction", ["positive", "negative"])
@pytest.mark.parametrize("required", [(1, 2, 3, 5), (7, 7, 7, 7), (20, 31, 41, 52)])
def test_best_case_bound_matches_analytic_endpoints(
    direction: InteractionDirection, required: tuple[int, ...]
) -> None:
    gamma = 0.05 / 4
    expected = math.fsum(gamma ** (1 / n) for n in required) - 2
    bound = interaction_attainable_bound(
        required=required, alpha=0.05, threshold=0.1, direction=direction
    )
    assert bound == pytest.approx(expected, abs=1e-14)


def test_attainability_distinguishes_impossible_counts_without_claiming_power() -> None:
    impossible = interaction_attainable_bound(
        required=(1,) * 4, alpha=0.05, threshold=0.1, direction="positive"
    )
    attainable = interaction_attainable_bound(
        required=(7,) * 4, alpha=0.05, threshold=0.1, direction="positive"
    )
    assert impossible < 0.1
    assert attainable > 0.1


@pytest.mark.parametrize("direction", ["positive", "negative"])
@pytest.mark.parametrize("required", [(2, 3, 4, 2), (3, 3, 3, 3)])
def test_all_small_count_patterns_match_independent_tail_inversion(
    direction: InteractionDirection, required: tuple[int, ...]
) -> None:
    positive = (0, 3) if direction == "positive" else (1, 2)
    bounds = [
        [_tail_bound(x, n, 0.0125, lower=i in positive) for x in range(n + 1)]
        for i, n in enumerate(required)
    ]
    for counts in itertools.product(*(range(n + 1) for n in required)):
        samples = tuple(BinomialSample(x, n) for x, n in zip(counts, required, strict=True))
        result = confirm_interaction(
            samples, required=required, alpha=0.05, threshold=0.1, direction=direction
        )
        expected_endpoints = tuple(bounds[i][x] for i, x in enumerate(counts))
        expected = math.fsum(
            endpoint if i in positive else -endpoint
            for i, endpoint in enumerate(expected_endpoints)
        )
        assert result.cell_bounds == pytest.approx(expected_endpoints, abs=1e-13)
        assert result.lower_bound == pytest.approx(expected, abs=4e-13)
        assert result.confirmed == (expected > 0.1)
        assert result.estimate == pytest.approx(
            math.fsum(
                sample.matches / sample.valid * (1 if i in (0, 3) else -1)
                for i, sample in enumerate(samples)
            )
        )


@pytest.mark.parametrize(
    ("matches", "direction", "confirmed", "estimate"),
    [
        ((95, 5, 5, 5), "positive", True, 0.9),
        ((95, 95, 95, 5), "negative", True, -0.9),
        ((95, 5, 5, 5), "negative", False, 0.9),
        ((95, 95, 95, 5), "positive", False, -0.9),
        ((90, 50, 50, 10), "positive", False, 0),
        ((90, 50, 50, 10), "negative", False, 0),
        ((50, 50, 50, 50), "positive", False, 0),
        ((0, 0, 0, 0), "negative", False, 0),
        ((100, 100, 100, 100), "positive", False, 0),
    ],
)
def test_joint_redundant_additive_and_null_examples(
    matches: tuple[int, ...], direction: InteractionDirection, confirmed: bool, estimate: float
) -> None:
    result = confirm_interaction(
        tuple(BinomialSample(x, 100) for x in matches),
        required=(100,) * 4,
        alpha=0.05,
        threshold=0.1,
        direction=direction,
    )
    assert result.confirmed is confirmed
    assert result.estimate == pytest.approx(estimate)


def test_bundle_confirmation_and_unconfirmed_singletons_do_not_establish_interaction() -> None:
    counts = (18, 10, 10, 2)
    pairwise = [
        confirm_exact_change(
            BinomialSample(x, 20),
            BinomialSample(2, 20),
            required_positive=20,
            required_negative=20,
            alpha=0.05,
            minimum_effect=0.1,
        ).confirmed
        for x in counts[:3]
    ]
    interaction = confirm_interaction(
        tuple(BinomialSample(x, 20) for x in counts),
        required=(20,) * 4,
        alpha=0.05,
        threshold=0.1,
        direction="positive",
    )
    assert pairwise == [True, False, False]
    assert interaction.estimate == pytest.approx(0)
    assert interaction.confirmed is False


@pytest.mark.parametrize("direction", ["positive", "negative"])
def test_claim_at_the_exact_threshold_is_unresolved(direction: InteractionDirection) -> None:
    positive = (0, 3) if direction == "positive" else (1, 2)
    samples = tuple(BinomialSample(20 if i in positive else 0, 20) for i in range(4))
    best = interaction_attainable_bound(
        required=(20,) * 4, alpha=0.05, threshold=0.1, direction=direction
    )
    arguments = {"required": (20,) * 4, "alpha": 0.05, "direction": direction}
    equal = confirm_interaction(samples, threshold=best, **arguments)
    below = confirm_interaction(samples, threshold=math.nextafter(best, -math.inf), **arguments)
    assert equal.lower_bound == best
    assert equal.confirmed is False
    assert below.confirmed is True


@pytest.mark.parametrize("direction", ["positive", "negative"])
def test_choosing_the_sign_requires_a_separate_error_allocation(
    direction: InteractionDirection,
) -> None:
    positive = (0, 3) if direction == "positive" else (1, 2)
    samples = tuple(BinomialSample(7 if i in positive else 0, 7) for i in range(4))
    arguments = {"required": (7,) * 4, "threshold": 0.1, "direction": direction}
    assert confirm_interaction(samples, alpha=0.05, **arguments).confirmed is True
    assert confirm_interaction(samples, alpha=0.025, **arguments).confirmed is False


@pytest.mark.parametrize("direction", ["positive", "negative"])
@pytest.mark.parametrize("missing_cell", range(4))
def test_any_incomplete_cell_supplies_no_estimate_bound_or_verdict(
    direction: InteractionDirection, missing_cell: int
) -> None:
    samples = tuple(BinomialSample(0, 0 if i == missing_cell else 20) for i in range(4))
    result = confirm_interaction(
        samples, required=(20,) * 4, alpha=0.05, threshold=0.1, direction=direction
    )
    assert result.confirmed is None
    assert result.estimate is None
    assert result.lower_bound is None
    assert result.cell_bounds is None


@pytest.mark.parametrize("extra_cell", range(4))
def test_an_overfull_cell_is_rejected_even_when_another_is_incomplete(extra_cell: int) -> None:
    samples = tuple(BinomialSample(0, 21 if i == extra_cell else 0) for i in range(4))
    with pytest.raises(ValueError, match="exceed their frozen target"):
        confirm_interaction(
            samples, required=(20,) * 4, alpha=0.05, threshold=0.1, direction="positive"
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"alpha": True},
        {"alpha": "0.05"},
        {"alpha": math.nan},
        {"alpha": math.inf},
        {"alpha": 10**1000},
        {"alpha": 0},
        {"alpha": 1},
        {"alpha": 1e-30},
        {"alpha": 5e-324},
        {"threshold": False},
        {"threshold": "0.1"},
        {"threshold": math.nan},
        {"threshold": -0.1},
        {"threshold": 2},
        {"direction": "either"},
        {"direction": None},
    ],
)
def test_invalid_frozen_parameters_are_rejected(changes: dict[str, Any]) -> None:
    arguments: dict[str, Any] = {"alpha": 0.05, "threshold": 0.1, "direction": "positive"}
    arguments.update(changes)
    with pytest.raises(ValueError, match=r"alpha|threshold|direction"):
        validate_interaction_parameters(**arguments)


@pytest.mark.parametrize(
    "required", [(1, 1, 1), (1,) * 5, (0, 1, 1, 1), (True, 1, 1, 1), (1.0,) * 4]
)
def test_invalid_fixed_targets_are_rejected(required: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError, match="interaction requires"):
        interaction_attainable_bound(
            required=required, alpha=0.05, threshold=0.1, direction="positive"
        )


@pytest.mark.parametrize("samples", [(BinomialSample(1, 1),) * 3, (None,) * 4])
def test_invalid_cell_shapes_are_rejected(samples: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError, match=r"interaction requires|interaction samples"):
        confirm_interaction(
            samples, required=(1,) * 4, alpha=0.05, threshold=0.1, direction="positive"
        )


def test_tiny_representable_tails_remain_finite_and_conservative() -> None:
    alpha = 2.4e-16
    result = confirm_interaction(
        (
            BinomialSample(160, 160),
            BinomialSample(1, 19),
            BinomialSample(3, 19),
            BinomialSample(0, 19),
        ),
        required=(160, 19, 19, 19),
        alpha=alpha,
        threshold=0.1,
        direction="positive",
    )
    assert result.cell_bounds is not None
    assert result.cell_bounds[0] == pytest.approx((alpha / 4) ** (1 / 160))
    assert result.cell_bounds[1] == pytest.approx(_tail_bound(1, 19, alpha / 4, lower=False))
    assert result.cell_bounds[2] == pytest.approx(_tail_bound(3, 19, alpha / 4, lower=False))
    assert result.confirmed is False


@pytest.mark.parametrize("direction", ["positive", "negative"])
def test_small_grid_false_directional_claim_probability_respects_family_alpha(
    direction: InteractionDirection,
) -> None:
    valid, alpha, threshold = 7, 0.05, 0.1
    positive = (0, 3) if direction == "positive" else (1, 2)
    patterns = tuple(itertools.product(range(valid + 1), repeat=4))
    confirmed = [
        counts
        for counts in patterns
        if confirm_interaction(
            tuple(BinomialSample(x, valid) for x in counts),
            required=(valid,) * 4,
            alpha=alpha,
            threshold=threshold,
            direction=direction,
        ).confirmed
    ]
    assert confirmed  # The grid includes attainable claims, so the error check is nonvacuous.
    for rates in itertools.product((0.1, 0.5, 0.9), repeat=4):
        signed_j = math.fsum(rate if i in positive else -rate for i, rate in enumerate(rates))
        if signed_j > threshold:
            continue
        probabilities = [
            [math.comb(valid, x) * p**x * (1 - p) ** (valid - x) for x in range(valid + 1)]
            for p in rates
        ]
        error = math.fsum(
            math.prod(probabilities[i][x] for i, x in enumerate(counts)) for counts in confirmed
        )
        assert error <= alpha + 1e-14
