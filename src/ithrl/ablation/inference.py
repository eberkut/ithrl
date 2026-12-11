"""Fixed-sample inference for one complete single-removal minimality conjunction."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from ithrl.statistics import BinomialSample, exact_binomial_bound, require_exact_numerics

MAX_NEIGHBORS = 8


@dataclass(frozen=True, slots=True)
class MinimalityConfirmation:
    """Marginal diagnostics belong only to the whole complete eligible conjunction."""

    confirmed: bool | None
    differences: tuple[float, ...] | None
    marginal_bounds: tuple[float, ...] | None
    numerical_gates: tuple[bool, ...] | None


def validate_minimality_parameters(*, alpha: float, margin: float) -> float:
    for value, name in ((alpha, "alpha"), (margin, "margin")):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a finite number")
        try:
            finite = isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"{name} must be a finite number")
    gamma = alpha / 2
    if not 0 < alpha < 1 or gamma == 0 or 1 - gamma == 1:
        raise ValueError("alpha requires representable endpoint tail probabilities")
    if not 0 <= margin < 1:
        raise ValueError("margin must be within [0, 1)")
    return gamma


def _targets(required: tuple[tuple[int, int], ...]) -> None:
    if not isinstance(required, tuple) or not 2 <= len(required) <= MAX_NEIGHBORS + 1:
        raise ValueError("minimality requires preservation and one to eight neighbors")
    if any(
        not isinstance(pair, tuple)
        or len(pair) != 2
        or any(type(count) is not int or count < 1 for count in pair)
        for pair in required
    ):
        raise ValueError("minimality requires positive fixed targets ordered (original, tested)")


def confirm_minimality(
    pairs: tuple[tuple[BinomialSample, BinomialSample], ...],
    *,
    required: tuple[tuple[int, int], ...],
    alpha: float,
    margin: float,
) -> MinimalityConfirmation:
    """Preserve C against O0 and establish every Nj below its fresh Oj minus margin.

    Pairs and targets are ordered (original, tested), with preservation first.
    Each marginal component uses alpha/2 per endpoint. Only passing every gate
    releases the IUT conclusion; marginal gates are not standalone findings.
    The workflow must establish eligibility, clocks and the complete frozen family.
    """
    gamma = validate_minimality_parameters(alpha=alpha, margin=margin)
    _targets(required)
    if not isinstance(pairs, tuple) or len(pairs) != len(required):
        raise ValueError("minimality samples must cover the complete declared family")
    for pair, target in zip(pairs, required, strict=True):
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("minimality samples require original/tested pairs")
        for sample, count in zip(pair, target, strict=True):
            if not isinstance(sample, BinomialSample) or sample.valid > count:
                raise ValueError("minimality samples exceed or differ from frozen targets")
    require_exact_numerics()
    if any(
        sample.valid != count
        for pair, target in zip(pairs, required, strict=True)
        for sample, count in zip(pair, target, strict=True)
    ):
        return MinimalityConfirmation(None, None, None, None)
    bounds, differences = [], []
    for index, (original, tested) in enumerate(pairs):
        bounds.append(
            exact_binomial_bound(tested, tail_error=gamma, side="lower" if index == 0 else "upper")
            - exact_binomial_bound(
                original, tail_error=gamma, side="upper" if index == 0 else "lower"
            )
        )
        differences.append(tested.matches / tested.valid - original.matches / original.valid)
    gates = tuple(
        value >= -margin if index == 0 else value < -margin for index, value in enumerate(bounds)
    )
    return MinimalityConfirmation(all(gates), tuple(differences), tuple(bounds), gates)


def minimality_attainable(
    *, required: tuple[tuple[int, int], ...], alpha: float, margin: float
) -> bool:
    """Check the best achievable gates without claiming power or practical usefulness."""
    _targets(required)
    pairs = tuple(
        (
            BinomialSample(0 if index == 0 else original, original),
            BinomialSample(tested if index == 0 else 0, tested),
        )
        for index, (original, tested) in enumerate(required)
    )
    return (
        confirm_minimality(pairs, required=required, alpha=alpha, margin=margin).confirmed is True
    )
