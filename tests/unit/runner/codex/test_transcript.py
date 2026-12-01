"""Validate serialized worker evidence without running a native worker."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping

import pytest

from ithrl.runner.codex.protocol import CodexProtocolError, ProtocolUsage
from ithrl.runner.codex.transcript import parse_transcript, physical_request_counts


def _receipt(kind: str, **changes: object) -> dict[str, object]:
    return {
        "kind": kind,
        "ordinal": 1,
        "count": 1,
        "status": 0,
        "request_bytes": 32,
        "response_bytes": 0,
        **changes,
    }


def _summary(**changes: object) -> dict[str, object]:
    return {
        "status": "completed",
        "error_code": None,
        "final_text": "fixture response",
        "model_returned": "fixture-model",
        "service_tier": None,
        "usage": {"input_tokens": 3, "output_tokens": 2, "cached_input_tokens": 1},
        "provider_acceptance": "accepted",
        "provider_calls_started": 1,
        "provider_calls_completed": 1,
        "actions_requested": 0,
        "actions_denied": 0,
        "behavior_output_observed": True,
        **changes,
    }


def _records(records: Iterable[Mapping[str, object]]) -> bytes:
    return "".join(json.dumps(record) + "\n" for record in records).encode()


def _completed() -> list[dict[str, object]]:
    return [
        _receipt("reserved", count=0),
        _receipt("started"),
        _receipt("completed", status=200, response_bytes=64),
        _receipt("closed", response_bytes=64),
    ]


def _transcript(receipts: list[dict[str, object]], **summary: object) -> bytes:
    return _records(
        [
            *({"kind": "provider", "value": receipt} for receipt in receipts),
            {"kind": "summary", "value": _summary(**summary)},
        ]
    )


def test_serialized_usage_and_receipts_roundtrip_without_native_execution() -> None:
    data = _transcript(_completed())
    outcome = parse_transcript(data)
    assert outcome.status == "completed"
    assert outcome.usage == ProtocolUsage(3, 2, 1)
    assert physical_request_counts(data) == (1, 1)


@pytest.mark.parametrize(
    "defect", ["shape", "duplicate-reservation", "failure-count", "rejection-status", "unknown"]
)
def test_invalid_receipt_shapes_and_order_cannot_establish_a_summary(
    defect: str,
) -> None:
    receipts = _completed()
    summary: dict[str, object] = {}
    if defect in {"failure-count", "rejection-status"}:
        summary = {"status": "error", "error_code": "fixture-error", "final_text": None}
        failure = (
            _receipt("failed", response_bytes=64)
            if defect == "failure-count"
            else _receipt("rejected", ordinal=0, status=429, response_bytes=64)
        )
        receipts.insert(-1, failure)
    # The closed, count-matched control must be accepted before changing one receipt.
    assert parse_transcript(_transcript(receipts, **summary)).status == summary.get(
        "status", "completed"
    )
    if defect == "shape":
        receipts[0]["unexpected"] = True
    elif defect == "duplicate-reservation":
        receipts.insert(1, receipts[0].copy())
    elif defect == "failure-count":
        receipts[-2]["count"] = 0
    elif defect == "rejection-status":
        receipts[-2]["status"] = 399
    else:
        receipts.insert(-1, _receipt("unknown", response_bytes=64))
    with pytest.raises(CodexProtocolError, match="summary or provider receipts are invalid"):
        parse_transcript(_transcript(receipts, **summary))


def test_native_activity_after_transport_closure_is_refused() -> None:
    records: list[dict[str, object]] = [
        {"kind": "provider", "value": receipt} for receipt in _completed()
    ]
    records.extend([{"kind": "server", "value": {}}, {"kind": "summary", "value": _summary()}])
    with pytest.raises(CodexProtocolError, match="summary or provider receipts are invalid"):
        parse_transcript(_records(records))


@pytest.mark.parametrize(
    "summary",
    [
        {"behavior_output_observed": 1},
        {"status": "unexpected"},
        {
            "status": "error",
            "error_code": "fixture-error",
            "final_text": None,
            "provider_acceptance": "unexpected",
        },
        {"usage": []},
        {"usage": {"input_tokens": 3, "output_tokens": 2}},
        {"model_returned": ""},
        {"actions_requested": True},
        {"actions_denied": -1},
    ],
)
def test_serialized_summary_rejects_invalid_types_without_exposing_content(
    summary: dict[str, object],
) -> None:
    with pytest.raises(CodexProtocolError) as refused:
        parse_transcript(_transcript(_completed(), **summary))
    assert refused.value.code == "transcript-summary"
    assert "fixture response" not in str(refused.value)
