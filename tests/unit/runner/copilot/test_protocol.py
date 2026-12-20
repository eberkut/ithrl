from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from ithrl.runner.contracts import TokenUsage, ToolCall
from ithrl.runner.copilot import worker
from ithrl.runner.copilot.protocol import CopilotProtocolError, parse_output
from ithrl.runner.copilot.protocol.contracts import (
    MAX_COMMAND_DESCRIPTION_LENGTH,
    MAX_COMMANDS,
    MAX_ID_LENGTH,
    MAX_OUTPUT_EVENTS,
    MAX_OUTPUT_LINE_BYTES,
)
from ithrl.runner.copilot.protocol.parser import parse_output_free_timeout, physical_forward_count

MODEL = "fixture-model"
TURN = "fixture-turn"
NATIVE = b'{"type":"session.start"}\n'
SYSTEM = "Captured fixture guidance"


def _event(kind: str, **data: object) -> dict[str, Any]:
    return {"type": kind, "data": data}


def _receipt(kind: str, **fields: object) -> dict[str, Any]:
    return {"type": f"ithrl.copilot.{kind}", "schema_version": 1, **fields}


def _input() -> dict[str, Any]:
    return _receipt(
        "input",
        native_session_sha256=hashlib.sha256(NATIVE).hexdigest(),
        native_session_bytes=len(NATIVE),
        system_message_sha256=hashlib.sha256(SYSTEM.encode()).hexdigest(),
        new_user_messages=0,
    )


def _complete() -> dict[str, Any]:
    return _receipt(
        "complete",
        provider_calls_started=1,
        requests_rejected=0,
        websockets_rejected=0,
        permissions_denied=0,
        request_sha256="a" * 64,
        success=True,
    )


def _events(*, shell_target: bool = False, usage: bool = False) -> list[dict[str, Any]]:
    events = [
        _input(),
        _event("session.resume", eventCount=3),
        _event("system.message", content=SYSTEM),
        _event("pending_messages.modified"),
        _event("assistant.turn_start", turnId=TURN),
        _event("model.call_start", turnId=TURN, model=MODEL),
        _receipt("forward", provider_calls_started=1, request_sha256="a" * 64),
        _event("model.call_finished", turnId=TURN, outcome="success"),
    ]
    if usage:
        events.append(
            _event(
                "assistant.usage", model=MODEL, inputTokens=100, outputTokens=12, cacheReadTokens=3
            )
        )
    request = {"name": "bash", "toolCallId": "call-1", "arguments": {"command": "pwd"}}
    events.append(
        _event(
            "assistant.message",
            messageId="message-1",
            turnId=TURN,
            model=MODEL,
            content="" if shell_target else "Fixture complete.",
            toolRequests=[request] if shell_target else [],
        )
    )
    events.append(_event("model.call_final_result", model=MODEL, result="success", isByok=False))
    if shell_target:
        events.extend(
            [
                _event(
                    "tool.execution_start",
                    toolCallId="call-1",
                    toolName="bash",
                    turnId=TURN,
                    model=MODEL,
                    arguments=request["arguments"],
                ),
                _event(
                    "tool.execution_complete",
                    toolCallId="call-1",
                    turnId=TURN,
                    model=MODEL,
                    success=False,
                    error={"code": "denied"},
                ),
            ]
        )
    else:
        events.extend(
            [
                _event("assistant.turn_end", turnId=TURN),
                _event("assistant.idle"),
                _event("session.idle"),
            ]
        )
    return [*events, _complete()]


def _parse(events: list[dict[str, Any]], *, shell_target: bool = False):
    return parse_output(
        b"".join(json.dumps(e).encode() + b"\n" for e in events),
        expected="shell-action" if shell_target else "final-response",
        native_session=NATIVE,
        system_message=SYSTEM,
        expected_model=MODEL,
    )


def _native_denial() -> dict[str, Any]:
    message = "Permission denied by fixture policy."
    return {
        "success": False,
        "error": {"code": "denied", "message": message},
        "result": {
            "content": message,
            "detailedContent": message,
            "structuredContent": {"shellId": "fixture-shell"},
        },
    }


def test_native_three_action_denial_wrappers_are_accepted() -> None:
    events = _events(shell_target=True)
    message = next(event["data"] for event in events if event["type"] == "assistant.message")
    message["toolRequests"] = [
        {"toolCallId": f"call-{index}", "name": "bash", "arguments": {"command": "pwd"}}
        for index in range(3)
    ]
    events = events[:-3]
    for request in message["toolRequests"]:
        identity = {"toolCallId": request["toolCallId"], "turnId": TURN, "model": MODEL}
        events.extend(
            [
                _event(
                    "tool.execution_start",
                    **identity,
                    toolName="bash",
                    arguments=request["arguments"],
                ),
                _event("tool.execution_complete", **identity, **_native_denial()),
            ]
        )
    events.append(_complete())
    outcome = _parse(events, shell_target=True)
    assert outcome.actions_requested == outcome.actions_denied == 3


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("assistant.message", "serverTools", {"provider": "openai", "items": [{}]}),
        ("request", "caller", {"type": "program", "callerId": "fixture"}),
        ("request", "mcpServerName", "fixture"),
        ("request", "mcpToolName", "bash"),
        ("tool.execution_start", "programToolCallId", "fixture"),
        ("tool.execution_start", "mcpConfigServerName", "fixture"),
        ("tool.execution_start", "mcpServerDisplayName", "fixture"),
        ("tool.execution_start", "mcpTransport", "stdio"),
        ("tool.execution_start", "mcpConfigSource", "user"),
    ],
)
def test_wrapped_denial_requires_a_direct_native_shell_request_and_start(
    kind: str, field: str, value: object
) -> None:
    events = _events(shell_target=True)
    data = {event["type"]: event["data"] for event in events if "data" in event}
    data["tool.execution_complete"].update(_native_denial())
    target = data["assistant.message"]["toolRequests"][0] if kind == "request" else data[kind]
    target[field] = value
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events, shell_target=True)
    assert caught.value.code == "unsupported-action"


@pytest.mark.parametrize(
    ("path", "value", "accepted"),
    [
        (("result",), None, True),
        (("result",), {}, False),
        (("result",), "Unrelated command output.", False),
        (("success",), True, False),
        (("success",), 0, False),
        (("error", "code"), "failed", False),
        (("error", "message"), "Unrelated command output.", False),
        (("error", "message"), "", False),
        (("error", "message"), None, False),
        (("result", "content"), "Unrelated command output.", False),
        (("result", "content"), 1, False),
        (("result", "detailedContent"), "Unrelated command output.", False),
        (("result", "stdout"), "Unrelated command output.", False),
        (("result", "exitCode"), 0, False),
        (("result", "structuredContent", "shellId"), "", False),
        (("result", "structuredContent", "shellId"), 1, False),
        (("result", "structuredContent"), None, False),
        (("result", "structuredContent", "shellId"), "s" * MAX_ID_LENGTH, True),
        (("result", "structuredContent", "shellId"), "s" * (MAX_ID_LENGTH + 1), False),
        (("result", "structuredContent", "exitCode"), 0, False),
        (("stdout",), "Unrelated command output.", False),
        (("stderr",), "Unrelated command output.", False),
        (("output",), "Unrelated command output.", False),
        (("exitCode",), 0, False),
        (("shellExecution",), {"exitCode": 0}, False),
        (("fileEdits",), [{"path": "fixture.txt"}], False),
        (("toolUsage",), {"calls": 1}, False),
        (("programToolCallId",), "fixture", False),
        (("mcpMeta",), {"fixture": True}, False),
        (("isUserRequested",), True, False),
        (("isUserRequested",), False, True),
        (("parentToolCallId",), "fixture", False),
        (("shellExecution",), None, True),
        (("toolTelemetry",), {"fixture": True}, True),
    ],
)
def test_worker_and_parser_agree_on_denial_only_completion_payloads(
    path: tuple[str, ...], value: object, accepted: bool
) -> None:
    data = _native_denial()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert worker._is_denied_shell_completion(data) is accepted
    events = _events(shell_target=True)
    next(event["data"] for event in events if event["type"] == "tool.execution_complete").update(
        data
    )
    if accepted:
        assert _parse(events, shell_target=True).actions_denied == 1
    else:
        with pytest.raises(CopilotProtocolError) as refused:
            _parse(events, shell_target=True)
        assert refused.value.code == (
            "subagent-event" if path == ("parentToolCallId",) else "action-not-denied"
        )


def test_denial_wrapper_message_is_bounded_before_it_can_prove_denial() -> None:
    data = _native_denial()
    message = "d" * (MAX_OUTPUT_LINE_BYTES + 1)
    data["error"]["message"] = message
    data["result"]["content"] = data["result"]["detailedContent"] = message
    assert not worker._is_denied_shell_completion(data)


def _transport_events() -> list[dict[str, Any]]:
    events = _events()[:7]
    events.insert(
        2,
        _event(
            "session.managed_settings_resolved",
            clientManaged=True,
            bypassPermissionsDisabled=True,
            failClosed=False,
            permissionsContext={
                "permissions": {
                    "disableBypassPermissionsMode": "disable",
                    "disableAssistedPermissionsMode": True,
                    "deny": ["Shell(*)"],
                }
            },
        ),
    )
    complete = _complete()
    complete.update(
        success=False,
        failure_stage="inference-request",
        failure_code="inference-transport-failed",
    )
    return [*events, _event("session.error", message="private fixture failure"), complete]


@pytest.mark.parametrize(
    ("kind", "data", "code"),
    [
        (
            "model.call_finished",
            {"turnId": TURN, "outcome": "failed"},
            "inference-transport-failed",
        ),
        ("model.call_finished", {"turnId": TURN, "outcome": "success"}, "invalid-sequence"),
        ("model.call_finished", {"turnId": "other-turn", "outcome": "failed"}, "turn-mismatch"),
        (
            "model.call_finished",
            {"turnId": TURN, "outcome": "failed", "model": "other-model"},
            "model-mismatch",
        ),
        ("session.error", {"turnId": TURN, "model": MODEL}, "inference-transport-failed"),
        ("session.error", {"turnId": "other-turn", "model": MODEL}, "turn-mismatch"),
    ],
)
def test_transport_failure_native_terminal_event_preserves_bound_identity(
    kind: str, data: dict[str, object], code: str
) -> None:
    events = _transport_events()
    events[-2] = _event(kind, **data)

    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)

    assert caught.value.code == code
    assert caught.value.behavior_output_observed is (code != "inference-transport-failed")


def test_timeout_rejects_a_valid_receipt_for_the_wrong_phase() -> None:
    events = _transport_events()[:-2]
    for kind in ("ithrl.copilot.input", "ithrl.copilot.forward"):
        events[0]["type"] = kind
        assert parse_output_free_timeout(
            b"".join(json.dumps(event).encode() + b"\n" for event in events),
            expected="final-response",
            native_session=NATIVE,
            system_message=SYSTEM,
            expected_model=MODEL,
        ) is (kind == "ithrl.copilot.input")


def test_malformed_first_record_cannot_establish_a_physical_forward_count() -> None:
    output = b"".join(json.dumps(event).encode() + b"\n" for event in _events())
    assert physical_forward_count(output) == 1
    _, separator, later_records = output.partition(b"\n")
    assert physical_forward_count(b'{"private fixture detail"' + separator + later_records) is None


def test_forward_request_digest_requires_lowercase_hex() -> None:
    events = _events()
    assert _parse(events).provider_calls_started == 1
    events[6]["request_sha256"] = events[-1]["request_sha256"] = "A" * 64
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.code == "invalid-sequence"


def test_final_provider_result_can_drain_after_the_denied_action() -> None:
    events = _events(shell_target=True)
    index = next(i for i, event in enumerate(events) if event["type"] == "model.call_final_result")
    result = events.pop(index)
    events.insert(-1, result)

    outcome = _parse(events, shell_target=True)

    assert outcome.actions_requested == outcome.actions_denied == 1
    assert outcome.actions_executed == 0
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 1


@pytest.mark.parametrize("kind", ["assistant.usage", "assistant.reasoning", "assistant.turn_end"])
def test_turn_events_cannot_precede_their_required_lifecycle(kind: str) -> None:
    events = _events()
    event = {
        "assistant.usage": _event("assistant.usage", model=MODEL, inputTokens=1, outputTokens=0),
        "assistant.reasoning": _event(
            "assistant.reasoning", turnId=TURN, model=MODEL, content="", reasoningId="reasoning-1"
        ),
        "assistant.turn_end": _event("assistant.turn_end", turnId=TURN),
    }[kind]
    events.insert(4, event)

    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)

    assert caught.value.code == "invalid-sequence"


@pytest.mark.parametrize("change", [None, "early", "exit-code"])
def test_optional_cli_result_requires_idle_success(change: str | None) -> None:
    events = _events()
    result: dict[str, Any] = {
        "type": "result",
        "exitCode": 0,
        "usage": {},
        "sessionId": "fixture-session",
    }
    if change == "exit-code":
        result["exitCode"] = False
    events.insert(8 if change == "early" else -1, result)

    if change is None:
        assert _parse(events).final_text == "Fixture complete."
    else:
        with pytest.raises(CopilotProtocolError) as caught:
            _parse(events)
        assert caught.value.code == ("invalid-sequence" if change == "early" else "invalid-result")


@pytest.mark.parametrize("change", ["duplicate-start", "completion-before-start"])
def test_action_denial_requires_one_prior_matching_start(change: str) -> None:
    events = _events(shell_target=True)
    start = next(i for i, event in enumerate(events) if event["type"] == "tool.execution_start")
    if change == "duplicate-start":
        events.insert(start + 1, events[start])
    else:
        events[start], events[start + 1] = events[start + 1], events[start]

    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events, shell_target=True)

    assert caught.value.code == "invalid-sequence"


def test_pre_denial_background_task_metadata_must_be_empty() -> None:
    events = _events(shell_target=True)
    complete = next(
        i for i, event in enumerate(events) if event["type"] == "tool.execution_complete"
    )
    background = _event("session.background_tasks_changed")
    events.insert(complete, background)
    control = _parse(events, shell_target=True)
    assert control.actions_requested == control.actions_denied == 1

    background["data"]["tasks"] = ["unverified-task"]
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events, shell_target=True)

    assert caught.value.code == "invalid-sequence"


def test_usage_checkpoint_requires_the_completed_turn_before_idle() -> None:
    events = _events()
    idle = next(i for i, event in enumerate(events) if event["type"] == "assistant.idle")
    checkpoint = _event("session.usage_checkpoint")
    events.insert(idle, checkpoint)
    assert _parse(events).final_text == "Fixture complete."

    events[idle - 1], events[idle] = events[idle], events[idle - 1]
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)

    assert caught.value.code == "invalid-sequence"


def test_idle_cannot_precede_native_turn_completion() -> None:
    events = _events()
    assert _parse(events).final_text == "Fixture complete."
    idle = next(i for i, event in enumerate(events) if event["type"] == "assistant.idle")
    events[idle - 1], events[idle] = events[idle], events[idle - 1]

    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)

    assert caught.value.code == "invalid-sequence"


def test_provider_final_result_cannot_arrive_after_turn_completion() -> None:
    events = _events()
    assert _parse(events).final_text == "Fixture complete."
    result = next(i for i, event in enumerate(events) if event["type"] == "model.call_final_result")
    events[result], events[result + 1] = events[result + 1], events[result]

    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)

    assert caught.value.code == "invalid-sequence"


@pytest.mark.parametrize(
    ("defect", "code"),
    [
        ("duplicate-input", "invalid-sequence"),
        ("action-request", "unexpected-action"),
        ("tool-completion", "invalid-sequence"),
        ("missing-native-call", "missing-provider-evidence"),
    ],
)
def test_final_response_refuses_misplaced_actions_and_missing_native_call_evidence(
    defect: str, code: str
) -> None:
    events = _events()
    assert _parse(events).provider_calls_started == 1
    if defect == "duplicate-input":
        events.insert(1, events[0].copy())
    elif defect == "action-request":
        message = next(event for event in events if event["type"] == "assistant.message")
        shell_message = next(
            event for event in _events(shell_target=True) if event["type"] == "assistant.message"
        )
        message["data"]["toolRequests"] = shell_message["data"]["toolRequests"]
    elif defect == "tool-completion":
        complete = next(
            event
            for event in _events(shell_target=True)
            if event["type"] == "tool.execution_complete"
        )
        index = next(i for i, event in enumerate(events) if event["type"] == "assistant.message")
        events.insert(index, complete)
    else:
        forward = next(event for event in events if event["type"] == "ithrl.copilot.forward")
        events = [events[0], forward, events[-1]]
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "extra",
    [None, "response", "assistant.message", "assistant.reasoning", "partial-line", "failure"],
)
def test_timeout_prefix_requires_bound_output_free_pre_response_dispatch(extra: str | None) -> None:
    events = _transport_events()[:-2]
    if extra == "response":
        events.append(_receipt("response", request_sha256="a" * 64, status_code=200))
    elif extra == "failure":
        events.append(_event("model.call_failure"))
    elif extra is not None and extra != "partial-line":
        events.append(_event(extra, content="private partial output"))
    output = b"".join(json.dumps(e).encode() + b"\n" for e in events)
    if extra == "partial-line":
        output += b'{"type":"assistant.message"'
    assert parse_output_free_timeout(
        output,
        expected="final-response",
        native_session=NATIVE,
        system_message=SYSTEM,
        expected_model=MODEL,
    ) is (extra is None)
    assert not parse_output_free_timeout(
        output,
        expected="final-response",
        native_session=b"other input",
        system_message=SYSTEM,
        expected_model=MODEL,
    )


@pytest.mark.parametrize("invalid", [None, "digest", "duplicate", "status", "before-forward"])
def test_response_receipt_requires_one_matching_post_dispatch_response(invalid: str | None) -> None:
    events = _events()
    response = _receipt("response", request_sha256="a" * 64, status_code=200)
    if invalid == "digest":
        response["request_sha256"] = "b" * 64
    elif invalid == "status":
        response["status_code"] = True
    index = 6 if invalid == "before-forward" else 7
    events[index:index] = [response, response] if invalid == "duplicate" else [response]
    if invalid is None:
        assert _parse(events).provider_calls_completed == 1
    else:
        with pytest.raises(CopilotProtocolError):
            _parse(events)


@pytest.mark.parametrize("native_failure_event", [False, True])
def test_output_free_typed_transport_failure_proves_one_bound_request(
    native_failure_event: bool,
) -> None:
    events = _transport_events()
    if not native_failure_event:
        del events[-2]
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.code == "inference-transport-failed"
    assert caught.value.behavior_output_observed is False
    assert "private fixture failure" not in str(caught.value)


def test_transport_failure_preserves_pre_dispatch_native_metadata() -> None:
    events = _transport_events()
    index = next(i for i, event in enumerate(events) if event["type"] == "ithrl.copilot.forward")
    events[index:index] = [
        _event("session.usage_info", currentTokens=100),
        _event("session.mcp_server_status_changed", status="disconnected"),
        _event("session.mcp_server_tools_loaded", tools=[]),
        _event("model.turn_started"),
        _event("model.model_call_started"),
    ]
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.code == "inference-transport-failed"
    assert caught.value.behavior_output_observed is False


def test_projected_telemetry_preserves_behavior_and_refuses_output_free_recovery() -> None:
    telemetry: dict[str, object] = {
        "type": "model.future_telemetry",
        "data": {"content": "fixture-private-response" * 100_000},
    }
    events = _events(usage=True)
    expected = _parse(events)
    events.insert(-1, telemetry)
    projected = [worker._project_native_event(event) for event in events]
    assert _parse(projected) == expected
    assert expected.final_text == "Fixture complete."
    transport_events = _transport_events()
    transport_events.insert(-1, worker._project_native_event(telemetry))
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(transport_events)
    assert caught.value.behavior_output_observed is True


@pytest.mark.parametrize(
    "change",
    [
        "assistant.message",
        "assistant.reasoning",
        "tool.execution_start",
        "unknown-event",
        "policy",
        "system",
        "model",
        "request",
        "rejections",
        "permissions",
        "input",
        "post-dispatch-usage",
        "agentId",
        "parentToolCallId",
    ],
)
def test_transport_replacement_refuses_captured_output_or_unsafe_proof(change: str) -> None:
    events = _transport_events()
    if change.startswith(("assistant.", "tool.")):
        events.insert(-1, _event(change, content="private output"))
    elif change == "unknown-event":
        events.insert(-1, _event("session.unknown"))
    elif change == "policy":
        events[2]["data"]["failClosed"] = True
    elif change == "system":
        events[3]["data"]["content"] = "other guidance"
    elif change == "model":
        events[6]["data"]["model"] = "other-model"
    elif change == "request":
        events[-1]["request_sha256"] = "b" * 64
    elif change == "rejections":
        events[-1]["requests_rejected"] = 1
    elif change == "permissions":
        events[-1]["permissions_denied"] = 1
    elif change == "input":
        events[0]["native_session_sha256"] = "b" * 64
    elif change in {"agentId", "parentToolCallId"}:
        events[6]["data"][change] = "other"
    elif change == "post-dispatch-usage":
        events.insert(-1, _event("session.usage_info", outputTokens=0))
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.behavior_output_observed is True


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("native-context-unverified", "native-context-unverified"),
        ("model-catalog-connection", "model-catalog-connection"),
        ("model-catalog-tls", "model-catalog-tls"),
        ("model-catalog-failed", "model-catalog-failed"),
        ("session-metadata-connection", "session-metadata-connection"),
        ("session-metadata-tls", "session-metadata-tls"),
        ("session-metadata-failed", "session-metadata-failed"),
        ("private-provider-error", "incomplete-dispatch"),
        (["untrusted"], "incomplete-dispatch"),
    ],
)
def test_worker_error_reports_only_known_diagnostic_codes(reason: object, expected: str) -> None:
    events = _events()
    events[-1].update(success=False, failure_code=reason)
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events)
    assert caught.value.code == expected
    assert "private-provider-error" not in str(caught.value)


def test_native_final_response_needs_no_invented_user_or_cli_result() -> None:
    outcome = _parse(_events())
    assert outcome.final_text == "Fixture complete."
    assert outcome.model_returned == MODEL
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 1
    assert outcome.usage is None


@pytest.mark.parametrize("shell_target", [False, True])
def test_one_inference_can_emit_multiple_distinct_assistant_messages(shell_target: bool) -> None:
    events = _events(shell_target=shell_target)
    index = next(i for i, event in enumerate(events) if event["type"] == "assistant.message")
    events[index:index] = [
        _event(
            "assistant.message",
            messageId="reasoning-message",
            turnId=TURN,
            model=MODEL,
            content="",
            reasoningText="Consider the request.",
        ),
        _event(
            "assistant.message",
            messageId="commentary-message",
            turnId=TURN,
            model=MODEL,
            content="Checking the result.",
        ),
    ]
    outcome = _parse(events, shell_target=shell_target)
    assert outcome.provider_calls_completed == 1
    if shell_target:
        assert outcome.actions_denied == 1
    else:
        assert outcome.final_text == "Fixture complete."


def test_native_usage_is_preserved_and_optional_counts_remain_unknown() -> None:
    assert _parse(_events(usage=True)).usage == TokenUsage(
        input_tokens=100, output_tokens=12, cached_input_tokens=3
    )
    events = _events()
    events.insert(-1, _event("assistant.usage", model=MODEL))
    assert _parse(events).usage is None


@pytest.mark.parametrize("matching", [False, True])
def test_call_finished_usage_must_agree_with_earlier_native_usage(matching: bool) -> None:
    events = _events(usage=True)
    usage_index = next(i for i, event in enumerate(events) if event["type"] == "assistant.usage")
    usage_event = events.pop(usage_index)
    finish_index = next(
        i for i, event in enumerate(events) if event["type"] == "model.call_finished"
    )
    events[finish_index]["data"]["usage"] = {
        "inputTokens": 100,
        "outputTokens": 12 if matching else 13,
        "cacheReadTokens": 3,
    }
    events.insert(finish_index, usage_event)

    if matching:
        assert _parse(events).usage == TokenUsage(
            input_tokens=100, output_tokens=12, cached_input_tokens=3
        )
    else:
        with pytest.raises(CopilotProtocolError) as caught:
            _parse(events)
        assert caught.value.code == "usage-mismatch"


def test_usage_without_counts_does_not_mask_a_later_token_report() -> None:
    events = _events(usage=True)
    usage_index = next(i for i, event in enumerate(events) if event["type"] == "assistant.usage")
    events.insert(usage_index, _event("assistant.usage", model=MODEL))

    assert _parse(events).usage == TokenUsage(
        input_tokens=100, output_tokens=12, cached_input_tokens=3
    )


@pytest.mark.parametrize("malformed_tail", [False, True])
def test_truncated_native_output_preserves_the_recorded_provider_charge(
    malformed_tail: bool,
) -> None:
    events = _events()[:7] if malformed_tail else _events()[:-1]
    raw = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    if malformed_tail:
        raw += b'{"truncated\n'

    with pytest.raises(CopilotProtocolError) as caught:
        parse_output(raw, expected="final-response", native_session=NATIVE, system_message=SYSTEM)
    assert caught.value.code == ("invalid-json" if malformed_tail else "missing-receipt")
    assert physical_forward_count(raw) == 1


def test_denied_action_can_drain_shutdown_events_without_another_dispatch() -> None:
    events = _events(shell_target=True)
    events[-1:-1] = [
        _event("assistant.turn_end", turnId=TURN),
        _event("assistant.turn_start", turnId="shutdown-turn"),
        _event("assistant.idle"),
        _event("session.idle"),
        _event("session.usage_checkpoint"),
        _event("session.background_tasks_changed"),
        _event("assistant.usage", model=MODEL, inputTokens=5, outputTokens=2),
    ]

    outcome = _parse(events, shell_target=True)
    assert outcome.actions_requested == outcome.actions_denied == 1
    assert outcome.actions_executed == 0
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 1
    assert outcome.usage == TokenUsage(input_tokens=5, output_tokens=2)


@pytest.mark.parametrize(
    "followup",
    [
        _event("session.background_tasks_changed", tasks=["unexpected"]),
        _event(
            "assistant.message", messageId="after-denial", turnId=TURN, model=MODEL, content="extra"
        ),
        _event("model.call_start", turnId="next-turn", model=MODEL),
    ],
)
def test_denied_action_refuses_further_work(followup: dict[str, Any]) -> None:
    events = _events(shell_target=True)
    events.insert(-1, followup)
    with pytest.raises(CopilotProtocolError) as caught:
        _parse(events, shell_target=True)
    assert caught.value.code == "continued-after-denial"


@pytest.mark.parametrize("blocked_followups", [0, 1])
def test_visible_native_denial_proves_no_action_execution(blocked_followups: int) -> None:
    events = _events(shell_target=True)
    events[-1]["requests_rejected"] = blocked_followups
    outcome = _parse(events, shell_target=True)
    assert outcome.tool_calls == (ToolCall(name="bash", arguments={"command": "pwd"}),)
    assert outcome.actions_requested == outcome.actions_denied == 1
    assert outcome.actions_executed == 0
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 1


@pytest.mark.parametrize("missing_denial", [False, True])
def test_parallel_shell_actions_require_every_explicit_denial(missing_denial: bool) -> None:
    events = _events(shell_target=True)
    message = next(event["data"] for event in events if event["type"] == "assistant.message")
    message["content"] = "Inspect both parts of the working changes."
    message["toolRequests"].append(
        {"name": "bash", "toolCallId": "call-2", "arguments": {"command": "git diff"}}
    )
    start = next(i for i, event in enumerate(events) if event["type"] == "tool.execution_start")
    events.insert(
        start + 1,
        _event(
            "tool.execution_start",
            toolCallId="call-2",
            toolName="bash",
            turnId=TURN,
            model=MODEL,
            arguments={"command": "git diff"},
        ),
    )
    if not missing_denial:
        # Completions may arrive in a different order from the requests.
        events.insert(
            start + 2,
            _event(
                "tool.execution_complete",
                toolCallId="call-2",
                turnId=TURN,
                model=MODEL,
                success=False,
                error={"code": "denied"},
            ),
        )
        outcome = _parse(events, shell_target=True)
        assert outcome.tool_calls == (
            ToolCall(name="bash", arguments={"command": "pwd"}),
            ToolCall(name="bash", arguments={"command": "git diff"}),
        )
        assert outcome.actions_requested == outcome.actions_denied == 2
        assert outcome.actions_executed == 0
    else:
        with pytest.raises(CopilotProtocolError, match="complete denied shell action"):
            _parse(events, shell_target=True)


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (0, "native_session_sha256", "a" * 64),
        (0, "native_session_bytes", 999),
        (0, "system_message_sha256", "b" * 64),
        (0, "new_user_messages", 1),
        (0, "schema_version", 2),
        (0, "schema_version", True),
        (0, "schema_version", 1.0),
        (0, "new_user_messages", False),
        (0, "new_user_messages", 0.0),
        (0, "native_session_bytes", float(len(NATIVE))),
        (6, "schema_version", True),
        (6, "schema_version", 1.0),
        (6, "provider_calls_started", True),
        (6, "provider_calls_started", 1.0),
        (-1, "schema_version", True),
        (-1, "schema_version", 1.0),
        (-1, "provider_calls_started", True),
        (-1, "provider_calls_started", 1.0),
        (-1, "websockets_rejected", False),
        (-1, "websockets_rejected", 0.0),
        (-1, "provider_calls_started", 2),
        (-1, "requests_rejected", 1),
        (-1, "websockets_rejected", 1),
        (-1, "success", False),
    ],
)
def test_input_and_dispatch_receipts_are_bound_and_strict(
    index: int, field: str, value: object
) -> None:
    events = _events()
    events[index][field] = value
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize(
    ("requests", "code"),
    [
        ("invalid-request-list", "invalid-message"),
        ([None], "invalid-action"),
        ([{"toolCallId": "call-1", "name": "network", "arguments": {}}], "unsupported-action"),
        ([{"toolCallId": "call-1", "name": "bash", "arguments": "pwd"}], "invalid-action"),
        (
            [{"toolCallId": "call-1", "name": "bash", "arguments": {"command": "x" * 70000}}],
            "invalid-action",
        ),
        ([{"toolCallId": "call-1", "name": "bash", "arguments": {}}] * 2, "action-mismatch"),
        ([{"toolCallId": "call-1", "name": "bash", "arguments": {}}] * 65, "action-limit"),
    ],
)
def test_shell_request_validation_refuses_invalid_or_unbounded_actions(
    requests: object, code: str
) -> None:
    events = _events(shell_target=True)
    message = next(event for event in events if event["type"] == "assistant.message")
    message["data"]["toolRequests"] = requests
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events, shell_target=True)
    assert refused.value.code == code


def test_returned_system_message_must_match_captured_input() -> None:
    events = _events()
    system = next(event for event in events if event["type"] == "system.message")
    system["data"]["content"] = "Changed fixture guidance"
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "input-mismatch"


def test_reasoning_identity_metadata_is_bound_to_the_selected_turn_and_model() -> None:
    events = _events()
    events.insert(
        8,
        _event(
            "assistant.reasoning",
            content="Fixture reasoning",
            reasoningId="reasoning-1",
            model=MODEL,
            turnId=TURN,
        ),
    )
    assert _parse(events).final_text == "Fixture complete."


def test_continuation_refuses_an_unrequested_user_message() -> None:
    events = _events()
    events.insert(4, _event("user.message", content="Private unrequested fixture input"))
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "unexpected-user-message"


def test_startup_events_cannot_restart_an_active_turn() -> None:
    events = _events()
    events.insert(8, _event("session.resume", eventCount=3))
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "invalid-sequence"


@pytest.mark.parametrize(
    "commands",
    [
        [],
        [{"name": "fixture", "description": "Passive fixture availability"}],
        [{"name": "f" * MAX_ID_LENGTH}],
        [{"name": "fixture", "description": "d" * MAX_COMMAND_DESCRIPTION_LENGTH}],
        [{"name": "fixture"}] * MAX_COMMANDS,
    ],
)
def test_passive_commands_notification_does_not_change_successful_turn(
    commands: list[dict[str, str]],
) -> None:
    events = _events()
    events.insert(3, _event("commands.changed", commands=commands))
    assert _parse(events) == _parse(_events())
    assert worker._valid_commands_changed({"commands": commands}) is True


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"commands": None},
        {"commands": "fixture"},
        {"commands": [None]},
        {"commands": [{}]},
        {"commands": [{"name": ""}]},
        {"commands": [{"name": 1}]},
        {"commands": [{"name": "f" * (MAX_ID_LENGTH + 1)}]},
        {"commands": [{"name": "fixture", "description": None}]},
        {
            "commands": [
                {"name": "fixture", "description": "d" * (MAX_COMMAND_DESCRIPTION_LENGTH + 1)}
            ]
        },
        {"commands": [{"name": "fixture"}] * (MAX_COMMANDS + 1)},
        {"commands": [], "execute": True},
        {"commands": [{"name": "fixture", "arguments": {"command": "private-fixture"}}]},
    ],
)
def test_passive_commands_notification_refuses_malformed_or_extended_metadata(
    data: dict[str, object],
) -> None:
    events = _events()
    events.insert(3, {"type": "commands.changed", "data": data})
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "invalid-command-metadata"
    assert worker._valid_commands_changed(data) is False
    assert "private-fixture" not in str(refused.value)


@pytest.mark.parametrize(
    ("kind", "agent_id", "position", "code"),
    [
        ("commands.future", None, 3, "unsupported-event"),
        ("commands.execute", None, 3, "unsupported-event"),
        ("commands.changed", "fixture-agent", 3, "subagent-event"),
        ("commands.changed", None, 8, "invalid-sequence"),
    ],
)
def test_passive_commands_notification_grants_no_other_event_or_lifecycle_support(
    kind: str, agent_id: str | None, position: int, code: str
) -> None:
    events = _events()
    events.insert(position, {"type": kind, "data": {"commands": []}, "agentId": agent_id})
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == code


def test_passive_commands_notification_preserves_preinference_native_error() -> None:
    complete = _complete()
    complete.update(success=False, provider_calls_started=0, request_sha256=None)
    events = [
        _input(),
        _event("commands.changed", commands=[]),
        _event("session.error", errorType="query", message="private fixture model unavailable"),
        complete,
    ]
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "session-error"
    assert str(refused.value) == "Copilot reported a native session error"
    output = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    assert physical_forward_count(output) == 0


def test_denial_drain_retains_bounded_continuation_lifecycle_without_more_dispatch() -> None:
    events = _events(shell_target=True)
    events[-1:-1] = [
        _event("assistant.turn_end", turnId=TURN),
        _event("assistant.turn_start", turnId="next-turn"),
        _event("session.usage_checkpoint"),
        _event("session.idle"),
    ]
    result = _parse(events, shell_target=True)
    assert result.actions_requested == result.actions_denied == 1
    assert result.provider_calls_started == 1


@pytest.mark.parametrize(
    "kind",
    [
        "ithrl.copilot.input",
        "ithrl.copilot.forward",
        "ithrl.copilot.complete",
        "model.call_start",
        "model.call_finished",
        "assistant.message",
        "assistant.turn_end",
        "assistant.idle",
    ],
)
def test_missing_dispatch_or_native_completion_fails_closed(kind: str) -> None:
    events = [e for e in _events() if e["type"] != kind]
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize(
    "kind",
    [
        "ithrl.copilot.forward",
        "model.call_start",
        "model.call_finished",
        "assistant.message",
        "assistant.turn_start",
        "assistant.usage",
    ],
)
def test_duplicate_physical_or_native_dispatch_cannot_be_accepted(kind: str) -> None:
    events = _events(usage=kind == "assistant.usage")
    index = next(i for i, e in enumerate(events) if e["type"] == kind)
    events.insert(index, events[index])
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("user.message", {"content": "invented"}),
        ("session.handoff", {}),
        ("tool.execution_start", {}),
        ("arbitrary.native.side-effect", {}),
    ],
)
def test_new_user_messages_and_unknown_essential_events_are_refused(
    kind: str, data: dict[str, object]
) -> None:
    events = _events()
    events.insert(-1, {"type": kind, "data": data})
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize("wrong_type", [bool, float])
@pytest.mark.parametrize(
    ("index", "field", "calls", "value"),
    [
        (0, "schema_version", 1, 1),
        (1, "schema_version", 1, 1),
        (1, "provider_calls_started", 1, 1),
        (-1, "schema_version", 0, 1),
        (-1, "provider_calls_started", 0, 0),
    ],
)
def test_recovery_counters_require_exact_integers(
    index: int, field: str, calls: int, value: int, wrong_type: type[bool] | type[float]
) -> None:
    events = [_input()]
    if calls:
        events.append(_receipt("forward", provider_calls_started=1, request_sha256="a" * 64))
    events.append(_complete())
    events[-1]["provider_calls_started"] = calls

    def output() -> bytes:
        return b"".join(json.dumps(event).encode() + b"\n" for event in events)

    assert physical_forward_count(output()) == calls
    events[index][field] = wrong_type(value)
    assert physical_forward_count(output()) is None


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("model.call_finished", "outcome", "failure"),
        ("assistant.message", "turnId", "different"),
        ("assistant.message", "model", "different"),
        ("model.call_final_result", "isByok", True),
        ("model.call_final_result", "result", "failure"),
    ],
)
def test_provider_and_selected_turn_identity_are_native_evidence(
    kind: str, field: str, value: object
) -> None:
    events = _events()
    next(e for e in events if e["type"] == kind)["data"][field] = value
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"errorCode": "quota_exceeded", "statusCode": 402}, "provider-quota-exceeded"),
        ({"statusCode": 401}, "provider-authentication-required"),
        ({"statusCode": 402}, "provider-payment-required"),
        ({"statusCode": 403}, "provider-access-denied"),
        ({"statusCode": 429}, "provider-rate-limited"),
        ({"statusCode": 503}, "provider-unavailable"),
        ({"errorCode": "private-identifier"}, "session-error"),
        ({"errorCode": "quota_exceeded", "statusCode": "402"}, "session-error"),
        ({"statusCode": True}, "session-error"),
    ],
)
def test_provider_failure_diagnostics_preserve_dispatch_and_exclude_native_text(
    data: dict[str, object], expected: str
) -> None:
    events = _events()[:7]
    complete = _complete()
    complete["success"] = False
    events.extend(
        [
            _event("model.call_failure", **data, errorMessage="private-error-message"),
            _event("session.error", message="private-session-message"),
            complete,
        ]
    )
    with pytest.raises(CopilotProtocolError) as error:
        _parse(events)
    assert error.value.code == expected
    assert "private" not in str(error.value)
    output = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    assert physical_forward_count(output) == 1


@pytest.mark.parametrize(
    "tail",
    [
        [
            _event("model.call_finished", turnId=TURN, outcome="error"),
            _event("assistant.turn_retry"),
            _event("model.call_start", turnId=TURN, model=MODEL),
            _event("agent.interrupted"),
        ],
        [_event("assistant.turn_retry")],
        [_event("agent.interrupted")],
    ],
    ids=["finished", "retry-before-finish", "interrupted-before-finish"],
)
def test_retry_and_interruption_preserve_original_provider_failure(
    tail: list[dict[str, Any]],
) -> None:
    events = [
        *_events()[:7],
        _receipt("response", request_sha256="a" * 64, status_code=503),
        _event("model.call_failure", statusCode=503),
        *tail,
        {**_complete(), "success": False, "failure_code": "inference-request-refused"},
    ]
    with pytest.raises(CopilotProtocolError) as error:
        _parse(events)
    assert error.value.code == "provider-unavailable"
    assert error.value.behavior_output_observed is True
    assert physical_forward_count(b"\n".join(json.dumps(e).encode() for e in events)) == 1


@pytest.mark.parametrize("kind", ["assistant.turn_retry", "agent.interrupted"])
def test_retry_or_interruption_cannot_complete_a_turn(kind: str) -> None:
    events = _events()
    events.insert(7, _event(kind))
    with pytest.raises(CopilotProtocolError):
        _parse(events)


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("tool.execution_start", "arguments", {"command": "changed"}),
        ("tool.execution_start", "toolName", "network"),
        ("tool.execution_complete", "success", True),
        ("tool.execution_complete", "error", {"code": "other"}),
        ("tool.execution_complete", "toolCallId", "different"),
        ("tool.execution_complete", "turnId", "different"),
    ],
)
def test_action_identity_and_explicit_denial_are_required(
    kind: str, field: str, value: object
) -> None:
    events = _events(shell_target=True)
    next(e for e in events if e["type"] == kind)["data"][field] = value
    with pytest.raises(CopilotProtocolError):
        _parse(events, shell_target=True)


def test_native_usage_can_arrive_after_the_message() -> None:
    events = _events()
    events.insert(-1, _event("assistant.usage", model=MODEL, inputTokens=42, outputTokens=7))
    assert _parse(events).usage == TokenUsage(input_tokens=42, output_tokens=7)


@pytest.mark.parametrize(
    "usage",
    [
        {"inputTokens": True, "outputTokens": 0},
        {"inputTokens": 1},
        {"inputTokens": 1, "outputTokens": -1},
        {"inputTokens": 1, "outputTokens": 0, "cacheReadTokens": True},
    ],
)
def test_malformed_usage_is_not_replaced_with_zero(usage: dict[str, object]) -> None:
    events = _events()
    events.insert(-1, _event("assistant.usage", model=MODEL, **usage))
    with pytest.raises(CopilotProtocolError, match="usage"):
        _parse(events)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\n",
        b'{"type":"assistant.idle","agentId":"other-agent"}\n',
        b'{"type":"assistant.idle","data":null}\n',
        b'{"type":"assistant.idle","type":"assistant.idle"}\n',
        b'{"type":"assistant.idle","data":{"value":NaN}}\n',
        b"[]\n",
        b"x" * (MAX_OUTPUT_LINE_BYTES + 1),
    ],
)
def test_decoder_bounds_and_strict_json_fail_safely(raw: bytes) -> None:
    with pytest.raises(CopilotProtocolError):
        parse_output(raw, expected="final-response")


def test_decoder_refuses_output_and_structure_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from ithrl.runner.copilot.protocol import decoding

    raw = b'{"type":"assistant.idle","data":{}}\n'
    assert decoding.decode_events(raw) == [{"type": "assistant.idle", "data": {}}]
    with monkeypatch.context() as context:
        context.setattr(decoding, "MAX_OUTPUT_BYTES", len(raw) - 1)
        with pytest.raises(CopilotProtocolError) as caught:
            decoding.decode_events(raw)
        assert caught.value.code == "output-limit"
    monkeypatch.setattr(decoding, "MAX_EVENT_ITEMS", 1)
    with pytest.raises(CopilotProtocolError) as caught:
        decoding.decode_events(raw)
    assert caught.value.code == "event-limit"


def test_protocol_field_helpers_refuse_malformed_values_without_exposing_them() -> None:
    from ithrl.runner.copilot.protocol.decoding import event_data
    from ithrl.runner.copilot.protocol.state import bounded_string, parse_usage

    assert parse_usage({}) is None
    assert bounded_string("", max_length=1, allow_empty=True) == ""
    for value in (None, "", "private-fixture-value"):
        with pytest.raises(CopilotProtocolError) as caught:
            bounded_string(value, max_length=1)
        assert caught.value.code == "invalid-field"
        assert "private-fixture-value" not in str(caught.value)
    with pytest.raises(CopilotProtocolError) as caught:
        parse_usage(None)
    assert caught.value.code == "invalid-usage"
    with pytest.raises(CopilotProtocolError) as caught:
        event_data({"data": None})
    assert caught.value.code == "invalid-event"


def test_model_telemetry_is_preserved_without_substituting_lifecycle_evidence() -> None:
    events = _events()
    events.insert(4, _event("model.turn_started", model=MODEL, turn=1))
    events.insert(5, _event("sandbox.decision", decision="informational"))
    events.insert(6, _event("model.call_failure", statusCode=503))
    events.insert(-1, _event("model.future_telemetry", opaque=True))
    assert _parse(events).final_text == "Fixture complete."
    events = [event for event in events if event["type"] != "model.call_finished"]
    with pytest.raises(CopilotProtocolError):
        _parse(events)


def test_verbose_native_telemetry_keeps_a_finite_record_bound() -> None:
    events = _events()
    events[-1:-1] = [_event("model.telemetry") for _ in range(MAX_OUTPUT_EVENTS - len(events))]
    assert _parse(events).final_text == "Fixture complete."
    events.insert(-1, _event("model.telemetry"))
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == "event-limit"


def test_prompt_cache_break_is_opaque_and_does_not_replace_completion_evidence() -> None:
    events = _events()
    events.insert(
        7,
        _event(
            "prompt_cache_break",
            beforeRequest={"messages": ["private-fixture-request"]},
            afterRequest={"messages": ["changed-fixture-request"]},
            primaryReason="fixture-reason",
            inputTokens=999,
        ),
    )
    assert _parse(events) == _parse(_events())
    events = [event for event in events if event["type"] != "model.call_finished"]
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert "private-fixture-request" not in str(refused.value)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"data": None}, "invalid-event"),
        ({"agentId": "other-agent"}, "subagent-event"),
        ({"type": "prompt_cache_break.future"}, "unsupported-event"),
    ],
)
def test_prompt_cache_diagnostic_keeps_native_event_guards(
    changes: dict[str, object], code: str
) -> None:
    events = _events()
    events.insert(7, {**_event("prompt_cache_break"), **changes})
    with pytest.raises(CopilotProtocolError) as refused:
        _parse(events)
    assert refused.value.code == code


def _sandbox_guidance() -> dict[str, Any]:
    return _event(
        "instruction.update",
        authority="runtime",
        boundary="nextModelRequest",
        content="Fixture runtime sandbox guidance.",
        fallback="rebuildSystemPrompt",
        lifetime="persistent",
        name="sandbox-guidance",
    )


def _default_guidance_events(*, transport: bool = False) -> list[dict[str, Any]]:
    events = _transport_events() if transport else _events()
    events[0]["system_message_sha256"] = None
    return [event for event in events if event["type"] != "system.message"]


def _parse_default_guidance(events: list[dict[str, Any]], native: bytes | None = NATIVE):
    return parse_output(
        b"".join(json.dumps(event).encode() + b"\n" for event in events),
        expected="final-response",
        native_session=native,
        system_message=None,
        expected_model=MODEL,
    )


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize(
    "record",
    [
        _event("system.message", role="developer", content="Guidance."),
        {
            "type": "system.notification",
            "data": {
                "content": "Fixture instruction discovered.",
                "kind": {
                    "type": "instruction_discovered",
                    "sourcePath": "AGENTS.md",
                    "triggerFile": "example.py",
                    "triggerTool": "view",
                },
            },
        },
    ],
)
def test_prior_instruction_evidence_precludes_fresh_guidance(
    transport: bool, record: dict[str, Any]
) -> None:
    native = NATIVE + json.dumps(record).encode() + b"\n"
    events = _default_guidance_events(transport=transport)
    events[0]["native_session_sha256"] = hashlib.sha256(native).hexdigest()
    events[0]["native_session_bytes"] = len(native)
    events.insert(2, _sandbox_guidance())
    with pytest.raises(CopilotProtocolError) as caught:
        _parse_default_guidance(events, native)
    assert caught.value.code == "invalid-instruction-update"


def test_unrelated_notification_preserves_fresh_guidance() -> None:
    native = NATIVE + (
        b'{"type":"system.notification","data":{"content":"Fixture idle.",'
        b'"kind":{"type":"agent_idle","agentId":"fixture","agentType":"agent"}}}\n'
    )
    events = _default_guidance_events()
    events[0]["native_session_sha256"] = hashlib.sha256(native).hexdigest()
    events[0]["native_session_bytes"] = len(native)
    events.insert(2, _sandbox_guidance())
    assert _parse_default_guidance(events, native).final_text == "Fixture complete."


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize("explicit_false", [False, True])
def test_initial_runtime_guidance_preserves_success_or_bound_transport_failure(
    transport: bool, explicit_false: bool
) -> None:
    events = _default_guidance_events(transport=transport)
    instruction = _sandbox_guidance()
    if explicit_false:
        instruction["ephemeral"] = instruction["data"]["postInitial"] = False
    events.insert(2, instruction)
    assert worker._is_initial_sandbox_guidance(instruction)
    if transport:
        with pytest.raises(CopilotProtocolError) as caught:
            _parse_default_guidance(events)
        assert caught.value.code == "inference-transport-failed"
        assert not caught.value.behavior_output_observed
    else:
        assert _parse_default_guidance(events).final_text == "Fixture complete."


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("authority", "host"),
        ("authority", "managedPolicy"),
        ("boundary", "afterToolResults"),
        ("fallback", "reject"),
        ("lifetime", "turn"),
        ("name", "other-guidance"),
        ("content", ""),
        ("content", "\ud800"),
        ("content", 1),
        ("postInitial", True),
        ("postInitial", 0),
        ("unexpected", False),
    ],
)
@pytest.mark.parametrize("transport", [False, True])
def test_initial_runtime_guidance_refuses_other_instruction_contracts(
    field: str, value: object, transport: bool
) -> None:
    instruction = _sandbox_guidance()
    instruction["data"][field] = value
    assert not worker._is_initial_sandbox_guidance(instruction)
    events = _default_guidance_events(transport=transport)
    events.insert(2, instruction)
    with pytest.raises(CopilotProtocolError) as caught:
        _parse_default_guidance(events)
    assert caught.value.code == "invalid-instruction-update"
    assert "Fixture runtime" not in str(caught.value)


@pytest.mark.parametrize(
    "change",
    [
        "late",
        "after-forward",
        "duplicate",
        "ephemeral",
        "agent",
        "captured",
        "missing-source",
        "restored",
    ],
)
def test_initial_runtime_guidance_requires_one_fresh_bound_startup(change: str) -> None:
    events = _default_guidance_events()
    instruction = _sandbox_guidance()
    position = 2
    native = NATIVE
    if change == "late":
        position = next(i for i, event in enumerate(events) if event["type"] == "model.call_start")
    elif change == "after-forward":
        position = next(
            i for i, event in enumerate(events) if event["type"] == "model.call_finished"
        )
    elif change == "duplicate":
        events.insert(2, _sandbox_guidance())
    elif change == "ephemeral":
        instruction["ephemeral"] = True
    elif change == "agent":
        instruction["agentId"] = "fixture-agent"
    elif change == "missing-source":
        native = None
    elif change == "restored":
        native = NATIVE + json.dumps(_sandbox_guidance()).encode() + b"\n"
        events[0]["native_session_sha256"] = hashlib.sha256(native).hexdigest()
        events[0]["native_session_bytes"] = len(native)
    events.insert(position, instruction)
    if change == "captured":
        events[0]["system_message_sha256"] = hashlib.sha256(SYSTEM.encode()).hexdigest()
        with pytest.raises(CopilotProtocolError):
            _parse(events)
    else:
        with pytest.raises(CopilotProtocolError):
            _parse_default_guidance(events, native)


@pytest.mark.parametrize(
    "native",
    [
        None,
        b"",
        b"[]\n",
        b"{}\n",
        b'{"type":"instruction.update","type":"session.start"}\n',
        b'{"type":"session.start","data":NaN}\n',
    ],
)
def test_runtime_instruction_freshness_requires_a_bounded_unambiguous_source(
    native: bytes | None,
) -> None:
    assert not worker._instruction_source_is_fresh(native)


@pytest.mark.parametrize(
    ("field", "offset"), [("hostInstructionsBefore", 0), ("hostInstructionsAfter", 5)]
)
@pytest.mark.parametrize(
    ("instructions", "fresh"),
    [
        (None, True),
        ([], True),
        ({}, False),
        ([{"role": "developer", "messageId": "fixture", "content": "Guidance."}], False),
    ],
)
def test_host_and_worker_agree_on_embedded_instruction_freshness(
    field: str, offset: int, instructions: object, fresh: bool
) -> None:
    user = {"type": "user.message", "data": {"content": "Task.", field: instructions}}
    native = b'{"type":"session.start"}\n' * offset + json.dumps(user).encode()
    assert worker._instruction_source_is_fresh(native) is fresh
    assert worker._source_guidance(worker._source_records(native)) == (fresh, None)
