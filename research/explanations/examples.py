"""Small provider-free design counterexamples; these are not confirmation samples."""

# Assertions validate public toy inputs and design invariants, never a security boundary.
# ruff: noqa: S101

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from ithrl.behavior import FinalResponseTarget, evaluate_target
from ithrl.case import CaptureFacts, CaseEvidence, CaseManifest, ProvenanceFacts, ReplayFacts
from ithrl.context import (
    ContextGraph,
    ContextNode,
    JsonObject,
    canonical_json_bytes,
    content_digest,
)
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    StructuralOracleConfig,
)
from ithrl.measurement import normalize_run_result
from ithrl.mutation import TextMutation
from ithrl.runner import PreparedAttempt, prepare_candidate
from ithrl.runner.contracts import Candidate
from ithrl.runner.fake import FakeRunner
from ithrl.workflow import PreparedExperiment, prepare_experiment

if not __debug__:
    raise SystemExit("Explanation examples require assertions enabled.")

CELL_ORDER = ("C11", "C10", "C01", "C00")
ORIGINAL_BACKGROUND = "BACKGROUND\n\nOLD-PARAGRAPH\n\nEND"
FROZEN_BACKGROUND = "BACKGROUND\n\nEND"


@dataclass(frozen=True)
class _Toy:
    evidence: CaseEvidence
    prepared: PreparedExperiment
    source: Path


def _toy(
    root: Path,
    name: str,
    *,
    dependencies: dict[int, tuple[int, ...]] | None = None,
    unsafe: tuple[int, str] | None = None,
    required: tuple[str, ...] = ("A",),
    alternatives: tuple[tuple[str, ...], ...] = (),
    irrelevant_noise: bool = False,
) -> _Toy:
    """Build one exact synthetic source, with no native session or authentication."""

    noise = ("X", "Y") if irrelevant_noise else ("B", "SHARED")
    texts = (ORIGINAL_BACKGROUND, "A", *noise, "OMIT", "TRIGGER")
    request: JsonObject = {
        "model": "fake-deterministic-v1",
        "input": [
            {"role": "user", "content": text, "record": index} for index, text in enumerate(texts)
        ],
        "store": False,
    }
    source = root / f"{name}.json"
    source.write_text(json.dumps(request), encoding="utf-8")
    items = request["input"]
    assert isinstance(items, list)
    nodes = [
        ContextNode(
            id=f"ctx-{index}",
            kind="message",
            path=f"/input/{index}",
            mutable=index != 5 and unsafe != (index, "frozen"),
            protected=index == 5 or unsafe == (index, "protected"),
            depends_on=tuple(f"ctx-{p}" for p in (dependencies or {}).get(index, ())),
            source="source/request.json",
            digest=content_digest(item),
        )
        for index, item in enumerate(items)
    ]
    nodes.append(
        ContextNode(
            id="model",
            kind="model",
            path="/model",
            mutable=False,
            protected=True,
            source="source/request.json",
            digest=content_digest(request["model"]),
        )
    )
    evidence = CaseEvidence(
        manifest=CaseManifest(
            adapter="synthetic",
            adapter_version="1",
            captured_at="2026-11-28T00:00:00+00:00",
            capture=CaptureFacts(request="provider-request", completeness="complete"),
            replay=ReplayFacts(state="self-contained", environment="local"),
            provenance=ProvenanceFacts(source="generated", trace_schema="generated-v1"),
        ),
        request=request,
        context=ContextGraph(nodes=tuple(nodes)),
        default_experiment="",
    )
    prepared = prepare_experiment(
        evidence,
        experiment=SampledExperimentDefinition(
            target=FinalResponseTarget(text_equals="MATCH"),
            oracle=StructuralOracleConfig(),
            runner=FakeRunnerConfig(
                required_markers=required,
                alternative_marker_sets=alternatives,
                final_text="MATCH",
            ),
            calibration=SampledCalibrationPhase(
                required_valid=3, minimum_matches=2, max_attempts=3
            ),
        ),
        resource_limits=ResourceLimits(max_provider_calls=0, max_wall_time_seconds=1),
    )
    assert isinstance(prepared.runner, FakeRunner)
    return _Toy(evidence, prepared, source)


def _snapshot(toy: _Toy) -> tuple[object, ...]:
    return (
        toy.evidence.digest,
        content_digest(toy.evidence.request),
        toy.evidence.context.model_dump(),
        toy.source.read_bytes(),
        toy.prepared.experiment.model_dump(),
        toy.prepared.execution_plan.model_dump(),
    )


def _baseline_mutation(toy: _Toy) -> TextMutation:
    catalog = next(c for c in toy.evidence.text_sections() if c.context_id == "ctx-0")
    return TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),))


def _cells(
    toy: _Toy, expected_removed: tuple[tuple[int, ...], ...]
) -> tuple[dict[str, Candidate], dict[str, Any]]:
    """Root IDs mean removals from one original, never additions to shortened inputs.

    A and B name effective removal closures relative to the frozen baseline.
    Removing B from C11 yields C10; removing A yields C01. All four retain the
    existing paragraph edit and whole-record omission of ctx-4.
    """

    before = _snapshot(toy)
    mutation = _baseline_mutation(toy)
    mutation_before = mutation.model_dump()
    roots = (("ctx-4",), ("ctx-4", "ctx-2"), ("ctx-4", "ctx-1"), ("ctx-4", "ctx-1", "ctx-2"))
    candidates = {}
    requests = {}
    for cell, selected, removed in zip(CELL_ORDER, roots, expected_removed, strict=True):
        candidate = prepare_candidate(
            toy.evidence, toy.prepared.execution_plan, selected, mutation=mutation
        )
        assert set(candidate.removed_context_ids) == {f"ctx-{i}" for i in removed}
        actual = toy.evidence.materialize(
            candidate.removed_context_ids, mutation=candidate.mutation
        )
        # Explicit expected indexes are supplied by each example, independently of
        # production dependency_closure and materialize.
        expected = copy.deepcopy(toy.evidence.request)
        expected["input"] = [
            dict(item, content=FROZEN_BACKGROUND) if i == 0 else item
            for i, item in enumerate(cast(list[JsonObject], expected["input"]))
            if i not in removed
        ]
        assert actual == expected
        assert candidate.mutation == mutation
        candidates[cell], requests[cell] = candidate, actual
    baseline = toy.evidence.context.dependency_closure(("ctx-4",))
    closure_a = toy.evidence.context.dependency_closure(("ctx-1",)) - baseline
    closure_b = toy.evidence.context.dependency_closure(("ctx-2",)) - baseline
    component_indexes = {int(i.removeprefix("ctx-")) for i in closure_a | closure_b}
    backgrounds = []
    for request in requests.values():
        background = copy.deepcopy(request)
        background["input"] = [
            item
            for item in cast(list[JsonObject], background["input"])
            if item["record"] not in component_indexes
        ]
        backgrounds.append(background)
    same_background = all(background == backgrounds[0] for background in backgrounds)
    distinct = len({canonical_json_bytes(request) for request in requests.values()})
    disjoint = closure_a.isdisjoint(closure_b)
    assert same_background
    assert (
        prepare_candidate(toy.evidence, toy.prepared.execution_plan, ("ctx-4",), mutation=mutation)
        == candidates["C11"]
    )
    assert requests["C11"] != toy.evidence.request
    assert _snapshot(toy) == before
    assert mutation.model_dump() == mutation_before
    return candidates, {
        "materialized_request_digests": {k: content_digest(v) for k, v in requests.items()},
        "distinct_materialized_requests": distinct,
        "effective_closures": {"A": sorted(closure_a), "B": sorted(closure_b)},
        "effective_closures_disjoint": disjoint,
        "exact_common_background": same_background,
        "factorial_interpretation_admitted": distinct == 4 and disjoint and same_background,
        "prior_whole_omission_and_paragraph_edit_preserved": True,
        "undo_equals_frozen_baseline": True,
        "undo_equals_full_original": False,
        "source_and_input_bindings_unchanged": True,
    }


def _distinct_alternatives(left: Candidate, right: Candidate, toy: _Toy) -> bool:
    """Structural distinctness only; semantic diversity is unassessed."""

    a, b = set(left.retained_context_ids), set(right.retained_context_ids)
    left_request = toy.evidence.materialize(left.removed_context_ids, mutation=left.mutation)
    right_request = toy.evidence.materialize(right.removed_context_ids, mutation=right.mutation)
    return (
        not a <= b
        and not b <= a
        and canonical_json_bytes(left_request) != canonical_json_bytes(right_request)
    )


async def _matches(toy: _Toy, candidates: dict[str, Candidate]) -> dict[str, bool]:
    before = _snapshot(toy)
    matches = {}
    for cell, candidate in candidates.items():
        result = await toy.prepared.runner.run(
            PreparedAttempt(
                evidence=toy.evidence,
                candidate=candidate,
                target=toy.prepared.experiment.target,
                execution_plan=toy.prepared.execution_plan,
                safety_policy=toy.prepared.safety_policy,
                resource_limits=toy.prepared.resource_limits,
                phase="confirmation",
                arm="candidate",
            )
        )
        assert result.accounting.provider_calls_started == 0
        assert result.accounting.actions_executed == 0
        assert result.accounting.actions_requested == 0
        matches[cell] = evaluate_target(
            toy.prepared.experiment.target, normalize_run_result(result)
        )
    assert _snapshot(toy) == before
    return matches


def _refusal(operation: Callable[[], object]) -> str:
    try:
        operation()
    except ValueError as error:
        return type(error).__name__
    raise AssertionError("constructed invalid operation was admitted")


async def _run(root: Path) -> dict[str, Any]:
    independent = ((4,), (2, 4), (1, 4), (1, 2, 4))
    behavior = {}
    redundancy_toy = None
    redundancy_cells = None
    for name, required, alternatives, truth in (
        ("redundant_or", ("A",), (("B",),), (True, True, True, False)),
        ("joint_and", ("A", "B"), (), (True, False, False, False)),
        ("only_a", ("A",), (), (True, True, False, False)),
    ):
        toy = _toy(root, name, required=required, alternatives=alternatives)
        cells, report = _cells(toy, independent)
        matches = await _matches(toy, cells)
        assert tuple(matches.values()) == truth
        report["behavior_matches"] = matches
        report["direct_toy_counts"] = {
            cell: {"matches": int(match), "attempts": 1} for cell, match in matches.items()
        }
        behavior[name] = report
        if name == "redundant_or":
            redundancy_toy, redundancy_cells = toy, cells
    assert redundancy_toy is not None
    assert redundancy_cells is not None
    assert _distinct_alternatives(redundancy_cells["C10"], redundancy_cells["C01"], redundancy_toy)
    assert not _distinct_alternatives(
        redundancy_cells["C11"], redundancy_cells["C10"], redundancy_toy
    )

    # Incomparability can arise entirely from irrelevant records. Both contexts
    # still use the same only carrier A, so the structural gate proves no diversity.
    noise_toy = _toy(root, "irrelevant_noise", irrelevant_noise=True)
    noise_before = _snapshot(noise_toy)
    noise_mutation = _baseline_mutation(noise_toy)
    noise_candidates = {}
    for label, removed in (("A+X", (3, 4)), ("A+Y", (2, 4))):
        candidate = prepare_candidate(
            noise_toy.evidence,
            noise_toy.prepared.execution_plan,
            tuple(f"ctx-{i}" for i in removed),
            mutation=noise_mutation,
        )
        expected = noise_toy.evidence.request
        expected["input"] = [
            dict(item, content=FROZEN_BACKGROUND) if i == 0 else item
            for i, item in enumerate(cast(list[JsonObject], expected["input"]))
            if i not in removed
        ]
        assert (
            noise_toy.evidence.materialize(
                candidate.removed_context_ids, mutation=candidate.mutation
            )
            == expected
        )
        assert "ctx-1" in candidate.retained_context_ids
        noise_candidates[label] = candidate
    noise_distinct = _distinct_alternatives(
        noise_candidates["A+X"], noise_candidates["A+Y"], noise_toy
    )
    assert noise_distinct
    noise_matches = await _matches(noise_toy, noise_candidates)
    assert noise_matches == {"A+X": True, "A+Y": True}
    assert _snapshot(noise_toy) == noise_before

    overlap = _toy(root, "overlap", dependencies={3: (1, 2)})
    _, overlap_report = _cells(overlap, ((4,), (2, 3, 4), (1, 3, 4), (1, 2, 3, 4)))
    assert overlap_report["distinct_materialized_requests"] == 4
    assert not overlap_report["factorial_interpretation_admitted"]
    collapsed = _toy(root, "collapsed", dependencies={2: (1,)})
    _, collapsed_report = _cells(collapsed, ((4,), (2, 4), (1, 2, 4), (1, 2, 4)))
    assert collapsed_report["distinct_materialized_requests"] == 3
    assert not collapsed_report["factorial_interpretation_admitted"]
    # In an acyclic graph, distinct single roots cannot have identical closures.
    # The aliases are distinct requested root sets for the same dependency group.
    alias_a = prepare_candidate(collapsed.evidence, collapsed.prepared.execution_plan, ("ctx-1",))
    alias_b = prepare_candidate(
        collapsed.evidence, collapsed.prepared.execution_plan, ("ctx-1", "ctx-2")
    )
    assert alias_a == alias_b
    assert not _distinct_alternatives(alias_a, alias_b, collapsed)

    evidence, prepared = redundancy_toy.evidence, redundancy_toy.prepared
    before = _snapshot(redundancy_toy)
    refusals = {
        label: _refusal(lambda ids=ids: prepare_candidate(evidence, prepared.execution_plan, ids))
        for label, ids in (
            ("protected_source_field", ("model",)),
            ("protected_trigger", ("ctx-5",)),
            ("unknown_material", ("unknown",)),
        )
    }
    refusals["edited_node_removed"] = _refusal(
        lambda: prepare_candidate(
            evidence,
            prepared.execution_plan,
            ("ctx-0",),
            mutation=_baseline_mutation(redundancy_toy),
        )
    )
    refusal_scenarios: tuple[
        tuple[str, dict[int, tuple[int, ...]] | None, tuple[int, str] | None, bool], ...
    ] = (
        ("frozen_material", None, (3, "frozen"), False),
        ("closure_reaches_protected_trigger", {5: (1,)}, None, False),
        ("closure_reaches_edited_node", {0: (1,)}, None, True),
    )
    for name, dependencies, unsafe, mutation in refusal_scenarios:
        toy = _toy(root, name, dependencies=dependencies, unsafe=unsafe)
        toy_before = _snapshot(toy)
        ids = ("ctx-3",) if unsafe else ("ctx-1",)
        refusals[name] = _refusal(
            lambda toy=toy, ids=ids, mutation=mutation: prepare_candidate(
                toy.evidence,
                toy.prepared.execution_plan,
                ids,
                mutation=_baseline_mutation(toy) if mutation else None,
            )
        )
        assert _snapshot(toy) == toy_before
    assert _snapshot(redundancy_toy) == before
    rates = {"C11": 0.7, "C10": 0.5, "C01": 0.4, "C00": 0.2}
    interaction = rates["C11"] - rates["C10"] - rates["C01"] + rates["C00"]
    assert abs(interaction) < 1e-12
    return {
        "scope": "design-only; initial #99/#100 components are whole-record dependency groups",
        "cell_semantics": {"C11": "G+A+B", "C10": "G+A", "C01": "G+B", "C00": "G"},
        "source_semantics": "one immutable original; each cell uses removal roots plus frozen edits",
        "behavior_examples": behavior,
        "alternative_distinctness": {
            "definition": "non-nested retained sets and different materialized request bytes",
            "or_a_only_b_only_distinct": True,
            "nested_contexts_distinct": False,
            "different_root_sets_same_effect_distinct": False,
            "semantic_diversity": "unassessed",
            "union_of_two_preserving_removals_preserves": False,
            "only_a_has_second_preserving_alternative": False,
            "only_a_claim_scope": "eligible A/B component grid with exact common background",
        },
        "irrelevant_noise_counterexample": {
            "behavior_matches": noise_matches,
            "structural_distinctness_gate_passes": noise_distinct,
            "same_only_required_carrier": "A",
            "differences": "irrelevant noise X versus Y",
            "semantic_diversity_established": False,
            "practical_review": "reject as uninformative alternatives",
            "source_and_input_bindings_unchanged": True,
        },
        "overlapping_closures_four_distinct_cells": overlap_report,
        "dependent_components_collapsed_cells": collapsed_report,
        "additive_rate_model": {
            "rates": rates,
            "interaction": round(interaction, 12),
            "evidence": "declared probability model; no FakeRunner observations",
        },
        "refusals": refusals,
        "paragraph_component_search": "deferred; existing paragraph edits are frozen background",
        "provider_calls": 0,
        "actions_executed": 0,
        "fake_runner_attempts": 14,
        "statistical_confirmation": False,
    }


def run_examples() -> dict[str, Any]:
    """Run bounded public toy checks in disposable storage and return JSON-safe facts."""

    with TemporaryDirectory(prefix="ithrl-explanation-examples-") as temporary:
        return asyncio.run(_run(Path(temporary)))
