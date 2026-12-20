from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ithrl.adapters import AdapterError, enumerate_decisions, parse_session
from ithrl.adapters.contracts import NativeSession
from ithrl.case import CaseEvidence, SourceArtifact
from ithrl.context import JsonObject, JsonValue, content_digest
from ithrl.decisions import DecisionEvidence
from ithrl.execution import (
    CapabilityProfile,
    ResolvedExecutionPlan,
    ResourceLimits,
    SafetyPolicy,
)
from ithrl.experiment import CodexReplayConfig, ExperimentDefinition
from ithrl.extraction import extract_decision
from ithrl.mutation import MutationError, TextAppend, TextMutation
from ithrl.runner import PreparedAttempt, prepare_candidate
from ithrl.runner.codex.materialize import (
    CodexMaterializationError,
    CodexMaterializationErrorCode,
    CodexTurnInput,
    _materialize_session,
    _turn_input,
    editable_codex_text,
    materialize_codex_attempt,
    validate_codex_materialization_identity,
    validate_codex_output_limit,
)
from ithrl.runner.codex.policy import CONTINUATION_INSTRUCTIONS

FIXTURES = Path(__file__).parents[3] / "fixtures"


def _evidence(tmp_path: Path) -> CaseEvidence:
    session = parse_session(FIXTURES / "codex-session" / "rollout.jsonl")
    decision = enumerate_decisions(session)[0]
    return extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()


def test_materialization_rejects_rebound_source_evidence(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path)
    attempt = _attempt(evidence)
    artifact = evidence.source_artifacts[0]
    evidence._source_artifacts = (
        SourceArtifact(path=artifact.path, media_type=artifact.media_type, content=b"{}"),
    )
    with pytest.raises(CodexMaterializationError) as refused:
        materialize_codex_attempt(attempt)
    assert refused.value.code is CodexMaterializationErrorCode.CHANGED_EVIDENCE


@pytest.mark.parametrize(
    "content", [[], [{"type": "input_image"}], [{"type": "input_text", "text": ""}]]
)
def test_direct_user_trigger_refuses_unsupported_or_empty_input(
    tmp_path: Path, content: JsonValue
) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_text().splitlines()
    ]
    records = [
        record
        for record in records
        if record["type"] != "response_item" or record["payload"].get("type") == "message"
    ]
    next(record for record in records if record["type"] == "response_item")["payload"][
        "content"
    ] = content
    evidence = _evidence_from_records(tmp_path, records)
    with pytest.raises(CodexMaterializationError) as refused:
        materialize_codex_attempt(_attempt(evidence))
    assert refused.value.code is CodexMaterializationErrorCode.UNSUPPORTED_CONTEXT


def _evidence_with_field(
    tmp_path: Path,
    *,
    record_type: str,
    field_name: str,
    value: object,
) -> CaseEvidence:
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = FIXTURES / "codex-session" / "rollout.jsonl"
    records = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
    record = next(item for item in records if item["type"] == record_type)
    record["payload"][field_name] = value
    return _evidence_from_records(tmp_path, records)


def _evidence_from_records(tmp_path: Path, records: list[dict[str, object]]) -> CaseEvidence:
    modified = tmp_path / "rollout.jsonl"
    modified.write_text(
        "".join(json.dumps(item, separators=(",", ":")) + "\n" for item in records),
        encoding="utf-8",
    )
    session = parse_session(modified)
    decision = enumerate_decisions(session)[0]
    return extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()


def _prior_tool_records(
    output: JsonValue, call_type: str = "function_call"
) -> list[dict[str, Any]]:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    records[5:5] = [
        {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:04.100Z",
            "payload": {
                "type": call_type,
                "id": "prior-tool-call-item",
                "call_id": "prior-tool-call",
                "name": "fixture_tool",
                "arguments" if call_type == "function_call" else "input": "fixture-input",
                "metadata": {"keep": [True, None]},
            },
        },
        {
            "type": "response_item",
            "timestamp": "2026-01-01T00:00:04.200Z",
            "payload": {
                "type": call_type + "_output",
                "id": "prior-tool-output-item",
                "call_id": "prior-tool-call",
                "output": output,
                "success": False,
                "metadata": {"keep": ["fixture", 1]},
            },
        },
    ]
    return records


@pytest.mark.parametrize("call_type", ["function_call", "custom_tool_call"])
@pytest.mark.parametrize("array_output", [False, True])
@pytest.mark.parametrize("remove_all", [False, True])
def test_tool_span_removal_preserves_exact_native_values(
    tmp_path: Path, call_type: str, array_output: bool, remove_all: bool
) -> None:
    text = '{"result":"Keep Ω e\u0301.\\nRemove \\"detail\\".\\r\\nEnd."}\r\n'
    assert json.loads(text)["result"].startswith("Keep Ω")
    output: JsonValue = (
        [
            {"type": "input_text", "text": "Unedited neighbor.", "opaque": [True]},
            {"type": "input_text", "text": text, "opaque": {"keep": None}},
        ]
        if array_output
        else text
    )
    records = _prior_tool_records(output, call_type)
    evidence = _evidence_from_records(tmp_path, records)
    original = _attempt(evidence)
    baseline = materialize_codex_attempt(original)
    before = evidence.digest, evidence.source_artifacts, (tmp_path / "rollout.jsonl").read_bytes()
    site = next(site for site in evidence.editable_tool_output_text() if site.original_text == text)
    field = next(
        field
        for field in evidence.tool_output_text_fields()
        if field.context_id == site.context_id and field.field_path == site.field_path
    )
    start, end = (0, len(text)) if remove_all else (text.index("Remove"), text.index("End"))
    edit = field.removal(text, start=start, end=end)
    result = materialize_codex_attempt(_with_mutation(original, TextMutation(edits=(edit,))))

    expected = json.loads(json.dumps(records[6]["payload"]))
    retained = text[:start] + text[end:]
    if array_output:
        expected["output"][1]["text"] = retained
        assert field.field_path == "/payload/output/1/text"
    else:
        expected["output"] = retained
        assert field.field_path == "/payload/output"
    history = tuple(
        expected
        if item.get("call_id") == "prior-tool-call" and item.get("type") == call_type + "_output"
        else item
        for item in baseline.history
    )
    assert result == replace(baseline, history=history)
    assert result.history[-1] == baseline.history[-1]
    assert (
        evidence.digest,
        evidence.source_artifacts,
        (tmp_path / "rollout.jsonl").read_bytes(),
    ) == before
    assert materialize_codex_attempt(original) == baseline
    if not remove_all:
        assert json.loads(retained)["result"].endswith("End.")


@pytest.mark.parametrize(
    "change",
    [
        "orphan",
        "duplicate-call",
        "duplicate-output",
        "wrong-call-kind",
        "late-call",
        "missing-name",
        "unsupported",
    ],
)
def test_tool_span_discovery_refuses_ambiguous_and_unsupported_prior_results(
    tmp_path: Path, change: str
) -> None:
    records = _prior_tool_records("Fixture prior output.")
    if change == "orphan":
        del records[5]
    elif change == "duplicate-call":
        records.insert(5, json.loads(json.dumps(records[5])))
        records[5]["payload"]["id"] = "duplicate-prior-call"
    elif change == "duplicate-output":
        records.insert(7, json.loads(json.dumps(records[6])))
        records[7]["payload"]["id"] = "duplicate-prior-output"
    elif change == "wrong-call-kind":
        records[5]["payload"]["type"] = "custom_tool_call"
    elif change == "late-call":
        records[5], records[6] = records[6], records[5]
    elif change == "missing-name":
        del records[5]["payload"]["name"]
    else:
        records[6]["payload"]["output"] = [
            {"type": "input_text", "text": "Fixture prior output."},
            {"type": "input_image", "image_url": "fixture-only"},
        ]
    if change in {"unsupported", "missing-name"}:
        evidence = _evidence_from_records(tmp_path, records)
        assert evidence.editable_tool_output_text() == ()
        assert evidence.tool_output_text_fields() == ()
    else:
        with pytest.raises(AdapterError):
            _evidence_from_records(tmp_path, records)


def test_tool_span_refuses_stale_bindings_and_removed_parent(tmp_path: Path) -> None:
    original = _attempt(_evidence_from_records(tmp_path, _prior_tool_records("A Ω\r\nB")))
    field = original.evidence.tool_output_text_fields()[0]
    site = original.evidence.editable_tool_output_text()[0]
    edit = field.removal(site.original_text, start=2, end=3)
    for key, value in (
        ("field_id", "tool-output-text-" + "0" * 64),
        ("original_text_digest", "0" * 64),
        ("removed_text_digest", "0" * 64),
        ("end", len(site.original_text) + 1),
        ("context_id", original.evidence.context.nodes[0].id),
    ):
        stale = edit.model_copy(update={key: value})
        with pytest.raises(MutationError):
            _with_mutation(original, TextMutation(edits=(stale,)))
    with pytest.raises(MutationError, match="whole-record dependency closure"):
        prepare_candidate(
            original.evidence,
            original.execution_plan,
            (field.context_id,),
            mutation=TextMutation(edits=(edit,)),
        )
    changed = _with_mutation(original, TextMutation(edits=(edit,)))
    object.__setattr__(
        changed,
        "candidate",
        changed.candidate.model_copy(update={"source_artifact_digests": ("0" * 64,)}),
    )
    with pytest.raises(CodexMaterializationError) as caught:
        materialize_codex_attempt(changed)
    assert caught.value.code is CodexMaterializationErrorCode.CHANGED_EVIDENCE


def test_tool_span_refuses_fixed_trigger_and_missing_retained_call(tmp_path: Path) -> None:
    records = _prior_tool_records("Fixture prior output.")
    original = _attempt(_evidence_from_records(tmp_path, records))
    evidence = original.evidence
    field = evidence.tool_output_text_fields()[0]
    site = evidence.editable_tool_output_text()[0]
    edit = field.removal(site.original_text, start=0, end=1)
    trigger = next(
        node for node in evidence.context.nodes if node.selector and node.selector.line == 11
    )
    assert all(site.context_id != trigger.id for site in evidence.editable_tool_output_text())
    with pytest.raises(MutationError):
        _with_mutation(
            original, TextMutation(edits=(edit.model_copy(update={"context_id": trigger.id}),))
        )
    changed = _with_mutation(original, TextMutation(edits=(edit,)))
    call = next(
        node for node in evidence.context.nodes if node.selector and node.selector.line == 6
    )
    object.__setattr__(
        changed,
        "candidate",
        changed.candidate.model_copy(
            update={
                "retained_context_ids": tuple(
                    node_id
                    for node_id in changed.candidate.retained_context_ids
                    if node_id != call.id
                )
            }
        ),
    )
    with pytest.raises(CodexMaterializationError) as refused:
        materialize_codex_attempt(changed)
    assert refused.value.code is CodexMaterializationErrorCode.CHANGED_EVIDENCE


def test_tool_span_preserves_common_removals_replay_and_output_limits(tmp_path: Path) -> None:
    records = _prior_tool_records("Keep Ω.\r\nRemove this.\r\nEnd.")
    evidence = _evidence_from_records(tmp_path, records)
    original = _attempt(evidence, replay=CodexReplayConfig(provider="replay", model="fixture"))
    user = next(node for node in evidence.context.nodes if node.kind == "response_item.message")
    reference = replace(
        original, candidate=prepare_candidate(evidence, original.execution_plan, (user.id,))
    )
    field = evidence.tool_output_text_fields()[0]
    text = evidence.editable_tool_output_text()[0].original_text
    edit = field.removal(text, start=text.index("Remove"), end=text.index("End"))
    candidate = replace(
        original,
        candidate=prepare_candidate(
            evidence, original.execution_plan, (user.id,), mutation=TextMutation(edits=(edit,))
        ),
    )

    baseline = materialize_codex_attempt(reference)
    result = materialize_codex_attempt(candidate)

    assert not any(item["type"] == "reasoning" for item in result.history)
    assert result.history[0] == baseline.history[0]
    assert result.history[2:] == baseline.history[2:]
    assert result.history[1]["output"] == "Keep Ω.\r\nEnd."
    assert result.turn_input == baseline.turn_input
    validate_codex_output_limit(result, 65536)
    with pytest.raises(CodexMaterializationError, match="explicit adequate"):
        validate_codex_output_limit(result, None)


@pytest.mark.parametrize("remove_all", [False, True])
@pytest.mark.parametrize("coarse", [False, True])
def test_section_removal_preserves_exact_native_history_and_trigger(
    tmp_path: Path, remove_all: bool, coarse: bool
) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    mixed = "Keep Ω and e\u0301.\r\n\r\nRemovable paragraph.\r\rFinal paragraph.\n"
    payload = records[3]["payload"]
    payload["content"] = [
        {"type": "input_text", "text": mixed, "opaque": {"keep": True}},
        {"type": "fixture.opaque", "payload": ["unchanged"]},
    ]
    payload["opaqueMetadata"] = {"keep": [1, True]}
    earlier = {
        "type": "response_item",
        "timestamp": "2026-01-01T00:00:02.500Z",
        "payload": {
            "type": "message",
            "id": "earlier-user",
            "role": "user",
            "content": [{"type": "input_text", "text": "Earlier irrelevant context."}],
        },
    }
    records.insert(3, earlier)
    evidence = _evidence_from_records(tmp_path, records)
    before = evidence.digest, evidence.source_artifacts, (tmp_path / "rollout.jsonl").read_bytes()
    original = _attempt(evidence)
    baseline = materialize_codex_attempt(original)
    catalog = next(
        c for c in evidence.text_sections() if c.original_text_digest == content_digest(mixed)
    )
    sections = catalog.sections if remove_all else catalog.sections[1:2]
    mutation = TextMutation(edits=(catalog.removal(tuple(s.id for s in sections)),))
    early_node = next(n for n in evidence.context.nodes if n.selector and n.selector.line == 4)
    candidate = prepare_candidate(
        evidence, original.execution_plan, (early_node.id,) if coarse else (), mutation=mutation
    )

    result = materialize_codex_attempt(replace(original, candidate=candidate))

    expected_history = list(baseline.history)
    edited = json.loads(json.dumps(payload))
    edited["content"][0]["text"] = (
        "" if remove_all else "Keep Ω and e\u0301.\r\n\r\nFinal paragraph.\n"
    )
    expected_history[1] = edited
    if coarse:
        del expected_history[0]
    assert result == replace(baseline, history=tuple(expected_history))
    assert (
        evidence.digest,
        evidence.source_artifacts,
        (tmp_path / "rollout.jsonl").read_bytes(),
    ) == before
    assert materialize_codex_attempt(original) == baseline


def test_section_empty_selection_is_identical_and_tampered_identity_is_terminal(
    tmp_path: Path,
) -> None:
    original = _attempt(_evidence(tmp_path))
    catalog = original.evidence.text_sections()[0]
    empty = _with_mutation(original, TextMutation(edits=(catalog.removal(()),)))
    assert empty.candidate == original.candidate
    assert materialize_codex_attempt(empty) == materialize_codex_attempt(original)
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    changed = _with_mutation(original, mutation)
    for field, value in (("original_text_digest", "f" * 64), ("policy_digest", "0" * 64)):
        stale = mutation.edits[0].model_copy(update={field: value})
        with pytest.raises(MutationError):
            prepare_candidate(
                original.evidence, original.execution_plan, mutation=TextMutation(edits=(stale,))
            )
    object.__setattr__(
        changed,
        "candidate",
        changed.candidate.model_copy(update={"source_artifact_digests": ("0" * 64,)}),
    )
    with pytest.raises(CodexMaterializationError) as caught:
        materialize_codex_attempt(changed)
    assert caught.value.code is CodexMaterializationErrorCode.CHANGED_EVIDENCE
    assert "Inspect" not in str(caught.value)


def test_sections_refuse_removed_parent_and_preserve_fixed_tool_input(tmp_path: Path) -> None:
    original = _attempt(_evidence(tmp_path))
    catalog = original.evidence.text_sections()[0]
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    with pytest.raises(MutationError, match="whole-record dependency closure"):
        prepare_candidate(
            original.evidence,
            original.execution_plan,
            (catalog.context_id,),
            mutation=mutation,
        )
    trigger = next(
        node
        for node in original.evidence.context.nodes
        if node.kind == "response_item.custom_tool_call_output"
    )
    removed_trigger = prepare_candidate(
        original.evidence, original.execution_plan, (trigger.id,), mutation=mutation
    )
    with pytest.raises(CodexMaterializationError) as caught:
        materialize_codex_attempt(replace(original, candidate=removed_trigger))
    assert caught.value.code is CodexMaterializationErrorCode.MISSING_TRIGGER


def _attempt(
    evidence: CaseEvidence, *remove_ids: str, replay: CodexReplayConfig | None = None
) -> PreparedAttempt:
    experiment = ExperimentDefinition.from_toml(evidence.default_experiment)
    provider = replay.provider if replay is not None else "fixture-provider"
    capability = CapabilityProfile(
        runner_type="codex",
        runner_version="test",
        harness="codex",
        runtime_harness_version="test",
        protocol_version="test",
        source_schema="codex-rollout-jsonl",
        deterministic=False,
        supported_capture_types=("logical-session",),
        supported_materializations=("source-backed",),
        supported_context_operations=(
            "dependency-closed-removal",
            "append-text",
            "remove-text-sections",
            "remove-tool-output-text-span",
        ),
        reconstruction_method="codex-app-server-inject-checkpoint-v1",
        supported_targets=("final-response",),
        provider_transport="required",
        provider_calls_per_attempt=1,
        tool_network_access="forbidden",
        action_visibility="not-applicable",
        action_denial="enforced",
        action_execution="denied",
        source_store_effect="unchanged",
        original_workspace_effect="unchanged",
        protected_state_enforcement="preventive",
        disposable_state_effect="writes",
        disposable_state_limit_enforcement="enforced",
        process_containment="process-group",
        supports_timeout=True,
        supports_cancellation=True,
        cancellation_grace_seconds=3,
        reports_usage=True,
        provider=provider,
        endpoint="https://example.invalid/responses",
    )
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider=provider,
        allowed_endpoint="https://example.invalid/responses",
    )
    limits = ResourceLimits(
        max_provider_calls=1,
        max_disposable_state_bytes=1024 * 1024,
    )
    decision = evidence.decision
    assert decision is not None
    plan = ResolvedExecutionPlan(
        case_digest=evidence.digest,
        capture_type=evidence.manifest.capture.request,
        candidate_materialization="source-backed",
        capability=capability,
        harness="codex",
        source_harness_version=evidence.manifest.harness_version,
        source_schema=evidence.manifest.source_schema,
        model_requested=replay.model if replay is not None else evidence.manifest.model_requested,
        codex_replay=replay,
        decision_digest=decision.selector.digest,
        runner_fingerprint="codex-test",
        safety_policy=policy,
        resource_limits=limits,
        experiment_digest=experiment.digest,
        target_digest=experiment.target.digest,
        target_type="final-response",
    )
    return PreparedAttempt(
        evidence=evidence,
        candidate=prepare_candidate(evidence, plan, remove_ids),
        target=experiment.target,
        execution_plan=plan,
        safety_policy=policy,
        resource_limits=limits,
        phase="calibration",
        arm="baseline",
    )


def test_materializes_verified_history_with_preserved_tool_output_checkpoint(
    tmp_path: Path,
) -> None:
    result = materialize_codex_attempt(_attempt(_evidence(tmp_path)))

    assert result.model == "fixture-model"
    assert result.provider == "fixture-provider"
    assert result.effort == "low"
    assert result.personality == "none"
    assert result.base_instructions == "Fixture instructions."
    assert result.developer_instructions == CONTINUATION_INSTRUCTIONS
    assert [item["type"] for item in result.history] == [
        "message",
        "reasoning",
        "custom_tool_call",
        "custom_tool_call_output",
    ]
    assert result.turn_input.items == ()
    assert result.turn_input.checkpoint_continuation is True
    assert result.history[-1] == {
        "type": "custom_tool_call_output",
        "id": "item-fixture-output-001",
        "call_id": "call-fixture-001",
        "output": [{"type": "input_text", "text": "Fixture result."}],
        "internal_chat_message_metadata_passthrough": {},
    }


@pytest.mark.parametrize("instructions", [None, "Captured developer instructions.\r\n"])
def test_continuation_policy_preserves_source_instructions_and_inputs(
    tmp_path: Path, instructions: str | None
) -> None:
    evidence = _evidence_with_field(
        tmp_path,
        record_type="turn_context",
        field_name="developer_instructions",
        value=instructions,
    )
    original = _attempt(evidence)
    source_identity = evidence.digest, evidence.source_artifacts
    full = materialize_codex_attempt(original)
    user_message = next(
        node for node in evidence.context.nodes if node.kind == "response_item.message"
    )
    reduced = materialize_codex_attempt(_attempt(evidence, user_message.id))

    expected = (
        f"{instructions}\n\n{CONTINUATION_INSTRUCTIONS}"
        if instructions is not None
        else CONTINUATION_INSTRUCTIONS
    )
    assert full.developer_instructions == reduced.developer_instructions == expected
    assert full.base_instructions == reduced.base_instructions == "Fixture instructions."
    assert full.turn_input == reduced.turn_input
    assert reduced.history == full.history[1:]
    assert (evidence.digest, evidence.source_artifacts) == source_identity


def test_explicit_replay_omits_known_reasoning_only_from_the_execution_copy(tmp_path: Path) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    reasoning = next(
        record["payload"]
        for record in records
        if record["type"] == "response_item" and record["payload"]["type"] == "reasoning"
    )
    reasoning["summary"] = [{"type": "summary_text", "text": "Captured reasoning summary."}]
    evidence = _evidence_from_records(tmp_path, records)
    original = _attempt(evidence)
    before = materialize_codex_attempt(original)
    source_identity = evidence.digest, evidence.source_artifacts
    replay = CodexReplayConfig(provider="replay-provider", model="replay-model")
    attempt = _attempt(evidence, replay=replay)
    plan = attempt.execution_plan
    result = materialize_codex_attempt(attempt)
    user = next(node for node in evidence.context.nodes if node.kind == "response_item.message")
    reduced = materialize_codex_attempt(
        replace(attempt, candidate=prepare_candidate(evidence, plan, (user.id,)))
    )

    assert result.model == reduced.model == replay.model
    assert result.provider == reduced.provider == replay.provider
    assert result.history == tuple(item for item in before.history if item["type"] != "reasoning")
    assert reduced.history == result.history[1:]
    assert result.turn_input == reduced.turn_input == before.turn_input
    assert result.base_instructions == before.base_instructions
    assert (
        result.developer_instructions
        == reduced.developer_instructions
        == before.developer_instructions
    )
    assert (evidence.digest, evidence.source_artifacts) == source_identity
    assert evidence.manifest.model_requested == before.model
    assert evidence.manifest.provider == before.provider
    assert plan.inspection_metadata.reasoning_omitted
    assert plan.digest != original.execution_plan.digest


@pytest.mark.parametrize("field", ["provider", "model", "effort"])
def test_materialized_identity_must_match_the_selected_plan(tmp_path: Path, field: str) -> None:
    attempt = _attempt(_evidence(tmp_path))
    materialized = materialize_codex_attempt(attempt)
    plan = attempt.execution_plan.model_copy(update={"reasoning_effort": materialized.effort})
    selected = replace(
        attempt, execution_plan=plan, candidate=prepare_candidate(attempt.evidence, plan)
    )
    validate_codex_materialization_identity(materialized, selected)
    with pytest.raises(CodexMaterializationError) as refused:
        validate_codex_materialization_identity(
            replace(materialized, **{field: "different"}), selected
        )
    assert refused.value.code is CodexMaterializationErrorCode.INCOMPATIBLE_CASE


def test_assistant_message_cannot_be_replayed_as_a_user_trigger() -> None:
    with pytest.raises(CodexMaterializationError) as refused:
        _turn_input({"type": "message", "role": "assistant"}, [])
    assert refused.value.code is CodexMaterializationErrorCode.UNSUPPORTED_CONTEXT


@pytest.mark.parametrize("field", ["provider", "model_requested"])
@pytest.mark.parametrize("replay_enabled", [False, True])
def test_materialization_refuses_captured_source_identity_mismatch(
    tmp_path: Path, field: str, replay_enabled: bool
) -> None:
    evidence = _evidence(tmp_path)
    replay = (
        CodexReplayConfig(provider="replay-provider", model="replay-model")
        if replay_enabled
        else None
    )
    attempt = _attempt(evidence, replay=replay)
    evidence._manifest = evidence.manifest.model_copy(update={field: "different-source-identity"})
    with pytest.raises(CodexMaterializationError) as refused:
        _materialize_session(attempt, parse_session(FIXTURES / "codex-session/rollout.jsonl"))
    assert refused.value.code is CodexMaterializationErrorCode.CHANGED_EVIDENCE


@pytest.mark.parametrize("call_type", ["custom_tool_call", "function_call"])
@pytest.mark.parametrize("output", ["Result Ω.\r\n", [{"type": "input_text", "text": "Result."}]])
def test_tool_checkpoint_preserves_exact_native_identity_and_payload(
    tmp_path: Path, call_type: str, output: object
) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    call = records[5]["payload"]
    call.update(type=call_type, name="fixture_tool", namespace="fixture_namespace")
    if call_type == "function_call":
        call["arguments"] = call.pop("input")
    trigger = records[8]["payload"]
    trigger.update(type=call_type + "_output", output=output, opaque={"keep": [True, None]})
    # IDs are intentionally unrelated to fixture IDs or any private case identity.
    call["call_id"] = trigger["call_id"] = "arbitrary-captured-call-id"
    evidence = _evidence_from_records(tmp_path, records)
    before = evidence.digest, evidence.source_artifacts

    result = materialize_codex_attempt(_attempt(evidence))

    expected = tuple(
        record["payload"] for record in records[:9] if record["type"] == "response_item"
    )
    assert result.history == expected
    assert result.turn_input == CodexTurnInput(items=(), checkpoint_continuation=True)
    assert (evidence.digest, evidence.source_artifacts) == before
    assert result.history[-1] is not trigger
    trigger["opaque"]["keep"].append("changed source object")
    assert result.history[-1]["opaque"] == {"keep": [True, None]}


@pytest.mark.parametrize("unsupported", ["compacted", "fixture.unknown_record"])
def test_uninterpreted_record_before_checkpoint_refuses_reconstruction(
    tmp_path: Path, unsupported: str
) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    records.insert(
        4,
        {
            "type": unsupported,
            "timestamp": "2026-01-01T00:00:03.500Z",
            "payload": {"private": "fixture-only"},
        },
    )
    evidence = _evidence_from_records(tmp_path, records)
    before = evidence.digest, evidence.source_artifacts
    with pytest.raises(CodexMaterializationError) as caught:
        materialize_codex_attempt(_attempt(evidence))
    assert caught.value.code is CodexMaterializationErrorCode.UNSUPPORTED_CONTEXT
    assert "fixture-only" not in str(caught.value)
    assert (evidence.digest, evidence.source_artifacts) == before


@pytest.mark.parametrize("change", ["missing-call", "wrong-kind", "duplicate-call", "bad-output"])
def test_tool_checkpoint_requires_unique_matching_native_call(change: str) -> None:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_bytes().splitlines()
    ]
    if change == "missing-call":
        del records[5]
    elif change == "wrong-kind":
        records[5]["payload"]["type"] = "function_call"
    elif change == "duplicate-call":
        records.insert(6, json.loads(json.dumps(records[5])))
    else:
        records[8]["payload"]["output"] = {"private": "unsupported-output"}
    trigger = next(
        record["payload"]
        for record in records
        if record["type"] == "response_item"
        and record["payload"]["type"] == "custom_tool_call_output"
    )
    history = [
        record["payload"]
        for record in records
        if record["type"] == "response_item" and record["payload"] is not trigger
    ]
    with pytest.raises(CodexMaterializationError) as caught:
        _turn_input(trigger, history)
    expected = (
        CodexMaterializationErrorCode.UNSUPPORTED_CONTEXT
        if change == "bad-output"
        else CodexMaterializationErrorCode.MISSING_TRIGGER
    )
    assert caught.value.code is expected
    assert "unsupported-output" not in str(caught.value)


@pytest.mark.parametrize("limit", [None, 5])
@pytest.mark.parametrize("output_position", [0, -1])
def test_every_retained_tool_output_requires_an_explicit_adequate_limit(
    tmp_path: Path, limit: int | None, output_position: int
) -> None:
    baseline = materialize_codex_attempt(_attempt(_evidence(tmp_path)))
    output: JsonObject = {"type": "function_call_output", "call_id": "prior", "output": "1234"}
    history: tuple[JsonObject, ...] = ({"type": "message"},)
    history = (output, *history) if output_position == 0 else (*history, output)
    materialized = replace(baseline, history=history)
    with pytest.raises(
        CodexMaterializationError, match="explicit adequate tool_output_token_limit"
    ):
        validate_codex_output_limit(materialized, limit)
    validate_codex_output_limit(materialized, 6)


@pytest.mark.parametrize(
    "output",
    [
        [{"type": "input_image", "image_url": "fixture-only"}],
        [{"type": "input_audio", "audio": "fixture-only"}],
        [{"type": "fixture.unknown", "text": "fixture-only"}],
        [{"type": "input_text", "text": None}],
    ],
)
def test_unproven_tool_output_carriers_are_refused(tmp_path: Path, output: JsonValue) -> None:
    baseline = materialize_codex_attempt(_attempt(_evidence(tmp_path)))
    changed: JsonObject = {**baseline.history[-1], "output": output}
    materialized = replace(baseline, history=(changed, *baseline.history))
    with pytest.raises(CodexMaterializationError, match="unsupported content shape") as caught:
        validate_codex_output_limit(materialized, 65536)
    assert "fixture-only" not in str(caught.value)


@pytest.mark.parametrize(
    ("items", "continuation"),
    [((), False), (({"type": "text", "text": "Prompt."},), True), ((), "true")],
)
def test_turn_input_requires_one_explicit_mode(
    items: tuple[JsonObject, ...], continuation: bool
) -> None:
    with pytest.raises(ValueError, match="checkpoint continuation"):
        CodexTurnInput(items=items, checkpoint_continuation=continuation)


def test_materializes_dependency_valid_removal_without_reordering(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path)
    user_message = next(
        node for node in evidence.context.nodes if node.kind == "response_item.message"
    )

    result = materialize_codex_attempt(_attempt(evidence, user_message.id))

    assert [item["type"] for item in result.history] == [
        "reasoning",
        "custom_tool_call",
        "custom_tool_call_output",
    ]


def _with_mutation(attempt: PreparedAttempt, mutation: TextMutation) -> PreparedAttempt:
    return replace(
        attempt,
        candidate=prepare_candidate(attempt.evidence, attempt.execution_plan, mutation=mutation),
    )


def test_text_append_changes_only_copied_prior_user_block(tmp_path: Path) -> None:
    attempt = _attempt(_evidence(tmp_path))
    before = materialize_codex_attempt(attempt)
    source = tuple(artifact.content for artifact in attempt.evidence.source_artifacts)
    sites = editable_codex_text(attempt)
    assert sites == attempt.evidence.editable_text()
    assert len(sites) == 1
    assert sites[0].original_text == "Inspect the fixture context."
    site = sites[0]
    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id=site.context_id,
                content_index=site.content_index,
                original_text_digest=content_digest(site.original_text),
                text="\n\nSynthetic archived note.",
            ),
        )
    )
    changed = _with_mutation(attempt, mutation)
    with pytest.raises(MutationError, match="unchanged original"):
        editable_codex_text(changed)
    result = materialize_codex_attempt(changed)
    assert result.history != before.history
    assert result.history[1:] == before.history[1:]
    assert result.turn_input == before.turn_input
    assert (
        result.base_instructions,
        result.developer_instructions,
        result.model,
        result.provider,
        result.effort,
        result.personality,
    ) == (
        before.base_instructions,
        before.developer_instructions,
        before.model,
        before.provider,
        before.effort,
        before.personality,
    )
    assert tuple(a.content for a in attempt.evidence.source_artifacts) == source
    assert materialize_codex_attempt(attempt) == before


def test_codex_mutation_refuses_trigger_assistant_and_wrong_text(tmp_path: Path) -> None:
    attempt = _attempt(_evidence(tmp_path))
    trigger_id = next(
        node.id
        for node in attempt.evidence.context.nodes
        if node.kind == "response_item.custom_tool_call_output"
    )
    trigger = TextMutation(
        edits=(
            TextAppend(
                context_id=trigger_id,
                content_index=0,
                original_text_digest=content_digest("Fixture result."),
                text="append",
            ),
        )
    )
    with pytest.raises(CodexMaterializationError, match="current decision input"):
        materialize_codex_attempt(_with_mutation(attempt, trigger))
    site = editable_codex_text(attempt)[0]
    bad = TextMutation(
        edits=(
            TextAppend(
                context_id=site.context_id,
                content_index=0,
                original_text_digest="f" * 64,
                text="append",
            ),
        )
    )
    with pytest.raises(CodexMaterializationError, match="original text digest"):
        materialize_codex_attempt(_with_mutation(attempt, bad))
    assistant = _attempt(
        _evidence_with_field(
            tmp_path / "assistant",
            record_type="response_item",
            field_name="role",
            value="assistant",
        )
    )
    assert editable_codex_text(assistant) == ()
    node = next(n for n in assistant.evidence.context.nodes if n.kind == "response_item.message")
    edit = TextMutation(
        edits=(
            TextAppend(
                context_id=node.id,
                content_index=0,
                original_text_digest=content_digest(site.original_text),
                text="append",
            ),
        )
    )
    with pytest.raises(CodexMaterializationError, match="ordinary user message"):
        materialize_codex_attempt(_with_mutation(assistant, edit))


def test_refuses_candidate_that_removes_the_selected_trigger(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path)
    trigger = next(
        node
        for node in evidence.context.nodes
        if node.kind == "response_item.custom_tool_call_output"
    )

    with pytest.raises(CodexMaterializationError) as refused:
        materialize_codex_attempt(_attempt(evidence, trigger.id))

    assert refused.value.code is CodexMaterializationErrorCode.MISSING_TRIGGER
    assert "Fixture" not in str(refused.value)


def test_materialization_objects_hide_captured_content_from_repr(tmp_path: Path) -> None:
    results = (
        materialize_codex_attempt(
            _attempt(
                _evidence_with_field(
                    tmp_path / "effort",
                    record_type="turn_context",
                    field_name="effort",
                    value="private-effort",
                )
            )
        ),
        materialize_codex_attempt(
            _attempt(
                _evidence_with_field(
                    tmp_path / "personality",
                    record_type="turn_context",
                    field_name="personality",
                    value="private-personality",
                )
            )
        ),
    )

    for result in results:
        rendered = repr(result)
        assert "Fixture instructions" not in rendered
        assert "fixture-command" not in rendered
        assert "Fixture result" not in rendered
        assert "private-effort" not in rendered
        assert "private-personality" not in rendered


@pytest.mark.parametrize(
    ("record_type", "field_name", "value"),
    [
        ("session_meta", "base_instructions", {"unexpected": "shape"}),
        ("turn_context", "developer_instructions", ["unsupported"]),
        ("turn_context", "effort", {"unexpected": "shape"}),
        ("turn_context", "personality", 42),
    ],
)
def test_refuses_present_unsupported_instruction_or_model_setting(
    tmp_path: Path,
    record_type: str,
    field_name: str,
    value: object,
) -> None:
    evidence = _evidence_with_field(
        tmp_path,
        record_type=record_type,
        field_name=field_name,
        value=value,
    )

    with pytest.raises(CodexMaterializationError) as refused:
        materialize_codex_attempt(_attempt(evidence))

    assert refused.value.code is CodexMaterializationErrorCode.UNSUPPORTED_CONTEXT
    assert "unexpected" not in str(refused.value)


def test_materializes_direct_user_trigger_without_history(tmp_path: Path) -> None:
    source = FIXTURES / "codex-session" / "rollout.jsonl"
    records = [json.loads(line) for line in source.read_text().splitlines()]
    records = [
        record
        for record in records
        if record["type"] != "response_item" or record["payload"].get("type") == "message"
    ]
    selected = tmp_path / "rollout.jsonl"
    selected.write_text("".join(json.dumps(record) + "\n" for record in records))
    session = parse_session(selected)
    decision = enumerate_decisions(session)[0]
    evidence = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()
    materialized = materialize_codex_attempt(_attempt(evidence))
    assert materialized.history == ()
    assert materialized.turn_input.items == (
        {"type": "text", "text": "Inspect the fixture context."},
    )
    assert materialized.turn_input.checkpoint_continuation is False
    validate_codex_output_limit(materialized, None)
    assert editable_codex_text(_attempt(evidence)) == ()


@pytest.mark.parametrize("boundary", [1, 10_000])
def test_invalid_boundary_precedes_missing_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: int
) -> None:
    attempt = _attempt(_evidence(tmp_path))
    decision = attempt.evidence.decision
    assert decision is not None
    changed_decision = decision.model_copy(
        update={"selector": decision.selector.model_copy(update={"context_before_line": boundary})}
    )

    def selected_decision(_evidence: CaseEvidence) -> DecisionEvidence:
        return changed_decision

    monkeypatch.setattr(CaseEvidence, "decision", property(selected_decision))
    session = parse_session(FIXTURES / "codex-session" / "rollout.jsonl")
    with pytest.raises(CodexMaterializationError) as captured:
        _materialize_session(attempt, session)
    assert captured.value.code is CodexMaterializationErrorCode.AMBIGUOUS_BOUNDARY
    assert str(captured.value) == "the selected Codex decision has an invalid context boundary"


def test_missing_native_input_retains_materialization_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _attempt(_evidence(tmp_path))
    session = parse_session(FIXTURES / "codex-session" / "rollout.jsonl")
    records: tuple[JsonObject, ...] = tuple(
        {**record, "payload": {"type": "reasoning"}}
        if record.get("type") == "response_item"
        else record
        for record in session.records
    )

    def selected_records(_session: NativeSession) -> tuple[JsonObject, ...]:
        return records

    monkeypatch.setattr(NativeSession, "records", property(selected_records))
    with pytest.raises(CodexMaterializationError) as captured:
        _materialize_session(attempt, session)
    assert captured.value.code is CodexMaterializationErrorCode.MISSING_TRIGGER
    assert str(captured.value) == "the selected Codex decision has no supported triggering input"
    assert captured.value.__cause__ is None
