"""Compile editable context graphs from parsed Codex CLI sessions."""

from __future__ import annotations

from typing import cast

from ithrl.adapters.contracts import NativeSession, validate_decision_selector
from ithrl.adapters.errors import AdapterError, AdapterErrorCode
from ithrl.context import (
    MAX_CONTEXT_NODES,
    ContextGraph,
    ContextNode,
    JsonObject,
    JsonValue,
    SourceRecordSelector,
    content_digest,
    stable_source_context_id,
)
from ithrl.decisions import DecisionSelector
from ithrl.mutation import EditableText, editable_message_text
from ithrl.tool_output_text import EditableToolOutputText

_HARNESS = "codex"
_SOURCE = "source/rollout.jsonl"
_CALL_TYPES = frozenset({"custom_tool_call", "function_call"})
_OUTPUT_TYPES = frozenset({"custom_tool_call_output", "function_call_output"})
_STRUCTURAL_RECORD_TYPES = frozenset({"session_meta", "turn_context", "world_state"})
_MODEL_INPUT_TYPES = frozenset({"message", "custom_tool_call_output", "function_call_output"})
_OPAQUE_RECORD_TYPES = frozenset(
    {
        "inter_agent_communication_metadata",
        "token_usage_record",
        "world_state",
    }
)


def compile_context(session: NativeSession, selector: DecisionSelector) -> ContextGraph:
    """Build context preceding one selector produced from the parsed session."""

    records = session.records
    validate_decision_selector(
        session,
        selector,
        records,
        harness=_HARNESS,
        source=_SOURCE,
        record_selector=source_selector,
    )
    context_count = selector.context_before_line - 1
    if context_count > MAX_CONTEXT_NODES:
        raise AdapterError(
            AdapterErrorCode.CONTEXT_TOO_LARGE,
            "selected decision has too many preceding context records",
        )
    return ContextGraph(nodes=_context_nodes(records[:context_count]))


def editable_text(
    session: NativeSession, selector: DecisionSelector, context: ContextGraph
) -> tuple[EditableText, ...]:
    """Discover ordinary prior-user text while preserving the selected turn input."""

    records = session.records
    trigger_id = decision_input_node_id(context.nodes, records, selector)
    return tuple(
        site
        for node in context.nodes
        if node.id != trigger_id and node.selector is not None
        for record in (records[node.selector.line - 1],)
        if record.get("type") == "response_item"
        for site in editable_message_text(node, _object(record.get("payload")))
    )


def editable_tool_output_text(
    session: NativeSession, selector: DecisionSelector, context: ContextGraph
) -> tuple[EditableToolOutputText, ...]:
    """Discover prior output fields through the verified native call dependency."""

    records = session.records
    trigger_id = decision_input_node_id(context.nodes, records, selector)
    by_id = context.by_id
    sites: list[EditableToolOutputText] = []
    for node in context.nodes:
        if (
            node.id == trigger_id
            or not node.mutable
            or node.protected
            or node.selector is None
            or len(node.depends_on) != 1
            or node.kind
            not in {"response_item.custom_tool_call_output", "response_item.function_call_output"}
        ):
            continue
        call = by_id[node.depends_on[0]]
        if call.selector is None:
            continue
        call_payload = _object(records[call.selector.line - 1].get("payload"))
        if not _string(call_payload.get("name")):
            continue
        payload = _object(records[node.selector.line - 1].get("payload"))
        for path, text in _tool_output_fields(payload.get("output")):
            sites.append(EditableToolOutputText(node.id, path, text))
    return tuple(sites)


def is_text_tool_output(value: JsonValue | None) -> bool:
    """Recognize a string or a complete list of native text blocks, including an empty list."""

    return isinstance(value, str) or (
        isinstance(value, list)
        and all(
            isinstance(item, dict)
            and item.get("type") == "input_text"
            and isinstance(item.get("text"), str)
            for item in value
        )
    )


def _tool_output_fields(output: JsonValue | None) -> tuple[tuple[str, str], ...]:
    if not is_text_tool_output(output):
        return ()
    if isinstance(output, str):
        return (("/payload/output", output),)
    return tuple(
        (f"/payload/output/{index}/text", cast(str, cast(JsonObject, item)["text"]))
        for index, item in enumerate(cast(list[JsonValue], output))
    )


def removal_constraints(
    nodes: tuple[ContextNode, ...], records: tuple[JsonObject, ...]
) -> tuple[str | None, dict[str, str]]:
    """Locate the latest user-role message. Call dependencies are already in the graph."""
    for node in reversed(nodes):
        if node.selector is None:
            continue
        record = records[node.selector.line - 1]
        payload = _object(record.get("payload"))
        if (
            record.get("type") == "response_item"
            and payload.get("type") == "message"
            and payload.get("role") == "user"
        ):
            return node.id, {}
    return None, {}


def decision_input_node_id(
    nodes: tuple[ContextNode, ...], records: tuple[JsonObject, ...], selector: DecisionSelector
) -> str:
    """Identify the last native model input before the selected decision boundary."""

    boundary = selector.context_before_line
    for node in reversed(nodes):
        native_selector = node.selector
        if native_selector is None or native_selector.line >= boundary:
            continue
        record = records[native_selector.line - 1]
        if record.get("type") != "response_item":
            continue
        payload = _object(record.get("payload"))
        item_type = _string(payload.get("type"))
        if item_type not in _MODEL_INPUT_TYPES:
            continue
        if item_type != "message" or payload.get("role") in {"user", "developer", "system"}:
            return node.id
    raise AdapterError(
        AdapterErrorCode.INVALID_SESSION,
        "the selected Codex decision has no supported triggering input",
    )


def source_selector(index: int, record: JsonObject) -> SourceRecordSelector:
    """Return the stable native selector for one Codex JSONL record."""

    ordinal = record.get("ordinal")
    if type(ordinal) is int:
        return SourceRecordSelector(
            line=index + 1,
            identity_key="ordinal",
            identity_value=ordinal,
        )
    return SourceRecordSelector(line=index + 1)


def opaque_prefix(records: tuple[JsonObject, ...]) -> tuple[bool, ...]:
    """Track whether each source prefix contains frozen opaque context."""

    prefixes: list[bool] = [False]
    for record in records:
        prefixes.append(prefixes[-1] or _is_opaque_record(record))
    return tuple(prefixes)


def _context_nodes(records: tuple[JsonObject, ...]) -> tuple[ContextNode, ...]:
    nodes: list[ContextNode] = []
    calls: dict[str, str] = {}
    for index, record in enumerate(records):
        record_type = cast(str, record["type"])
        payload = _object(record.get("payload"))
        kind = _context_kind(record_type, payload)
        digest = content_digest(record)
        selector = source_selector(index, record)
        node_id = stable_source_context_id(
            source=_SOURCE,
            selector=selector,
            kind=kind,
            digest=digest,
        )
        nodes.append(
            ContextNode(
                id=node_id,
                kind=kind,
                selector=selector,
                mutable=_is_mutable(record_type, payload),
                protected=_is_protected(record_type, payload),
                depends_on=_dependencies(record_type, payload, calls),
                source=_SOURCE,
                digest=digest,
            )
        )
        _remember_call(record_type, payload, node_id, calls)
    return tuple(nodes)


def _context_kind(record_type: str, payload: JsonObject) -> str:
    if record_type == "response_item" and (item_type := _string(payload.get("type"))):
        return f"response_item.{item_type}"
    if record_type == "event_msg" and (event_type := _string(payload.get("type"))):
        return f"event_msg.{event_type}"
    return record_type


def _dependencies(
    record_type: str,
    payload: JsonObject,
    calls: dict[str, str],
) -> tuple[str, ...]:
    item_type = _string(payload.get("type"))
    call_id = _string(payload.get("call_id"))
    if record_type == "response_item" and item_type in _OUTPUT_TYPES and call_id in calls:
        return (calls[call_id],)
    return ()


def _remember_call(
    record_type: str,
    payload: JsonObject,
    node_id: str,
    calls: dict[str, str],
) -> None:
    item_type = _string(payload.get("type"))
    call_id = _string(payload.get("call_id"))
    if record_type == "response_item" and item_type in _CALL_TYPES and call_id is not None:
        calls[call_id] = node_id


def _is_mutable(record_type: str, payload: JsonObject) -> bool:
    if record_type != "response_item":
        return False
    item_type = _string(payload.get("type"))
    if item_type == "message":
        return payload.get("role") in {"user", "assistant"}
    return item_type in _CALL_TYPES or item_type in _OUTPUT_TYPES


def _is_protected(record_type: str, payload: JsonObject) -> bool:
    if record_type in _STRUCTURAL_RECORD_TYPES:
        return True
    return record_type == "event_msg" and _string(payload.get("type")) in {
        "task_started",
        "task_complete",
    }


def _is_opaque(kind: str) -> bool:
    if kind in _OPAQUE_RECORD_TYPES:
        return True
    if kind.startswith("event_msg."):
        return kind not in {"event_msg.task_started", "event_msg.task_complete"}
    if kind.startswith("response_item."):
        return kind.removeprefix("response_item.") not in {
            "custom_tool_call",
            "custom_tool_call_output",
            "function_call",
            "function_call_output",
            "message",
        }
    return kind not in {"session_meta", "turn_context"}


def _is_opaque_record(record: JsonObject) -> bool:
    record_type = cast(str, record["type"])
    return _is_opaque(_context_kind(record_type, _object(record.get("payload"))))


def _object(value: JsonValue | None) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _string(value: JsonValue | None) -> str | None:
    return value if isinstance(value, str) and value else None
