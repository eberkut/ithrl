"""Bounded discovery replay, fixed branch exclusions and structural selection."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from fractions import Fraction
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from ithrl.alternatives.search import (
    CandidateSelection,
    DiscoveryProposal,
    DiscoveryTrial,
    incomparable,
    next_proposal,
    proposal_refusal,
    screen_preservation,
    select_alternatives,
)
from ithrl.context import MAX_CONTEXT_NODES, content_digest
from ithrl.reduce.search import removal_candidates
from ithrl.statistics import BinomialSample


def _trial(
    proposal: DiscoveryProposal,
    status: Literal["accepted", "rejected", "invalid", "duplicate", "refused"] = "rejected",
) -> DiscoveryTrial:
    removed = tuple(sorted((*proposal.base_removals, *proposal.requested_removals)))
    screened = status in {"accepted", "rejected", "refused"}
    return DiscoveryTrial(
        proposal=proposal,
        status=status,
        effective_removals=removed,
        candidate_digest=content_digest(list(removed)),
        materialization_digest=content_digest({"removed": list(removed)}),
        block_id=f"block-{content_digest(proposal.model_dump(mode='json'))}" if screened else None,
        refusal="fixture-refusal" if status in {"invalid", "refused"} else None,
    )


def _run(
    catalog: tuple[str, ...], choose: Callable[[DiscoveryProposal, int], DiscoveryTrial]
) -> tuple[DiscoveryTrial, ...]:
    trials: list[DiscoveryTrial] = []
    while (proposal := next_proposal(catalog, tuple(trials))) is not None:
        trial = choose(proposal, len(trials))
        trials.append(trial)
        # Every accepted durable prefix resumes to the same next proposal.
        restored = tuple(
            DiscoveryTrial.model_validate_json(item.model_dump_json()) for item in trials
        )
        assert next_proposal(catalog, restored) == next_proposal(catalog, tuple(trials))
    return tuple(trials)


def _candidate(
    retained: tuple[str, ...],
    *,
    source: tuple[str, ...] = ("A", "B", "C", "D"),
    materialization: str | None = None,
) -> CandidateSelection:
    return CandidateSelection(
        retained_context_ids=retained,
        removed_context_ids=tuple(item for item in source if item not in retained),
        candidate_digest=content_digest({"retained": list(retained)}),
        materialization_digest=materialization or content_digest(list(retained)),
    )


@pytest.mark.parametrize("branch", [True, False, 1.0, "1"])
def test_persisted_proposal_rejects_coerced_branch_numbers(branch: Any) -> None:
    payload: dict[str, Any] = {
        "branch": branch,
        "base_removals": [],
        "requested_removals": ["A"],
        "phase": "chunk",
    }
    with pytest.raises(ValidationError):
        DiscoveryProposal.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("node_id", [True, 1, "", "A" * 257, "invalid/id"])
def test_persisted_proposal_uses_context_node_identity_constraints(node_id: Any) -> None:
    payload: dict[str, Any] = {
        "branch": 1,
        "base_removals": [],
        "requested_removals": [node_id],
        "phase": "chunk",
    }
    with pytest.raises(ValidationError):
        DiscoveryProposal.model_validate_json(json.dumps(payload))


def test_strict_search_models_reject_python_container_coercion() -> None:
    with pytest.raises(ValidationError, match="valid tuple"):
        DiscoveryProposal.model_validate(
            {"branch": 1, "base_removals": (), "requested_removals": ["A"], "phase": "chunk"}
        )
    proposal = DiscoveryProposal(
        branch=1, base_removals=(), requested_removals=("A",), phase="chunk"
    )
    assert DiscoveryProposal.model_validate_json(proposal.model_dump_json()) == proposal


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"base_removals": ["B", "B"]}, "node IDs must be unique"),
        ({"requested_removals": ["A", "A"]}, "node IDs must be unique"),
        ({"base_removals": ["A"]}, "previously retained nodes"),
        ({"phase": "pivot"}, "first discovery branch has no pivot or anchor"),
        ({"pivot": "B"}, "first discovery branch has no pivot or anchor"),
        ({"anchor": "B"}, "first discovery branch has no pivot or anchor"),
        ({"branch": 2, "pivot": "B"}, "distinct pivot and anchor"),
        ({"branch": 2, "pivot": "B", "anchor": "B"}, "distinct pivot and anchor"),
        (
            {"branch": 2, "phase": "pivot", "pivot": "B", "anchor": "C"},
            "pivot must be removed directly from the original",
        ),
        ({"branch": 2, "pivot": "B", "anchor": "A"}, "retain their fixed anchor"),
    ],
)
def test_serialized_proposals_refuse_inconsistent_branches_and_partitions(
    changes: dict[str, Any], message: str
) -> None:
    valid = DiscoveryProposal(branch=1, base_removals=(), requested_removals=("A",), phase="chunk")
    assert DiscoveryProposal.model_validate_json(valid.model_dump_json()) == valid
    payload = {**valid.model_dump(mode="json"), **changes}
    with pytest.raises(ValidationError, match=message):
        DiscoveryProposal.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"effective_removals": ["A", "A"]}, "effective removal IDs must be unique"),
        ({"block_id": None}, "candidate and block identities"),
        ({"candidate_digest": None}, "candidate and block identities"),
        ({"materialization_digest": None}, "candidate and block identities"),
        ({"effective_removals": ["B"]}, "retain every requested removal"),
        ({"refusal": "bounded-refusal"}, "completed screen cannot carry a refusal"),
        ({"status": "invalid", "refusal": "bounded-refusal"}, "cannot consume sampling blocks"),
        ({"status": "duplicate"}, "cannot consume sampling blocks"),
        ({"status": "invalid", "block_id": None}, "require a content-safe reason"),
        ({"status": "refused"}, "require a content-safe reason"),
    ],
)
def test_serialized_trial_statuses_bind_sampling_and_normalized_closure(
    changes: dict[str, Any], message: str
) -> None:
    proposal = DiscoveryProposal(
        branch=1, base_removals=(), requested_removals=("A",), phase="chunk"
    )
    valid = _trial(proposal, "accepted")
    assert DiscoveryTrial.model_validate_json(valid.model_dump_json()) == valid
    payload = {**valid.model_dump(mode="json"), **changes}
    with pytest.raises(ValidationError, match=message):
        DiscoveryTrial.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("field", ["removed_context_ids", "retained_context_ids"])
def test_serialized_selection_refuses_duplicate_partition_nodes(field: str) -> None:
    valid = _candidate(("A", "B"))
    payload = valid.model_dump(mode="json")
    payload[field].append(payload[field][0])
    with pytest.raises(ValidationError, match="disjoint unique context partitions"):
        CandidateSelection.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (DiscoveryProposal, "base_removals"),
        (DiscoveryProposal, "requested_removals"),
        (DiscoveryTrial, "effective_removals"),
        (CandidateSelection, "removed_context_ids"),
        (CandidateSelection, "retained_context_ids"),
    ],
)
def test_all_persisted_context_partitions_are_bounded(model: Any, field: str) -> None:
    proposal = DiscoveryProposal(
        branch=1, base_removals=(), requested_removals=("A",), phase="chunk"
    )
    if model is DiscoveryProposal:
        payload = proposal.model_dump(mode="json")
    elif model is DiscoveryTrial:
        payload = _trial(proposal).model_dump(mode="json")
    else:
        payload = _candidate(("A",)).model_dump(mode="json")
    payload[field] = [f"node-{index}" for index in range(MAX_CONTEXT_NODES + 1)]
    with pytest.raises(ValidationError, match=f"at most {MAX_CONTEXT_NODES} items"):
        model.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("margin", [0.0, 0.1, 1 / 3, 0.5])
def test_exploratory_screen_uses_the_exact_existing_point_rate_boundary(margin: float) -> None:
    for candidate in range(4):
        for original in range(4):
            assert screen_preservation(
                BinomialSample(candidate, 3), BinomialSample(original, 3), margin=margin
            ) == (Fraction(candidate - original, 3) >= -Fraction(str(margin)))
    assert screen_preservation(BinomialSample(0, 3), BinomialSample(1, 3), margin=1 / 3) is False


def test_exploratory_screen_refuses_oversampling_and_leaves_partial_evidence_unclassified() -> None:
    assert screen_preservation(BinomialSample(1, 2), BinomialSample(2, 3), margin=0.1) is None
    with pytest.raises(ValueError, match="three-observation targets"):
        screen_preservation(BinomialSample(1, 4), BinomialSample(2, 3), margin=0.1)


@pytest.mark.parametrize("margin", [True, -0.1, 1.0, float("nan"), float("inf")])
def test_exploratory_screen_checks_its_margin_even_when_counts_are_partial(margin: Any) -> None:
    with pytest.raises(ValueError, match="screening margin"):
        screen_preservation(BinomialSample(0, 0), BinomialSample(0, 0), margin=margin)


def test_first_branch_reuses_the_existing_coarse_proposal_order() -> None:
    catalog = ("A", "B", "C", "D", "E", "F", "G", "H")
    expected = removal_candidates(catalog)
    step = next(expected)
    trials: tuple[DiscoveryTrial, ...] = ()
    for _ in range(4):
        proposal = next_proposal(catalog, trials)
        assert proposal is not None
        assert (
            frozenset(proposal.base_removals),
            proposal.requested_removals,
            proposal.phase,
        ) == step
        trials = (*trials, _trial(proposal))
        step = expected.send(step[0])
    assert next_proposal(catalog, trials) is None


def test_sampled_ceiling_is_four_per_branch_and_pivot_counts_as_one_screen() -> None:
    def choose(proposal: DiscoveryProposal, index: int) -> DiscoveryTrial:
        return _trial(proposal, "accepted" if index >= 3 else "rejected")

    trials = _run(tuple("ABCDEFGH"), choose)
    assert len(trials) == 8
    assert Counter(item.proposal.branch for item in trials) == {1: 4, 2: 4}
    pivot = trials[4].proposal
    assert pivot.phase == "pivot"
    assert pivot.base_removals == ()
    assert pivot.requested_removals == ("A",)
    assert pivot.pivot == "A"
    assert pivot.anchor == "C"
    assert all(item.proposal.excluded_ids == ("C",) for item in trials[4:])
    assert all("C" not in item.effective_removals for item in trials[4:])
    # Only one anchor is frozen: D, also removed in branch one, may be removed again.
    assert "D" in trials[-1].effective_removals


@pytest.mark.parametrize("status", ["invalid", "duplicate"])
def test_examined_ceiling_counts_pure_refusals_and_duplicates_without_sampling(
    status: Literal["invalid", "duplicate"],
) -> None:
    catalog = tuple(f"node-{index}" for index in range(64))
    trials = _run(catalog, lambda proposal, _index: _trial(proposal, status))
    assert len(trials) == 32
    assert not any(item.sampled for item in trials)


@pytest.mark.parametrize("status", ["rejected", "invalid", "duplicate", "refused"])
def test_unsuccessful_forced_pivot_ends_second_branch_without_replacement(
    status: Literal["rejected", "invalid", "duplicate", "refused"],
) -> None:
    def choose(proposal: DiscoveryProposal, index: int) -> DiscoveryTrial:
        return _trial(
            proposal, status if proposal.branch == 2 else "accepted" if index == 3 else "rejected"
        )

    trials = _run(tuple("ABCDEFGH"), choose)
    assert len(trials) == 5
    assert trials[-1].proposal.phase == "pivot"
    assert trials[-1].status == status


def test_unsafe_pivot_closure_is_refused_before_sampling() -> None:
    proposal = DiscoveryProposal(
        branch=2, base_removals=(), requested_removals=("B",), phase="pivot", pivot="B", anchor="A"
    )
    assert proposal_refusal(proposal, ("B",)) is None
    assert proposal_refusal(proposal, ("A", "B")) == "branch-anchor-removed"
    with pytest.raises(ValidationError, match="cannot remove its retained anchor"):
        DiscoveryTrial(
            proposal=proposal,
            status="accepted",
            effective_removals=("A", "B"),
            candidate_digest="a" * 64,
            materialization_digest="b" * 64,
            block_id="block",
        )


@pytest.mark.parametrize("catalog", [(), ("A",)])
def test_empty_or_fully_removed_catalog_cannot_invent_a_second_pivot(
    catalog: tuple[str, ...],
) -> None:
    trials = _run(catalog, lambda proposal, _index: _trial(proposal, "accepted"))
    assert all(item.proposal.branch == 1 for item in trials)


def test_refused_sampling_stops_the_search_instead_of_redrawing_a_screen() -> None:
    trials = _run(tuple("ABC"), lambda proposal, _index: _trial(proposal, "refused"))
    assert len(trials) == 1
    assert trials[0].sampled


def test_replay_rejects_foreign_or_post_terminal_trials() -> None:
    catalog = tuple("ABC")
    proposal = next_proposal(catalog, ())
    assert proposal is not None
    changed = proposal.model_dump()
    changed["requested_removals"] = ("C",)
    foreign = _trial(DiscoveryProposal.model_validate(changed))
    with pytest.raises(ValueError, match="differs from the frozen proposal order"):
        next_proposal(catalog, (foreign,))
    terminal = _trial(proposal, "refused")
    with pytest.raises(ValueError, match="differs from the frozen proposal order"):
        next_proposal(catalog, (terminal, terminal))


@pytest.mark.parametrize(
    "parameters",
    [
        {"max_examined": True},
        {"max_examined": 0},
        {"max_examined": 33},
        {"max_screens_per_branch": False},
        {"max_screens_per_branch": 0},
        {"max_screens_per_branch": 5},
    ],
)
def test_search_refuses_unbounded_or_invalid_ceiling_parameters(parameters: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="ceiling"):
        next_proposal(("A",), (), **parameters)


def test_search_refuses_duplicate_catalog_and_history_over_the_examined_ceiling() -> None:
    with pytest.raises(ValueError, match="unique roots"):
        next_proposal(("A", "A"), ())
    proposal = next_proposal(("A",), ())
    assert proposal is not None
    with pytest.raises(ValueError, match="examined proposal ceiling"):
        next_proposal(("A",), (_trial(proposal), _trial(proposal)), max_examined=1)


def test_catalog_and_selection_admit_the_source_size_limit_and_refuse_one_beyond(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ithrl.alternatives.search.MAX_CONTEXT_NODES", 2)
    assert next_proposal(("A", "B"), ()) is not None
    assert select_alternatives((), source_order=("A", "B")) == ()
    with pytest.raises(ValueError, match="bounded unique roots"):
        next_proposal(("A", "B", "C"), ())
    with pytest.raises(ValueError, match="bounded candidates and a unique source order"):
        select_alternatives((), source_order=("A", "B", "C"))


def test_structural_selection_prefers_two_incomparable_contexts_and_is_order_independent() -> None:
    first, second, superset = _candidate(("A",)), _candidate(("B",)), _candidate(("A", "B"))
    source = tuple("ABCD")
    expected = (first, second)
    assert select_alternatives((superset, second, first), source_order=source) == expected
    assert select_alternatives((first, superset, second), source_order=source) == expected
    assert incomparable(first, second)
    assert not incomparable(first, superset)


def test_selection_can_find_a_pair_even_when_the_smallest_context_has_no_partner() -> None:
    shared = _candidate(("A",))
    left, right = _candidate(("A", "B")), _candidate(("A", "C"))
    assert select_alternatives((shared, right, left), source_order=tuple("ABCD")) == (left, right)


def test_equal_materializations_are_not_alternatives_and_one_selection_is_truthful() -> None:
    first = _candidate(("A",))
    second = _candidate(("B",), materialization=first.materialization_digest)
    assert not incomparable(first, second)
    assert select_alternatives((first, second), source_order=tuple("ABCD")) == (first,)
    assert select_alternatives((), source_order=tuple("ABCD")) == ()


def test_selection_refuses_foreign_or_inconsistent_source_partitions() -> None:
    with pytest.raises(ValueError, match="same immutable source"):
        select_alternatives((_candidate(("A",)),), source_order=tuple("ABCDE"))
    with pytest.raises(ValueError, match="bounded candidates and a unique source order"):
        select_alternatives((), source_order=("A", "A"))
    with pytest.raises(ValidationError, match="disjoint unique context partitions"):
        CandidateSelection(
            removed_context_ids=("A",),
            retained_context_ids=("A",),
            candidate_digest="a" * 64,
            materialization_digest="b" * 64,
        )
