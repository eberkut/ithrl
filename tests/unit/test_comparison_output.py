"""Comparison reports omit unsafe identities and expose distinct time ceilings."""

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from ithrl.cli.comparison_output import (
    ComparisonOutput,
    ContextReport,
    render_comparison,
    safe_display_identifier,
)
from ithrl.cli.output import OutputFormat
from ithrl.comparison.contracts import ComparisonLimits
from ithrl.context import content_digest
from ithrl.execution import ExecutionPlanMetadata, ResourceLimits, SafetyPolicyDeclarations
from ithrl.mutation import TextAppend, TextMutation
from ithrl.runner import Candidate
from ithrl.text_sections import TEXT_SECTION_POLICY_DIGEST, TextSectionRemoval
from native_support.comparison import _tool_output_text_fixture


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("provider/model-1.0:default", "provider/model-1.0:default"),
        ("local model", None),
        ("model\nprivate", None),
        ("", None),
        ("m" * 257, None),
    ],
)
def test_display_identifier_omits_unsafe_values(value: str | None, expected: str | None) -> None:
    assert safe_display_identifier(value) == expected


def test_human_report_distinguishes_planned_time_from_configured_allowance() -> None:
    output = StringIO()
    report = ComparisonOutput(
        status="ready",
        planned_wall_time_seconds=44,
        limits=ComparisonLimits(
            max_provider_calls=0,
            max_wall_time_seconds=120,
            attempt_timeout_seconds=1,
        ),
    )
    render_comparison(report, OutputFormat.HUMAN, target=Console(file=output, width=120))
    assert "planned wall time        44s" in output.getvalue()
    assert "wall-time ceiling        120s" in output.getvalue()


@pytest.mark.parametrize("reasoning_omitted", [False, True])
def test_human_report_discloses_historical_reasoning_omission(reasoning_omitted: bool) -> None:
    metadata = ExecutionPlanMetadata(
        plan_content_digest="a" * 64,
        capability_digest="b" * 64,
        safety_policy_digest="c" * 64,
        capture_type="reconstructed",
        candidate_materialization="source-backed",
        reconstruction_method="offline-fixture-v1",
        declared_policy=SafetyPolicyDeclarations(),
        resource_limits=ResourceLimits(),
        reasoning_omitted=reasoning_omitted,
    )
    output = StringIO()
    render_comparison(
        ComparisonOutput(status="ready", execution_metadata=metadata),
        OutputFormat.HUMAN,
        target=Console(file=output, width=120),
    )
    rendered = output.getvalue()
    assert "reconstruction           offline-fixture-v1" in rendered
    assert (
        "  historical reasoning     omitted from both inputs\n" in rendered
    ) is reasoning_omitted


@pytest.mark.parametrize("operation", ["append", "remove-sections"])
def test_human_report_describes_text_edits_without_printing_source(operation: str) -> None:
    edit = (
        TextAppend(
            context_id="prior",
            content_index=0,
            original_text_digest=content_digest("original text"),
            text="é",
        )
        if operation == "append"
        else TextSectionRemoval(
            context_id="prior",
            content_index=0,
            original_text_digest=content_digest("original text"),
            policy_digest=TEXT_SECTION_POLICY_DIGEST,
            section_ids=("section-" + "a" * 64,),
        )
    )
    candidate = Candidate(
        case_digest="a" * 64,
        execution_plan_digest="b" * 64,
        materialization="exact-request",
        retained_context_ids=("prior",),
        removed_context_ids=(),
        mutation=TextMutation(edits=(edit,)),
    )
    report = ComparisonOutput(
        status="ready", candidate_context=ContextReport.from_candidate(candidate)
    )
    output = StringIO()
    render_comparison(report, OutputFormat.HUMAN, target=Console(file=output, width=120))
    rendered = output.getvalue()
    assert "field prior/0" in rendered
    assert ("appended bytes: 2" if operation == "append" else "removed sections:") in rendered
    assert "é" not in rendered


@pytest.mark.parametrize("show_text", [False, True])
def test_human_tool_output_report_prints_bounded_retained_text_only_when_requested(
    tmp_path: Path, show_text: bool
) -> None:
    fixture = _tool_output_text_fixture(tmp_path)
    context = ContextReport.from_candidate(
        fixture.admission.binding.candidate,
        case_evidence=fixture.evidence,
        show_text=show_text,
        max_text_bytes=12,
    )
    report = ComparisonOutput(status="ready", candidate_context=context)
    output = StringIO()
    render_comparison(report, OutputFormat.HUMAN, target=Console(file=output, width=160))
    rendered = output.getvalue()
    assert "source codepoints:" in rendered
    assert ("private retained tool output text:" in rendered) is show_text
    assert ("truncated: True" in rendered) is show_text
    assert ("Keep é🙂." in rendered) is show_text
    if show_text:
        assert "    private retained tool output text: Keep é🙂.\n" in rendered
        assert "displayed text bytes: 12; truncated: True" in rendered
    assert "Retain diagnostics." not in rendered
    assert "DELETE-ME" not in rendered
    assert fixture.runner.attempts == []
