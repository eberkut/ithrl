"""Exact preservation inference for prospectively selected alternative contexts."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from ithrl.statistics import BinomialSample, exact_binomial_bound, require_exact_numerics

K_MAX = 2


@dataclass(frozen=True, slots=True)
class AlternativePreservation:
    """One member's fixed-sample evidence; the parent owns family completeness."""

    confirmed: bool | None
    difference: float | None
    lower_bound: float | None
    candidate_lower_bound: float | None
    original_upper_bound: float | None


def validate_preservation_parameters(*, alpha: float, margin: float, k_max: int = K_MAX) -> float:
    """Validate the accepted two-member policy and return its per-bound tail error."""

    if type(k_max) is not int or k_max != K_MAX:
        raise ValueError("alternative preservation requires the frozen maximum family size 2")
    for value, name in ((alpha, "alpha"), (margin, "margin")):
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            raise ValueError(f"{name} must be a finite number")
        try:
            finite = isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"{name} must be a finite number")
    gamma = alpha / (2 * k_max)
    if not 0 < alpha < 1 or gamma == 0 or 1 - gamma == 1:
        raise ValueError("alpha requires representable family-adjusted tail probabilities")
    if not 0 <= margin < 1:
        raise ValueError("margin must be within [0, 1)")
    return gamma


def confirm_preservation(
    candidate: BinomialSample,
    original: BinomialSample,
    *,
    required_candidate: int,
    required_original: int,
    alpha: float,
    margin: float,
    k_max: int = K_MAX,
) -> AlternativePreservation:
    """Bound candidate minus fresh original; complete samples confirm at ``>= -margin``.

    Every selected member keeps the same Kmax allocation, including a one-member
    selection. The caller must establish freshness, eligibility, frozen selection
    and complete family collection before releasing a family conclusion.
    """

    gamma = validate_preservation_parameters(alpha=alpha, margin=margin, k_max=k_max)
    require_exact_numerics()
    for sample, required in ((candidate, required_candidate), (original, required_original)):
        if type(required) is not int or required < 1:
            raise ValueError("preservation requires positive fixed valid-sample targets")
        if sample.valid > required:
            raise ValueError("preservation samples exceed their frozen target")
    if candidate.valid != required_candidate or original.valid != required_original:
        return AlternativePreservation(None, None, None, None, None)
    lower = exact_binomial_bound(candidate, tail_error=gamma, side="lower")
    upper = exact_binomial_bound(original, tail_error=gamma, side="upper")
    bound = lower - upper
    return AlternativePreservation(
        confirmed=bound >= -margin,
        difference=candidate.matches / candidate.valid - original.matches / original.valid,
        lower_bound=bound,
        candidate_lower_bound=lower,
        original_upper_bound=upper,
    )
