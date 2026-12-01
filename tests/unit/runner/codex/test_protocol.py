from __future__ import annotations

import io
import json
import runpy
from collections.abc import Iterable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import ithrl.runner.codex.protocol as protocol
import ithrl.runner.codex.protocol_contracts as protocol_contracts
import ithrl.runner.codex.transcript as transcript
from ithrl.runner.codex.protocol import (
    ACTION_ITEM_TYPES,
    PASSIVE_ITEM_TYPES,
    CodexProtocolError,
    ProtocolOutcome,
    ProtocolUsage,
    run_session,
)
from ithrl.runner.codex.protocol_contracts import validate_protocol_json
from ithrl.runner.codex.transcript import parse_transcript, physical_request_counts

THREAD_ID = "thread-fixture-001"
TURN_ID = "turn-fixture-001"
MODEL = "fixture-model"
PROVIDER = "fixture-provider"
FINAL_TEXT = "Final response from the sanitized fixture."
type Message = dict[str, Any]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        ({"id": 1, "error": {"message": "private-detail"}}, "server-error"),
        ({"id": 1}, "invalid-response"),
    ],
)
def test_rpc_refusal_and_missing_result_are_classified(response: Message, code: str) -> None:
    outcome, _, _ = _run([response])
    assert outcome.status == "error"
    assert outcome.error_code == code
    assert "private-detail" not in repr(outcome)


def test_final_response_can_be_corroborated_by_completed_turn_items() -> None:
    final_item = _final_item()["params"]["item"]
    outcome, _, _ = _run(
        [
            *_prefix(),
            _usage(),
            _turn_completed(items=[{"type": "reasoning", "id": "reasoning-1"}, final_item]),
        ]
    )
    assert outcome.status == "completed"
    assert outcome.final_text == FINAL_TEXT
    assert outcome.behavior_output_observed


@pytest.mark.parametrize("items", [None, [None]])
def test_completion_requires_a_list_of_native_item_objects(items: object) -> None:
    completed = _turn_completed()
    completed["params"]["turn"]["items"] = items
    outcome, _, _ = _run([*_prefix(), completed])
    assert outcome.status == "error"
    assert outcome.error_code == "invalid-completion"


def test_transcript_total_size_is_bounded_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, audit = _physical_transcript()
    monkeypatch.setattr(transcript, "MAX_NATIVE_OUTPUT_BYTES", 1)
    with pytest.raises(CodexProtocolError, match="byte limit"):
        parse_transcript(_server_bytes(audit))


def test_protocol_json_accepts_finite_numbers_and_nested_json_values() -> None:
    validate_protocol_json({"values": [0.5, None, True, "fixture", {}]})


@pytest.mark.parametrize("invalid", [{1: "value"}, {"value": float("nan")}, {"value": b"bytes"}])
def test_protocol_json_refuses_non_json_keys_and_values(invalid: object) -> None:
    with pytest.raises(CodexProtocolError) as caught:
        validate_protocol_json(invalid)

    assert caught.value.code == "invalid-json"


@pytest.mark.parametrize("limit", ["depth", "items"])
def test_protocol_json_enforces_resource_bounds(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    value: object
    if limit == "depth":
        monkeypatch.setattr(protocol_contracts, "MAX_PROTOCOL_DEPTH", 1)
        value = {"outer": {"inner": "value"}}
    else:
        monkeypatch.setattr(protocol_contracts, "MAX_PROTOCOL_ITEMS", 1)
        value = {"one": 1, "two": 2}

    with pytest.raises(CodexProtocolError) as caught:
        validate_protocol_json(value)

    assert caught.value.code == "json-" + limit


@pytest.mark.parametrize(
    ("started", "completed", "denied", "message"),
    [
        (-1, 0, 0, "counts cannot be negative"),
        (0, 1, 0, "completed provider calls cannot exceed"),
        (0, 0, 1, "denied actions cannot exceed"),
    ],
)
def test_protocol_outcome_refuses_inconsistent_accounting(
    started: int, completed: int, denied: int, message: str
) -> None:
    outcome, _, _ = _run([*_prefix(), _final_item(), _turn_completed()])

    with pytest.raises(ValueError, match=message):
        replace(
            outcome,
            provider_calls_started=started,
            provider_calls_completed=completed,
            actions_denied=denied,
        )


def _request(
    *,
    history: list[Message] | None = None,
    input_items: list[Message] | None = None,
    checkpoint_continuation: bool = False,
) -> Message:
    return {
        "schema_version": 1,
        "client_version": "1.2.3rc1",
        "model": MODEL,
        "provider": PROVIDER,
        "effort": "low",
        "personality": "none",
        "baseInstructions": "Fixture instructions.",
        "developerInstructions": None,
        "history": history or [],
        "input": input_items if input_items is not None else [{"type": "text", "text": "Prompt."}],
        "checkpointContinuation": checkpoint_continuation,
    }


def _prefix(*, history: bool = False) -> list[Message]:
    messages: list[Message] = [
        {"id": 1, "result": {"capabilities": {}}},
        {
            "id": 2,
            "result": {
                "model": MODEL,
                "modelProvider": PROVIDER,
                "approvalPolicy": "never",
                "approvalsReviewer": "user",
                "cwd": protocol_contracts.SANDBOX_WORKSPACE,
                "sandbox": {"type": "readOnly", "networkAccess": False},
                "serviceTier": "standard",
                "thread": {
                    "id": THREAD_ID,
                },
            },
        },
        {"method": "thread/started", "params": {"thread": {"id": THREAD_ID}}},
    ]
    if history:
        messages.append({"id": 3, "result": {}})
        turn_request_id = 4
    else:
        turn_request_id = 3
    messages.append({"id": turn_request_id, "result": {"turn": {"id": TURN_ID}}})
    return messages


def _usage() -> Message:
    counts = {
        "inputTokens": 100,
        "outputTokens": 25,
        "cachedInputTokens": 10,
    }
    return {
        "method": "thread/tokenUsage/updated",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "tokenUsage": {
                "last": counts.copy(),
                "total": counts.copy(),
            },
        },
    }


@pytest.mark.parametrize(
    "warning",
    [
        {"summary": "Private warning."},
        {"summary": "Private warning.", "details": None, "path": None, "range": None},
        {
            "summary": "Private warning.",
            "details": "Private detail.",
            "path": "/private/config",
            "range": {"start": {"line": 1, "column": 1}, "end": {"line": 1, "column": 2}},
        },
    ],
)
def test_startup_configuration_warning_requires_safe_returned_policy(warning: Message) -> None:
    messages = _prefix()
    messages.insert(1, {"method": "configWarning", "params": warning})
    outcome, client, audit = _run([*messages, _usage(), _final_item(), _turn_completed()])

    assert outcome.status == "completed"
    assert any(message.get("method") == "turn/start" for message in client)
    assert "Private warning." not in repr(outcome)
    assert any(record["value"].get("method") == "configWarning" for record in audit)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("approvalPolicy", "on-request"),
        ("approvalsReviewer", "auto_review"),
        ("cwd", "/unexpected-workspace"),
        ("model", "unexpected-model"),
        ("modelProvider", "unexpected-provider"),
        ("sandbox", {"type": "dangerFullAccess"}),
        ("sandbox", {"type": "readOnly"}),
        ("sandbox", {"type": "readOnly", "networkAccess": True}),
        ("sandbox", {"type": "readOnly", "networkAccess": 0}),
        ("sandbox", {"type": "readOnly", "writableRoots": []}),
        ("sandbox", None),
    ],
)
def test_incompatible_returned_policy_stops_before_history_or_turn(
    field: str, value: object
) -> None:
    messages = _prefix(history=True)
    messages[1]["result"][field] = value
    messages.insert(1, {"method": "configWarning", "params": {"summary": "Private warning."}})
    outcome, client, _ = _run(
        messages, request=_request(history=[{"type": "message", "role": "user", "content": []}])
    )

    assert outcome.error_code == "unsafe-thread-policy"
    assert outcome.provider_acceptance == "not-started"
    assert client[-1]["method"] == "thread/start"


@pytest.mark.parametrize(
    "field", ["approvalPolicy", "approvalsReviewer", "cwd", "model", "modelProvider", "sandbox"]
)
def test_missing_returned_policy_stops_before_turn(field: str) -> None:
    messages = _prefix()
    del messages[1]["result"][field]
    outcome, client, _ = _run(messages)

    assert outcome.error_code == "unsafe-thread-policy"
    assert outcome.provider_acceptance == "not-started"
    assert client[-1]["method"] == "thread/start"


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"summary": None},
        {"summary": "Warning", "details": []},
        {"summary": "Warning", "path": False},
        {"summary": "Warning", "futurePolicy": "unverified"},
        {
            "summary": "Warning",
            "range": {"start": {"line": 0, "column": 1}, "end": {"line": 1, "column": 1}},
        },
    ],
)
def test_malformed_startup_configuration_warning_stops_before_thread(params: Message) -> None:
    messages = _prefix()
    messages.insert(0, {"method": "configWarning", "params": params})
    outcome, client, _ = _run(messages)

    assert outcome.error_code == "invalid-message"
    assert client[-1]["method"] == "initialize"


def test_configuration_warning_after_policy_verification_stops_before_turn() -> None:
    messages = _prefix(history=True)
    messages.insert(3, {"method": "configWarning", "params": {"summary": "Private warning."}})
    outcome, client, _ = _run(
        messages, request=_request(history=[{"type": "message", "role": "user", "content": []}])
    )

    assert outcome.error_code == "configuration-warning"
    assert outcome.provider_acceptance == "not-started"
    assert client[-1]["method"] == "thread/inject_items"


@pytest.mark.parametrize("thread_id", [None, THREAD_ID])
def test_startup_warning_can_precede_thread_response(thread_id: str | None) -> None:
    messages = _prefix()
    messages.insert(
        1, {"method": "warning", "params": {"message": "Private warning.", "threadId": thread_id}}
    )
    outcome, _, _ = _run([*messages, _usage(), _final_item(), _turn_completed()])

    assert outcome.status == "completed"


@pytest.mark.parametrize("method", ["warning", "thread/started"])
def test_startup_notification_thread_must_match_returned_thread(method: str) -> None:
    params = (
        {"message": "Private warning.", "threadId": "unexpected-thread"}
        if method == "warning"
        else {"thread": {"id": "unexpected-thread"}}
    )
    messages = _prefix()
    messages.insert(1, {"method": method, "params": params})
    outcome, client, _ = _run(messages)

    assert outcome.error_code == "identity-mismatch"
    assert outcome.provider_acceptance == "not-started"
    assert client[-1]["method"] == "thread/start"


def _final_item(text: str = FINAL_TEXT) -> Message:
    return {
        "method": "item/completed",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "item": {
                "id": "message-fixture-001",
                "type": "agentMessage",
                "phase": "final_answer",
                "text": text,
            },
        },
    }


def _native_error(*, will_retry: bool = False, error_info: object = None) -> Message:
    return {
        "method": "error",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "error": {
                "message": "Synthetic private error message.",
                "codexErrorInfo": error_info,
                "additionalDetails": "Synthetic private error details.",
            },
            "willRetry": will_retry,
        },
    }


@pytest.mark.parametrize("will_retry", [False, True])
@pytest.mark.parametrize("output", [False, True])
def test_structured_overload_tracks_output_and_native_retry(will_retry: bool, output: bool) -> None:
    before = [_final_item()] if output else []
    outcome, client, _audit = _run(
        [
            *_prefix(),
            *before,
            _native_error(will_retry=will_retry, error_info="serverOverloaded"),
        ]
    )
    assert outcome.error_code == ("native-error" if will_retry else "provider-overloaded")
    assert outcome.provider_acceptance == "unknown"
    assert outcome.behavior_output_observed is output
    assert outcome.provider_calls_started == 0
    assert outcome.provider_calls_completed == 0
    assert len([m for m in client if m["method"] == "turn/start"]) == 1


def _turn_completed(*, items: list[Message] | None = None, status: str = "completed") -> Message:
    return {
        "method": "turn/completed",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "turn": {"id": TURN_ID, "status": status, "items": items or []},
        },
    }


def _server_bytes(messages: Iterable[object]) -> bytes:
    return b"".join(
        json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        for message in messages
    )


def _run(
    messages: Iterable[object],
    *,
    request: Message | None = None,
) -> tuple[ProtocolOutcome, list[Message], list[Message]]:
    writer = io.BytesIO()
    audit = io.StringIO()
    outcome = run_session(
        io.BytesIO(_server_bytes(messages)),
        writer,
        audit,
        request or _request(),
    )
    client_messages = [json.loads(line) for line in writer.getvalue().splitlines()]
    audit_records = [json.loads(line) for line in audit.getvalue().splitlines()]
    return outcome, client_messages, audit_records


def _successful_exchange(*, text: str = FINAL_TEXT, history: bool = False) -> list[Message]:
    return [*_prefix(history=history), _usage(), _final_item(text), _turn_completed()]


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("account/rateLimits/updated", {}),
        ("thread/status/changed", {"threadId": THREAD_ID}),
        (
            "model/verification",
            {"threadId": THREAD_ID, "turnId": TURN_ID},
        ),
        (
            "item/agentMessage/delta",
            {"threadId": THREAD_ID, "turnId": TURN_ID, "itemId": "item-1", "delta": None},
        ),
        (
            "item/reasoning/summaryPartAdded",
            {"threadId": THREAD_ID, "turnId": TURN_ID, "itemId": "item-1", "summaryIndex": -1},
        ),
    ],
)
def test_malformed_informational_notifications_stop_the_exchange(
    method: str, params: Message
) -> None:
    notification = {"method": method, "params": params}
    outcome, client, audit = _run(
        [*_prefix(), notification, _usage(), _final_item(), _turn_completed()]
    )

    assert outcome.status == "error"
    assert outcome.error_code == "invalid-message"
    assert audit[-1] == {"kind": "server", "value": notification}
    assert client[-1]["method"] == "turn/start"


@pytest.mark.parametrize("phase", ["response", "started", "completed"])
def test_turn_lifecycle_identity_cannot_change_after_binding(phase: str) -> None:
    messages = _prefix()
    started = {
        "method": "turn/started",
        "params": {"threadId": THREAD_ID, "turn": {"id": TURN_ID}},
    }
    if phase == "response":
        messages.insert(-1, started)
        messages[-1]["result"]["turn"]["id"] = "other-turn"
    elif phase == "started":
        started["params"]["turn"]["id"] = "other-turn"
        messages.append(started)
    else:
        completed = _turn_completed()
        completed["params"]["turn"]["id"] = "other-turn"
        messages.append(completed)

    outcome, _, audit = _run([*messages, _usage(), _final_item(), _turn_completed()])

    assert outcome.error_code == "identity-mismatch"
    assert audit[-1] == {"kind": "server", "value": messages[-1]}


def test_multiple_startup_notifications_must_bind_the_same_thread() -> None:
    messages = _prefix()
    messages[1:1] = [
        {"method": "thread/started", "params": {"thread": {"id": THREAD_ID}}},
        {"method": "thread/started", "params": {"thread": {"id": "other-thread"}}},
    ]
    outcome, client, audit = _run(messages)

    assert outcome.error_code == "identity-mismatch"
    assert client[-1]["method"] == "thread/start"
    assert audit[-1] == {"kind": "server", "value": messages[2]}


@pytest.mark.parametrize("change", ["cached-exceeds-input", "boolean-count", "negative-count"])
def test_token_usage_requires_consistent_exact_nonnegative_counts(change: str) -> None:
    usage = _usage()
    counts = usage["params"]["tokenUsage"]["last"]
    if change == "cached-exceeds-input":
        counts["cachedInputTokens"] = counts["inputTokens"] + 1
    else:
        counts["inputTokens"] = True if change == "boolean-count" else -1
    outcome, _, _ = _run([*_prefix(), usage, _final_item(), _turn_completed()])

    assert outcome.error_code == (
        "invalid-usage" if change == "cached-exceeds-input" else "invalid-message"
    )
    assert outcome.usage is None


@pytest.mark.parametrize("change", ["unknown-field", "history-object", "input-object"])
def test_invalid_worker_request_shape_stops_before_initialization(change: str) -> None:
    request = _request()
    if change == "unknown-field":
        request["futureOption"] = True
    elif change == "input-object":
        request["input"] = {"type": "text", "text": "Fixture input"}
    else:
        invalid_history: Message = {}
        request["history"] = invalid_history
    outcome, client, _ = _run(_successful_exchange(), request=request)

    assert outcome.error_code == "invalid-worker-request"
    assert outcome.provider_acceptance == "not-started"
    assert client == []


def test_client_message_limit_stops_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "MAX_CLIENT_PROTOCOL_MESSAGES", 1)
    outcome, client, _ = _run(_successful_exchange())

    assert outcome.error_code == "message-limit"
    assert [message["method"] for message in client] == ["initialize"]
    assert outcome.provider_acceptance == "not-started"


def test_client_line_limit_stops_before_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "MAX_PROTOCOL_LINE_BYTES", 1)
    outcome, client, _ = _run(_successful_exchange())

    assert outcome.error_code == "line-limit"
    assert client == []
    assert outcome.provider_acceptance == "not-started"


def test_closed_native_stream_requires_a_terminal_completion() -> None:
    messages = _successful_exchange()
    assert _run(messages)[0].status == "completed"

    outcome, client, audit = _run(messages[:-1])

    assert outcome.error_code == "unexpected-eof"
    assert outcome.provider_acceptance == "unknown"
    assert client[-1]["method"] == "turn/start"
    assert audit[-1] == {"kind": "server", "value": messages[-2]}


def test_server_action_request_requires_a_non_boolean_request_id() -> None:
    action: Message = {"id": 10, "method": "item/commandExecution/requestApproval", "params": {}}
    accepted, client, _ = _run([*_prefix(), action])
    assert accepted.error_code == "action-requested"
    assert accepted.actions_requested == accepted.actions_denied == 1
    assert client[-1]["id"] == 10

    action["id"] = True
    rejected, client, audit = _run([*_prefix(), action])

    assert rejected.error_code == "invalid-request"
    assert rejected.actions_requested == rejected.actions_denied == 0
    assert client[-1]["method"] == "turn/start"
    assert audit[-1] == {"kind": "server", "value": action}


def test_configuration_warning_range_requires_both_endpoints() -> None:
    warning = {
        "method": "configWarning",
        "params": {
            "summary": "Fixture warning.",
            "range": {"start": {"line": 1, "column": 1}, "end": {"line": 1, "column": 2}},
        },
    }
    messages = _successful_exchange()
    messages.insert(1, warning)
    assert _run(messages)[0].status == "completed"

    del warning["params"]["range"]["end"]
    outcome, client, audit = _run(messages)

    assert outcome.error_code == "invalid-message"
    assert client[-1]["method"] == "thread/start"
    assert audit[-1] == {"kind": "server", "value": warning}


@pytest.mark.parametrize("items", [None, [{"type": "reasoning", "id": "reasoning-1"}]])
def test_turn_start_items_preserve_output_visibility_and_require_a_list(items: object) -> None:
    messages = _prefix()
    turn = messages[-1]["result"]["turn"]
    turn["items"] = [{"type": "userMessage", "id": "user-1"}]
    control, _, _ = _run([*messages, _native_error()])
    assert control.error_code == "native-error"
    assert control.behavior_output_observed is False

    turn["items"] = items
    outcome, _, audit = _run([*messages, _native_error()])

    assert outcome.error_code == ("invalid-message" if items is None else "native-error")
    assert outcome.behavior_output_observed is (items is not None)
    assert audit[-1]["value"] == (messages[-1] if items is None else _native_error())


def test_model_reroute_requires_the_current_source_model() -> None:
    reroute = {
        "method": "model/rerouted",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "fromModel": MODEL,
            "toModel": "fixture-rerouted-model",
        },
    }
    messages = [*_prefix(), reroute, _usage(), _final_item(), _turn_completed()]
    control, _, _ = _run(messages)
    assert control.status == "completed"
    assert control.model_returned == "fixture-rerouted-model"

    reroute["params"]["fromModel"] = "other-model"
    outcome, client, audit = _run(messages)

    assert outcome.error_code == "identity-mismatch"
    assert outcome.model_returned == MODEL
    assert client[-1]["method"] == "turn/start"
    assert audit[-1] == {"kind": "server", "value": reroute}


def test_completed_exchange_captures_final_response_usage_and_identity() -> None:
    outcome, client, audit = _run(_successful_exchange())

    assert outcome == ProtocolOutcome(
        status="completed",
        error_code=None,
        final_text=FINAL_TEXT,
        model_returned=MODEL,
        service_tier="standard",
        usage=ProtocolUsage(input_tokens=100, output_tokens=25, cached_input_tokens=10),
        provider_acceptance="accepted",
        provider_calls_started=0,
        provider_calls_completed=0,
        actions_requested=0,
        actions_denied=0,
    )
    assert [message["method"] for message in client if "method" in message] == [
        "initialize",
        "initialized",
        "thread/start",
        "turn/start",
    ]
    thread_start = next(message for message in client if message.get("method") == "thread/start")
    assert thread_start["params"]["ephemeral"] is True
    assert thread_start["params"]["model"] == MODEL
    turn_start = next(message for message in client if message.get("method") == "turn/start")
    assert turn_start["params"]["threadId"] == THREAD_ID
    assert turn_start["params"]["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
    assert turn_start["params"]["effort"] == "low"
    assert turn_start["params"]["personality"] == "none"
    assert all(record["kind"] != "summary" for record in audit)


def test_standalone_worker_protocol_import_completes_the_same_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path(protocol.__file__)
    monkeypatch.syspath_prepend(str(source.parent))
    # The isolated worker imports sibling modules without an installed package.
    with patch.dict("sys.modules", {"ithrl.runner.codex.protocol_contracts": None}):
        standalone = runpy.run_path(str(source))
        output = io.BytesIO()
        audit = io.StringIO()
        result = standalone["run_session"](
            io.BytesIO(_server_bytes(_successful_exchange())), output, audit, _request()
        )
        assert asdict(result) == asdict(_run(_successful_exchange())[0])
        assert json.loads(output.getvalue().splitlines()[-1])["method"] == "turn/start"


def test_optional_turn_settings_are_omitted_when_not_selected() -> None:
    request = _request()
    request.update(effort=None, personality=None)
    outcome, client, _ = _run(_successful_exchange(), request=request)
    assert outcome.status == "completed"
    turn = next(message for message in client if message.get("method") == "turn/start")
    assert "effort" not in turn["params"]
    assert "personality" not in turn["params"]


def test_zero_output_usage_does_not_invent_behavioral_output_before_a_failure() -> None:
    usage = _usage()
    usage["params"]["tokenUsage"]["last"]["outputTokens"] = 0
    usage["params"]["tokenUsage"]["total"]["outputTokens"] = 0
    outcome, _, _ = _run([*_prefix(), usage])
    assert outcome.status == "error"
    assert outcome.error_code == "unexpected-eof"
    assert outcome.usage == ProtocolUsage(input_tokens=100, output_tokens=0, cached_input_tokens=10)
    assert not outcome.behavior_output_observed


def test_late_thread_started_cannot_change_verified_thread_identity() -> None:
    notification = {"method": "thread/started", "params": {"thread": {"id": "other-thread"}}}
    outcome, _, _ = _run([*_prefix(), notification])
    assert outcome.status == "error"
    assert outcome.error_code == "identity-mismatch"


def test_initialization_uses_the_host_supplied_client_version() -> None:
    request = _request()
    request["client_version"] = "2.4.6"

    outcome, client, _ = _run(_successful_exchange(), request=request)

    assert outcome.status == "completed"
    assert client[0]["params"]["clientInfo"] == {
        "name": "ithrl",
        "title": "ithrl",
        "version": "2.4.6",
    }


@pytest.mark.parametrize("value", [None, True, 1, ""])
def test_invalid_client_version_is_refused_before_initialization(value: object) -> None:
    request = _request()
    request["client_version"] = value

    outcome, client, _ = _run(_successful_exchange(), request=request)

    assert outcome.status == "error"
    assert outcome.provider_calls_started == 0
    assert client == []


@pytest.mark.parametrize("call_type", ["function_call", "custom_tool_call"])
def test_tool_checkpoint_is_injected_unchanged_before_empty_continuation(call_type: str) -> None:
    history = [
        {"type": call_type, "call_id": "captured-call", "name": "fixture_tool"},
        {"type": call_type + "_output", "call_id": "captured-call", "output": "Result."},
    ]
    request = _request(history=history, input_items=[], checkpoint_continuation=True)
    outcome, client, _ = _run(_successful_exchange(history=True), request=request)

    assert outcome.status == "completed"
    methods = [message.get("method") for message in client if "method" in message]
    assert methods == [
        "initialize",
        "initialized",
        "thread/start",
        "thread/inject_items",
        "turn/start",
    ]
    injected = next(message for message in client if message.get("method") == "thread/inject_items")
    assert injected["params"] == {"threadId": THREAD_ID, "items": history}
    turn_start = next(message for message in client if message.get("method") == "turn/start")
    assert turn_start["params"]["input"] == []
    assert "toolOutput" not in turn_start["params"]
    assert "checkpointContinuation" not in turn_start["params"]


@pytest.mark.parametrize(
    ("input_items", "history", "continuation"),
    [
        ([], [], False),
        ([], [], True),
        ([{"type": "text", "text": "Prompt."}], [], True),
        ([], [{"type": "message", "role": "user"}], True),
        ([], [{"type": "function_call_output"}], "true"),
    ],
)
def test_invalid_checkpoint_request_is_refused_before_native_start(
    input_items: list[Message], history: list[Message], continuation: Any
) -> None:
    request = _request(history=history, input_items=input_items)
    request["checkpointContinuation"] = continuation
    outcome, client, _ = _run(_successful_exchange(), request=request)
    assert outcome.error_code == "invalid-worker-request"
    assert client == []


@pytest.mark.parametrize(
    ("method", "expected_result"),
    [
        ("item/commandExecution/requestApproval", {"decision": "decline"}),
        ("item/fileChange/requestApproval", {"decision": "decline"}),
        (
            "item/tool/call",
            {
                "contentItems": [{"type": "inputText", "text": "Tool execution is disabled."}],
                "success": False,
            },
        ),
        ("mcpServer/elicitation/request", {"action": "decline", "content": None, "_meta": None}),
    ],
)
def test_action_request_is_declined_and_final_response_loop_stops(
    method: str,
    expected_result: Message,
) -> None:
    action = {"id": "server-action-001", "method": method, "params": {"private": "fixture"}}
    trailing = _successful_exchange()
    outcome, client, audit = _run([*_prefix(), action, *trailing[3:]])

    assert outcome.status == "error"
    assert outcome.error_code == "action-requested"
    assert outcome.actions_requested == 1
    assert outcome.actions_denied == 1
    assert outcome.provider_calls_completed == 0
    assert outcome.final_text is None
    response = next(message for message in client if message.get("id") == "server-action-001")
    assert response == {"id": "server-action-001", "result": expected_result}
    assert not any(message.get("method") == "turn/completed" for message in client)
    assert all(record["kind"] != "summary" for record in audit)


@pytest.mark.parametrize("method", ["item/permissions/requestApproval", "unknown/request"])
def test_unsafe_and_unknown_server_requests_are_rejected(method: str) -> None:
    request_message: Message = {"id": "server-request-001", "method": method, "params": {}}
    outcome, client, _ = _run([*_prefix(), request_message])

    assert outcome.status == "error"
    assert outcome.error_code == "unsupported-server-request"
    assert outcome.actions_requested == 0
    response = next(message for message in client if message.get("id") == "server-request-001")
    assert response["error"] == {"code": -32601, "message": "Request disabled by ithrl."}


@pytest.mark.parametrize(
    "item_type",
    sorted(ACTION_ITEM_TYPES),
)
def test_action_item_notification_fails_closed_without_answering_or_continuing(
    item_type: str,
) -> None:
    action_item = {
        "method": "item/started",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "item": {"id": "action-001", "type": item_type},
        },
    }
    outcome, client, _ = _run([*_prefix(), action_item, *_successful_exchange()[3:]])

    assert outcome.status == "error"
    assert outcome.error_code == "unintercepted-action"
    assert not any(message.get("id") == "action-001" for message in client)


@pytest.mark.parametrize(
    "item_type",
    sorted(PASSIVE_ITEM_TYPES - {"agentMessage", "plan", "reasoning"}),
)
def test_passive_item_notification_preserves_the_exchange(item_type: str) -> None:
    passive_item = {
        "method": "item/started",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "item": {"id": "passive-001", "type": item_type},
        },
    }
    exchange = _successful_exchange()
    turn_started = len(_prefix())

    outcome, _, _ = _run([*exchange[:turn_started], passive_item, *exchange[turn_started:]])

    assert outcome.status == "completed"


def test_unknown_item_notification_fails_closed() -> None:
    item = {
        "method": "item/started",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "item": {"id": "unknown-001", "type": "futureAction"},
        },
    }
    outcome, _, _ = _run([*_prefix(), item])

    assert outcome.status == "error"
    assert outcome.error_code == "unintercepted-action"


def test_unknown_notification_fails_closed() -> None:
    notification = {
        "method": "future/notification",
        "params": {"threadId": THREAD_ID, "turnId": TURN_ID},
    }
    outcome, _, _ = _run([*_prefix(), notification])

    assert outcome.status == "error"
    assert outcome.error_code == "unsupported-notification"


@pytest.mark.parametrize(
    "error_info",
    [
        None,
        "usageLimitExceeded",
        {"responseTooManyFailedAttempts": {"httpStatusCode": 429}},
        {"httpConnectionFailed": {"httpStatusCode": 503}},
    ],
)
@pytest.mark.parametrize("will_retry", [False, True])
@pytest.mark.parametrize("reported_usage", [False, True])
def test_native_error_is_terminal_without_retry_or_metadata_disclosure(
    error_info: object,
    will_retry: bool,
    reported_usage: bool,
) -> None:
    notification = _native_error(will_retry=will_retry, error_info=error_info)
    before_error = [_usage()] if reported_usage else []
    outcome, client, audit = _run(
        [*_prefix(), *before_error, _final_item(), notification, _usage(), _turn_completed()]
    )

    assert outcome == ProtocolOutcome(
        status="error",
        error_code="native-error",
        final_text=None,
        model_returned=MODEL,
        service_tier="standard",
        usage=ProtocolUsage(100, 25, 10) if reported_usage else None,
        provider_acceptance="unknown",
        provider_calls_started=0,
        provider_calls_completed=0,
        actions_requested=0,
        actions_denied=0,
    )
    assert [message["method"] for message in client] == [
        "initialize",
        "initialized",
        "thread/start",
        "turn/start",
    ]
    assert audit[-1] == {"kind": "server", "value": notification}
    for private_text in (
        "Synthetic private error message.",
        "Synthetic private error details.",
        FINAL_TEXT,
    ):
        assert private_text not in repr(outcome)


@pytest.mark.parametrize("will_retry", [False, True])
@pytest.mark.parametrize("acceptance", ["accepted", "unknown"])
def test_native_error_raises_static_diagnostic_without_state_mutation(
    will_retry: bool,
    acceptance: protocol.ProviderAcceptance,
) -> None:
    state = protocol._SessionState(
        thread_id=THREAD_ID,
        turn_id=TURN_ID,
        usage=ProtocolUsage(100, 25, 10),
        provider_acceptance=acceptance,
        actions_requested=1,
        actions_denied=1,
        final_messages={"fixture-message": ("final_answer", FINAL_TEXT)},
    )
    before = asdict(state)
    with pytest.raises(
        CodexProtocolError, match=r"^Codex app-server reported a native error$"
    ) as error:
        protocol._validate_notification(
            "error", _native_error(will_retry=will_retry)["params"], state
        )

    assert error.value.code == "native-error"
    assert "Synthetic private error" not in repr(error.value)
    assert asdict(state) == before


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("threadId", "other-thread", "identity-mismatch"),
        ("threadId", None, "identity-mismatch"),
        ("turnId", "other-turn", "identity-mismatch"),
        ("turnId", True, "identity-mismatch"),
        ("error", None, "invalid-message"),
        ("error", [], "invalid-message"),
        ("error", {}, "invalid-message"),
        ("error", {"message": None}, "invalid-message"),
        ("error", {"message": ""}, "invalid-message"),
        ("error", {"message": True}, "invalid-message"),
        ("willRetry", None, "invalid-message"),
        ("willRetry", 0, "invalid-message"),
        ("willRetry", 1, "invalid-message"),
        ("willRetry", "true", "invalid-message"),
    ],
)
def test_native_error_requires_valid_identity_error_and_boolean_retry(
    field: str,
    value: object,
    code: str,
) -> None:
    notification = _native_error()
    notification["params"][field] = value
    outcome, _, _ = _run([*_prefix(), notification, _usage(), _final_item(), _turn_completed()])

    assert outcome.status == "error"
    assert outcome.error_code == code
    assert outcome.final_text is None
    assert outcome.provider_calls_completed == 0


@pytest.mark.parametrize("field", ["threadId", "turnId", "error", "willRetry"])
def test_native_error_requires_all_control_fields(field: str) -> None:
    notification = _native_error()
    del notification["params"][field]
    outcome, _, _ = _run([*_prefix(), notification])

    assert outcome.error_code == (
        "identity-mismatch" if field in {"threadId", "turnId"} else "invalid-message"
    )
    assert outcome.provider_calls_completed == 0


@pytest.mark.parametrize("prefix_length", [1, 3])
def test_native_error_cannot_establish_thread_or_turn_identity(prefix_length: int) -> None:
    outcome, _, _ = _run([*_prefix()[:prefix_length], _native_error()])

    assert outcome.error_code == "identity-mismatch"
    assert outcome.provider_acceptance in {"not-started", "unknown"}
    assert outcome.provider_calls_completed == 0


def test_thread_warning_is_informational_and_preserved_only_in_the_audit() -> None:
    message = "Sanitized fixture warning."
    warning = {"method": "warning", "params": {"threadId": THREAD_ID, "message": message}}
    outcome, _, audit = _run([*_prefix(), warning, _usage(), _final_item(), _turn_completed()])

    assert outcome.status == "completed"
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0
    assert {"kind": "server", "value": warning} in audit
    assert message not in repr(outcome)


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"threadId": "other-thread", "message": "Fixture warning."}, "identity-mismatch"),
        ({"message": "Fixture warning."}, "identity-mismatch"),
        ({"threadId": THREAD_ID}, "invalid-message"),
        ({"threadId": THREAD_ID, "message": ""}, "invalid-message"),
        ({"threadId": THREAD_ID, "message": True}, "invalid-message"),
    ],
)
def test_warning_requires_the_selected_thread_and_nonempty_text(params: Message, code: str) -> None:
    outcome, _, _ = _run([*_prefix(), {"method": "warning", "params": params}])

    assert outcome.error_code == code
    assert outcome.provider_calls_completed == 0


@pytest.mark.parametrize(
    "params",
    [{"authMode": None}, {"authMode": "chatgpt"}, {"authMode": "chatgpt", "planType": "plus"}],
)
def test_account_updates_are_informational(params: Message) -> None:
    exchange = _successful_exchange()
    outcome, _, _audit = _run(
        [exchange[0], {"method": "account/updated", "params": params}, *exchange[1:]]
    )

    assert outcome.status == "completed"
    assert outcome.provider_acceptance == "accepted"
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"authMode": ""},
        {"authMode": False},
        {"authMode": None, "planType": ""},
        {"authMode": "chatgpt", "planType": 1},
    ],
)
def test_account_updates_require_well_formed_optional_identity_fields(params: Message) -> None:
    outcome, _, _ = _run([_prefix()[0], {"method": "account/updated", "params": params}])

    assert outcome.error_code == "invalid-message"
    assert outcome.provider_acceptance == "not-started"
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0


@pytest.mark.parametrize("position", [1, len(_prefix())])
def test_disabled_remote_control_notification_preserves_the_exchange(position: int) -> None:
    exchange = _successful_exchange()
    notification = {"method": "remoteControl/status/changed", "params": {"status": "disabled"}}
    outcome, _, _audit = _run([*exchange[:position], notification, *exchange[position:]])

    assert outcome.status == "completed"
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0
    assert outcome.actions_requested == outcome.actions_denied == 0


@pytest.mark.parametrize("status", [None, True, "enabled", "connected", "future-status"])
@pytest.mark.parametrize("position", [1, len(_prefix())])
def test_non_disabled_remote_control_stops_without_continuing(
    status: object, position: int
) -> None:
    exchange = _successful_exchange()
    notification = {"method": "remoteControl/status/changed", "params": {"status": status}}
    outcome, client, _ = _run([*exchange[:position], notification, *exchange[position:]])

    assert outcome.status == "error"
    assert outcome.error_code == "remote-control-active"
    assert outcome.provider_calls_completed == 0
    assert outcome.provider_calls_started == 0
    assert client[-1]["method"] == ("thread/start" if position == 1 else "turn/start")


@pytest.mark.parametrize(
    ("method", "fields"),
    [
        ("item/agentMessage/delta", {"delta": "part"}),
        ("item/plan/delta", {"delta": "part"}),
        ("item/reasoning/summaryPartAdded", {"summaryIndex": 0}),
        (
            "item/reasoning/summaryTextDelta",
            {"delta": "part", "summaryIndex": 0},
        ),
        ("item/reasoning/textDelta", {"contentIndex": 0, "delta": "part"}),
    ],
)
def test_verified_passive_notifications_preserve_the_exchange(
    method: str,
    fields: Message,
) -> None:
    notification = {
        "method": method,
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "itemId": "item-001",
            **fields,
        },
    }
    exchange = _successful_exchange()
    turn_started = len(_prefix())
    outcome, _, _ = _run([*exchange[:turn_started], notification, *exchange[turn_started:]])

    assert outcome.status == "completed"


def test_turn_scoped_notification_before_turn_identity_is_rejected() -> None:
    foreign = _final_item("FOREIGN")
    outcome, _, _ = _run([*_prefix()[:-1], foreign])

    assert outcome.status == "error"
    assert outcome.error_code == "identity-mismatch"


def test_cumulative_usage_can_exceed_last_increment_without_inventing_requests() -> None:
    usage = _usage()
    usage["params"]["tokenUsage"]["total"]["inputTokens"] = 101
    exchange = _successful_exchange()
    usage_index = len(_prefix())
    outcome, _, _ = _run([*exchange[:usage_index], usage, *exchange[usage_index + 1 :]])

    assert outcome.status == "completed"
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0
    assert outcome.usage == ProtocolUsage(
        input_tokens=101, output_tokens=25, cached_input_tokens=10
    )
    assert outcome.behavior_output_observed


def test_thread_lifecycle_and_global_notifications_preserve_the_exchange() -> None:
    exchange = _successful_exchange()
    turn_started = len(_prefix())
    notifications: list[Message] = [
        {
            "method": "thread/status/changed",
            "params": {"threadId": THREAD_ID, "status": {"type": "active"}},
        },
        {
            "method": "model/verification",
            "params": {"threadId": THREAD_ID, "turnId": TURN_ID, "verifications": []},
        },
        {
            "method": "account/rateLimits/updated",
            "params": {"rateLimits": {}},
        },
    ]
    outcome, _, _ = _run([*exchange[:turn_started], *notifications, *exchange[turn_started:]])

    assert outcome.status == "completed"


def test_model_reroute_updates_returned_model() -> None:
    exchange = _successful_exchange()
    turn_started = len(_prefix())
    reroute = {
        "method": "model/rerouted",
        "params": {
            "threadId": THREAD_ID,
            "turnId": TURN_ID,
            "fromModel": MODEL,
            "toModel": "fixture-model-rerouted",
            "reason": "capacity",
        },
    }
    outcome, _, _ = _run([*exchange[:turn_started], reroute, *exchange[turn_started:]])

    assert outcome.status == "completed"
    assert outcome.model_returned == "fixture-model-rerouted"


def test_mismatched_response_id_is_not_treated_as_a_request_result() -> None:
    outcome, _, _ = _run([{"id": 99, "result": {}}])

    assert outcome.status == "error"
    assert outcome.error_code == "unexpected-response"
    assert outcome.provider_calls_started == 0


@pytest.mark.parametrize(
    "bad_params",
    [
        {"threadId": "other-thread", "turnId": TURN_ID},
        {"threadId": THREAD_ID, "turnId": "other-turn"},
    ],
)
def test_mismatched_thread_or_turn_identity_is_rejected(bad_params: dict[str, str]) -> None:
    message = _usage()
    message["params"] = bad_params | {
        "tokenUsage": {
            "last": {"inputTokens": 1, "outputTokens": 1, "cachedInputTokens": 0},
            "total": {"inputTokens": 1, "outputTokens": 1, "cachedInputTokens": 0},
        }
    }
    outcome, _, _ = _run([*_prefix(), message])

    assert outcome.status == "error"
    assert outcome.error_code == "identity-mismatch"


def test_malformed_and_non_object_json_are_content_safe() -> None:
    for raw in (b"not-json\n", b"[]\n"):
        writer = io.BytesIO()
        audit = io.StringIO()
        outcome = run_session(io.BytesIO(raw), writer, audit, _request())
        expected = "invalid-json" if raw.startswith(b"not") else "invalid-message"
        assert outcome.error_code == expected
        assert "Prompt." not in repr(outcome)
        assert "Prompt." not in str(outcome)


def test_non_finite_json_number_is_rejected() -> None:
    outcome = run_session(
        io.BytesIO(b'{"id":1,"result":{"value":NaN}}\n'),
        io.BytesIO(),
        io.StringIO(),
        _request(),
    )

    assert outcome.error_code == "invalid-json"


def test_oversized_protocol_line_is_rejected() -> None:
    oversized = b"{" + b"x" * protocol.MAX_PROTOCOL_LINE_BYTES + b"\n"
    outcome = run_session(io.BytesIO(oversized), io.BytesIO(), io.StringIO(), _request())

    assert outcome.status == "error"
    assert outcome.error_code == "line-limit"


def test_message_limit_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protocol, "MAX_PROTOCOL_MESSAGES", 0)

    outcome, _, _ = _run([])

    assert outcome.status == "error"
    assert outcome.error_code == "message-limit"


def test_missing_final_response_has_actionable_error() -> None:
    outcome, _, _ = _run([*_prefix(), _usage(), _turn_completed()])

    assert outcome.status == "error"
    assert outcome.error_code == "missing-final-response"
    assert outcome.final_text is None


def test_multiple_final_responses_are_ambiguous() -> None:
    first = _final_item("first")
    second = _final_item("second")
    second["params"]["item"]["id"] = "message-fixture-002"
    outcome, _, _ = _run([*_prefix(), _usage(), first, second, _turn_completed()])

    assert outcome.status == "error"
    assert outcome.error_code == "ambiguous-completion"
    assert outcome.final_text is None


def test_missing_usage_is_not_reported_as_a_success() -> None:
    outcome, _, _ = _run([*_prefix(), _final_item(), _turn_completed()])

    assert outcome.status == "error"
    assert outcome.error_code == "missing-usage"
    assert outcome.provider_calls_completed == 0


def test_failed_turn_is_not_reported_as_a_success() -> None:
    outcome, _, _ = _run([*_prefix(), _usage(), _turn_completed(status="failed")])

    assert outcome.status == "error"
    assert outcome.error_code == "turn-failed"
    assert outcome.provider_calls_completed == 0


def test_transcript_round_trip_duplicate_summary_and_tamper_rejection() -> None:
    outcome, _, audit = _physical_transcript()
    transcript = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in audit
    )

    assert parse_transcript(transcript.encode("utf-8")) == outcome

    duplicate = transcript + json.dumps(audit[-1], separators=(",", ":")) + "\n"
    with pytest.raises(CodexProtocolError, match="unique summary"):
        parse_transcript(duplicate.encode("utf-8"))

    tampered_records = list(audit)
    tampered_records[-1] = {
        **tampered_records[-1],
        "value": {**tampered_records[-1]["value"], "extra": "tampered"},
    }
    with pytest.raises(CodexProtocolError, match="summary"):
        parse_transcript(_server_bytes(tampered_records))


def test_transcript_rejects_malformed_and_oversized_records() -> None:
    with pytest.raises(CodexProtocolError, match="invalid JSON"):
        parse_transcript(b'{"kind":"summary"\n')

    oversized = b"{" + b"x" * protocol.MAX_PROTOCOL_LINE_BYTES + b"}\n"
    with pytest.raises(CodexProtocolError, match="line limit"):
        parse_transcript(oversized)


def test_transcript_limit_includes_client_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome, _, audit = _physical_transcript()
    monkeypatch.setattr(transcript, "MAX_PROTOCOL_MESSAGES", 2)
    monkeypatch.setattr(transcript, "MAX_CLIENT_PROTOCOL_MESSAGES", 3)
    records = [
        *({"kind": "server", "value": {"id": 1}} for _ in range(2)),
        *({"kind": "client", "value": {"id": 1}} for _ in range(3)),
        *(record for record in audit if record["kind"] == "provider"),
        audit[-1],
    ]

    assert parse_transcript(_server_bytes(records)) == outcome
    with pytest.raises(CodexProtocolError, match="invalid shape"):
        parse_transcript(_server_bytes([{"kind": "server", "value": {"id": 1}}, *records]))


def test_captured_final_text_is_hidden_from_outcome_repr_but_round_trips() -> None:
    outcome, _, audit = _physical_transcript(text="private fixture response")

    assert "private fixture response" not in repr(outcome)
    assert parse_transcript(_server_bytes(audit)).final_text == "private fixture response"


def test_protocol_value_objects_reject_inconsistent_outcomes() -> None:
    with pytest.raises(ValueError, match="completed Codex outcome"):
        ProtocolOutcome(
            status="completed",
            error_code="bad",
            final_text=None,
            model_returned=None,
            service_tier=None,
            usage=None,
            provider_acceptance="unknown",
            provider_calls_started=0,
            provider_calls_completed=0,
            actions_requested=0,
            actions_denied=0,
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"behavior_output_observed": 1}, "visibility must be a boolean"),
        ({"status": "error", "error_code": None, "final_text": None}, "failed Codex outcome"),
        ({"status": "error", "error_code": "failed"}, "failed Codex outcome"),
    ],
)
def test_protocol_outcome_requires_explicit_visibility_and_consistent_error_state(
    changes: dict[str, Any], message: str
) -> None:
    outcome, _, _ = _physical_transcript()
    arguments: dict[str, Any] = asdict(outcome)
    arguments.update(changes)
    with pytest.raises(ValueError, match=message):
        ProtocolOutcome(**arguments)


def _receipt(kind: str, ordinal: int, count: int, status: int = 0) -> Message:
    return {
        "kind": "provider",
        "value": {
            "kind": kind,
            "ordinal": ordinal,
            "count": count,
            "status": status,
            "request_bytes": ordinal * 32,
            "response_bytes": 64 if kind == "completed" else 0,
        },
    }


def _physical_transcript(
    *, text: str = FINAL_TEXT
) -> tuple[ProtocolOutcome, list[Message], list[Message]]:
    # Explicit receipts are a normalization fixture, independent of the RPC fixture.
    native, client, audit = _run(_successful_exchange(text=text))
    outcome = replace(native, provider_calls_started=1, provider_calls_completed=1)
    audit.extend(
        [
            _receipt("reserved", 1, 0),
            _receipt("started", 1, 1),
            _receipt("completed", 1, 1, 200),
            {
                "kind": "provider",
                "value": {
                    **_receipt("completed", 1, 1, 200)["value"],
                    "kind": "closed",
                    "status": 0,
                },
            },
            {"kind": "summary", "value": asdict(outcome)},
        ]
    )
    return outcome, client, audit


def test_native_exchange_does_not_establish_physical_counts_or_publish_summary() -> None:
    outcome, _, audit = _run(_successful_exchange())
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0
    assert physical_request_counts(_server_bytes(audit)) is None
    with pytest.raises(CodexProtocolError, match="unique summary"):
        parse_transcript(_server_bytes(audit))
    audit.append({"kind": "summary", "value": asdict(outcome)})
    with pytest.raises(CodexProtocolError, match="provider receipts"):
        parse_transcript(_server_bytes(audit))


@pytest.mark.parametrize("field", ["inputTokens", "outputTokens", "cachedInputTokens"])
def test_cumulative_usage_must_not_decrease(field: str) -> None:
    earlier, later = _usage(), _usage()
    later["params"]["tokenUsage"]["last"][field] -= 1
    later["params"]["tokenUsage"]["total"][field] -= 1
    outcome, _, _ = _run([*_prefix(), earlier, later])
    assert outcome.error_code == "invalid-usage"
    assert outcome.usage == ProtocolUsage(100, 25, 10)


@pytest.mark.parametrize("field", ["inputTokens", "outputTokens", "cachedInputTokens"])
def test_last_usage_cannot_exceed_total(field: str) -> None:
    usage = _usage()
    usage["params"]["tokenUsage"]["last"][field] += 1
    outcome, _, _ = _run([*_prefix(), usage])
    assert outcome.error_code == "invalid-usage"


def test_multiple_usage_increments_preserve_complete_cumulative_usage() -> None:
    first, second = _usage(), _usage()
    second["params"]["tokenUsage"]["total"] = {
        "inputTokens": 200,
        "outputTokens": 50,
        "cachedInputTokens": 20,
    }
    outcome, _, _ = _run([*_prefix(), first, second, _final_item(), _turn_completed()])
    assert outcome.status == "completed"
    assert outcome.usage == ProtocolUsage(200, 50, 20)
    assert outcome.provider_calls_started == outcome.provider_calls_completed == 0


@pytest.mark.parametrize(
    "mutation",
    [
        "summary-count",
        "missing-start",
        "duplicate-start",
        "after-summary",
        "rejected",
        "invalid-close",
        "invalid-completion",
        "invalid-failure",
    ],
)
def test_transcript_requires_ordered_receipts_and_safe_transport(mutation: str) -> None:
    _, _, audit = _physical_transcript()
    provider_index = next(i for i, record in enumerate(audit) if record["kind"] == "provider")
    if mutation == "summary-count":
        audit[-1]["value"]["provider_calls_started"] = 2
    elif mutation == "missing-start":
        del audit[provider_index + 1]
    elif mutation == "duplicate-start":
        audit.insert(provider_index + 2, audit[provider_index + 1])
    elif mutation == "after-summary":
        audit.append({"kind": "client", "value": {}})
    elif mutation == "invalid-close":
        next(
            record
            for record in audit
            if record["kind"] == "provider" and record["value"]["kind"] == "closed"
        )["value"]["status"] = 1
    elif mutation == "invalid-completion":
        next(
            record
            for record in audit
            if record["kind"] == "provider" and record["value"]["kind"] == "completed"
        )["value"]["status"] = 99
    elif mutation == "invalid-failure":
        failed = _receipt("failed", 9, 1)
        failed["value"].update(request_bytes=32, response_bytes=64)
        audit.insert(-2, failed)
    else:
        rejected = _receipt("rejected", 0, 1, 429)
        rejected["value"].update(request_bytes=32, response_bytes=64)
        audit.insert(-2, rejected)
    with pytest.raises(CodexProtocolError):
        parse_transcript(_server_bytes(audit))


def test_partial_failure_recovers_only_receipt_backed_physical_counts() -> None:
    records = [_receipt("reserved", 1, 0), _receipt("started", 1, 1)]
    data = _server_bytes(records)
    assert physical_request_counts(data) == (1, 0)
    assert physical_request_counts(data + b'{"kind":"prov') == (1, 0)
    assert physical_request_counts(b'{"kind":"prov') is None
    assert physical_request_counts(_server_bytes(records[:1])) is None
    for tail in (
        _server_bytes([_receipt("started", 1, 1)]),
        b"invalid-json\n",
        b'{"kind":"invalid","value":{}}\n',
    ):
        assert physical_request_counts(data + tail) == (1, 0)
        completed = _server_bytes([*records, _receipt("completed", 1, 1, 200)])
        assert physical_request_counts(completed + tail) == (1, 1)
        # Corrupt output must not prove that no request started.
        closed = _server_bytes([_receipt("closed", 0, 0)])
        assert physical_request_counts(closed + tail) is None


def test_transport_closure_proves_zero_without_native_summary() -> None:
    receipt = _receipt("closed", 0, 0)
    assert physical_request_counts(_server_bytes([receipt])) == (0, 0)
    _, _, audit = _physical_transcript()
    audit.insert(-1, _receipt("started", 2, 2))
    with pytest.raises(CodexProtocolError, match="provider receipts"):
        parse_transcript(_server_bytes(audit))


@pytest.mark.parametrize("turn_started", [False, True])
def test_rpc_turn_acceptance_does_not_establish_provider_acceptance(turn_started: bool) -> None:
    notifications: list[Message] = (
        [
            {
                "method": "turn/started",
                "params": {
                    "threadId": THREAD_ID,
                    "turn": {"id": TURN_ID, "status": "inProgress", "items": []},
                },
            }
        ]
        if turn_started
        else []
    )
    outcome, _, _ = _run(
        [
            *_prefix(),
            *notifications,
            _native_error(error_info="serverOverloaded"),
        ]
    )
    assert outcome.error_code == "provider-overloaded"
    assert outcome.provider_acceptance == "unknown"


def test_successful_native_completion_establishes_provider_acceptance() -> None:
    outcome, _, _ = _run(_successful_exchange())
    assert outcome.status == "completed"
    assert outcome.provider_acceptance == "accepted"
