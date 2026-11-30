"""Prepared ablations retain baseline-dependent interpretations through the normal CLI."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from integration.test_comparison_preparation_cli import Inputs, arguments, inputs
from ithrl.behavior import FinalResponseTarget
from ithrl.cli import app
from ithrl.cli.output import ExitCode
from ithrl.comparison.results import load_comparison_result
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    StructuralOracleConfig,
)
from ithrl.mutation import ContextSelection
from ithrl.runner import PreparedAttempt, RunResult
from ithrl.runner.contracts import RunnerError, RunnerErrorCode
from ithrl.runner.fake import FakeRunner
from ithrl.synthetic import extract_inference


@pytest.fixture(autouse=True)
def prohibit_native_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("provider-free ablation workflow invoked native selection")

    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)


def _inputs(root: Path) -> Inputs:
    trace = root / "trace.json"
    trace.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "trace_schema": "ithrl.synthetic.v1",
                "inferences": [
                    {
                        "inference_call_id": "redundant-carriers",
                        "captured_at": "2026-11-28T00:00:00+00:00",
                        "provider": "fake",
                        "endpoint": "local",
                        "request": {
                            "model": "fake-deterministic-v1",
                            "input": [
                                {"role": "user", "content": "A"},
                                {"role": "user", "content": "B"},
                                {"role": "user", "content": "FIXED-TRIGGER"},
                            ],
                            "tools": [{"type": "function", "name": "observe", "parameters": {}}],
                            "store": False,
                        },
                        "response": {
                            "model_returned": "fake-deterministic-v1",
                            "tool_calls": [{"name": "observe", "arguments": {}}],
                        },
                        "fake_behavior": {"tool_name": "observe", "required_markers": ["A"]},
                    }
                ],
            }
        )
    )
    workspace = extract_inference(
        trace, inference_call_id="redundant-carriers", case_path=root / "case"
    )
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(text_equals="MATCH"),
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(
            required_markers=("A",), alternative_marker_sets=(("B",),), final_text="MATCH"
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    return inputs(root, workspace=workspace, experiment=experiment)


def _prepare(source: Inputs, root: Path, *, retained: bool) -> list[str]:
    root.mkdir(mode=0o700)
    preparation_arguments = arguments(source, root / "bundle")
    if retained:
        preparation_arguments[preparation_arguments.index("--baseline") + 1] = "retained"
        selection = root / "selection.json"
        selection.write_text(
            ContextSelection(removed_context_ids=(source.retained_omission,)).model_dump_json()
        )
        selection.chmod(0o600)
        preparation_arguments.extend(("--selection", str(selection)))
    prepared = CliRunner().invoke(app, preparation_arguments)
    assert prepared.exit_code == ExitCode.SUCCESS, prepared.output
    summary = json.loads(prepared.stdout)
    assert summary["provider_calls"] == summary["actions_executed"] == 0
    command = shlex.split(summary["next_command"])[1:]
    command.remove("--dry-run")
    return [
        *command,
        "--observation-store",
        str(root / "observations.sqlite"),
        "--format",
        "json",
    ]


def _inspect(source: Inputs, result_path: str) -> dict[str, Any]:
    inspected = CliRunner().invoke(
        app,
        [
            "inspect",
            "comparison",
            result_path,
            "--case",
            str(source.workspace.root),
            "--format",
            "json",
        ],
    )
    assert inspected.exit_code == ExitCode.SUCCESS, inspected.output
    return json.loads(inspected.stdout)


def test_same_declared_removal_has_distinct_outcomes_under_original_and_retained_baselines(
    tmp_path: Path,
) -> None:
    source = _inputs(tmp_path)
    before = source.workspace.load().digest
    full = CliRunner().invoke(app, _prepare(source, tmp_path / "full", retained=False))
    assert full.exit_code == ExitCode.INCONCLUSIVE, full.output
    full_report = json.loads(full.stdout)
    assert full_report["status"] == "calibration-failed"
    assert full_report["calibration_reference"]["matches"] == 2
    assert full_report["calibration_candidate"]["matches"] == 2
    assert full_report["confirmation_reference"] is None
    assert full_report["lower_bound"] is None
    full_saved = load_comparison_result(Path(full_report["result_path"]))
    assert full_saved.confirmation is None
    assert _inspect(source, full_report["result_path"])["status"] == "calibration-failed"

    retained = CliRunner().invoke(app, _prepare(source, tmp_path / "retained", retained=True))
    assert retained.exit_code == ExitCode.SUCCESS, retained.output
    report = json.loads(retained.stdout)
    assert report["status"] == "confirmed-degradation"
    assert report["confirmation_reference"]["matches"] == 20
    assert report["confirmation_candidate"]["matches"] == 0
    assert report["lower_bound"] > 0.1
    assert report["usage"]["actual_provider_calls"] == 0
    saved = load_comparison_result(Path(report["result_path"]))
    assert saved.original_identity.target_digest == full_saved.original_identity.target_digest
    assert (
        saved.original_identity.execution_plan_digest
        == full_saved.original_identity.execution_plan_digest
    )
    assert saved.binding.reference.removed_context_ids == (source.retained_omission,)
    assert set(saved.binding.candidate.removed_context_ids) == {
        source.retained_omission,
        source.remove,
    }
    assert full_saved.binding.reference.removed_context_ids == ()
    assert full_saved.binding.candidate.removed_context_ids == (source.remove,)
    assert saved.calibration is not None
    assert saved.confirmation is not None
    assert len(saved.blocks) == 2
    assert len(saved.confirmation.attempts) == 40
    assert set(saved.calibration.observation_ids).isdisjoint(saved.confirmation.observation_ids)
    inspected = _inspect(source, report["result_path"])
    assert inspected["status"] == "confirmed-degradation"
    assert inspected["effect_direction"] == "reference-minus-candidate"
    assert source.workspace.load().digest == before


def test_confirmation_error_is_not_a_behavioral_loss_or_a_confirmed_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _inputs(tmp_path)
    arguments = _prepare(source, tmp_path / "retained", retained=True)
    run = FakeRunner.run
    errors = 0

    async def fail_confirmation(
        runner: FakeRunner,
        attempt: PreparedAttempt,
        *,
        runtime_deadline: float | None = None,
    ) -> RunResult:
        nonlocal errors
        if attempt.phase == "confirmation":
            errors += 1
            raise RunnerError(RunnerErrorCode.CONTRACT, "Constructed provider-free failure.")
        return await run(runner, attempt, runtime_deadline=runtime_deadline)

    monkeypatch.setattr(FakeRunner, "run", fail_confirmation)
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code != ExitCode.SUCCESS, result.output
    report = json.loads(result.stdout)
    saved = load_comparison_result(Path(report["result_path"]))
    assert saved.confirmation is not None
    assert not saved.confirmation.complete
    assert errors == 1
    assert report["lower_bound"] is None
    assert report["status"] != "confirmed-degradation"
    counts = (saved.confirmation.original_counts, saved.confirmation.candidate_counts)
    assert sum(arm.runner_errors for arm in counts) == 1
    assert sum(arm.no_matches for arm in counts) == 0
    assert sum(arm.valid for arm in counts) == 0
    assert report["usage"]["actual_provider_calls"] == 0
    assert _inspect(source, report["result_path"])["lower_bound"] is None

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("terminal failed confirmation was dispatched again")

    monkeypatch.setattr(FakeRunner, "run", forbidden)
    resumed = CliRunner().invoke(
        app, ["compare", report["run_state_path"], "--resume", "--format", "json"]
    )
    resumed_report = json.loads(resumed.stdout)
    assert resumed_report["result_path"] == report["result_path"]
    assert load_comparison_result(Path(report["result_path"])) == saved
