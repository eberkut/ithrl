from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ithrl.adapters import AdapterError, AdapterErrorCode, enumerate_decisions, parse_session
from ithrl.adapters.copilot.context import editable_tool_output_text
from ithrl.adapters.registry import editable_session_text
from ithrl.case import CaseEvidence, CaseFormatError
from ithrl.context import ContextGraph, content_digest
from ithrl.decisions import DecisionEvidence
from ithrl.execution import (
    CapabilityProfile,
    ResolvedExecutionPlan,
    ResourceLimits,
    SafetyPolicy,
)
from ithrl.experiment import ExperimentDefinition
from ithrl.extraction import extract_decision
from ithrl.mutation import MutationError, TextAppend, TextMutation
from ithrl.runner import PreparedAttempt, prepare_candidate
from ithrl.runner.copilot.materialize import (
    CopilotMaterializationError,
    CopilotMaterializationErrorCode,
    _captured_system_message,
    _materialize_session,
    _validate_complete_tool_work,
    materialize_copilot_attempt,
)


def test_retained_tool_requests_require_matching_native_lifecycle_evidence() -> None:
    with pytest.raises(CopilotMaterializationError, match="incomplete tool work"):
        _validate_complete_tool_work(tuple(_direct_records(shell_action=True)))


def test_captured_system_message_requires_text_content() -> None:
    records = (_record(1, "system.message", {"role": "system", "content": 42}),)
    with pytest.raises(CopilotMaterializationError, match="unsupported content"):
        _captured_system_message(records)
    assert (
        _captured_system_message(
            (_record(1, "system.message", {"role": "developer", "content": "Fixture guidance"}),)
        )
        is None
    )


FIXTURES = Path(__file__).parents[3] / "fixtures"


def _record(
    ordinal: int,
    record_type: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    return {
        "id": f"10000000-0000-4000-8000-{ordinal:012d}",
        "parentId": None,
        "timestamp": f"2026-01-01T00:00:{ordinal:02d}.000Z",
        "type": record_type,
        "data": data,
    }


def _session_start() -> dict[str, Any]:
    return _record(
        0,
        "session.start",
        {
            "sessionId": "20000000-0000-4000-8000-000000000001",
            "version": 1,
            "producer": "copilot-agent",
            "copilotVersion": "1.0.88",
            "startTime": "2026-01-01T00:00:00.000Z",
        },
    )


def _user(ordinal: int, turn: int, content: str) -> dict[str, Any]:
    return _record(
        ordinal,
        "user.message",
        {
            "content": content,
            "turnId": f"30000000-0000-4000-8000-{turn:012d}",
        },
    )


def _turn_record(ordinal: int, turn: int, *, start: bool) -> dict[str, Any]:
    return _record(
        ordinal,
        "assistant.turn_start" if start else "assistant.turn_end",
        {"turnId": f"30000000-0000-4000-8000-{turn:012d}"},
    )


def _assistant(
    ordinal: int,
    turn: int,
    *,
    content: str,
    tool_requests: list[dict[str, Any]] | None = None,
    final: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "messageId": f"70000000-0000-4000-8000-{ordinal:012d}",
        "model": "fixture-model",
        "content": content,
        "toolRequests": tool_requests or [],
        "turnId": f"30000000-0000-4000-8000-{turn:012d}",
    }
    if final:
        data.update({"phase": "final_answer", "parentToolCallId": None})
    return _record(ordinal, "assistant.message", data)


def _direct_records(*, shell_action: bool = False) -> list[dict[str, Any]]:
    request = [
        {
            "toolCallId": "80000000-0000-4000-8000-000000000001",
            "name": "bash",
            "arguments": {"command": "pwd"},
        }
    ]
    return [
        _session_start(),
        _user(1, 1, "Private direct trigger."),
        _turn_record(2, 1, start=True),
        _assistant(
            3,
            1,
            content="" if shell_action else "Fixture complete.",
            tool_requests=request if shell_action else None,
            final=not shell_action,
        ),
        _turn_record(4, 1, start=False),
    ]


def _history_records() -> list[dict[str, Any]]:
    tool_call_id = "80000000-0000-4000-8000-000000000001"
    return [
        _session_start(),
        _user(1, 1, "Private historical prompt."),
        _turn_record(2, 1, start=True),
        _assistant(
            3,
            1,
            content="Private assistant text.",
            tool_requests=[
                {
                    "toolCallId": tool_call_id,
                    "name": "fixture_tool",
                    "arguments": {"private": "argument"},
                }
            ],
        ),
        _record(
            4,
            "tool.execution_start",
            {
                "toolCallId": tool_call_id,
                "toolName": "fixture_tool",
                "arguments": {"private": "argument"},
                "turnId": "30000000-0000-4000-8000-000000000001",
            },
        ),
        _record(
            5,
            "tool.execution_complete",
            {
                "toolCallId": tool_call_id,
                "turnId": "30000000-0000-4000-8000-000000000001",
                "success": True,
                "result": {"content": "Private tool result."},
            },
        ),
        _turn_record(6, 1, start=False),
        _record(7, "model.turn_started", {"kind": "turn_started"}),
        _user(8, 2, "Private direct trigger."),
        _turn_record(9, 2, start=True),
        _assistant(10, 2, content="Fixture complete.", final=True),
        _turn_record(11, 2, start=False),
    ]


def _evidence(
    tmp_path: Path,
    records: list[dict[str, Any]],
    *,
    decision_index: int = -1,
    line_ending: str = "\n",
) -> CaseEvidence:
    source = tmp_path / "events.jsonl"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "".join(json.dumps(record, separators=(",", ":")) + line_ending for record in records),
        encoding="utf-8",
    )
    session = parse_session(source)
    decision = enumerate_decisions(session)[decision_index]
    return extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()


def _attempt(
    evidence: CaseEvidence, *remove_ids: str, mutation: TextMutation | None = None
) -> PreparedAttempt:
    experiment = ExperimentDefinition.from_toml(evidence.default_experiment)
    capability = CapabilityProfile(
        runner_type="copilot",
        runner_version="test",
        harness="copilot",
        runtime_harness_version="test",
        protocol_version="test",
        source_schema="copilot-events-jsonl",
        deterministic=False,
        supported_capture_types=("logical-session",),
        supported_materializations=("source-backed",),
        supported_context_operations=(
            "dependency-closed-removal",
            "append-text",
            "remove-text-sections",
            "remove-tool-output-text-span",
        ),
        reconstruction_method="copilot-native-prefix-sdk-v1",
        supported_targets=("final-response", "shell-action"),
        provider_transport="required",
        provider_calls_per_attempt=1,
        tool_network_access="forbidden",
        action_visibility="visible",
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
        provider="fixture-provider",
        endpoint="https://example.invalid/chat/completions",
    )
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider="fixture-provider",
        allowed_endpoint="https://example.invalid/chat/completions",
    )
    limits = ResourceLimits(max_provider_calls=1, max_disposable_state_bytes=1024 * 1024)
    decision = evidence.decision
    assert decision is not None
    plan = ResolvedExecutionPlan(
        case_digest=evidence.digest,
        capture_type=evidence.manifest.capture.request,
        candidate_materialization="source-backed",
        capability=capability,
        harness="copilot",
        source_harness_version=evidence.manifest.harness_version,
        source_schema=evidence.manifest.source_schema,
        model_requested=evidence.manifest.model_requested,
        decision_digest=decision.selector.digest,
        runner_fingerprint="copilot-test",
        safety_policy=policy,
        resource_limits=limits,
        experiment_digest=experiment.digest,
        target_digest=experiment.target.digest,
        target_type=experiment.target.type,
    )
    return PreparedAttempt(
        evidence=evidence,
        candidate=prepare_candidate(evidence, plan, remove_ids, mutation=mutation),
        target=experiment.target,
        execution_plan=plan,
        safety_policy=policy,
        resource_limits=limits,
        phase="calibration",
        arm="baseline",
    )


def _native_records(result: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in result.splitlines()]


@pytest.mark.parametrize("shell_action", [False, True])
def test_direct_decisions_preserve_the_existing_native_turn_boundary(
    tmp_path: Path, shell_action: bool
) -> None:
    evidence = _evidence(tmp_path, _direct_records(shell_action=shell_action))
    result = materialize_copilot_attempt(_attempt(evidence))

    assert result.native_session == b"".join(
        evidence.source_artifacts[0].content.splitlines(keepends=True)[:3]
    )
    assert result.session_id == "20000000-0000-4000-8000-000000000001"
    assert result.system_message is None
    assert _native_records(result.native_session)[-1]["type"] == "assistant.turn_start"


@pytest.mark.parametrize("older_input", ["user", "tool"])
def test_turn_without_new_native_input_cannot_borrow_an_earlier_turn(
    tmp_path: Path, older_input: str
) -> None:
    records = (
        _direct_records()
        if older_input == "user"
        else [
            record
            for record in _history_records()
            if record["type"] != "user.message"
            or record["data"]["content"] != "Private direct trigger."
        ]
    )
    turn = 2 if older_input == "user" else 3
    records.extend(
        [
            _turn_record(12, turn, start=True),
            _assistant(13, turn, content="Fixture complete.", final=True),
            _turn_record(14, turn, start=False),
        ]
    )
    evidence = _evidence(tmp_path, records)
    with pytest.raises(CaseFormatError, match="editable text cannot be derived safely"):
        evidence.editable_text()
    with pytest.raises(CopilotMaterializationError) as caught:
        materialize_copilot_attempt(_attempt(evidence))
    assert caught.value.code is CopilotMaterializationErrorCode.AMBIGUOUS_BOUNDARY


def test_preserves_opaque_records_and_failed_historical_tools_without_normalization(
    tmp_path: Path,
) -> None:
    records = _history_records()
    records[5]["data"].update(success=False, error={"kind": "fixture-failure"})
    records.insert(8, _record(12, "fixture.unknown_event", {"opaque": [1, {"keep": True}]}))
    records.insert(
        8,
        _record(
            13,
            "system.message",
            {"role": "system", "content": "Captured fixture guidance.\r\nKeep exact."},
        ),
    )
    evidence = _evidence(tmp_path, records)

    result = materialize_copilot_attempt(_attempt(evidence))

    assert evidence.decision is not None
    boundary = evidence.decision.selector.context_before_line
    assert result.native_session == b"".join(
        evidence.source_artifacts[0].content.splitlines(keepends=True)[:boundary]
    )
    assert result.system_message == "Captured fixture guidance.\r\nKeep exact."
    assert b"Fixture complete." not in result.native_session


@pytest.mark.parametrize("transformed", [False, True])
def test_append_changes_only_effective_prior_user_native_record_and_preserves_source(
    tmp_path: Path, transformed: bool
) -> None:
    records = _history_records()
    if transformed:
        records[1]["data"]["transformedContent"] = "Effective historical text."
    records[1]["data"]["opaqueMetadata"] = {"keep": True}
    evidence = _evidence(tmp_path, records)
    source = tmp_path / "events.jsonl"
    before = evidence.digest, source.read_bytes(), evidence.source_artifacts
    site = evidence.editable_text()[0]
    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id=site.context_id,
                content_index=0,
                original_text_digest=content_digest(site.original_text),
                text="\r\n\nExact appended text. Ω",
            ),
        )
    )
    baseline = materialize_copilot_attempt(_attempt(evidence))

    result = materialize_copilot_attempt(_attempt(evidence, mutation=mutation))

    expected = _native_records(baseline.native_session)
    field = "transformedContent" if transformed else "content"
    assert isinstance(mutation.edits[0], TextAppend)
    expected[1]["data"][field] = site.original_text + mutation.edits[0].text
    assert _native_records(result.native_session) == expected
    old_lines, new_lines = (
        baseline.native_session.splitlines(keepends=True),
        result.native_session.splitlines(keepends=True),
    )
    # The appended value is JSON escaped; exactly one native record changes.
    assert [
        i for i, (old, new) in enumerate(zip(old_lines, new_lines, strict=True)) if old != new
    ] == [1]
    assert (evidence.digest, source.read_bytes(), evidence.source_artifacts) == before


@pytest.mark.parametrize("transformed", [False, True])
@pytest.mark.parametrize("remove_all", [False, True])
@pytest.mark.parametrize("coarse", [False, True])
def test_section_removal_changes_only_effective_retained_field(
    tmp_path: Path, transformed: bool, remove_all: bool, coarse: bool
) -> None:
    records = _history_records()
    mixed = "Keep Ω and e\u0301.\r\n\r\nRemovable paragraph.\r\rFinal paragraph.\n"
    data = records[1]["data"]
    field = "transformedContent" if transformed else "content"
    data[field] = mixed
    data["opaqueMetadata"] = {"keep": [1, True]}
    records.insert(1, _user(20, 1, "Earlier irrelevant context."))
    records.insert(8, _record(21, "fixture.opaque", {"keep": [1, True]}))
    evidence = _evidence(tmp_path, records)
    before = evidence.digest, evidence.source_artifacts, (tmp_path / "events.jsonl").read_bytes()
    original = _attempt(evidence)
    baseline = materialize_copilot_attempt(original)
    catalog = next(
        c for c in evidence.text_sections() if c.original_text_digest == content_digest(mixed)
    )
    sections = catalog.sections if remove_all else catalog.sections[1:2]
    mutation = TextMutation(edits=(catalog.removal(tuple(s.id for s in sections)),))
    early_node = next(
        n
        for n in evidence.context.nodes
        if n.selector and n.selector.identity_value == records[1]["id"]
    )
    changed = _attempt(evidence, *((early_node.id,) if coarse else ()), mutation=mutation)

    result = materialize_copilot_attempt(changed)

    expected = _native_records(baseline.native_session)
    expected[2]["data"][field] = (
        "" if remove_all else "Keep Ω and e\u0301.\r\n\r\nFinal paragraph.\n"
    )
    if coarse:
        del expected[1]
    assert _native_records(result.native_session) == expected
    original_lines = baseline.native_session.splitlines(keepends=True)
    actual_lines = result.native_session.splitlines(keepends=True)
    selected_lines = original_lines[:1] + original_lines[2:] if coarse else original_lines
    assert [
        i for i, (a, b) in enumerate(zip(selected_lines, actual_lines, strict=True)) if a != b
    ] == [1 if coarse else 2]
    assert (
        evidence.digest,
        evidence.source_artifacts,
        (tmp_path / "events.jsonl").read_bytes(),
    ) == before
    assert materialize_copilot_attempt(original) == baseline


def test_section_empty_selection_and_forged_source_are_checked(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, _history_records())
    original = _attempt(evidence)
    catalog = evidence.text_sections()[0]
    empty = _attempt(evidence, mutation=TextMutation(edits=(catalog.removal(()),)))
    assert empty.candidate == original.candidate
    assert materialize_copilot_attempt(empty) == materialize_copilot_attempt(original)
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    for field, value in (("original_text_digest", "f" * 64), ("policy_digest", "0" * 64)):
        stale = mutation.edits[0].model_copy(update={field: value})
        with pytest.raises(MutationError):
            prepare_candidate(
                evidence, original.execution_plan, mutation=TextMutation(edits=(stale,))
            )
    changed = _attempt(evidence, mutation=mutation)
    object.__setattr__(
        changed,
        "candidate",
        changed.candidate.model_copy(update={"source_artifact_digests": ("0" * 64,)}),
    )
    with pytest.raises(CopilotMaterializationError) as caught:
        materialize_copilot_attempt(changed)
    assert caught.value.code is CopilotMaterializationErrorCode.CHANGED_EVIDENCE
    assert "Private" not in str(caught.value)


def test_section_removal_refuses_shell_target_even_with_forged_capability(tmp_path: Path) -> None:
    records = _history_records()
    records[-2]["data"].update(
        content="",
        toolRequests=[
            {
                "toolCallId": "80000000-0000-4000-8000-000000000099",
                "name": "bash",
                "arguments": {"command": "pwd"},
            }
        ],
    )
    records[-2]["data"].pop("phase")
    evidence = _evidence(tmp_path, records)
    original = _attempt(evidence)
    assert original.target.type == "shell-action"
    catalog = evidence.text_sections()[0]
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    with pytest.raises(CopilotMaterializationError, match="final-response target"):
        materialize_copilot_attempt(_attempt(evidence, mutation=mutation))


def test_sections_refuse_removed_parent_and_preserve_fixed_user_input(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, _history_records())
    original = _attempt(evidence)
    catalog = evidence.text_sections()[0]
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    with pytest.raises(MutationError, match="whole-record dependency closure"):
        prepare_candidate(
            evidence, original.execution_plan, (catalog.context_id,), mutation=mutation
        )
    trigger = evidence.context.nodes[-1]
    with pytest.raises(CopilotMaterializationError) as caught:
        materialize_copilot_attempt(_attempt(evidence, trigger.id, mutation=mutation))
    assert caught.value.code is CopilotMaterializationErrorCode.MISSING_TRIGGER


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_section_removal_preserves_native_record_line_endings(
    tmp_path: Path, line_ending: str
) -> None:
    records = _history_records()
    records[1]["data"]["content"] = "Keep.\n\nRemove."
    evidence = _evidence(tmp_path, records, line_ending=line_ending)
    catalog = evidence.text_sections()[0]
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),))

    result = materialize_copilot_attempt(_attempt(evidence, mutation=mutation))

    lines = result.native_session.splitlines(keepends=True)
    assert evidence.decision is not None
    assert len(lines) == evidence.decision.selector.context_before_line
    assert all(line.endswith(line_ending.encode()) for line in lines)
    assert _native_records(result.native_session)[1]["data"]["content"] == "Keep.\n\n"


def test_post_tool_decision_uses_the_same_native_prefix_and_exposes_prior_user_text(
    tmp_path: Path,
) -> None:
    session = parse_session(FIXTURES / "copilot-session" / "events.jsonl")
    decision = enumerate_decisions(session)[0]
    evidence = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()
    sites = evidence.editable_text()
    assert [site.original_text for site in sites] == ["Inspect the fixture context."]
    edit = TextAppend(
        context_id=sites[0].context_id,
        content_index=0,
        original_text_digest=content_digest(sites[0].original_text),
        text="\nAdditional fixture context.",
    )

    result = materialize_copilot_attempt(_attempt(evidence, mutation=TextMutation(edits=(edit,))))

    records = _native_records(result.native_session)
    assert records[-1]["type"] == "assistant.turn_start"
    assert records[1]["data"]["transformedContent"] == sites[0].original_text + edit.text
    assert records[1]["data"]["content"] == sites[0].original_text
    assert any(record["type"] == "tool.execution_complete" for record in records)
    assert b'"phase":"final_answer"' not in result.native_session


@pytest.mark.parametrize(
    ("site_kind", "index", "digest", "expected"),
    [
        ("user.message", 1, None, CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT),
        ("user.message", 0, "0" * 64, CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT),
        ("assistant.message", 0, None, CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT),
        ("trigger", 0, None, CopilotMaterializationErrorCode.MISSING_TRIGGER),
    ],
)
def test_append_refuses_stale_or_ineligible_native_sites(
    tmp_path: Path,
    site_kind: str,
    index: int,
    digest: str | None,
    expected: CopilotMaterializationErrorCode,
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    node = (
        evidence.context.nodes[-1]
        if site_kind == "trigger"
        else next(node for node in evidence.context.nodes if node.kind == site_kind)
    )
    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id=node.id,
                content_index=index,
                original_text_digest=digest or content_digest("Private historical prompt."),
                text="Private append.",
            ),
        )
    )

    with pytest.raises(CopilotMaterializationError) as refused:
        materialize_copilot_attempt(_attempt(evidence, mutation=mutation))

    assert refused.value.code is expected
    assert "Private" not in str(refused.value)
    assert refused.value.__suppress_context__ or refused.value.__context__ is None


def test_revalidates_candidate_identity_and_excludes_combined_mutation_removal(
    tmp_path: Path,
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    site = evidence.editable_text()[0]
    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id=site.context_id,
                content_index=0,
                original_text_digest=content_digest(site.original_text),
                text="Private append.",
            ),
        )
    )
    attempt = _attempt(evidence, mutation=mutation)
    object.__setattr__(
        attempt,
        "candidate",
        attempt.candidate.model_copy(update={"removed_context_ids": (site.context_id,)}),
    )
    with pytest.raises(CopilotMaterializationError, match="unchanged original"):
        materialize_copilot_attempt(attempt)
    attempt = _attempt(evidence)
    object.__setattr__(
        attempt,
        "candidate",
        attempt.candidate.model_copy(update={"source_artifact_digests": ("0" * 64,)}),
    )
    with pytest.raises(CopilotMaterializationError, match="does not match"):
        materialize_copilot_attempt(attempt)


def test_materialization_refuses_changed_source(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, _history_records())
    source = evidence.source_artifacts[0]
    object.__setattr__(
        evidence, "_source_artifacts", (replace(source, content=source.content + b" "),)
    )
    with pytest.raises(CopilotMaterializationError) as changed:
        materialize_copilot_attempt(_attempt(evidence))
    assert changed.value.code is CopilotMaterializationErrorCode.CHANGED_EVIDENCE


def test_reconstructed_prefix_parse_refusal_is_sanitized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.runner.copilot.materialize as materialize

    evidence = _evidence(tmp_path, _history_records())

    def refuse(_content: bytes) -> None:
        raise AdapterError(AdapterErrorCode.INVALID_SESSION, "malformed retained relationships")

    monkeypatch.setattr(materialize, "parse_session_bytes", refuse)
    with pytest.raises(CopilotMaterializationError) as caught:
        materialize.materialize_copilot_attempt(_attempt(evidence))
    assert caught.value.code is CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT
    assert "malformed retained relationships" not in str(caught.value)


@pytest.mark.parametrize("kind", ["user.message", "assistant.message"])
def test_removal_omits_only_selected_records_and_keeps_native_ids_and_parent_metadata(
    tmp_path: Path, kind: str
) -> None:
    records = _history_records()
    records[2]["parentId"] = records[1]["id"]
    evidence = _evidence(tmp_path, records)
    node = next(node for node in evidence.context.nodes if node.kind == kind)
    attempt = _attempt(evidence, node.id)

    result = materialize_copilot_attempt(attempt)

    removed = set(attempt.candidate.removed_context_ids)
    expected = b"".join(
        line
        for node, line in zip(
            evidence.context.nodes,
            evidence.source_artifacts[0].content.splitlines(keepends=True),
            strict=False,
        )
        if node.id not in removed
    )
    assert evidence.decision is not None
    expected += evidence.source_artifacts[0].content.splitlines(keepends=True)[
        evidence.decision.selector.context_before_line - 1
    ]
    assert result.native_session == expected
    assert _native_records(result.native_session)[-1]["id"] == records[9]["id"]


@pytest.mark.parametrize(
    "remove_kind", ["tool.execution_start", "tool.execution_complete", "trigger"]
)
def test_refuses_partial_tool_work_or_removed_current_input(
    tmp_path: Path, remove_kind: str
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    node = (
        evidence.context.nodes[-1]
        if remove_kind == "trigger"
        else next(node for node in evidence.context.nodes if node.kind == remove_kind)
    )

    with pytest.raises(CopilotMaterializationError) as refused:
        materialize_copilot_attempt(_attempt(evidence, node.id))

    expected = (
        CopilotMaterializationErrorCode.MISSING_TRIGGER
        if remove_kind == "trigger"
        else CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT
    )
    assert refused.value.code is expected


def test_source_content_references_prevent_dangling_frozen_skill_deliveries(tmp_path: Path) -> None:
    import hashlib

    records = _history_records()
    body = "Fixture skill body."
    records.insert(8, _record(12, "skill.invoked", {"content": body, "name": "fixture-skill"}))
    records.insert(
        9,
        _record(
            13,
            "skill.context_delivered_ref",
            {
                "contentId": "sha256:" + hashlib.sha256(body.encode()).hexdigest(),
                "prefix": "Fixture prefix.",
                "suffix": "",
            },
        ),
    )
    evidence = _evidence(tmp_path, records)
    body_node = next(node for node in evidence.context.nodes if node.kind == "skill.invoked")
    delivery = next(
        node for node in evidence.context.nodes if node.kind == "skill.context_delivered_ref"
    )
    assert body_node.id in delivery.depends_on

    with pytest.raises(ValueError, match="protected or frozen"):
        _attempt(evidence, body_node.id)


def test_unknown_source_record_references_are_not_silently_orphaned(tmp_path: Path) -> None:
    records = _history_records()
    records.insert(
        8, _record(12, "fixture.unknown_event", {"sourceRecord": records[1]["id"], "opaque": True})
    )
    evidence = _evidence(tmp_path, records)
    user = next(node for node in evidence.context.nodes if node.kind == "user.message")

    with pytest.raises(ValueError, match="protected or frozen"):
        _attempt(evidence, user.id)


def test_materialization_repr_hides_native_session_and_captured_system_content(
    tmp_path: Path,
) -> None:
    records = _history_records()
    records.insert(
        8, _record(12, "system.message", {"role": "system", "content": "Private system guidance."})
    )
    result = materialize_copilot_attempt(_attempt(_evidence(tmp_path, records)))

    rendered = repr(result)
    assert "Private historical prompt" not in rendered
    assert "Private tool result" not in rendered
    assert "Private system guidance" not in rendered


@pytest.mark.parametrize("mismatch", ["boundary", "turn"])
def test_materialization_preserves_boundary_error_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str
) -> None:
    evidence = _evidence(tmp_path, _direct_records())
    attempt = _attempt(evidence)
    decision = evidence.decision
    assert decision is not None
    update = {"context_before_line": 1} if mismatch == "boundary" else {"turn_id": "other-turn"}
    changed = decision.model_copy(update={"selector": decision.selector.model_copy(update=update)})

    def selected_decision(_evidence: CaseEvidence) -> DecisionEvidence:
        return changed

    monkeypatch.setattr(CaseEvidence, "decision", property(selected_decision))
    session = parse_session(tmp_path / "events.jsonl")
    with pytest.raises(CopilotMaterializationError) as captured:
        _materialize_session(attempt, session)
    assert captured.value.code is CopilotMaterializationErrorCode.AMBIGUOUS_BOUNDARY
    assert str(captured.value) == (
        "the Copilot context graph does not match the selected boundary"
        if mismatch == "boundary"
        else "the selected Copilot decision has no supported native input boundary"
    )
    assert captured.value.__cause__ is None


@pytest.mark.parametrize("graph_change", ["reordered", "missing-earlier", "missing-input", "empty"])
def test_partial_or_reordered_graph_preserves_text_discovery_and_native_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_change: str
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    attempt = _attempt(evidence)
    decision = evidence.decision
    assert decision is not None
    session = parse_session(tmp_path / "events.jsonl")
    nodes = evidence.context.nodes
    input_line = decision.selector.context_before_line - 1
    prior_user_ids = {
        node.id
        for node in nodes
        if node.kind == "user.message"
        and node.selector is not None
        and node.selector.line != input_line
    }
    if graph_change == "reordered":
        changed_nodes = tuple(reversed(nodes))
    elif graph_change == "missing-earlier":
        changed_nodes = nodes[1:]
    elif graph_change == "missing-input":
        changed_nodes = tuple(
            node for node in nodes if node.selector is None or node.selector.line != input_line
        )
    else:
        changed_nodes = ()
    # model_copy deliberately bypasses graph ordering checks to exercise the native boundary.
    changed_context = evidence.context.model_copy(update={"nodes": changed_nodes})
    sites = editable_session_text(session, decision.selector, changed_context)
    assert {site.context_id for site in sites} == (
        set() if graph_change == "empty" else prior_user_ids
    )

    def selected_context(_evidence: CaseEvidence) -> ContextGraph:
        return changed_context

    monkeypatch.setattr(CaseEvidence, "context", property(selected_context))
    with pytest.raises(CopilotMaterializationError) as captured:
        _materialize_session(attempt, session)
    assert captured.value.code is CopilotMaterializationErrorCode.AMBIGUOUS_BOUNDARY
    assert str(captured.value) == (
        "the Copilot context graph does not match its source records"
        if graph_change == "reordered"
        else "the Copilot context graph does not match the selected boundary"
    )
    assert captured.value.__cause__ is None


@pytest.mark.parametrize("shell_action", [False, True])
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
@pytest.mark.parametrize("remove_all", [False, True])
def test_tool_span_preserves_every_other_native_value_and_source(
    tmp_path: Path, shell_action: bool, line_ending: str, remove_all: bool
) -> None:
    records = _history_records()
    text = 'Keep Ω and e\u0301.\r\nRemove \\"quoted\\" detail 🐍.\nLast line.'
    records[5]["data"].update(
        success=False,
        error={"code": "fixture-error", "message": "Fixture failure detail."},
        result={
            "content": text,
            "detailedContent": text,
            "metadata": {"fixture": [1, True, None]},
        },
    )
    if shell_action:
        records[-2]["data"].update(
            content="",
            toolRequests=[
                {
                    "toolCallId": "80000000-0000-4000-8000-000000000099",
                    "name": "bash",
                    "arguments": {"command": "pwd"},
                }
            ],
        )
        records[-2]["data"].pop("phase")
    evidence = _evidence(tmp_path, records, line_ending=line_ending)
    source_before = (tmp_path / "events.jsonl").read_bytes()
    artifacts_before = evidence.source_artifacts
    baseline = materialize_copilot_attempt(_attempt(evidence))
    site = evidence.editable_tool_output_text()[0]
    descriptor = evidence.tool_output_text_fields()[0]
    assert descriptor.field_path == "/data/result/content"
    assert descriptor.original_utf8_bytes == len(text.encode())
    assert descriptor.original_codepoints == len(text)
    start, end = (0, len(text)) if remove_all else (text.index("Remove"), text.index("Last"))
    edit = descriptor.removal(site.original_text, start=start, end=end)

    result = materialize_copilot_attempt(_attempt(evidence, mutation=TextMutation(edits=(edit,))))

    expected = _native_records(baseline.native_session)
    expected[5]["data"]["result"]["content"] = text[:start] + text[end:]
    assert _native_records(result.native_session) == expected
    original_lines = baseline.native_session.splitlines(keepends=True)
    actual_lines = result.native_session.splitlines(keepends=True)
    assert [
        i
        for i, (left, right) in enumerate(zip(original_lines, actual_lines, strict=True))
        if left != right
    ] == [5]
    assert actual_lines[5].endswith(line_ending.encode())
    assert (tmp_path / "events.jsonl").read_bytes() == source_before
    assert evidence.source_artifacts == artifacts_before
    assert materialize_copilot_attempt(_attempt(evidence)) == baseline


@pytest.mark.parametrize(
    "result",
    [
        {"detailedContent": "Display only."},
        {"content": [{"type": "text", "text": "Structured result."}]},
        {"content": {"text": "Structured result."}},
        {"content": None},
    ],
)
def test_tool_span_discovery_excludes_display_and_structured_results(
    tmp_path: Path, result: dict[str, Any]
) -> None:
    records = _history_records()
    records[5]["data"]["result"] = result
    evidence = _evidence(tmp_path, records)
    assert evidence.editable_tool_output_text() == ()
    assert evidence.tool_output_text_fields() == ()


@pytest.mark.parametrize("node_change", [{"mutable": False}, {"protected": True}])
def test_tool_span_discovery_excludes_protected_or_immutable_nodes(
    tmp_path: Path, node_change: dict[str, bool]
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    assert evidence.decision is not None
    session = parse_session(tmp_path / "events.jsonl")
    context = evidence.context.model_copy(
        update={
            "nodes": tuple(
                node.model_copy(update=node_change)
                if node.kind == "tool.execution_complete"
                else node
                for node in evidence.context.nodes
            )
        }
    )
    assert editable_tool_output_text(session, evidence.decision.selector, context) == ()


def test_tool_span_discovery_and_native_overlay_protect_fixed_tool_input(tmp_path: Path) -> None:
    prior = _evidence(tmp_path / "prior", _history_records())
    site = prior.editable_tool_output_text()[0]
    edit = prior.tool_output_text_fields()[0].removal(site.original_text, start=0, end=7)
    records = _history_records()
    # A continuation following the historical tool completion makes that completion the trigger.
    records[8:10] = [_turn_record(9, 2, start=True)]
    evidence = _evidence(tmp_path, records)
    assert evidence.editable_tool_output_text() == ()
    assert evidence.tool_output_text_fields() == ()
    attempt = _attempt(evidence)
    object.__setattr__(
        attempt,
        "candidate",
        attempt.candidate.model_copy(update={"mutation": TextMutation(edits=(edit,))}),
    )
    with pytest.raises(CopilotMaterializationError) as caught:
        _materialize_session(attempt, parse_session(tmp_path / "events.jsonl"))
    assert caught.value.code is CopilotMaterializationErrorCode.MISSING_TRIGGER


def test_tool_span_selects_one_uniquely_paired_result_of_multiple_calls(tmp_path: Path) -> None:
    records = _history_records()
    second_id = "80000000-0000-4000-8000-000000000002"
    records[3]["data"]["toolRequests"].append(
        {"toolCallId": second_id, "name": "fixture_tool", "arguments": {}}
    )
    records[6:6] = [
        _record(
            20,
            "tool.execution_start",
            {"toolCallId": second_id, "turnId": records[4]["data"]["turnId"]},
        ),
        _record(
            21,
            "tool.execution_complete",
            {
                "toolCallId": second_id,
                "turnId": records[5]["data"]["turnId"],
                "result": {"content": "Second result remains fixed."},
            },
        ),
    ]
    evidence = _evidence(tmp_path, records)
    fields = evidence.tool_output_text_fields()
    assert len(fields) == 2
    site = evidence.editable_tool_output_text()[1]
    edit = fields[1].removal(site.original_text, start=0, end=7)
    baseline = materialize_copilot_attempt(_attempt(evidence))
    changed = materialize_copilot_attempt(_attempt(evidence, mutation=TextMutation(edits=(edit,))))
    expected = _native_records(baseline.native_session)
    expected[7]["data"]["result"]["content"] = "result remains fixed."
    assert _native_records(changed.native_session) == expected


@pytest.mark.parametrize("relationship", ["duplicate-request", "orphan-completion"])
def test_tool_span_fields_require_unambiguous_native_pairing(
    tmp_path: Path, relationship: str
) -> None:
    records = _history_records()
    if relationship == "duplicate-request":
        records[3]["data"]["toolRequests"] *= 2
    else:
        records[5]["data"]["toolCallId"] = "80000000-0000-4000-8000-000000000099"
    with pytest.raises(AdapterError):
        _evidence(tmp_path, records)


@pytest.mark.parametrize(
    "change",
    [
        {"field_id": "tool-output-text-" + "0" * 64},
        {"original_text_digest": "0" * 64},
        {"removed_text_digest": "0" * 64},
        {"end": 10000},
    ],
)
def test_tool_span_rejects_stale_or_foreign_binding_before_materialization(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    evidence = _evidence(tmp_path, _history_records())
    original = _attempt(evidence)
    site = evidence.editable_tool_output_text()[0]
    descriptor = evidence.tool_output_text_fields()[0]
    edit = descriptor.removal(site.original_text, start=0, end=7).model_copy(update=change)
    with pytest.raises(MutationError):
        prepare_candidate(evidence, original.execution_plan, mutation=TextMutation(edits=(edit,)))


def test_tool_span_refuses_removed_parent_and_forged_source_identity(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path, _history_records())
    original = _attempt(evidence)
    site = evidence.editable_tool_output_text()[0]
    edit = evidence.tool_output_text_fields()[0].removal(site.original_text, start=0, end=7)
    mutation = TextMutation(edits=(edit,))
    with pytest.raises(MutationError, match="whole-record dependency closure"):
        prepare_candidate(evidence, original.execution_plan, (site.context_id,), mutation=mutation)
    attempt = _attempt(evidence, mutation=mutation)
    object.__setattr__(
        attempt,
        "candidate",
        attempt.candidate.model_copy(update={"source_artifact_digests": ("0" * 64,)}),
    )
    with pytest.raises(CopilotMaterializationError) as caught:
        materialize_copilot_attempt(attempt)
    assert caught.value.code is CopilotMaterializationErrorCode.CHANGED_EVIDENCE


@pytest.mark.parametrize(
    "source", ["hostInstructionsBefore", "hostInstructionsAfter", "skill.invoked"]
)
def test_removing_last_instruction_source_cannot_enable_fresh_guidance(
    tmp_path: Path, source: str
) -> None:
    records = _history_records()
    if source == "skill.invoked":
        records.insert(8, _record(12, source, {"content": "Fixture skill.", "name": "fixture"}))
        kind = source
    else:
        records[1]["data"][source] = [
            {"messageId": "fixture", "role": "developer", "content": "Fixture guidance."}
        ]
        kind = "user.message"
    evidence = _evidence(tmp_path, records)
    node = next(node for node in evidence.context.nodes if node.kind == kind)
    materialize_copilot_attempt(_attempt(evidence))
    with pytest.raises(CopilotMaterializationError, match="instruction context") as caught:
        materialize_copilot_attempt(_attempt(evidence, node.id))
    assert caught.value.code == CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT


@pytest.mark.parametrize("keep_instructions", [False, True])
def test_prior_user_removal_preserves_guidance_eligibility(
    tmp_path: Path, keep_instructions: bool
) -> None:
    records = _history_records()
    if keep_instructions:
        for index in (1, 8):
            records[index]["data"]["hostInstructionsBefore"] = [
                {
                    "messageId": f"fixture-{index}",
                    "role": "developer",
                    "content": "Fixture guidance.",
                }
            ]
    evidence = _evidence(tmp_path, records)
    prior = next(node for node in evidence.context.nodes if node.kind == "user.message")
    candidate = materialize_copilot_attempt(_attempt(evidence, prior.id))
    assert b"Private historical prompt." not in candidate.native_session
    assert (b"fixture-8" in candidate.native_session) is keep_instructions


def test_restored_instruction_update_is_not_treated_as_fresh_runtime_guidance(
    tmp_path: Path,
) -> None:
    records = _direct_records()
    records.insert(1, _record(9, "instruction.update", {"content": "Fixture archived guidance."}))
    evidence = _evidence(tmp_path, records)
    with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics") as caught:
        materialize_copilot_attempt(_attempt(evidence))
    assert caught.value.code == CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT


def _add_restored_guidance(records: list[dict[str, Any]]) -> None:
    instruction = _record(
        21,
        "instruction.update",
        {
            "authority": "runtime",
            "boundary": "nextModelRequest",
            "content": "Fixture sandbox.",
            "fallback": "rebuildSystemPrompt",
            "lifetime": "persistent",
            "name": "sandbox-guidance",
        },
    )
    records[1:1] = [_record(20, "session.context_changed", {"cwd": "/fixture"}), instruction]
    system = _record(12, "system.message", {"role": "system", "content": "Fixture system."})
    records.insert(4, system)


@pytest.mark.parametrize("kind", ["model.message", "skill.invoked"])
def test_restored_guidance_rejects_unverifiable_history_even_if_removed(
    tmp_path: Path, kind: str
) -> None:
    records = _direct_records()
    _add_restored_guidance(records)
    records.insert(5, _record(22, kind, {"content": "Fixture history.", "name": "fixture"}))
    evidence = _evidence(tmp_path, records)
    node = next(node for node in evidence.context.nodes if node.kind == kind)
    for removals in ((), (node.id,)):
        with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
            materialize_copilot_attempt(_attempt(evidence, *removals))


def _restored_tool_history() -> list[dict[str, Any]]:
    records = _history_records()
    records[3]["data"]["content"] = ""
    del records[8]  # The tool completion is the fixed input.
    _add_restored_guidance(records)
    return records


def _assert_unsupported_batch(tmp_path: Path, records: list[dict[str, Any]]) -> None:
    evidence = _evidence(tmp_path, records)
    batch = next(node.id for node in evidence.context.nodes if node.kind == "assistant.message")
    for removals in ((), (batch,)):
        with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
            materialize_copilot_attempt(_attempt(evidence, *removals))


@pytest.mark.parametrize(
    "kind",
    [
        "user.message",
        "system.message",
        "assistant.message",
        "tool.execution_start",
        "tool.execution_complete",
    ],
)
@pytest.mark.parametrize("marker", ["agentId", "data.agentId", "data.parentToolCallId"])
@pytest.mark.parametrize("restored", [False, True])
def test_guidance_rejects_subagent_history(
    tmp_path: Path, kind: str, marker: str, restored: bool
) -> None:
    records = _restored_tool_history()
    if not restored:
        records = [record for record in records if record["type"] != "instruction.update"]
    record = next(record for record in records if record["type"] == kind)
    owner = record["data"] if marker.startswith("data.") else record
    owner[marker.removeprefix("data.")] = "other"
    _assert_unsupported_batch(tmp_path, records)


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("request", "type", "custom"),
        ("request", "type", None),
        ("request", "caller", {"type": "program", "callerId": "fixture"}),
        ("request", "mcpServerName", "fixture"),
        ("assistant.message", "serverTools", {"provider": "openai", "items": [{}]}),
        ("tool.execution_start", "programToolCallId", "fixture"),
        ("tool.execution_start", "mcpToolName", "read"),
        ("tool.execution_complete", "programToolCallId", "fixture"),
        ("tool.execution_complete", "isUserRequested", True),
    ],
)
def test_restored_batch_requires_direct_function_calls_even_if_removed(
    tmp_path: Path, kind: str, field: str, value: object
) -> None:
    records = _restored_tool_history()
    event = "assistant.message" if kind == "request" else kind
    data = next(row["data"] for row in records if row["type"] == event)
    target = data["toolRequests"][0] if kind == "request" else data
    target[field] = value
    _assert_unsupported_batch(tmp_path, records)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("contents", [{"type": "image", "mimeType": "image/png", "data": "YWJj"}]),
        ("contents", [{"type": "audio", "mimeType": "audio/wav", "data": "YWJj"}]),
        ("contents", [{"type": "text", "text": "Additional evidence."}]),
        ("citableSources", [{"id": "source", "content": "Additional evidence."}]),
        ("toolReferences", ["deferred_tool"]),
        ("mcpMeta", {"fixture": True}),
        ("mcpResultMeta", {"fixture": True}),
    ],
)
def test_restored_batch_refuses_unsupported_results_even_if_removed(
    tmp_path: Path, field: str, value: object
) -> None:
    records = _restored_tool_history()
    result = next(
        row["data"]["result"] for row in records if row["type"] == "tool.execution_complete"
    )
    result[field] = value
    _assert_unsupported_batch(tmp_path, records)


_NO_TRUNCATION = {
    "performedBy": "fixture",
    "tokenLimit": 100,
    "messagesRemovedDuringTruncation": 0,
    "tokensRemovedDuringTruncation": 0,
    "preTruncationMessagesLength": 4,
    "postTruncationMessagesLength": 4,
    "preTruncationTokensInMessages": 50,
    "postTruncationTokensInMessages": 50,
}


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("session.context_cleared", {"messagesCleared": 2}),
        ("session.snapshot_rewind", {"eventsRemoved": 2, "upToEventId": "fixture"}),
        ("session.compaction_complete", {"success": True, "outcome": "applied"}),
        ("session.compaction_complete", {"success": True}),
        ("session.compaction_complete", {"success": False, "outcome": "applied"}),
        ("session.truncation", {**_NO_TRUNCATION, "messagesRemovedDuringTruncation": 1}),
        ("session.truncation", {**_NO_TRUNCATION, "tokensRemovedDuringTruncation": 1}),
        ("session.truncation", {**_NO_TRUNCATION, "postTruncationMessagesLength": 3}),
        ("session.truncation", {**_NO_TRUNCATION, "postTruncationTokensInMessages": 49}),
        ("session.truncation", {**_NO_TRUNCATION, "messagesRemovedDuringTruncation": False}),
        ("session.truncation", {}),
        ("session.future_event", {}),
    ],
)
def test_restored_guidance_refuses_unverified_history_changes(
    tmp_path: Path, kind: str, data: dict[str, Any]
) -> None:
    records = _direct_records()
    _add_restored_guidance(records)
    records.insert(5, _record(22, kind, data))
    with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
        materialize_copilot_attempt(_attempt(_evidence(tmp_path, records)))


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("session.compaction_complete", {"success": False}),
        ("session.compaction_complete", {"success": True, "outcome": "discarded"}),
        ("session.truncation", _NO_TRUNCATION),
    ],
)
def test_restored_guidance_retains_history_when_nothing_was_removed(
    tmp_path: Path, kind: str, data: dict[str, Any]
) -> None:
    records = _restored_tool_history()
    event = _record(22, kind, data)
    records.insert(-3, event)
    result = materialize_copilot_attempt(_attempt(_evidence(tmp_path, records)))
    assert event in _native_records(result.native_session)


@pytest.mark.parametrize("change", ["empty", "duplicate", "valid"])
def test_restored_guidance_checks_edited_task_before_tool_continuation(
    tmp_path: Path, change: str
) -> None:
    records = _restored_tool_history()
    evidence = _evidence(tmp_path, records)
    site = evidence.editable_text()[0]
    if change == "empty":
        catalog = evidence.text_sections()[0]
        edit = catalog.removal(tuple(section.id for section in catalog.sections))
        mutation = TextMutation(edits=(edit,))
    else:
        append = TextAppend(
            context_id=site.context_id,
            content_index=0,
            original_text_digest=content_digest(site.original_text),
            text="Fixture sandbox." if change == "duplicate" else " Additional detail.",
        )
        mutation = TextMutation(edits=(append,))
    attempt = _attempt(evidence, mutation=mutation)
    if change == "valid":
        result = materialize_copilot_attempt(attempt)
        assert _native_records(result.native_session)[3]["data"]["content"] == (
            site.original_text + " Additional detail."
        )
    else:
        with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
            materialize_copilot_attempt(attempt)


@pytest.mark.parametrize(
    ("attachments", "supported"),
    [
        (None, True),
        ([], True),
        ({}, False),
        ([{"type": "file", "path": "/fixture/a", "displayName": "a"}], False),
    ],
)
def test_restored_task_requires_text_only_input(
    tmp_path: Path, attachments: object, supported: bool
) -> None:
    records = _direct_records()
    _add_restored_guidance(records)
    records[3]["data"]["attachments"] = attachments
    attempt = _attempt(_evidence(tmp_path, records))
    if supported:
        materialize_copilot_attempt(attempt)
    else:
        with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
            materialize_copilot_attempt(attempt)


@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "missing-system",
        "duplicate",
        "late",
        "ephemeral",
        "unknown",
        "changed-role",
        "skill.context_delivered",
        "skill.context_delivered_ref",
        "hostInstructionsBefore",
        "hostInstructionsAfter",
        "new-task",
    ],
)
def test_captured_guidance_requires_the_initial_single_task_prefix(
    tmp_path: Path,
    change: str,
) -> None:
    records = _direct_records()
    _add_restored_guidance(records)
    instruction, system = records[2], records[4]
    if change == "missing-system":
        del records[4]
    elif change == "duplicate":
        records.insert(5, _record(13, "instruction.update", instruction["data"]))
    elif change == "late":
        records.insert(4, records.pop(2))
    elif change == "ephemeral":
        instruction["ephemeral"] = True
    elif change == "unknown":
        instruction["data"]["name"] = "custom"
    elif change == "changed-role":
        system["data"]["role"] = "developer"
    elif change in ("skill.context_delivered", "skill.context_delivered_ref"):
        field = "contentId" if change == "skill.context_delivered_ref" else "content"
        records.insert(5, _record(22, change, {field: "fixture", "source": "fixture"}))
    elif change in ("hostInstructionsBefore", "hostInstructionsAfter"):
        records[3]["data"][change] = [
            {"messageId": "fixture", "role": "developer", "content": "Fixture guidance."}
        ]
    elif change == "new-task":
        records.insert(5, _user(13, 1, "Later task"))
    evidence = _evidence(tmp_path, records)
    if change == "valid":
        result = materialize_copilot_attempt(_attempt(evidence))
        assert result.system_message == system["data"]["content"]
        assert result.native_session == b"".join(
            (tmp_path / "events.jsonl").read_bytes().splitlines(keepends=True)[:6]
        )
    else:
        with pytest.raises(CopilotMaterializationError, match="unsupported replay semantics"):
            materialize_copilot_attempt(_attempt(evidence))
