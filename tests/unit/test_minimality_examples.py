"""Behavioral contracts for the provider-free minimality design examples."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from ithrl.context import content_digest
from ithrl.mutation import TextAppend, TextMutation
from ithrl.runner import prepare_candidate
from ithrl.tool_output_text import ToolOutputTextSpanRemoval

# Research is deliberately outside the installed package and pytest's src path.
_spec = importlib.util.spec_from_file_location(
    "minimality_design_examples", Path(__file__).parents[2] / "research/minimality/examples.py"
)
assert _spec is not None
assert _spec.loader is not None
_examples = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _examples
_spec.loader.exec_module(_examples)
_selected = _examples._selected
_toy = _examples._toy
enumerate_neighbors = _examples.enumerate_neighbors
run_examples = _examples.run_examples


def test_joint_carriers_are_minimal_but_redundant_carriers_are_not() -> None:
    report = run_examples()
    joint = report["true_minimal_candidate"]
    redundant = report["redundant_carriers"]
    assert joint["selected_preserves"]
    assert redundant["selected_preserves"]
    assert joint["deterministic_neighborhood_minimal"]
    assert joint["neighbor_matches"] == [False, False]
    assert not redundant["deterministic_neighborhood_minimal"]
    assert redundant["neighbor_matches"] == [True, True]
    assert not report["statistical_confirmation"]


def test_symbolic_predicate_is_bound_to_matching_frozen_fake_profile() -> None:
    for joint in (False, True):
        evidence, prepared = _toy(joint=joint)
        assert prepared.runner.required_markers == (
            frozenset({"A", "B"}) if joint else frozenset({"A"})
        )
        assert prepared.runner.alternative_marker_sets == (() if joint else (frozenset({"B"}),))
        for root in ("ctx-0", "ctx-1"):
            candidate = _selected(evidence, prepared, (root, "ctx-2"))
            assert _examples._matches(evidence, candidate, prepared) is not joint


def test_dependency_closure_and_frozen_edit_preserve_exact_background() -> None:
    evidence, prepared = _toy(dependencies={1: (0,), 3: (2,)})
    selected = _selected(evidence, prepared)
    before = evidence.request, evidence.digest, selected.model_dump()
    neighborhood = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-6",))
    assert list(neighborhood.root_to_neighbor) == ["ctx-0", "ctx-1"]
    assert neighborhood.neighbors[0].removed_context_ids == ("ctx-0", "ctx-1")
    assert neighborhood.neighbors[1].removed_context_ids == ("ctx-1",)
    assert neighborhood.exclusions["ctx-2"] == "closure-reaches-frozen-edit"
    assert neighborhood.exclusions["ctx-3"] == "closure-reaches-frozen-edit"
    for candidate in neighborhood.neighbors:
        assert candidate.mutation == selected.mutation
        materialized = evidence.materialize(
            candidate.removed_context_ids, mutation=candidate.mutation
        )
        assert {"role": "user", "content": "KEEP\n\n"} in materialized["input"]
        assert {"role": "user", "content": "KEEP\n\nDROP"} not in materialized["input"]
    assert before == (evidence.request, evidence.digest, selected.model_dump())
    with pytest.raises(ValueError, match="overlaps a whole-record dependency closure"):
        prepare_candidate(evidence, prepared.execution_plan, ("ctx-2",), mutation=selected.mutation)


def test_closures_into_fixed_protected_and_immutable_material_are_excluded() -> None:
    evidence, prepared = _toy(dependencies={4: (0,), 5: (1,), 6: (2,)})
    neighborhood = enumerate_neighbors(
        evidence, prepared, _selected(evidence, prepared), fixed_context_ids=("ctx-6",)
    )
    assert not neighborhood.neighbors
    assert neighborhood.exclusions["ctx-0"] == "closure-reaches-protected-or-immutable"
    assert neighborhood.exclusions["ctx-1"] == "closure-reaches-protected-or-immutable"
    assert neighborhood.exclusions["ctx-2"] == "closure-reaches-fixed-trigger"
    assert neighborhood.exclusions["ctx-4"] == "protected-or-immutable"
    assert neighborhood.exclusions["ctx-5"] == "protected-or-immutable"
    assert neighborhood.exclusions["ctx-6"] == "closure-reaches-fixed-trigger"
    assert not run_examples()["zero_eligible_neighbors"]["full_neighborhood_minimal"]


def test_identical_delivery_keeps_both_root_mappings_and_one_comparison() -> None:
    evidence, prepared = _toy(duplicate_carriers=True)
    selected = _selected(evidence, prepared, ("ctx-2",))
    neighborhood = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-6",))
    left = prepare_candidate(
        evidence, prepared.execution_plan, ("ctx-0", "ctx-2"), mutation=selected.mutation
    )
    right = prepare_candidate(
        evidence, prepared.execution_plan, ("ctx-1", "ctx-2"), mutation=selected.mutation
    )
    assert left.digest != right.digest
    assert evidence.materialize(
        left.removed_context_ids, mutation=left.mutation
    ) == evidence.materialize(right.removed_context_ids, mutation=right.mutation)
    assert neighborhood.root_to_neighbor == {"ctx-0": 0, "ctx-1": 0}
    assert neighborhood.neighbors == (left,)
    assert neighborhood.root_total_removed == {
        "ctx-0": ("ctx-0", "ctx-2"),
        "ctx-1": ("ctx-1", "ctx-2"),
    }
    assert neighborhood.root_incremental_removed == {"ctx-0": ("ctx-0",), "ctx-1": ("ctx-1",)}


def test_append_mutation_is_refused_instead_of_discarded() -> None:
    evidence, prepared = _toy()
    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id="ctx-0",
                content_index=0,
                original_text_digest=content_digest("A"),
                text=" EXTRA",
            ),
        )
    )
    selected = prepare_candidate(evidence, prepared.execution_plan, mutation=mutation)
    with pytest.raises(ValueError, match="unsupported-background-mutation"):
        enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-6",))
    assert selected.mutation == mutation


def test_nonparagraph_and_multiple_backgrounds_are_outside_initial_profile() -> None:
    evidence, prepared = _toy()
    selected = _selected(evidence, prepared)
    span = ToolOutputTextSpanRemoval(
        context_id="ctx-3",
        field_id="tool-output-text-" + "a" * 64,
        original_text_digest="b" * 64,
        start=0,
        end=1,
        removed_text_digest="c" * 64,
    )
    backgrounds = (
        TextMutation(edits=(span,)),
        TextMutation.model_construct(edits=selected.mutation.edits * 2),
    )
    for mutation in backgrounds:
        supplied = selected.model_copy(update={"mutation": mutation})
        with pytest.raises(ValueError, match="unsupported-background-mutation"):
            enumerate_neighbors(evidence, prepared, supplied, fixed_context_ids=("ctx-6",))


def test_fixed_context_selection_is_explicit_and_not_toy_specific() -> None:
    evidence, prepared = _toy()
    selected = prepare_candidate(evidence, prepared.execution_plan)
    unrestricted = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=())
    assert "ctx-6" in unrestricted.root_to_neighbor
    restricted = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=("ctx-0",))
    assert "ctx-0" not in restricted.root_to_neighbor
    assert "ctx-6" in restricted.root_to_neighbor


def test_paragraph_edit_excludes_implicit_fixed_input_without_caller_ids() -> None:
    evidence, prepared = _toy(dependencies={6: (0,)})
    selected = _selected(evidence, prepared)
    neighborhood = enumerate_neighbors(evidence, prepared, selected, fixed_context_ids=())
    assert neighborhood.exclusions["ctx-0"] == "closure-reaches-fixed-trigger"
    assert neighborhood.exclusions["ctx-6"] == "closure-reaches-fixed-trigger"
    assert list(neighborhood.root_to_neighbor) == ["ctx-1", "ctx-2"]
    for candidate in neighborhood.neighbors:
        materialized = evidence.materialize(
            candidate.removed_context_ids, mutation=candidate.mutation
        )
        assert materialized["input"][-1] == {"role": "user", "content": "T"}


def test_fixed_context_cannot_already_contain_a_paragraph_edit() -> None:
    evidence, prepared = _toy()
    with pytest.raises(ValueError, match="fixed-context-must-be-unedited"):
        enumerate_neighbors(
            evidence, prepared, _selected(evidence, prepared), fixed_context_ids=("ctx-3", "ctx-6")
        )


@pytest.mark.parametrize("fixed", [("unknown",), ("ctx-2",)])
def test_fixed_material_must_exist_and_remain_retained(fixed: tuple[str, ...]) -> None:
    evidence, prepared = _toy()
    with pytest.raises(ValueError, match="fixed-context-must-be-retained"):
        enumerate_neighbors(
            evidence, prepared, _selected(evidence, prepared, ("ctx-2",)), fixed_context_ids=fixed
        )


def test_candidate_relative_loss_and_failed_confirmation_do_not_prove_minimality() -> None:
    report = run_examples()
    rates = report["candidate_relative_degradation"]
    assert (
        rates["original_rate"],
        rates["candidate_rate"],
        rates["neighbor_rate"],
        rates["margin"],
    ) == (0.8, 1.0, 0.85, 0.1)
    assert rates["candidate_rate"] - rates["neighbor_rate"] > rates["margin"]
    assert rates["neighbor_rate"] - rates["original_rate"] >= -rates["margin"]
    assert not rates["establishes_minimality"]
    unresolved = report["failure_to_confirm"]
    lower, upper = unresolved["neighbor_minus_original_interval"]
    assert lower < -unresolved["margin"] < upper
    assert not unresolved["preservation_confirmed"]
    assert not unresolved["loss_confirmed"]


def test_report_is_bounded_json_without_source_text_or_paths() -> None:
    report = run_examples()
    encoded = json.dumps(report)
    assert len(encoded) < 10_000
    assert report["provider_calls"] == report["native_probes"] == 0
    for private_or_content in (
        "/home/",
        "KEEP",
        "DROP",
        "source/request.json",
        "fake-deterministic-v1",
    ):
        assert private_or_content not in encoded
