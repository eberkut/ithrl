"""Provider-free fixed-sample calculations for the bounded explanation study.

These are proposed explanation verdicts, not the production positive-effect
verdict. Only the Clopper--Pearson endpoint owner is reused from production.
Power is conditional on independent stationary eligible observations, a candidate
already selected, and completion of every frozen target. It is neither search
success nor operational completion probability. All finite-count power sums use
floating-point weights; none is a Monte Carlo estimate.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from itertools import product
from math import ceil, comb, inf, isfinite, log, nextafter
from typing import Any, Literal, TypedDict, cast

import numpy as np

from ithrl.statistics import BinomialSample, confirm_exact_change

FAMILY_ALPHA = 0.05
K_MAX = 2
INTERACTION_THETA = 0.10
BALANCED_TARGETS = (20, 40, 60, 80, 120, 160)
ALTERNATIVE_TARGETS = (*BALANCED_TARGETS, 320)
ALLOCATION_GRID_TARGETS = (20, 40, 60, 80, 120, 160, 240, 320, 480)
Direction = Literal["positive", "negative"]
DIRECTIONS: tuple[Direction, ...] = ("positive", "negative")


class AlternativeRow(TypedDict):
    """One fixed allocation's conditional noninferiority power."""

    alpha: float
    margin: float
    n_candidate: int
    n_original: int
    candidate_rate: float
    original_rate: float
    true_difference: float
    one_alternative_power: float
    both_independent_alternatives_power: float
    family_valid_observations: int


class InteractionRow(TypedDict):
    """One prespecified direction and equal four-cell allocation."""

    scenario: str
    alpha: float
    n_per_cell: int
    rates_11_10_01_00: tuple[float, float, float, float]
    direction: Direction
    theta: float
    true_j: float
    power: float
    family_valid_observations: int


class TailSensitivityRow(AlternativeRow):
    """A supplementary prespecified endpoint allocation, outside the primary method."""

    policy: str
    gamma_candidate: float
    gamma_original: float | None


class EndpointCheck(TypedDict):
    """Independent endpoint error for one count and tail allocation."""

    n: int
    gamma: float
    maximum_absolute_error: float


class ConvolutionCheck(TypedDict):
    """Finite-grid comparison with an independently grouped brute sum."""

    n: int
    alpha: float
    rates_11_10_01_00: tuple[float, float, float, float]
    direction: Direction
    finite_enumeration_power: float
    absolute_error: float


@lru_cache(maxsize=64, typed=True)
def cp_endpoints(n: int, gamma: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Return immutable lower/upper endpoint arrays with one-sided error gamma.

    Calling the current endpoint owner with equal samples extracts both endpoints.
    Its ``confirmed`` field is deliberately ignored: explanation decisions have
    different inequalities and error allocation.
    """
    if type(n) is not int or n < 1:
        raise ValueError("n must be a positive integer")
    lower: list[float] = []
    upper: list[float] = []
    for matches in range(n + 1):
        result = confirm_exact_change(
            BinomialSample(matches, n),
            BinomialSample(matches, n),
            required_positive=n,
            required_negative=n,
            alpha=2 * gamma,
            minimum_effect=0,
        )
        if result.positive_lower_bound is None or result.negative_upper_bound is None:
            raise ValueError("complete samples did not produce endpoints")
        lower.append(result.positive_lower_bound)
        upper.append(result.negative_upper_bound)
    return tuple(lower), tuple(upper)


def _complete(
    matches: tuple[int, ...], observed: tuple[int, ...], targets: tuple[int, ...], *, arms: int
) -> bool:
    if not len(matches) == len(observed) == len(targets) == arms:
        raise ValueError(f"count vectors must contain exactly {arms} arms")
    for x, n, target in zip(matches, observed, targets, strict=True):
        if any(type(value) is not int for value in (x, n, target)):
            raise ValueError("counts must be integers")
        if target < 1 or not 0 <= x <= n <= target:
            raise ValueError("counts must respect their positive frozen targets")
    return observed == targets


def fixed_alternative_decision(
    matches: tuple[int, int],
    observed: tuple[int, int],
    targets: tuple[int, int],
    *,
    margin: float = 0.10,
    alpha: float = FAMILY_ALPHA,
    k_max: int = K_MAX,
) -> bool | None:
    """Candidate/original noninferiority; partial targets have no verdict.

    Both target counts are frozen before observations. Every alternative gets a
    fresh original and candidate sample; sharing a baseline is outside this design.
    """
    gamma = _alternative_gamma(alpha, k_max)
    _margin(margin)
    if not _complete(matches, observed, targets, arms=2):
        return None
    lower, _ = cp_endpoints(targets[0], gamma)
    _, upper = cp_endpoints(targets[1], gamma)
    return lower[matches[0]] - upper[matches[1]] >= -margin


def fixed_interaction_decision(
    matches: tuple[int, int, int, int],
    observed: tuple[int, int, int, int],
    targets: tuple[int, int, int, int],
    *,
    theta: float = INTERACTION_THETA,
    alpha: float = FAMILY_ALPHA,
    direction: Direction = "positive",
) -> bool | None:
    """Confirm a prespecified sign of J=p11-p10-p01+p00 strictly above theta.

    Vectors are ordered (11, 10, 01, 00). A negative claim reverses the sign
    before inference; choosing the direction after observing counts is prohibited.
    """
    gamma = _interaction_gamma(alpha, theta, direction)
    if not _complete(matches, observed, targets, arms=4):
        return None
    positive = (0, 3) if direction == "positive" else (1, 2)
    negative = (1, 2) if direction == "positive" else (0, 3)
    bound = sum(cp_endpoints(targets[i], gamma)[0][matches[i]] for i in positive)
    bound -= sum(cp_endpoints(targets[i], gamma)[1][matches[i]] for i in negative)
    return bound > theta


def _alternative_gamma(alpha: float, k_max: int) -> float:
    if type(k_max) is not int or k_max < 1:
        raise ValueError("k_max must be a positive frozen family size")
    _alpha(alpha)
    return alpha / (2 * k_max)


def _interaction_gamma(alpha: float, theta: float, direction: Direction) -> float:
    _alpha(alpha)
    if not isfinite(theta) or not 0 <= theta < 2:
        raise ValueError("theta must be finite within [0, 2)")
    if direction not in ("positive", "negative"):
        raise ValueError("direction must be positive or negative")
    return alpha / 4


def _alpha(alpha: float) -> None:
    if not isfinite(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must lie within (0, 1)")


def _margin(margin: float) -> None:
    if not isfinite(margin) or not 0 <= margin < 1:
        raise ValueError("margin must lie within [0, 1)")


def _weights(n: int, rate: float) -> np.ndarray:
    if not isfinite(rate) or not 0 <= rate <= 1:
        raise ValueError("rate must lie within [0, 1]")
    return np.array([comb(n, x) * rate**x * (1 - rate) ** (n - x) for x in range(n + 1)])


def alternatives_power(
    n_candidate: int,
    n_original: int,
    candidate_rate: float,
    original_rate: float,
    *,
    margin: float = 0.10,
    alpha: float = FAMILY_ALPHA,
    k_max: int = K_MAX,
) -> float:
    """Enumerate one alternative's NI power with its full family allocation.

    For two identical independent alternatives with fresh originals, the chance
    both pass is this result squared. That independence requires four fresh arms.
    """
    gamma = _alternative_gamma(alpha, k_max)
    _margin(margin)
    lower, _ = cp_endpoints(n_candidate, gamma)
    _, upper = cp_endpoints(n_original, gamma)
    accept = np.subtract.outer(lower, upper) >= -margin
    weights = np.multiply.outer(
        _weights(n_candidate, candidate_rate), _weights(n_original, original_rate)
    )
    return float(np.sum(weights[accept]))


def sensitivity_alternatives_power(
    n_candidate: int,
    n_original: int,
    candidate_rate: float,
    original_rate: float,
    *,
    gamma_candidate: float,
    gamma_original: float | None,
    margin: float = 0.10,
    alpha: float = FAMILY_ALPHA / 2,
    k_max: int = K_MAX,
) -> float:
    """Enumerate a rejected endpoint-allocation sensitivity without changing NI.

    Allocations are fixed before observations. ``gamma_original=None`` assigns
    zero original-tail error by using the deterministic upper bound 1; the
    original's frozen observations remain charged even though this bound ignores
    their outcomes. This helper does not select or alter the primary equal tails.
    """
    _alternative_gamma(alpha, k_max)
    _margin(margin)
    if type(n_original) is not int or n_original < 1:
        raise ValueError("n_original must be a positive integer")
    _alpha(gamma_candidate)
    if gamma_original is not None:
        _alpha(gamma_original)
    original_tail = 0.0 if gamma_original is None else gamma_original
    if gamma_candidate + original_tail > alpha / k_max:
        raise ValueError("endpoint tail errors exceed the frozen per-alternative allocation")
    lower, _ = cp_endpoints(n_candidate, gamma_candidate)
    upper = (
        (1.0,) * (n_original + 1)
        if gamma_original is None
        else cp_endpoints(n_original, gamma_original)[1]
    )
    accept = np.subtract.outer(lower, upper) >= -margin
    weights = np.multiply.outer(
        _weights(n_candidate, candidate_rate), _weights(n_original, original_rate)
    )
    return float(np.sum(weights[accept]))


@lru_cache(maxsize=16, typed=True)
def _pair_orders(n: int, gamma: float) -> tuple[np.ndarray, ...]:
    """Cache bounded immutable O(n squared) endpoint sums and sort orders."""
    lower, upper = cp_endpoints(n, gamma)
    lower_sums = np.add.outer(lower, lower).ravel()
    upper_sums = np.add.outer(upper, upper).ravel()
    lower_order = np.argsort(lower_sums)
    upper_order = np.argsort(upper_sums)
    arrays = (lower_sums[lower_order], upper_sums[upper_order], lower_order, upper_order)
    for array in arrays:
        array.flags.writeable = False
    return arrays


def interaction_power(
    n: int,
    rates: tuple[float, float, float, float],
    *,
    theta: float = INTERACTION_THETA,
    alpha: float = FAMILY_ALPHA,
    direction: Direction = "positive",
) -> float:
    """Weighted finite enumeration via sorted pair-sum convolution, O(n² log n).

    Counts and rates are ordered (11, 10, 01, 00). The two positive endpoint
    distributions are convolved and compared with the two negative distributions.
    No four-dimensional count grid is constructed.
    """
    gamma = _interaction_gamma(alpha, theta, direction)
    if len(rates) != 4:
        raise ValueError("interaction rates must have four cells")
    lower, upper, lower_order, upper_order = _pair_orders(n, gamma)
    weights = [_weights(n, rate) for rate in rates]
    positive = (0, 3) if direction == "positive" else (1, 2)
    negative = (1, 2) if direction == "positive" else (0, 3)
    positive_weights = np.multiply.outer(*(weights[i] for i in positive)).ravel()[lower_order]
    negative_weights = np.multiply.outer(*(weights[i] for i in negative)).ravel()[upper_order]
    cumulative = np.concatenate(([0.0], np.cumsum(negative_weights)))
    # Binary search the actual verdict arithmetic. Rewriting L-U>theta as
    # L>U+theta changes strict-boundary decisions under floating-point rounding.
    left = np.zeros(lower.size, dtype=np.intp)
    right = np.full(lower.size, upper.size, dtype=np.intp)
    while np.any(left < right):
        active = left < right
        middle = (left + right) // 2
        accepts = lower - upper[np.minimum(middle, upper.size - 1)] > theta
        left = np.where(active & accepts, middle + 1, left)
        right = np.where(active & ~accepts, middle, right)
    admitted = left
    return float(np.dot(positive_weights, cumulative[admitted]))


def independent_cp_check(n: int, gamma: float) -> float:
    """Compare every endpoint to independent finite-binomial-tail bisection.

    Integer binomial coefficients and finite sums independently invert P(X>=x)
    and P(X<=x). This uses neither beta quantiles nor a binomial CDF routine.
    """
    reference = np.asarray(cp_endpoints(n, gamma))
    x = np.arange(n + 1)
    coefficients = np.array([comb(n, int(k)) for k in x], dtype=float)
    lower_mask = x[None, :] >= x[:, None]
    upper_mask = x[None, :] <= x[:, None]
    answers = []
    for lower, mask in ((True, lower_mask), (False, upper_mask)):
        left, right = np.zeros(n + 1), np.ones(n + 1)
        for _ in range(44):
            midpoint = (left + right) / 2
            probabilities = (
                coefficients[None, :]
                * midpoint[:, None] ** x[None, :]
                * (1 - midpoint[:, None]) ** (n - x[None, :])
            )
            tail = np.sum(probabilities * mask, axis=1)
            increase = tail < gamma if lower else tail > gamma
            left = np.where(increase, midpoint, left)
            right = np.where(increase, right, midpoint)
        answer = (left + right) / 2
        answer[0 if lower else n] = 0.0 if lower else 1.0
        answers.append(answer)
    return float(np.max(np.abs(reference - np.asarray(answers))))


def _brute_interaction(
    n: int,
    rates: tuple[float, float, float, float],
    *,
    alpha: float,
    theta: float,
    direction: Direction,
) -> float:
    """Independent small-grid check of the convolution implementation."""
    lower, upper = cp_endpoints(n, alpha / 4)
    weights = [_weights(n, rate) for rate in rates]
    total = 0.0
    for x11, x10, x01, x00 in product(range(n + 1), repeat=4):
        bound = (
            (lower[x11] + lower[x00]) - (upper[x10] + upper[x01])
            if direction == "positive"
            else (lower[x10] + lower[x01]) - (upper[x11] + upper[x00])
        )
        if bound > theta:
            total += weights[0][x11] * weights[1][x10] * weights[2][x01] * weights[3][x00]
    return total


def _alternative_row(
    nc: int, no: int, pc: float, po: float, *, alpha: float, margin: float
) -> AlternativeRow:
    power = alternatives_power(nc, no, pc, po, alpha=alpha, margin=margin)
    return {
        "alpha": alpha,
        "margin": margin,
        "n_candidate": nc,
        "n_original": no,
        "candidate_rate": pc,
        "original_rate": po,
        "true_difference": pc - po,
        "one_alternative_power": power,
        "both_independent_alternatives_power": power**K_MAX,
        "family_valid_observations": K_MAX * (nc + no),
    }


def run_statistics() -> dict[str, Any]:
    """Return the deterministic study tables and independent verification results."""
    # Warm both caches before checking that equal-valued nonintegers still refuse.
    cp_endpoints(1, FAMILY_ALPHA / 4)
    interaction_power(1, (1.0, 0.0, 0.0, 1.0))
    for calculate in (
        lambda n: cp_endpoints(n, FAMILY_ALPHA / 4),
        lambda n: interaction_power(n, (1.0, 0.0, 0.0, 1.0)),
    ):
        for invalid in (True, 1.0):
            try:
                calculate(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("cached calculation accepted a noninteger sample size")
    alternatives: list[AlternativeRow] = []
    asymmetric: list[AlternativeRow] = []
    interactions: list[InteractionRow] = []
    for alpha in (FAMILY_ALPHA, FAMILY_ALPHA / 2):
        for margin in (0.10, 0.20):
            rate_pairs = ((0.99, 0.99), (0.95, 0.95), (0.90, 0.90))
            rate_pairs += ((0.95 - margin, 0.95), (0.95 - margin - 0.05, 0.95))
            for n, (pc, po) in product(ALTERNATIVE_TARGETS, rate_pairs):
                alternatives.append(_alternative_row(n, n, pc, po, alpha=alpha, margin=margin))
            for nc, (pc, po) in product((80, 120, 160), rate_pairs):
                asymmetric.append(_alternative_row(nc, 20, pc, po, alpha=alpha, margin=margin))
        scenarios = (
            ("and_95", (0.95, 0.05, 0.05, 0.05)),
            ("and_90", (0.90, 0.10, 0.10, 0.10)),
            ("and_80", (0.80, 0.20, 0.20, 0.20)),
            ("and_70", (0.70, 0.30, 0.30, 0.30)),
            ("null_additive", (0.90, 0.50, 0.50, 0.10)),
            ("null_flat", (0.50, 0.50, 0.50, 0.50)),
        )
        for n, (name, rates) in product(BALANCED_TARGETS, scenarios):
            for direction in DIRECTIONS:
                selected_rates = rates
                selected_name = name
                if direction == "negative":
                    p11, p10, p01, p00 = rates
                    selected_rates = (1 - p11, 1 - p10, 1 - p01, 1 - p00)
                    selected_name = f"{name}_negative_direction"
                    if name.startswith("and_"):
                        # Complementing AND produces NAND. Swapping the two
                        # positive-coefficient cells instead gives noisy OR;
                        # exchangeability preserves the negative-J power.
                        selected_rates = (rates[0], rates[0], rates[0], rates[1])
                        selected_name = name.replace("and_", "or_")
                power = interaction_power(n, selected_rates, alpha=alpha, direction=direction)
                interactions.append(
                    {
                        "scenario": selected_name,
                        "alpha": alpha,
                        "n_per_cell": n,
                        "rates_11_10_01_00": selected_rates,
                        "direction": direction,
                        "theta": INTERACTION_THETA,
                        "true_j": selected_rates[0]
                        - selected_rates[1]
                        - selected_rates[2]
                        + selected_rates[3],
                        "power": power,
                        "family_valid_observations": 4 * n,
                    }
                )

    anchors = []
    for alpha in (FAMILY_ALPHA, FAMILY_ALPHA / 2):
        gamma = alpha / (2 * K_MAX)
        for margin in (0.10, 0.20):
            minimum = ceil(log(gamma) / log(1 - margin))
            anchors.append(
                {
                    "alpha": alpha,
                    "margin": margin,
                    "gamma": gamma,
                    "minimum_equal_all_match_n": minimum,
                    "previous_n_lower_difference": gamma ** (1 / (minimum - 1)) - 1,
                    "minimum_n_lower_difference": gamma ** (1 / minimum) - 1,
                    "scope": "equal all-match anchor only; not general attainability",
                }
            )

    allocation_rows = [
        _alternative_row(nc, no, rate, rate, alpha=FAMILY_ALPHA / 2, margin=0.10)
        for rate, nc, no in product((0.95, 0.99), ALLOCATION_GRID_TARGETS, ALLOCATION_GRID_TARGETS)
    ]
    allocation_minima = []
    for rate, required_power in product((0.95, 0.99), (0.80, 0.90)):
        eligible = [
            row
            for row in allocation_rows
            if row["candidate_rate"] == rate
            and row["both_independent_alternatives_power"] >= required_power
        ]
        minimum = min(row["n_candidate"] + row["n_original"] for row in eligible)
        allocation_minima.append(
            {
                "candidate_and_original_rate": rate,
                "required_both_alternatives_power": required_power,
                "minimum_per_alternative_valid_observations": minimum,
                "minimum_family_valid_observations": K_MAX * minimum,
                "allocations": [
                    row for row in eligible if row["n_candidate"] + row["n_original"] == minimum
                ],
                "scope": "minimum over the declared finite grid only; not a global optimum",
            }
        )

    checked_targets = sorted(set(ALTERNATIVE_TARGETS) | {1, 2, 3, 5, 7})
    endpoint_checks: list[EndpointCheck] = [
        {"n": n, "gamma": gamma, "maximum_absolute_error": independent_cp_check(n, gamma)}
        for n, gamma in product(checked_targets, (0.0125, 0.00625))
    ]
    endpoint_checks.append(
        {
            "n": 20,
            "gamma": FAMILY_ALPHA / 6,
            "maximum_absolute_error": independent_cp_check(20, FAMILY_ALPHA / 6),
        }
    )
    endpoint_checks.extend(
        {
            "n": n,
            "gamma": FAMILY_ALPHA / 8,
            "maximum_absolute_error": independent_cp_check(n, FAMILY_ALPHA / 8),
        }
        for n in (240, 480)
    )
    tail_sensitivity: list[TailSensitivityRow] = []
    sensitivity_policies = (
        ("primary_equal_tail", 0.00625, 0.00625),
        ("rejected_unequal_tail", 0.01, 0.0025),
        ("rejected_candidate_only", 0.0125, None),
    )
    for nc, (policy, gamma_candidate, gamma_original) in product(
        (120, 320, 330), sensitivity_policies
    ):
        power = sensitivity_alternatives_power(
            nc,
            20,
            0.95,
            0.95,
            gamma_candidate=gamma_candidate,
            gamma_original=gamma_original,
        )
        tail_sensitivity.append(
            {
                "alpha": FAMILY_ALPHA / 2,
                "margin": 0.10,
                "n_candidate": nc,
                "n_original": 20,
                "candidate_rate": 0.95,
                "original_rate": 0.95,
                "true_difference": 0.0,
                "one_alternative_power": power,
                "both_independent_alternatives_power": power**K_MAX,
                "family_valid_observations": K_MAX * (nc + 20),
                "policy": policy,
                "gamma_candidate": gamma_candidate,
                "gamma_original": gamma_original,
            }
        )
    sensitivity_primary_matches = all(
        row["one_alternative_power"]
        == alternatives_power(
            row["n_candidate"],
            row["n_original"],
            row["candidate_rate"],
            row["original_rate"],
            alpha=row["alpha"],
            margin=row["margin"],
        )
        for row in tail_sensitivity
        if row["policy"] == "primary_equal_tail"
    )
    checked_endpoints = {(row["n"], row["gamma"]) for row in endpoint_checks}
    for n, gamma in (
        (20, 0.0025),
        (120, 0.01),
        (320, 0.01),
        (330, 0.00625),
        (330, 0.01),
        (330, 0.0125),
    ):
        if (n, gamma) not in checked_endpoints:
            endpoint_checks.append(
                {"n": n, "gamma": gamma, "maximum_absolute_error": independent_cp_check(n, gamma)}
            )
    convolution_checks: list[ConvolutionCheck] = []
    for n, alpha, rates, direction in product(
        (1, 2, 3, 5, 7),
        (0.05, 0.025),
        ((0.95, 0.05, 0.05, 0.05), (0.95, 0.05, 0.05, 0.95), (0.5, 0.5, 0.5, 0.5)),
        DIRECTIONS,
    ):
        fast = interaction_power(n, rates, alpha=alpha, direction=direction)
        brute = _brute_interaction(
            n, rates, alpha=alpha, theta=INTERACTION_THETA, direction=direction
        )
        convolution_checks.append(
            {
                "n": n,
                "alpha": alpha,
                "rates_11_10_01_00": rates,
                "direction": direction,
                "finite_enumeration_power": fast,
                "absolute_error": abs(fast - brute),
            }
        )

    null_grid = []
    for n, alpha in product((20, 40, 80), (0.05, 0.025)):
        probabilities = []
        for p00, a, b in product((0.10, 0.25, 0.50), (0.0, 0.10, 0.20), (0.0, 0.10, 0.20)):
            rates = (p00 + a + b + INTERACTION_THETA, p00 + a, p00 + b, p00)
            if max(rates) <= 1:
                probabilities.append(interaction_power(n, rates, alpha=alpha))
        null_grid.append(
            {
                "n": n,
                "alpha": alpha,
                "maximum_rejection_probability": max(probabilities),
                "grid_points": len(probabilities),
            }
        )

    incomplete = fixed_alternative_decision((20, 19), (20, 19), (20, 20)) is None
    incomplete_interaction = (
        fixed_interaction_decision((20, 0, 0, 0), (20, 20, 20, 19), (20, 20, 20, 20)) is None
    )
    refusals = []
    oversampling_checks: tuple[Callable[[], bool | None], ...] = (
        lambda: fixed_alternative_decision((21, 20), (21, 20), (20, 20)),
        lambda: fixed_interaction_decision((21, 0, 0, 0), (21, 20, 20, 20), (20, 20, 20, 20)),
    )
    for decision in oversampling_checks:
        try:
            decision()
        except ValueError:
            refusals.append(True)
        else:
            refusals.append(False)
    oversampling_refused = all(refusals)
    arity_refusals = []
    for size in (0, 1, 3):
        wrong_pair = cast(tuple[int, int], (20,) * size)
        try:
            fixed_alternative_decision(wrong_pair, wrong_pair, wrong_pair)
        except ValueError:
            arity_refusals.append(True)
        else:
            arity_refusals.append(False)
    for size in (0, 3, 5):
        wrong_cells = cast(tuple[int, int, int, int], (20,) * size)
        try:
            fixed_interaction_decision(wrong_cells, wrong_cells, wrong_cells)
        except ValueError:
            arity_refusals.append(True)
        else:
            arity_refusals.append(False)
    incorrect_arity_refused = all(arity_refusals)
    direction_examples = []
    for direction, matches in (("positive", (7, 0, 0, 7)), ("negative", (0, 7, 7, 0))):
        direction_examples.append(
            {
                "matches_11_10_01_00": matches,
                "n_per_cell": 7,
                "selected_direction": direction,
                "unadjusted_directional_verdict": fixed_interaction_decision(
                    matches, (7, 7, 7, 7), (7, 7, 7, 7), direction=direction
                ),
                "two_direction_allocated_verdict": fixed_interaction_decision(
                    matches, (7, 7, 7, 7), (7, 7, 7, 7), alpha=0.025, direction=direction
                ),
            }
        )
    pairwise_counterexample = []
    for name, positive_matches in (
        ("bundle_11_vs_00", 18),
        ("singleton_10_vs_00", 10),
        ("singleton_01_vs_00", 10),
    ):
        pairwise = confirm_exact_change(
            BinomialSample(positive_matches, 20),
            BinomialSample(2, 20),
            required_positive=20,
            required_negative=20,
            alpha=FAMILY_ALPHA / 3,
            minimum_effect=0.10,
        )
        pairwise_counterexample.append(
            {
                "comparison": name,
                "confirmed": pairwise.confirmed,
                "lower_bound": pairwise.lower_bound,
            }
        )
    counterexample = {
        "matches_11_10_01_00": (18, 10, 10, 2),
        "n_per_cell": 20,
        "constructed_known_rates_11_10_01_00": (0.9, 0.5, 0.5, 0.1),
        "known_j": 0.0,
        "pairwise_alpha_each": FAMILY_ALPHA / 3,
        "pairwise_minimum_effect": 0.10,
        "pairwise_results": pairwise_counterexample,
        "direct_interaction_confirmed": fixed_interaction_decision(
            (18, 10, 10, 2), (20, 20, 20, 20), (20, 20, 20, 20)
        ),
        "interpretation": "bundle confirmation and unconfirmed singletons do not establish interaction; nonsignificance does not establish absence of interaction",
    }
    counterexample_verified = [row["confirmed"] for row in pairwise_counterexample] == [
        True,
        False,
        False,
    ] and counterexample["direct_interaction_confirmed"] is False
    and_powers = {
        (row["scenario"].removeprefix("and_"), row["alpha"], row["n_per_cell"]): row["power"]
        for row in interactions
        if row["scenario"].startswith("and_")
    }
    symmetry_error = max(
        abs(
            row["power"]
            - and_powers[(row["scenario"].removeprefix("or_"), row["alpha"], row["n_per_cell"])]
        )
        for row in interactions
        if row["scenario"].startswith("or_")
    )
    near_boundary_checks = []
    lower, upper = cp_endpoints(7, FAMILY_ALPHA / 4)
    boundary = (lower[7] + lower[7]) - (upper[0] + upper[0])
    for direction, matches, rates in (
        ("positive", (7, 0, 0, 7), (1.0, 0.0, 0.0, 1.0)),
        ("negative", (0, 7, 7, 0), (0.0, 1.0, 1.0, 0.0)),
    ):
        for relation, theta in (
            ("below", nextafter(boundary, -inf)),
            ("equal", boundary),
            ("above", nextafter(boundary, inf)),
        ):
            verdict = fixed_interaction_decision(
                matches, (7, 7, 7, 7), (7, 7, 7, 7), theta=theta, direction=direction
            )
            power = interaction_power(7, rates, theta=theta, direction=direction)
            near_boundary_checks.append(
                {
                    "direction": direction,
                    "theta": theta,
                    "theta_relation_to_lower_bound": relation,
                    "computed_lower_bound": boundary,
                    "verdict": verdict,
                    "deterministic_power": power,
                    "agrees_with_strict_comparison": verdict == (boundary > theta)
                    and power == float(boundary > theta),
                }
            )
    return {
        "method": "floating-point weighted finite-count enumeration; not Monte Carlo",
        "conditioning": "fresh fixed eligible counts after candidate selection; independent stationary Bernoulli outcomes",
        "allocation": {
            "one_declared_case_family_alpha": FAMILY_ALPHA,
            "k_max": K_MAX,
            "alternative_gamma": FAMILY_ALPHA / (2 * K_MAX),
            "prespecified_interaction_gamma": FAMILY_ALPHA / 4,
            "two_harness_qualification_alpha_per_family": FAMILY_ALPHA / 2,
            "posthoc_direction_unadjusted_union_bound": 2 * FAMILY_ALPHA,
            "two_directions_allocated_gamma": FAMILY_ALPHA / 8,
            "baseline_sharing": False,
        },
        "alternatives_frontier": alternatives,
        "asymmetric_alternatives": asymmetric,
        "rejected_tail_policy_sensitivity": {
            "rows": tail_sensitivity,
            "required_both_alternatives_power": 0.80,
            "decision": "retain primary equal tails; none of these computed supplementary allocations reaches .80 both-pass power",
            "scope": "bounded sensitivity only; does not change primary method or configuration and does not establish global impossibility",
            "candidate_only_original_upper_bound": 1.0,
        },
        "frozen_allocation_grid": {
            "targets_each_arm": ALLOCATION_GRID_TARGETS,
            "alpha": FAMILY_ALPHA / 2,
            "margin": 0.10,
            "k_max": K_MAX,
            "selection_condition": "choose allocation and rate assumption before observing confirmation outcomes",
            "rows": allocation_rows,
            "grid_minima": allocation_minima,
        },
        "interaction_frontier": interactions,
        "equal_all_match_anchors": anchors,
        "posthoc_direction_examples": direction_examples,
        "pairwise_interaction_counterexample": counterexample,
        "null_grid_diagnostic_not_proof": null_grid,
        "verification": {
            "endpoint_tolerance": 1e-11,
            "endpoint_checks": endpoint_checks,
            "convolution_checks": convolution_checks,
            "incomplete_has_no_verdict": incomplete and incomplete_interaction,
            "oversampling_refused": oversampling_refused,
            "incorrect_arity_refused": incorrect_arity_refused,
            "pairwise_counterexample_verified": counterexample_verified,
            "and_or_symmetry_maximum_absolute_error": symmetry_error,
            "sensitivity_equal_tails_match_primary": sensitivity_primary_matches,
            "near_boundary_checks": near_boundary_checks,
            "passed": all(row["maximum_absolute_error"] < 1e-11 for row in endpoint_checks)
            and all(row["absolute_error"] < 1e-12 for row in convolution_checks)
            and incomplete
            and incomplete_interaction
            and oversampling_refused
            and incorrect_arity_refused
            and counterexample_verified
            and symmetry_error < 1e-12
            and sensitivity_primary_matches
            and all(row["agrees_with_strict_comparison"] for row in near_boundary_checks),
        },
    }
