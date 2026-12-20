from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest
import typer
from pydantic import ValidationError

import ithrl.cli.output as output_module
from ithrl.cli.output import (
    CommandOutput,
    ErrorOutput,
    ExitCode,
    OutputFormat,
    SampledErrorOutput,
    SampledOutput,
    fail_sampled,
    render,
    render_sampled,
    render_sampled_error,
)


def _report(**overrides: object) -> SampledOutput:
    values: dict[str, object] = {
        "status": "incomplete",
        "plan_digest": "a" * 64,
        "capability_digest": "b" * 64,
        "harness": "codex",
        "harness_version": "1.2.3",
        "target": "final-response",
        "controlled_surface": "ephemeral-thread-v1",
        "safety_policy_digest": "c" * 64,
        "max_attempts": 4,
        "max_provider_calls": 2,
        "max_runner_seconds": 60,
        "max_tokens": None,
        "provider_call_accounting": "started-unknown",
    }
    values.update(overrides)
    return SampledOutput.model_validate(values)


def test_sampled_json_is_versioned_and_keeps_unknown_bounds_and_calls_null(
    capsys: pytest.CaptureFixture[str],
) -> None:
    render_sampled(_report(), OutputFormat.JSON)

    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["kind"] == "sampled"
    assert payload["max_tokens"] is None
    assert payload["provider_calls"] is None
    assert payload["provider_call_accounting"] == "started-unknown"


def test_sampled_human_does_not_claim_zero_calls_after_execution_starts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    render_sampled(_report(), OutputFormat.HUMAN)

    output = capsys.readouterr().out
    assert "provider calls  unknown (execution started)" in output
    assert "provider calls  0" not in output
    assert "token bound     unknown" in output


def test_sampled_human_reports_zero_calls_only_before_execution(
    capsys: pytest.CaptureFixture[str],
) -> None:
    render_sampled(
        _report(status="ready", provider_call_accounting="not-started", provider_calls=0),
        OutputFormat.HUMAN,
    )

    assert "provider calls  0 (execution did not start)" in capsys.readouterr().out


def test_sampled_human_preserves_execution_identity_and_declared_limits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    render_sampled(
        _report(
            decision_digest="d" * 64,
            deviations=("captured-context-reconstructed",),
            max_wall_time_seconds=75,
        ),
        OutputFormat.HUMAN,
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "decision digest " + "d" * 64 in " ".join(captured.out.split())
    lines = captured.out.splitlines()
    assert "  deviation       captured-context-reconstructed" in lines
    assert "  runner bound    60s" in lines
    assert "  command limit   75s" in lines


@pytest.mark.parametrize(
    ("command", "status", "heading"),
    [("extract", "case-created", "Case created"), ("shrink", "ready", "Execution plan is valid")],
)
def test_minimal_deterministic_human_reports_omit_unavailable_details(
    capsys: pytest.CaptureFixture[str], command: str, status: str, heading: str
) -> None:
    report = CommandOutput.model_validate(
        {
            "command": command,
            "status": status,
            "case_path": "/private/case",
            "case_digest": "a" * 64,
            "original_context_count": 0,
            "retained_context_count": 0,
        }
    )
    render(report, OutputFormat.HUMAN)
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines()[0] == heading
    assert "None" not in captured.out
    assert "No network requests or provider calls. No actions executed." in captured.out


def test_sampled_error_without_probe_has_content_safe_defaults(
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = SampledErrorOutput(status="refused", exit_code=3, error_code="unsafe-action-category")
    render_sampled_error(error, OutputFormat.JSON)

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "command": "shrink",
        "diagnostic_path": None,
        "error_code": "unsafe-action-category",
        "exit_code": 3,
        "harness_started": None,
        "kind": "sampled",
        "next_action": None,
        "probe_exit_code": None,
        "probe_reason": None,
        "probe_stage": None,
        "provider_call_accounting": "started-unknown",
        "provider_calls": None,
        "schema_version": 1,
        "status": "refused",
    }
    assert "message" not in payload
    with pytest.raises(ValidationError):
        SampledOutput.model_validate(
            {
                **_report().model_dump(),
                "endpoint": "https://user:secret@example.invalid/api?token=x",
            }
        )


@pytest.mark.parametrize(
    ("changes"),
    [
        {"provider_call_accounting": "not-started", "provider_calls": 1},
        {"provider_call_accounting": "not-started", "provider_calls": None},
        {"provider_call_accounting": "started-unknown", "provider_calls": 1},
        {"provider_call_accounting": "accounted", "provider_calls": None},
        {"provider_call_accounting": "accounted", "provider_calls": 3},
        {"attempts_used": 5},
        {"status": "ready", "provider_call_accounting": "started-unknown"},
    ],
)
def test_sampled_output_rejects_contradictory_accounting(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _report(**changes)


@pytest.mark.parametrize(
    ("valid", "invalid", "message"),
    [
        (
            {"provider_call_accounting": "not-started", "provider_calls": 0, "attempts_used": 0},
            {"attempts_used": 1},
            "an unstarted run cannot report completed work",
        ),
        (
            {"required_valid": 4},
            {"required_valid": 5},
            "required valid samples exceed the attempt bound",
        ),
        (
            {"required_valid": 2, "minimum_matches": 2},
            {"minimum_matches": 3},
            "match threshold exceeds required valid samples",
        ),
    ],
)
def test_sampled_output_checks_exact_work_and_sample_boundaries(
    valid: dict[str, object], invalid: dict[str, object], message: str
) -> None:
    _report(**valid)
    with pytest.raises(ValidationError, match=message):
        _report(**{**valid, **invalid})


@pytest.mark.parametrize("harness_started", [False, True])
def test_human_budget_refusal_distinguishes_local_probe_from_model_execution(
    capsys: pytest.CaptureFixture[str], harness_started: bool
) -> None:
    error = SampledErrorOutput(
        status="refused",
        exit_code=ExitCode.BUDGET,
        error_code="sampling-budget-too-small",
        harness_started=harness_started,
        provider_call_accounting="not-started",
        provider_calls=0,
        minimum_provider_calls=6,
        minimum_wall_time_seconds=30,
    )
    render_sampled_error(error, OutputFormat.HUMAN)
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    probe = "started" if harness_started else "not started"
    assert f"Local harness probe: {probe}." in lines
    assert "Provider calls: 0 (model execution did not start)." in lines
    assert "Required minimum provider-call budget: 6." in lines
    assert (
        "Required minimum runner-time allowance: 30 seconds; local overhead is additional."
        in " ".join(captured.err.split())
    )


def test_human_execution_error_keeps_provider_calls_unknown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    render_sampled_error(
        SampledErrorOutput(
            status="incomplete",
            exit_code=ExitCode.INCONCLUSIVE,
            error_code="calibration-incomplete",
            harness_started=True,
        ),
        OutputFormat.HUMAN,
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Provider calls: unknown (execution may have started)." in captured.err.splitlines()
    assert "Provider calls: 0" not in captured.err


@pytest.mark.parametrize(
    ("error_code", "remedy"),
    [
        ("original-workspace-required", "--original-workspace"),
        ("runtime-unavailable", "required isolation runtime"),
        ("codex-authentication-unavailable", "without adding credentials to the case"),
        ("copilot-authentication-unavailable", "without adding credentials to the case"),
        ("input-token-limit-unenforceable", "--max-input-tokens"),
        ("provider-call-budget-too-small", "reduce --max-attempts"),
        ("runner-evidence-mismatch", "harness profile compatible with this case"),
        ("observation-store-unavailable", "--observation-store"),
    ],
)
def test_sampled_refusal_gives_a_specific_content_safe_remedy(
    capsys: pytest.CaptureFixture[str], error_code: str, remedy: str
) -> None:
    with pytest.raises(typer.Exit) as refused:
        fail_sampled(
            error_code=error_code,
            code=ExitCode.UNSUPPORTED,
            output_format=OutputFormat.JSON,
            status="refused",
            provider_call_accounting="not-started",
        )
    assert refused.value.exit_code == ExitCode.UNSUPPORTED
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["error_code"] == error_code
    assert remedy in payload["next_action"]
    assert payload["provider_calls"] == 0


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("alternatives", "alternatives-error"),
        ("interaction", "interaction-error"),
        ("ablate", "ablation-error"),
    ],
)
def test_interrupted_recovery_never_asserts_zero_calls(
    command: output_module.BoundaryCommand,
    kind: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    @output_module.command_boundary(command)
    def recover(*, output_format: OutputFormat) -> None:
        raise asyncio.CancelledError("PRIVATE-DETAIL")

    with pytest.raises(typer.Exit) as stopped:
        recover(output_format=OutputFormat.JSON)
    assert stopped.value.exit_code == ExitCode.CANCELLED
    captured = capsys.readouterr()
    assert "PRIVATE-DETAIL" not in captured.out
    report = json.loads(captured.out)
    assert report["kind"] == kind
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "unknown"
    assert report.get("provider_calls") is None


@pytest.mark.parametrize(
    "failure", [OSError("closed output"), KeyboardInterrupt(), asyncio.CancelledError()]
)
def test_failed_error_publication_preserves_the_sampled_exit_and_unknown_calls(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    render = Mock(side_effect=failure)
    monkeypatch.setattr(output_module, "render_sampled_error", render)
    with pytest.raises(typer.Exit) as refused:
        fail_sampled(
            error_code="calibration-incomplete",
            code=ExitCode.INCONCLUSIVE,
            output_format=OutputFormat.HUMAN,
            status="incomplete",
            harness_started=True,
        )
    assert refused.value.exit_code == ExitCode.INCONCLUSIVE
    render.assert_called_once()
    report = render.call_args.args[0]
    assert report.provider_call_accounting == "started-unknown"
    assert report.provider_calls is None
    assert report.harness_started is True


@pytest.mark.parametrize(
    ("accounting", "calls"),
    [("not-started", None), ("not-started", 1), ("started-unknown", 0)],
)
def test_sampled_error_rejects_contradictory_accounting(accounting: str, calls: int | None) -> None:
    with pytest.raises(ValidationError):
        SampledErrorOutput.model_validate(
            {
                "status": "refused",
                "exit_code": 3,
                "error_code": "unsafe-action-category",
                "provider_call_accounting": accounting,
                "provider_calls": calls,
            }
        )


@pytest.mark.parametrize(
    "variant", ["deterministic-result", "deterministic-error", "sampled-result", "sampled-error"]
)
def test_output_variants_use_one_schema_and_explicit_kinds(variant: str) -> None:
    if variant == "deterministic-result":
        report = CommandOutput(command="shrink", status="ready", case_path="case", case_digest="a")
    elif variant == "deterministic-error":
        report = ErrorOutput(
            command="shrink", exit_code=2, error_code="invalid-input", message="Invalid input."
        )
    elif variant == "sampled-result":
        report = _report()
    else:
        report = SampledErrorOutput(status="incomplete", exit_code=4, error_code="incomplete")
    payload = report.model_dump(mode="json")
    assert payload["schema_version"] == 1
    assert payload["kind"] == variant.split("-")[0]
    with pytest.raises(ValidationError):
        type(report).model_validate({**payload, "schema_version": 2})
    with pytest.raises(ValidationError):
        type(report).model_validate({**payload, "kind": "wrong"})


def test_deterministic_output_cannot_claim_provider_execution() -> None:
    report = CommandOutput(command="shrink", status="ready", case_path="case", case_digest="a")
    assert report.provider_calls == 0
    assert report.provider_call_accounting == "not-started"
    for changes in [{"provider_calls": 1}, {"provider_call_accounting": "accounted"}]:
        with pytest.raises(ValidationError):
            CommandOutput.model_validate({**report.model_dump(), **changes})
