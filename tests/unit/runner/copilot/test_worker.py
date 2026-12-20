from __future__ import annotations

import asyncio
import hashlib
import io
import json
import ssl
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ithrl.runner.copilot import worker
from ithrl.runner.copilot.protocol import CopilotProtocolError, parse_output
from ithrl.runner.copilot.protocol.contracts import (
    MAX_COMMAND_DESCRIPTION_LENGTH,
    MAX_OUTPUT_LINE_BYTES,
)
from ithrl.runner.copilot.protocol.parser import physical_forward_count


@pytest.mark.parametrize(
    "kind",
    ["model.message", "model.response", "model.model_call_success", "model.future_telemetry"],
)
def test_large_opaque_model_telemetry_is_projected_without_mutating_native_event(kind: str) -> None:
    data = {"content": "fixture-private-response-\u00e9" * 100_000}
    document: dict[str, object] = {
        "type": kind,
        "id": "event-1",
        "timestamp": "fixture-time",
        "data": data,
    }
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )
    projected = worker._project_native_event(document)
    assert projected == {
        **document,
        "data": {
            "omitted_data_bytes": len(encoded),
            "omitted_data_sha256": hashlib.sha256(encoded).hexdigest(),
        },
    }
    assert document["data"] is data
    assert len(json.dumps(projected).encode()) < 512
    assert "fixture-private-response" not in json.dumps(projected)


@pytest.mark.parametrize(
    "kind",
    [
        "model.call_start",
        "model.call_finished",
        "model.call_final_result",
        "model.call_failure",
        "assistant.message",
        "assistant.reasoning",
        "assistant.usage",
        "tool.execution_start",
        "tool.execution_complete",
        "session.usage_info",
    ],
)
def test_native_behavior_and_critical_model_events_are_not_projected(kind: str) -> None:
    document: dict[str, object] = {
        "type": kind,
        "data": {"content": "fixture-private-content", "usage": {}},
    }
    assert worker._project_native_event(document) is document


def test_opaque_model_telemetry_preserves_malformed_data_for_protocol_refusal() -> None:
    document: dict[str, object] = {"type": "model.future_telemetry", "data": "invalid"}
    assert worker._project_native_event(document) is document


@pytest.mark.parametrize(
    ("detail", "reason"),
    [
        ("certificate private-detail", "Copilot TLS certificate validation failed"),
        ("auth private-detail", "Copilot authentication was unavailable to the SDK session"),
        ("model private-detail", "Copilot could not initialize the requested model"),
        ("network private-detail", "Copilot could not establish the required connection"),
        ("private-detail", "Copilot SDK operation failed"),
    ],
)
def test_sdk_failures_have_fixed_content_safe_diagnostics(detail: str, reason: str) -> None:
    assert worker._failure_reason(RuntimeError(detail)) == reason


@pytest.mark.parametrize(
    ("error_type", "reason"),
    [
        (httpx.ConnectTimeout, "Copilot SDK transport timed out"),
        (httpx.ReadTimeout, "Copilot SDK transport timed out"),
        (httpx.WriteTimeout, "Copilot SDK transport timed out"),
        (httpx.PoolTimeout, "Copilot SDK transport timed out"),
        (httpx.ProxyError, "Copilot SDK proxy connection failed"),
        (httpx.LocalProtocolError, "Copilot SDK transport protocol failed"),
        (httpx.RemoteProtocolError, "Copilot SDK transport protocol failed"),
        (httpx.ConnectError, "Copilot could not establish the required connection"),
        (httpx.ReadError, "Copilot could not read from the required connection"),
        (httpx.WriteError, "Copilot could not write to the required connection"),
        (httpx.TransportError, "Copilot SDK operation failed"),
    ],
)
def test_sdk_transport_failures_have_fixed_content_safe_diagnostics(
    error_type: type[httpx.TransportError], reason: str
) -> None:
    secret = "fixture-private-token"
    request = httpx.Request(
        "POST",
        f"https://private.example.test/path?token={secret}",
        headers={"Authorization": f"Bearer {secret}"},
        content=secret,
    )
    error = error_type(f"{secret} {request.url}", request=request)
    diagnostic = worker._failure_reason(error)
    assert diagnostic == reason
    assert secret not in diagnostic
    assert "private.example.test" not in diagnostic


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            worker.WorkerError("Copilot native inference context is unverified"),
            "Copilot native inference context is unverified",
        ),
        (
            httpx.ConnectError("certificate fixture-private-token"),
            "Copilot TLS certificate validation failed",
        ),
        (
            httpx.ProxyError("credential fixture-private-token"),
            "Copilot authentication was unavailable to the SDK session",
        ),
        (
            httpx.ReadError("model fixture-private-token"),
            "Copilot could not initialize the requested model",
        ),
    ],
)
def test_sdk_failure_diagnostic_precedence_is_preserved(error: Exception, reason: str) -> None:
    assert worker._failure_reason(error) == reason


def _request(tmp_path: Path) -> dict[str, Any]:
    return {
        "commandFlags": ["--no-auto-update"],
        "model": "fixture-model",
        "nativeSession": str(tmp_path / "events.jsonl"),
        "sessionId": "session-1",
        "systemMessage": "Captured fixture guidance",
        "target": "final-response",
        "workspace": str(tmp_path),
    }


def test_physical_forward_gate_is_atomic_across_concurrent_callbacks() -> None:
    gate = worker.ForwardGate()

    def reserve(_index: int) -> bool:
        return gate.reserve()

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(reserve, range(64)))
    assert sum(results) == gate.forwarded == 1
    assert gate.rejected == 63


def test_request_parser_has_no_trigger_or_semantic_import(tmp_path: Path) -> None:
    value = _request(tmp_path)
    assert worker._parse_request(json.dumps(value).encode()) == value
    value["trigger"] = "invented continuation"
    with pytest.raises(worker.WorkerError, match="unsupported shape"):
        worker._parse_request(json.dumps(value).encode())


@pytest.mark.parametrize("effort", ["low", "future-effort"])
def test_explicit_reasoning_effort_reaches_sdk_resume_options(tmp_path: Path, effort: str) -> None:
    request = {**_request(tmp_path), "reasoningEffort": effort}
    parsed = worker._parse_request(json.dumps(request).encode())
    options = worker._resume_options(parsed, on_event=None, on_permission_request=None)
    assert options["inference"]["reasoning_effort"] == effort
    original = worker._resume_options(_request(tmp_path), on_event=None, on_permission_request=None)
    assert "inference" not in original


@pytest.mark.parametrize("effort", [None, "", "bad effort", "x" * 65])
def test_private_request_refuses_invalid_reasoning_effort(tmp_path: Path, effort: object) -> None:
    request = {**_request(tmp_path), "reasoningEffort": effort}
    with pytest.raises(worker.WorkerError, match="invalid fields"):
        worker._parse_request(json.dumps(request).encode())


@pytest.mark.parametrize(
    "body",
    [{"reasoning": {"effort": "low", "summary": "auto"}}, {"reasoning_effort": "low"}],
)
def test_physical_request_verifies_selected_reasoning_effort(body: dict[str, object]) -> None:
    request = httpx.Request("POST", "https://api.githubcopilot.com/responses", json=body)
    assert (
        worker._managed_request(
            request,
            _context(),
            session_id="session-1",
            model="fixture-model",
            reasoning_effort="low",
        )
        == request.content
    )


@pytest.mark.parametrize(
    "body",
    [
        b"opaque",
        b"{}",
        b'{"reasoning":{"effort":"high"}}',
        b'{"reasoning":{"effort":"low"},"reasoning_effort":"low"}',
        b'{"reasoning":{"effort":"low","effort":"high"}}',
    ],
)
def test_physical_request_refuses_unverified_reasoning_effort(body: bytes) -> None:
    request = httpx.Request("POST", "https://api.githubcopilot.com/responses", content=body)
    with pytest.raises(worker.WorkerError, match="reasoning effort"):
        worker._managed_request(
            request,
            _context(),
            session_id="session-1",
            model="fixture-model",
            reasoning_effort="low",
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sessionId", "../escape"),
        ("nativeSession", "relative"),
        ("model", ""),
        ("systemMessage", "bad\0guidance"),
    ],
)
def test_private_request_refuses_unsafe_fields(tmp_path: Path, field: str, value: str) -> None:
    request = _request(tmp_path)
    request[field] = value
    with pytest.raises(worker.WorkerError, match="invalid fields"):
        worker._parse_request(json.dumps(request).encode())


def test_duplicate_request_fields_and_constants_are_refused(tmp_path: Path) -> None:
    for raw in (b'{"model":"fixture","model":"other"}', b'{"model":NaN}'):
        with pytest.raises(worker.WorkerError, match="invalid JSON"):
            worker._parse_request(raw)


def test_worker_entrypoint_uses_owned_paths_and_refuses_caller_selected_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(tmp_path)
    owned_request = tmp_path / "request.json"
    owned_request.write_text(json.dumps(request))
    owned_request.chmod(0o600)
    executable = tmp_path / "runner" / "copilot"
    executable.parent.mkdir()
    executable.write_text("owned executable")
    executable.chmod(0o500)
    foreign = tmp_path / "foreign.json"
    foreign.write_text("private foreign input")
    foreign.chmod(0o600)
    calls: list[tuple[Path, dict[str, Any]]] = []

    async def observe(
        path: Path, settings: dict[str, Any], *, github_token: str | None = None
    ) -> int:
        calls.append((path, settings))
        return 0

    monkeypatch.setattr(worker, "_SANDBOX_ROOT", str(tmp_path))
    monkeypatch.setattr(worker, "_run_session", observe)
    assert worker.main([str(foreign), str(foreign)]) == 64
    assert foreign.read_text() == "private foreign input"
    assert owned_request.exists()
    assert not calls
    assert worker.main([]) == 0
    assert calls == [(executable, request)]
    assert not owned_request.exists()
    assert foreign.read_text() == "private foreign input"


@pytest.mark.parametrize(
    ("environment", "selected"),
    [
        ({"COPILOT_GITHUB_TOKEN": "first", "GH_TOKEN": "second", "GITHUB_TOKEN": "third"}, "first"),
        ({"COPILOT_GITHUB_TOKEN": "", "GH_TOKEN": "second", "GITHUB_TOKEN": "third"}, "second"),
        ({"GITHUB_TOKEN": "third"}, "third"),
        ({}, None),
    ],
)
def test_worker_selects_private_session_authentication_only_at_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment: dict[str, str],
    selected: str | None,
) -> None:
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    request = _request(tmp_path)
    private_request = tmp_path / "request.json"
    private_request.write_text(json.dumps(request))
    private_request.chmod(0o600)
    executable = tmp_path / "runner" / "copilot"
    executable.parent.mkdir()
    executable.write_text("owned executable")
    executable.chmod(0o500)
    observed: list[str | None] = []

    async def observe(
        path: Path, settings: dict[str, Any], *, github_token: str | None = None
    ) -> int:
        assert path == executable
        assert settings == request
        observed.append(github_token)
        return 0

    monkeypatch.setattr(worker, "_SANDBOX_ROOT", str(tmp_path))
    monkeypatch.setattr(worker, "_run_session", observe)
    assert worker.main([]) == 0
    assert observed == [selected]
    assert capsys.readouterr() == ("", "")


def test_private_file_is_bounded_and_unlinked_after_checked_read(tmp_path: Path) -> None:
    source = tmp_path / "request.json"
    source.write_bytes(b"private")
    source.chmod(0o600)
    assert worker._read_private_file(source, maximum=7, unlink=True) == b"private"
    assert not source.exists()
    source.write_bytes(b"too large")
    source.chmod(0o600)
    with pytest.raises(worker.WorkerError, match="unsafe"):
        worker._read_private_file(source, maximum=7)
    assert source.exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "public"])
def test_private_file_refuses_links_and_public_permissions(tmp_path: Path, kind: str) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"private")
    source.chmod(0o600)
    path = tmp_path / "request"
    if kind == "symlink":
        path.symlink_to(source)
    elif kind == "hardlink":
        path.hardlink_to(source)
    else:
        path.write_bytes(b"private")
        path.chmod(0o644)
    with pytest.raises(worker.WorkerError, match="unsafe"):
        worker._read_private_file(path, maximum=100)
    assert source.read_bytes() == b"private"


@pytest.mark.parametrize(
    ("target", "tools"), [("final-response", []), ("shell-action", ["builtin:bash"])]
)
def test_sdk_restore_options_clear_ambient_surfaces_and_preserve_system(
    tmp_path: Path, target: str, tools: list[str]
) -> None:
    request = _request(tmp_path)
    request["target"] = target
    options = worker._resume_options(request, on_event=None, on_permission_request=None)
    assert options["model"] == "fixture-model"
    assert options["tools"]["available_tools"] == tools
    assert options["system_message"] == {"mode": "replace", "content": request["systemMessage"]}
    assert options["continue_pending_work"] is options["allow_transcript_recovery"] is False
    assert options["suppress_resume_event"] is True
    assert options["execution"]["autopilot"] == {"continuation_enabled": False, "max_continues": 0}
    assert options["enable_config_discovery"] is False
    assert options["github"]["fetch_managed_settings"] is False
    assert options["extensions"]["enabled"] is False
    assert options["canvases"]["request_renderer"] is False
    assert options["github"]["capi"]["enable_web_socket_responses"] is False


def test_session_auth_options_use_only_explicit_token_and_keep_managed_login_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "ambient-fixture-token")
    request = _request(tmp_path)
    options = worker._resume_options(request, on_event=None, on_permission_request=None)
    assert "token" not in options["github"]
    assert "use_logged_in_user" not in options["github"]
    explicit = worker._resume_options(
        request, on_event=None, on_permission_request=None, github_token="selected-fixture-token"
    )
    assert explicit["github"]["token"] == "selected-fixture-token"
    assert "ambient-fixture-token" not in repr(explicit)
    assert "selected-fixture-token" not in json.dumps(request)
    request["githubToken"] = "selected-fixture-token"
    with pytest.raises(worker.WorkerError, match="unsupported shape"):
        worker._parse_request(json.dumps(request).encode())


@pytest.mark.parametrize("target", ["final-response", "shell-action"])
def test_installed_sdk_serializes_controlled_resume_options_without_starting_runtime(
    tmp_path: Path, target: str
) -> None:
    # Pytest imports this test directory as the top-level "copilot" package.
    # A fresh isolated interpreter exercises the installed SDK without that alias.
    result = subprocess.run(  # noqa: S603 - interpreter, script and fixture arguments are test-owned.
        [
            sys.executable,
            "-I",
            "-c",
            "import runpy, sys; from pathlib import Path; "
            "runpy.run_path(sys.argv[1])['_assert_installed_sdk_resume_options']"
            "(Path(sys.argv[2]), sys.argv[3])",
            str(Path(__file__).resolve()),
            str(tmp_path),
            target,
        ],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode()


def _assert_installed_sdk_resume_options(tmp_path: Path, target: str) -> None:
    import copilot
    from copilot import CopilotClient

    request = {**_request(tmp_path), "target": target, "reasoningEffort": "low"}
    calls: list[tuple[str, dict[str, Any]]] = []

    class Rpc:
        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((method, params))
            return {"sessionId": "session-1", "success": True}

    monkeypatch = pytest.MonkeyPatch()

    class Client:
        def __init__(self, **options: Any) -> None:
            self.client = CopilotClient(**options)
            monkeypatch.setattr(self.client, "_client", Rpc())

        async def start(self) -> None:
            pass  # The real SDK serializes into the in-memory RPC stub only.

        async def stop(self) -> None:
            pass

        async def resume_session(self, session_id: str, **options: Any) -> None:
            session = await self.client.resume_session(session_id, **options)
            # Exercise the actual production callback and SDK response serializer.
            # A dict return would fall back to user-not-available instead of reject.
            await session._execute_permission_and_respond(
                "permission-fixture", {}, options["permissions"]["on_request"]
            )
            raise worker.WorkerError("fixture stopped after permission serialization")

    monkeypatch.setattr(copilot, "CopilotClient", Client)
    native = Path(request["nativeSession"])
    native.write_bytes(b"sanitized native fixture")
    native.chmod(0o600)
    output = io.StringIO()
    with redirect_stdout(output):
        assert (
            asyncio.run(
                worker._run_session(
                    Path("/fixture/copilot"), request, github_token="selected-fixture-token"
                )
            )
            == 70
        )
    completion = json.loads(output.getvalue().splitlines()[-1])
    assert completion["permissions_denied"] == 1
    assert completion["provider_calls_started"] == 0
    assert [method for method, _params in calls] == [
        "session.resume",
        "session.options.update",
        "session.permissions.handlePendingPermissionRequest",
    ]
    assert calls[-1][1] == {
        "sessionId": "session-1",
        "requestId": "permission-fixture",
        "result": {"kind": "reject"},
    }
    payload = next(params for method, params in calls if method == "session.resume")
    assert payload["model"] == "fixture-model"
    assert payload["tools"]["availableTools"] == (
        ["builtin:bash"] if target == "shell-action" else []
    )
    assert payload["inference"]["reasoningEffort"] == "low"
    assert payload["github"]["token"] == "selected-fixture-token"
    assert payload["github"]["fetchManagedSettings"] is False
    assert payload["github"]["capi"]["enableWebSocketResponses"] is False
    assert payload["policy"]["managedSettings"]["permissions"] == {
        "disableBypassPermissionsMode": "disable",
        "disableAssistedPermissionsMode": True,
        "deny": ["Shell(*)"],
        "allow": [],
        "limitTo": [],
    }
    assert payload["hooks"]["enableRepositoryHooks"] is False
    assert payload["instructions"]["onDemandDiscovery"] is False
    assert payload["git"]["enableHostGitOperations"] is False
    assert payload["github"]["telemetryEnabled"] is False
    assert payload["state"]["enableCrossSessionStore"] is False
    assert payload["skills"]["enabled"] is False
    patch = calls[1][1]
    assert patch["plugins"] == {"installed": []}
    assert patch["skills"] == {"includedBuiltinSkills": []}
    assert patch["instructions"] == {"skipCustomInstructions": True}
    assert patch["git"] == {"coauthorEnabled": False}
    assert payload["systemMessage"] == {"mode": "replace", "content": request["systemMessage"]}
    assert payload["execution"]["autopilot"] == {"continuationEnabled": False, "maxContinues": 0}
    assert payload["suppressResumeEvent"] is True
    assert payload["continuePendingWork"] is payload["allowTranscriptRecovery"] is False


# Sanitized CLI 1.0.127 / SDK 2.0.9 shapes intercepted offline with an OpenAI-compatible
# fixture provider. Only the body is replayed against the managed route.
_BASH = {
    "name": "bash",
    "description": "Fixture shell",
    "parameters": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Command"},
            "description": {"type": "string", "description": "Summary"},
            "shellId": {"type": "string", "description": "Shell"},
            "mode": {"type": "string", "enum": ["sync", "async"], "description": "Mode"},
            "detach": {"type": "boolean", "description": "Detach"},
            "initial_wait": {"type": "number", "description": "Wait"},
        },
        "required": ["command", "description"],
    },
}
_SHELL_BODY = {"tools": [{"type": "function", **_BASH, "strict": False}]}


def _outgoing(
    *, url: str = "https://api.githubcopilot.com/responses", shell: bool = False
) -> httpx.Request:
    return httpx.Request("POST", url, json=_SHELL_BODY if shell else {"tools": []})


def _context(**changes: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{"session_id": "session-1", "parent_agent_id": None, "transport": "http", **changes}
    )


def _install_sdk(monkeypatch: pytest.MonkeyPatch, *, client: type[Any], handler: type[Any]) -> None:
    class Connection:
        @staticmethod
        def for_spawned_stdio(**options: object) -> dict[str, object]:
            return options

    monkeypatch.setitem(
        sys.modules,
        "copilot",
        SimpleNamespace(
            CopilotClient=client,
            CopilotRequestHandler=handler,
            RuntimeConnection=Connection,
            ManagedSettings=SimpleNamespace,
            ManagedSettingsPermissions=SimpleNamespace,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "copilot.rpc",
        SimpleNamespace(
            SendMessagesRequest=SimpleNamespace,
            PermissionDecisionReject=lambda: SimpleNamespace(
                kind="reject", to_dict=lambda: {"kind": "reject"}
            ),
        ),
    )


def _install_event_sdk(
    monkeypatch: pytest.MonkeyPatch, session: type[Any], recorded: dict[str, Any]
) -> None:
    class Client:
        def __init__(self, **options: Any) -> None:
            recorded["handler"] = options["models"]["request_handler"]

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            recorded["stopped"] = True

        async def resume_session(self, session_id: str, **options: Any) -> Any:
            recorded["on_event"] = options["events"]["on_event"]
            return session()

    class Handler:
        async def send_request(self, outgoing: httpx.Request, context: object) -> httpx.Response:
            recorded["forwards"] += 1
            return httpx.Response(200, request=outgoing, content=b"{}")

    _install_sdk(monkeypatch, client=Client, handler=Handler)


def _permission_event(verified: bool = True) -> dict[str, object]:
    return {
        "type": "session.managed_settings_resolved",
        "data": {
            "clientManaged": verified,
            "bypassPermissionsDisabled": True,
            "failClosed": False,
            "permissionsContext": {
                "permissions": {
                    "disableBypassPermissionsMode": "disable",
                    "disableAssistedPermissionsMode": True,
                    "deny": ["Shell(*)"],
                }
            },
        },
    }


def _validate(
    outgoing: httpx.Request,
    *,
    context: SimpleNamespace | None = None,
) -> bytes:
    return worker._managed_request(
        outgoing,
        _context() if context is None else context,
        session_id="session-1",
        model="fixture-model",
    )


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("responses", {"input": "fixture"}),
        ("v1/responses", {"tools": [], "tool_choice": "auto"}),
        ("chat/completions", {"tools": [], "tool_choice": "none"}),
    ],
)
def test_final_response_preserves_tool_free_requests(path: str, body: dict[str, Any]) -> None:
    outgoing = httpx.Request("POST", f"https://api.githubcopilot.com/{path}", json=body)
    assert _validate(outgoing) == outgoing.content


@pytest.mark.parametrize(
    "content",
    [
        b"opaque",
        b'{"tools":[{"type":"web_search"}],"tools":[]}',
        b'{"tools":[{"type":"mcp"}]}',
        b'{"tools":null}',
        b'{"tool_choice":"required"}',
        b'{"functions":[]}',
        b'{"function_call":"auto"}',
        b'{"web_search_options":{}}',
        b'{"previous_response_id":"other"}',
        b'{"input":{"type":"message"}}',
        b'{"input":[{"type":"future_tool_loader"}]}',
    ],
)
def test_final_response_requires_verifiable_tool_absence(content: bytes) -> None:
    outgoing = httpx.Request("POST", "https://api.githubcopilot.com/responses", content=content)
    with pytest.raises(worker._InferenceInputError):
        _validate(outgoing)


@pytest.mark.parametrize("shell", [False, True], ids=["final-response", "shell-action"])
@pytest.mark.parametrize("path", ["responses", "chat/completions"])
def test_cli_request_preserves_verified_inference_bytes(path: str, shell: bool) -> None:
    body: dict[str, Any] = {"model": "fixture-model"}
    if path == "responses":
        body.update(
            instructions="Fixture guidance",
            input=[
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Fixture task"}],
                }
            ],
            tools=[],
            reasoning={"effort": "medium", "summary": "auto"},
            text={"verbosity": "low"},
            prompt_cache_key="fixture",
            store=False,
            include=["reasoning.encrypted_content"],
        )
        if shell:
            body.update(_SHELL_BODY, parallel_tool_calls=True)
    else:
        body.update(
            messages=[
                {"role": "system", "content": "Fixture guidance"},
                {"role": "user", "content": "Fixture task"},
            ],
            reasoning_effort="medium",
            temperature=1,
        )
        if shell:
            body["tools"] = [{"type": "function", "function": _BASH}]
    request = httpx.Request("POST", f"https://api.githubcopilot.com/v1/{path}", json=body)
    assert (
        worker._managed_request(
            request,
            _context(),
            session_id="session-1",
            model="fixture-model",
            require_shell=shell,
            reasoning_effort="medium",
        )
        == request.content
    )


@pytest.mark.parametrize(
    "body",
    [
        b"opaque",
        b'{"tools":[],"tools":[]}',
        {},
        {"tools": []},
        {"tools": [*_SHELL_BODY["tools"], {"type": "web_search"}]},
        {"tools": [{"type": "function", **_BASH, "defer_loading": True}]},
        {"tools": [{"type": "function", **_BASH, "name": "shell"}]},
        {"tools": [{"type": "function", "name": "bash"}]},
        {"tools": [{"type": "function", "function": _BASH}]},
        {**_SHELL_BODY, "tool_choice": "none"},
        {**_SHELL_BODY, "functions": []},
    ],
)
def test_shell_request_requires_only_callable_bash(body: object) -> None:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    request = httpx.Request("POST", "https://api.githubcopilot.com/responses", content=content)
    with pytest.raises(worker._InferenceInputError, match="visibility"):
        worker._managed_request(
            request, _context(), session_id="session-1", model="fixture-model", require_shell=True
        )


@pytest.mark.parametrize(
    "constraint",
    [
        {"maxProperties": 0},
        {
            "properties": {"command": {"type": "string"}, "other": {"not": {}}},
            "required": ["command", "other"],
        },
        {"required": ["absent"], "additionalProperties": False},
        {"properties": {"command": {"type": "string", "maxLength": 0}}},
        {"properties": {"command": {"type": "string", "enum": []}}},
    ],
)
def test_shell_tool_refuses_unverified_command_constraints(constraint: dict[str, Any]) -> None:
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}, **constraint}
    body = {"tools": [{"type": "function", "name": "bash", "parameters": parameters}]}
    with pytest.raises(worker._InferenceInputError, match="visibility"):
        worker._verify_shell_tool(body, "/responses")


@pytest.mark.parametrize(
    "url",
    [
        "http://api.githubcopilot.com/chat/completions",
        "https://api.githubcopilot.com.attacker.example/chat/completions",
        "https://custom-provider.example/v1/messages",
        "https://user:password@api.githubcopilot.com/chat/completions",
        "https://api.githubcopilot.com:8443/chat/completions",
    ],
)
def test_custom_or_insecure_provider_routes_are_refused(url: str) -> None:
    with pytest.raises(worker.WorkerError, match="routing"):
        _validate(_outgoing(url=url))


@pytest.mark.parametrize(
    "changes", [{"session_id": "other"}, {"parent_agent_id": "parent"}, {"transport": "websocket"}]
)
def test_wrong_session_subagent_and_websocket_context_are_refused(
    changes: dict[str, object],
) -> None:
    with pytest.raises(worker.WorkerError, match="routing"):
        _validate(_outgoing(), context=_context(**changes))


def test_model_catalogue_access_requires_the_managed_read_only_route() -> None:
    context = _context(session_id=None)
    request = httpx.Request("GET", "https://api.githubcopilot.com/models")
    assert worker._is_model_catalog_request(request, context)
    assert not worker._is_model_catalog_request(request, _context())
    for url in (
        "https://api.githubcopilot.com/responses",
        "https://api.githubcopilot.com/models?destination=other",
        "https://api.githubcopilot.com.attacker.example/models",
        "http://api.githubcopilot.com/models",
    ):
        assert not worker._is_model_catalog_request(httpx.Request("GET", url), context)
    assert not worker._is_model_catalog_request(
        httpx.Request("POST", "https://api.githubcopilot.com/models"), context
    )


@pytest.mark.parametrize(
    ("url", "method", "content", "changes", "allowed"),
    [
        ("https://api.enterprise.githubcopilot.com/meta", "GET", b"", {}, True),
        ("https://api.githubcopilot.com:443/meta", "GET", b"", {}, True),
        ("http://api.githubcopilot.com/meta", "GET", b"", {}, False),
        ("https://api.githubcopilot.com:8443/meta", "GET", b"", {}, False),
        ("https://user@api.githubcopilot.com/meta", "GET", b"", {}, False),
        ("https://user:password@api.githubcopilot.com/meta", "GET", b"", {}, False),
        ("https://api.githubcopilot.com.attacker.example/meta", "GET", b"", {}, False),
        ("https://githubcopilot.com/meta", "GET", b"", {}, False),
        ("https://api.githubcopilot.com/meta?destination=other", "GET", b"", {}, False),
        ("https://api.githubcopilot.com/meta#other", "GET", b"", {}, False),
        ("https://api.githubcopilot.com/meta/", "GET", b"", {}, False),
        ("https://api.githubcopilot.com/models", "GET", b"", {}, False),
        ("https://api.githubcopilot.com/meta", "POST", b"", {}, False),
        ("https://api.githubcopilot.com/meta", "GET", b"private", {}, False),
        ("https://api.githubcopilot.com/meta", "GET", b"", {"session_id": None}, True),
        ("https://api.githubcopilot.com/meta", "GET", b"", {"session_id": "other"}, False),
        ("https://api.githubcopilot.com/meta", "GET", b"", {"parent_agent_id": "parent"}, False),
        ("https://api.githubcopilot.com/meta", "GET", b"", {"transport": "websocket"}, False),
    ],
)
def test_model_metadata_access_requires_strict_managed_route_and_owned_context(
    url: str, method: str, content: bytes, changes: dict[str, object], allowed: bool
) -> None:
    assert (
        worker._is_model_metadata_request(
            httpx.Request(method, url, content=content), _context(**changes), session_id="session-1"
        )
        is allowed
    )


@pytest.mark.parametrize(
    ("expected_session", "changes", "allowed"),
    [
        (None, {"session_id": None}, True),
        (None, {}, False),
        (None, {"session_id": "other"}, False),
        ("session-1", {}, True),
        ("session-1", {"session_id": None}, True),
        ("session-1", {"session_id": "other"}, False),
        (None, {"session_id": None, "agent_id": "agent"}, False),
        (None, {"session_id": None, "agent_invocation_id": "invocation"}, False),
        ("session-1", {"session_id": None, "agent_id": "agent"}, False),
        ("session-1", {"session_id": None, "agent_invocation_id": "invocation"}, False),
        (None, {"session_id": None, "parent_agent_id": "parent"}, False),
        ("session-1", {"parent_agent_id": "parent"}, False),
        ("session-1", {"agent_id": "agent", "agent_invocation_id": "invocation"}, True),
    ],
)
def test_model_metadata_context_is_global_or_exactly_selected_without_subagents(
    expected_session: str | None, changes: dict[str, object], allowed: bool
) -> None:
    assert (
        worker._is_model_metadata_request(
            httpx.Request("GET", "https://api.githubcopilot.com/meta"),
            _context(**changes),
            session_id=expected_session,
        )
        is allowed
    )


@pytest.mark.parametrize(
    ("scenario", "catalog_calls", "inference_calls", "reason", "delays"),
    [
        ("connect-once", 2, 1, None, [0.5]),
        ("timeout-twice", 3, 1, None, [0.5, 1.0]),
        ("exhausted", 3, 0, "model-catalog-connection", [0.5, 1.0]),
        ("certificate", 1, 0, "model-catalog-tls", []),
        ("catalog-refused", 1, 0, "model-catalog-failed", []),
        ("duplicate-catalog", 1, 0, "model-catalog-failed", []),
        ("inference-failed", 1, 1, "inference-transport-failed", []),
        ("inference-unknown", 1, 1, "inference-request-refused", []),
        ("cancelled", 1, 0, None, [0.5]),
        ("policy-revoked", 1, 0, "managed-policy-unverified", [0.5]),
    ],
)
def test_catalogue_recovery_is_bounded_and_never_replays_inference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    catalog_calls: int,
    inference_calls: int,
    reason: str | None,
    delays: list[float],
) -> None:
    request = _request(tmp_path)
    native = Path(request["nativeSession"])
    native.write_bytes(b'{"type":"session.start"}\n')
    native.chmod(0o600)
    recorded: dict[str, Any] = {"catalog": 0, "inference": 0, "delays": []}

    def emit(document: dict[str, object]) -> None:
        recorded["on_event"](SimpleNamespace(to_dict=lambda: document))

    async def pause(delay: float) -> None:
        recorded["delays"].append(delay)
        if scenario == "cancelled":
            raise asyncio.CancelledError
        if scenario == "policy-revoked":
            emit(_permission_event(False))

    class Session:
        def __init__(self) -> None:
            self.rpc = self

        async def send_messages(self, message: SimpleNamespace) -> SimpleNamespace:
            assert message.messages == []
            emit(_permission_event())
            handler = recorded["handler"]
            catalog = httpx.Request("GET", "https://api.githubcopilot.com/models")
            await handler.send_request(catalog, _context(session_id=None))
            if scenario == "duplicate-catalog":
                await handler.send_request(catalog, _context(session_id=None))
            emit({"type": "system.message", "data": {"content": request["systemMessage"]}})
            emit({"type": "model.call_start", "data": {"model": request["model"]}})
            await handler.send_request(_outgoing(), _context())
            emit({"type": "assistant.idle", "data": {}})
            return SimpleNamespace(message_ids=[])

    class Client:
        def __init__(self, **options: Any) -> None:
            recorded["handler"] = options["models"]["request_handler"]

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            recorded["stopped"] = True

        async def resume_session(self, session_id: str, **options: Any) -> Session:
            recorded["on_event"] = options["events"]["on_event"]
            return Session()

    class Handler:
        async def send_request(self, outgoing: httpx.Request, context: object) -> httpx.Response:
            if outgoing.method == "GET":
                recorded["catalog"] += 1
                if scenario == "certificate":
                    try:
                        raise ssl.SSLCertVerificationError("fixture certificate refusal")
                    except ssl.SSLCertVerificationError as error:
                        raise httpx.ConnectError("fixture connection refusal") from error
                if scenario == "catalog-refused":
                    raise worker.WorkerError("fixture catalogue refusal")
                if scenario == "timeout-twice" and recorded["catalog"] < 3:
                    raise httpx.ConnectTimeout("fixture connection timeout")
                if scenario in {"exhausted", "cancelled", "policy-revoked"} or (
                    scenario == "connect-once" and recorded["catalog"] == 1
                ):
                    raise httpx.ConnectError("fixture connection refusal")
            else:
                recorded["inference"] += 1
                if scenario == "inference-failed":
                    raise httpx.ConnectError("fixture inference connection refusal")
                if scenario == "inference-unknown":
                    raise RuntimeError("http transport connection failed")
            return httpx.Response(200, request=outgoing, content=b"{}")

    _install_sdk(monkeypatch, client=Client, handler=Handler)
    monkeypatch.setattr(worker.asyncio, "sleep", pause)
    invocation = worker._run_session(Path("/fixture/copilot"), request)
    if scenario == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(invocation)
    else:
        assert asyncio.run(invocation) == (0 if reason is None else 70)
    receipts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    complete = receipts[-1]
    responses = [event for event in receipts if event["type"] == "ithrl.copilot.response"]
    assert len(responses) == (
        inference_calls if scenario not in {"inference-failed", "inference-unknown"} else 0
    )
    for response in responses:
        assert response == {
            "type": "ithrl.copilot.response",
            "schema_version": 1,
            "request_sha256": complete["request_sha256"],
            "status_code": 200,
        }
    assert recorded["catalog"] == complete["catalog_requests_started"] == catalog_calls
    assert recorded["inference"] == complete["provider_calls_started"] == inference_calls
    assert recorded["delays"] == delays
    assert recorded["stopped"] is True
    if reason is not None:
        assert complete["failure_code"] == reason
        assert complete["failure_stage"] == (
            "managed-policy"
            if scenario == "policy-revoked"
            else "inference-request"
            if scenario in {"inference-failed", "inference-unknown"}
            else "model-catalog"
        )


@pytest.mark.parametrize(
    ("scenario", "metadata_calls", "inference_calls", "reason"),
    [
        ("one", 1, 1, None),
        ("two", 2, 1, None),
        ("three", 3, 1, None),
        ("fourth", 3, 0, "session-metadata-failed"),
        ("global", 1, 1, None),
        ("global-own-three", 3, 1, None),
        ("global-own-fourth", 3, 0, "session-metadata-failed"),
        ("connection", 1, 0, "session-metadata-connection"),
        ("certificate", 1, 0, "session-metadata-tls"),
        ("policy-refused", 0, 0, "managed-policy-unverified"),
        ("global-policy-refused", 0, 0, "managed-policy-unverified"),
        ("wrong-session", 0, 0, "native-context-unverified"),
        ("global-agent", 0, 0, "native-context-unverified"),
        ("global-invocation", 0, 0, "native-context-unverified"),
        ("unknown-get", 0, 0, "native-context-unverified"),
        ("missing-model", 1, 0, "native-context-unverified"),
        ("conflicting-model", 1, 0, "inference-request-refused"),
        ("wrong-system", 1, 0, "native-context-unverified"),
        ("after-inference", 1, 1, "session-metadata-failed"),
        ("global-after-inference", 1, 1, "session-metadata-failed"),
        ("second-inference", 1, 1, "inference-request-refused"),
        ("opaque", 1, 0, "inference-request-refused"),
        ("hosted-tool", 1, 0, "inference-request-refused"),
        ("tool-search", 1, 0, "inference-request-refused"),
        ("tool-search-shell", 1, 0, "inference-request-refused"),
        ("subagent-policy", 0, 0, "managed-policy-unverified"),
        ("parentToolCallId", 1, 0, "native-context-unverified"),
        ("agentId", 1, 0, "native-context-unverified"),
    ],
)
def test_metadata_precedes_context_proof_with_independent_bounded_accounting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    metadata_calls: int,
    inference_calls: int,
    reason: str | None,
) -> None:
    request = _request(tmp_path)
    if scenario == "tool-search-shell":
        request["target"] = "shell-action"
    native = Path(request["nativeSession"])
    native.write_bytes(b'{"type":"session.start"}\n')
    native.chmod(0o600)
    recorded: dict[str, Any] = {"metadata": 0, "inference": 0}
    token = "private-session-fixture-token"

    def emit(document: dict[str, object]) -> None:
        recorded["on_event"](SimpleNamespace(to_dict=lambda: document))

    class Session:
        def __init__(self) -> None:
            self.rpc = self

        async def send_messages(self, message: SimpleNamespace) -> SimpleNamespace:
            assert message.messages == []
            handler = recorded["handler"]
            metadata = httpx.Request("GET", "https://api.enterprise.githubcopilot.com/meta")
            context = (
                _context(session_id=None)
                if scenario.startswith("global")
                else _context(session_id="other")
                if scenario == "wrong-session"
                else _context()
            )
            if scenario == "global-agent":
                context.agent_id = "agent"
            if scenario == "global-invocation":
                context.agent_invocation_id = "invocation"
            if scenario == "unknown-get":
                metadata = httpx.Request("GET", "https://api.githubcopilot.com/unknown")
            pending = asyncio.create_task(handler.send_request(metadata, context))
            await asyncio.sleep(0)
            assert recorded["metadata"] == recorded["inference"] == 0
            policy = _permission_event(not scenario.endswith("policy-refused"))
            if scenario == "subagent-policy":
                policy["agentId"] = "other"
            emit(policy)
            await pending
            if scenario in {"two", "three", "fourth"}:
                await handler.send_request(metadata, context)
            if scenario in {"three", "fourth"}:
                await handler.send_request(metadata, context)
            if scenario.startswith("global-own"):
                await handler.send_request(metadata, _context())
                await handler.send_request(metadata, context)
            if scenario in {"fourth", "global-own-fourth"}:
                await handler.send_request(metadata, _context())
            emit(
                {
                    "type": "system.message",
                    "data": {
                        "content": "wrong guidance"
                        if scenario == "wrong-system"
                        else request["systemMessage"]
                    },
                }
            )
            if scenario != "missing-model":
                data = {"model": request["model"]}
                if scenario in {"agentId", "parentToolCallId"}:
                    data[scenario] = "other"
                emit({"type": "model.call_start", "data": data})
            outgoing = _outgoing()
            if scenario == "opaque":
                outgoing = httpx.Request("POST", outgoing.url, content=b"opaque")
            elif scenario == "conflicting-model":
                outgoing = httpx.Request("POST", outgoing.url, json={"model": "other"})
            elif scenario == "hosted-tool":
                outgoing = httpx.Request(
                    "POST", outgoing.url, json={"tools": [{"type": "web_search"}]}
                )
            elif scenario in {"tool-search", "tool-search-shell"}:
                body: dict[str, Any] = dict(_SHELL_BODY) if scenario == "tool-search-shell" else {}
                body["input"] = [
                    {
                        "type": "tool_search_output",
                        "execution": "client",
                        "call_id": "fixture",
                        "status": "completed",
                        "tools": [{"type": "function", "name": "lookup"}],
                    }
                ]
                outgoing = httpx.Request("POST", outgoing.url, json=body)
            inference = asyncio.create_task(handler.send_request(outgoing, _context()))
            await asyncio.sleep(0)
            if scenario in {"missing-model", "wrong-system"}:
                assert recorded["inference"] == 0
                emit({"type": "assistant.idle", "data": {}})
            await inference
            if scenario in {"after-inference", "global-after-inference"}:
                await handler.send_request(metadata, context)
            if scenario == "second-inference":
                await handler.send_request(_outgoing(), _context())
            emit({"type": "assistant.idle", "data": {}})
            return SimpleNamespace(message_ids=[])

    class Client:
        def __init__(self, **options: Any) -> None:
            assert "github_token" not in options
            recorded["handler"] = options["models"]["request_handler"]

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            recorded["stopped"] = True

        async def resume_session(self, session_id: str, **options: Any) -> Session:
            assert options["github"]["token"] == token
            assert options["suppress_resume_event"] is True
            recorded["on_event"] = options["events"]["on_event"]
            return Session()

    class Handler:
        async def send_request(self, outgoing: httpx.Request, context: object) -> httpx.Response:
            if outgoing.method == "GET":
                recorded["metadata"] += 1
                if scenario == "connection":
                    raise httpx.ConnectError(token)
                if scenario == "certificate":
                    raise ssl.SSLCertVerificationError(token)
            else:
                recorded["inference"] += 1
            return httpx.Response(200, request=outgoing, content=b"{}")

    _install_sdk(monkeypatch, client=Client, handler=Handler)

    async def run() -> int:
        return await asyncio.wait_for(
            worker._run_session(Path("/fixture/copilot"), request, github_token=token), timeout=2
        )

    assert asyncio.run(run()) == (0 if reason is None else 70)
    output = capsys.readouterr().out
    assert token not in output
    complete = json.loads(output.splitlines()[-1])
    assert recorded["metadata"] == complete["metadata_requests_started"] == metadata_calls
    assert recorded["inference"] == complete["provider_calls_started"] == inference_calls
    assert complete["catalog_requests_started"] == 0
    assert complete["failure_code"] == reason
    assert recorded["stopped"] is True
    assert native.read_bytes() == b'{"type":"session.start"}\n'


def _sized_commands_notification(character: str, size: int) -> dict[str, Any]:
    commands: list[dict[str, str]] = []
    document: dict[str, Any] = {
        "type": "commands.changed",
        "id": "fixture-event",
        "timestamp": "fixture-time",
        "data": {"commands": commands},
    }

    def encoded_size() -> int:
        return len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())

    character_bytes = len(json.dumps(character, ensure_ascii=False).encode()) - 2
    while True:
        commands.append(
            {"name": "fixture", "description": character * MAX_COMMAND_DESCRIPTION_LENGTH}
        )
        excess = encoded_size() - size
        if excess >= 0:
            remove_characters = (excess + character_bytes - 1) // character_bytes
            commands[-1]["description"] = character * (
                MAX_COMMAND_DESCRIPTION_LENGTH - remove_characters
            )
            document["id"] += "a" * (size - encoded_size())
            assert encoded_size() == size
            assert worker._valid_commands_changed(document["data"])
            return document


@pytest.mark.parametrize(
    ("kind", "data", "native_error", "late", "allowed"),
    [
        ("commands.changed", {"commands": []}, False, False, True),
        (
            "commands.changed",
            {"commands": [{"name": "fixture", "description": "Passive fixture availability"}]},
            False,
            False,
            True,
        ),
        ("commands.changed", {"commands": []}, True, False, True),
        ("commands.changed", {"commands": [], "execute": True}, False, False, False),
        ("commands.future", {"commands": []}, False, False, False),
        ("commands.changed", {"commands": []}, False, True, False),
        (
            "commands.changed",
            {"commands": [{"name": "fixture", "description": "\ud800"}]},
            False,
            False,
            False,
        ),
        *(
            pytest.param(
                "commands.changed",
                (character, MAX_OUTPUT_LINE_BYTES + offset),
                False,
                False,
                offset <= 0,
                id=f"{label}-line-limit-{offset:+}",
            )
            for label, character in (("utf8", "\U0001f600"), ("escaped", "\x00"))
            for offset in (-1, 0, 1)
        ),
    ],
)
def test_sdk_passive_commands_notification_preserves_startup_or_native_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    data: dict[str, object] | tuple[str, int],
    native_error: bool,
    late: bool,
    allowed: bool,
) -> None:
    notification: dict[str, object]
    if isinstance(data, tuple):
        notification = _sized_commands_notification(*data)
        expected_error = "line-limit" if data[1] > MAX_OUTPUT_LINE_BYTES else None
        data = notification["data"]
    else:
        notification = {"type": kind, "data": data}
        expected_error = "invalid-sequence" if late else "invalid-command-metadata"
    if kind != "commands.changed":
        expected_error = "unsupported-event"
    assert worker._MAX_OUTPUT_LINE_BYTES == MAX_OUTPUT_LINE_BYTES
    request = _request(tmp_path)
    native = Path(request["nativeSession"])
    native.write_bytes(b'{"type":"session.start"}\n')
    native.chmod(0o600)
    recorded: dict[str, Any] = {"forwards": 0}

    class Session:
        def __init__(self) -> None:
            self.rpc = self

        async def send_messages(self, message: SimpleNamespace) -> SimpleNamespace:
            assert message.messages == []
            callback = recorded["on_event"]

            def emit(document: dict[str, object]) -> None:
                callback(SimpleNamespace(to_dict=lambda: document))

            emit(_permission_event())
            emit({"type": "system.message", "data": {"content": request["systemMessage"]}})
            if late:
                emit({"type": "assistant.turn_start", "data": {"turnId": "fixture-turn"}})
            emit(notification)
            if native_error:
                emit(
                    {
                        "type": "session.error",
                        "data": {
                            "errorType": "query",
                            "message": "private fixture model unavailable",
                        },
                    }
                )
            else:
                emit({"type": "model.call_start", "data": {"model": request["model"]}})
                if allowed:
                    await recorded["handler"].send_request(_outgoing(), _context())
                else:
                    with pytest.raises(worker.WorkerError):
                        await recorded["handler"].send_request(_outgoing(), _context())
                emit({"type": "assistant.idle", "data": {}})
            return SimpleNamespace(message_ids=[])

    _install_event_sdk(monkeypatch, Session, recorded)
    successful = allowed and not native_error
    assert asyncio.run(worker._run_session(Path("/fixture/copilot"), request)) == (
        0 if successful else 70
    )
    output = capsys.readouterr().out.encode()
    events = [json.loads(line) for line in output.splitlines()]
    complete = events[-1]
    assert complete["success"] is successful
    assert complete["provider_calls_started"] == recorded["forwards"] == int(successful)
    assert recorded["stopped"] is True
    assert any(event["type"] == kind and event["data"] == data for event in events)
    if not successful:
        with pytest.raises(CopilotProtocolError) as refused:
            parse_output(
                output,
                expected="final-response",
                native_session=native.read_bytes(),
                system_message=request["systemMessage"],
                expected_model=request["model"],
            )
        assert refused.value.code == ("session-error" if native_error else expected_error)
        assert "private" not in str(refused.value)
        assert physical_forward_count(output) == 0


@pytest.mark.parametrize(
    ("event_kind", "exit_code", "forwards"),
    [
        ("assistant.idle", 0, 0),
        ("assistant.idle", 0, 1),
        ("assistant.idle", 70, 2),
        ("tool.execution_complete", 0, 1),
        ("shell-two", 0, 1),
        ("shell-three-wrapped", 0, 1),
        ("shell-program-request", 70, 1),
        ("shell-mcp-start", 70, 1),
        ("shell-program-completion", 70, 1),
        ("shell-denial-null", 0, 1),
        ("shell-denial-output", 70, 1),
        ("shell-denial-mismatch", 70, 1),
        ("shell-denial-execution", 70, 1),
        ("shell-followup-race", 0, 1),
        ("shell-no-action", 0, 1),
        ("shell-32", 0, 1),
        ("shell-missing", 70, 1),
        ("shell-unmatched", 70, 1),
        ("shell-success", 70, 1),
        ("shell-duplicate", 70, 1),
        ("shell-duplicate-request", 70, 1),
        ("shell-limit", 70, 1),
        ("future.essential", 70, 0),
        ("model.future_telemetry", 0, 0),
        ("session.future_telemetry", 0, 0),
        ("prompt_cache_break", 0, 1),
        ("sandbox.decision", 0, 0),
        ("user.message", 70, 0),
    ],
)
@pytest.mark.parametrize("policy_verified", [True, False])
@pytest.mark.parametrize(
    "native_context", ["verified", "missing-system", "wrong-system", "missing-model", "wrong-model"]
)
def test_sdk_worker_empty_batch_adds_no_messages_and_emits_native_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    event_kind: str,
    exit_code: int,
    forwards: int,
    policy_verified: bool,
    native_context: str,
) -> None:
    context_verified = native_context == "verified"
    if (
        not policy_verified
        or native_context.startswith("wrong-")
        or (forwards and not context_verified)
    ):
        exit_code = 70
    request = _request(tmp_path)
    shell_event = event_kind == "tool.execution_complete" or event_kind.startswith("shell-")
    if shell_event:
        request["target"] = "shell-action"
    native = Path(request["nativeSession"])
    native.write_bytes(b'{"type":"session.start"}\n')
    native.chmod(0o600)
    recorded: dict[str, Any] = {}

    class Session:
        rpc: Session

        def __init__(self, callback: Callable[[SimpleNamespace], None]) -> None:
            self.rpc = self
            self.callback = callback

        async def send_messages(self, message: SimpleNamespace) -> SimpleNamespace:
            recorded["messages"] = message.messages
            outgoing = _outgoing(shell=shell_event)
            dispatch = (
                asyncio.create_task(
                    recorded["client"]["models"]["request_handler"].send_request(
                        outgoing, _context()
                    )
                )
                if forwards
                else None
            )
            await asyncio.sleep(0)
            assert recorded.get("physical_forwards", 0) == 0
            options = recorded["resume"]
            options["events"]["on_event"](
                SimpleNamespace(to_dict=lambda: _permission_event(policy_verified))
            )
            await asyncio.sleep(0)
            proof_events = []
            if native_context != "missing-system":
                content = (
                    request["systemMessage"] if native_context != "wrong-system" else "changed"
                )
                proof_events.append(
                    {"type": "system.message", "data": {"content": content, "role": "system"}}
                )
            if native_context != "missing-model":
                model = request["model"] if native_context != "wrong-model" else "other"
                proof_events.append(
                    {"type": "model.call_start", "data": {"model": model, "turnId": "turn-1"}}
                )
            if not policy_verified:
                proof_events.reverse()
            for index, proof in enumerate(proof_events):
                self.callback(SimpleNamespace(to_dict=lambda proof=proof: proof))
                if index == 0:
                    await asyncio.sleep(0)
                    assert recorded.get("physical_forwards", 0) == 0
                    if dispatch is not None and native_context.startswith("verified"):
                        assert not dispatch.done()
            if native_context.startswith("missing-"):
                self.callback(
                    SimpleNamespace(to_dict=lambda: {"type": "assistant.idle", "data": {}})
                )
            if dispatch is not None:
                if policy_verified and context_verified:
                    await dispatch
                else:
                    with pytest.raises(worker.WorkerError):
                        await dispatch
            if forwards and policy_verified and context_verified:
                if event_kind == "shell-followup-race":
                    with pytest.raises(worker.WorkerError):
                        await recorded["client"]["models"]["request_handler"].send_request(
                            outgoing, _context()
                        )
                for _ in range(forwards - 1):
                    with pytest.raises(worker.WorkerError):
                        await recorded["client"]["models"]["request_handler"].send_request(
                            outgoing, _context()
                        )

            def emit(kind: str, data: dict[str, object]) -> None:
                if event_kind == "shell-program-request" and kind == "assistant.message":
                    requests = data["toolRequests"]
                    assert isinstance(requests, list)
                    requests[0]["caller"] = {"type": "program", "callerId": "fixture"}
                if event_kind == "shell-mcp-start" and kind == "tool.execution_start":
                    data["mcpToolName"] = "bash"
                if event_kind == "shell-program-completion" and kind == "tool.execution_complete":
                    data["programToolCallId"] = "fixture"
                self.callback(SimpleNamespace(to_dict=lambda: {"type": kind, "data": data}))

            if event_kind == "shell-no-action":
                emit(
                    "assistant.message",
                    {"content": "No shell action needed.", "toolRequests": None},
                )
                emit("assistant.idle", {})
            elif shell_event:
                count = {
                    "shell-limit": 33,
                    "shell-32": 32,
                    "shell-three-wrapped": 3,
                }.get(event_kind, 2 if event_kind.startswith("shell-") else 1)
                ids = [f"tool-{index}" for index in range(count)]
                if event_kind == "shell-duplicate-request":
                    ids[1] = ids[0]
                emit(
                    "assistant.message",
                    {
                        "toolRequests": [
                            {
                                "toolCallId": identity,
                                "name": "bash",
                                "arguments": {"command": "fixture"},
                            }
                            for identity in ids
                        ]
                    },
                )
                for identity in ids:
                    emit("tool.execution_start", {"toolCallId": identity, "toolName": "bash"})
                for index, identity in enumerate(ids):
                    if event_kind == "shell-missing" and index == 1:
                        continue
                    denial: dict[str, object] = {
                        "toolCallId": "unmatched" if event_kind == "shell-unmatched" else identity,
                        "success": event_kind == "shell-success",
                        "error": {"code": "denied"},
                    }
                    if event_kind == "shell-denial-null":
                        denial["result"] = None
                    if event_kind == "shell-three-wrapped":
                        text = "Permission denied by fixture policy."
                        denial["error"] = {"code": "denied", "message": text}
                        denial["result"] = {
                            "content": text,
                            "detailedContent": text,
                            "structuredContent": {"shellId": f"fixture-shell-{index}"},
                        }
                    if event_kind in {"shell-denial-output", "shell-denial-mismatch"}:
                        denial["error"] = {
                            "code": "denied",
                            "message": "Permission denied by fixture policy.",
                        }
                        denial["result"] = {
                            "content": "Unrelated command output.",
                            "detailedContent": "Unrelated command output.",
                            "structuredContent": {"shellId": "fixture-shell"},
                        }
                        if event_kind == "shell-denial-output":
                            denial["result"] = {"stdout": "Unrelated command output."}
                    if event_kind == "shell-denial-execution":
                        denial["shellExecution"] = {"exitCode": 0}
                    emit(
                        "tool.execution_complete",
                        denial,
                    )
                    if event_kind == "shell-duplicate" and index == 0:
                        emit(
                            "tool.execution_complete",
                            {"toolCallId": identity, "success": False, "error": {"code": "denied"}},
                        )
                if event_kind in {"tool.execution_complete", "shell-two", "shell-32"}:
                    with pytest.raises(worker.WorkerError):
                        await recorded["client"]["models"]["request_handler"].send_request(
                            outgoing, _context()
                        )
                    emit("session.error", {})
                else:
                    emit("assistant.idle", {})
            else:
                emit(event_kind, {})
            if event_kind.startswith(("model.", "session.")) or event_kind in {
                "sandbox.decision",
                "prompt_cache_break",
            }:
                self.callback(
                    SimpleNamespace(to_dict=lambda: {"type": "assistant.idle", "data": {}})
                )
            return SimpleNamespace(message_ids=[])

    class Client:
        def __init__(self, **options: object) -> None:
            recorded["client"] = options

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        async def resume_session(self, session_id: str, **options: Any) -> Session:
            recorded["resume"] = options
            recorded["session_id"] = session_id
            return Session(options["events"]["on_event"])

    class Handler:
        async def send_request(self, request: object, context: object) -> httpx.Response:
            recorded["physical_forwards"] = recorded.get("physical_forwards", 0) + 1
            return httpx.Response(200)

    _install_sdk(monkeypatch, client=Client, handler=Handler)
    assert asyncio.run(worker._run_session(Path("/fixture/copilot"), request)) == exit_code
    assert recorded["messages"] == []
    assert recorded["session_id"] == "session-1"
    assert recorded["client"]["mode"] == "empty"
    assert recorded["client"]["runtime"] == {
        "path": "/fixture/copilot",
        "args": request["commandFlags"],
        "base_directory": f"{worker._SANDBOX_ROOT}/copilot-home",
        "working_directory": request["workspace"],
    }
    assert recorded["client"]["observability"] == {"log_level": "error"}
    permissions = recorded["resume"]["policy"]["managed_settings"].permissions
    assert permissions.disable_bypass_permissions_mode == "disable"
    assert permissions.disable_assisted_permissions_mode is True
    assert permissions.deny == ["Shell(*)"]
    assert permissions.allow == permissions.limit_to == []
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[0]["type"] == "ithrl.copilot.input"
    assert events[-1]["type"] == "ithrl.copilot.complete"
    assert events[-1]["success"] is (exit_code == 0)
    if exit_code == 0 and event_kind in {"shell-two", "shell-32", "shell-three-wrapped"}:
        completions = [event for event in events if event["type"] == "tool.execution_complete"]
        assert len(completions) == (
            32 if event_kind == "shell-32" else (3 if event_kind == "shell-three-wrapped" else 2)
        )
        assert len({event["data"]["toolCallId"] for event in completions}) == len(completions)
        if event_kind == "shell-three-wrapped":
            for index, event in enumerate(completions):
                assert event["data"] == {
                    "toolCallId": f"tool-{index}",
                    "success": False,
                    "error": {"code": "denied", "message": "Permission denied by fixture policy."},
                    "result": {
                        "content": "Permission denied by fixture policy.",
                        "detailedContent": "Permission denied by fixture policy.",
                        "structuredContent": {"shellId": f"fixture-shell-{index}"},
                    },
                }
    actual_forwards = min(forwards, 1) if policy_verified and context_verified else 0
    assert events[-1]["provider_calls_started"] == actual_forwards
    assert recorded.get("physical_forwards", 0) == actual_forwards
    rejected = (
        max(forwards - 1, 0)
        + (event_kind in {"tool.execution_complete", "shell-two", "shell-32"})
        + (event_kind == "shell-followup-race")
    )
    assert events[-1]["requests_rejected"] == (
        rejected if policy_verified and context_verified else 0
    )
    assert "Captured fixture guidance" not in repr(
        [event for event in events if event["type"] != "system.message"]
    )


def test_restored_input_repr_keeps_messages_and_history_private() -> None:
    restored = worker._RestoredInput(
        ("Private system", "Private guidance", "Private task"), [{"output": "Private output"}]
    )
    assert "Private" not in repr(restored)


@pytest.mark.parametrize(
    "change",
    ["missing", "duplicate", "orphan", "failed", "nontext", "extra-turn", "assistant-text"],
)
def test_restored_tool_history_requires_complete_text_batches(change: str) -> None:
    call = {"toolCallId": "a", "name": "read", "arguments": {}}
    request = {
        "type": "assistant.message",
        "data": {
            "content": "Explanation" if change == "assistant-text" else "",
            "toolRequests": [call, call] if change == "duplicate" else [call],
        },
    }
    completion = {
        "type": "tool.execution_complete",
        "data": {
            "toolCallId": "b" if change == "orphan" else "a",
            "success": change != "failed",
            "result": {"content": None if change == "nontext" else "Result"},
        },
    }
    records = [request]
    if change == "extra-turn":
        records.append(request)
    if change != "missing":
        records.append(completion)
    with pytest.raises(worker.WorkerError, match="Copilot restored"):
        worker._restored_tools(iter(records))


_REPLAY_SYSTEM = "Fixture captured guidance."
_REPLAY_GUIDANCE = "Fixture runtime sandbox guidance."
_REPLAY_TASK = "Effective task."


def _replay_records(instruction: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"type": "session.start"},
        {"type": "session.context_changed"},
        instruction,
        {
            "type": "user.message",
            "data": {"content": "Raw task.", "transformedContent": _REPLAY_TASK},
        },
        {
            "type": "system.message",
            "data": {"role": "system", "content": _REPLAY_SYSTEM},
        },
        {
            "type": "assistant.message",
            "data": {
                "content": "",
                "toolRequests": [
                    {"toolCallId": "a", "name": "read", "type": "function", "arguments": {}},
                    {"toolCallId": "b", "name": "list", "arguments": {}},
                ],
            },
        },
        # The SDK emits parallel results in call order, not finish order.
        {
            "type": "tool.execution_complete",
            "data": {
                "toolCallId": "b",
                "success": True,
                "isUserRequested": False,
                "result": {"content": "Listing.", "contents": [], "citableSources": None},
            },
        },
        {
            "type": "tool.execution_complete",
            "data": {"toolCallId": "a", "success": True, "result": {"content": "Diagnostic."}},
        },
    ]


def _replay_body() -> dict[str, Any]:
    return {
        "model": "fixture-model",
        "input": [
            {
                "type": "message",
                "role": "system",
                "content": [
                    {
                        "type": "input_text",
                        "text": _REPLAY_SYSTEM,
                        "prompt_cache_breakpoint": {"mode": "explicit"},
                    }
                ],
            },
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": _REPLAY_GUIDANCE}],
            },
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": _REPLAY_TASK}],
            },
            {
                "type": "function_call",
                "id": "fc_a",
                "call_id": "a",
                "status": "completed",
                "name": "read",
                "arguments": "{}",
            },
            {
                "type": "function_call",
                "id": "fc_b",
                "call_id": "b",
                "status": "completed",
                "name": "list",
                "arguments": "{}",
            },
            {"type": "function_call_output", "call_id": "a", "output": "Diagnostic."},
            {"type": "function_call_output", "call_id": "b", "output": "Listing."},
        ],
    }


@pytest.mark.parametrize(
    "change",
    ["omitted", "duplicate", "late", "system", "task", "role", "extra", "override", "tools"],
)
def test_restored_post_rejects_changed_delivery(change: str) -> None:
    body = _replay_body()
    messages = body["input"]
    if change == "omitted":
        del messages[1]
    elif change == "duplicate":
        messages.append(messages[1])
    elif change == "late":
        messages[1], messages[2] = messages[2], messages[1]
    elif change == "system":
        messages[0]["content"][0]["text"] = "Default system."
    elif change == "task":
        messages[2]["content"][0]["text"] = "Raw task."
    elif change == "role":
        messages[1]["role"] = "system"
    elif change == "extra":
        messages[1]["content"].append(messages[1]["content"][0])
    elif change == "tools":
        body["tools"] = [{"type": "web_search"}]
    elif change == "override":
        body["instructions"] = "Another instruction."
    outgoing = httpx.Request("POST", "https://api.githubcopilot.com/responses", json=body)
    with pytest.raises(worker.WorkerError, match="restored inference input"):
        worker._managed_request(
            outgoing,
            _context(),
            session_id="session-1",
            model="fixture-model",
            restored=worker._RestoredInput(
                (_REPLAY_SYSTEM, _REPLAY_GUIDANCE, _REPLAY_TASK),
                _replay_body()["input"][3:],
            ),
        )


def test_restored_request_verifies_nested_reasoning_effort() -> None:
    body = _replay_body()
    body["reasoning"] = {"effort": "low"}
    request = httpx.Request("POST", "https://api.githubcopilot.com/responses", json=body)
    restored = worker._RestoredInput(
        (_REPLAY_SYSTEM, _REPLAY_GUIDANCE, _REPLAY_TASK), body["input"][3:]
    )
    assert (
        worker._managed_request(
            request,
            _context(),
            session_id="session-1",
            model="fixture-model",
            reasoning_effort="low",
            restored=restored,
        )
        == request.content
    )


def test_restored_arguments_preserve_model_visible_number_spelling() -> None:
    body = _replay_body()
    _, call = worker._restored_call(
        {"toolCallId": "a", "name": "read", "arguments": {"threshold": 0.00001}}
    )
    restored = worker._RestoredInput(
        (_REPLAY_SYSTEM, _REPLAY_GUIDANCE, _REPLAY_TASK), [call, *body["input"][4:]]
    )
    body["input"][3]["arguments"] = '{"threshold":1e-05}'
    worker._verify_restored_guidance(body, restored)
    body["input"][3]["arguments"] = '{"threshold":0.00001}'
    with pytest.raises(worker.WorkerError, match="restored inference input"):
        worker._verify_restored_guidance(body, restored)


@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "replay",
        "replay-mismatch",
        "replay-drop",
        "replay-extra",
        "replay-arguments",
        "replay-result",
        "replay-result-before-model",
        "replay-order",
        "replay-subagent",
        "replay-custom",
        "replay-program",
        "replay-server",
        "replay-compacted",
        "replay-binary",
        "replay-contents",
        "replay-citation",
        "replay-deferred",
        "replay-attachment",
        "replay-host",
        "replay-fresh",
        "malformed-source",
        "developer",
        "instruction-discovered",
        "captured",
        "restored",
        "duplicate",
        "late",
        "after-forward",
        "after-denial",
        "hidden-shell",
        "authority",
        "ephemeral",
        "encoding",
        "nonfinite",
        "nonserializable",
    ],
)
def test_initial_runtime_guidance_is_checked_by_worker_and_host_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    request = _request(tmp_path)
    replay = change.startswith("replay")
    bad_delivery = change == "hidden-shell" or (replay and change not in ("replay", "replay-fresh"))
    request["systemMessage"] = _REPLAY_SYSTEM if replay or change == "captured" else None
    if change in ("after-denial", "hidden-shell"):
        request["target"] = "shell-action"
    instruction = {
        "type": "instruction.update",
        "data": {
            "authority": "runtime",
            "boundary": "nextModelRequest",
            "content": _REPLAY_GUIDANCE,
            "fallback": "rebuildSystemPrompt",
            "lifetime": "persistent",
            "name": "sandbox-guidance",
        },
    }
    if change == "authority":
        instruction["data"]["authority"] = "host"
    elif change == "ephemeral":
        instruction["ephemeral"] = True
    elif change == "encoding":
        instruction["data"]["content"] = "\ud800"
    elif change == "nonfinite":
        instruction["data"]["content"] = float("nan")  # ty: ignore[invalid-assignment]
    elif change == "nonserializable":
        instruction["data"]["content"] = object()  # ty: ignore[invalid-assignment]
    native = Path(request["nativeSession"])
    native.write_bytes(b'{"type":"session.start"}\n')
    outgoing = _outgoing(shell=change == "after-denial")
    if change == "malformed-source":
        native.write_bytes(b'{"type":"session.start","type":"session.start"}\n')
    if change == "developer":
        native.write_bytes(
            native.read_bytes()
            + b'{"type":"system.message","data":{"role":"developer","content":"Guidance."}}\n'
        )
    if change == "instruction-discovered":
        native.write_bytes(
            native.read_bytes()
            + b'{"type":"system.notification","data":{"content":"Fixture instruction discovered.",'
            b'"kind":{"type":"instruction_discovered","sourcePath":"AGENTS.md",'
            b'"triggerFile":"example.py","triggerTool":"view"}}}\n'
        )
    if replay:
        records = _replay_records(instruction)
        if change == "replay-subagent":
            records[-1]["agentId"] = "other"
        elif change == "replay-custom":
            records[5]["data"]["toolRequests"][0]["type"] = "custom"
        elif change == "replay-program":
            records[-1]["data"]["programToolCallId"] = "program"
        elif change == "replay-server":
            records[5]["data"]["serverTools"] = {
                "provider": "openai",
                "functionCallNamespaces": {"a": "fixture"},
            }
        elif change == "replay-compacted":
            records.append({"type": "session.compaction_complete", "data": {"success": True}})
        elif change == "replay-binary":
            records[-1]["data"]["result"]["binaryResultsForLlm"] = [
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "byteLength": 40,
                    "omittedReason": "too_large",
                }
            ]
        elif change == "replay-contents":
            records[-1]["data"]["result"]["contents"] = [{"type": "text", "text": "Other."}]
        elif change == "replay-citation":
            records[-1]["data"]["result"]["citableSources"] = [{"id": "s", "content": "Other."}]
        elif change == "replay-deferred":
            records[-1]["data"]["result"]["toolReferences"] = ["deferred_tool"]
        elif change == "replay-attachment":
            records[3]["data"]["attachments"] = [
                {"type": "blob", "mimeType": "image/png", "data": "iVBORw0KGgo="}
            ]
        elif change == "replay-host":
            records[3]["data"]["hostInstructionsAfter"] = [
                {"messageId": "fixture", "role": "system", "content": "Fixture guidance."}
            ]
        native.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in records))
        body = _replay_body()
        if change == "replay-mismatch":
            body["input"][1]["content"][0]["text"] = "Unrelated instruction."
        elif change == "replay-drop":
            del body["input"][3:]
        elif change == "replay-extra":
            body["input"].append(body["input"][-1])
        elif change == "replay-arguments":
            body["input"][3]["arguments"] = '{"path":"other"}'
        elif change in ("replay-result", "replay-result-before-model"):
            body["input"][-1]["output"] = "Stale result."
        elif change == "replay-order":
            body["input"][-2:] = reversed(body["input"][-2:])
        outgoing = httpx.Request("POST", "https://api.githubcopilot.com/responses", json=body)
    if change == "restored":
        native.write_bytes(native.read_bytes() + json.dumps(instruction).encode() + b"\n")
    native.chmod(0o600)
    recorded: dict[str, Any] = {"forwards": 0}

    class Session:
        def __init__(self) -> None:
            self.rpc = self

        async def send_messages(self, _message: object) -> SimpleNamespace:
            def emit(kind: str, **data: object) -> None:
                recorded["on_event"](SimpleNamespace(to_dict=lambda: {"type": kind, "data": data}))

            def update() -> None:
                recorded["on_event"](SimpleNamespace(to_dict=lambda: instruction))

            recorded["on_event"](SimpleNamespace(to_dict=_permission_event))
            if request["systemMessage"] is not None:
                emit("system.message", content=request["systemMessage"])
            if change == "late":
                emit("assistant.turn_start", turnId="fixture-turn")
            if not bad_delivery and change not in ("after-forward", "after-denial", "replay"):
                update()
                if change == "duplicate":
                    update()
            if change != "late":
                emit("assistant.turn_start", turnId="fixture-turn")

            def start_model() -> None:
                emit("model.call_start", turnId="fixture-turn", model=request["model"])

            if change == "replay-result-before-model":
                asyncio.get_running_loop().call_soon(start_model)
            else:
                start_model()
            permitted = change in ("valid", "replay", "after-forward", "after-denial")
            if permitted:
                await recorded["handler"].send_request(outgoing, _context())
                emit(
                    "model.call_finished",
                    turnId="fixture-turn",
                    model=request["model"],
                    outcome="success",
                )
                tools = []
                if change == "after-denial":
                    tools = [
                        {
                            "toolCallId": "fixture-call",
                            "name": "bash",
                            "arguments": {"command": "pwd"},
                        }
                    ]
                emit(
                    "assistant.message",
                    messageId="fixture-message",
                    turnId="fixture-turn",
                    model=request["model"],
                    content="Fixture complete." if not tools else "",
                    toolRequests=tools,
                )
                if tools:
                    emit(
                        "tool.execution_start",
                        toolCallId="fixture-call",
                        toolName="bash",
                        turnId="fixture-turn",
                        model=request["model"],
                        arguments={"command": "pwd"},
                    )
                    emit(
                        "tool.execution_complete",
                        toolCallId="fixture-call",
                        turnId="fixture-turn",
                        model=request["model"],
                        success=False,
                        error={"code": "denied"},
                    )
                if change not in ("valid", "replay"):
                    update()
            else:
                with pytest.raises(worker.WorkerError):
                    await recorded["handler"].send_request(outgoing, _context())
                if bad_delivery:
                    await asyncio.sleep(0)  # Deliver any queued model notification after refusal.
                    return SimpleNamespace(message_ids=[])
            emit("assistant.turn_end", turnId="fixture-turn")
            emit("assistant.idle")
            return SimpleNamespace(message_ids=[])

    _install_event_sdk(monkeypatch, Session, recorded)
    scans = 0
    source_records = worker._source_records

    def counted_records(data: bytes) -> Iterator[dict[str, object]]:
        nonlocal scans
        scans += 1
        return source_records(data)

    monkeypatch.setattr(worker, "_source_records", counted_records)
    successful = change in ("valid", "replay")
    assert asyncio.run(worker._run_session(Path("/fixture/copilot"), request)) == (
        0 if successful else 70
    )
    output = capsys.readouterr().out.encode()
    documents = [json.loads(line) for line in output.splitlines()]
    assert scans == 1
    updates = [event for event in documents if event["type"] == "instruction.update"]
    if bad_delivery or change in ("nonfinite", "nonserializable", "replay"):
        assert not updates
    else:
        assert updates == [instruction] * (2 if change == "duplicate" else 1)
    assert recorded["stopped"]
    assert recorded["forwards"] == int(successful or change in ("after-forward", "after-denial"))
    options = {
        "expected": request["target"],
        "native_session": native.read_bytes(),
        "system_message": request["systemMessage"],
        "expected_model": request["model"],
    }
    if successful:
        assert parse_output(output, **options).final_text == "Fixture complete."
        assert scans == (2 if change == "valid" else 1)  # Host independently checks fresh guidance.
    else:
        assert documents[-1]["failure_code"] == (
            "inference-request-refused" if bad_delivery else "invalid-instruction-update"
        )
        with pytest.raises(CopilotProtocolError) as caught:
            parse_output(output, **options)
        if bad_delivery:
            assert caught.value.code == "inference-request-refused"
        assert "Fixture runtime" not in str(caught.value)
