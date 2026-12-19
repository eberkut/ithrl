"""Offline authoring and exact comparison handoff through the ordinary CLI."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import socket
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaseWorkspace, UnsafeCasePathError
from ithrl.cli import app
from ithrl.cli.compare import (
    ComparisonInputRefusal,
    ComparisonResultConflict,
    prepare_comparison_profile,
)
from ithrl.cli.comparison_preparation import (
    ComparisonPreparationReport,
    _check_output,
    _publish_bundle,
    _publish_directory_noreplace,
    load_preparation_report,
    validate_preparation_profile,
)
from ithrl.cli.comparison_session import (
    ComparisonProfile,
    ComparisonSession,
    load_comparison_profile,
    save_comparison_profile,
)
from ithrl.cli.output import ExitCode
from ithrl.comparison.contracts import ComparisonConfiguration, load_comparison_configuration
from ithrl.comparison.preparation import PreparedAblation, prepare_ablation
from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
from ithrl.experiment import (
    AnyExperimentDefinition,
    FakeRunnerConfig,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.grading.contracts import PatchGradingConfig
from ithrl.mutation import ContextSelection
from ithrl.observations import ObservationIdentity
from ithrl.preparation import NativePreparationReceipt, PreparationError
from ithrl.synthetic import extract_inference
from native_support import codex, copilot
from native_support.smoke import protected_tree

linux_publication = pytest.mark.skipif(
    sys.platform != "linux", reason="publication requires Linux no-replace rename"
)


@dataclass(frozen=True)
class Inputs:
    workspace: CaseWorkspace
    source_profile: Path
    original: Path
    remove: str
    retained_omission: str


def inputs(
    tmp_path: Path,
    *,
    trace: Path | None = None,
    workspace: CaseWorkspace | None = None,
    experiment: AnyExperimentDefinition | None = None,
) -> Inputs:
    if workspace is None:
        workspace = extract_inference(
            trace or Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
            inference_call_id="synthetic-ac-001",
            case_path=tmp_path / "case",
        )
    evidence = workspace.load()
    nodes = {node.path: node.id for node in evidence.context.nodes}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [nodes["/input/0"]]},
                "calibration": {
                    "reference": {"required_valid": 2, "max_attempts": 2},
                    "candidate": {"required_valid": 2, "max_attempts": 2},
                    "positive_minimum_matches": 2,
                    "negative_maximum_matches": 0,
                },
                "confirmation": {
                    "reference": {"required_valid": 20, "max_attempts": 20},
                    "candidate": {"required_valid": 20, "max_attempts": 20},
                    "alpha": 0.05,
                },
                "minimum_effect": 0.1,
                "seed": 1,
                "eligibility_policy": "independent-safe-preaccept-only",
                "freshness_seconds": 86400,
                "limits": {
                    "max_provider_calls": 0,
                    "max_wall_time_seconds": 10000,
                    "attempt_timeout_seconds": 1,
                },
            }
        )
    )
    profile, _ = prepare_comparison_profile(
        workspace,
        configuration,
        None,
        detect=False,
        experiment=experiment or parse_experiment_toml(evidence.default_experiment),
    )
    source_profile = tmp_path / "source-profile.json"
    save_comparison_profile(source_profile, profile)
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    return Inputs(workspace, source_profile, original, nodes["/input/0"], nodes["/input/1"])


@dataclass(frozen=True)
class ReceiptInputs:
    workspace: CaseWorkspace
    original: Path
    receipt: Path
    experiment: Path
    remove: str


def recorded_receipt(root: Path, harness: str) -> ReceiptInputs:
    """Record constructed native facts using pure resolution, without runtime discovery."""

    root.mkdir(mode=0o700)
    if harness == "codex":
        workspace, evidence = codex._case(root, context_sensitive=True)
        capability = copilot._capability("final-response").model_copy(
            update={
                "runner_type": "codex",
                "harness": "codex",
                "source_schema": "codex-rollout-jsonl",
                "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
                "provider_calls_per_attempt": 4,
            }
        )
    else:
        _, workspace, evidence = copilot._case(root, "final-response", context_sensitive=True)
        capability = copilot._capability("final-response")
    original = root / "original"
    original.mkdir(mode=0o700)
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex" if harness == "codex" else "copilot",
            required_capability_digest=capability.digest,
        ),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="constructed-receipt-facts",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(
            max_provider_calls=capability.provider_calls_per_attempt,
            max_wall_time_seconds=120,
            max_disposable_state_bytes=1024 * 1024,
        ),
    )
    assert report.ready
    assert report.plan is not None
    receipt = root / "preflight.json"
    receipt.write_text(
        NativePreparationReceipt.create(report.plan, experiment, original).model_dump_json()
    )
    receipt.chmod(0o600)
    exact = root / "exact-experiment.toml"
    exact.write_text(experiment.to_toml())
    exact.chmod(0o600)
    return ReceiptInputs(
        workspace, original, receipt, exact, evidence.editable_text()[0].context_id
    )


def arguments(source: Inputs, output: Path) -> list[str]:
    return [
        "prepare",
        "compare",
        str(source.workspace.root),
        "--baseline",
        "original",
        "--remove",
        source.remove,
        "--profile",
        str(source.source_profile),
        "--original-workspace",
        str(source.original),
        "--output",
        str(output),
        "--calibration-samples",
        "2",
        "--confirmation-samples",
        "20",
        "--positive-minimum-matches",
        "2",
        "--negative-maximum-matches",
        "0",
        "--alpha",
        "0.05",
        "--minimum-effect",
        "0.1",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
        "--format",
        "json",
    ]


def forbidden(*_args: object, **_kwargs: object) -> None:
    pytest.fail("offline comparison preparation crossed an execution boundary")


def prepare(source: Inputs, output: Path) -> dict[str, Any]:
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def native_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ReceiptInputs, Path, list[str], ComparisonProfile]:
    """Prepare constructed native facts and a matching profile without discovery."""

    source = recorded_receipt(tmp_path / "recorded", "copilot")
    output = tmp_path / "ablation"
    drafts: list[PreparedAblation] = []

    def capture(*args: Any, **kwargs: Any) -> PreparedAblation:
        draft = prepare_ablation(*args, **kwargs)
        drafts.append(draft)
        return draft

    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_ablation", capture)
    command = arguments(
        Inputs(source.workspace, source.receipt, source.original, source.remove, ""), output
    )
    command[command.index("--profile")] = "--preflight"
    command[command.index("--max-provider-calls") + 1] = "1000"
    result = CliRunner().invoke(app, [*command, "--experiment", str(source.experiment)])
    assert result.exit_code == ExitCode.SUCCESS, result.output
    draft = drafts[0]
    plan = draft.execution_plan
    profile = ComparisonProfile(
        case_path=source.workspace.root,
        original_workspace=source.original,
        configuration=draft.configuration,
        experiment=draft.projected_experiment,
        execution_plan=plan,
        identity=ObservationIdentity(
            case_digest=plan.case_digest,
            experiment_digest=draft.projected_experiment.digest,
            runner_fingerprint=plan.runner_fingerprint,
            execution_plan_digest=plan.digest,
            target_digest=plan.target_digest,
            algorithm_digest=draft.configuration.policy_digest,
        ),
        binding=draft.binding,
    )
    validate_preparation_profile(output / "ablation.json", profile, source.workspace.load())
    return source, output, shlex.split(json.loads(result.stdout)["next_command"])[1:], profile


def saved_native_handoff(command: list[str], profile: ComparisonProfile) -> list[str]:
    command = command.copy()
    path = Path(command[command.index("--profile") + 1])
    save_comparison_profile(path, profile)
    command.remove("--detect-capabilities")
    index = command.index("--experiment")
    del command[index : index + 2]
    return [*command, "--acknowledge-model-execution"]


@linux_publication
def test_saved_native_handoff_requires_execution_acknowledgement_before_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, command, profile = native_handoff(tmp_path, monkeypatch)
    command = saved_native_handoff(command, profile)
    command.remove("--acknowledge-model-execution")
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code != 0, result.output
    assert json.loads(result.stdout)["error_code"] == "model-execution-not-acknowledged"
    inspected = CliRunner().invoke(app, [*command, "--dry-run", "--format", "json"])
    assert inspected.exit_code == 0, inspected.output
    report = json.loads(inspected.stdout)
    assert report["capability_source"] == "saved-detection"
    assert report["harness_started"] is False
    assert "--acknowledge-model-execution" in shlex.split(report["next_command"])
    assert not (profile.case_path / ".runs").exists()


@linux_publication
def test_original_preparation_is_private_exact_and_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    before = source.source_profile.read_bytes()
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.workflow.prepare_experiment", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    monkeypatch.setattr("ithrl.runner.fake.FakeRunner.run", forbidden)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert summary["status"] == "structurally-prepared; native-admission-unchecked"
    assert summary["baseline_mode"] == "full-original"
    assert summary["baseline_status"] == "original-context"
    assert summary["requested_whole_record_removal_count"] == 1
    assert summary["effective_additional_whole_record_removal_count"] == 1
    assert summary["common_whole_record_omission_count"] == 0
    assert summary["requested_text_edit_count"] == 0
    assert summary["budget"]["planned_attempts"] == 44
    assert summary["budget"]["planned_provider_calls"] == 0
    assert summary["budget"]["planned_wall_time_seconds"] == 44
    assert summary["sample_credit"] == 0
    assert summary["execution_authorized"] is False
    assert summary["current_native_admission"] == "unchecked"
    assert source.remove not in json.dumps(summary)
    assert {path.name for path in output.iterdir()} == {
        "comparison.toml",
        "experiment.toml",
        "ablation.json",
    }
    configuration = load_comparison_configuration(output / "comparison.toml")
    assert configuration.reference == ContextSelection()
    assert configuration.candidate.removed_context_ids == (source.remove,)
    report = load_preparation_report(output / "ablation.json")
    assert report.provenance["baseline_mode"] == "full-original"
    assert report.provenance["sample_credit"] == 0
    assert source.source_profile.read_bytes() == before
    assert not (source.workspace.root / ".runs").exists()
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o700
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in output.iterdir())


@linux_publication
def test_text_handoff_with_a_tab_path_is_reversible_json(tmp_path: Path) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "tab\tpath"
    command = arguments(source, output)
    command[command.index("--format") + 1] = "human"
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    label = "next_command (JSON string; decode before running in posix): "
    encoded = result.stdout.split(label, 1)[1].splitlines()[0]
    handoff = shlex.split(json.loads(encoded))[1:]
    assert handoff[handoff.index("--preparation") + 1] == str(output / "ablation.json")
    assert "\t" not in result.output
    checked = CliRunner().invoke(app, [*handoff, "--format", "json"])
    assert checked.exit_code == ExitCode.SUCCESS, checked.output
    assert json.loads(checked.stdout)["status"] == "ready"


@linux_publication
def test_generated_handoff_runs_fake_calibration_confirmation_and_inspection(
    tmp_path: Path,
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    command = shlex.split(summary["next_command"])[1:]
    command += ["--observation-store", str(tmp_path / "private/observations.sqlite")]
    assert "--dry-run" in command
    assert "--preparation" in command
    dry = CliRunner().invoke(app, [*command, "--format", "json"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["status"] == "ready"
    command.remove("--dry-run")
    pilot = CliRunner().invoke(app, [*command, "--calibration-only", "--format", "json"])
    assert pilot.exit_code == 0, pilot.output
    pilot_report = json.loads(pilot.stdout)
    assert pilot_report["status"] == "calibrated"
    run = pilot_report["run_state_path"]
    final = CliRunner().invoke(app, ["compare", run, "--resume", "--format", "json"])
    assert final.exit_code == 0, final.output
    final_report = json.loads(final.stdout)
    assert final_report["status"] == "confirmed-degradation"
    inspected = CliRunner().invoke(
        app,
        [
            "inspect",
            "comparison",
            final_report["result_path"],
            "--case",
            str(source.workspace.root),
            "--format",
            "json",
        ],
    )
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.stdout)["status"] == "confirmed-degradation"


@linux_publication
def test_del_and_astral_predicates_and_markers_survive_the_printed_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    marker = "private-marker-\x7f-\U0001f680"
    original_profile = load_comparison_profile(source.source_profile)
    experiment = original_profile.experiment.model_copy(
        update={
            "target": FinalResponseTarget(text_contains=marker),
            "runner": FakeRunnerConfig(
                required_markers=(marker,),
                alternative_marker_sets=(("other-" + marker,),),
                final_text=marker,
            ),
        }
    )
    profile, _ = prepare_comparison_profile(
        source.workspace, original_profile.configuration, None, detect=False, experiment=experiment
    )
    source.source_profile.write_text(profile.model_dump_json())
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.runner.fake.FakeRunner.run", forbidden)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    rendered = (output / "experiment.toml").read_text()
    assert "\x7f" not in rendered
    assert "\\u007f" in rendered
    assert "\U0001f680" in rendered
    assert parse_experiment_toml(rendered) == profile.experiment
    result = CliRunner().invoke(
        app, [*shlex.split(summary["next_command"])[1:], "--format", "json"]
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    decoded = json.loads(result.stdout)
    assert decoded["status"] == "ready"
    assert decoded["harness_started"] is False
    values: list[Any] = [decoded]
    while values:
        value = values.pop()
        if isinstance(value, str):
            assert marker not in value
        elif isinstance(value, dict):
            values.extend(value.values())
        elif isinstance(value, list):
            values.extend(value)


@pytest.mark.parametrize("invalid_rendering", ["malformed", "changed-identity"])
def test_experiment_roundtrip_is_verified_before_bundle_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid_rendering: str
) -> None:
    source = inputs(tmp_path)
    experiment = load_comparison_profile(source.source_profile).experiment
    rendered = (
        'kind = "\x7f"'
        if invalid_rendering == "malformed"
        else experiment.to_toml().replace("exec_command", "private-other-tool")
    )

    def render(_self: SampledExperimentDefinition) -> str:
        return rendered

    monkeypatch.setattr(SampledExperimentDefinition, "to_toml", render)
    monkeypatch.setattr("ithrl.cli.comparison_preparation._publish_bundle", forbidden)
    output = tmp_path / "absent-parent" / "ablation"
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-serialization-invalid"
    assert "private-other-tool" not in result.output
    assert not output.parent.exists()


@linux_publication
def test_explicit_retained_selection_is_a_proposal_with_common_omissions(tmp_path: Path) -> None:
    source = inputs(tmp_path)
    selection = tmp_path / "selection.json"
    selection.write_text(
        ContextSelection(removed_context_ids=(source.retained_omission,)).model_dump_json()
    )
    selection.chmod(0o600)
    output = tmp_path / "retained"
    command = arguments(source, output)
    command[command.index("--baseline") + 1] = "retained"
    result = CliRunner().invoke(app, [*command, "--selection", str(selection)])
    assert result.exit_code == 0, result.output
    configuration = load_comparison_configuration(output / "comparison.toml")
    assert configuration.reference.removed_context_ids == (source.retained_omission,)
    assert set(configuration.candidate.removed_context_ids) == {
        source.retained_omission,
        source.remove,
    }
    report = load_preparation_report(output / "ablation.json")
    assert report.provenance["baseline_mode"] == "proposal"
    assert report.provenance["historical"] is None
    summary = json.loads(result.stdout)
    assert summary["baseline_mode"] == "proposal"
    assert summary["baseline_status"] == "unconfirmed-proposal"
    assert summary["common_whole_record_omission_count"] == 1
    assert summary["effective_additional_whole_record_removal_count"] == 1


@pytest.mark.parametrize("output_format", ["human", "json"])
@linux_publication
def test_removal_summary_distinguishes_record_closure_and_text_edits(
    tmp_path: Path, output_format: str
) -> None:
    raw = json.loads((Path(__file__).parents[1] / "fixtures/synthetic-trace.json").read_text())
    raw["inferences"][0]["request"]["input"][0]["content"] = (
        "A private-context-marker\n\nPrivate paragraph to remove.\n\nFinal paragraph."
    )
    raw["inferences"][0]["fake_behavior"]["required_markers"] = [
        raw["inferences"][0]["request"]["input"][0]["content"],
        "C",
    ]
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps(raw))
    source = inputs(tmp_path, trace=trace)
    catalog = next(
        item for item in source.workspace.load().text_sections() if item.context_id == source.remove
    )
    command = arguments(source, tmp_path / "text-edit")
    command[command.index("--remove")] = "--section"
    command[command.index("--section") + 1] = (
        f"{catalog.context_id}:{catalog.content_index}:{catalog.sections[1].id}"
    )
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "private-context-marker" not in result.output
    assert "Private paragraph" not in result.output
    assert source.remove not in result.output
    if output_format == "json":
        summary = json.loads(result.stdout)
        assert summary["requested_whole_record_removal_count"] == 0
        assert summary["effective_additional_whole_record_removal_count"] == 0
        assert summary["requested_text_edit_count"] == 1
    else:
        human = " ".join(result.stdout.split())
        assert "baseline: full-original (original-context)" in human
        assert "whole-record removals: 0 requested, 0 effective" in human
        assert "requested text edits: 1" in human
        assert "prospective budget: 44 attempts, 0 provider calls, 44 seconds" in human
        assert "execution authorized: false" in human
        assert "current native admission: unchecked" in human
        assert "No harness probes, provider calls or actions were executed." in human


@linux_publication
def test_effective_whole_record_count_includes_dependent_records(tmp_path: Path) -> None:
    raw = json.loads((Path(__file__).parents[1] / "fixtures/synthetic-trace.json").read_text())
    raw["inferences"][0]["request"]["input"][1:3] = [
        {"type": "function_call", "name": "lookup", "call_id": "c", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c", "output": "private-tool-output"},
    ]
    raw["inferences"][0]["fake_behavior"]["required_markers"] = ["A"]
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps(raw))
    source = inputs(tmp_path, trace=trace)
    command = arguments(source, tmp_path / "group")
    command[command.index("--remove") + 1] = source.retained_omission
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    summary = json.loads(result.stdout)
    assert summary["requested_whole_record_removal_count"] == 1
    assert summary["effective_additional_whole_record_removal_count"] == 2
    assert summary["requested_text_edit_count"] == 0
    assert "private-tool-output" not in result.stdout


@pytest.mark.parametrize("output_format", ["human", "json"])
def test_missing_settings_names_are_actionable_and_content_safe(
    tmp_path: Path, output_format: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "absent"
    command = arguments(source, output)
    del command[command.index("--alpha") : command.index("--alpha") + 2]
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert "Missing settings: --alpha." in result.output
    assert "corresponding fields in --settings" in " ".join(result.output.split())
    assert source.remove not in result.output
    if output_format == "json":
        summary = json.loads(result.stdout)
        assert summary["error_code"] == "preparation-settings-required-or-invalid"
        assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert not output.exists()


@pytest.mark.parametrize("output_format", ["human", "json"])
@pytest.mark.parametrize("invalid_seed", ['"private-invalid-value"', "2026-11-28"])
@linux_publication
def test_invalid_settings_keep_input_values_and_unknown_keys_private(
    tmp_path: Path, output_format: str, invalid_seed: str
) -> None:
    source = inputs(tmp_path)
    prepared = tmp_path / "first"
    prepare(source, prepared)
    text = (prepared / "comparison.toml").read_text()
    text = text[: text.index('["reference"]')] + text[text.index('["calibration"]') :]
    text = text.replace('"kind" = "comparison"', '"kind" = "comparison-preparation"')
    text = text.replace('"seed" = 1', f'"seed" = {invalid_seed}')
    settings = tmp_path / "settings.toml"
    settings.write_text('"private-setting-key" = "private-setting-value"\n' + text)
    settings.chmod(0o600)
    command = arguments(source, tmp_path / "absent")
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, [*command, "--settings", str(settings)])
    assert result.exit_code == ExitCode.USAGE, result.output
    assert "valid comparison-preparation TOML" in result.output
    assert "private-invalid-value" not in result.output
    assert "private-setting-key" not in result.output
    assert "private-setting-value" not in result.output
    assert "ValidationError" not in result.output
    if output_format == "json":
        assert json.loads(result.stdout)["error_code"] == "invalid-comparison-preparation-settings"
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("output_format", ["human", "json"])
@pytest.mark.parametrize("missing_field", ["confirmation.alpha", "limits.attempt_timeout_seconds"])
@linux_publication
def test_incomplete_settings_require_file_fields_before_explicit_overrides(
    tmp_path: Path, output_format: str, missing_field: str
) -> None:
    source = inputs(tmp_path)
    prepared = tmp_path / "first"
    prepare(source, prepared)
    text = (prepared / "comparison.toml").read_text()
    text = text[: text.index('["reference"]')] + text[text.index('["calibration"]') :]
    text = text.replace('"kind" = "comparison"', '"kind" = "comparison-preparation"')
    field = json.dumps(missing_field.rsplit(".", 1)[1]) + " ="
    text = "\n".join(line for line in text.splitlines() if not line.startswith(field))
    settings = tmp_path / "private-settings-path.toml"
    settings.write_text('"private-setting-key" = "private-setting-value"\n' + text)
    settings.chmod(0o600)
    output = tmp_path / "absent"
    command = arguments(source, output)
    # The command already supplies --alpha: source validation must explain that
    # this matching option cannot complete an invalid settings file.
    assert command[command.index("--alpha") + 1] == "0.05"
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, [*command, "--settings", str(settings)])
    assert result.exit_code == ExitCode.USAGE, result.output
    message = (
        json.loads(result.stdout)["message"]
        if output_format == "json"
        else " ".join(result.output.split())
    )
    assert f"Missing fields in --settings: {missing_field}." in message
    assert "Complete the settings file before option overrides are applied" in message
    assert "omit --settings and supply all required statistical options" in message
    assert "--alpha" not in message
    for marker in (
        "private-setting-key",
        "private-setting-value",
        "private-settings-path",
        source.remove,
        "ValidationError",
    ):
        assert marker not in result.output
    if output_format == "json":
        summary = json.loads(result.stdout)
        assert summary["error_code"] == "invalid-comparison-preparation-settings"
        assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert not output.exists()


@pytest.mark.parametrize("output_format", ["human", "json"])
@pytest.mark.parametrize("variant", ["existing", "protected"])
def test_real_destination_refusals_give_specific_safe_guidance(
    tmp_path: Path, output_format: str, variant: str
) -> None:
    source = inputs(tmp_path)
    if variant == "existing":
        output = tmp_path / "private-existing-output"
        output.mkdir(mode=0o700)
        (output / "source").write_text("private-existing-content")
        expected_code = "preparation-output-exists"
        guidance = "Choose a new absent --output directory"
    else:
        output = source.original / "private-protected-output"
        expected_code = "preparation-output-overlap"
        guidance = "Choose an absent --output outside the case, original workspace"
    before = protected_tree(tmp_path)
    command = arguments(source, output)
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert expected_code in result.output
    message = (
        json.loads(result.stdout)["message"]
        if output_format == "json"
        else " ".join(result.output.split())
    )
    assert guidance in message
    assert "private-existing-output" not in result.output
    assert "private-protected-output" not in result.output
    assert "private-existing-content" not in result.output
    assert source.remove not in result.output
    if output_format == "json":
        summary = json.loads(result.stdout)
        assert summary["error_code"] == expected_code
        assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert protected_tree(tmp_path) == before


@pytest.mark.parametrize("unsafe_path", ["symlink-ancestor", "parent-traversal"])
def test_unsafe_output_refusal_does_not_probe_beyond_refused_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsafe_path: str
) -> None:
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    alias = tmp_path / "private-alias"
    if unsafe_path == "symlink-ancestor":
        alias.symlink_to(original, target_is_directory=True)
        output = alias / "private-output"
        error_type = UnsafeCasePathError
    else:
        output = tmp_path / "private-missing" / ".." / "private-output"
        error_type = ValueError
    lexists = os.path.lexists
    checked: list[Path] = []

    def checked_lexists(path: str | os.PathLike[str]) -> bool:
        candidate = Path(path)
        checked.append(candidate)
        if unsafe_path == "symlink-ancestor":
            assert alias not in candidate.parents, "existence probe followed refused symlink"
        else:
            pytest.fail("existence probe followed refused parent traversal")
        return lexists(path)

    monkeypatch.setattr("ithrl.cli.preparation.os.path.lexists", checked_lexists)
    with pytest.raises(error_type) as refusal:
        _check_output(output, protected=(original,), workspace=original)
    assert not isinstance(refusal.value, PreparationError)
    if unsafe_path == "symlink-ancestor":
        assert checked[-1] == alias
    else:
        assert checked == []


@pytest.mark.parametrize("output_format", ["human", "json"])
@pytest.mark.parametrize(
    ("code", "guidance"),
    [
        ("recorded-experiment-mismatch", "exact saved resolved experiment"),
        ("preparation-oracle-mismatch", "exact saved resolved experiment"),
        ("retained-preservation-unproven", "complete eligible confirmation of preservation"),
    ],
)
def test_fixed_refusal_guidance_preserves_codes_and_private_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
    code: str,
    guidance: str,
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "absent"

    def refused(*_args: Any, **_kwargs: Any) -> None:
        try:
            raise ValueError("private-refusal-detail")
        except ValueError as error:
            raise PreparationError(code) from error

    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_ablation", refused)
    command = arguments(source, output)
    command[command.index("--format") + 1] = output_format
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert guidance in " ".join(result.output.split())
    assert "private-refusal-detail" not in result.output
    assert source.remove not in result.output
    if code.endswith("mismatch"):
        assert "--profile" in result.output
        assert "--experiment" in result.output
    if code == "retained-preservation-unproven":
        assert "--proposal" in result.output
    if output_format == "json":
        summary = json.loads(result.stdout)
        assert summary["error_code"] == code
        assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert not output.exists()


@pytest.mark.parametrize(
    "variant", ["missing-settings", "foreign-id", "protected-output", "overwrite", "symlink-root"]
)
def test_preparation_refusals_leave_inputs_unchanged(tmp_path: Path, variant: str) -> None:
    source = inputs(tmp_path)
    before = source.source_profile.read_bytes()
    output = tmp_path / "ablation"
    command = arguments(source, output)
    if variant == "missing-settings":
        del command[command.index("--alpha") : command.index("--alpha") + 2]
    elif variant == "foreign-id":
        command[command.index("--remove") + 1] = "private-missing-marker"
    elif variant == "protected-output":
        command[command.index("--output") + 1] = str(source.original / "nested")
    elif variant == "overwrite":
        output.mkdir(mode=0o700)
        (output / "existing").write_text("preserve")
    else:
        alias = tmp_path / "original-alias"
        alias.symlink_to(source.original, target_is_directory=True)
        command[command.index("--original-workspace") + 1] = str(alias)
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert "private-missing-marker" not in result.output
    assert source.source_profile.read_bytes() == before
    if variant == "overwrite":
        assert (output / "existing").read_text() == "preserve"
    else:
        assert not output.exists()


@pytest.mark.parametrize("source_input", [True, False], ids=["source-profile", "unrelated"])
@linux_publication
def test_publication_leaves_a_predictably_named_sibling_untouched(
    tmp_path: Path, source_input: bool
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    sibling = tmp_path / ".ablation.preparation.lock"
    command = arguments(source, output)
    if source_input:
        source.source_profile.rename(sibling)
        command[command.index("--profile") + 1] = str(sibling)
    else:
        sibling.write_text("unrelated private data")
        sibling.chmod(0o600)
    before = sibling.read_bytes()
    before_identity = sibling.stat().st_dev, sibling.stat().st_ino
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert sibling.read_bytes() == before
    assert (sibling.stat().st_dev, sibling.stat().st_ino) == before_identity
    assert {path.name for path in output.iterdir()} == {
        "comparison.toml",
        "experiment.toml",
        "ablation.json",
    }


def test_output_junction_ancestor_is_refused_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    junction = tmp_path / "junction"
    junction.mkdir(mode=0o700)
    output = junction / "absent" / "ablation"

    # Exercise the metadata branch on Linux; this does not qualify Windows junctions.
    def is_junction(path: Path) -> bool:
        return path == junction

    monkeypatch.setattr(Path, "is_junction", is_junction)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_target_path", forbidden)
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-output-junction"
    assert not list(junction.iterdir())


@pytest.mark.parametrize("protected_kind", ["case", "result", "input"])
def test_reverse_spelling_of_a_protected_junction_refuses_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protected_kind: str
) -> None:
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    real = tmp_path / f"{protected_kind}-real"
    alias = tmp_path / f"{protected_kind}-junction"
    for root in (real, alias):
        root.mkdir(mode=0o700)
        (root / "source.json").write_text("unchanged protected input")
    protected = alias / "source.json" if protected_kind == "input" else alias
    output = real / "new" / "ablation"
    before = protected_tree(tmp_path)

    def is_junction(path: Path) -> bool:
        # Model the protected spelling as a junction while output uses its real root.
        # Linux directories stand in for this metadata condition, not Windows support.
        return path == alias

    monkeypatch.setattr(Path, "is_junction", is_junction)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_target_path", forbidden)
    with pytest.raises(PreparationError, match="preparation-protected-junction"):
        _check_output(
            output,
            protected=(protected,),
            workspace=original,
        )
    assert protected_tree(tmp_path) == before
    assert not output.exists()


@pytest.mark.parametrize("protected_kind", ["case", "result", "reserved"])
@pytest.mark.parametrize("alias_on_output", [True, False], ids=["output-alias", "protected-alias"])
def test_resolved_alias_overlap_refuses_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protected_kind: str, alias_on_output: bool
) -> None:
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    real = tmp_path / f"{protected_kind}-long-name"
    alias = tmp_path / f"{protected_kind.upper()}~1"
    for root in (real, alias):
        root.mkdir(mode=0o700)
        (root / "source.json").write_text("unchanged protected input")
    protected = real if alias_on_output else alias
    output_root = alias if alias_on_output else real
    output = output_root / "not-created" / "ablation"
    before = protected_tree(tmp_path)
    original_resolve = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        # Simulate the metadata normalization of a short name on Linux. Neither
        # spelling is a junction or symlink; this is not Windows qualification.
        if path == alias or alias in path.parents:
            return real / path.relative_to(alias)
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_target_path", forbidden)
    with pytest.raises(PreparationError, match="preparation-output-overlap"):
        _check_output(
            output,
            protected=(protected,),
            workspace=original,
        )
    assert protected_tree(tmp_path) == before
    assert not output.exists()


def test_windows_directory_publication_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = Mock(spec=Path)
    monkeypatch.setattr("ithrl.case.filesystem.os", SimpleNamespace(name="nt"))
    with pytest.raises(PreparationError, match=r"^preparation-atomic-publication-unsupported$"):
        _publish_directory_noreplace(staging, tmp_path / "existing")
    staging.rename.assert_not_called()


@linux_publication
def test_concurrent_publishers_leave_one_complete_bundle_without_a_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    output = tmp_path / "ablation"
    ready = Barrier(2, timeout=5)

    def commit(staging: Path, destination: Path) -> None:
        ready.wait()
        _publish_directory_noreplace(staging, destination)

    def publish(value: str) -> str:
        try:
            _publish_bundle(
                output,
                dict.fromkeys(("comparison.toml", "experiment.toml", "ablation.json"), value),
                protected=(original,),
                workspace=original,
            )
        except PreparationError as error:
            return error.code
        return value

    monkeypatch.setattr("ithrl.cli.comparison_preparation._publish_directory_noreplace", commit)
    with ThreadPoolExecutor(max_workers=2) as writers:
        outcomes = list(writers.map(publish, ("first", "second")))
    assert outcomes.count("preparation-output-exists") == 1
    winner = next(value for value in outcomes if value != "preparation-output-exists")
    assert {path.read_text() for path in output.iterdir()} == {winner}
    assert {path.name for path in output.iterdir()} == {
        "comparison.toml",
        "experiment.toml",
        "ablation.json",
    }
    assert not list(tmp_path.glob(".ablation*"))


@linux_publication
def test_tampered_generated_file_refuses_before_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    config = output / "comparison.toml"
    config.write_text(config.read_text().replace('"seed" = 1', '"seed" = 2'))
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", forbidden)
    result = CliRunner().invoke(
        app, [*shlex.split(summary["next_command"])[1:], "--format", "json"]
    )
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-generated-file-mismatch"


@linux_publication
@pytest.mark.parametrize("variant", ["overrides", "malformed", "timeout-mismatch"])
def test_reusable_settings_validate_before_explicit_overrides(tmp_path: Path, variant: str) -> None:
    source = inputs(tmp_path)
    prepared = tmp_path / "first"
    prepare(source, prepared)
    configuration = load_comparison_configuration(prepared / "comparison.toml")
    settings = tmp_path / "settings.toml"
    source_text = (prepared / "comparison.toml").read_text()
    start = source_text.index('["reference"]')
    end = source_text.index('["calibration"]')
    source_text = source_text[:start] + source_text[end:]
    if variant == "malformed":
        source_text = "[private-invalid-settings"
    elif variant == "timeout-mismatch":
        source_text = source_text.replace(
            '"attempt_timeout_seconds" = 1', '"attempt_timeout_seconds" = 2'
        )
    settings.write_text(
        source_text.replace('"kind" = "comparison"', '"kind" = "comparison-preparation"')
    )
    settings.chmod(0o600)
    output = tmp_path / "override"
    command = arguments(source, output)
    del command[command.index("--calibration-samples") :]
    result = CliRunner().invoke(
        app,
        [
            *command,
            "--settings",
            str(settings),
            "--seed",
            "2",
            "--objective",
            "repair",
            "--format",
            "json",
        ],
    )
    if variant != "overrides":
        assert result.exit_code == ExitCode.USAGE, result.output
        expected = (
            "invalid-comparison-preparation-settings"
            if variant == "malformed"
            else "preparation-attempt-timeout-mismatch"
        )
        assert json.loads(result.stdout)["error_code"] == expected
        assert not output.exists()
        assert "private-invalid-settings" not in result.output
        return
    assert result.exit_code == 0, result.output
    override = load_comparison_configuration(output / "comparison.toml")
    assert override == configuration.model_copy(update={"seed": 2, "objective": "repair"})


@pytest.mark.parametrize("variant", ["config", "experiment"])
@linux_publication
def test_foreign_handoff_inputs_refuse_before_current_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    command = shlex.split(summary["next_command"])[1:]
    original = output / ("comparison.toml" if variant == "config" else "experiment.toml")
    replacement = tmp_path / f"changed-{variant}.toml"
    content = original.read_text()
    replacement.write_text(
        content.replace('"seed" = 1', '"seed" = 2')
        if variant == "config"
        else content.replace("exec_command", "other_tool")
    )
    replacement.chmod(0o600)
    flag = "--config" if variant == "config" else "--experiment"
    command[command.index(flag) + 1] = str(replacement)
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", forbidden)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-input-mismatch"


@linux_publication
def test_current_profile_plan_drift_is_refused_before_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)

    def changed_profile(*args: Any, **kwargs: Any) -> Any:
        profile, admission = prepare_comparison_profile(*args, **kwargs)
        changed = profile.execution_plan.model_copy(update={"runner_fingerprint": "a" * 64})
        return profile.model_copy(update={"execution_plan": changed}), admission

    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", changed_profile)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(
        app, [*shlex.split(summary["next_command"])[1:], "--format", "json"]
    )
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-profile-mismatch"
    assert not (source.workspace.root / ".runs").exists()


@linux_publication
def test_saved_native_profile_is_bound_to_the_draft_before_current_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, command, profile = native_handoff(tmp_path, monkeypatch)
    changed_plan = profile.execution_plan.model_copy(
        update={"runner_fingerprint": "private-other-runner"}
    )
    changed_binding = profile.binding.model_copy(
        update={
            arm: getattr(profile.binding, arm).model_copy(
                update={"execution_plan_digest": changed_plan.digest}
            )
            for arm in ("reference", "candidate")
        }
    )
    profile = profile.model_copy(
        update={
            "execution_plan": changed_plan,
            "binding": changed_binding,
            "identity": profile.identity.model_copy(
                update={
                    "runner_fingerprint": changed_plan.runner_fingerprint,
                    "execution_plan_digest": changed_plan.digest,
                }
            ),
        }
    )
    command = saved_native_handoff(command, profile)
    probe = Mock(side_effect=forbidden)
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", probe)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-profile-mismatch"
    assert json.loads(result.stdout)["harness_started"] is False
    assert "private-other-runner" not in result.output
    probe.assert_not_called()
    assert not (source.workspace.root / ".runs").exists()


@pytest.mark.parametrize("drift", ["plan", "report", "saved-profile"])
@linux_publication
def test_post_detection_handoff_refusals_report_that_the_harness_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: str
) -> None:
    source, output, command, profile = native_handoff(tmp_path, monkeypatch)
    if drift == "saved-profile":
        command = saved_native_handoff(command, profile)

    def detected(*_args: Any, **kwargs: Any) -> tuple[ComparisonProfile, None]:
        assert kwargs["detect"] is True
        if drift == "report":
            path = output / "ablation.json"
            raw = json.loads(path.read_text())
            raw["input_file_digests"] = {"private-changed-input": "a" * 64}
            path.write_text(json.dumps(raw))
            return profile, None
        changed = profile.execution_plan.model_copy(
            update={"runner_fingerprint": "private-changed-runner"}
        )
        return profile.model_copy(update={"execution_plan": changed}), None

    probe = Mock(side_effect=detected)
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", probe)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    expected = {
        "plan": "preparation-profile-mismatch",
        "report": "preparation-report-changed",
        "saved-profile": "capability-profile-mismatch",
    }[drift]
    assert json.loads(result.stdout)["error_code"] == expected
    assert json.loads(result.stdout)["harness_started"] is True
    assert "private-changed" not in result.output
    probe.assert_called_once()
    assert not (source.workspace.root / ".runs").exists()


@pytest.mark.parametrize("stage", ["capacity", "prepare-value", "admission-value"])
@linux_publication
def test_refusals_after_native_selection_preserve_the_known_harness_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    from ithrl.comparison.engine import ComparisonCapacityError

    source, _, command, profile = native_handoff(tmp_path, monkeypatch)
    selection = Mock(
        return_value=SimpleNamespace(
            experiment=profile.experiment,
            registry=None,
            safety_policy=profile.execution_plan.safety_policy,
            resource_limits=profile.execution_plan.resource_limits,
        )
    )
    prepared = Mock(return_value=object())
    if stage == "prepare-value":
        prepared.side_effect = ValueError("private-post-selection-detail")
    admission = Mock(
        side_effect=ComparisonCapacityError("private-post-selection-detail")
        if stage == "capacity"
        else ValueError("private-post-selection-detail")
    )
    monkeypatch.setattr("ithrl.cli.native.native_selection", selection)
    monkeypatch.setattr("ithrl.workflow.prepare_experiment", prepared)
    monkeypatch.setattr("ithrl.comparison.engine.prepare_comparison", admission)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    expected = (
        "comparison-evidence-capacity"
        if stage == "capacity"
        else "comparison-input-or-execution-refused"
    )
    assert json.loads(result.stdout)["error_code"] == expected
    assert json.loads(result.stdout)["harness_started"] is True
    assert "private-post-selection-detail" not in result.output
    selection.assert_called_once()
    prepared.assert_called_once()
    if stage == "prepare-value":
        admission.assert_not_called()
    else:
        admission.assert_called_once()
    assert not (source.workspace.root / ".runs").exists()


@pytest.mark.parametrize("path_failure", ["store-collision", "protected-path"])
@linux_publication
def test_default_profile_path_refusals_after_detection_do_not_claim_no_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path_failure: str
) -> None:
    source, _, command, profile = native_handoff(tmp_path, monkeypatch)
    index = command.index("--profile")
    del command[index : index + 2]
    data_root = (
        source.workspace.root / "private-invalid-data-root"
        if path_failure == "protected-path"
        else tmp_path / "private-data-root"
    )
    default_profile = data_root / "comparison-profiles" / f"{profile.digest}.json"
    store = (
        default_profile
        if path_failure == "store-collision"
        else tmp_path / "private-observations.sqlite"
    )
    probe = Mock(return_value=(profile, None))

    def private_data_root(*_args: Any, **_kwargs: Any) -> Path:
        return data_root

    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", probe)
    monkeypatch.setattr("ithrl.cli.compare.user_data_path", private_data_root)
    monkeypatch.setattr("ithrl.cli.compare.save_comparison_profile", forbidden)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(
        app, [*command, "--observation-store", str(store), "--format", "json"]
    )
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    expected = (
        "profile-store-overlap"
        if path_failure == "store-collision"
        else "comparison-input-or-execution-refused"
    )
    assert json.loads(result.stdout)["error_code"] == expected
    assert json.loads(result.stdout)["harness_started"] is True
    assert "private-invalid-data-root" not in result.output
    probe.assert_called_once()
    assert not default_profile.exists()
    assert not (source.workspace.root / ".runs").exists()


@pytest.mark.parametrize("existing", ["malformed", "different"])
@linux_publication
def test_existing_profile_refusal_after_detection_preserves_bytes_and_known_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: str
) -> None:
    source, _, command, profile = native_handoff(tmp_path, monkeypatch)
    path = Path(command[command.index("--profile") + 1])
    if existing == "malformed":
        path.write_text("private-invalid-existing-profile")
        path.chmod(0o600)
    else:
        save_comparison_profile(
            path,
            profile.model_copy(update={"original_workspace": tmp_path / "private-other-original"}),
        )
    before = path.read_bytes()
    probe = Mock(return_value=(profile, None))
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", probe)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    report = json.loads(result.stdout)
    assert report["error_code"] == "invalid-comparison-session"
    assert report["harness_started"] is True
    assert report["next_action"] == "Check the canonical private profile/run and observation store."
    assert "private-invalid-existing-profile" not in result.output
    assert "private-other-original" not in result.output
    assert path.read_bytes() == before
    probe.assert_called_once()
    assert not (source.workspace.root / ".runs").exists()


@linux_publication
def test_malformed_saved_profile_refuses_before_detection_with_no_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, command, _ = native_handoff(tmp_path, monkeypatch)
    path = Path(command[command.index("--profile") + 1])
    path.write_text("private-invalid-existing-profile")
    path.chmod(0o600)
    before = path.read_bytes()
    command.remove("--detect-capabilities")
    index = command.index("--experiment")
    del command[index : index + 2]
    probe = Mock(side_effect=forbidden)
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", probe)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    result = CliRunner().invoke(app, [*command, "--dry-run", "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "invalid-comparison-session"
    assert json.loads(result.stdout)["harness_started"] is False
    assert "private-invalid-existing-profile" not in result.output
    assert path.read_bytes() == before
    probe.assert_not_called()
    assert not (source.workspace.root / ".runs").exists()


@linux_publication
def test_result_conflict_after_detection_keeps_its_publication_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, command, profile = native_handoff(tmp_path, monkeypatch)
    command = saved_native_handoff(command, profile)
    run_id = "compare-" + "a" * 32
    session = ComparisonSession(
        run_id=run_id,
        run_directory=source.workspace.root / ".runs" / run_id,
        observation_store=tmp_path / "observations.sqlite",
        profile=profile,
        started_at=datetime.now(UTC),
    )
    conflict = ComparisonResultConflict(session)
    monkeypatch.setattr(
        "ithrl.cli.compare.prepare_comparison_profile", Mock(return_value=(profile, None))
    )
    monkeypatch.setattr("ithrl.cli.compare.execute_comparison", Mock(side_effect=conflict))
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    report = json.loads(result.stdout)
    assert report["error_code"] == "result-destination-conflict"
    assert report["harness_started"] is True
    assert report["result_path"] == str(session.result_path)
    assert report["run_state_path"] == str(session.run_directory)
    assert "Preserve the conflicting result file" in report["next_action"]
    assert shlex.split(report["next_command"])[1:] == [
        "compare",
        str(session.run_directory),
        "--resume",
    ]
    assert conflict.session is session
    assert conflict.harness_started is True
    assert not session.run_directory.exists()


@linux_publication
@pytest.mark.parametrize("boundary", ["before-rename", "after-rename"])
def test_directory_sync_failure_reports_whether_the_bundle_was_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    from ithrl.cli import comparison_preparation

    source = inputs(tmp_path)
    before = protected_tree(tmp_path)
    output = tmp_path / "ablation"
    sync = comparison_preparation._sync_directory

    def fail_sync(path: Path) -> None:
        if (path == output.parent) == (boundary == "after-rename"):
            raise OSError("private-sync-error")
        sync(path)

    monkeypatch.setattr(comparison_preparation, "_sync_directory", fail_sync)
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    report = json.loads(result.stdout)
    assert "private-sync-error" not in result.output
    if boundary == "after-rename":
        assert report["error_code"] == "preparation-published-durability-unconfirmed"
        assert "published" in report["message"]
        assert "preserve" in report["message"]
        load_preparation_report(output / "ablation.json")
        published = protected_tree(output)
        retry = CliRunner().invoke(app, arguments(source, output))
        assert json.loads(retry.stdout)["error_code"] == "preparation-output-exists"
        assert protected_tree(output) == published
    else:
        assert report["error_code"] == "comparison-preparation-invalid"
        assert not output.exists()
    assert not list(tmp_path.glob(".ablation-*"))
    after = protected_tree(tmp_path)
    assert {path: after[path] for path in before} == before


@linux_publication
def test_failed_staging_removes_only_its_unpublished_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    before = source.source_profile.read_bytes()

    def failed_write(path: Path, _source: str) -> None:
        raise OSError("private-content-must-not-escape")

    monkeypatch.setattr("ithrl.cli.comparison_preparation.atomic_write", failed_write)
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert "private-content-must-not-escape" not in result.output
    assert not output.exists()
    assert not list(tmp_path.glob(".ablation-*"))
    assert source.source_profile.read_bytes() == before


def test_preparation_output_refuses_reserved_native_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    reserved = tmp_path / "reserved"
    monkeypatch.setattr(
        "ithrl.cli.comparison_preparation.reserved_native_paths", lambda: (reserved,)
    )
    result = CliRunner().invoke(app, arguments(source, reserved / "ablation"))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert not reserved.exists()


@linux_publication
def test_concurrently_created_empty_output_is_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    created_identity: list[tuple[int, int, int]] = []

    def race(staging: Path, destination: Path) -> None:
        destination.mkdir(mode=0o750)
        metadata = destination.lstat()
        created_identity.append((metadata.st_dev, metadata.st_ino, stat.S_IMODE(metadata.st_mode)))
        _publish_directory_noreplace(staging, destination)

    monkeypatch.setattr("ithrl.cli.comparison_preparation._publish_directory_noreplace", race)
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-output-exists"
    metadata = output.lstat()
    assert (metadata.st_dev, metadata.st_ino, stat.S_IMODE(metadata.st_mode)) == created_identity[0]
    assert not list(output.iterdir())
    assert not list(tmp_path.glob(".ablation-*"))


@pytest.mark.parametrize("platform", ["win32", "darwin", "unsupported"])
def test_unavailable_atomic_publication_refuses_before_private_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "absent-parent" / "ablation"
    monkeypatch.setattr("ithrl.cli.comparison_preparation.sys.platform", platform)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.prepare_target_path", forbidden)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.tempfile.mkdtemp", forbidden)
    monkeypatch.setattr("ithrl.cli.comparison_preparation.atomic_write", forbidden)
    result = CliRunner().invoke(app, arguments(source, output))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-atomic-publication-unsupported"
    assert not output.parent.exists()


@linux_publication
def test_profile_verification_rejects_a_changed_report(tmp_path: Path) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    prepare(source, output)
    path = output / "ablation.json"
    frozen = load_preparation_report(path)
    evidence = source.workspace.load()
    configuration = load_comparison_configuration(output / "comparison.toml")
    experiment = parse_experiment_toml((output / "experiment.toml").read_text())
    profile, _ = prepare_comparison_profile(
        source.workspace, configuration, source.original, detect=False, experiment=experiment
    )
    changed = frozen.model_copy(update={"input_file_digests": {"changed": "a" * 64}})
    path.write_text(changed.model_dump_json())
    with pytest.raises(PreparationError, match="preparation-report-changed"):
        validate_preparation_profile(path, profile, evidence, expected_report=frozen)


@pytest.mark.parametrize("schema", [True, 1.0, "1"])
@linux_publication
def test_preparation_report_requires_an_integer_schema(tmp_path: Path, schema: object) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    prepare(source, output)
    raw = json.loads((output / "ablation.json").read_text())
    raw["schema_version"] = schema
    with pytest.raises(ValueError, match="integer 1"):
        ComparisonPreparationReport.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("case_path", "relative/case", "absolute without traversal"),
        ("original_workspace", "/private/../workspace", "absolute without traversal"),
        ("generated_file_digests", {"comparison.toml": "a" * 64}, "both generated"),
        ("input_file_digests", {f"input-{i}": "a" * 64 for i in range(65)}, "count exceeds"),
    ],
)
@linux_publication
def test_preparation_report_rejects_unsafe_paths_and_incomplete_file_bindings(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    prepare(source, output)
    path = output / "ablation.json"
    raw = json.loads(path.read_text())
    raw[field] = value
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match=message):
        ComparisonPreparationReport.model_validate_json(json.dumps(raw))
    with pytest.raises(PreparationError, match="preparation-report-invalid"):
        load_preparation_report(path)


@pytest.mark.parametrize("input_kind", ["profile", "selection", "settings"])
def test_hardlinked_preparation_inputs_refuse_without_publication(
    tmp_path: Path, input_kind: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    command = arguments(source, output)
    if input_kind == "profile":
        path = source.source_profile
    elif input_kind == "selection":
        path = tmp_path / "selection.json"
        path.write_text(
            ContextSelection(removed_context_ids=(source.retained_omission,)).model_dump_json()
        )
        command[command.index("--baseline") + 1] = "retained"
        command += ["--selection", str(path)]
    else:
        path = tmp_path / "settings.toml"
        path.write_text("private-invalid-settings")
        command += ["--settings", str(path)]
    path.chmod(0o600)
    before = path.read_bytes()
    alias = tmp_path / "linked-input"
    os.link(path, alias)
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert json.loads(result.stdout)["error_code"] == "preparation-input-unsafe"
    assert not output.exists()
    assert path.read_bytes() == alias.read_bytes() == before


@pytest.mark.parametrize(
    ("variant", "code"),
    [
        ("execution", "preparation-execution-input-conflict"),
        ("original-baseline", "preparation-baseline-conflict"),
        ("retained-baseline", "preparation-retained-input-required"),
        ("missing-removal", "preparation-removal-required"),
        ("section-span", "preparation-removal-conflict"),
        ("multiple-fields", "preparation-multiple-text-fields"),
        ("duplicate-section", "preparation-section-invalid"),
        ("recorded-workspace", "preparation-workspace-mismatch"),
        ("profile-case", "preparation-profile-case-mismatch"),
        ("workspace-traversal", "preparation-workspace-invalid"),
    ],
)
def test_authoring_conflicts_refuse_without_changing_the_source_profile(
    tmp_path: Path, variant: str, code: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    command = arguments(source, output)
    if variant == "execution":
        command += ["--preflight", str(tmp_path / "absent.json")]
    elif variant == "original-baseline":
        command += ["--proposal"]
    elif variant == "retained-baseline":
        command[command.index("--baseline") + 1] = "retained"
    elif variant == "profile-case":
        profile = load_comparison_profile(source.source_profile).model_copy(
            update={"case_path": tmp_path / "other-case"}
        )
        source.source_profile.write_text(profile.model_dump_json())
    elif variant == "workspace-traversal":
        command[command.index("--original-workspace") + 1] = str(source.original / "..")
    elif variant == "recorded-workspace":
        profile = load_comparison_profile(source.source_profile).model_copy(
            update={"original_workspace": source.original}
        )
        source.source_profile.write_text(profile.model_dump_json())
        other = tmp_path / "other-original"
        other.mkdir(mode=0o700)
        command[command.index("--original-workspace") + 1] = str(other)
    else:
        index = command.index("--remove")
        del command[index : index + 2]
        if variant == "section-span":
            command += ["--section", "private:0:section", "--span", "private:0:1"]
        elif variant == "multiple-fields":
            command += ["--section", "private:0:section", "--section", "private:1:section"]
        elif variant == "duplicate-section":
            catalog = source.workspace.load().text_sections()[0]
            selector = f"{catalog.context_id}:{catalog.content_index}:{catalog.sections[0].id}"
            command += ["--section", selector, "--section", selector]
    before = source.source_profile.read_bytes()
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.USAGE, result.output
    report = json.loads(result.stdout)
    assert report["error_code"] == code
    if variant == "missing-removal":
        assert "CASE/context.jsonl" in report["message"]
        assert "ithrl inspect sections CASE" in report["message"]
        assert "ithrl inspect tool CASE" in report["message"]
    assert source.source_profile.read_bytes() == before
    assert "private:0:section" not in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    "sink", ["profile", "selection", pytest.param("report", marks=linux_publication), "preflight"]
)
@pytest.mark.parametrize("variant", ["duplicate", "nonfinite", "depth"])
def test_private_json_policy_runs_before_typed_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sink: str, variant: str
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    command = arguments(source, output)
    if sink == "profile":
        path = source.source_profile
        parser = ComparisonProfile
        duplicate_key = "case_path"
    elif sink == "selection":
        path = tmp_path / "selection.json"
        path.write_text(
            ContextSelection(removed_context_ids=(source.retained_omission,)).model_dump_json()
        )
        path.chmod(0o600)
        command[command.index("--baseline") + 1] = "retained"
        command += ["--selection", str(path)]
        parser = ContextSelection
        duplicate_key = "removed_context_ids"
    elif sink == "preflight":
        receipt = recorded_receipt(tmp_path / "recorded", "copilot")
        path = receipt.receipt
        index = command.index("--profile")
        del command[index : index + 2]
        command[2] = str(receipt.workspace.root)
        command[command.index("--remove") + 1] = receipt.remove
        command[command.index("--original-workspace") + 1] = str(receipt.original)
        command += ["--preflight", str(receipt.receipt), "--experiment", str(receipt.experiment)]
        parser = NativePreparationReceipt
        duplicate_key = "source_plan"
    else:
        summary = prepare(source, output)
        command = [*shlex.split(summary["next_command"])[1:], "--format", "json"]
        path = output / "ablation.json"
        parser = ComparisonPreparationReport
        duplicate_key = "case_path"
    raw = path.read_text()
    if variant == "duplicate":
        raw = "{" + json.dumps(duplicate_key) + ': "private-json-marker",' + raw[1:]
    elif variant == "nonfinite":
        raw = '{"private-json-marker": NaN,' + raw[1:]
    else:
        raw = '{"private-json-marker":' + "[" * 130 + "0" + "]" * 130 + "," + raw[1:]
    path.write_text(raw)
    parse = Mock(side_effect=AssertionError("typed parsing preceded private JSON validation"))
    monkeypatch.setattr(parser, "model_validate_json", parse)
    result = CliRunner().invoke(app, command)
    assert result.exit_code == (ExitCode.UNSUPPORTED if sink == "report" else ExitCode.USAGE), (
        result.output
    )
    parse.assert_not_called()
    assert "private-json-marker" not in result.output
    if sink == "preflight":
        assert json.loads(result.stdout)["error_code"] == "invalid-preflight-receipt"


@pytest.mark.parametrize("objective", ["repair", "degradation"])
@pytest.mark.parametrize("aligned", [True, False], ids=["aligned", "reversed"])
@linux_publication
def test_calibration_gates_follow_the_positive_and_negative_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, objective: str, aligned: bool
) -> None:
    source = inputs(tmp_path)
    evidence = source.workspace.load()
    old = load_comparison_profile(source.source_profile)
    # The same removal loses BLUE but gains the fake runner's declared fallback.
    # This gives opposite match patterns under two prospective, fixed predicates.
    reference_matches = 2 if (objective == "degradation") == aligned else 0
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(
            text_equals="BLUE" if reference_matches else "Target behavior not emitted."
        ),
        oracle=old.experiment.oracle,
        runner=FakeRunnerConfig(required_markers=("A",), final_text="BLUE"),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    profile, _ = prepare_comparison_profile(
        source.workspace,
        old.configuration,
        None,
        detect=False,
        experiment=experiment,
    )
    source.source_profile.write_text(profile.model_dump_json())
    output = tmp_path / "ablation"
    prepared = CliRunner().invoke(app, [*arguments(source, output), "--objective", objective])
    assert prepared.exit_code == ExitCode.SUCCESS, prepared.output
    configuration = load_comparison_configuration(output / "comparison.toml")
    assert configuration.calibration.positive_minimum_matches == 2
    assert configuration.calibration.negative_maximum_matches == 0
    summary = json.loads(prepared.stdout)
    command = shlex.split(summary["next_command"])[1:]
    command.remove("--dry-run")
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    result = CliRunner().invoke(
        app,
        [
            *command,
            "--calibration-only",
            "--observation-store",
            str(tmp_path / "observations.sqlite"),
            "--format",
            "json",
        ],
    )
    expected_exit = ExitCode.SUCCESS if aligned else ExitCode.INCONCLUSIVE
    assert result.exit_code == expected_exit, result.output
    report = json.loads(result.stdout)
    assert report["status"] == ("calibrated" if aligned else "calibration-failed")
    assert report["calibration_reference"]["matches"] == reference_matches
    assert report["calibration_candidate"]["matches"] == 2 - reference_matches
    assert report["confirmation_reference"] is None
    assert report["confirmation_candidate"] is None
    assert report["usage"]["actual_provider_calls"] == 0
    assert source.workspace.load().digest == evidence.digest


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@linux_publication
def test_canonical_receipt_and_exact_experiment_prepare_without_runtime_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.observations.ObservationStore.__init__", forbidden)
    source = recorded_receipt(tmp_path / "recorded", harness)
    receipt = NativePreparationReceipt.from_json(source.receipt.read_text())
    output = tmp_path / "ablation"
    command = [
        "prepare",
        "compare",
        str(source.workspace.root),
        "--baseline",
        "original",
        "--remove",
        source.remove,
        "--preflight",
        str(source.receipt),
        "--experiment",
        str(source.experiment),
        "--original-workspace",
        str(source.original),
        "--output",
        str(output),
        "--calibration-samples",
        "2",
        "--confirmation-samples",
        "20",
        "--positive-minimum-matches",
        "2",
        "--negative-maximum-matches",
        "0",
        "--alpha",
        "0.05",
        "--minimum-effect",
        "0.1",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "1000",
        "--max-wall-time",
        "10000",
        "--format",
        "json",
    ]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    summary = json.loads(result.stdout)
    assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert summary["budget"]["planned_provider_calls"] == (
        44 * receipt.source_plan.resource_limits.max_provider_calls
    )
    assert summary["budget"]["planned_wall_time_seconds"] > 0
    report = load_preparation_report(output / "ablation.json")
    assert report.input_experiment_digest == receipt.source_plan.experiment_digest
    assert (
        report.max_provider_calls_per_attempt
        == receipt.source_plan.resource_limits.max_provider_calls
    )
    assert (output / "experiment.toml").read_text() == source.experiment.read_text()
    next_command = shlex.split(summary["next_command"])
    assert next_command[next_command.index("--max-provider-calls-per-attempt") + 1] == str(
        receipt.source_plan.resource_limits.max_provider_calls
    )
    assert "--detect-capabilities" in next_command
    assert not (source.workspace.root / ".runs").exists()


def graded_profile(source: Inputs) -> ComparisonProfile:
    """Construct consistent saved facts without validating a grader or native runtime."""

    profile = load_comparison_profile(source.source_profile)
    grading = PatchGradingConfig(
        bundle_path=str(source.original / "unopened-bundle"),
        bundle_digest="a" * 64,
        environment_path=str(source.original / "unopened-environment"),
        environment_digest="b" * 64,
        implementation_digest="c" * 64,
        timeout_seconds=1,
    )
    experiment = profile.experiment.model_copy(
        update={"target": FinalResponseTarget(), "grading": grading}
    )
    limits = profile.execution_plan.resource_limits.model_copy(update={"max_wall_time_seconds": 30})
    plan = profile.execution_plan.model_copy(
        update={
            "experiment_digest": experiment.digest,
            "target_digest": experiment.target.digest,
            "target_type": "final-response",
            "grading": grading,
            "resource_limits": limits,
        }
    )
    configuration = profile.configuration.model_copy(
        update={
            "limits": profile.configuration.limits.model_copy(
                update={"attempt_timeout_seconds": 30}
            )
        }
    )
    binding = profile.binding.model_copy(
        update={
            "procedure": configuration.procedure,
            "reference": profile.binding.reference.model_copy(
                update={"execution_plan_digest": plan.digest}
            ),
            "candidate": profile.binding.candidate.model_copy(
                update={"execution_plan_digest": plan.digest}
            ),
        }
    )
    identity = profile.identity.model_copy(
        update={
            "experiment_digest": experiment.digest,
            "execution_plan_digest": plan.digest,
            "target_digest": experiment.target.digest,
            "algorithm_digest": configuration.policy_digest,
        }
    )
    changed = profile.model_copy(
        update={
            "experiment": experiment,
            "execution_plan": plan,
            "configuration": configuration,
            "binding": binding,
            "identity": identity,
            "original_workspace": source.original,
        }
    )
    return ComparisonProfile.model_validate_json(changed.model_dump_json())


@pytest.mark.parametrize("saved_profile", [False, True])
@linux_publication
def test_handcrafted_graded_handoff_refuses_before_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved_profile: bool
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    command = shlex.split(summary["next_command"])[1:]
    profile = graded_profile(source)
    from ithrl.cli.comparison_preparation import _configuration_toml

    configuration = output / "comparison.toml"
    experiment = output / "experiment.toml"
    configuration.write_text(_configuration_toml(profile.configuration))
    experiment.write_text(profile.experiment.to_toml())
    path = output / "ablation.json"
    raw = json.loads(path.read_text())
    raw.update(
        input_experiment_digest=profile.experiment.digest,
        projected_experiment_digest=profile.experiment.digest,
        execution_plan_digest=profile.execution_plan.digest,
        configuration_digest=profile.configuration.digest,
        binding_digest=profile.binding.digest,
        generated_file_digests={
            item.name: hashlib.sha256(item.read_bytes()).hexdigest()
            for item in (configuration, experiment)
        },
    )
    path.write_text(json.dumps(raw))
    if saved_profile:
        saved = tmp_path / "graded-profile.json"
        save_comparison_profile(saved, profile)
        index = command.index("--experiment")
        del command[index : index + 2]
        command += ["--profile", str(saved)]
    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", forbidden)
    monkeypatch.setattr("ithrl.cli.native.native_selection", forbidden)
    monkeypatch.setattr("ithrl.execution.preflight.resolve_execution_plan", forbidden)
    monkeypatch.setattr("ithrl.execution.preflight.validate_grading", forbidden)
    monkeypatch.setattr("ithrl.execution.preflight.validate_grading_runtime", forbidden)
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert json.loads(result.stdout)["error_code"] == "graded-comparison-preparation-unsupported"
    assert not (source.workspace.root / ".runs").exists()


@linux_publication
def test_omitted_request_cap_is_forwarded_from_the_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    path = output / "ablation.json"
    raw = json.loads(path.read_text())
    raw["max_provider_calls_per_attempt"] = 3
    path.write_text(json.dumps(raw))
    # Only observe the handoff argument. Stop before fake/native admission, since
    # this changed unauthenticated report no longer matches the saved fake plan.
    calls = []

    def record(*_args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["max_provider_calls_per_attempt"])
        raise ComparisonInputRefusal("recorded-cap-observed")

    monkeypatch.setattr("ithrl.cli.compare.prepare_comparison_profile", record)
    result = CliRunner().invoke(
        app, [*shlex.split(summary["next_command"])[1:], "--format", "json"]
    )
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    assert calls == [3]
    assert json.loads(result.stdout)["error_code"] == "recorded-cap-observed"


@linux_publication
def test_detection_next_command_preserves_explicit_observation_store(tmp_path: Path) -> None:
    source = inputs(tmp_path)
    output = tmp_path / "ablation"
    summary = prepare(source, output)
    command = shlex.split(summary["next_command"])[1:]
    command.remove("--dry-run")
    store = tmp_path / "private/observations.sqlite"
    result = CliRunner().invoke(
        app,
        [
            *command,
            "--detect-capabilities",
            "--profile",
            str(tmp_path / "detected.json"),
            "--observation-store",
            str(store),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["status"] == "detected"
    next_command = shlex.split(report["next_command"])
    assert next_command[next_command.index("--observation-store") + 1] == str(store)
    assert not store.exists()
