"""Synthetic metadata shared by case workspace and source tests."""

from ithrl.case import CaptureFacts, CaseManifest, ProvenanceFacts, ReplayFacts

EXPERIMENT = """\
schema_version = 1
kind = "deterministic"

[oracle]
type = "tool-call"
name = "exec_command"
"""


def case_manifest() -> CaseManifest:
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
