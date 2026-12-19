from __future__ import annotations

import sys
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.context import (
    MAX_CONTEXT_NODES,
    MAX_DEPENDENCIES_PER_NODE,
    MAX_DEPENDENCY_DEPTH,
    ContextGraph,
    ContextGraphError,
    ContextNode,
    JsonObject,
    JsonScalar,
    MaterializationError,
    SourceRecordSelector,
    UnsafeRemovalError,
    content_digest,
    decode_pointer,
    stable_context_id,
    validate_json_limits,
)


def _source_node(node_id: str, line: int) -> ContextNode:
    selector = SourceRecordSelector(line=line, identity_key="ordinal", identity_value=line - 1)
    return ContextNode(
        id=node_id,
        kind="message",
        selector=selector,
        mutable=True,
        source="source/session.jsonl",
        digest="0" * 64,
    )


def _request() -> dict[str, Any]:
    return {
        "model": "test-model",
        "input": [
            {"id": "A", "role": "user", "content": "irrelevant history"},
            {
                "id": "B",
                "type": "function_call",
                "name": "exec_command",
                "arguments": "{}",
            },
            {"id": "C", "type": "function_call_output", "call_id": "B", "output": "ok"},
        ],
    }


def _node(
    request: dict[str, Any],
    node_id: str,
    index: int,
    *,
    depends_on: tuple[str, ...] = (),
    mutable: bool = True,
    protected: bool = False,
) -> ContextNode:
    value = request["input"][index]
    return ContextNode(
        id=node_id,
        kind=str(value.get("type", "message")),
        path=f"/input/{index}",
        mutable=mutable,
        protected=protected,
        depends_on=depends_on,
        source="source/inference.json",
        digest=content_digest(value),
    )


def _graph(request: dict[str, Any]) -> ContextGraph:
    return ContextGraph(
        nodes=(
            _node(request, "A", 0),
            _node(request, "B", 1),
            _node(request, "C", 2, depends_on=("B",)),
        )
    )


def test_dependency_closure_removes_dependants() -> None:
    request = _request()
    graph = _graph(request)

    assert graph.dependency_closure({"B"}) == frozenset({"B", "C"})
    assert graph.dependency_closure({"C"}) == frozenset({"C"})
    assert graph.materialize(request, {"B"})["input"] == [request["input"][0]]


def test_removal_owner_applies_to_indirect_dependencies_and_preserves_protection() -> None:
    request = _request()
    graph = _graph(request)
    owners = {"C": "A"}
    assert graph.dependency_closure({"B"}, removal_owners=owners) == {"A", "B", "C"}
    assert graph.dependency_closure({"B"}) == {"B", "C"}
    with pytest.raises(ContextGraphError, match="unknown removal owner"):
        graph.dependency_closure({"B"}, removal_owners={"C": "missing"})
    protected = ContextGraph(nodes=(_node(request, "A", 0, protected=True), *graph.nodes[1:]))
    with pytest.raises(UnsafeRemovalError):
        protected.dependency_closure({"B"}, removal_owners=owners)


def test_dependency_closure_refuses_unknown_node() -> None:
    graph = _graph(_request())

    with pytest.raises(ContextGraphError, match="unknown context node IDs: missing"):
        graph.dependency_closure({"missing"})


@pytest.mark.parametrize("deep", [False, True])
def test_graph_indexes_follow_copied_nodes_without_changing_serialization(deep: bool) -> None:
    graph = _graph(_request())
    serialized = graph.model_dump_json()
    assert graph.dependency_closure({"B"}) == frozenset({"B", "C"})
    assert graph.model_dump_json() == serialized
    assert graph == _graph(_request())
    assert graph.model_copy(deep=deep).dependency_closure({"B"}) == frozenset({"B", "C"})

    replacement = graph.model_copy(update={"nodes": (graph.nodes[0],)}, deep=deep)
    assert replacement.dependency_closure({"A"}) == frozenset({"A"})
    assert tuple(replacement.by_id) == ("A",)
    with pytest.raises(ContextGraphError, match="unknown context node IDs: B"):
        replacement.dependency_closure({"B"})
    assert graph.dependency_closure({"B"}) == frozenset({"B", "C"})


def test_graph_index_view_cannot_mutate_graph() -> None:
    graph = _graph(_request())
    with pytest.raises(TypeError):
        graph.by_id["B"] = graph.nodes[0]  # ty: ignore[invalid-assignment]
    assert graph.dependency_closure({"B"}) == frozenset({"B", "C"})


def test_indexed_closure_preserves_sorted_errors_and_unknown_precedence() -> None:
    request = _request()
    graph = ContextGraph(
        nodes=(
            _node(request, "A", 0, depends_on=("B",), mutable=False),
            _node(request, "B", 1),
            _node(request, "C", 2, depends_on=("B",), protected=True),
        )
    )
    for _ in range(2):
        with pytest.raises(
            ContextGraphError, match=r"^unknown context node IDs: missing-a, missing-z$"
        ):
            graph.dependency_closure(("missing-z", "B", "missing-a"))
        with pytest.raises(
            UnsafeRemovalError,
            match=r"^dependency closure reaches protected or frozen nodes: A, C$",
        ):
            graph.dependency_closure(("B",))


@pytest.mark.parametrize(
    ("mutable", "protected"),
    [(False, False), (True, True)],
)
def test_removal_refuses_frozen_or_protected_node(mutable: bool, protected: bool) -> None:
    request = _request()
    graph = ContextGraph(
        nodes=(
            _node(request, "B", 1),
            _node(
                request,
                "C",
                2,
                depends_on=("B",),
                mutable=mutable,
                protected=protected,
            ),
        )
    )

    with pytest.raises(UnsafeRemovalError, match="C"):
        graph.dependency_closure({"B"})


def test_graph_rejects_cycle() -> None:
    request = _request()

    with pytest.raises(ValidationError, match="dependency cycle"):
        ContextGraph(
            nodes=(
                _node(request, "B", 1, depends_on=("C",)),
                _node(request, "C", 2, depends_on=("B",)),
            )
        )


def test_graph_rejects_unknown_dependency() -> None:
    request = _request()

    with pytest.raises(ValidationError, match="unknown dependencies: missing"):
        ContextGraph(nodes=(_node(request, "B", 1, depends_on=("missing",)),))


def test_graph_rejects_duplicate_ids_and_pointers() -> None:
    request = _request()
    node = _node(request, "A", 0)

    with pytest.raises(ValidationError, match="duplicate context node ID"):
        ContextGraph(nodes=(node, node.model_copy(update={"path": "/input/1"})))
    with pytest.raises(ValidationError, match="duplicate context node path"):
        ContextGraph(nodes=(node, node.model_copy(update={"id": "other"})))


def test_graph_requires_ordered_unique_source_records() -> None:
    with pytest.raises(ValidationError, match="source record order"):
        ContextGraph(nodes=(_source_node("later", 2), _source_node("earlier", 1)))
    with pytest.raises(ValidationError, match="source record order"):
        ContextGraph(nodes=(_source_node("first", 1), _source_node("again", 1)))


def test_source_backed_removal_requires_a_harness_runner() -> None:
    graph = ContextGraph(nodes=(_source_node("source-item", 1),))

    with pytest.raises(MaterializationError, match="compatible harness runner"):
        graph.materialize({"input": []}, {"source-item"})


def test_graph_rejects_overlapping_node_paths() -> None:
    request = _request()
    parent = _node(request, "A", 0)
    child = ContextNode(
        id="A-content",
        kind="content",
        path="/input/0/content",
        mutable=True,
        source="source/inference.json",
        digest=content_digest("irrelevant history"),
    )

    with pytest.raises(ValidationError, match="context node paths overlap"):
        ContextGraph(nodes=(child, parent))


def test_graph_reports_overlapping_paths_before_unknown_dependencies() -> None:
    request = _request()
    parent = _node(request, "A", 0)
    child = ContextNode(
        id="A-content",
        kind="content",
        path="/input/0/content",
        mutable=True,
        depends_on=("missing",),
        source="source/inference.json",
        digest=content_digest("irrelevant history"),
    )

    with pytest.raises(ValidationError, match="context node paths overlap"):
        ContextGraph(nodes=(parent, child))


@pytest.mark.parametrize("path", ["input/0", "/input/~2", "/input/~"])
def test_node_rejects_invalid_json_pointer(path: str) -> None:
    with pytest.raises(ValidationError, match="invalid RFC 6901"):
        ContextNode(
            id="A",
            kind="message",
            path=path,
            mutable=True,
            source="source/inference.json",
            digest="0" * 64,
        )


def test_node_rejects_the_request_root_before_pointer_validation() -> None:
    payload = _node(_request(), "A", 0).model_dump()
    payload["path"] = ""

    with pytest.raises(ValidationError, match="at least 1 character"):
        ContextNode.model_validate(payload)


def test_node_requires_request_path_or_source_selector() -> None:
    with pytest.raises(ValidationError, match="request path or source selector"):
        ContextNode(
            id="A",
            kind="message",
            mutable=True,
            source="source/session.jsonl",
            digest="0" * 64,
        )


def test_node_cannot_mix_request_path_and_source_selector() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        ContextNode(
            id="A",
            kind="message",
            path="/input/0",
            selector=SourceRecordSelector(
                line=1,
                identity_key="ordinal",
                identity_value=0,
            ),
            mutable=True,
            source="source/session.jsonl",
            digest="0" * 64,
        )


@pytest.mark.parametrize("identity", [{"identity_key": "ordinal"}, {"identity_value": 0}])
def test_source_selector_requires_complete_identity(identity: dict[str, str | int]) -> None:
    with pytest.raises(ValidationError, match="key and value must be set together"):
        SourceRecordSelector.model_validate({"line": 1, **identity})


def test_source_node_accepts_explicit_absent_request_path() -> None:
    node = ContextNode(
        id="source-item",
        kind="message",
        path=None,
        selector=SourceRecordSelector(line=1),
        mutable=True,
        source="source/session.jsonl",
        digest="0" * 64,
    )

    assert node.path is None
    assert node.selector == SourceRecordSelector(line=1)
    assert ContextGraph(nodes=(node,)).materialize({"input": []}) == {"input": []}


@pytest.mark.parametrize(
    ("dependencies", "message"),
    [(("B", "B"), "duplicate node IDs"), (("A",), "cannot depend on itself")],
)
def test_node_rejects_duplicate_and_self_dependencies(
    dependencies: tuple[str, ...], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _node(_request(), "A", 0, depends_on=dependencies)


@pytest.mark.parametrize("source", ["../trace.json", "source/../trace.json", "/trace.json", "a//b"])
def test_node_rejects_unsafe_source(source: str) -> None:
    with pytest.raises(ValidationError, match="safe relative path"):
        ContextNode(
            id="A",
            kind="message",
            path="/input/0",
            mutable=True,
            source=source,
            digest="0" * 64,
        )


def test_node_rejects_nonportable_source_separator() -> None:
    with pytest.raises(ValidationError, match="portable POSIX path separators"):
        ContextNode.model_validate(
            {**_source_node("source-item", 1).model_dump(), "source": "source\\session.jsonl"}
        )


def test_json_pointer_root_decodes_without_tokens() -> None:
    assert decode_pointer("") == ()


def test_unchanged_materialization_is_equal_but_independent() -> None:
    request = _request()
    result = _graph(request).materialize(request)

    assert result == request
    assert result is not request
    assert result["input"] is not request["input"]


def test_materialization_uses_original_list_indices() -> None:
    request = _request()
    graph = _graph(request)

    result = graph.materialize(request, {"A", "C"})

    result_input = result["input"]
    assert isinstance(result_input, list)
    assert [item["id"] for item in result_input if isinstance(item, dict)] == ["B"]


@pytest.mark.parametrize("retained", [None, False, True, 0, 1, 1.5, ""])
def test_materialization_preserves_json_scalars_when_removing_siblings(
    retained: JsonScalar,
) -> None:
    request: JsonObject = {
        "object": {"remove": "discard", "keep": retained},
        "array": ["discard", retained],
    }
    graph = ContextGraph(
        nodes=tuple(
            ContextNode(
                id=node_id,
                kind="field",
                path=path,
                mutable=True,
                source="request.json",
                digest=content_digest("discard"),
            )
            for node_id, path in (("field", "/object/remove"), ("item", "/array/0"))
        )
    )

    assert graph.materialize(request, {"field", "item"}) == {
        "object": {"keep": retained},
        "array": [retained],
    }
    assert request == {
        "object": {"remove": "discard", "keep": retained},
        "array": ["discard", retained],
    }


@pytest.mark.parametrize("remove", [False, True])
def test_materialization_keeps_nested_retained_data_independent(remove: bool) -> None:
    shared = {"values": [{"name": "original"}]}
    request: dict[str, Any] = {
        "input": [{"remove": "discard", "keep": shared}, {"content": [shared]}],
        "metadata": shared,
    }
    graph = ContextGraph(
        nodes=(
            ContextNode(
                id="discard",
                kind="field",
                path="/input/0/remove",
                mutable=True,
                source="request.json",
                digest=content_digest("discard"),
            ),
        )
    )

    result: Any = graph.materialize(request, {"discard"} if remove else ())

    assert list(result) == list(request)
    assert list(result["input"][0]) == (["keep"] if remove else ["remove", "keep"])
    assert request["input"][0]["remove"] == "discard"
    result["input"][0]["keep"]["values"][0]["name"] = "candidate"
    assert shared == {"values": [{"name": "original"}]}
    shared["values"].append({"name": "source"})
    assert len(result["input"][0]["keep"]["values"]) == 1
    assert len(result["input"][1]["content"][0]["values"]) == 1
    assert len(result["metadata"]["values"]) == 1


def test_materialization_supports_escaped_object_keys() -> None:
    request: dict[str, Any] = {"a/b": {"~key": "remove", "keep": True}}
    node = ContextNode(
        id="escaped",
        kind="field",
        path="/a~1b/~0key",
        mutable=True,
        source="source/inference.json",
        digest=content_digest("remove"),
    )

    assert ContextGraph(nodes=(node,)).materialize(request, {"escaped"}) == {"a/b": {"keep": True}}


def test_materialization_rejects_stale_pointer_or_digest() -> None:
    request = _request()
    graph = _graph(request)
    changed = _request()
    changed["input"][1]["name"] = "other"

    with pytest.raises(MaterializationError, match="digest does not match"):
        graph.materialize(changed, {"B"})
    with pytest.raises(MaterializationError, match="does not exist"):
        graph.materialize({"model": "test-model", "input": []}, {"B"})


def test_materialization_refuses_a_non_object_request_root() -> None:
    request: Any = ["remove", "keep"]
    graph = ContextGraph(
        nodes=(
            ContextNode(
                id="item",
                kind="field",
                path="/0",
                mutable=True,
                source="request.json",
                digest=content_digest("remove"),
            ),
        )
    )

    with pytest.raises(MaterializationError, match="cannot remove the request root"):
        graph.materialize(request, {"item"})
    assert request == ["remove", "keep"]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/missing", "does not exist"),
        ("/model/child", "traverses a scalar"),
        ("/input/00", "non-canonical list index"),
        ("/input/-1", "non-canonical list index"),
        ("/input/\u0661", "non-canonical list index"),
        ("/input/-", "non-canonical list index"),
        ("/input/", "non-canonical list index"),
    ],
)
def test_request_validation_rejects_unresolvable_json_pointer(path: str, message: str) -> None:
    node = ContextNode(
        id="invalid-location",
        kind="message",
        path=path,
        mutable=True,
        source="source/inference.json",
        digest="0" * 64,
    )

    with pytest.raises(MaterializationError, match=message):
        ContextGraph(nodes=(node,)).validate_request(_request())


def test_content_digest_and_stable_id_are_deterministic() -> None:
    first = {"b": [2, 3], "a": 1}
    second = {"a": 1, "b": [2, 3]}

    assert content_digest(first) == content_digest(second)
    digest = content_digest(first)
    assert stable_context_id(path="/input/0", kind="message", digest=digest) == stable_context_id(
        path="/input/0", kind="message", digest=digest
    )


def test_content_digest_wraps_the_integer_serialization_limit() -> None:
    previous = sys.get_int_max_str_digits()
    limit = sys.int_info.str_digits_check_threshold
    try:
        sys.set_int_max_str_digits(limit)
        value = 10**limit
        assert validate_json_limits(value) == 0
        with pytest.raises(ValueError, match=r"^value is not canonical JSON$"):
            content_digest(value)
    finally:
        sys.set_int_max_str_digits(previous)


def test_context_graph_resource_limits_are_enforced() -> None:
    def node(index: int, *, depends_on: tuple[str, ...] = ()) -> ContextNode:
        return ContextNode(
            id=f"ctx-{index}",
            kind="message",
            path=f"/input/{index}",
            mutable=True,
            depends_on=depends_on,
            source="request.json",
            digest="0" * 64,
        )

    with pytest.raises(ValidationError, match="at most"):
        ContextGraph(nodes=tuple(node(index) for index in range(MAX_CONTEXT_NODES + 1)))

    with pytest.raises(ValidationError, match="at most"):
        node(0, depends_on=tuple(f"ctx-{index}" for index in range(MAX_DEPENDENCIES_PER_NODE + 1)))

    chain = tuple(
        node(index, depends_on=(f"ctx-{index - 1}",) if index else ())
        for index in range(MAX_DEPENDENCY_DEPTH + 1)
    )
    with pytest.raises(ValidationError, match="dependency depth exceeds"):
        ContextGraph(nodes=chain)


def test_json_nesting_limit_is_enforced() -> None:
    value: list[object] = []
    current = value
    for _ in range(130):
        child: list[object] = []
        current.append(child)
        current = child

    with pytest.raises(ValueError, match="JSON nesting exceeds"):
        validate_json_limits(value)


@pytest.mark.parametrize("leaf", [None, True, 1, 0.5, "ok", [], {}])
def test_json_depth_counts_edges_to_scalars_and_empty_containers(leaf: object) -> None:
    value = {"items": [leaf]}
    assert validate_json_limits(value, max_depth=2) == 2
    with pytest.raises(ValueError, match="JSON nesting exceeds"):
        validate_json_limits(value, max_depth=1)


@pytest.mark.parametrize("value", [{"items": [1, 2]}, [{"item": 1}, 2]])
@pytest.mark.parametrize("limit", [3, 2], ids=["at-limit", "one-beyond"])
def test_json_item_limit_counts_object_entries_and_array_elements(
    value: object, limit: int
) -> None:
    if limit == 3:
        assert validate_json_limits(value, max_items=limit) == 3
    else:
        with pytest.raises(ValueError, match="JSON structure exceeds the 2-item limit"):
            validate_json_limits(value, max_items=limit)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"items": (1, 2)}, "unsupported JSON value type: tuple"),
        ({1: "value"}, "JSON objects must use string keys"),
        ({"value": float("nan")}, "JSON numbers must be finite"),
    ],
)
def test_json_validation_rejects_non_json_python_values(
    value: object,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_json_limits(value)
