"""Independent numerical checks of the complete minimality conjunction."""

from __future__ import annotations

import itertools
import math
from typing import Any

import pytest

from ithrl.ablation.inference import (
    confirm_minimality,
    minimality_attainable,
    validate_minimality_parameters,
)
from ithrl.statistics import BinomialSample

pytest.importorskip("scipy")


def _tail_bound(matches: int, valid: int, gamma: float, *, lower: bool) -> float:
    """Invert finite binomial sums independently of the beta-inverse owner."""

    if lower and matches == 0:
        return 0.0
    if not lower and matches == valid:
        return 1.0
    left, right = 0.0, 1.0
    for _ in range(52):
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


@pytest.mark.parametrize("alpha", [0.05, 0.2])
@pytest.mark.parametrize("required", [((2, 3), (4, 2)), ((3, 2), (2, 4))])
def test_asymmetric_small_count_families_match_independent_binomial_inversion(
    alpha: float, required: tuple[tuple[int, int], ...]
) -> None:
    # Unequal original/tested counts detect reversing the production arm order.
    targets = tuple(count for pair in required for count in pair)
    sides = (False, True, True, False)
    endpoints = tuple(
        tuple(_tail_bound(x, n, alpha / 2, lower=lower) for x in range(n + 1))
        for n, lower in zip(targets, sides, strict=True)
    )
    for counts in itertools.product(*(range(n + 1) for n in targets)):
        samples = tuple(BinomialSample(x, n) for x, n in zip(counts, targets, strict=True))
        result = confirm_minimality(
            ((samples[0], samples[1]), (samples[2], samples[3])),
            required=required,
            alpha=alpha,
            margin=0.1,
        )
        expected_endpoints = tuple(table[x] for table, x in zip(endpoints, counts, strict=True))
        expected_bounds = (
            expected_endpoints[1] - expected_endpoints[0],
            expected_endpoints[3] - expected_endpoints[2],
        )
        expected_gates = (expected_bounds[0] >= -0.1, expected_bounds[1] < -0.1)
        assert result.marginal_bounds == pytest.approx(expected_bounds, abs=1e-13)
        assert result.differences == pytest.approx(
            (
                counts[1] / targets[1] - counts[0] / targets[0],
                counts[3] / targets[3] - counts[2] / targets[2],
            )
        )
        assert result.numerical_gates == expected_gates
        assert result.confirmed is all(expected_gates)


def test_exact_binary_boundary_preserves_weak_candidate_and_strict_neighbor_gates() -> None:
    # gamma=(3/4)^3 is exact binary. All-match lower=.75 and zero-match
    # upper=.25 at n=3, giving independent exact bounds -.25 and -.5.
    alpha = 2 * (3 / 4) ** 3
    full, empty = BinomialSample(3, 3), BinomialSample(0, 3)
    pairs = ((full, full), (full, empty))
    for margin, expected in (
        (math.nextafter(0.25, 0), False),
        (0.25, True),
        (math.nextafter(0.25, 1), True),
    ):
        result = confirm_minimality(pairs, required=((3, 3),) * 2, alpha=alpha, margin=margin)
        assert result.marginal_bounds == (-0.25, -0.5)
        assert result.numerical_gates is not None
        assert result.numerical_gates[0] is expected
        assert result.confirmed is expected
    for margin, expected in (
        (math.nextafter(0.5, 0), True),
        (0.5, False),
        (math.nextafter(0.5, 1), False),
    ):
        result = confirm_minimality(pairs, required=((3, 3),) * 2, alpha=alpha, margin=margin)
        assert result.numerical_gates is not None
        assert result.numerical_gates[1] is expected
        assert result.confirmed is expected


def test_every_neighbor_is_required_for_one_conjunction() -> None:
    full, empty = BinomialSample(120, 120), BinomialSample(0, 120)
    required = ((120, 120),) * 9
    preservation, losing = (full, full), (full, empty)
    complete = confirm_minimality(
        (preservation,) + (losing,) * 8, required=required, alpha=0.05, margin=0.1
    )
    assert complete.confirmed is True
    preserving_neighbor = confirm_minimality(
        (preservation,) + (losing,) * 7 + (preservation,),
        required=required,
        alpha=0.05,
        margin=0.1,
    )
    assert preserving_neighbor.confirmed is False
    assert preserving_neighbor.numerical_gates == (True,) * 8 + (False,)


@pytest.mark.parametrize("incomplete_arm", range(4))
def test_partial_family_suppresses_every_inferential_diagnostic(incomplete_arm: int) -> None:
    samples = [
        BinomialSample(20, 20),
        BinomialSample(20, 20),
        BinomialSample(20, 20),
        BinomialSample(0, 20),
    ]
    samples[incomplete_arm] = BinomialSample(0, 0)
    result = confirm_minimality(
        ((samples[0], samples[1]), (samples[2], samples[3])),
        required=((20, 20),) * 2,
        alpha=0.05,
        margin=0.2,
    )
    assert result.confirmed is None
    assert result.differences is None
    assert result.marginal_bounds is None
    assert result.numerical_gates is None


def test_excess_samples_refuse_even_when_another_required_arm_is_incomplete() -> None:
    with pytest.raises(ValueError, match="frozen targets"):
        confirm_minimality(
            (
                (BinomialSample(20, 21), BinomialSample(0, 0)),
                (BinomialSample(20, 20), BinomialSample(0, 20)),
            ),
            required=((20, 20),) * 2,
            alpha=0.05,
            margin=0.1,
        )


@pytest.mark.parametrize(
    "required", [((1, 1), (1, 1)), ((2, 7), (7, 2)), ((7, 13), (11, 5)), ((20, 120), (20, 20))]
)
@pytest.mark.parametrize(("alpha", "margin"), [(0.05, 0.1), (0.2, 0.4)])
def test_attainability_matches_independent_analytic_extrema(
    required: tuple[tuple[int, int], ...], alpha: float, margin: float
) -> None:
    gamma = alpha / 2
    maximum_preservation = gamma ** (1 / required[0][1]) + gamma ** (1 / required[0][0]) - 1
    minimum_loss = 1 - gamma ** (1 / required[1][1]) - gamma ** (1 / required[1][0])
    assert minimality_attainable(required=required, alpha=alpha, margin=margin) is (
        maximum_preservation >= -margin and minimum_loss < -margin
    )


def test_attainability_does_not_require_both_preservation_arms_to_match_every_time() -> None:
    # At n=20, both all-match arms cannot pass preservation at margin=.1,
    # but a higher candidate rate can. Attainability must use the true extrema.
    full, empty = BinomialSample(20, 20), BinomialSample(0, 20)
    result = confirm_minimality(
        ((full, full), (full, empty)), required=((20, 20),) * 2, alpha=0.05, margin=0.1
    )
    assert result.numerical_gates == (False, True)
    assert minimality_attainable(required=((20, 20),) * 2, alpha=0.05, margin=0.1)


def test_attainability_keeps_the_strict_neighbor_boundary() -> None:
    alpha = 2 * (3 / 4) ** 3
    for margin, expected in (
        (math.nextafter(0.5, 0), True),
        (0.5, False),
        (math.nextafter(0.5, 1), False),
    ):
        assert minimality_attainable(required=((3, 3),) * 2, alpha=alpha, margin=margin) is expected


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("alpha", True),
        ("alpha", 0),
        ("alpha", 1),
        ("alpha", math.nan),
        ("alpha", math.inf),
        ("alpha", 1e-300),
        ("alpha", 10**400),
        ("margin", False),
        ("margin", -0.1),
        ("margin", 1),
        ("margin", math.nan),
        ("margin", math.inf),
        ("margin", "0.1"),
    ],
)
def test_invalid_or_unrepresentable_parameters_are_refused(parameter: str, value: Any) -> None:
    with pytest.raises(ValueError, match=r"finite|representable|within"):
        validate_minimality_parameters(**({"alpha": 0.05, "margin": 0.1} | {parameter: value}))


@pytest.mark.parametrize(
    "required",
    [
        (),
        ((20, 20),),
        ((20, 20),) * 10,
        [(20, 20), (20, 20)],
        ((0, 20), (20, 20)),
        ((20, True), (20, 20)),
        ((20, 1.5), (20, 20)),
        ((20, 20, 20), (20, 20)),
    ],
)
def test_invalid_or_incomplete_target_domains_are_refused(required: Any) -> None:
    with pytest.raises(ValueError, match=r"preservation|positive fixed targets"):
        minimality_attainable(required=required, alpha=0.05, margin=0.1)


@pytest.mark.parametrize(
    "pairs",
    [
        (),
        ((BinomialSample(0, 0), BinomialSample(0, 0)),),
        ((1, 2), (1, 2)),
        (
            [BinomialSample(0, 0), BinomialSample(0, 0)],
            (BinomialSample(0, 0), BinomialSample(0, 0)),
        ),
    ],
)
def test_missing_or_malformed_sample_membership_is_refused(pairs: Any) -> None:
    with pytest.raises(
        ValueError, match=r"complete declared family|original/tested pairs|frozen targets"
    ):
        confirm_minimality(pairs, required=((20, 20),) * 2, alpha=0.05, margin=0.1)
