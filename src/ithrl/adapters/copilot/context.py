"""Compile editable context graphs from parsed GitHub Copilot CLI sessions."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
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
from ithrl.mutation import EditableText
from ithrl.tool_output_text import EditableToolOutputText

_HARNESS = "copilot"
_SOURCE = "source/events.jsonl"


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
    """Discover effective historical user text, excluding the fixed current input."""

    sites = []
    for node, record in _editable_prior_records(session, selector, context):
        if record.get("type") != "user.message":
            continue
        data = _object(record.get("data"))
        content = data.get("transformedContent", data.get("content"))
        if isinstance(content, str):
            sites.append(EditableText(node.id, 0, content))
    return tuple(sites)


def editable_tool_output_text(
    session: NativeSession, selector: DecisionSelector, context: ContextGraph
) -> tuple[EditableToolOutputText, ...]:
    """Discover prior model-facing tool output text without editing the fixed current input."""

    sites = []
    for node, record in _editable_prior_records(session, selector, context):
        if record.get("type") != "tool.execution_complete":
            continue
        result = _object(_object(record.get("data")).get("result"))
        content = result.get("content")
        if isinstance(content, str):
            sites.append(EditableToolOutputText(node.id, "/data/result/content", content))
    return tuple(sites)


def _editable_prior_records(
    session: NativeSession, selector: DecisionSelector, context: ContextGraph
) -> Iterator[tuple[ContextNode, JsonObject]]:
    records = session.records
    validate_decision_selector(
        session,
        selector,
        records,
        harness=_HARNESS,
        source=_SOURCE,
        record_selector=source_selector,
    )
    fixed_input = decision_input_node_id(context.nodes, records, selector)
    return (
        (node, records[node.selector.line - 1])
        for node in context.nodes
        if node.mutable
        and not node.protected
        and node.selector is not None
        and node.id != fixed_input
    )


def decision_input_node_id(
    nodes: tuple[ContextNode, ...], records: tuple[JsonObject, ...], selector: DecisionSelector
) -> str | None:
    """Locate the latest user or tool input since the previous assistant turn.

    That input stays fixed during intervention. None means its source record is
    absent from the supplied graph.
    """

    boundary = selector.context_before_line
    if (
        boundary < 2
        or boundary > len(records)
        or records[boundary - 1].get("type") != "assistant.turn_start"
        or _object(records[boundary - 1].get("data")).get("turnId") != selector.turn_id
    ):
        raise AdapterError(
            AdapterErrorCode.INVALID_SESSION,
            "the selected Copilot decision has no matching assistant turn boundary",
        )
    for index in range(boundary - 2, -1, -1):
        if records[index].get("type") == "assistant.turn_start":
            break
        if records[index].get("type") in {"user.message", "tool.execution_complete"}:
            return next(
                (
                    node.id
                    for node in nodes
                    if node.selector is not None and node.selector.line == index + 1
                ),
                None,
            )
    raise AdapterError(
        AdapterErrorCode.INVALID_SESSION,
        "the selected Copilot decision has no supported native input",
    )


def source_selector(index: int, record: JsonObject) -> SourceRecordSelector:
    """Return the stable native selector for one Copilot JSONL record."""

    return SourceRecordSelector(
        line=index + 1,
        identity_key="id",
        identity_value=cast(str, record["id"]),
    )


def opaque_prefix(records: tuple[JsonObject, ...]) -> tuple[bool, ...]:
    """Track whether each source prefix contains frozen opaque context."""

    prefixes: list[bool] = [False]
    for record in records:
        record_type = cast(str, record["type"])
        prefixes.append(prefixes[-1] or _is_opaque(record_type))
    return tuple(prefixes)


def _context_nodes(records: tuple[JsonObject, ...]) -> tuple[ContextNode, ...]:
    nodes: list[ContextNode] = []
    tool_requests: dict[str, str] = {}
    tool_starts: dict[str, str] = {}
    references: dict[str, str] = {}

    for index, record in enumerate(records):
        record_type = cast(str, record["type"])
        digest = content_digest(record)
        selector = source_selector(index, record)
        node_id = stable_source_context_id(
            source=_SOURCE,
            selector=selector,
            kind=record_type,
            digest=digest,
        )
        nodes.append(
            ContextNode(
                id=node_id,
                kind=record_type,
                selector=selector,
                mutable=_is_mutable(record_type),
                protected=_is_protected(record_type),
                depends_on=_dependencies(
                    record_type, record, tool_requests, tool_starts, references
                ),
                source=_SOURCE,
                digest=digest,
            )
        )
        _remember_tool_relationship(record_type, record, node_id, tool_requests, tool_starts)
        references[cast(str, record["id"])] = node_id
        data = _object(record.get("data"))
        if record_type == "skill.invoked" and isinstance(content := data.get("content"), str):
            references[f"sha256:{hashlib.sha256(content.encode()).hexdigest()}"] = node_id

    return tuple(nodes)


def _dependencies(
    record_type: str,
    record: JsonObject,
    requests: dict[str, str],
    starts: dict[str, str],
    references: dict[str, str],
) -> tuple[str, ...]:
    """Link nested prior-record references and the tool request/start/completion chain.

    These conservative edges prevent removals from leaving dangling native references.
    """

    data = _object(record.get("data"))
    dependencies = set()
    pending: list[JsonValue] = [data]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str) and value in references:
            dependencies.add(references[value])
    tool_call_id = _string(data.get("toolCallId"))
    if record_type == "tool.execution_start" and tool_call_id in requests:
        dependencies.add(requests[tool_call_id])
    elif record_type == "tool.execution_complete" and tool_call_id in starts:
        dependencies.add(starts[tool_call_id])
    elif tool_call_id in requests:
        dependencies.add(requests[tool_call_id])
    return tuple(sorted(dependencies))


def removal_constraints(
    nodes: tuple[ContextNode, ...], records: tuple[JsonObject, ...]
) -> tuple[str | None, dict[str, str]]:
    """Locate the latest user message and group tool events with their request message."""
    user = None
    requests: dict[str, str] = {}
    owners: dict[str, str] = {}
    for node in nodes:
        if node.selector is None:
            continue
        data = _object(records[node.selector.line - 1].get("data"))
        if node.kind == "user.message":
            user = node.id
        if node.kind == "assistant.message":
            _remember_requests(data, node.id, requests)
        elif node.kind in {"tool.execution_start", "tool.execution_complete"}:
            call = _string(data.get("toolCallId"))
            if call is not None and call in requests:
                owners[node.id] = requests[call]
    return user, owners


def _remember_requests(data: JsonObject, node_id: str, requests: dict[str, str]) -> None:
    tools = data.get("toolRequests")
    if isinstance(tools, list):
        # The session parser validates request objects and nonempty tool call IDs.
        for request in cast(list[JsonObject], tools):
            requests[cast(str, request["toolCallId"])] = node_id


def _remember_tool_relationship(
    record_type: str,
    record: JsonObject,
    node_id: str,
    requests: dict[str, str],
    starts: dict[str, str],
) -> None:
    data = _object(record.get("data"))
    if record_type == "assistant.message":
        _remember_requests(data, node_id, requests)
    elif record_type == "tool.execution_start" and (
        tool_call_id := _string(data.get("toolCallId"))
    ):
        starts[tool_call_id] = node_id


def _is_mutable(record_type: str) -> bool:
    return record_type in {
        "assistant.message",
        "model.message",
        "skill.invoked",
        "tool.execution_complete",
        "tool.execution_start",
        "user.message",
    }


def _is_protected(record_type: str) -> bool:
    return record_type in {
        "assistant.turn_end",
        "assistant.turn_start",
        "session.start",
        "session.task_complete",
    }


def _is_opaque(record_type: str) -> bool:
    return not _is_mutable(record_type) and not _is_protected(record_type)


def _object(value: JsonValue | None) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _string(value: JsonValue | None) -> str | None:
    return value if isinstance(value, str) and value else None
