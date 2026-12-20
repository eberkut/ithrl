from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

from ithrl.runner.codex.protocol import SUPPORTED_NOTIFICATION_METHODS
from ithrl.runner.codex.schema import (
    _NOTIFICATION_METHODS,
    CodexSchemaError,
    verify_schema_bundle,
)

SCHEMA_FIXTURE = Path(__file__).parents[3] / "fixtures" / "codex-app-server" / "schema"


def _bundle(tmp_path: Path) -> Path:
    destination = tmp_path / "schema"
    shutil.copytree(SCHEMA_FIXTURE, destination)
    return destination


def _load(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _write(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")


@pytest.mark.parametrize("content", [b"", b"not json", b"\xff", b"[]"])
def test_schema_documents_must_be_nonempty_json_objects(tmp_path: Path, content: bytes) -> None:
    schema = _bundle(tmp_path)
    (schema / "ClientRequest.json").write_bytes(content)
    with pytest.raises(CodexSchemaError, match=r"incomplete|invalid JSON|invalid document"):
        verify_schema_bundle(schema)


def test_schema_byte_limit_is_enforced_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.runner.codex.schema as schema_module

    schema = _bundle(tmp_path)
    monkeypatch.setattr(schema_module, "_MAX_SCHEMA_BYTES", 1)
    with pytest.raises(CodexSchemaError, match="incomplete"):
        verify_schema_bundle(schema)


def test_schema_requires_every_action_request_category(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    path = schema / "ServerRequest.json"
    document = _load(path)
    document["oneOf"] = document["oneOf"][1:]
    _write(path, document)
    with pytest.raises(CodexSchemaError, match="action requests are not supported"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("AskForApproval", "no-approval execution"),
        ("ApprovalsReviewer", "approval reviewer"),
        ("SandboxMode", "read-only thread sandbox"),
    ],
)
def test_schema_requires_the_exact_safe_policy_values(
    tmp_path: Path, definition: str, message: str
) -> None:
    schema = _bundle(tmp_path)
    path = schema / "ClientRequest.json"
    document = _load(path)
    document["definitions"][definition] = {"type": "string", "enum": ["fixture-unsupported"]}
    _write(path, document)
    with pytest.raises(CodexSchemaError, match=message):
        verify_schema_bundle(schema)


def test_schema_and_protocol_notification_contracts_match() -> None:
    # Account/status/warning and terminal error messages are optional on older servers.
    assert (
        _NOTIFICATION_METHODS
        | {"account/updated", "configWarning", "error", "remoteControl/status/changed", "warning"}
        == SUPPORTED_NOTIFICATION_METHODS
    )


@pytest.mark.parametrize(
    "field", ["approvalPolicy", "approvalsReviewer", "cwd", "modelProvider", "sandbox"]
)
def test_schema_requires_observable_thread_policy(tmp_path: Path, field: str) -> None:
    schema = _bundle(tmp_path)
    path = schema / "v2/ThreadStartResponse.json"
    document = _load(path)
    del document["properties"][field]
    _write(path, document)

    with pytest.raises(CodexSchemaError, match="thread/start"):
        verify_schema_bundle(schema)


def test_accepts_supported_structural_contract_and_added_optional_fields(
    tmp_path: Path,
) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["definitions"]["ThreadStartParams"]["properties"]["futureOptional"] = {"type": "string"}
    client["oneOf"].append(
        {
            "properties": {
                "method": {"enum": ["future/read"]},
                "params": {"type": "null"},
            }
        }
    )
    _write(client_path, client)

    digest = verify_schema_bundle(schema)

    assert len(digest) == 64


def test_rejects_missing_required_method(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["oneOf"] = [
        variant
        for variant in client["oneOf"]
        if variant["properties"]["method"]["enum"] != ["turn/start"]
    ]
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match="required protocol method"):
        verify_schema_bundle(schema)


def test_rejects_unknown_turn_item_before_provider_dispatch(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    notification_path = schema / "ServerNotification.json"
    notifications = _load(notification_path)
    notifications["definitions"]["ThreadItem"]["oneOf"].append(
        {"properties": {"type": {"enum": ["futureAction"]}}}
    )
    _write(notification_path, notifications)

    with pytest.raises(CodexSchemaError, match="unknown turn item"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("response", "field"),
    [
        ("CommandExecutionRequestApprovalResponse", "decision"),
        ("FileChangeRequestApprovalResponse", "decision"),
        ("McpServerElicitationRequestResponse", "action"),
    ],
)
def test_rejects_changed_action_denial_shape(tmp_path: Path, response: str, field: str) -> None:
    schema = _bundle(tmp_path)
    path = schema / f"{response}.json"
    document = _load(path)
    document["properties"][field] = {"type": "string", "enum": ["accept"]}
    _write(path, document)
    with pytest.raises(CodexSchemaError, match="cannot be declined"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("tag", "message"), [([], "invalid enum"), (["readWrite"], "turn sandbox policy")]
)
def test_sandbox_requires_a_read_only_variant(tmp_path: Path, tag: list[str], message: str) -> None:
    schema = _bundle(tmp_path)
    path = schema / "ClientRequest.json"
    document = _load(path)
    variant = document["definitions"]["SandboxPolicy"]["oneOf"][0]
    variant["properties"]["type"]["enum"] = tag
    _write(path, document)
    with pytest.raises(CodexSchemaError, match=message):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("method", "invalid variant"),
        ("item", "invalid variant"),
        ("phase", "final-answer"),
        ("phase-reference", "phase reference"),
        ("invalid-phase", "MessagePhase is invalid"),
    ],
)
def test_rejects_ambiguous_protocol_tags_and_message_phases(
    tmp_path: Path, change: str, message: str
) -> None:
    schema = _bundle(tmp_path)
    path = schema / "ServerNotification.json"
    document = _load(path)
    definitions = document["definitions"]
    agent = definitions["ThreadItem"]["oneOf"][0]["properties"]
    if change == "method":
        document["oneOf"][0]["properties"]["method"]["enum"] = ["first", "second"]
    elif change == "item":
        agent["type"]["enum"] = ["agentMessage", "commandExecution"]
    elif change == "invalid-phase":
        definitions["MessagePhase"] = None
    elif change == "phase":
        definitions["MessagePhase"]["enum"] = ["commentary"]
    else:
        agent["phase"]["anyOf"].append({"$ref": "#/definitions/ThreadItem"})
    _write(path, document)
    with pytest.raises(CodexSchemaError, match=message):
        verify_schema_bundle(schema)


@pytest.mark.parametrize("union", [False, True])
@pytest.mark.parametrize(
    "change",
    [None, "success", "content", "extra-required", "discriminant", "invalid-schema"],
)
def test_dynamic_tool_schema_accepts_the_exact_denial(
    tmp_path: Path, union: bool, change: str | None
) -> None:
    schema = _bundle(tmp_path)
    # Reduced from the 0.174.0 content/structured/error union. Older servers
    # expose the content-item object directly instead.
    content: dict[str, Any] = {
        "type": "object",
        "properties": {
            "contentItems": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"enum": ["inputText"]},
                        "text": {"type": "string"},
                    },
                    "required": ["type", "text"],
                },
            },
            "success": {"type": "boolean"},
        },
        "required": ["contentItems", "success"],
    }
    document: dict[str, Any] = content
    if union:
        document = {
            "anyOf": [
                {"$ref": "#/definitions/DynamicToolCallContentItems"},
                {"required": ["structuredContent", "success"]},
                {"required": ["errorMessage", "success"]},
            ],
            "definitions": {"DynamicToolCallContentItems": content},
            "oneOf": [
                {"required": ["contentItems"]},
                {"required": ["structuredContent"]},
                {"required": ["errorMessage"]},
            ],
        }
    properties = cast(dict[str, Any], content["properties"])
    if change == "success":
        properties["success"] = {"const": True}
    elif change == "content":
        properties["contentItems"]["items"]["properties"]["type"] = {"enum": ["inputImage"]}
    elif change == "extra-required":
        content["required"].append("newRequired")
    elif change == "discriminant":
        document["not"] = {"required": ["contentItems"]}
    elif change == "invalid-schema":
        properties["success"] = {"type": 123}
    _write(schema / "DynamicToolCallResponse.json", document)

    if change is None:
        assert len(verify_schema_bundle(schema)) == 64
    else:
        with pytest.raises(CodexSchemaError, match="dynamic tool"):
            verify_schema_bundle(schema)


@pytest.mark.parametrize("union", [False, True])
@pytest.mark.parametrize("fields", [[], ["contentItems"], ["success"]])
def test_dynamic_tool_response_requires_declared_denial_fields(
    tmp_path: Path, union: bool, fields: list[str]
) -> None:
    schema = _bundle(tmp_path)
    document: dict[str, Any] = {"properties": {field: {} for field in fields}}
    if union:
        document = {
            "anyOf": [{"$ref": "#/definitions/DynamicToolCallContentItems"}],
            "definitions": {"DynamicToolCallContentItems": document},
        }
    _write(schema / "DynamicToolCallResponse.json", document)
    with pytest.raises(CodexSchemaError, match="dynamic tool"):
        verify_schema_bundle(schema)


def test_dynamic_tool_union_requires_the_declared_content_branch(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    path = schema / "DynamicToolCallResponse.json"
    _write(
        path,
        {
            "anyOf": [{}],
            "definitions": {"DynamicToolCallContentItems": _load(path)},
        },
    )
    with pytest.raises(CodexSchemaError, match="dynamic tool content reference"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize("document_name", ["ClientRequest.json", "DynamicToolCallResponse.json"])
@pytest.mark.parametrize("dialect", [[], {}])
def test_schema_dialect_must_have_a_valid_type(
    tmp_path: Path, document_name: str, dialect: object
) -> None:
    schema = _bundle(tmp_path)
    path = schema / document_name
    document = _load(path)
    document["$schema"] = dialect
    _write(path, document)

    with pytest.raises(CodexSchemaError, match="schema is invalid"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize("response", [False, True])
@pytest.mark.parametrize(
    "reference",
    [
        "https://example.invalid/schema",
        "file:///private/schema",
        "#/definitions/Missing",
        "#/invalidSchema",
        "#",
    ],
)
def test_schema_references_are_local_resolvable_and_acyclic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bool, reference: str
) -> None:
    import urllib.request

    def reject_retrieval(*args: object, **kwargs: object) -> None:
        pytest.fail("schema verification attempted external retrieval")

    monkeypatch.setattr(urllib.request, "urlopen", reject_retrieval)
    schema = _bundle(tmp_path)
    if response:
        path = schema / "DynamicToolCallResponse.json"
        document = _load(path)
        document["$ref"] = reference
    else:
        path = schema / "ClientRequest.json"
        document = _load(path)
        document["definitions"]["ThreadStartParams"]["properties"]["cwd"] = {"$ref": reference}
        if reference == "#":
            document["$ref"] = reference
    document["invalidSchema"] = 7
    _write(path, document)

    with pytest.raises(CodexSchemaError, match="schema reference is unsupported"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("definition", "property_name"),
    [
        ("ThreadStartParams", "approvalPolicy"),
        ("ThreadStartParams", "approvalsReviewer"),
        ("ThreadStartParams", "sandbox"),
        ("TurnStartParams", "approvalPolicy"),
        ("TurnStartParams", "approvalsReviewer"),
        ("TurnStartParams", "sandboxPolicy"),
    ],
)
@pytest.mark.parametrize("shape", [{"type": "number"}, {"anyOf": [{"type": "null"}]}])
def test_rejects_changed_policy_parameter_shape(
    tmp_path: Path,
    definition: str,
    property_name: str,
    shape: dict[str, Any],
) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["definitions"][definition]["properties"][property_name] = shape
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match=property_name):
        verify_schema_bundle(schema)


def test_rejects_non_boolean_read_only_network_policy(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    read_only = client["definitions"]["SandboxPolicy"]["oneOf"][0]
    read_only["properties"]["networkAccess"] = {"type": "string"}
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match="turn sandbox policy"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("definition", "property_name", "replacement"),
    [
        ("InitializeParams", "clientInfo", {"type": "string"}),
        ("ThreadInjectItemsParams", "items", {"type": "string"}),
        ("ThreadInjectItemsParams", "threadId", {"type": "number"}),
        ("ThreadStartParams", "baseInstructions", {"type": "number"}),
        ("ThreadStartParams", "ephemeral", {"type": "string"}),
        ("ThreadStartParams", "model", {"type": "number"}),
        ("ThreadStartParams", "model", {"pattern": "^other$"}),
        (
            "ThreadStartParams",
            "model",
            {"oneOf": [{"type": "string"}, {"const": "model"}]},
        ),
        ("TurnStartParams", "effort", {"type": "number"}),
        ("TurnStartParams", "input", {"type": "string"}),
        ("TurnStartParams", "personality", {"type": "number"}),
        ("TurnStartParams", "threadId", {"type": "number"}),
    ],
)
def test_rejects_request_value_shape_changes(
    tmp_path: Path,
    definition: str,
    property_name: str,
    replacement: dict[str, Any],
) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["definitions"][definition]["properties"][property_name] = replacement
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match="request shape"):
        verify_schema_bundle(schema)


def test_rejects_nonempty_turn_input_requirement(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["definitions"]["TurnStartParams"]["properties"]["input"] = {
        "type": "array",
        "minItems": 1,
    }
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match="turn/start request shape"):
        verify_schema_bundle(schema)


@pytest.mark.parametrize(
    ("definition", "property_name"),
    [
        ("ThreadStartParams", "baseInstructions"),
        ("ThreadStartParams", "developerInstructions"),
        ("TurnStartParams", "effort"),
        ("TurnStartParams", "personality"),
        ("TurnStartParams", "toolOutput"),
    ],
)
def test_rejects_new_required_optional_request_field(
    tmp_path: Path,
    definition: str,
    property_name: str,
) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    client["definitions"][definition]["required"] = [property_name]
    _write(client_path, client)

    with pytest.raises(CodexSchemaError, match="request shape"):
        verify_schema_bundle(schema)


def test_unused_tool_output_api_is_not_required(tmp_path: Path) -> None:
    schema = _bundle(tmp_path)
    client_path = schema / "ClientRequest.json"
    client = _load(client_path)
    del client["definitions"]["TurnStartParams"]["properties"]["toolOutput"]
    _write(client_path, client)

    verify_schema_bundle(schema)


def test_rejects_missing_or_linked_schema_file(tmp_path: Path) -> None:
    missing = _bundle(tmp_path / "missing")
    (missing / "ServerRequest.json").unlink()
    with pytest.raises(CodexSchemaError, match="incomplete"):
        verify_schema_bundle(missing)

    linked = _bundle(tmp_path / "linked")
    target = linked / "ClientRequest.json"
    target.unlink()
    target.symlink_to(linked / "ServerRequest.json")
    with pytest.raises(CodexSchemaError, match="incomplete"):
        verify_schema_bundle(linked)


@pytest.mark.parametrize("replace_file", [True, False])
def test_rejects_replaced_or_truncated_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_file: bool
) -> None:
    schema = _bundle(tmp_path)
    target = schema / "ClientRequest.json"
    replacement = tmp_path / "replacement.json"
    if replace_file:
        replacement.write_bytes(target.read_bytes())
    original_open = Path.open

    def racing_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == target and args == ("rb",):
            if replace_file:
                replacement.replace(path)
            else:
                path.write_bytes(b"{}")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", racing_open)
    with pytest.raises(CodexSchemaError, match="incomplete"):
        verify_schema_bundle(schema)
