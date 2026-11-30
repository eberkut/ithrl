from __future__ import annotations

import pytest
from pydantic import ValidationError

from ithrl.behavior import (
    BehaviorObservation,
    FinalResponseTarget,
    ShellAction,
    ShellActionTarget,
)
from ithrl.context import ContextGraph, SourceRecordSelector
from ithrl.decisions import (
    DecisionCaseFacts,
    DecisionDraft,
    DecisionEvidence,
    DecisionSelector,
    DecisionSummary,
    TargetCandidate,
)


@pytest.fixture
def draft() -> DecisionDraft:
    return DecisionDraft(
        case=DecisionCaseFacts(adapter="fixture", adapter_version="1", source_schema="fixture-v1"),
        selector=DecisionSelector(
            harness="fixture",
            session_id="session",
            turn_id="turn",
            kind="assistant-message",
            native_id="message",
            source="source/session.jsonl",
            context_before_line=1,
            record=SourceRecordSelector(line=1, identity_key="id", identity_value="message"),
            record_digest="a" * 64,
        ),
        observed_at="2026-01-01T00:00:00Z",
        observation=BehaviorObservation(
            final_response="Recorded response.",
            shell_actions=(ShellAction(tool_name="shell", command="pwd"),),
        ),
        targets=(
            TargetCandidate(
                ordinal=1,
                target=FinalResponseTarget(text_equals="Recorded response."),
                evidence_support="supported",
                experimental_support="unvalidated",
            ),
            TargetCandidate(
                ordinal=2,
                target=ShellActionTarget(tool_name_equals="shell", command_equals="pwd"),
                evidence_support="supported",
                experimental_support="unvalidated",
            ),
        ),
    )


@pytest.mark.parametrize("index", [0, 1], ids=["final-response", "shell-action"])
def test_selection_preserves_the_declared_target_and_observation(
    draft: DecisionDraft, index: int
) -> None:
    candidate = draft.targets[index]
    selected = draft.select(candidate.target_id, context=ContextGraph(nodes=()))

    assert selected.evidence.selected_target == candidate.target
    assert selected.evidence.observation == draft.observation
    assert selected.evidence.targets == draft.targets
    summary = draft.summarize()
    assert tuple(target.target_id for target in summary.targets) == tuple(
        target.target_id for target in draft.targets
    )
    assert "Recorded response." not in summary.model_dump_json()


def test_summary_rejects_duplicate_target_identifiers(draft: DecisionDraft) -> None:
    payload = draft.summarize().model_dump(mode="python")
    payload["targets"] = (payload["targets"][0], payload["targets"][0])

    with pytest.raises(ValidationError, match="duplicate targets"):
        DecisionSummary.model_validate(payload)


@pytest.mark.parametrize("contract", [DecisionDraft, DecisionEvidence])
@pytest.mark.parametrize("same_kind", [False, True], ids=["different-kinds", "same-kind"])
def test_decision_rejects_duplicate_ordinals(
    draft: DecisionDraft, contract: type[DecisionDraft] | type[DecisionEvidence], same_kind: bool
) -> None:
    selected = draft.select(draft.targets[0].target_id, context=ContextGraph(nodes=()))
    payload = (draft if contract is DecisionDraft else selected.evidence).model_dump(mode="python")
    if same_kind:
        payload["targets"] = (payload["targets"][0], payload["targets"][0])
    else:
        payload["targets"][1]["ordinal"] = 1

    with pytest.raises(ValidationError, match="duplicate target ordinals"):
        contract.model_validate(payload)


def test_selection_refuses_an_unavailable_target(draft: DecisionDraft) -> None:
    with pytest.raises(ValidationError, match="selected_target_id is not available"):
        draft.select("target-final-response-3", context=ContextGraph(nodes=()))


@pytest.mark.parametrize("contract", [DecisionDraft, DecisionEvidence])
@pytest.mark.parametrize("missing_behavior", ["final-response", "shell-action"])
def test_every_declared_target_must_match_the_recorded_observation(
    draft: DecisionDraft,
    contract: type[DecisionDraft] | type[DecisionEvidence],
    missing_behavior: str,
) -> None:
    selected = draft.select(draft.targets[0].target_id, context=ContextGraph(nodes=()))
    payload = (draft if contract is DecisionDraft else selected.evidence).model_dump(mode="python")
    if missing_behavior == "final-response":
        payload["observation"]["final_response"] = "Different response."
    else:
        payload["observation"]["shell_actions"] = ()

    with pytest.raises(ValidationError, match="targets must match the observed behavior"):
        contract.model_validate(payload)
