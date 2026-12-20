"""Disposable SDK host for one native Copilot turn without a new user message."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import ssl
import stat
import sys
import threading
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from io import BytesIO
from itertools import chain, islice
from pathlib import Path
from typing import TYPE_CHECKING, Any, Never, Protocol, cast, override
from urllib.parse import SplitResult, urlsplit

if TYPE_CHECKING:
    import httpx
    from copilot import CopilotRequestContext

    class _RequestContext(Protocol):
        session_id: str | None
        parent_agent_id: str | None
        transport: str


MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_NATIVE_SESSION_BYTES = 64 * 1024 * 1024
_SANDBOX_ROOT = "/tmp/ithrl-state"  # noqa: S108 - private process namespace
_MAX_MODEL_BYTES = 1024
_MAX_SHELL_ACTIONS = 32  # BehaviorObservation limit; worker runs without project imports.
_MAX_TOOL_ID_LENGTH = 512
_MAX_CATALOG_ATTEMPTS = 3
_MAX_METADATA_REQUESTS = 3
_MAX_OUTPUT_LINE_BYTES = 1024 * 1024
_MAX_COMMANDS = 128
_MAX_COMMAND_DESCRIPTION_LENGTH = 4096
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,255}$")

# Explicitly interpreted event classes. Session/model telemetry and sandbox decisions
# remain private observations; unknown essential event namespaces terminate the
# attempt before any further inference forwarding.
_ALLOWED_EVENTS = frozenset(
    {
        "session.resume",
        "sandbox.decision",
        "session.tools_updated",
        "session.managed_settings_resolved",
        "session.skills_loaded",
        "session.indexed_search",
        "session.info",
        "session.warning",
        "session.mcp_servers_loaded",
        "system.message",
        "commands.changed",
        "instruction.update",
        "pending_messages.modified",
        "prompt_cache_break",
        "session.usage_info",
        "assistant.turn_start",
        "model.call_start",
        "model.call_finished",
        "model.call_final_result",
        "assistant.usage",
        "assistant.reasoning",
        "assistant.message",
        "assistant.turn_end",
        "assistant.idle",
        "session.idle",
        "session.usage_checkpoint",
        "session.background_tasks_changed",
        "tool.execution_start",
        "tool.execution_complete",
        "session.error",
    }
)


class WorkerError(RuntimeError):
    """A content-safe Copilot worker refusal."""


class _InferenceInputError(WorkerError):
    """The request input failed validation independently of pending context proof."""


def _valid_commands_changed(data: object) -> bool:
    # Keep this stdlib-only worker check aligned with protocol decoding. The
    # isolated worker cannot import project modules or register native commands.
    if not isinstance(data, dict) or set(data) != {"commands"}:
        return False
    commands = data["commands"]
    return (
        isinstance(commands, list)
        and len(commands) <= _MAX_COMMANDS
        and all(
            isinstance(command, dict)
            and {"name"} <= command.keys() <= {"name", "description"}
            and isinstance(command["name"], str)
            and 0 < len(command["name"]) <= _MAX_TOOL_ID_LENGTH
            and (
                "description" not in command
                or (
                    isinstance(command["description"], str)
                    and len(command["description"]) <= _MAX_COMMAND_DESCRIPTION_LENGTH
                )
            )
            for command in commands
        )
    )


def _is_initial_sandbox_guidance(event: Mapping[str, object]) -> bool:
    """Recognize runtime sandbox guidance; callers prove its position and origin."""

    data = event.get("data")
    if (
        event.get("agentId") is not None
        or event.get("ephemeral", False) is not False
        or not isinstance(data, dict)
        or not {"authority", "boundary", "content", "fallback", "lifetime", "name"}
        <= data.keys()
        <= {"authority", "boundary", "content", "fallback", "lifetime", "name", "postInitial"}
        or data.get("postInitial", False) is not False
        or data.get("authority") != "runtime"
        or data.get("boundary") != "nextModelRequest"
        or data.get("fallback") != "rebuildSystemPrompt"
        or data.get("lifetime") != "persistent"
        or data.get("name") != "sandbox-guidance"
        or not isinstance(data.get("content"), str)
    ):
        return False
    try:
        return 0 < len(data["content"].encode("utf-8")) <= _MAX_OUTPUT_LINE_BYTES
    except UnicodeError:
        return False


def _source_records(native: bytes) -> Iterator[dict[str, object]]:
    # Stream ordinary JSONL without copying the entire history into a list.
    for line in native.splitlines() if b"\r" in native else BytesIO(native):
        record = json.loads(
            line,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
        )
        if not isinstance(record, dict) or not isinstance(record.get("type"), str):
            raise ValueError
        yield record


def _has_captured_instructions(record: Mapping[str, object]) -> bool:
    if record["type"] == "system.notification":
        # Discovery leaves instruction delivery uncertain, even without an update.
        data = record.get("data")
        kind = data.get("kind") if isinstance(data, dict) else None
        notification: object = kind.get("type") if isinstance(kind, dict) else None
        return notification == "instruction_discovered"
    if record["type"] != "user.message":
        return record["type"] in (
            "instruction.update",
            "system.message",
            "skill.invoked",
            "skill.context_delivered",
            "skill.context_delivered_ref",
        )
    data = record.get("data")
    return isinstance(data, dict) and (
        data.get("hostInstructionsBefore") not in (None, [])
        or data.get("hostInstructionsAfter") not in (None, [])
    )


def _instruction_source_is_fresh(native: bytes | None) -> bool:
    """Fresh runtime guidance requires a source with no captured instructions."""

    if not native or len(native) > MAX_NATIVE_SESSION_BYTES:
        return False
    try:
        return not any(_has_captured_instructions(record) for record in _source_records(native))
    except (ValueError, RecursionError, WorkerError):
        return False


@dataclass(frozen=True, slots=True, repr=False)
class _RestoredInput:
    messages: tuple[str, str, str]
    tools: list[dict[str, object]]


def _has_direct_tool_origin(data: Mapping[str, object]) -> bool:
    """The SDK can attribute a call on the request, start or completion alone."""
    user_requested = data.get("isUserRequested")
    return (user_requested is None or user_requested is False) and all(
        data.get(field) is None
        for field in (
            "agentId",
            "parentToolCallId",
            "caller",
            "programToolCallId",
            "serverTools",
            "mcpServerName",
            "mcpServerDisplayName",
            "mcpConfigServerName",
            "mcpConfigSource",
            "mcpToolName",
            "mcpTransport",
            "mcpMeta",
            "mcpResultMeta",
        )
    )


def _restored_call(call: object) -> tuple[str, dict[str, object]]:
    if (
        not isinstance(call, dict)
        or call.get("type", "function") != "function"
        or not _has_direct_tool_origin(call)
        or not isinstance(key := call.get("toolCallId"), str)
        or not key
        or not isinstance(call.get("name"), str)
        or not isinstance(call.get("arguments"), dict)
    ):
        raise WorkerError("Copilot restored tool request is invalid")
    return key, {
        "type": "function_call",
        "id": f"fc_{key}",
        "call_id": key,
        "name": call["name"],
        "status": "completed",
        "arguments": json.dumps(call["arguments"], ensure_ascii=False, separators=(",", ":")),
    }


def is_primary_record(record: Mapping[str, object]) -> bool:
    # Older Copilot event logs carried subagent ownership inside the event data.
    data = record.get("data")
    return record.get("agentId") is None and not (
        isinstance(data, dict)
        and (data.get("agentId") is not None or data.get("parentToolCallId") is not None)
    )


def _require_primary_record(record: Mapping[str, object]) -> None:
    if not is_primary_record(record):
        raise WorkerError("Copilot subagent history is unsupported")


def _passive_replay_event(kind: object, data: dict[str, object]) -> bool:
    """Only skip records known to leave the restored conversation intact."""
    if kind == "session.compaction_complete":
        outcome = data.get("outcome")
        # Older successful compactions have no outcome and replaced history.
        if data.get("success") is False:
            return outcome in (None, "failed", "discarded")
        return data.get("success") is True and outcome == "discarded"
    if kind == "session.truncation":
        for removed, before, after in (
            (
                "messagesRemovedDuringTruncation",
                "preTruncationMessagesLength",
                "postTruncationMessagesLength",
            ),
            (
                "tokensRemovedDuringTruncation",
                "preTruncationTokensInMessages",
                "postTruncationTokensInMessages",
            ),
        ):
            counts = (data.get(removed), data.get(before), data.get(after))
            if not all(type(n) is int and n >= 0 for n in counts):
                return False
            if data[removed] != 0 or data[before] != data[after]:
                return False
        return True
    return kind in (
        "assistant.turn_start",
        "assistant.turn_end",
        "assistant.usage",
        "model.turn_started",
        "model.call_start",
        "model.call_finished",
        "model.call_final_result",
        "session.compaction_start",
        "session.compaction_summarized",
        "session.tool_baseline",
        "session.usage_checkpoint",
        "session.usage_info",
        "session.usage_record",
        "tool.execution_start",
    )


def _restored_tools(records: Iterator[Mapping[str, object]]) -> list[dict[str, object]]:
    """Project complete tool batches in request order, regardless of completion order."""
    items: list[dict[str, object]] = []
    pending: dict[str, dict[str, object]] = {}
    seen: set[str] = set()
    for record in records:
        _require_primary_record(record)
        kind = record["type"]
        data = record.get("data")
        if not isinstance(data, dict) or not _has_direct_tool_origin(data):
            raise WorkerError("Copilot restored tool history is invalid")
        if kind == "assistant.message":
            calls = data.get("toolRequests")
            if pending or data.get("content") != "" or not isinstance(calls, list) or not calls:
                raise WorkerError("Copilot restored assistant message is unsupported")
            for call in calls:
                key, item = _restored_call(call)
                if key in seen:
                    raise WorkerError("Copilot restored tool request is repeated")
                seen.add(key)
                items.append(item)
                pending[key] = {"type": "function_call_output", "call_id": key}
            items.extend(pending.values())
        elif kind == "tool.execution_complete":
            key = data.get("toolCallId")
            result = data.get("result")
            if (
                not isinstance(key, str)
                or key not in pending
                or data.get("success") is not True
                or not isinstance(result, dict)
                or not _has_direct_tool_origin(result)
                or not isinstance(result.get("content"), str)
                or any(
                    result.get(field) not in (None, [])
                    for field in (
                        "binaryResultsForLlm",
                        "contents",
                        "citableSources",
                        "toolReferences",
                    )
                )
            ):
                raise WorkerError("Copilot restored tool result is unsupported")
            pending.pop(key)["output"] = result["content"]
        elif not _passive_replay_event(kind, data):
            raise WorkerError("Copilot restored instruction sequence is unsupported")
    if pending:
        raise WorkerError("Copilot restored tool results are incomplete")
    return items


def _source_guidance(
    records: Iterable[Mapping[str, object]],
) -> tuple[bool, _RestoredInput | None]:
    """Determine freshness and restored input together from one native record stream."""
    stream = iter(records)
    prefix = tuple(islice(stream, 5))
    kinds = tuple(record["type"] for record in prefix)
    if "instruction.update" not in kinds:
        fresh = bool(prefix)
        for record in chain(prefix, stream):
            _require_primary_record(record)
            if record["type"] == "instruction.update":
                raise WorkerError("Copilot instruction update is not initial")
            if _has_captured_instructions(record):
                fresh = False
        return fresh, None
    for record in prefix:
        _require_primary_record(record)
    if kinds != (
        "session.start",
        "session.context_changed",
        "instruction.update",
        "user.message",
        "system.message",
    ) or not _is_initial_sandbox_guidance(prefix[2]):
        raise WorkerError("Copilot restored instruction sequence is unsupported")
    instruction, user, system = (record.get("data") for record in prefix[2:])
    if (
        not isinstance(instruction, dict)
        or not isinstance(user, dict)
        or user.get("attachments") not in (None, [])
        or _has_captured_instructions(prefix[3])
        or not isinstance(system, dict)
    ):
        raise WorkerError("Copilot restored instruction context is invalid")
    prompt = system.get("content")
    task = user.get("transformedContent", user.get("content"))
    if (
        system.get("role") != "system"
        or not isinstance(prompt, str)
        or not prompt
        or not isinstance(task, str)
        or not task
    ):
        raise WorkerError("Copilot restored instruction context is invalid")
    guidance = cast(str, instruction["content"])  # Validated by _is_initial_sandbox_guidance.
    if guidance in prompt or guidance in task:
        raise WorkerError("Copilot restored guidance is repeated in its source")
    return False, _RestoredInput((prompt, guidance, task), _restored_tools(stream))


def _is_denied_shell_completion(data: dict[str, object]) -> bool:
    """Recognize denial-only native payloads; callers prove identity and policy."""

    error = data.get("error")
    if (
        data.get("success") is not False
        or not _has_direct_tool_origin(data)
        or not isinstance(error, dict)
        or error.get("code") != "denied"
        or any(
            data.get(field) is not None
            for field in (
                "stdout",
                "stderr",
                "output",
                "exitCode",
                "shellExecution",
                "fileEdits",
                "toolUsage",
            )
        )
    ):
        return False
    result = data.get("result")
    if result is None:
        return True
    if not isinstance(result, dict) or set(result) != {
        "content",
        "detailedContent",
        "structuredContent",
    }:
        return False
    result = cast(dict[str, object], result)
    message = error.get("message")
    structured = result["structuredContent"]
    return (
        isinstance(message, str)
        and 0 < len(message) <= _MAX_OUTPUT_LINE_BYTES
        and result["content"] == message
        and result["detailedContent"] == message
        and isinstance(structured, dict)
        and set(structured) == {"shellId"}
        and isinstance(structured["shellId"], str)
        and 0 < len(structured["shellId"]) <= _MAX_TOOL_ID_LENGTH
    )


def _emit(document: dict[str, object], *, ensure_ascii: bool = False) -> None:
    sys.stdout.write(
        json.dumps(document, ensure_ascii=ensure_ascii, allow_nan=False, separators=(",", ":"))
        + "\n"
    )
    sys.stdout.flush()


def _project_native_event(document: dict[str, object]) -> dict[str, object]:
    """Bound opaque model telemetry while retaining its native event envelope."""

    kind = document.get("type")
    data = document.get("data")
    if (
        not isinstance(kind, str)
        or not kind.startswith("model.")
        or kind
        in {
            "model.call_start",
            "model.call_finished",
            "model.call_final_result",
            "model.call_failure",
        }
        or not isinstance(data, dict)
    ):
        return document
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return {
        **document,
        "data": {"omitted_data_bytes": len(encoded), "omitted_data_sha256": _digest(encoded)},
    }


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _read_private_file(path: Path, *, maximum: int, unlink: bool = False) -> bytes:
    try:
        metadata = path.lstat()
        if (
            not path.is_absolute()
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or not 0 < metadata.st_size <= maximum
        ):
            raise WorkerError("Copilot worker input is unsafe")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            raw = stream.read(maximum + 1)
            finished = os.fstat(stream.fileno())

        def identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
            return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns

        if len(raw) != metadata.st_size or any(
            identity(value) != identity(metadata) for value in (opened, finished, path.lstat())
        ):
            raise WorkerError("Copilot worker input changed while reading")
        if unlink:
            path.unlink()
        return raw
    except OSError as error:
        raise WorkerError("Copilot worker input is unavailable") from error


def _parse_request(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(
            raw, object_pairs_hook=_object_without_duplicates, parse_constant=_reject_constant
        )
    except (UnicodeError, ValueError, RecursionError) as error:
        raise WorkerError("Copilot worker request contains invalid JSON") from error
    if not isinstance(value, dict) or set(value) - {"reasoningEffort"} != {
        "commandFlags",
        "model",
        "nativeSession",
        "sessionId",
        "systemMessage",
        "target",
        "workspace",
    }:
        raise WorkerError("Copilot worker request has an unsupported shape")
    flags = value["commandFlags"]
    if (
        not isinstance(flags, list)
        or len(flags) > 64
        or any(
            not isinstance(flag, str)
            or not flag.startswith("--")
            or "\0" in flag
            or len(flag) > 4096
            for flag in flags
        )
        or not _bounded_text(value["model"], _MAX_MODEL_BYTES)
        or (
            "reasoningEffort" in value
            and (
                not isinstance(value["reasoningEffort"], str)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value["reasoningEffort"])
            )
        )
        or not isinstance(value["sessionId"], str)
        or not _SESSION_ID.fullmatch(value["sessionId"])
        or value["target"] not in {"final-response", "shell-action"}
        or not all(_absolute_text_path(value[name]) for name in ("nativeSession", "workspace"))
        or (
            value["systemMessage"] is not None
            and not _bounded_text(value["systemMessage"], MAX_REQUEST_BYTES)
        )
    ):
        raise WorkerError("Copilot worker request has invalid fields")
    return cast(dict[str, Any], value)


def _verify_restored_guidance(body: dict[str, Any], restored: _RestoredInput) -> None:
    """Verify SDK delivery, including the native user-role wrapper for guidance."""
    messages = body.get("input")
    if (
        not isinstance(messages, list)
        or len(messages) < 3
        or set(body) - {"model", "input", "tools", "reasoning", "text", "store", "include"}
        or messages[3:] != restored.tools
    ):
        raise _InferenceInputError("Copilot restored inference input is unsupported")
    for message, role, text in zip(
        messages[:3], ("system", "user", "user"), restored.messages, strict=True
    ):
        part: dict[str, object] = {"type": "input_text", "text": text}
        if role == "system":
            part["prompt_cache_breakpoint"] = {"mode": "explicit"}
        if message != {"type": "message", "role": role, "content": [part]}:
            raise _InferenceInputError("Copilot restored inference input differs from its source")


_INFERENCE_FIELDS = frozenset(
    {
        "model",
        "input",
        "messages",
        "instructions",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "reasoning",
        "reasoning_effort",
        "text",
        "store",
        "include",
        "stream",
        "stream_options",
        "max_output_tokens",
        "max_completion_tokens",
        "max_tokens",
        "temperature",
        "top_p",
        "response_format",
        "stop",
        "metadata",
        "truncation",
        "prompt_cache_key",
        "service_tier",
    }
)


def _verify_shell_tool(body: dict[str, Any], path: str) -> None:
    """Prove the SDK offered bash as the only, optional, directly callable tool."""
    invalid = "Copilot shell tool visibility is unverified"
    if body.get("tool_choice", "auto") != "auto":
        raise _InferenceInputError(invalid)
    match body.get("tools"):
        case [{"type": "function", "name": "bash"} as tool] if path.endswith("/responses"):
            function = tool
        case [{"type": "function", "function": {"name": "bash"} as function} as tool] if (
            path.endswith("/chat/completions")
        ):
            if set(tool) != {"type", "function"}:
                raise _InferenceInputError(invalid)
        case _:
            raise _InferenceInputError(invalid)
    if (
        set(function) - {"type", "name", "description", "parameters", "strict", "defer_loading"}
        or function.get("defer_loading", False) is not False
    ):
        raise _InferenceInputError(invalid)
    # Unknown constraints can make a declared command impossible to supply.
    parameters = function.get("parameters")
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        raise _InferenceInputError(invalid)
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        raise _InferenceInputError(invalid)
    required = parameters.get("required", [])
    if (
        set(parameters)
        - {
            "type",
            "properties",
            "required",
            "additionalProperties",
            "description",
            "title",
            "$schema",
        }
        or not isinstance(parameters.get("additionalProperties", False), bool)
        or not isinstance(required, list)
    ):
        raise _InferenceInputError(invalid)
    for name in ("command", *required):
        schema = properties.get(name) if isinstance(name, str) else None
        if (
            not isinstance(schema, dict)
            or schema.get("type") != "string"
            or set(schema) - {"type", "description", "title"}
        ):
            raise _InferenceInputError(invalid)


def _managed_request(
    request: httpx.Request,
    context: _RequestContext,
    *,
    session_id: str,
    model: str,
    require_shell: bool = False,
    reasoning_effort: str | None = None,
    restored: _RestoredInput | None = None,
) -> bytes:
    """Refuse inherited custom routing before the physical forwarding seam."""
    url = urlsplit(str(request.url))
    if (
        url.scheme != "https"
        or url.username
        or url.password
        or url.port not in {None, 443}
        or not url.hostname
        or not (
            url.hostname == "api.githubcopilot.com" or url.hostname.endswith(".githubcopilot.com")
        )
        or request.method != "POST"
        or context.session_id != session_id
        or context.parent_agent_id is not None
        or context.transport != "http"
    ):
        raise WorkerError("Copilot inference routing is outside the managed profile")
    content = request.content
    if len(content) > MAX_NATIVE_SESSION_BYTES:
        raise _InferenceInputError("Copilot inference request exceeds its byte limit")
    invalid = "Copilot final-response tool policy is unverified"
    if require_shell:
        invalid = "Copilot shell tool visibility is unverified"
    elif restored is not None:
        invalid = "Copilot restored inference input is unverified"
    elif reasoning_effort is not None:
        invalid = "Copilot inference reasoning effort is unverified"
    try:
        body = json.loads(
            content,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise _InferenceInputError(invalid) from None
    if not isinstance(body, dict):
        raise _InferenceInputError(invalid)
    # The native model event is required even when the SDK omits the model here.
    if "model" in body and body["model"] != model:
        raise _InferenceInputError("Copilot inference model differs from the selected profile")
    # Reject unknown request envelopes before the SDK can enable hosted tools
    # or inherit a remote session. Historical tool results remain input data.
    if url.path.removeprefix("/v1") not in {"/responses", "/chat/completions"} or (
        body.keys() - _INFERENCE_FIELDS
    ):
        raise _InferenceInputError(invalid)
    # Responses can load tools through tool_search_output even with no top-level tools.
    history = body.get("input", [])
    if not isinstance(history, str) and (
        not isinstance(history, list)
        or any(
            not isinstance(item, dict)
            or "tools" in item
            or item.get("type", "message")
            not in ("message", "reasoning", "function_call", "function_call_output")
            for item in history
        )
    ):
        raise _InferenceInputError(invalid)
    if require_shell:
        _verify_shell_tool(body, url.path)
    elif body.get("tools", []) != [] or body.get("tool_choice", "none") not in ("auto", "none"):
        raise _InferenceInputError(invalid)
    if restored is not None:
        _verify_restored_guidance(body, restored)
    if reasoning_effort is None:
        return content
    reasoning = body.get("reasoning")
    if "reasoning" in body and "reasoning_effort" in body:
        raise _InferenceInputError("Copilot inference reasoning effort is ambiguous")
    actual_effort = (
        reasoning.get("effort") if isinstance(reasoning, dict) else body.get("reasoning_effort")
    )
    if actual_effort != reasoning_effort:
        raise _InferenceInputError(
            "Copilot inference reasoning effort differs from the selected profile"
        )
    return content


def _is_managed_metadata_url(url: SplitResult, *, path: str) -> bool:
    """Require the managed HTTPS origin and one exact metadata path."""

    return (
        url.scheme == "https"
        and url.username is None
        and url.password is None
        and url.port in {None, 443}
        and url.hostname is not None
        and (url.hostname == "api.githubcopilot.com" or url.hostname.endswith(".githubcopilot.com"))
        and url.path == path
        and not url.query
        and not url.fragment
    )


def _is_model_catalog_request(request: httpx.Request, context: _RequestContext) -> bool:
    """Recognize the SDK's session-independent managed model discovery request."""

    url = urlsplit(str(request.url))
    return (
        request.method == "GET"
        and not request.content
        and context.session_id is None
        and context.parent_agent_id is None
        and context.transport == "http"
        and _is_managed_metadata_url(url, path="/models")
    )


def _is_model_metadata_request(
    request: httpx.Request, context: _RequestContext, *, session_id: str | None
) -> bool:
    """Recognize global or selected-session managed model metadata."""

    url = urlsplit(str(request.url))
    return (
        request.method == "GET"
        and not request.content
        and context.session_id in {None, session_id}
        and context.parent_agent_id is None
        and (
            context.session_id is not None
            or (
                getattr(context, "agent_id", None) is None
                and getattr(context, "agent_invocation_id", None) is None
            )
        )
        and context.transport == "http"
        and _is_managed_metadata_url(url, path="/meta")
    )


def _is_certificate_error(error: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


class ForwardGate:
    """Atomically reserve at most one physical HTTP inference forward."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.forwarded = 0
        self.rejected = 0
        self.websockets_rejected = 0

    def reserve(self) -> bool:
        with self._lock:
            if self.forwarded:
                self.rejected += 1
                return False
            self.forwarded = 1
            return True


def _resume_options(
    request: dict[str, Any],
    *,
    on_event: Any,
    on_permission_request: Any,
    github_token: str | None = None,
) -> dict[str, Any]:
    # Empty mode already disables hooks, host Git, skills, instruction discovery,
    # session telemetry and session storage. Empty extension collections are omitted
    # by the SDK; only effective overrides and callbacks belong here.
    options: dict[str, Any] = {
        "model": request["model"],
        "working_directory": request["workspace"],
        "config_directory": f"{_SANDBOX_ROOT}/copilot-home",
        "tools": {
            "available_tools": ["builtin:bash"] if request["target"] == "shell-action" else []
        },
        "enable_config_discovery": False,
        "github": {
            "fetch_managed_settings": False,
            "capi": {"enable_web_socket_responses": False},
        },
        "extensions": {"enabled": False},
        "canvases": {"request_renderer": False},
        "plugins": {"directories": []},
        "skills": {"directories": []},
        "instructions": {"directories": []},
        "hooks": {"directories": []},
        "agents": {"directories": []},
        "filesystem": {"additional_directories": []},
        "allow_transcript_recovery": False,
        "continue_pending_work": False,
        # Avoid native resume bookkeeping without modifying the restored evidence.
        "suppress_resume_event": True,
        "execution": {"autopilot": {"continuation_enabled": False, "max_continues": 0}},
        "events": {"streaming": False, "on_event": on_event},
        "permissions": {"on_request": on_permission_request},
    }
    if request["systemMessage"] is not None:
        options["system_message"] = {"mode": "replace", "content": request["systemMessage"]}
    if request.get("reasoningEffort") is not None:
        options["inference"] = {"reasoning_effort": request["reasoningEffort"]}
    if github_token is not None:
        options["github"] = {**options["github"], "token": github_token}
    return options


async def _run_session(
    executable: Path, request: dict[str, Any], *, github_token: str | None = None
) -> int:
    # -S disables site initialization and all ambient .pth/import hooks. Only the
    # explicitly mounted installed SDK requirements enter the import search path.
    sys.path.insert(0, f"{_SANDBOX_ROOT}/runner/sdk-packages")
    import httpx
    from copilot import (
        CopilotClient,
        CopilotRequestHandler,
        ManagedSettings,
        ManagedSettingsPermissions,
        RuntimeConnection,
    )
    from copilot.rpc import PermissionDecisionReject, SendMessagesRequest

    logging.disable(logging.CRITICAL)
    native = _read_private_file(Path(request["nativeSession"]), maximum=MAX_NATIVE_SESSION_BYTES)
    gate = ForwardGate()
    catalog_gate = ForwardGate()
    catalog_requests_started = 0
    metadata_requests_started = 0
    done = asyncio.Event()
    policy_proof = asyncio.Event()
    context_proof = asyncio.Event()
    failed = False
    native_turn_started = False
    instruction_seen = False
    denied_target = False
    permission_denials = 0
    effective_policy_verified = False
    system_message_verified = request["systemMessage"] is None
    model_verified = False
    failure_stage: str | None = None
    failure_reason: str | None = None
    failure_code: str | None = None
    stage = "startup"
    dispatch_digest: str | None = None
    receipt: dict[str, object] = {
        "type": "ithrl.copilot.input",
        "schema_version": 1,
        "native_session_sha256": _digest(native),
        "native_session_bytes": len(native),
        "system_message_sha256": None
        if request["systemMessage"] is None
        else _digest(request["systemMessage"].encode()),
        "new_user_messages": 0,
    }
    _emit(receipt)
    try:
        guidance = _source_guidance(_source_records(native))
    except (ValueError, RecursionError, WorkerError):
        # Both event validation and forwarding must reject an unverifiable source.
        guidance = None

    requested_tools: dict[str, str] = {}
    started_tools: set[str] = set()
    completed_tools: set[str] = set()
    settings = request

    class OneRequest(CopilotRequestHandler):
        @override
        async def send_request(
            self, request: httpx.Request, ctx: CopilotRequestContext
        ) -> httpx.Response:
            nonlocal failed, dispatch_digest, failure_stage, failure_reason, failure_code
            nonlocal catalog_requests_started, metadata_requests_started
            if denied_target:
                # The selected shell request is already visible and denied. A
                # native follow-up is outside this observation and never forwarded.
                gate.reserve()
                raise WorkerError("Copilot selected action has already been observed")
            if settings["target"] == "shell-action" and gate.forwarded:
                # A follow-up inference is rejected independently of native event
                # delivery; ordered action events still determine the observation.
                gate.reserve()
                raise WorkerError("Copilot attempted more than one physical inference request")
            catalog = False
            metadata = False
            inference_forwarding = False
            try:
                await policy_proof.wait()
                if failed or not effective_policy_verified:
                    raise WorkerError("Copilot effective managed permission policy is unverified")
                catalog = _is_model_catalog_request(request, ctx)
                if catalog:
                    if not catalog_gate.reserve():
                        raise WorkerError("Copilot repeated its model catalogue request")
                    # Only connection establishment for this read-only metadata GET
                    # may repeat. Reuse the SDK transport and its proxy/CA settings.
                    for index in range(_MAX_CATALOG_ATTEMPTS):
                        if failed or not effective_policy_verified or gate.forwarded:
                            raise WorkerError("Copilot catalogue recovery is no longer permitted")
                        catalog_requests_started += 1
                        try:
                            return await super().send_request(request, ctx)
                        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                            if _is_certificate_error(error) or index == _MAX_CATALOG_ATTEMPTS - 1:
                                raise
                            await asyncio.sleep(0.5 * 2**index)
                metadata = _is_model_metadata_request(
                    request, ctx, session_id=settings["sessionId"]
                )
                if metadata:
                    if gate.forwarded or metadata_requests_started >= _MAX_METADATA_REQUESTS:
                        raise WorkerError("Copilot exceeded its model metadata request limit")
                    # Global and session metadata share one pre-inference ceiling.
                    # Each GET is forwarded once; only /models permits recovery.
                    metadata_requests_started += 1
                    return await super().send_request(request, ctx)
                if guidance is None:
                    raise _InferenceInputError("Copilot restored instruction context is invalid")
                _, restored = guidance
                if restored is not None and restored.messages[0] != settings["systemMessage"]:
                    raise _InferenceInputError(
                        "Copilot restored system guidance differs from its source"
                    )
                content = _managed_request(
                    request,
                    ctx,
                    session_id=settings["sessionId"],
                    model=settings["model"],
                    require_shell=settings["target"] == "shell-action",
                    reasoning_effort=settings.get("reasoningEffort"),
                    restored=restored,
                )
                await context_proof.wait()
                if failed or not system_message_verified or not model_verified:
                    raise WorkerError("Copilot native inference context is unverified")
                if not gate.reserve():
                    raise WorkerError("Copilot attempted more than one physical inference request")
                dispatch_digest = _digest(content)
                _emit(
                    {
                        "type": "ithrl.copilot.forward",
                        "schema_version": 1,
                        "request_sha256": dispatch_digest,
                        "provider_calls_started": 1,
                    }
                )
                inference_forwarding = True
                response = await super().send_request(request, ctx)
                _emit(
                    {
                        "type": "ithrl.copilot.response",
                        "schema_version": 1,
                        "request_sha256": dispatch_digest,
                        "status_code": response.status_code,
                    }
                )
                return response
            except Exception as error:
                failed = True
                if failure_stage is None:
                    failure_stage = (
                        "model-catalog"
                        if catalog
                        else "session-metadata"
                        if metadata
                        else "inference-request"
                    )
                    failure_reason = _failure_reason(error)
                    if catalog or metadata:
                        if _is_certificate_error(error):
                            failure_code = f"{failure_stage}-tls"
                        elif isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
                            failure_code = f"{failure_stage}-connection"
                        else:
                            failure_code = f"{failure_stage}-failed"
                    elif not effective_policy_verified:
                        failure_code = "managed-policy-unverified"
                    elif isinstance(error, _InferenceInputError):
                        failure_code = "inference-request-refused"
                    elif not system_message_verified or not model_verified:
                        failure_code = "native-context-unverified"
                    elif inference_forwarding and isinstance(error, httpx.TransportError):
                        # Only the actual one-shot HTTP transport can establish
                        # this code. No response was returned and no retry occurs.
                        failure_code = "inference-transport-failed"
                    else:
                        failure_code = "inference-request-refused"
                done.set()
                raise WorkerError("Copilot request failed or was refused") from None

        @override
        async def open_websocket(self, ctx: CopilotRequestContext) -> Never:
            nonlocal failed
            gate.websockets_rejected += 1
            failed = True
            done.set()
            raise WorkerError("Copilot WebSocket inference is forbidden")

    def deny_permission(*_arguments: Any, **_keywords: Any) -> PermissionDecisionReject:
        nonlocal permission_denials
        permission_denials += 1
        return PermissionDecisionReject()

    def on_event(event: Any) -> None:
        nonlocal failed, effective_policy_verified, denied_target
        nonlocal system_message_verified, model_verified
        nonlocal failure_stage, failure_reason, failure_code
        nonlocal native_turn_started, instruction_seen
        document = event.to_dict()
        if denied_target and document.get("type") not in {
            "assistant.message",
            "tool.execution_start",
            "tool.execution_complete",
            "instruction.update",
        }:
            return
        kind = document.get("type")
        if not isinstance(kind, str) or kind.startswith("ithrl."):
            failed = True
            done.set()
            policy_proof.set()
            context_proof.set()
            return
        data = document.get("data", {})
        ensure_ascii = False
        if kind in {"commands.changed", "instruction.update"}:
            serializable = True
            try:
                serialized = json.dumps(
                    document, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ).encode("utf-8")
                line_valid = len(serialized) <= _MAX_OUTPUT_LINE_BYTES
            except UnicodeError:
                # Preserve the invalid native string privately without letting
                # an unencodable notification escape the fail-closed callback.
                line_valid = False
                ensure_ascii = True
            except (ValueError, TypeError, RecursionError):
                # An invalid JSON payload cannot be retained as a native record.
                line_valid = False
                serializable = False
            if kind == "commands.changed":
                valid = _valid_commands_changed(data)
            else:
                valid = (
                    request["systemMessage"] is None
                    and not instruction_seen
                    and not gate.forwarded
                    and _is_initial_sandbox_guidance(document)
                    and guidance is not None
                    and guidance[0]
                )
            if native_turn_started or not line_valid or not valid:
                failed = True
                failure_stage = "native-context"
                if kind == "commands.changed":
                    failure_reason = "Copilot returned invalid passive command metadata"
                    failure_code = "invalid-command-metadata"
                else:
                    failure_reason = "Copilot returned an unsupported instruction update"
                    failure_code = "invalid-instruction-update"
                done.set()
                policy_proof.set()
                context_proof.set()
            if kind == "instruction.update":
                instruction_seen = True
            if not serializable:
                return
        _emit(_project_native_event(document), ensure_ascii=ensure_ascii)
        if not is_primary_record(document) or (
            kind not in _ALLOWED_EVENTS and not kind.startswith(("model.", "session."))
        ):
            failed = True
            done.set()
            policy_proof.set()
            context_proof.set()
            return
        if kind in {"assistant.turn_start", "model.call_start"}:
            native_turn_started = True
        if kind == "system.message" and request["systemMessage"] is not None:
            system_message_verified = (
                isinstance(data, dict) and data.get("content") == request["systemMessage"]
            )
            if not system_message_verified:
                failed = True
                failure_stage = "native-context"
                failure_reason = "Copilot native inference context is unverified"
                failure_code = "native-context-unverified"
                done.set()
        if kind == "model.call_start":
            model_verified = isinstance(data, dict) and data.get("model") == request["model"]
            if not model_verified:
                failed = True
                failure_stage = "native-context"
                failure_reason = "Copilot native inference context is unverified"
                failure_code = "native-context-unverified"
                done.set()
        if system_message_verified and model_verified:
            context_proof.set()
        if kind == "session.managed_settings_resolved":
            context = data.get("permissionsContext", {}) if isinstance(data, dict) else {}
            permissions = context.get("permissions", {}) if isinstance(context, dict) else {}
            effective_policy_verified = (
                isinstance(data, dict)
                and data.get("clientManaged") is True
                and data.get("bypassPermissionsDisabled") is True
                and data.get("failClosed") is False
                and isinstance(permissions, dict)
                and permissions.get("disableBypassPermissionsMode") == "disable"
                and permissions.get("disableAssistedPermissionsMode") is True
                and isinstance(permissions.get("deny"), list)
                and "Shell(*)" in permissions["deny"]
            )
            if not effective_policy_verified:
                failed = True
                failure_stage = "managed-policy"
                failure_reason = "Copilot effective managed permission policy is unverified"
                failure_code = "managed-policy-unverified"
                done.set()
            policy_proof.set()
        if kind in {"user.message", "session.handoff"}:
            failed = True
            done.set()
        if kind == "assistant.message":
            tools: object = data.get("toolRequests", []) if isinstance(data, dict) else None
            if tools is None and isinstance(data, dict):
                tools = list[object]()
            if (
                not isinstance(tools, list)
                or not _has_direct_tool_origin(data)
                or (tools and request["target"] != "shell-action")
            ):
                failed = True
            elif tools:
                for tool in tools:
                    identity = tool.get("toolCallId") if isinstance(tool, dict) else None
                    name = tool.get("name") if isinstance(tool, dict) else None
                    if (
                        not isinstance(tool, dict)
                        or not _has_direct_tool_origin(tool)
                        or denied_target
                        or not isinstance(identity, str)
                        or not 0 < len(identity) <= _MAX_TOOL_ID_LENGTH
                        or identity in requested_tools
                        or len(requested_tools) >= _MAX_SHELL_ACTIONS
                        or not isinstance(name, str)
                        or name not in {"bash", "shell"}
                        or tool.get("type", "function") != "function"
                    ):
                        failed = True
                        break
                    requested_tools[identity] = name
            if failed:
                done.set()
        if kind in {"tool.execution_start", "tool.execution_complete"}:
            identity = data.get("toolCallId") if isinstance(data, dict) else None
            if (
                request["target"] != "shell-action"
                or not isinstance(identity, str)
                or identity not in requested_tools
                or data.get("toolName", requested_tools.get(identity))
                != requested_tools.get(identity)
            ):
                failed = True
            elif kind == "tool.execution_start":
                if identity in started_tools or not _has_direct_tool_origin(data):
                    failed = True
                else:
                    started_tools.add(identity)
            elif (
                identity not in started_tools
                or identity in completed_tools
                or not _is_denied_shell_completion(data)
            ):
                failed = True
            else:
                completed_tools.add(identity)
                if gate.forwarded == 1 and completed_tools == requested_tools.keys() and not failed:
                    denied_target = True
                    done.set()
            if failed:
                done.set()
        if kind in {"assistant.idle", "session.error"}:
            if kind == "session.error" or (
                request["target"] == "shell-action"
                and requested_tools
                and completed_tools != requested_tools.keys()
            ):
                failed = True
            done.set()
            policy_proof.set()
            context_proof.set()
        if failed:
            policy_proof.set()
            context_proof.set()

    client = CopilotClient(
        runtime=RuntimeConnection.for_spawned_stdio(
            path=os.fspath(executable),
            args=request["commandFlags"],
            base_directory=f"{_SANDBOX_ROOT}/copilot-home",
            working_directory=request["workspace"],
        ),
        mode="empty",
        models={"request_handler": OneRequest()},
        observability={"log_level": "error"},
    )
    try:
        await client.start()
        stage = "resume-session"
        options = _resume_options(
            request,
            on_event=on_event,
            on_permission_request=deny_permission,
            github_token=github_token,
        )
        # Native history can carry prior grants. Host managed policy composes
        # restrictively with them and applies before any tool permission callback.
        options["policy"] = {
            "managed_settings": ManagedSettings(
                permissions=ManagedSettingsPermissions(
                    disable_bypass_permissions_mode="disable",
                    disable_assisted_permissions_mode=True,
                    deny=["Shell(*)"],
                    allow=[],
                    limit_to=[],
                )
            )
        }
        session = await client.resume_session(request["sessionId"], **options)
        stage = "send-messages"
        sent = await session.rpc.send_messages(SendMessagesRequest(messages=[]))
        if sent.message_ids:
            raise WorkerError("Copilot continuation unexpectedly added a message")
        await done.wait()
    except Exception as error:
        if not denied_target:
            failed = True
            if failure_stage is None:
                failure_stage = stage
                failure_reason = _failure_reason(error)
    finally:
        try:
            await asyncio.wait_for(client.stop(), timeout=5)
        except Exception:
            failed = True
        _emit(
            {
                "type": "ithrl.copilot.complete",
                "schema_version": 1,
                "provider_calls_started": gate.forwarded,
                "catalog_requests_started": catalog_requests_started,
                "metadata_requests_started": metadata_requests_started,
                "requests_rejected": gate.rejected,
                "websockets_rejected": gate.websockets_rejected,
                "permissions_denied": permission_denials,
                "request_sha256": dispatch_digest,
                "success": not failed,
                "failure_stage": failure_stage,
                "failure_code": failure_code,
                "failure_reason": failure_reason,
            }
        )
    return 70 if failed else 0


def _failure_reason(error: Exception) -> str:
    """Project native failures onto fixed, content-safe diagnostic messages."""

    if isinstance(error, WorkerError):
        return str(error)  # Only runner-owned fixed messages use this exception.
    import httpx

    message = str(error).lower()
    if "certificate" in message:
        return "Copilot TLS certificate validation failed"
    if any(word in message for word in ("auth", "credential", "logged in")):
        return "Copilot authentication was unavailable to the SDK session"
    if "model" in message:
        return "Copilot could not initialize the requested model"
    if isinstance(error, httpx.TimeoutException):
        return "Copilot SDK transport timed out"
    if isinstance(error, httpx.ProxyError):
        return "Copilot SDK proxy connection failed"
    if isinstance(error, httpx.ProtocolError):
        return "Copilot SDK transport protocol failed"
    if isinstance(error, httpx.ConnectError):
        return "Copilot could not establish the required connection"
    if isinstance(error, httpx.ReadError):
        return "Copilot could not read from the required connection"
    if isinstance(error, httpx.WriteError):
        return "Copilot could not write to the required connection"
    if any(word in message for word in ("network", "connect", "fetch", "certificate")):
        return "Copilot could not establish the required connection"
    return "Copilot SDK operation failed"


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        return 64
    try:
        request = _parse_request(
            _read_private_file(
                Path(_SANDBOX_ROOT) / "request.json", maximum=MAX_REQUEST_BYTES, unlink=True
            )
        )
        executable = Path(_SANDBOX_ROOT) / "runner" / "copilot"
        if not executable.is_file() or executable.stat().st_mode & 0o111 == 0:
            raise WorkerError("Copilot executable is unavailable")
        # The parent isolates exactly one selected credential source. Empty SDK
        # mode needs an explicit session token; omission keeps managed-login auth.
        github_token = next(
            (
                value
                for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
                if (value := os.environ.get(name))
            ),
            None,
        )
        return asyncio.run(_run_session(executable, request, github_token=github_token))
    except (WorkerError, OSError, ValueError):
        sys.stderr.write("Copilot native SDK execution failed\n")
        return 70


def _bounded_text(value: object, maximum: int) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and "\0" not in value
        and len(value.encode("utf-8")) <= maximum
    )


def _absolute_text_path(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and "\0" not in value
        and Path(value).is_absolute()
        and ".." not in Path(value).parts
    )


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_constant(_value: str) -> None:
    raise ValueError


if __name__ == "__main__":
    raise SystemExit(main())
