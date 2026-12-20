"""Private fuzz input boundaries and content-safe diagnostic rendering."""

from __future__ import annotations

import json
import os
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from rich.console import Console
from typer.testing import CliRunner

from ithrl.cli import app
from ithrl.cli.fuzz_output import FuzzCounts, FuzzOutput, render_fuzz
from ithrl.cli.fuzz_run import execute_fuzz
from ithrl.cli.output import ExitCode, OutputFormat
from ithrl.experiment import SampledCalibrationPhase, SamplingArmTarget
from ithrl.fuzz.configuration import (
    FuzzCommandLimits,
    FuzzConfigurationError,
    load_fuzz_configuration,
)
from ithrl.fuzz.contracts import FuzzConfirmation, FuzzScreening
from ithrl.run_state import SampledRunUsage


def test_new_fuzz_execution_requires_all_prepared_inputs() -> None:
    with pytest.raises(ValueError, match="complete prepared inputs"):
        execute_fuzz(None, None)


@pytest.mark.parametrize("mode", ["--dry-run", "--resume"])
def test_detection_refuses_conflicting_modes_before_reading_inputs(
    tmp_path: Path, mode: str
) -> None:
    result = CliRunner().invoke(
        app, ["fuzz", str(tmp_path / "absent"), "--detect", mode, "--format", "json"]
    )
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "conflicting-modes"
    assert not tuple(tmp_path.iterdir())


def test_fuzz_requires_explicit_configuration_before_reading_case(tmp_path: Path) -> None:
    args = ["fuzz", str(tmp_path / "absent"), "--format", "json"]
    missing = CliRunner().invoke(app, args)
    assert missing.exit_code == ExitCode.UNSUPPORTED, missing.output
    assert json.loads(missing.stdout)["error_code"] == "fuzz-configuration-required"
    invalid = CliRunner().invoke(app, [*args, "--config", str(tmp_path / "absent.toml")])
    assert invalid.exit_code == ExitCode.UNSUPPORTED, invalid.output
    assert json.loads(invalid.stdout)["error_code"] == "invalid-fuzz-configuration"


@pytest.mark.parametrize(
    ("error", "exit_code", "code"),
    [
        (ImportError, ExitCode.UNSUPPORTED, "fuzz-extra-required"),
        (KeyboardInterrupt, ExitCode.CANCELLED, "interrupted"),
    ],
)
def test_fuzz_preflight_failures_hide_private_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
    exit_code: ExitCode,
    code: str,
) -> None:
    monkeypatch.setattr(
        "ithrl.fuzz.statistics.require_fuzz_numerics", Mock(side_effect=error("PRIVATE-DETAIL"))
    )
    result = CliRunner().invoke(app, ["fuzz", str(tmp_path), "--format", "json"])
    assert result.exit_code == exit_code
    assert json.loads(result.stdout)["error_code"] == code
    assert "PRIVATE-DETAIL" not in result.output


@pytest.mark.parametrize("unsafe", ["permissions", "symlink", "hardlink", "oversize", "invalid"])
def test_private_configuration_refuses_unsafe_or_unbounded_input(
    tmp_path: Path, unsafe: str
) -> None:
    path = tmp_path / "fuzz.toml"
    path.write_text('stale_text = "PRIVATE-PAYLOAD"\n')
    path.chmod(0o600)
    if unsafe == "permissions":
        if os.name != "posix":
            pytest.skip("POSIX permission boundary")
        path.chmod(0o644)
    elif unsafe == "symlink":
        linked = tmp_path / "linked.toml"
        linked.symlink_to(path)
        path = linked
    elif unsafe == "hardlink":
        (tmp_path / "linked.toml").hardlink_to(path)
    elif unsafe == "oversize":
        path.write_text("x" * (1024 * 1024 + 1))
    before = path.read_bytes()
    with pytest.raises(FuzzConfigurationError) as caught:
        load_fuzz_configuration(path)
    assert "PRIVATE-PAYLOAD" not in str(caught.value)
    assert path.read_bytes() == before


@pytest.mark.parametrize("output_format", [OutputFormat.JSON, OutputFormat.HUMAN])
def test_output_counts_errors_separately_from_behavior(
    capsys: pytest.CaptureFixture[str], output_format: OutputFormat
) -> None:
    report = FuzzOutput(
        status="incomplete",
        confirmation_original=FuzzCounts(
            dispatched=4, matches=1, no_matches=1, invalid_observations=1, runner_errors=1
        ),
    )
    render_fuzz(report, output_format, target=Console(width=120))
    captured = capsys.readouterr()
    assert captured.err == ""
    if output_format is OutputFormat.HUMAN:
        assert "original holdout       1/2 matches; rate 0.5; 1 invalid; 1 errors" in captured.out
        assert "errors are excluded from behavioral rates" in captured.out
        return
    data = json.loads(captured.out)
    counts = data["confirmation_original"]
    assert counts["valid"] == 2
    assert counts["match_rate"] == 0.5
    assert counts["valid_rate"] == 0.5
    assert counts["runner_errors"] == 1
    assert data["estimand"] == "valid-only"
    assert data["effect_direction"] == "original-minus-mutant"


@pytest.mark.parametrize("changes", [{"dispatched": 1}, {"matches": 1}])
def test_output_counts_reject_unaccounted_or_undispatched_outcomes(
    changes: dict[str, int],
) -> None:
    with pytest.raises(ValidationError, match="must include every dispatched outcome"):
        FuzzCounts(**changes)


def test_human_output_shows_plans_usage_and_execution_reliability() -> None:
    arm = SamplingArmTarget(required_valid=1, max_attempts=2)
    counts = FuzzCounts(dispatched=3, matches=1, no_matches=1, runner_errors=1)
    report = FuzzOutput(
        status="incomplete",
        calibration_plan=SampledCalibrationPhase(
            required_valid=3, minimum_matches=1, max_attempts=4
        ),
        screening_plan=FuzzScreening(original=arm, mutant=arm, minimum_decrease=0.2),
        confirmation_plan=FuzzConfirmation(original=arm, mutant=arm, alpha=0.05),
        limits=FuzzCommandLimits(
            max_provider_calls=20, max_wall_time_seconds=120, attempt_timeout_seconds=1
        ),
        usage=SampledRunUsage(
            actual_provider_calls=2,
            possible_provider_calls=0,
            unknown_provider_attempts=0,
            pending_provider_calls=1,
            runner_milliseconds=200,
            unknown_runner_attempts=0,
            known_tokens=42,
            unknown_token_attempts=0,
            wall_time_seconds=12.5,
            pending_runner_seconds=1,
        ),
        provider_call_accounting="started-unknown",
        provider_calls=None,
        unknown_acceptance_attempts=1,
        actions_executed=None,
        eligibility_policy="independent-safe-preaccept-only",
        calibration=counts,
        execution_reliability=counts,
        next_action="Inspect the saved evidence. Final selection and completed confirmation are never repeated.",
    )
    output = StringIO()
    render_fuzz(report, OutputFormat.HUMAN, target=Console(file=output, width=300))
    human = output.getvalue()
    lines = human.splitlines()
    for label, plan in (
        ("calibration plan", report.calibration_plan),
        ("screening plan", report.screening_plan),
        ("confirmation plan", report.confirmation_plan),
    ):
        assert plan is not None
        assert f"  {label:<22} {plan.model_dump_json()}" in lines
    for label, value in {
        "max_provider_calls": 20,
        "max_wall_time_seconds": 120,
        "attempt_timeout_seconds": 1,
        "actual_provider_calls": 2,
        "possible_provider_calls": 0,
        "pending_provider_calls": 1,
        "charged_provider_calls": 3,
        "known_tokens": 42,
        "unknown_token_attempts": 0,
        "wall_time_seconds": 12.5,
    }.items():
        assert f"  {label:<28} {value}" in lines
    assert "  calibration            1/2 matches; rate 0.5; 0 invalid; 1 errors" in lines
    assert "  execution reliability  2/3 valid attempts" in lines
    assert report.next_action in lines
    assert "Command (" not in human


def test_human_output_does_not_estimate_behavior_from_errors() -> None:
    counts = FuzzCounts(dispatched=1, runner_errors=1)
    report = FuzzOutput(
        status="incomplete",
        calibration=counts,
        execution_reliability=counts,
        provider_call_accounting="accounted",
        provider_calls=0,
    )
    output = StringIO()
    render_fuzz(report, OutputFormat.HUMAN, target=Console(file=output, width=160))
    assert (
        "  calibration            0/0 matches; rate None; 0 invalid; 1 errors"
        in output.getvalue().splitlines()
    )


def test_human_output_shows_the_resumable_campaign_command() -> None:
    report = FuzzOutput(
        status="interrupted",
        stop_reason="user-interrupt",
        next_action="Resume the same frozen campaign within its remaining limits.",
        next_command="ithrl fuzz /private/run --resume --acknowledge-model-execution",
        next_command_shell="posix",
    )
    output = StringIO()
    render_fuzz(report, OutputFormat.HUMAN, target=Console(file=output, width=160))
    lines = output.getvalue().splitlines()
    assert "Resume the same frozen campaign within its remaining limits." in lines
    assert (
        "Command (posix): ithrl fuzz /private/run --resume --acknowledge-model-execution" in lines
    )


def test_fuzz_parser_errors_are_one_json_object() -> None:
    result = CliRunner().invoke(app, ["fuzz", "--not-an-option", "--format", "json"])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["command"] == "fuzz"
    assert json.loads(result.stdout)["error_code"] == "invalid-command-line"
