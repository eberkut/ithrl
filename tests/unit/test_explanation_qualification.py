"""Reproduce the rounded bounds in docs/research/explanation-qualification.md.

Adverse completions are sensitivity calculations only. They supply no CLI observations.
"""

from __future__ import annotations

from itertools import product

import pytest

from ithrl.ablation.inference import confirm_minimality
from ithrl.alternatives.inference import confirm_preservation
from ithrl.interactions.inference import confirm_interaction
from ithrl.statistics import BinomialSample, confirm_exact_change

pytest.importorskip("scipy")


def _redundancy_bound(both: int, a: int, b: int, neither: int) -> float:
    result = confirm_interaction(
        tuple(BinomialSample(matches, 30) for matches in (both, a, b, neither)),
        required=(30, 30, 30, 30),
        alpha=0.05,
        threshold=0.10,
        direction="negative",
    )
    assert result.lower_bound is not None
    return result.lower_bound


def test_controlled_interactions_and_ordinary_copilot_search_threshold() -> None:
    assert round(_redundancy_bound(30, 30, 30, 0), 4) == 0.5923
    assert round(_redundancy_bound(30, 30, 27, 0), 4) == 0.4382
    assert next(k for k in range(31) if _redundancy_bound(30, 30, k, 0) > 0.10) == 18


def test_ordinary_codex_interaction_over_all_three_unknown_outcomes() -> None:
    bounds = (
        _redundancy_bound(29 + both, 29 + readback, 23, neither)
        for both, readback, neither in product((0, 1), repeat=3)
    )
    assert round(min(bounds), 4) == 0.1620


@pytest.mark.parametrize(
    ("positive", "negative", "alpha", "expected"),
    [
        (12, 0, 0.025, 0.3882),
        (11, 0, 0.025, 0.2673),
        (11, 0, 0.05, 0.3506),  # Earlier research-side semantic assessment.
        (10, 1, 0.05, 0.1311),  # Copilot repair, unknown restoration misses and control matches.
    ],
)
def test_comparison_bounds(positive: int, negative: int, alpha: float, expected: float) -> None:
    result = confirm_exact_change(
        BinomialSample(positive, 12),
        BinomialSample(negative, 12),
        required_positive=12,
        required_negative=12,
        alpha=alpha,
        minimum_effect=0,  # The bound is independent of the study's decision threshold.
    )
    assert result.lower_bound is not None
    assert round(result.lower_bound, 4) == expected


@pytest.mark.parametrize(
    ("matches", "samples", "expected"),
    [
        (60, 60, -0.07043),
        (59, 60, -0.10170),
        (140, 140, -0.03082),
        (47, 49, -0.15573),  # Ordinary Codex, unknown candidate answer misses.
        (49, 49, -0.08555),
    ],
)
def test_alternative_bounds(matches: int, samples: int, expected: float) -> None:
    result = confirm_preservation(
        BinomialSample(matches, samples),
        BinomialSample(3, 3),
        required_candidate=samples,
        required_original=3,
        alpha=0.05,
        margin=0.20,
    )
    assert result.lower_bound is not None
    assert round(result.lower_bound, 5) == expected


@pytest.mark.parametrize(
    ("samples", "neighbors", "expected"), [(60, 1, -0.05963), (42, 2, -0.08408)]
)
def test_minimality_bounds(samples: int, neighbors: int, expected: float) -> None:
    original = BinomialSample(20, 20)
    result = confirm_minimality(
        ((original, BinomialSample(samples, samples)),)
        + ((original, BinomialSample(0, 20)),) * neighbors,
        required=((20, samples),) + ((20, 20),) * neighbors,
        alpha=0.05,
        margin=0.20,
    )
    assert result.marginal_bounds is not None
    assert (
        tuple(round(bound, 5) for bound in result.marginal_bounds)
        == (expected,) + (-0.66313,) * neighbors
    )
