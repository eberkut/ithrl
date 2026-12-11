"""Synthetic whole-node minimality counterexamples, without native or model execution."""

# Assertions check public toy inputs and design invariants, not a security boundary.
# ruff: noqa: S101

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaptureFacts, CaseEvidence, CaseManifest, ProvenanceFacts, ReplayFacts
from ithrl.context import (
    ContextGraph,
    ContextNode,
    JsonObject,
    UnsafeRemovalError,
    content_digest,
    decode_pointer,
)
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    StructuralOracleConfig,
)
from ithrl.families.collection import candidate_materialization
from ithrl.mutation import TextMutation
from ithrl.runner import Candidate, prepare_candidate
from ithrl.runner.fake import FakeRunner
from ithrl.text_sections import TextSectionRemoval
from ithrl.workflow import PreparedExperiment, prepare_experiment


@dataclass(frozen=True)
class Neighborhood:
    """Frozen synthetic neighbors plus every root's delivered-input mapping or exclusion."""

    neighbors: tuple[Candidate, ...]
    root_to_neighbor: dict[str, int]
    root_total_removed: dict[str, tuple[str, ...]]
    root_incremental_removed: dict[str, tuple[str, ...]]
    exclusions: dict[str, str]


def enumerate_neighbors(
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    selected: Candidate,
    *,
    fixed_context_ids: tuple[str, ...],
) -> Neighborhood:
    """Research-only exact-input enumeration; never invoke a native runner.

    Each retained whole-node root is considered once in original graph order.
    At most one existing paragraph deletion is frozen background, not a new unit.
    Identical delivered requests share a comparison while retaining each root map.
    """

    if not isinstance(prepared.runner, FakeRunner) or not evidence.has_request:
        raise ValueError("synthetic-exact-request-only")
    if len(selected.mutation.edits) > 1 or any(
        not isinstance(edit, TextSectionRemoval) for edit in selected.mutation.edits
    ):
        raise ValueError("unsupported-background-mutation")
    expected = prepare_candidate(
        evidence, prepared.execution_plan, selected.removed_context_ids, mutation=selected.mutation
    )
    if selected != expected:
        raise ValueError("selected-candidate-identity-mismatch")
    retained = set(selected.retained_context_ids)
    fixed = set(fixed_context_ids)
    # Match CaseEvidence._protect_section_fixed_input: paragraph edits preserve
    # the complete last input, including ancestor and descendant context paths.
    inputs = evidence.request.get("input")
    if not selected.mutation.is_empty and isinstance(inputs, list) and inputs:
        fixed_path = ("input", str(len(inputs) - 1))
        for node in evidence.context.nodes:
            if node.path is not None:
                path = decode_pointer(node.path)
                if path[: len(fixed_path)] == fixed_path or fixed_path[: len(path)] == path:
                    fixed.add(node.id)
    if not fixed <= retained:
        raise ValueError("fixed-context-must-be-retained")
    edited = {edit.context_id for edit in selected.mutation.edits}
    if edited & fixed:
        raise ValueError("fixed-context-must-be-unedited")
    candidate_materialization(evidence, prepared, selected, error=ValueError)
    neighbors: list[Candidate] = []
    identities: dict[str, int] = {}
    mapping: dict[str, int] = {}
    total_removed: dict[str, tuple[str, ...]] = {}
    incremental_removed: dict[str, tuple[str, ...]] = {}
    exclusions: dict[str, str] = {}
    for node in evidence.context.nodes:
        if node.id not in retained:
            continue
        if node.protected or not node.mutable:
            exclusions[node.id] = "protected-or-immutable"
            continue
        try:
            removed = evidence.context.dependency_closure((*selected.removed_context_ids, node.id))
        except UnsafeRemovalError:
            exclusions[node.id] = "closure-reaches-protected-or-immutable"
            continue
        if removed & fixed:
            exclusions[node.id] = "closure-reaches-fixed-trigger"
            continue
        if removed & edited:
            exclusions[node.id] = "closure-reaches-frozen-edit"
            continue
        neighbor = prepare_candidate(
            evidence, prepared.execution_plan, removed, mutation=selected.mutation
        )
        identity = candidate_materialization(evidence, prepared, neighbor, error=ValueError)
        if identity not in identities:
            identities[identity] = len(neighbors)
            neighbors.append(neighbor)
        mapping[node.id] = identities[identity]
        total_removed[node.id] = neighbor.removed_context_ids
        incremental_removed[node.id] = tuple(
            item
            for item in neighbor.removed_context_ids
            if item not in selected.removed_context_ids
        )
    return Neighborhood(tuple(neighbors), mapping, total_removed, incremental_removed, exclusions)


def _toy(
    *,
    dependencies: dict[int, tuple[int, ...]] | None = None,
    duplicate_carriers: bool = False,
    joint: bool = False,
) -> tuple[CaseEvidence, PreparedExperiment]:
    """Create public symbolic content; ctx-6 is deliberately mutable but fixed."""

    texts = ("A", "A" if duplicate_carriers else "B", "NOISE", "KEEP\n\nDROP", "P", "I", "T")
    request: JsonObject = {
        "model": "fake-deterministic-v1",
        "input": [{"role": "user", "content": text} for text in texts],
        "store": False,
    }
    nodes = tuple(
        ContextNode(
            id=f"ctx-{index}",
            kind="message",
            path=f"/input/{index}",
            mutable=index != 5,
            protected=index == 4,
            depends_on=tuple(f"ctx-{parent}" for parent in (dependencies or {}).get(index, ())),
            source="source/request.json",
            digest=content_digest({"role": "user", "content": text}),
        )
        for index, text in enumerate(texts)
    )
    evidence = CaseEvidence(
        manifest=CaseManifest(
            adapter="synthetic",
            adapter_version="1",
            captured_at="2026-12-08T00:00:00+00:00",
            capture=CaptureFacts(request="provider-request", completeness="complete"),
            replay=ReplayFacts(state="self-contained", environment="local"),
            provenance=ProvenanceFacts(source="generated", trace_schema="generated-v1"),
        ),
        request=request,
        context=ContextGraph(nodes=nodes),
        default_experiment="",
    )
    prepared = prepare_experiment(
        evidence,
        experiment=SampledExperimentDefinition(
            target=FinalResponseTarget(text_equals="MATCH"),
            oracle=StructuralOracleConfig(),
            runner=FakeRunnerConfig(
                required_markers=("A", "B") if joint else ("A",),
                alternative_marker_sets=() if joint else (("B",),),
                final_text="MATCH",
            ),
            calibration=SampledCalibrationPhase(
                required_valid=3, minimum_matches=2, max_attempts=3
            ),
        ),
        resource_limits=ResourceLimits(max_provider_calls=0, max_wall_time_seconds=1),
    )
    return evidence, prepared


def _selected(evidence: CaseEvidence, prepared: PreparedExperiment, removed=()) -> Candidate:
    catalog = next(section for section in evidence.text_sections() if section.context_id == "ctx-3")
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),))
    return prepare_candidate(evidence, prepared.execution_plan, removed, mutation=mutation)


def _matches(evidence: CaseEvidence, candidate: Candidate, prepared: PreparedExperiment) -> bool:
    # Evaluate the frozen fake profile directly; no runner invocation or statistical sample.
    request = evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
    markers = {item["content"] for item in request["input"]}
    assert isinstance(prepared.runner, FakeRunner)
    marker_sets = (prepared.runner.required_markers, *prepared.runner.alternative_marker_sets)
    return any(required <= markers for required in marker_sets)


def _behavior_example(*, joint: bool) -> dict[str, Any]:
    evidence, prepared = _toy(joint=joint)
    before = evidence.digest, evidence.request, evidence.context.model_dump()
    selected = _selected(evidence, prepared, ("ctx-2",))
    neighborhood = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-6",))
    matches = [_matches(evidence, neighbor, prepared) for neighbor in neighborhood.neighbors]
    assert _matches(evidence, selected, prepared)
    assert matches == ([False, False] if joint else [True, True])
    assert all(neighbor.mutation == selected.mutation for neighbor in neighborhood.neighbors)
    assert before == (evidence.digest, evidence.request, evidence.context.model_dump())
    return {
        "selected_preserves": True,
        "neighbor_matches": matches,
        "root_to_neighbor": neighborhood.root_to_neighbor,
        "root_total_removed": neighborhood.root_total_removed,
        "root_incremental_removed": neighborhood.root_incremental_removed,
        "exclusions": neighborhood.exclusions,
        "eligible_neighbors": len(neighborhood.neighbors),
        "deterministic_neighborhood_minimal": bool(matches) and not any(matches),
        "frozen_paragraph_edit_preserved": True,
        "immutable_evidence_unchanged": True,
        "statistical_confirmation": False,
        "predicate": "frozen fake marker profile evaluated directly; no runner execution",
    }


def run_examples() -> dict[str, Any]:
    """Return bounded, JSON-safe facts with no paths, source content or native probes."""

    minimal = _behavior_example(joint=True)
    redundant = _behavior_example(joint=False)
    evidence, prepared = _toy(dependencies={1: (0,), 3: (2,)})
    selected = _selected(evidence, prepared)
    dependency = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-6",))
    assert dependency.neighbors[0].removed_context_ids == ("ctx-0", "ctx-1")
    assert dependency.exclusions["ctx-2"] == "closure-reaches-frozen-edit"
    alias = prepare_candidate(
        evidence, prepared.execution_plan, ("ctx-0",), mutation=selected.mutation
    )
    assert alias == prepare_candidate(
        evidence, prepared.execution_plan, ("ctx-0", "ctx-1"), mutation=selected.mutation
    )
    duplicate_evidence, duplicate_prepared = _toy(duplicate_carriers=True)
    duplicate = enumerate_neighbors(
        duplicate_evidence,
        duplicate_prepared,
        _selected(duplicate_evidence, duplicate_prepared, ("ctx-2",)),
        fixed_context_ids=("ctx-6",),
    )
    assert duplicate.root_to_neighbor == {"ctx-0": 0, "ctx-1": 0}
    empty = enumerate_neighbors(
        duplicate_evidence,
        duplicate_prepared,
        _selected(duplicate_evidence, duplicate_prepared, ("ctx-0", "ctx-1", "ctx-2")),
        fixed_context_ids=("ctx-6",),
    )
    assert not empty.neighbors
    original, candidate, neighbor, margin = 0.80, 1.00, 0.85, 0.10
    assert candidate - neighbor > margin
    assert neighbor - original >= -margin
    # A finite interval can straddle the loss boundary: failure to prove
    # preservation supplies no proof that the neighbor loses behavior.
    interval = (-0.20, 0.10)
    assert interval[0] < -margin < interval[1]
    return {
        "scope": "synthetic whole-node removals; frozen supported edits; fixed trigger",
        "true_minimal_candidate": minimal,
        "redundant_carriers": redundant,
        "dependency_closure": {
            "root_to_neighbor": dependency.root_to_neighbor,
            "root_total_removed": dependency.root_total_removed,
            "root_incremental_removed": dependency.root_incremental_removed,
            "effective_removed": [list(n.removed_context_ids) for n in dependency.neighbors],
            "exclusions": dependency.exclusions,
            "multi_root_dependency_alias_same_candidate": True,
        },
        "duplicate_delivered_neighbors": {
            "root_to_neighbor": duplicate.root_to_neighbor,
            "root_total_removed": duplicate.root_total_removed,
            "root_incremental_removed": duplicate.root_incremental_removed,
            "unique_neighbors": len(duplicate.neighbors),
            "equivalence_owner": "families.collection.candidate_materialization",
        },
        "zero_eligible_neighbors": {"eligible_neighbors": 0, "full_neighborhood_minimal": False},
        "candidate_relative_degradation": {
            "evidence": "declared rates; no observations",
            "original_rate": original,
            "candidate_rate": candidate,
            "neighbor_rate": neighbor,
            "margin": margin,
            "degrades_relative_to_candidate": True,
            "preserves_relative_to_original": True,
            "establishes_minimality": False,
        },
        "failure_to_confirm": {
            "evidence": "declared difference interval; no observations",
            "neighbor_minus_original_interval": list(interval),
            "margin": margin,
            "preservation_confirmed": False,
            "loss_confirmed": False,
        },
        "provider_calls": 0,
        "native_probes": 0,
        "statistical_confirmation": False,
    }
