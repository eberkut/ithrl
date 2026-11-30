"""Exact inference for one prespecified four-cell probability interaction."""

from __future__ import annotations

from dataclasses import dataclass
from math import fsum, isfinite
from typing import Literal

from ithrl.statistics import BinomialSample, exact_binomial_bound, require_exact_numerics

type InteractionDirection = Literal["positive", "negative"]


@dataclass(frozen=True, slots=True)
class InteractionConfirmation:
    """Fixed-sample evidence; the workflow owns eligibility and family completeness.

    ``estimate`` is the unsigned-by-direction contrast J. ``lower_bound`` bounds
    J for a positive claim and -J for a negative claim. ``cell_bounds`` follows
    (11, 10, 01, 00), with lower endpoints for positive coefficients and upper
    endpoints for negative coefficients in the prespecified direction.
    """

    confirmed: bool | None
    estimate: float | None
    lower_bound: float | None
    cell_bounds: tuple[float, ...] | None


def validate_interaction_parameters(
    *, alpha: float, threshold: float, direction: InteractionDirection
) -> float:
    """Return alpha/4 for the frozen direction and probability-scale threshold."""

    for value, name in ((alpha, "alpha"), (threshold, "threshold")):
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            raise ValueError(f"{name} must be a finite number")
        try:
            finite = isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"{name} must be a finite number")
    gamma = alpha / 4
    if not 0 < alpha < 1 or gamma == 0 or 1 - gamma == 1:
        raise ValueError("alpha requires representable family-adjusted tail probabilities")
    if not 0 <= threshold < 2:
        raise ValueError("threshold must be within [0, 2)")
    if direction not in ("positive", "negative"):
        raise ValueError("direction must be positive or negative")
    return gamma


def _validate_targets(required: tuple[int, ...]) -> None:
    if not isinstance(required, tuple) or len(required) != 4:
        raise ValueError("interaction requires four fixed targets ordered (11, 10, 01, 00)")
    if any(type(count) is not int or count < 1 for count in required):
        raise ValueError("interaction requires positive integer valid-sample targets")


def _directional_bounds(
    samples: tuple[BinomialSample, ...], gamma: float, direction: InteractionDirection
) -> tuple[float, tuple[float, ...]]:
    positive = (0, 3) if direction == "positive" else (1, 2)
    bounds = tuple(
        exact_binomial_bound(sample, tail_error=gamma, side="lower" if i in positive else "upper")
        for i, sample in enumerate(samples)
    )
    return fsum(value if i in positive else -value for i, value in enumerate(bounds)), bounds


def confirm_interaction(
    samples: tuple[BinomialSample, ...],
    *,
    required: tuple[int, ...],
    alpha: float,
    threshold: float,
    direction: InteractionDirection,
) -> InteractionConfirmation:
    """Bound the declared direction of J=p11-p10-p01+p00 strictly above threshold.

    Cells and fixed targets are ordered (11, 10, 01, 00). Every cell must attain
    its exact valid count. Four one-sided Clopper-Pearson bounds each receive
    alpha/4; this function provides no permission to select direction, threshold
    or sample targets from outcomes. Calibration observations receive no credit.
    """

    gamma = validate_interaction_parameters(alpha=alpha, threshold=threshold, direction=direction)
    _validate_targets(required)
    if not isinstance(samples, tuple) or len(samples) != 4:
        raise ValueError("interaction requires four samples ordered (11, 10, 01, 00)")
    if any(not isinstance(sample, BinomialSample) for sample in samples):
        raise ValueError("interaction samples must be BinomialSample values")
    require_exact_numerics()
    if any(sample.valid > count for sample, count in zip(samples, required, strict=True)):
        raise ValueError("interaction samples exceed their frozen target")
    if any(sample.valid != count for sample, count in zip(samples, required, strict=True)):
        return InteractionConfirmation(None, None, None, None)
    bound, bounds = _directional_bounds(samples, gamma, direction)
    rates = tuple(sample.matches / sample.valid for sample in samples)
    estimate = fsum(rate if i in (0, 3) else -rate for i, rate in enumerate(rates))
    return InteractionConfirmation(bound > threshold, estimate, bound, bounds)


def interaction_attainable_bound(
    *,
    required: tuple[int, ...],
    alpha: float,
    threshold: float,
    direction: InteractionDirection,
) -> float:
    """Return the best possible directional bound at the declared fixed counts.

    A value at or below threshold makes confirmation mathematically impossible.
    A larger value establishes attainability, not power or practical usefulness.
    """

    gamma = validate_interaction_parameters(alpha=alpha, threshold=threshold, direction=direction)
    _validate_targets(required)
    positive = (0, 3) if direction == "positive" else (1, 2)
    bound, _ = _directional_bounds(
        tuple(
            BinomialSample(count if i in positive else 0, count) for i, count in enumerate(required)
        ),
        gamma,
        direction,
    )
    return bound
