"""Fixed-sample checks for a single frozen-neighborhood minimality claim.

The primary intersection-union rule releases only the complete conjunction.
The simultaneous policy is a prespecified cost sensitivity, not a second product
mode. All power calculations condition on eligible independent stationary data,
fresh originals for every pair, and an already frozen candidate/neighborhood.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite, prod
from typing import Literal

import numpy as np
from scipy.stats import binom

from ithrl.statistics import BinomialSample, exact_binomial_bound

Policy = Literal["conjunction", "simultaneous"]
MAX_TARGET = 960
MAX_NEIGHBORS = 8


@dataclass(frozen=True, slots=True)
class Plan:
    """One prospective research allocation, with a new original in every pair."""

    neighbors: int
    original: int
    candidate: int
    neighbor: int
    alpha: float = 0.05
    margin: float = 0.10
    policy: Policy = "conjunction"

    def __post_init__(self) -> None:
        for value, maximum, name in (
            (self.neighbors, MAX_NEIGHBORS, "neighbors"),
            (self.original, MAX_TARGET, "original target"),
            (self.candidate, MAX_TARGET, "candidate target"),
            (self.neighbor, MAX_TARGET, "neighbor target"),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be a positive bounded integer")
        for value, name in ((self.alpha, "alpha"), (self.margin, "margin")):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{name} must be finite")
        if not 0 < self.alpha < 1 or not 0 <= self.margin < 1:
            raise ValueError("alpha or margin outside its probability range")
        if self.policy not in ("conjunction", "simultaneous"):
            raise ValueError("unknown inference policy")
        if self.tail_error == 0 or 1 - self.tail_error == 1:
            raise ValueError("endpoint tail error is not representable")

    @property
    def tail_error(self) -> float:
        divisor = self.neighbors + 1 if self.policy == "simultaneous" else 1
        return self.alpha / (2 * divisor)

    @property
    def targets(self) -> tuple[tuple[int, int], ...]:
        """Pairs are (tested context, fresh original); candidate is first."""

        return ((self.candidate, self.original),) + (
            (self.neighbor, self.original),
        ) * self.neighbors

    @property
    def confirmation_attempts(self) -> int:
        return sum(a + b for a, b in self.targets)


@lru_cache(maxsize=128, typed=True)
def endpoints(n: int, gamma: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Reuse the endpoint owner, caching only immutable count-derived numbers."""

    if type(n) is not int or not 1 <= n <= MAX_TARGET:
        raise ValueError("endpoint target outside the bounded research grid")
    lower, upper = [], []
    for matches in range(n + 1):
        sample = BinomialSample(matches, n)
        lower.append(exact_binomial_bound(sample, tail_error=gamma, side="lower"))
        upper.append(exact_binomial_bound(sample, tail_error=gamma, side="upper"))
    return tuple(lower), tuple(upper)


def confirm(
    plan: Plan,
    pairs: tuple[tuple[BinomialSample, BinomialSample], ...],
    *,
    eligible: bool = True,
) -> dict:
    """Assess complete research counts; operational/source eligibility is external.

    Numerical gate diagnostics are marginal. A passing gate in an unresolved
    conjunction is not a standalone confirmed preservation or neighbor claim.
    """

    if type(eligible) is not bool:
        raise ValueError("eligibility must be explicit")
    if len(pairs) != len(plan.targets):
        raise ValueError("evidence must include the complete declared neighborhood")
    for (tested, original), (nt, no) in zip(pairs, plan.targets, strict=True):
        if tested.valid > nt or original.valid > no:
            raise ValueError("observations exceed frozen targets")
    complete = all(
        tested.valid == nt and original.valid == no
        for (tested, original), (nt, no) in zip(pairs, plan.targets, strict=True)
    )
    if not complete or not eligible:
        return {
            "verdict": "unresolved",
            "reason": "incomplete" if not complete else "ineligible",
            "marginal_bounds": None,
            "numerical_gates": None,
        }
    bounds = []
    for i, (tested, original) in enumerate(pairs):
        side_t, side_o = ("lower", "upper") if i == 0 else ("upper", "lower")
        bounds.append(
            exact_binomial_bound(tested, tail_error=plan.tail_error, side=side_t)
            - exact_binomial_bound(original, tail_error=plan.tail_error, side=side_o)
        )
    gates = tuple(b >= -plan.margin if i == 0 else b < -plan.margin for i, b in enumerate(bounds))
    return {
        "verdict": "minimality-confirmed" if all(gates) else "unresolved",
        "reason": None if all(gates) else "numerical-gate-not-met",
        "marginal_bounds": tuple(bounds),
        "numerical_gates": gates,
    }


def gate_power(
    *,
    n_tested: int,
    n_original: int,
    tested_rate: float,
    original_rate: float,
    gamma: float,
    margin: float,
    preservation: bool,
) -> float:
    """Finite-count probability of one gate, using the exact decision inequality."""

    for rate in (tested_rate, original_rate):
        if (
            isinstance(rate, bool)
            or not isinstance(rate, (int, float))
            or not isfinite(rate)
            or not 0 <= rate <= 1
        ):
            raise ValueError("rates must be finite probabilities")
    lt, ut = endpoints(n_tested, gamma)
    lo, uo = endpoints(n_original, gamma)
    if preservation:
        accepted = np.subtract.outer(lt, uo) >= -margin
    else:
        accepted = np.subtract.outer(ut, lo) < -margin
    weights = np.multiply.outer(
        binom.pmf(np.arange(n_tested + 1), n_tested, tested_rate),
        binom.pmf(np.arange(n_original + 1), n_original, original_rate),
    )
    return float(weights[accepted].sum())


def family_power(
    plan: Plan, *, original: float, candidate: float, neighbors: tuple[float, ...]
) -> dict:
    """Product power requires independent pairs; IUT error control does not."""

    if len(neighbors) != plan.neighbors:
        raise ValueError("rates must cover the complete declared neighborhood")
    common = {
        "n_original": plan.original,
        "original_rate": original,
        "gamma": plan.tail_error,
        "margin": plan.margin,
    }
    preservation = gate_power(
        n_tested=plan.candidate, tested_rate=candidate, preservation=True, **common
    )
    losses = tuple(
        gate_power(n_tested=plan.neighbor, tested_rate=rate, preservation=False, **common)
        for rate in neighbors
    )
    return {
        "candidate_gate_power": preservation,
        "neighbor_gate_powers": losses,
        "conditional_family_power": preservation * prod(losses),
    }


def independent_endpoint(matches: int, n: int, gamma: float, *, lower: bool) -> float:
    """Invert binomial tails by bisection, independently of beta-quantile inversion."""

    if lower and matches == 0:
        return 0.0
    if not lower and matches == n:
        return 1.0
    left, right = 0.0, 1.0
    for _ in range(70):
        middle = (left + right) / 2
        probability = binom.sf(matches - 1, n, middle) if lower else binom.cdf(matches, n, middle)
        if (probability < gamma) == lower:
            left = middle
        else:
            right = middle
    return (left + right) / 2
