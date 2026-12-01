"""Provider-free four-cell authoring, review gates and offline inspection."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.cli import app
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import save_comparison_profile
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.experiment import parse_experiment_toml
from ithrl.interactions.preparation import load_interaction_profile
from ithrl.mutation import ContextSelection
from ithrl.synthetic import extract_inference

type Inputs = tuple[CaseWorkspace, Path, tuple[str, str]]


@pytest.fixture
def inputs(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    editable = tuple(
        node.id for node in evidence.context.nodes if node.mutable and not node.protected
    )
    arm = {"required_valid": 3, "max_attempts": 3}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [editable[0]]},
                "calibration": {
                    "reference": arm,
                    "candidate": arm,
                    "positive_minimum_matches": 2,
                    "negative_maximum_matches": 1,
                },
                "confirmation": {"reference": arm, "candidate": arm, "alpha": 0.05},
                "minimum_effect": 0.1,
                "seed": 1,
                "eligibility_policy": "independent-safe-preaccept-only",
                "freshness_seconds": 3600,
                "limits": {
                    "max_provider_calls": 0,
                    "max_wall_time_seconds": 1000,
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
        experiment=parse_experiment_toml(evidence.default_experiment),
    )
    source = tmp_path / "source.json"
    save_comparison_profile(source, profile)
    return workspace, source, (editable[0], editable[2])


def arguments(inputs: Inputs, output: Path) -> list[str]:
    workspace, source, (a, b) = inputs
    return [
        "prepare",
        "interaction",
        str(workspace.root),
        "--profile",
        str(source),
        "--output",
        str(output),
        "--component-a",
        a,
        "--component-b",
        b,
        "--direction",
        "positive",
        "--threshold",
        "0.1",
        "--alpha",
        "0.05",
        "--samples",
        "20",
        "--seed",
        "1",
        "--freshness",
        "3600",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "1000",
        "--format",
        "json",
    ]


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_prepare_and_dry_run_are_provider_free(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import native
    from ithrl.observations import ObservationStore

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    store = Mock(side_effect=AssertionError("store access forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    monkeypatch.setattr(ObservationStore, "initialize", store)
    workspace, source, _ = inputs
    original = source.read_bytes()
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(inputs, output))
    assert prepared.exit_code == 0, prepared.output
    report = json.loads(prepared.output)
    assert report["coordinates"] == "retained-components-a-b"
    assert [cell["cell"] for cell in report["cells"]] == ["11", "10", "01", "00"]
    assert len({cell["candidate_digest"] for cell in report["cells"]}) == 4
    assert report["confirmation_samples_per_cell"] == 20
    assert report["calibration_samples_per_cell"] == 3
    assert report["maximum_attempts"] == 92
    assert report["tail_error_per_cell"] == 0.0125
    assert report["provider_calls"] == report["actions_executed"] == 0
    assert report["status"] == "structurally-prepared; native-admission-unchecked"
    assert str(tmp_path) not in prepared.output
    assert source.read_bytes() == original
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o700
        assert stat.S_IMODE((output / "profile.json").stat().st_mode) == 0o600
    dry = runner.invoke(
        app, ["interaction", "calibrate", str(output), "--dry-run", "--format", "json"]
    )
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.output) == report
    assert not (workspace.root / ".runs").exists()
    detect.assert_not_called()
    store.assert_not_called()


def test_missing_settings_are_actionable(inputs: Inputs, tmp_path: Path) -> None:
    workspace, source, _ = inputs
    result = CliRunner().invoke(
        app,
        [
            "prepare",
            "interaction",
            str(workspace.root),
            "--profile",
            str(source),
            "--output",
            str(tmp_path / "plan"),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "interaction-settings-required"
    for flag in (
        "--component-a",
        "--component-b",
        "--direction",
        "--threshold",
        "--samples",
        "--max-wall-time",
    ):
        assert flag in report["message"]


@pytest.mark.parametrize("command", [["interaction", "unknown"], ["interaction", "calibrate"]])
def test_invalid_command_line_has_json_envelope(command: list[str]) -> None:
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == 2
    report = json.loads(result.output)
    assert report["command"] == "interaction"
    assert report["error_code"] == "invalid-command-line"


@pytest.mark.parametrize(
    ("command", "option", "choices"),
    [
        (["inspect", "interaction", "result.json"], "--cell", ("11", "10", "01", "00")),
        (["prepare", "interaction", "case"], "--direction", ("positive", "negative")),
    ],
)
def test_json_choice_errors_show_declared_options_without_private_rejected_values(
    command: list[str], option: str, choices: tuple[str, ...]
) -> None:
    private = "/PRIVATE_CASE_PATH/secret-session.json"
    result = CliRunner().invoke(app, [*command, option, private, "--format", "json"])
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "invalid-command-line"
    assert option in report["message"]
    assert all(choice in report["message"] for choice in choices)
    assert private not in result.output


def test_json_range_errors_direct_the_operator_to_declared_constraints() -> None:
    result = CliRunner().invoke(
        app, ["prepare", "interaction", "case", "--alpha", "2", "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "invalid-command-line"
    assert "--alpha" in report["message"]
    assert "--help" in report["message"]
    assert "2" not in report["message"]


@pytest.mark.parametrize("which", ["profile", "selection"])
@pytest.mark.parametrize("corruption", ["duplicate", "nonfinite", "depth"])
def test_private_json_is_strict_before_typed_parsing(
    inputs: Inputs, tmp_path: Path, which: str, corruption: str
) -> None:
    workspace, source, _ = inputs
    values = arguments(inputs, tmp_path / "plan")
    if which == "selection":
        source = tmp_path / "selection.json"
        atomic_write(source, ContextSelection().model_dump_json())
        values.extend(["--selection", str(source)])
    text = source.read_text()
    if corruption == "duplicate":
        text = text.replace(
            "{",
            '{"removed_context_ids":["foreign"],'
            if which == "selection"
            else '{"schema_version":2,',
            1,
        )
        assert json.loads(text) == json.loads(source.read_text())
    elif corruption == "nonfinite":
        text = text.replace("{", '{"private_marker":NaN,', 1)
    else:
        text = '{"private_marker":' + "[" * 130 + "0" + "]" * 130 + "," + text[1:]
    source.write_text(text)
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    assert "private_marker" not in result.output
    assert str(workspace.root) not in result.output
    assert not (tmp_path / "plan").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_settings_overrides_and_common_omission(inputs: Inputs, tmp_path: Path) -> None:
    workspace, _, _ = inputs
    omitted = workspace.load().context.nodes[1].id
    selection = tmp_path / "selection.json"
    atomic_write(selection, ContextSelection(removed_context_ids=(omitted,)).model_dump_json())
    settings = tmp_path / "settings.toml"
    atomic_write(
        settings, "samples = 40\nthreshold = 0.2\n[limits]\nmax_wall_time_seconds = 5000\n"
    )
    output = tmp_path / "plan"
    result = CliRunner().invoke(
        app,
        [*arguments(inputs, output), "--selection", str(selection), "--settings", str(settings)],
    )
    assert result.exit_code == 0, result.output
    profile = load_interaction_profile(output)
    assert profile.configuration.samples == 20
    assert profile.configuration.threshold == 0.1
    assert profile.configuration.common_removed_context_ids == (omitted,)
    assert all(omitted in cell.candidate.removed_context_ids for cell in profile.cells)


@pytest.mark.parametrize(
    "settings",
    ["[background]\nedits=[]", 'common_removed_context_ids = ["private"]', "limits=7", "samples=["],
)
def test_invalid_settings_are_content_safe(inputs: Inputs, tmp_path: Path, settings: str) -> None:
    path = tmp_path / "settings.toml"
    atomic_write(path, settings)
    result = CliRunner().invoke(
        app, [*arguments(inputs, tmp_path / "plan"), "--settings", str(path)]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] in {
        "interaction-background-selection-required",
        "interaction-input-invalid",
    }
    assert str(tmp_path) not in result.output


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_plan_publication_never_overwrites(inputs: Inputs, tmp_path: Path) -> None:
    runner = CliRunner()
    output = tmp_path / "plan"
    first = runner.invoke(app, arguments(inputs, output))
    assert first.exit_code == 0, first.output
    before = (output / "profile.json").read_bytes()
    second = runner.invoke(app, arguments(inputs, output))
    assert second.exit_code == 2
    assert (output / "profile.json").read_bytes() == before


@pytest.fixture(params=["codex", "copilot"])
def native_receipt(tmp_path: Path, request: pytest.FixtureRequest) -> tuple[Inputs, Path]:
    from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
    from ithrl.experiment import (
        NativeRunnerConfig,
        SampledCalibrationPhase,
        SampledExperimentDefinition,
    )
    from ithrl.preparation import NativePreparationReceipt
    from native_support import codex, copilot

    root = tmp_path / "recorded"
    root.mkdir(mode=0o700)
    if request.param == "codex":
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
        runner=NativeRunnerConfig(type=request.param, required_capability_digest=capability.digest),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="recorded-native-facts",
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
    receipt = root / "receipt.json"
    atomic_write(
        receipt,
        NativePreparationReceipt.create(report.plan, experiment, original).model_dump_json(),
    )
    exact = root / "experiment.toml"
    atomic_write(exact, experiment.to_toml())
    editable = tuple(
        node.id for node in evidence.context.nodes if node.mutable and not node.protected
    )
    return (workspace, receipt, (editable[0], editable[1])), exact


def receipt_arguments(native_receipt: tuple[Inputs, Path], output: Path) -> list[str]:
    inputs, exact = native_receipt
    values = arguments(inputs, output)
    values[values.index("--profile")] = "--preflight"
    values[values.index("--max-provider-calls") + 1] = "1000"
    values[values.index("--max-wall-time") + 1] = "50000"
    values[values.index("--freshness") + 1] = "86400"
    return [*values, "--experiment", str(exact)]


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_receipt_preparation_and_native_ack_gate(
    native_receipt: tuple[Inputs, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import native

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 0, result.output
    dry = runner.invoke(
        app, ["interaction", "calibrate", str(output), "--dry-run", "--format", "json"]
    )
    assert dry.exit_code == 0, dry.output
    executing = runner.invoke(app, ["interaction", "calibrate", str(output), "--format", "json"])
    assert executing.exit_code == 2, executing.output
    assert (
        json.loads(executing.output)["error_code"]
        == "interaction-execution-acknowledgment-required"
    )
    assert not (native_receipt[0][0].root / ".runs").exists()
    detect.assert_not_called()


@pytest.mark.parametrize("corruption", ["duplicate", "nonfinite", "depth"])
def test_receipt_json_is_strict_before_typed_parsing(
    native_receipt: tuple[Inputs, Path], tmp_path: Path, corruption: str
) -> None:
    receipt = native_receipt[0][1]
    text = receipt.read_text()
    if corruption == "duplicate":
        text = text.replace("{", '{"schema_version":2,', 1)
    elif corruption == "nonfinite":
        text = text.replace("{", '{"private_marker":NaN,', 1)
    else:
        text = '{"private_marker":' + "[" * 130 + "0" + "]" * 130 + "," + text[1:]
    receipt.write_text(text)
    result = CliRunner().invoke(app, receipt_arguments(native_receipt, tmp_path / "plan"))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "invalid-preflight-receipt"
    assert "private_marker" not in result.output
    assert not (tmp_path / "plan").exists()


@pytest.mark.parametrize("mutation", ["append-profile", "replace-case"])
def test_changed_captured_input_refuses_publication(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    from typing import Any

    from ithrl.cli import interactions
    from ithrl.interactions.contracts import InteractionProfile

    workspace, source, _ = inputs
    original = interactions.bind_interaction_profile
    replacement = None
    if mutation == "replace-case":
        trace = json.loads(
            (Path(__file__).parents[1] / "fixtures/synthetic-trace.json").read_text()
        )
        trace["inferences"][0]["request"]["input"].insert(0, {"role": "user", "content": "EXTRA"})
        trace_file = tmp_path / "changed-trace.json"
        trace_file.write_text(json.dumps(trace))
        replacement = extract_inference(
            trace_file,
            inference_call_id="synthetic-ac-001",
            case_path=tmp_path / "replacement-case",
        )

    def changed(*args: Any, **kwargs: Any) -> InteractionProfile:
        profile = original(*args, **kwargs)
        if replacement is None:
            source.write_text(source.read_text() + "\n")
        else:
            workspace.root.rename(tmp_path / "previous-case")
            replacement.root.rename(workspace.root)
        return profile

    monkeypatch.setattr(interactions, "bind_interaction_profile", changed)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == (
        "interaction-input-changed"
        if mutation == "append-profile"
        else "interaction-source-changed"
    )
    assert not output.exists()


@pytest.mark.parametrize("option", ["--preflight", "--experiment"])
def test_conflicting_execution_inputs_refuse(inputs: Inputs, tmp_path: Path, option: str) -> None:
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, [*arguments(inputs, output), option, "PRIVATE_PATH"])
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "interaction-execution-input-conflict"
    assert "PRIVATE_PATH" not in result.output
    assert not output.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("as_file", [False, True])
@pytest.mark.parametrize("double_slash", [False, True])
def test_dry_run_protects_plan_and_store_sidecars(
    inputs: Inputs, tmp_path: Path, as_file: bool, double_slash: bool
) -> None:
    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, arguments(inputs, output))
    assert result.exit_code == 0, result.output
    source = output / "profile.json" if as_file else output
    if double_slash:
        source = Path("//" + str(source).lstrip("/"))
    before = (output / "profile.json").read_bytes()
    refused = runner.invoke(
        app,
        [
            "interaction",
            "calibrate",
            str(source),
            "--dry-run",
            "--observation-store",
            str(output / "observations.sqlite"),
            "--format",
            "json",
        ],
    )
    assert refused.exit_code == 2, refused.output
    assert json.loads(refused.output)["error_code"] == "interaction-observation-store-overlap"
    assert (output / "profile.json").read_bytes() == before
    assert not (output / "observations.sqlite").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(("direction", "expected_code"), [("positive", 0), ("negative", 4)])
def test_staged_workflow_offline_inspection_and_terminal_non_replay(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    direction: str,
    expected_code: int,
) -> None:
    from ithrl.cli import interactions
    from ithrl.interactions.storage import InteractionStateFile
    from ithrl.observations import ObservationStore

    workspace, _, _ = inputs
    output = tmp_path / "plan"
    store = tmp_path / "observations.sqlite"
    runner = CliRunner()
    values = arguments(inputs, output)
    values[values.index("--direction") + 1] = direction
    # This deterministic contrast is decisive at thirteen per cell; keep real
    # persistence bounded while exercising the complete four-cell lifecycle.
    values[values.index("--samples") + 1] = "13"
    prepared = runner.invoke(app, values)
    assert prepared.exit_code == 0, prepared.output
    calibrated = runner.invoke(
        app,
        [
            "interaction",
            "calibrate",
            str(output),
            "--observation-store",
            str(store),
            "--format",
            "json",
        ],
    )
    assert calibrated.exit_code == 0, calibrated.output
    report = json.loads(calibrated.output)
    assert report["phase"] == "review"
    assert report["confirmed"] is None
    assert [cell["counts"]["calibration"]["matches"] for cell in report["cells"]] == [3, 0, 0, 0]
    run = workspace.root / ".runs" / report["run_id"]
    result_path = workspace.root / "results" / (report["run_id"] + ".json")
    published = result_path.read_bytes()
    resumed = runner.invoke(app, ["interaction", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.output)["phase"] == "review"
    state_file = InteractionStateFile.open(run)
    with state_file.acquire_lock():
        state = state_file.load(ObservationStore(store))
        assert state.phase == "review"
        assert state.confirmation_opened_at is None
    confirmed = runner.invoke(app, ["interaction", "confirm", str(run), "--format", "json"])
    assert confirmed.exit_code == expected_code, confirmed.output
    final_report = json.loads(confirmed.output)
    assert final_report["phase"] == "complete"
    assert final_report["confirmed"] is (direction == "positive")
    assert final_report["estimate"] == pytest.approx(1.0)
    assert result_path.read_bytes() != published
    final_bytes = result_path.read_bytes()

    runtime = Mock(side_effect=AssertionError("terminal native setup forbidden"))
    monkeypatch.setattr(interactions, "_prepare_runtime", runtime)
    for action in ("confirm", "resume"):
        repeated = runner.invoke(app, ["interaction", action, str(run), "--format", "json"])
        assert repeated.exit_code == expected_code, repeated.output
        assert json.loads(repeated.output) == final_report
        assert result_path.read_bytes() == final_bytes
    runtime.assert_not_called()
    database = Mock(side_effect=AssertionError("offline database access forbidden"))
    monkeypatch.setattr(ObservationStore, "__init__", database)
    for path in (run, result_path):
        inspected = runner.invoke(app, ["inspect", "interaction", str(path), "--format", "json"])
        assert inspected.exit_code == 0, inspected.output
        assert json.loads(inspected.output) == final_report
    one_cell = runner.invoke(
        app, ["inspect", "interaction", str(result_path), "--cell", "10", "--format", "json"]
    )
    assert one_cell.exit_code == 0, one_cell.output
    assert [cell["cell"] for cell in json.loads(one_cell.output)["cells"]] == ["10"]
    assert str(tmp_path) not in confirmed.output
    database.assert_not_called()


def _unstarted_run(inputs: Inputs, tmp_path: Path):
    from ithrl.cli.interactions import _prepare_runtime
    from ithrl.interactions.engine import create_interaction_run
    from ithrl.observations import ObservationStore

    workspace, _, _ = inputs
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 0, result.output
    profile = load_interaction_profile(output)
    evidence, prepared = _prepare_runtime(profile, acknowledged=False)
    store = ObservationStore(tmp_path / "store.sqlite")
    store.initialize()
    return create_interaction_run(
        case_path=workspace.root, evidence=evidence, prepared=prepared, profile=profile, store=store
    ), store


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_bound_hot_store_recovery_preserves_identity_without_initializing(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import interactions
    from ithrl.observations import ObservationStore, ObservationStoreRecoveryRequiredError
    from storage_support import leave_hot_journal

    state_file, store = _unstarted_run(inputs, tmp_path)
    before = store.path.read_bytes()
    metadata = store.path.stat()
    identity = (metadata.st_dev, metadata.st_ino)
    leave_hot_journal(store.path)
    with pytest.raises(ObservationStoreRecoveryRequiredError):
        store.validate_existing()
    initialized = Mock(side_effect=AssertionError("recovery must not initialize"))
    executed = Mock()
    monkeypatch.setattr(ObservationStore, "initialize", initialized)
    monkeypatch.setattr(interactions, "_execute", executed)
    result = CliRunner().invoke(
        app, ["interaction", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    assert store.path.read_bytes() == before
    assert (store.path.stat().st_dev, store.path.stat().st_ino) == identity
    store.validate_existing()
    initialized.assert_not_called()
    executed.assert_called_once()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    "condition", ["unbound-plan", "terminal", "missing-identity", "replaced", "unsupported"]
)
def test_hot_store_requires_active_bound_authority(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    from ithrl.cli import interactions
    from ithrl.interactions.storage import replace_state
    from ithrl.observations import ObservationStore, ObservationStoreError
    from storage_support import leave_hot_journal

    state_file, store = _unstarted_run(inputs, tmp_path)
    if condition == "terminal":
        with state_file.acquire_lock():
            state = state_file.load(store)
            state_file.write(replace_state(state, phase="stopped", refusal="ineligible-block"))
    elif condition == "missing-identity":
        payload = json.loads(state_file.path.read_text())
        del payload["observation_store_identity"]
        state_file.path.write_text(json.dumps(payload))
    elif condition == "replaced":
        replacement = tmp_path / "replacement.sqlite"
        replacement.write_bytes(store.path.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(store.path)
    leave_hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes())
    recover = Mock(
        side_effect=ObservationStoreError("PRIVATE_RECOVERY_DIAGNOSTIC")
        if condition == "unsupported"
        else AssertionError("unbound recovery forbidden")
    )
    runtime = Mock(side_effect=AssertionError("runtime setup forbidden"))
    monkeypatch.setattr(ObservationStore, "recover_existing", recover)
    monkeypatch.setattr(interactions, "_prepare_runtime", runtime)
    command = (
        ["interaction", "calibrate", str(tmp_path / "plan"), "--observation-store", str(store.path)]
        if condition == "unbound-plan"
        else ["interaction", "resume", str(state_file.path.parent)]
    )
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert (
        report["error_code"]
        == {
            "unbound-plan": "interaction-unbound-store-recovery-unsupported",
            "terminal": "interaction-recovery-required",
            "missing-identity": "interaction-observation-store-unbound",
            "replaced": "interaction-observation-store-unbound",
            "unsupported": "interaction-store-recovery-unsupported",
        }[condition]
    )
    assert (store.path.read_bytes(), journal.read_bytes()) == before
    if condition == "unsupported":
        recover.assert_called_once()
        assert "PRIVATE_RECOVERY_DIAGNOSTIC" not in result.output
    else:
        recover.assert_not_called()
    runtime.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_native_hot_store_requires_ack_before_recovery_or_preflight(
    native_receipt: tuple[Inputs, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import NoReturn

    from ithrl.cli import interactions
    from ithrl.context import content_digest
    from ithrl.interactions.contracts import InteractionProfile
    from ithrl.interactions.engine import create_interaction_run
    from ithrl.observations import ObservationIdentity, ObservationStore
    from ithrl.runner import PreparedAttempt
    from ithrl.workflow import PreparedExperiment
    from storage_support import leave_hot_journal

    class RecordedNativeRunner:
        def __init__(self, profile: InteractionProfile) -> None:
            self.fingerprint = profile.execution_plan.runner_fingerprint
            self.capability_profile = profile.execution_plan.capability

        def candidate_materialization_digest(self, attempt: PreparedAttempt) -> str:
            return content_digest(attempt.candidate.model_dump(mode="json"))

        async def run(
            self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
        ) -> NoReturn:
            raise AssertionError("recorded native stub must never execute")

    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 0, result.output
    profile = load_interaction_profile(output)
    plan = profile.execution_plan
    evidence = native_receipt[0][0].load()
    prepared = PreparedExperiment(
        experiment=profile.experiment,
        runner=RecordedNativeRunner(profile),
        execution_plan=plan,
        safety_policy=plan.safety_policy,
        resource_limits=plan.resource_limits,
        identity=ObservationIdentity(
            case_digest=plan.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=plan.runner_fingerprint,
            execution_plan_digest=plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=profile.configuration.digest,
        ),
    )
    store = ObservationStore(tmp_path / "store.sqlite")
    store.initialize()
    original = store.path.read_bytes()
    state_file = create_interaction_run(
        case_path=profile.case_path,
        evidence=evidence,
        prepared=prepared,
        profile=profile,
        store=store,
    )
    leave_hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes())
    recovery = ObservationStore.recover_existing
    identities: list[tuple[int, int]] = []

    def tracked(self: ObservationStore, *, expected_identity: tuple[int, int]) -> None:
        identities.append(expected_identity)
        recovery(self, expected_identity=expected_identity)

    monkeypatch.setattr(ObservationStore, "recover_existing", tracked)
    preflight = Mock(side_effect=AssertionError("preflight before acknowledgement forbidden"))
    monkeypatch.setattr(interactions, "_prepare_runtime", preflight)
    values = ["interaction", "resume", str(state_file.path.parent), "--format", "json"]
    refused = runner.invoke(app, values)
    assert refused.exit_code == 2, refused.output
    report = json.loads(refused.output)
    assert report["error_code"] == "interaction-execution-acknowledgment-required"
    assert report["provider_call_accounting"] == "unknown"
    assert (store.path.read_bytes(), journal.read_bytes()) == before
    assert identities == []
    preflight.assert_not_called()
    preflight = Mock(return_value=(evidence, prepared))
    executed = Mock()
    monkeypatch.setattr(interactions, "_prepare_runtime", preflight)
    monkeypatch.setattr(interactions, "_execute", executed)
    resumed = runner.invoke(app, [*values, "--acknowledge-model-execution"])
    assert resumed.exit_code == 0, resumed.output
    assert identities == [(store.path.stat().st_dev, store.path.stat().st_ino)]
    assert store.path.read_bytes() == original
    preflight.assert_called_once_with(profile, acknowledged=True)
    executed.assert_called_once()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_confirmation_requires_calibration_review_before_runtime_setup(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import interactions

    state_file, store = _unstarted_run(inputs, tmp_path)
    before = state_file.path.read_bytes(), store.path.read_bytes()
    runtime = Mock(side_effect=AssertionError("unreviewed runtime setup forbidden"))
    monkeypatch.setattr(interactions, "_prepare_runtime", runtime)
    result = CliRunner().invoke(
        app, ["interaction", "confirm", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "interaction-calibration-review-required"
    assert (state_file.path.read_bytes(), store.path.read_bytes()) == before
    runtime.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    ("refusal", "expected_code"),
    [
        ("freshness-expired", 6),
        ("provider-call-budget", 6),
        ("wall-time-budget", 6),
        ("attempt-limit", 6),
        ("user-interrupt", 130),
        ("ineligible-block", 5),
    ],
)
def test_stopped_resume_returns_canonical_budget_refusal_without_replay(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusal: str,
    expected_code: int,
) -> None:
    from ithrl.cli import interactions
    from ithrl.interactions.engine import snapshot_interaction
    from ithrl.interactions.storage import replace_state

    state_file, store = _unstarted_run(inputs, tmp_path)
    with state_file.acquire_lock():
        state = state_file.load(store)
        state_file.write(replace_state(state, phase="stopped", refusal=refusal))
    snapshot_interaction(state_file, store)
    saved = state.profile.case_path / "results" / (state.run_id + ".json")
    before = saved.read_bytes()
    runtime = Mock(side_effect=AssertionError("terminal runtime setup forbidden"))
    monkeypatch.setattr(interactions, "_prepare_runtime", runtime)
    result = CliRunner().invoke(
        app, ["interaction", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == expected_code, result.output
    report = json.loads(result.output)
    assert report["phase"] == "stopped"
    assert report["refusal"] == report["error_code"] == refusal
    assert report["exit_code"] == expected_code
    assert saved.read_bytes() == before
    runtime.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_terminal_snapshot_refuses_journal_created_after_initial_read_only_check(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import interactions
    from ithrl.interactions.preparation import recorded_interaction_cost
    from ithrl.interactions.storage import replace_state
    from ithrl.observations import ObservationStore
    from storage_support import leave_hot_journal

    state_file, store = _unstarted_run(inputs, tmp_path)
    with state_file.acquire_lock():
        state = state_file.load(store)
        child_file = state_file.ensure_child(
            state, state.members[0], store, cost=recorded_interaction_cost(state.profile).cost
        )
        state_file.write(replace_state(state, phase="stopped", refusal="ineligible-block"))
    result_path = state.profile.case_path / "results" / (state.run_id + ".json")
    assert not result_path.exists()
    parent_before = state_file.path.read_bytes()
    child_before = child_file.path.read_bytes()
    validated = interactions._validated_store
    captured: dict[Path, tuple[int, bytes]] = {}
    validate_existing = ObservationStore.validate_existing
    validation_stages: list[bool] = []

    def track_validation(self: ObservationStore, *, strict_layout: bool = True) -> None:
        validation_stages.append(bool(captured))
        validate_existing(self, strict_layout=strict_layout)

    def dirty_after_validation(path: Path, *, require_existing: bool) -> ObservationStore:
        existing = validated(path, require_existing=require_existing)
        leave_hot_journal(path)
        journal = path.with_name(path.name + "-journal")
        captured.update(
            {
                leaf: (stat.S_IMODE(leaf.stat().st_mode), leaf.read_bytes())
                for leaf in (path, journal)
            }
        )
        return existing

    runtime = Mock(side_effect=AssertionError("terminal snapshot must not prepare a runtime"))
    recovery = Mock(side_effect=AssertionError("terminal snapshot must not recover"))
    monkeypatch.setattr(interactions, "_validated_store", dirty_after_validation)
    monkeypatch.setattr(interactions, "_prepare_runtime", runtime)
    monkeypatch.setattr(ObservationStore, "validate_existing", track_validation)
    monkeypatch.setattr(ObservationStore, "recover_existing", recovery)
    result = CliRunner().invoke(
        app, ["interaction", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    assert captured
    assert validation_stages[0] is False
    assert True in validation_stages[1:]
    assert {
        leaf: (stat.S_IMODE(leaf.stat().st_mode), leaf.read_bytes()) for leaf in captured
    } == captured
    assert state_file.path.read_bytes() == parent_before
    assert child_file.path.read_bytes() == child_before
    assert not result_path.exists()
    runtime.assert_not_called()
    recovery.assert_not_called()


@pytest.mark.parametrize(
    ("action", "failure", "expected_code", "error_code"),
    [
        ("calibrate", "internal", 70, "interaction-execution-stopped"),
        ("resume", "contract", 2, "interaction-current-execution-mismatch"),
        ("resume", "cancelled", 130, "interaction-interrupted"),
    ],
)
@pytest.mark.parametrize("snapshot_available", [True, False])
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_execution_failure_reports_durable_evidence_or_unknown_accounting(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    failure: str,
    expected_code: int,
    error_code: str,
    snapshot_available: bool,
) -> None:
    import asyncio
    from typing import Any, NoReturn

    from ithrl.interactions import engine
    from ithrl.interactions.contracts import InteractionError
    from ithrl.interactions.results import load_interaction_result

    state_file, store = _unstarted_run(inputs, tmp_path)
    store_before = store.path.read_bytes()
    plan_before = (tmp_path / "plan" / "profile.json").read_bytes()

    async def fail_execution(**_kwargs: Any) -> NoReturn:
        if failure == "cancelled":
            raise asyncio.CancelledError("PRIVATE_EXECUTION_DIAGNOSTIC")
        if failure == "contract":
            raise InteractionError("interaction-current-execution-mismatch")
        raise RuntimeError("PRIVATE_EXECUTION_DIAGNOSTIC")

    monkeypatch.setattr(engine, "run_interaction", fail_execution)
    if not snapshot_available:
        monkeypatch.setattr(
            engine,
            "snapshot_interaction",
            Mock(side_effect=RuntimeError("PRIVATE_SNAPSHOT_DIAGNOSTIC")),
        )
    values = (
        ["interaction", "calibrate", str(tmp_path / "plan"), "--observation-store", str(store.path)]
        if action == "calibrate"
        else ["interaction", "resume", str(state_file.path.parent)]
    )
    result = CliRunner().invoke(app, [*values, "--format", "json"])
    assert result.exit_code == expected_code, result.output
    report = json.loads(result.output)
    saved_path = inputs[0].root / "results" / (report["run_id"] + ".json")
    if snapshot_available:
        assert report["error_code"] == error_code
        assert report["usage"]["charged_provider_calls"] == 0
        assert report["pending_dispatches"] == 0
        saved = load_interaction_result(saved_path)
        assert saved.state.run_id == report["run_id"]
        assert saved.state.phase == report["phase"] == "calibration"
        assert saved.runs == saved.blocks == ()
    else:
        assert report["error_code"] == "interaction-recovery-required"
        assert report["provider_call_accounting"] == "unknown"
        assert "provider_calls" not in report
        assert not saved_path.exists()
    assert "PRIVATE_" not in result.output
    assert str(tmp_path) not in result.output
    assert store.path.read_bytes() == store_before
    assert (tmp_path / "plan" / "profile.json").read_bytes() == plan_before


@pytest.mark.parametrize("fault", ["case-path", "timeout"])
def test_operator_preparation_refuses_mismatched_execution_inputs(
    inputs: Inputs, tmp_path: Path, fault: str
) -> None:
    _, source, _ = inputs
    values = arguments(inputs, tmp_path / "plan")
    if fault == "case-path":
        payload = json.loads(source.read_text())
        payload["case_path"] = str(tmp_path / "PRIVATE_OTHER_CASE")
        source.write_text(json.dumps(payload))
    else:
        settings = tmp_path / "settings.toml"
        atomic_write(settings, "[limits]\nattempt_timeout_seconds=2\n")
        values.extend(["--settings", str(settings)])
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == (
        "interaction-profile-case-mismatch"
        if fault == "case-path"
        else "interaction-recorded-timeout-mismatch"
    )
    assert "PRIVATE_" not in result.output
    assert not (tmp_path / "plan").exists()


def test_operator_receipt_refuses_a_different_oracle(
    native_receipt: tuple[Inputs, Path], tmp_path: Path
) -> None:
    receipt = native_receipt[0][1]
    payload = json.loads(receipt.read_text())
    payload["oracle_digest"] = "0" * 64
    receipt.write_text(json.dumps(payload))
    result = CliRunner().invoke(app, receipt_arguments(native_receipt, tmp_path / "plan"))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "interaction-oracle-mismatch"
    assert not (tmp_path / "plan").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_human_preparation_summary_remains_content_safe(
    inputs: Inputs, tmp_path: Path
) -> None:
    values = arguments(inputs, tmp_path / "plan")
    values[values.index("--format") + 1] = "human"
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 0, result.output
    assert "component sizes" in result.output
    assert "p11-p10-p01+p00" in result.output
    assert "maximum attempts: 92" in result.output
    assert str(tmp_path) not in result.output
    for context_id in inputs[2]:
        assert context_id not in result.output


@pytest.mark.parametrize(
    "fault", ["unbound-private-name", "missing-profile", "relocated", "noncanonical-store"]
)
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_continuation_rejects_unbound_or_misplaced_private_metadata(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from ithrl.observations import ObservationStore

    state_file, _ = _unstarted_run(inputs, tmp_path)
    payload = json.loads(state_file.path.read_text())
    if fault == "unbound-private-name":
        del payload["observation_store_identity"]
        destination = tmp_path / "PRIVATE_RUN_NAME" / state_file.path.name
    elif fault == "missing-profile":
        del payload["profile"]
        destination = state_file.path
    elif fault == "noncanonical-store":
        payload["observation_store"] = "//" + payload["observation_store"].lstrip("/")
        destination = state_file.path
    else:
        destination = tmp_path / "relocated" / state_file.path.parent.name / state_file.path.name
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination.exists():
        destination.write_text(json.dumps(payload))
    else:
        atomic_write(destination, json.dumps(payload))
    before = destination.read_bytes()
    database = Mock(side_effect=AssertionError("invalid metadata must not open a database"))
    monkeypatch.setattr(ObservationStore, "__init__", database)
    result = CliRunner().invoke(
        app, ["interaction", "resume", str(destination), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert (
        report["error_code"]
        == {
            "unbound-private-name": "interaction-observation-store-unbound",
            "missing-profile": "interaction-input-invalid",
            "relocated": "interaction-canonical-run-required",
            "noncanonical-store": "interaction-observation-store-mismatch",
        }[fault]
    )
    if fault == "unbound-private-name":
        assert report["provider_call_accounting"] == "unknown"
        assert "run_id" not in report
    assert "PRIVATE_" not in result.output
    assert str(tmp_path) not in result.output
    assert destination.read_bytes() == before
    database.assert_not_called()


@pytest.mark.parametrize("command", ["prepare", "calibrate", "confirm", "resume", "inspect"])
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_unavailable_exact_numerics_has_install_guidance(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from native_support.interaction import campaign, run

    if command in {"confirm", "resume", "inspect"}:
        directory = tmp_path / "campaign"
        directory.mkdir(mode=0o700)
        fixture, profile, state_file = campaign(directory)
        run(fixture, state_file)
        if command == "inspect":
            run(fixture, state_file, "confirm")
            saved = profile.case_path / "results" / (state_file.path.parent.name + ".json")
            values = ["inspect", "interaction", str(saved), "--format", "json"]
        else:
            values = ["interaction", command, str(state_file.path.parent), "--format", "json"]
    else:
        values = arguments(inputs, tmp_path / "plan")
        if command == "calibrate":
            prepared = CliRunner().invoke(app, values)
            assert prepared.exit_code == 0, prepared.output
            values = ["interaction", "calibrate", str(tmp_path / "plan"), "--format", "json"]
    # Exercise the actual dependency import in both the attainability owner and
    # final inference, including aliases imported before this command starts.
    monkeypatch.setitem(sys.modules, "scipy.special", None)
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "interaction-extra-required"
    assert "ithrl[interaction]" in report["message"]
    assert "PRIVATE_" not in result.output
    assert str(tmp_path) not in result.output


@pytest.mark.parametrize(
    "location", ["unrecognised-directory", "foreign-canonical-directory", "invalid-result"]
)
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_offline_inspection_refuses_foreign_or_invalid_evidence(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str
) -> None:
    from ithrl.interactions.engine import snapshot_interaction
    from ithrl.observations import ObservationStore

    state_file, store = _unstarted_run(inputs, tmp_path)
    snapshot_interaction(state_file, store)
    saved = inputs[0].root / "results" / (state_file.path.parent.name + ".json")
    original = saved.read_bytes()
    if location == "unrecognised-directory":
        path = tmp_path / "PRIVATE_DIRECTORY"
        path.mkdir(mode=0o700)
    elif location == "foreign-canonical-directory":
        path = tmp_path / "foreign" / ".runs" / state_file.path.parent.name
        path.mkdir(mode=0o700, parents=True)
        result_path = path.parent.parent / "results" / saved.name
        result_path.parent.mkdir(mode=0o700)
        atomic_write(result_path, saved.read_text())
    else:
        path = tmp_path / "result.json"
        atomic_write(path, '{"private_marker":"PRIVATE_SOURCE_CONTENT"}')
    database = Mock(side_effect=AssertionError("inspection must remain offline"))
    monkeypatch.setattr(ObservationStore, "__init__", database)
    result = CliRunner().invoke(app, ["inspect", "interaction", str(path), "--format", "json"])
    assert result.exit_code == 2, result.output
    assert "PRIVATE_" not in result.output
    assert str(tmp_path) not in result.output
    assert saved.read_bytes() == original
    database.assert_not_called()
