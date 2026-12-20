from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.case import (
    CaptureFacts,
    CaseError,
    CaseEvidence,
    CaseExistsError,
    CaseFormatError,
    CaseManifest,
    CaseWorkspace,
    ProvenanceFacts,
    ReplayFacts,
    UnsafeCasePathError,
    case_digest,
)
from ithrl.case import storage as case_storage
from ithrl.case.evidence import validate_case_inputs
from ithrl.context import ContextGraph, ContextNode, MaterializationError, content_digest
from ithrl.experiment import SampledExperimentDefinition, parse_experiment_toml
from ithrl.mutation import MutationError, TextAppend, TextMutation

EXPERIMENT = """\
schema_version = 1
kind = "deterministic"

[oracle]
type = "tool-call"
name = "exec_command"
"""


def _manifest() -> CaseManifest:
    return CaseManifest(
        adapter="synthetic",
        adapter_version="0.1",
        captured_at="2026-09-01T12:00:00+02:00",
        provider="fake",
        endpoint="local",
        model_requested="deterministic",
        capture=CaptureFacts(request="provider-request", completeness="complete"),
        replay=ReplayFacts(state="self-contained", environment="local"),
        provenance=ProvenanceFacts(
            source="synthetic-fixture",
            inference_call_id="call-1",
            trace_schema="synthetic-v1",
        ),
    )


@pytest.mark.parametrize("request_context", [False, True])
def test_case_inputs_refuse_context_or_evidence_without_a_request(request_context: bool) -> None:
    manifest = _manifest().model_copy(
        update={"capture": CaptureFacts(request="unknown", completeness="partial")}
    )
    context = ContextGraph(nodes=_nodes(_request()) if request_context else ())
    message = (
        "request-backed context requires"
        if request_context
        else "requires request.json or decision.json"
    )
    with pytest.raises(CaseFormatError, match=message):
        validate_case_inputs(
            manifest=manifest, request=None, context=context, source_artifacts=(), decision=None
        )


def _request() -> dict[str, Any]:
    return {
        "model": "deterministic",
        "input": [
            {"id": "A", "content": "irrelevant"},
            {"id": "B", "type": "function_call", "name": "exec_command"},
            {"id": "C", "type": "function_call_output", "call_id": "B"},
        ],
    }


def _nodes(request: dict[str, Any]) -> tuple[ContextNode, ...]:
    return tuple(
        ContextNode(
            id=node_id,
            kind=str(item.get("type", "message")),
            path=f"/input/{index}",
            mutable=True,
            depends_on=("B",) if node_id == "C" else (),
            source="source/inference.json",
            digest=content_digest(item),
        )
        for index, (node_id, item) in enumerate(zip(("A", "B", "C"), request["input"], strict=True))
    )


def _create_case(path: Path) -> CaseWorkspace:
    request = _request()
    return CaseWorkspace.create(
        path,
        manifest=_manifest(),
        request=request,
        nodes=_nodes(request),
        default_experiment=EXPERIMENT,
    )


def test_capture_classification_matches_request_file_presence(tmp_path: Path) -> None:
    with pytest.raises(CaseFormatError, match="classification"):
        CaseWorkspace.create(
            tmp_path / "missing-request",
            manifest=_manifest(),
            request=None,
            nodes=(),
            default_experiment=EXPERIMENT,
        )

    logical = _manifest().model_copy(
        update={
            "harness": "fixture",
            "harness_version": "1",
            "source_schema": "fixture-jsonl",
            "capture": CaptureFacts(request="logical-session", completeness="complete"),
        }
    )
    with pytest.raises(CaseFormatError, match="classification"):
        CaseWorkspace.create(
            tmp_path / "unexpected-request",
            manifest=logical,
            request=_request(),
            nodes=_nodes(_request()),
            default_experiment=EXPERIMENT,
        )


def test_workspace_round_trip_and_defensive_request_copy(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")

    evidence = workspace.load()
    request_copy = evidence.request
    copied_input = request_copy["input"]
    assert isinstance(copied_input, list)
    copied_input.clear()

    assert evidence.request == _request()
    assert evidence.materialize({"B"})["input"] == [_request()["input"][0]]
    assert evidence.default_experiment == EXPERIMENT
    assert evidence.editable_tool_output_text() == ()
    assert evidence.tool_output_text_fields() == ()
    assert len(evidence.digest) == 64
    assert (workspace.root / ".gitignore").read_text() == "*\n!.gitignore\n"


def test_materialization_revalidates_replaced_context_nodes(tmp_path: Path) -> None:
    evidence = _create_case(tmp_path / "case").load()
    first, *rest = evidence.context.nodes
    evidence._context = evidence.context.model_copy(
        update={"nodes": (first.model_copy(update={"digest": "0" * 64}), *rest)}
    )
    with pytest.raises(MaterializationError, match="digest does not match"):
        evidence.materialize({"B"})


def test_workspace_writes_expected_schema_versions(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")

    assert "schema_version = 1" in (workspace.root / "case.toml").read_text()
    records = (workspace.root / "context.jsonl").read_text().splitlines()
    assert len(records) == 3
    assert all('"schema_version":1' in record for record in records)
    assert (workspace.root / "experiments/default.toml").read_text() == EXPERIMENT


@pytest.mark.parametrize(
    "operation", ["unchanged", "removal", "mutation", "late-failure", "invalid-mutation"]
)
def test_materialization_preserves_nested_evidence_and_identity(operation: str) -> None:
    request: dict[str, Any] = {
        "input": [
            {
                "role": "user",
                "content": [{"type": "input_text", "text": "original"}],
                "opaque": {"items": [1]},
            },
            {"role": "user", "content": "current"},
        ],
        "opaque": {"items": [2]},
    }
    nodes = tuple(
        ContextNode(
            id=f"ctx-{index}",
            kind="message",
            path=f"/input/{index}",
            mutable=True,
            source="fixture",
            digest=content_digest(item),
        )
        for index, item in enumerate(request["input"])
    )
    evidence = CaseEvidence(
        manifest=_manifest(),
        request=request,
        context=ContextGraph(nodes=nodes),
        default_experiment=EXPERIMENT,
    )
    preserved = evidence.request
    digest = evidence.digest
    request["opaque"]["items"].append(3)
    request["input"][0]["content"][0]["text"] = "changed source"
    edit = TextAppend(
        context_id="ctx-0",
        content_index=0,
        original_text_digest=content_digest("original"),
        text=" appended",
    )
    mutation = TextMutation(edits=(edit,))

    if operation == "invalid-mutation":
        # A forged model copy must be revalidated before applying any edit.
        mutation = mutation.model_copy(
            update={"edits": (edit, edit.model_copy(update={"context_id": "unknown"}))}
        )
        with pytest.raises(ValidationError, match="at most 1 item"):
            evidence.materialize(mutation=mutation)
    elif operation == "late-failure":
        # Exercise a valid-shaped refusal after the defensive request copy exists.
        mutation = TextMutation(edits=(edit.model_copy(update={"original_text_digest": "a" * 64}),))
        with pytest.raises(MutationError, match="original text digest"):
            evidence.materialize(mutation=mutation)
    else:
        result: Any = evidence.materialize(
            ("ctx-0",) if operation == "removal" else (),
            mutation=mutation if operation == "mutation" else None,
        )
        result["opaque"]["items"].append(4)
        if operation != "removal":
            result["input"][0]["opaque"]["items"].append(5)
            result["input"][0]["content"][0]["text"] = "changed candidate"

    assert evidence.request == preserved
    assert evidence.digest == digest
    assert [(item.context_id, item.original_text) for item in evidence.editable_text()] == [
        ("ctx-0", "original")
    ]


def test_materialization_consumes_removals_before_rejecting_combined_mutation(
    tmp_path: Path,
) -> None:
    evidence = _create_case(tmp_path / "case").load()
    consumed = []

    def removals():
        consumed.append("started")
        yield "unknown"
        consumed.append("finished")

    mutation = TextMutation(
        edits=(
            TextAppend(
                context_id="unknown",
                content_index=0,
                original_text_digest="a" * 64,
                text="append",
            ),
        )
    )
    with pytest.raises(MutationError, match="unchanged original context"):
        evidence.materialize(removals(), mutation=mutation)
    assert consumed == ["started", "finished"]


def test_case_digest_includes_context_node_order() -> None:
    request = _request()
    nodes = _nodes(request)

    assert case_digest(_manifest(), request, nodes) != case_digest(
        _manifest(), request, reversed(nodes)
    )


def test_create_refuses_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "case"
    _create_case(target)

    with pytest.raises(CaseExistsError, match="already exists"):
        _create_case(target)


@pytest.mark.parametrize(
    ("error", "expected"), [(FileExistsError, CaseExistsError), (PermissionError, CaseError)]
)
def test_create_handles_directory_failure_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError], expected: type[CaseError]
) -> None:
    target = tmp_path / "case"

    def fail(path: Path, *, mode: int) -> None:
        assert path == target
        raise error

    monkeypatch.setattr(Path, "mkdir", fail)
    with pytest.raises(expected) as refused:
        _create_case(target)
    assert isinstance(refused.value.__cause__, error)
    assert not target.exists()


def test_create_refuses_parent_traversal(tmp_path: Path) -> None:
    target = tmp_path / "parent" / ".." / "case"

    with pytest.raises(UnsafeCasePathError, match=r"cannot contain '\.\.'"):
        _create_case(target)


def test_prepare_destination_rejects_traversal_without_creating_parents(
    tmp_path: Path,
) -> None:
    parent = tmp_path / "not-created"

    with pytest.raises(UnsafeCasePathError, match=r"cannot contain '\.\.'"):
        CaseWorkspace.prepare_destination(parent / ".." / "case")

    assert not parent.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission contract")
def test_prepare_destination_creates_private_intermediate_parents(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = first / "second"
    target = second / "case"

    assert CaseWorkspace.prepare_destination(target) == target

    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    assert stat.S_IMODE(second.stat().st_mode) == 0o700
    assert not target.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission contract")
def test_prepare_destination_rejects_parent_writable_by_other_users(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)

    with pytest.raises(UnsafeCasePathError, match="writable by other users"):
        CaseWorkspace.prepare_destination(shared / "case")

    assert not (shared / "case").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_prepare_destination_rejects_symlinked_parent_without_writing(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeCasePathError, match="symlink"):
        CaseWorkspace.prepare_destination(alias / "created" / "case")

    assert tuple(outside.iterdir()) == ()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_workspace_refuses_symlink_root_and_entries(tmp_path: Path) -> None:
    real = tmp_path / "real"
    workspace = _create_case(real)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    with pytest.raises(UnsafeCasePathError, match="symlink"):
        CaseWorkspace.open(alias)

    request_path = workspace.root / "request.json"
    request_path.unlink()
    request_path.symlink_to(tmp_path / "outside.json")
    with pytest.raises(UnsafeCasePathError, match="regular file"):
        workspace.load()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_workspace_refuses_symlinked_experiments_directory(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")
    experiment = workspace.root / "experiments/default.toml"
    experiment.unlink()
    (workspace.root / "experiments").rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "default.toml").write_text(EXPERIMENT)
    (workspace.root / "experiments").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeCasePathError, match="symbolic link"):
        workspace.load()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_workspace_uses_private_permissions(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")

    assert stat.S_IMODE(workspace.root.stat().st_mode) == 0o700
    assert stat.S_IMODE((workspace.root / "experiments").stat().st_mode) == 0o700
    for path in (
        workspace.root / "case.toml",
        workspace.root / "request.json",
        workspace.root / "context.jsonl",
        workspace.root / "experiments/default.toml",
        workspace.root / ".gitignore",
    ):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission contract")
@pytest.mark.parametrize(
    ("relative", "mode", "message"),
    [
        (".", 0o755, "case directory must have mode 0700"),
        ("experiments", 0o755, "case directory must have mode 0700"),
        ("request.json", 0o644, "case file must have mode 0600"),
    ],
)
def test_workspace_refuses_insecure_existing_permissions(
    tmp_path: Path, relative: str, mode: int, message: str
) -> None:
    workspace = _create_case(tmp_path / "case")
    target = workspace.root if relative == "." else workspace.root / relative
    target.chmod(mode)

    with pytest.raises(UnsafeCasePathError, match=message):
        workspace.load()


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("schema_version = 3\n", "schema_version = 1"),
        ("schema_version = [", "not valid TOML"),
    ],
)
def test_workspace_rejects_invalid_experiment_before_writing(
    tmp_path: Path, source: str, message: str
) -> None:
    request = _request()

    with pytest.raises(CaseFormatError, match=message):
        CaseWorkspace.create(
            tmp_path / "case",
            manifest=_manifest(),
            request=request,
            nodes=_nodes(request),
            default_experiment=source,
        )
    assert not (tmp_path / "case").exists()


@pytest.mark.parametrize(
    "source",
    [
        "schema_version = [1, 2]\n",
        "schema_version = { value = 2 }\n",
        "schema_version = true\n",
        "schema_version = 2.0\n",
    ],
)
def test_workspace_rejects_noninteger_schema_versions(tmp_path: Path, source: str) -> None:
    request = _request()
    with pytest.raises(CaseFormatError, match="schema_version = 1"):
        CaseWorkspace.create(
            tmp_path / "case",
            manifest=_manifest(),
            request=request,
            nodes=_nodes(request),
            default_experiment=source,
        )
    assert not (tmp_path / "case").exists()


def test_workspace_loads_sampled_experiment(tmp_path: Path) -> None:
    request = _request()
    source = """\
schema_version = 1
kind = "sampled"

[target]
type = "final-response"
text_contains = "ready"

[oracle]
type = "structural"
protected_context_ids = []

[runner]
type = "codex"
required_capability_digest = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

[calibration]
role = "calibration"
required_valid = 1
minimum_matches = 1
max_attempts = 2
"""
    workspace = CaseWorkspace.create(
        tmp_path / "sampled-case",
        manifest=_manifest(),
        request=request,
        nodes=_nodes(request),
        default_experiment=source,
    )

    loaded = workspace.load()

    assert loaded.default_experiment == source
    assert isinstance(parse_experiment_toml(loaded.default_experiment), SampledExperimentDefinition)


@pytest.mark.parametrize(
    "source",
    [
        "schema_version = 1\n",
        'schema_version = 1\nkind = "unknown"\n',
        'schema_version = 1\nkind = ["sampled"]\n',
        'schema_version = 2\nkind = "sampled"\n',
    ],
)
def test_workspace_rejects_missing_kind_and_retired_versions(tmp_path: Path, source: str) -> None:
    request = _request()
    with pytest.raises(CaseFormatError):
        CaseWorkspace.create(
            tmp_path / "case",
            manifest=_manifest(),
            request=request,
            nodes=_nodes(request),
            default_experiment=source,
        )
    assert not (tmp_path / "case").exists()


@pytest.mark.parametrize(
    ("request_value", "message"),
    [
        ({"model": "fake", "input": ("not", "json")}, "unsupported JSON value type: tuple"),
        ({"model": "fake", 1: "not-json"}, "JSON objects must use string keys"),
        pytest.param(
            {"number": 10**sys.int_info.default_max_str_digits},
            "request is not valid JSON",
            marks=pytest.mark.skipif(
                not 0 < sys.get_int_max_str_digits() <= sys.int_info.default_max_str_digits,
                reason="integer conversion limit raised or disabled",
            ),
            id="integer-too-large-to-serialize",
        ),
    ],
)
def test_workspace_rejects_non_json_requests_before_writing(
    tmp_path: Path,
    request_value: dict[object, object],
    message: str,
) -> None:
    target = tmp_path / "case"

    with pytest.raises(CaseFormatError, match=message):
        CaseWorkspace.create(
            target,
            manifest=_manifest(),
            request=request_value,  # ty: ignore[invalid-argument-type]
            nodes=(),
            default_experiment=EXPERIMENT,
        )

    assert not target.exists()


def test_workspace_detects_tampered_request(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")
    request_path = workspace.root / "request.json"
    request_path.write_text('{"input": [], "model": "deterministic"}\n')

    with pytest.raises(CaseFormatError, match="invalid case workspace"):
        workspace.load()


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("context.jsonl", '{"schema_version":1,"id":"A","id":"B"}\n', "duplicate object key"),
        ("context.jsonl", "  \n", "blank record at line 1"),
        ("context.jsonl", "{}\n", "invalid context.jsonl record at line 1"),
        ("request.json", "[]", "must contain a JSON object"),
        ("request.json", "{", "invalid request.json"),
    ],
)
def test_workspace_rejects_malformed_evidence(
    tmp_path: Path, name: str, content: str, message: str
) -> None:
    workspace = _create_case(tmp_path / "case")
    (workspace.root / name).write_text(content, encoding="utf-8")
    with pytest.raises(CaseFormatError, match=message):
        workspace.load()


def test_workspace_rejects_oversized_request_before_creating_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(case_storage._CASE_FILE_LIMITS, "request.json", 32)
    with pytest.raises(CaseFormatError, match=r"request\.json exceeds the 32-byte limit"):
        _create_case(tmp_path / "case")
    assert not (tmp_path / "case").exists()


def test_workspace_stops_context_loading_at_the_record_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _create_case(tmp_path / "case")
    monkeypatch.setattr(case_storage, "MAX_CONTEXT_NODES", 2)

    with pytest.raises(CaseFormatError, match="context record limit"):
        workspace.load()


def test_workspace_stops_context_loading_at_the_line_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _create_case(tmp_path / "case")
    monkeypatch.setattr(case_storage, "_MAX_CONTEXT_RECORD_BYTES", 32)

    with pytest.raises(CaseFormatError, match="record at line 1 exceeds the byte limit"):
        workspace.load()


def test_workspace_rejects_oversized_context_record_before_creating_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "case"
    request = _request()
    monkeypatch.setattr(case_storage, "_MAX_CONTEXT_RECORD_BYTES", 32)

    with pytest.raises(CaseFormatError, match="record at line 1 exceeds the byte limit"):
        CaseWorkspace.create(
            target,
            manifest=_manifest(),
            request=request,
            nodes=_nodes(request),
            default_experiment=EXPERIMENT,
        )

    assert not target.exists()


def test_context_record_limit_excludes_the_jsonl_delimiter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _create_case(tmp_path / "case")
    path = workspace.root / "context.jsonl"
    record = path.read_text(encoding="utf-8").splitlines()[0]
    path.write_text(record + "\r\n", encoding="utf-8")
    monkeypatch.setattr(case_storage, "_MAX_CONTEXT_RECORD_BYTES", len(record.encode("utf-8")))

    assert len(workspace.load().context.nodes) == 1


def test_workspace_rejects_oversized_case_file_before_reading(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")
    request_path = workspace.root / "request.json"
    with request_path.open("wb") as stream:
        stream.truncate(64 * 1024 * 1024 + 1)

    with pytest.raises(CaseFormatError, match=r"request\.json exceeds the .*byte limit"):
        workspace.load()


def test_workspace_detects_weakened_gitignore(tmp_path: Path) -> None:
    workspace = _create_case(tmp_path / "case")
    (workspace.root / ".gitignore").write_text("*.key\n")

    with pytest.raises(CaseFormatError, match="deny-by-default"):
        workspace.load()


@pytest.mark.parametrize(
    "captured_at",
    [
        "2026-09-01 12:00:00+02:00",
        "2026-09-01T12:00:00+02",
        "2026-09-01T12:00:00+02:00:30",
        "2026-02-30T12:00:00Z",
    ],
)
def test_manifest_rejects_timestamps_outside_supported_rfc3339_grammar(
    captured_at: str,
) -> None:
    with pytest.raises(ValidationError, match="RFC 3339"):
        CaseManifest.model_validate({**_manifest().model_dump(), "captured_at": captured_at})


def test_manifest_accepts_supported_rfc3339_offsets_and_utc() -> None:
    for captured_at in (
        "2026-09-01T12:00:00+02:00",
        "2026-09-01T10:00:00Z",
        "2026-09-01T10:00:00.123456Z",
    ):
        manifest = CaseManifest.model_validate(
            {**_manifest().model_dump(), "captured_at": captured_at}
        )
        assert manifest.captured_at == captured_at


def test_manifest_scalars_preserve_toml_types_and_refuse_null() -> None:
    assert case_storage._toml_scalar(False) == "false"
    assert case_storage._toml_scalar("false") == '"false"'
    with pytest.raises(CaseFormatError, match="unsupported case manifest value"):
        case_storage._toml_scalar(None)


def test_manifest_rejects_unsupported_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        CaseManifest.model_validate({**_manifest().model_dump(), "schema_version": 2})
