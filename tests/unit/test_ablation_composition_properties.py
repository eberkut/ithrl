"""Bounded, provider-free composition checks against independent generated expectations."""

from __future__ import annotations

import copy
from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaptureFacts, CaseEvidence, CaseManifest, ProvenanceFacts, ReplayFacts
from ithrl.comparison.preparation import ComparisonPreparationSettings, prepare_ablation
from ithrl.context import ContextGraph, ContextNode, JsonObject, JsonValue, content_digest
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    StructuralOracleConfig,
)
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.preparation import PreparationError
from ithrl.text_sections import TextSectionRemoval
from ithrl.workflow import PreparedExperiment, prepare_experiment


@dataclass(frozen=True)
class RemovalGraph:
    parents: tuple[tuple[int, ...], ...]
    prior: frozenset[int]
    additional: frozenset[int]

    def expected(self, requested: frozenset[int]) -> frozenset[int]:
        # Independent topological ancestor calculation, without production closure/indexes.
        ancestors: list[set[int]] = []
        for index, parents in enumerate(self.parents):
            ancestors.append({index}.union(*(ancestors[parent] for parent in parents)))
        return frozenset(index for index, lineage in enumerate(ancestors) if lineage & requested)


@st.composite
def removal_graphs(draw: st.DrawFn) -> RemovalGraph:
    # Each block has a root and zero to two required dependants. Cross-block edges
    # add diamonds and transitive dependencies without cycles or native protocols.
    sizes = draw(st.lists(st.integers(1, 3), min_size=2, max_size=4))
    parents: list[tuple[int, ...]] = []
    for size in sizes:
        root = len(parents)
        for offset in range(size):
            index = len(parents)
            preceding = draw(st.sets(st.integers(0, index - 1), max_size=3)) if index else set()
            if offset:
                preceding.add(root)
            parents.append(tuple(sorted(preceding)))
    count = len(parents)
    prior = draw(st.frozensets(st.integers(1, count - 1), min_size=1))
    graph = RemovalGraph(tuple(parents), prior, frozenset())
    available = sorted(set(range(count)) - graph.expected(prior))
    additional = draw(st.frozensets(st.sampled_from(available), min_size=1))
    return RemovalGraph(tuple(parents), prior, additional)


def _settings() -> ComparisonPreparationSettings:
    return ComparisonPreparationSettings.model_validate(
        {
            "calibration": {
                "reference": {"required_valid": 1, "max_attempts": 1},
                "candidate": {"required_valid": 1, "max_attempts": 1},
                "positive_minimum_matches": 1,
                "negative_maximum_matches": 0,
            },
            "confirmation": {
                "reference": {"required_valid": 7, "max_attempts": 7},
                "candidate": {"required_valid": 7, "max_attempts": 7},
                "alpha": 0.05,
            },
            "minimum_effect": 0.1,
            "seed": 9,
            "freshness_seconds": 3600,
            "limits": {
                "max_provider_calls": 0,
                "max_wall_time_seconds": 100,
                "attempt_timeout_seconds": 1,
            },
        }
    )


def _evidence(
    texts: tuple[str, ...],
    parents: tuple[tuple[int, ...], ...],
    *,
    unsafe: tuple[int, str] | None = None,
) -> tuple[CaseEvidence, PreparedExperiment, JsonObject]:
    items: list[JsonValue] = [
        {"role": "user", "content": text, "marker": index} for index, text in enumerate(texts)
    ]
    request: JsonObject = {"model": "fake-deterministic-v1", "input": items}
    nodes = tuple(
        ContextNode(
            id=f"ctx-{index}",
            kind="message",
            path=f"/input/{index}",
            mutable=index != len(items) - 1 and unsafe != (index, "frozen"),
            protected=index == len(items) - 1 or unsafe == (index, "protected"),
            depends_on=tuple(f"ctx-{parent}" for parent in parents[index]),
            source="source/request.json",
            digest=content_digest(item),
        )
        for index, item in enumerate(items)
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
        context=ContextGraph(nodes=nodes),
        default_experiment="",
    )
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(text_equals="BLUE"),
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(required_markers=("KEEP",), final_text="BLUE"),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    return evidence, prepared, request


def _snapshot(evidence: CaseEvidence, prepared: PreparedExperiment) -> tuple[object, ...]:
    return (
        evidence.digest,
        evidence.request,
        evidence.context.model_dump(),
        evidence.manifest.model_dump(),
        prepared.experiment.model_dump(),
        prepared.execution_plan.model_dump(),
    )


def _ids(indexes: frozenset[int], offset: int = 0) -> tuple[str, ...]:
    return tuple(f"ctx-{index + offset}" for index in sorted(indexes))


@settings(max_examples=60, deadline=1000)
@given(graph=removal_graphs())
def test_grouped_closure_matches_repeated_expansion(graph: RemovalGraph) -> None:
    # The first prerequisite owns the group. Reaching a child can pull its siblings in.
    owners = {i: parents[0] for i, parents in enumerate(graph.parents) if parents}
    expected = graph.prior
    while True:
        expanded = graph.expected(expected | {owners[i] for i in expected if i in owners})
        if expanded == expected:
            break
        expected = expanded
    texts = (*(f"record-{i}" for i in range(len(graph.parents))), "TRIGGER")
    evidence, _, _ = _evidence(texts, (*graph.parents, ()))
    charges: list[int] = []
    actual = evidence.context.dependency_closure(
        _ids(graph.prior),
        removal_owners={f"ctx-{i}": f"ctx-{owner}" for i, owner in owners.items()},
        charge=charges.append,
    )
    assert actual == frozenset(_ids(expected))
    edges = sum(parent in expected for parents in graph.parents for parent in parents)
    assert sum(charges) == len(expected) + edges + len(expected.intersection(owners))


@settings(max_examples=60, deadline=1000)
@given(graph=removal_graphs())
def test_additional_dependency_closure_preserves_the_frozen_reference(graph: RemovalGraph) -> None:
    # The edited field is independent; the generated blocks follow it.
    texts = ("KEEP\n\nOLD\n\nEND", *(f"record-{i}" for i in range(len(graph.parents))), "TRIGGER")
    parents = ((), *(tuple(parent + 1 for parent in ps) for ps in graph.parents), ())
    evidence, prepared, request = _evidence(texts, parents)
    before = _snapshot(evidence, prepared)
    original_request = copy.deepcopy(request)
    original_items = original_request["input"]
    assert isinstance(original_items, list)
    catalog = next(c for c in evidence.text_sections() if c.context_id == "ctx-0")
    baseline = ContextSelection(
        removed_context_ids=_ids(graph.prior, 1),
        mutation=TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),)),
    )
    additional = ContextSelection(removed_context_ids=_ids(graph.additional, 1))
    selection_before = baseline.model_dump(), additional.model_dump()

    result = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        _settings(),
        baseline=baseline,
        removal=additional,
        mode="proposal",
    )

    prior = graph.expected(graph.prior)
    combined = graph.expected(graph.prior | graph.additional)
    assert result.configuration.reference.removed_context_ids == _ids(prior, 1)
    assert result.configuration.candidate.removed_context_ids == _ids(combined, 1)
    assert result.report["effective_additional_removals"] == list(_ids(combined - prior, 1))
    assert result.configuration.reference.mutation == baseline.mutation
    assert result.configuration.candidate.mutation == baseline.mutation
    for arm, removed in ((result.binding.reference, prior), (result.binding.candidate, combined)):
        expected_items: list[JsonValue] = [
            {"role": "user", "content": "KEEP\n\nEND", "marker": 0},
            *[item for i, item in enumerate(original_items[1:-1]) if i not in removed],
            original_items[-1],
        ]
        assert evidence.materialize(arm.removed_context_ids, mutation=arm.mutation) == {
            "model": original_request["model"],
            "input": expected_items,
        }
    assert _snapshot(evidence, prepared) == before
    assert request == original_request
    assert (baseline.model_dump(), additional.model_dump()) == selection_before


@st.composite
def paragraph_selections(draw: st.DrawFn) -> tuple[tuple[str, ...], frozenset[int], frozenset[int]]:
    newline = draw(st.sampled_from(("\n", "\r\n", "\r")))
    count = draw(st.integers(2, 6))
    parts = []
    if draw(st.booleans()):
        parts.append(" \t" + newline)
    for index in range(count):
        lines = draw(
            st.lists(
                st.text(alphabet="Aé🙂後e\u0301\u00a0\u2028\u0085 \t", max_size=8),
                min_size=1,
                max_size=3,
            )
        )
        # Prefix every content line so ASCII whitespace cannot create another section.
        paragraph = newline.join(f"P{index}:{line}" for line in lines)
        if index < count - 1 or draw(st.booleans()):
            blanks = draw(st.lists(st.sampled_from(("", " ", "\t", " \t")), min_size=1, max_size=2))
            paragraph += newline + "".join(blank + newline for blank in blanks)
        parts.append(paragraph)
    old = draw(st.frozensets(st.integers(0, len(parts) - 1), min_size=1, max_size=len(parts) - 1))
    new = draw(st.frozensets(st.sampled_from(sorted(set(range(len(parts))) - old)), min_size=1))
    return tuple(parts), old, new


@settings(max_examples=60, deadline=1000)
@given(selection=paragraph_selections())
def test_section_union_keeps_exact_original_paragraphs_and_prior_omissions(
    selection: tuple[tuple[str, ...], frozenset[int], frozenset[int]],
) -> None:
    parts, old, new = selection
    evidence, prepared, request = _evidence(("OMIT", "".join(parts), "TRIGGER"), ((), (), ()))
    before = _snapshot(evidence, prepared)
    original_request = copy.deepcopy(request)
    catalog = next(c for c in evidence.text_sections() if c.context_id == "ctx-1")
    assert ["".join(parts)[s.start : s.end] for s in catalog.sections] == list(parts)
    baseline = ContextSelection(
        removed_context_ids=("ctx-0",),
        mutation=TextMutation(
            edits=(catalog.removal(tuple(catalog.sections[i].id for i in sorted(old))),)
        ),
    )
    additional = ContextSelection(
        mutation=TextMutation(
            edits=(catalog.removal(tuple(catalog.sections[i].id for i in sorted(new))),)
        )
    )
    selection_before = baseline.model_dump(), additional.model_dump()
    result = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        _settings(),
        baseline=baseline,
        removal=additional,
        mode="proposal",
    )
    assert result.configuration.reference == baseline
    candidate = result.configuration.candidate
    assert candidate.removed_context_ids == ("ctx-0",)
    edit = candidate.mutation.edits[0]
    assert isinstance(edit, TextSectionRemoval)
    assert edit.section_ids == tuple(catalog.sections[i].id for i in sorted(old | new))
    assert result.report["effective_additional_removals"] == []
    for arm, removed in ((result.binding.reference, old), (result.binding.candidate, old | new)):
        assert evidence.materialize(arm.removed_context_ids, mutation=arm.mutation) == {
            "model": "fake-deterministic-v1",
            "input": [
                {
                    "role": "user",
                    "content": "".join(p for i, p in enumerate(parts) if i not in removed),
                    "marker": 1,
                },
                {"role": "user", "content": "TRIGGER", "marker": 2},
            ],
        }
    assert _snapshot(evidence, prepared) == before
    assert request == original_request
    assert (baseline.model_dump(), additional.model_dump()) == selection_before


@settings(max_examples=60, deadline=1000)
@given(graph=removal_graphs(), protection=st.sampled_from(("protected", "frozen")), data=st.data())
def test_composition_fails_closed_when_additional_closure_reaches_fixed_material(
    graph: RemovalGraph, protection: str, data: st.DataObject
) -> None:
    prior = graph.expected(graph.prior)
    combined = graph.expected(graph.prior | graph.additional)
    unsafe = data.draw(st.sampled_from(sorted(combined - prior)))
    texts = (*(f"record-{i}" for i in range(len(graph.parents))), "TRIGGER")
    evidence, prepared, request = _evidence(
        texts, (*graph.parents, ()), unsafe=(unsafe, protection)
    )
    before = _snapshot(evidence, prepared)
    original_request = copy.deepcopy(request)
    baseline = ContextSelection(removed_context_ids=_ids(graph.prior))
    additional = ContextSelection(removed_context_ids=_ids(graph.additional))
    selection_before = baseline.model_dump(), additional.model_dump()
    with pytest.raises(PreparationError, match="comparison-preparation-contract-mismatch"):
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan,
            _settings(),
            baseline=baseline,
            removal=additional,
            mode="proposal",
        )
    assert _snapshot(evidence, prepared) == before
    assert request == original_request
    assert (baseline.model_dump(), additional.model_dump()) == selection_before
