"""Provider-free authoring, truthful dry runs and explicit staged alternative commands."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from typing import Any, NoReturn
from unittest.mock import Mock

import pytest
import typer
from typer.testing import CliRunner

from docs_support import guide_example
from ithrl.alternatives.contracts import AlternativesError, AlternativesProfile
from ithrl.alternatives.preparation import load_alternatives_profile
from ithrl.alternatives.results import load_alternatives_result
from ithrl.alternatives.storage import AlternativesStateFile
from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.cli import app
from ithrl.cli.alternatives import _prepare_runtime
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import load_comparison_profile, save_comparison_profile
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.context import content_digest
from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
from ithrl.experiment import (
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.observations import ObservationIdentity, ObservationStore
from ithrl.preparation import NativePreparationReceipt
from ithrl.runner import PreparedAttempt, RunnerRegistry
from ithrl.synthetic import extract_inference
from ithrl.workflow import PreparedExperiment
from native_support import codex, copilot
from storage_support import leave_hot_journal as _hot_journal

type Inputs = tuple[CaseWorkspace, Path]


def _unstarted_run(
    inputs: Inputs, tmp_path: Path
) -> tuple[AlternativesStateFile, ObservationStore]:
    from ithrl.alternatives.engine import create_alternatives_run
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    evidence, prepared = _prepare_runtime(profile, acknowledged=False)
    store = ObservationStore(tmp_path / "store.sqlite")
    store.initialize()
    state_file = create_alternatives_run(
        case_path=workspace.root, evidence=evidence, prepared=prepared, profile=profile, store=store
    )
    return state_file, store


class _RecordedNativeRunner:
    """Recorded protocol stub for execution-gate tests; never starts a harness."""

    def __init__(self, profile: AlternativesProfile) -> None:
        self.fingerprint = profile.execution_plan.runner_fingerprint
        self.capability_profile = profile.execution_plan.capability

    def candidate_materialization_digest(self, attempt: PreparedAttempt) -> str:
        return content_digest(attempt.candidate.model_dump(mode="json"))

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> NoReturn:
        raise AssertionError("recorded native stub must never execute")


@pytest.fixture
def inputs(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    removed = next(
        node.id for node in evidence.context.nodes if node.mutable and not node.protected
    )
    arm = {"required_valid": 3, "max_attempts": 3}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [removed]},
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
    return workspace, source


def arguments(workspace: CaseWorkspace, source: Path, output: Path) -> list[str]:
    return [
        "prepare",
        "alternatives",
        str(workspace.root),
        "--profile",
        str(source),
        "--output",
        str(output),
        "--margin",
        "0.2",
        "--alpha",
        "0.05",
        "--original-samples",
        "20",
        "--candidate-samples",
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
def test_offline_preparation_and_dry_run_never_detect_or_open_store(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, source = inputs
    from ithrl.cli import native
    from ithrl.observations import ObservationStore

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    store = Mock(side_effect=AssertionError("store access forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    monkeypatch.setattr(ObservationStore, "initialize", store)
    output = tmp_path / "plan"
    before = source.read_bytes()
    runner = CliRunner()
    result = runner.invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["provider_calls"] == report["actions_executed"] == 0
    assert report["reference"] == "full-original-unedited"
    assert report["runner"] == "fake"
    assert report["actions"]["denial"] == "enforced"
    assert report["actions"]["execution"] == "denied"
    assert report["isolation"]["tool_network_access"] == "forbidden"
    assert str(tmp_path) not in result.output
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "profile.json").stat().st_mode) == 0o600
    assert load_alternatives_profile(output).configuration.original_samples == 20
    dry = runner.invoke(
        app, ["alternatives", "discover", str(output), "--dry-run", "--format", "json"]
    )
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.output) == report
    assert source.read_bytes() == before
    assert not (workspace.root / ".runs").exists()
    detect.assert_not_called()
    store.assert_not_called()
    again = runner.invoke(app, arguments(workspace, source, output))
    assert again.exit_code == 2
    assert "preparation-output-exists" in again.output


def test_captured_source_json_refuses_duplicate_keys_in_an_otherwise_valid_profile(
    inputs: Inputs, tmp_path: Path
) -> None:
    from ithrl.cli.comparison_session import ComparisonProfile

    workspace, source = inputs
    payload = source.read_text().replace(
        '"schema_version": 1', '"schema_version": 2, "schema_version": 1', 1
    )
    assert payload != source.read_text()
    assert ComparisonProfile.model_validate_json(payload)
    source.write_text(payload)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 2
    assert not output.exists()
    assert payload not in result.output


def test_whole_record_background_selection_is_refused(inputs: Inputs, tmp_path: Path) -> None:
    workspace, source = inputs
    selection = tmp_path / "selection.json"
    atomic_write(
        selection, json.dumps({"removed_context_ids": [workspace.load().context.nodes[0].id]})
    )
    result = CliRunner().invoke(
        app, [*arguments(workspace, source, tmp_path / "plan"), "--selection", str(selection)]
    )
    assert result.exit_code == 2
    assert "alternatives-whole-record-seed-unsupported" in result.output


@pytest.mark.parametrize("output_format", ["json", "human"])
@pytest.mark.parametrize(
    ("code", "remedy"),
    [
        ("alternatives-catalog-work-limit", "Prepare a smaller case"),
        ("alternatives-no-editable-context", "omit the background selection"),
        ("alternatives-fixed-input-change", "Keep the latest native user message"),
    ],
)
def test_catalog_refusal_explains_the_remedy(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
    code: str,
    remedy: str,
) -> None:
    workspace, source = inputs
    output = tmp_path / "plan"
    monkeypatch.setattr(
        "ithrl.alternatives.preparation.discovery_catalog",
        Mock(side_effect=AlternativesError(code)),
    )
    args = arguments(workspace, source, output)
    args[-1] = output_format
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    if output_format == "json":
        report = json.loads(result.output)
        assert report["error_code"] == code
        assert remedy in report["message"]
    else:
        assert remedy in " ".join(result.output.split())
    assert str(tmp_path) not in result.output
    assert not output.exists()


def test_missing_statistical_settings_name_the_required_options(
    inputs: Inputs, tmp_path: Path
) -> None:
    workspace, source = inputs
    result = CliRunner().invoke(
        app,
        [
            "prepare",
            "alternatives",
            str(workspace.root),
            "--profile",
            str(source),
            "--output",
            str(tmp_path / "plan"),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2
    report = json.loads(result.output)
    assert report["error_code"] == "alternatives-settings-required"
    assert "--margin" in report["message"]
    assert "--max-provider-calls" in report["message"]
    assert "--original-samples" in report["message"]
    assert str(tmp_path) not in result.output


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("output_format", ["json", "human"])
def test_optional_settings_allow_explicit_override(
    inputs: Inputs, tmp_path: Path, output_format: str
) -> None:
    workspace, source = inputs
    settings = tmp_path / "settings.toml"
    atomic_write(
        settings,
        "margin=0.3\nalpha=0.05\noriginal_samples=12\ncandidate_samples=13\nseed=4\nfreshness_seconds=3600\n[limits]\nmax_provider_calls=0\nmax_wall_time_seconds=1000\n",
    )
    output = tmp_path / "plan"
    result = CliRunner().invoke(
        app,
        [
            "prepare",
            "alternatives",
            str(workspace.root),
            "--profile",
            str(source),
            "--output",
            str(output),
            "--settings",
            str(settings),
            "--margin",
            "0.2",
            "--format",
            output_format,
        ],
    )
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    assert profile.configuration.margin == 0.2
    assert profile.configuration.original_samples == 12
    assert profile.configuration.candidate_samples == 13
    assert str(tmp_path) not in result.output
    if output_format == "human":
        assert "maximum attempts: 113" in result.output
        assert 'confirmation samples per member: {"original": 12, "candidate": 13}' in result.output
    else:
        assert json.loads(result.output)["confirmation_samples_per_member"] == {
            "original": 12,
            "candidate": 13,
        }


def test_recorded_timeout_cannot_be_changed_by_settings(inputs: Inputs, tmp_path: Path) -> None:
    workspace, source = inputs
    settings = tmp_path / "settings.toml"
    atomic_write(settings, "[limits]\nattempt_timeout_seconds=2\n")
    result = CliRunner().invoke(
        app, [*arguments(workspace, source, tmp_path / "plan"), "--settings", str(settings)]
    )
    assert result.exit_code == 2
    assert "alternatives-recorded-timeout-mismatch" in result.output


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_preparation_refuses_output_under_source_case(inputs: Inputs) -> None:
    workspace, source = inputs
    output = workspace.root / "plan"
    result = CliRunner().invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 2
    assert "preparation-output-overlap" in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    "conflict", ["neither", "both", "profile-experiment", "receipt-without-experiment"]
)
def test_preparation_explains_conflicting_execution_inputs(
    inputs: Inputs, tmp_path: Path, conflict: str
) -> None:
    workspace, source = inputs
    output = tmp_path / "plan"
    values = arguments(workspace, source, output)
    index = values.index("--profile")
    if conflict == "neither":
        del values[index : index + 2]
    elif conflict == "both":
        values.extend(("--preflight", str(source)))
    elif conflict == "profile-experiment":
        values.extend(("--experiment", str(source)))
    else:
        values[index] = "--preflight"
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-execution-input-conflict"
    assert str(tmp_path) not in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    ("settings_text", "code"),
    [
        ("alpha = [", "alternatives-input-invalid"),
        ("limits = 7", "alternatives-input-invalid"),
        ("private_marker = 'PRIVATE_INPUT'", "alternatives-input-invalid"),
        ("[background]\nedits = []", "alternatives-background-selection-required"),
    ],
)
def test_invalid_reusable_settings_refuse_without_echoing_values(
    inputs: Inputs, tmp_path: Path, settings_text: str, code: str
) -> None:
    workspace, source = inputs
    settings = tmp_path / "settings.toml"
    atomic_write(settings, settings_text)
    output = tmp_path / "plan"
    result = CliRunner().invoke(
        app, [*arguments(workspace, source, output), "--settings", str(settings)]
    )
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == code
    assert "PRIVATE_INPUT" not in result.output
    assert str(tmp_path) not in result.output
    assert not output.exists()


def test_comparison_profile_cannot_prepare_a_different_case_path(
    inputs: Inputs, tmp_path: Path
) -> None:
    _, source = inputs
    other = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "other-case",
    )
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(other, source, output))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-profile-case-mismatch"
    assert not output.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_paragraph_background_is_saved_only_on_candidates(inputs: Inputs, tmp_path: Path) -> None:
    from ithrl.mutation import ContextSelection, TextMutation

    workspace, source = inputs
    catalog = workspace.load().text_sections()[0]
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    selection = tmp_path / "selection.json"
    atomic_write(selection, ContextSelection(mutation=mutation).model_dump_json())
    output = tmp_path / "plan"
    result = CliRunner().invoke(
        app, [*arguments(workspace, source, output), "--selection", str(selection)]
    )
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    assert profile.original.mutation.is_empty
    assert profile.configuration.background == mutation
    assert json.loads(result.output)["candidate_background"] == "paragraph-removal"
    assert "section_ids" not in result.output
    assert "original_text_digest" not in result.output


def test_changed_captured_profile_refuses_publication(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import alternatives

    workspace, source = inputs
    original = alternatives.bind_alternatives_profile

    def changed(*args: Any, **kwargs: Any) -> AlternativesProfile:
        profile = original(*args, **kwargs)
        source.write_text(source.read_text() + "\n")
        return profile

    monkeypatch.setattr(alternatives, "bind_alternatives_profile", changed)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-input-changed"
    assert not output.exists()


def test_changed_case_refuses_publication(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import alternatives

    workspace, source = inputs
    trace = json.loads((Path(__file__).parents[1] / "fixtures/synthetic-trace.json").read_text())
    trace["inferences"][0]["request"]["input"].insert(0, {"role": "user", "content": "EXTRA"})
    trace_file = tmp_path / "changed-trace.json"
    trace_file.write_text(json.dumps(trace))
    replacement = extract_inference(
        trace_file, inference_call_id="synthetic-ac-001", case_path=tmp_path / "replacement-case"
    )
    original = alternatives.bind_alternatives_profile

    def changed(*args: Any, **kwargs: Any) -> AlternativesProfile:
        profile = original(*args, **kwargs)
        workspace.root.rename(tmp_path / "previous-case")
        replacement.root.rename(workspace.root)
        return profile

    monkeypatch.setattr(alternatives, "bind_alternatives_profile", changed)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-source-changed"
    assert not output.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_fake_workflow_stops_for_review_and_inspects_without_store(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    # Seven observations per arm confirm this deterministic contrast at margin 0.5.
    values = arguments(workspace, source, output)
    values[values.index("--margin") + 1] = "0.5"
    values[values.index("--original-samples") + 1] = "7"
    values[values.index("--candidate-samples") + 1] = "7"
    prepared = runner.invoke(app, values)
    assert prepared.exit_code == 0, prepared.output
    custom_store = tmp_path / "custom-store" / "observations.sqlite"
    discovery = runner.invoke(
        app,
        [
            "alternatives",
            "discover",
            str(output),
            "--observation-store",
            str(custom_store),
            "--format",
            "json",
        ],
    )
    assert discovery.exit_code == 0, discovery.output
    report = json.loads(discovery.output)
    assert report["phase"] == "review"
    assert custom_store.exists()
    assert stat.S_IMODE(custom_store.stat().st_mode) == 0o600
    assert report["selected_members"] >= 1
    assert all(member["confirmed"] is None for member in report["members"])
    run = workspace.root / ".runs" / report["run_id"]
    resumed = runner.invoke(app, ["alternatives", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.output)["phase"] == "review"
    confirmed = runner.invoke(app, ["alternatives", "confirm", str(run), "--format", "json"])
    assert confirmed.exit_code == 0, confirmed.output
    final = json.loads(confirmed.output)
    assert final["phase"] == "complete"
    assert all(member["confirmed"] is True for member in final["members"])
    assert final["usage"]["charged_provider_calls"] == 0
    from ithrl.cli import alternatives

    preflight = Mock(side_effect=AssertionError("terminal continuation must not preflight"))
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    repeated = runner.invoke(app, ["alternatives", "confirm", str(run), "--format", "json"])
    assert repeated.exit_code == 0, repeated.output
    assert json.loads(repeated.output) == final
    resumed = runner.invoke(app, ["alternatives", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.output) == final
    preflight.assert_not_called()
    from ithrl.observations import ObservationStore

    monkeypatch.setattr(
        ObservationStore,
        "__init__",
        Mock(side_effect=AssertionError("offline inspector must not open the store")),
    )
    inspected = runner.invoke(
        app, ["inspect", "alternatives", str(run), "--member", "1", "--format", "json"]
    )
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.output)["members"] == [final["members"][0]]
    assert str(tmp_path) not in inspected.output

    # The guide carries the selection into ablation without reusing confirmation evidence.
    saved = load_alternatives_result(workspace.root / "results" / f"{run.name}.json")
    candidate = saved.state.members[0].candidate
    selection = tmp_path / "member-1.json"
    atomic_write(selection, candidate.model_dump_json(include={"removed_context_ids", "mutation"}))
    settings = tmp_path / "ablation.toml"
    atomic_write(settings, guide_example("ablation.md", "Configure the investigation and budget"))
    prepared = runner.invoke(
        app,
        [
            "prepare",
            "ablate",
            str(workspace.root),
            "--profile",
            str(source),
            "--selection",
            str(selection),
            "--settings",
            str(settings),
            "--output",
            str(tmp_path / "ablation-plan"),
            "--format",
            "json",
        ],
    )
    assert prepared.exit_code == 0, prepared.output
    plan = json.loads(prepared.output)
    assert plan["candidate_digest"] == candidate.digest
    assert plan["selection_status"] == "unconfirmed"
    assert plan["distinct_neighbors"] == 3
    assert plan["maximum_attempts"] == 104


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_stopped_resume_returns_identical_evidence_without_preflight(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import alternatives

    workspace, source = inputs
    original = load_comparison_profile(source)
    runner_config = original.experiment.runner.model_copy(
        update={"required_markers": ("ABSENT_MARKER",)}
    )
    experiment = original.experiment.model_copy(update={"runner": runner_config})
    profile, _ = prepare_comparison_profile(
        workspace, original.configuration, None, detect=False, experiment=experiment
    )
    failed_source = tmp_path / "failed-source.json"
    save_comparison_profile(failed_source, profile)
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, failed_source, output))
    assert prepared.exit_code == 0, prepared.output
    stopped = runner.invoke(app, ["alternatives", "discover", str(output), "--format", "json"])
    assert stopped.exit_code == 4, stopped.output
    report = json.loads(stopped.output)
    assert report["phase"] == "stopped"
    run = workspace.root / ".runs" / report["run_id"]
    published = workspace.root / "results" / (report["run_id"] + ".json")
    before = published.read_bytes()
    preflight = Mock(side_effect=AssertionError("terminal resume must not preflight"))
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    resumed = runner.invoke(app, ["alternatives", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 4, resumed.output
    assert json.loads(resumed.output) == report
    assert published.read_bytes() == before
    preflight.assert_not_called()


@pytest.fixture(params=["codex", "copilot"])
def native_receipt(
    tmp_path: Path, request: pytest.FixtureRequest
) -> tuple[CaseWorkspace, Path, Path]:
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
        runner=NativeRunnerConfig(
            type="codex" if request.param == "codex" else "copilot",
            required_capability_digest=capability.digest,
        ),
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
    return workspace, receipt, exact


def receipt_arguments(native_receipt: tuple[CaseWorkspace, Path, Path], output: Path) -> list[str]:
    workspace, receipt, exact = native_receipt
    values = arguments(workspace, receipt, output)
    values[values.index("--profile")] = "--preflight"
    values[values.index("--max-provider-calls") + 1] = "2000"
    values[values.index("--max-wall-time") + 1] = "50000"
    values[values.index("--freshness") + 1] = "86400"
    return [*values, "--experiment", str(exact)]


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_recorded_native_receipt_and_exact_experiment_prepare_without_detection(
    native_receipt: tuple[CaseWorkspace, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.cli import native

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, receipt_arguments(native_receipt, output))
    assert prepared.exit_code == 0, prepared.output
    dry = runner.invoke(
        app, ["alternatives", "discover", str(output), "--dry-run", "--format", "json"]
    )
    assert dry.exit_code == 0, dry.output
    executing = runner.invoke(app, ["alternatives", "discover", str(output), "--format", "json"])
    assert executing.exit_code == 2
    assert "alternatives-execution-acknowledgment-required" in executing.output
    assert not (native_receipt[0].root / ".runs").exists()
    detect.assert_not_called()


def test_receipt_duplicate_keys_are_rejected_before_typed_parsing(
    native_receipt: tuple[CaseWorkspace, Path, Path], tmp_path: Path
) -> None:
    _, receipt, _ = native_receipt
    receipt.write_text(
        receipt.read_text().replace(
            '"schema_version":1', '"schema_version":2,"schema_version":1', 1
        )
    )
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 2
    assert "invalid-preflight-receipt" in result.output
    assert not output.exists()


def test_receipt_requires_its_original_oracle_definition(
    native_receipt: tuple[CaseWorkspace, Path, Path], tmp_path: Path
) -> None:
    _, _, exact = native_receipt
    original = parse_experiment_toml(exact.read_text())
    experiment = SampledExperimentDefinition.model_validate(
        {
            **original.model_dump(),
            "oracle": {
                "type": "structural",
                "protected_context_ids": ("different-protected-node",),
            },
        }
    )
    exact.write_text(experiment.to_toml())
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-oracle-mismatch"
    assert "different-protected-node" not in result.output
    assert not output.exists()


def test_native_budget_refusal_occurs_during_offline_preparation(
    native_receipt: tuple[CaseWorkspace, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.cli import native

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    output = tmp_path / "plan"
    values = receipt_arguments(native_receipt, output)
    values[values.index("--max-provider-calls") + 1] = "0"
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2
    assert "alternatives-provider-budget-insufficient" in result.output
    assert not output.exists()
    detect.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    ("recovery_fails", "report_fails", "accounting_fails"),
    [(False, False, False), (True, False, False), (False, True, False), (False, True, True)],
)
def test_runtime_exception_keeps_durable_accounting_or_reports_unknown(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recovery_fails: bool,
    report_fails: bool,
    accounting_fails: bool,
) -> None:
    from ithrl.alternatives import engine, results

    async def fail_execution(**kwargs: Any) -> NoReturn:
        raise RuntimeError("PRIVATE_PROVIDER_DIAGNOSTIC")

    monkeypatch.setattr(engine, "run_alternatives", fail_execution)
    if report_fails:
        monkeypatch.setattr(
            results, "alternatives_report", Mock(side_effect=ValueError("PRIVATE_REPORT_FAILURE"))
        )
    if accounting_fails:
        monkeypatch.setattr(
            "ithrl.families.results.family_usage",
            Mock(side_effect=ValueError("PRIVATE_ACCOUNTING_FAILURE")),
        )
    if recovery_fails:
        monkeypatch.setattr(
            engine,
            "snapshot_alternatives",
            Mock(side_effect=RuntimeError("PRIVATE_RECOVERY_DIAGNOSTIC")),
        )
    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    executed = runner.invoke(app, ["alternatives", "discover", str(output), "--format", "json"])
    assert executed.exit_code == 70, executed.output
    report = json.loads(executed.output)
    assert "PRIVATE" not in executed.output
    if recovery_fails or accounting_fails:
        assert report["error_code"] == "alternatives-recovery-required"
        assert report["provider_call_accounting"] == "unknown"
        assert "provider_calls" not in report
        assert report["run_id"].startswith("alternatives-")
        assert (workspace.root / ".runs" / report["run_id"]).is_dir()
    else:
        assert report["error_code"] == "alternatives-execution-stopped"
        assert report["usage"]["charged_provider_calls"] == 0
        assert report["run_id"].startswith("alternatives-")


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("drift", ["none", "experiment", "plan"])
def test_native_runtime_preserves_saved_calibration_without_probes(
    native_receipt: tuple[CaseWorkspace, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    from ithrl import workflow
    from ithrl.cli import native

    output = tmp_path / "plan"
    result = CliRunner().invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    assert isinstance(profile.experiment, SampledExperimentDefinition)
    assert profile.experiment.calibration.required_valid == 1
    prepared = Mock(spec=workflow.PreparedExperiment)
    prepared.execution_plan = (
        profile.execution_plan
        if drift != "plan"
        else type(profile.execution_plan).model_validate(
            {
                **profile.execution_plan.model_dump(),
                "runner_fingerprint": "different-native-runtime",
            }
        )
    )
    selection = native.NativeSelection(
        registry=RunnerRegistry(
            {
                profile.experiment.runner.type: Mock(
                    side_effect=AssertionError("native resolution must be mocked")
                )
            }
        ),
        safety_policy=profile.execution_plan.safety_policy,
        resource_limits=profile.execution_plan.resource_limits,
        experiment=profile.experiment
        if drift != "experiment"
        else SampledExperimentDefinition.model_validate(
            {
                **profile.experiment.model_dump(),
                "calibration": {"required_valid": 3, "minimum_matches": 2, "max_attempts": 3},
            }
        ),
    )
    native_select = Mock(return_value=selection)
    resolve = Mock(return_value=prepared)
    monkeypatch.setattr(native, "native_selection", native_select)
    monkeypatch.setattr(workflow, "prepare_experiment", resolve)
    if drift != "none":
        from ithrl.alternatives.contracts import AlternativesError

        with pytest.raises(AlternativesError, match="alternatives-current-profile-mismatch"):
            _prepare_runtime(profile, acknowledged=True)
        if drift == "experiment":
            resolve.assert_not_called()
        else:
            resolve.assert_called_once()
        return
    evidence, actual = _prepare_runtime(profile, acknowledged=True)
    assert actual is prepared
    assert evidence.digest == profile.original.case_digest
    assert native_select.call_args.kwargs.get("calibration") is None
    assert native_select.call_args.kwargs["experiment"] == profile.experiment
    assert resolve.call_args.kwargs["experiment"] == profile.experiment


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    "location",
    ["case", "plan", "plan-profile", "wal-symlink", "lock-hardlink", "uncontrolled-parent"],
)
def test_discovery_validates_store_and_lifecycle_paths_before_sqlite(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str
) -> None:
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 0, result.output
    store = tmp_path / "store.sqlite"
    if location == "case":
        store = workspace.root / "experiments/default.toml"
    elif location == "plan":
        store = output / "profile.json"
    elif location == "plan-profile":
        store = output / "observations.sqlite"
    elif location == "wal-symlink":
        store.with_name(store.name + "-wal").symlink_to(source)
    elif location == "lock-hardlink":
        os.link(source, store.with_name(store.name + ".sampling.lock"))
    else:
        parent = tmp_path / "uncontrolled"
        parent.mkdir(mode=0o700)
        store = parent / "store.sqlite"
        store.write_bytes(b"UNCHANGED_DATABASE")
        store.chmod(0o640)
        parent.chmod(0o777)
    before = store.read_bytes() if store.exists() else None
    mode = stat.S_IMODE(store.stat().st_mode) if store.exists() else None
    construct = Mock(side_effect=AssertionError("SQLite must not be opened"))
    monkeypatch.setattr(ObservationStore, "__init__", construct)
    result = runner.invoke(
        app,
        [
            "alternatives",
            "discover",
            str(output / "profile.json" if location == "plan-profile" else output),
            "--observation-store",
            str(store),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    construct.assert_not_called()
    assert (store.read_bytes() if store.exists() else None) == before
    assert (stat.S_IMODE(store.stat().st_mode) if store.exists() else None) == mode


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("action", ["confirm", "resume"])
def test_continuation_revalidates_saved_store_before_sqlite(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    from ithrl.alternatives.engine import create_alternatives_run
    from ithrl.alternatives.storage import replace_state
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, arguments(workspace, source, output))
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    evidence, prepared = _prepare_runtime(profile, acknowledged=False)
    store = ObservationStore(tmp_path / "store.sqlite")
    store.initialize()
    state_file = create_alternatives_run(
        case_path=workspace.root, evidence=evidence, prepared=prepared, profile=profile, store=store
    )
    protected = workspace.root / "experiments/default.toml"
    before = protected.read_bytes()
    with state_file.acquire_lock():
        state = state_file.load(store)
        state_file.write(replace_state(state, observation_store=protected))
    construct = Mock(side_effect=AssertionError("SQLite must not be opened"))
    monkeypatch.setattr(ObservationStore, "__init__", construct)
    result = runner.invoke(
        app, ["alternatives", action, str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    construct.assert_not_called()
    assert protected.read_bytes() == before


def _existing_store(path: Path, kind: str) -> None:
    """Construct ordinary invalid store inputs; no supported schema is duplicated."""
    from ithrl.observations import ObservationStore

    if kind.startswith("text"):
        path.write_bytes(b"PRIVATE_UNRELATED_CONTENT")
    elif kind == "supported-public":
        ObservationStore(path).initialize()
    elif kind.startswith("foreign"):
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (value TEXT)")
    elif kind != "missing":
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA user_version=1")
    if kind != "missing":
        path.chmod(0o644 if kind.endswith("public") else 0o600)


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    "kind", ["text-private", "text-public", "empty-private", "foreign-private", "supported-public"]
)
def test_discovery_refuses_existing_nonstore_or_public_file_without_mutation(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from ithrl.cli import alternatives
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    path = tmp_path / "unrelated.sqlite"
    _existing_store(path, kind)
    before = path.read_bytes()
    mode = stat.S_IMODE(path.stat().st_mode)
    initialize = Mock(side_effect=AssertionError("must not initialize existing invalid input"))
    preflight = Mock(side_effect=AssertionError("must refuse before preflight"))
    monkeypatch.setattr(ObservationStore, "initialize", initialize)
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    result = runner.invoke(
        app,
        [
            "alternatives",
            "discover",
            str(output),
            "--observation-store",
            str(path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    assert path.read_bytes() == before
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert sorted(item.name for item in tmp_path.glob("unrelated.sqlite*")) == [path.name]
    initialize.assert_not_called()
    preflight.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "text-private",
        "text-public",
        "empty-private",
        "foreign-private",
        "supported-public",
    ],
)
def test_continuation_refuses_missing_or_invalid_saved_store_without_mutation(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from ithrl.alternatives.engine import create_alternatives_run
    from ithrl.alternatives.storage import replace_state
    from ithrl.cli import alternatives
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    profile = load_alternatives_profile(output)
    evidence, resolved = _prepare_runtime(profile, acknowledged=False)
    original_store = ObservationStore(tmp_path / "original.sqlite")
    original_store.initialize()
    state_file = create_alternatives_run(
        case_path=workspace.root,
        evidence=evidence,
        prepared=resolved,
        profile=profile,
        store=original_store,
    )
    path = tmp_path / "unrelated.sqlite"
    _existing_store(path, kind)
    before = path.read_bytes() if path.exists() else None
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    with state_file.acquire_lock():
        state = state_file.load(original_store)
        state_file.write(replace_state(state, observation_store=path))
    initialize = Mock(side_effect=AssertionError("must not initialize saved store"))
    preflight = Mock(side_effect=AssertionError("must refuse before preflight"))
    monkeypatch.setattr(ObservationStore, "initialize", initialize)
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    result = runner.invoke(
        app, ["alternatives", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    assert (path.read_bytes() if path.exists() else None) == before
    assert (stat.S_IMODE(path.stat().st_mode) if path.exists() else None) == mode
    assert sorted(item.name for item in tmp_path.glob("unrelated.sqlite*")) == (
        [] if kind == "missing" else [path.name]
    )
    initialize.assert_not_called()
    preflight.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_new_discovery_accepts_an_existing_valid_private_store_without_sampling(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import alternatives

    _, store = _unstarted_run(inputs, tmp_path)
    before = store.path.read_bytes()
    execute = Mock()
    initialize = Mock(side_effect=AssertionError("existing discovery store must stay read-only"))
    monkeypatch.setattr(ObservationStore, "initialize", initialize)
    monkeypatch.setattr(alternatives, "_execute", execute)
    result = CliRunner().invoke(
        app,
        [
            "alternatives",
            "discover",
            str(tmp_path / "plan"),
            "--observation-store",
            str(store.path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    execute.assert_called_once()
    assert execute.call_args.kwargs["store"].path == store.path
    assert store.path.read_bytes() == before
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    initialize.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_existing_store_becoming_hot_before_binding_is_not_recovered_by_discovery(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.cli import alternatives

    _, store = _unstarted_run(inputs, tmp_path)
    validate = ObservationStore.validate_existing
    captured: list[tuple[bytes, bytes]] = []
    checks = 0
    journal = store.path.with_name(store.path.name + "-journal")

    def become_hot(current: ObservationStore) -> None:
        nonlocal checks
        validate(current)
        checks += 1
        if checks == 2:
            _hot_journal(current.path)
            captured.append((current.path.read_bytes(), journal.read_bytes()))

    initialize = Mock(side_effect=AssertionError("unbound discovery cannot initialize or recover"))
    execute = Mock(side_effect=AssertionError("unbound discovery cannot dispatch"))
    monkeypatch.setattr(ObservationStore, "validate_existing", become_hot)
    monkeypatch.setattr(ObservationStore, "initialize", initialize)
    monkeypatch.setattr(alternatives, "_execute", execute)
    result = CliRunner().invoke(
        app,
        [
            "alternatives",
            "discover",
            str(tmp_path / "plan"),
            "--observation-store",
            str(store.path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    assert (
        json.loads(result.output)["error_code"] == "alternatives-unbound-store-recovery-unsupported"
    )
    assert (store.path.read_bytes(), journal.read_bytes()) == captured[0]
    initialize.assert_not_called()
    execute.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("invalid", ["shape", "location", "noncanonical-store"])
def test_invalid_continuation_metadata_refuses_before_store_or_preflight(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    from ithrl.cli import alternatives

    state_file, store = _unstarted_run(inputs, tmp_path)
    run = state_file.path.parent
    if invalid == "shape":
        payload = json.loads(state_file.path.read_text())
        payload["phase"] = "PRIVATE_INVALID_PHASE"
        state_file.path.write_text(json.dumps(payload))
    elif invalid == "noncanonical-store":
        payload = json.loads(state_file.path.read_text())
        payload["observation_store"] = "//" + payload["observation_store"].lstrip("/")
        state_file.path.write_text(json.dumps(payload))
    else:
        run = tmp_path / "misplaced-run"
        run.mkdir(mode=0o700)
        atomic_write(run / state_file.path.name, state_file.path.read_text())
    before = store.path.read_bytes()
    constructor = Mock(side_effect=AssertionError("invalid metadata cannot open SQLite"))
    preflight = Mock(side_effect=AssertionError("invalid metadata cannot preflight"))
    monkeypatch.setattr(ObservationStore, "__init__", constructor)
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    result = CliRunner().invoke(app, ["alternatives", "resume", str(run), "--format", "json"])
    assert result.exit_code == 2, result.output
    assert (
        json.loads(result.output)["error_code"]
        == {
            "shape": "alternatives-input-invalid",
            "location": "alternatives-canonical-run-required",
            "noncanonical-store": "alternatives-observation-store-mismatch",
        }[invalid]
    )
    assert "PRIVATE_INVALID_PHASE" not in result.output
    assert store.path.read_bytes() == before
    constructor.assert_not_called()
    preflight.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_inspection_directory_must_match_snapshot_canonical_run(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.alternatives.engine import create_alternatives_run, snapshot_alternatives
    from ithrl.observations import ObservationStore

    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    profile = load_alternatives_profile(output)
    evidence, resolved = _prepare_runtime(profile, acknowledged=False)
    store = ObservationStore(tmp_path / "store.sqlite")
    store.initialize()
    state_file = create_alternatives_run(
        case_path=workspace.root, evidence=evidence, prepared=resolved, profile=profile, store=store
    )
    saved = snapshot_alternatives(state_file, store)
    canonical = state_file.path.parent
    published = workspace.root / "results" / (saved.state.run_id + ".json")
    portable = tmp_path / "portable.json"
    atomic_write(portable, published.read_text())
    symlink = tmp_path / "run-link"
    symlink.symlink_to(canonical, target_is_directory=True)
    misplaced = workspace.root / "anything" / saved.state.run_id
    misplaced.mkdir(parents=True, mode=0o700)
    foreign = tmp_path / "foreign" / ".runs" / saved.state.run_id
    foreign.mkdir(parents=True, mode=0o700)
    foreign_result = foreign.parent.parent / "results" / published.name
    foreign_result.parent.mkdir(mode=0o700)
    atomic_write(foreign_result, published.read_text())
    wrong_id = workspace.root / ".runs" / ("alternatives-" + "f" * 32)
    wrong_id.mkdir(mode=0o700)
    atomic_write(workspace.root / "results" / (wrong_id.name + ".json"), published.read_text())
    monkeypatch.setattr(
        ObservationStore,
        "__init__",
        Mock(side_effect=AssertionError("inspection must stay offline")),
    )
    for path in (canonical, portable):
        inspected = runner.invoke(app, ["inspect", "alternatives", str(path), "--format", "json"])
        assert inspected.exit_code == 0, inspected.output
        assert json.loads(inspected.output)["run_id"] == saved.state.run_id
    for path in (symlink, misplaced, foreign, wrong_id):
        inspected = runner.invoke(app, ["inspect", "alternatives", str(path), "--format", "json"])
        assert inspected.exit_code == 2, inspected.output
    assert portable.read_bytes() == published.read_bytes()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_fake_resume_recovers_only_its_bound_hot_store_without_initializing(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import alternatives
    from ithrl.observations import ObservationStore, ObservationStoreRecoveryRequiredError

    state_file, store = _unstarted_run(inputs, tmp_path)
    before = store.path.read_bytes()
    metadata = store.path.stat()
    identity = (metadata.st_dev, metadata.st_ino)
    _hot_journal(store.path)
    with pytest.raises(ObservationStoreRecoveryRequiredError):
        store.validate_existing()
    initialized = Mock(side_effect=AssertionError("recovery must not initialize"))
    executed = Mock()
    monkeypatch.setattr(ObservationStore, "initialize", initialized)
    monkeypatch.setattr(alternatives, "_execute", executed)
    result = CliRunner().invoke(
        app, ["alternatives", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 0, result.output
    assert store.path.read_bytes() == before
    assert (store.path.stat().st_dev, store.path.stat().st_ino) == identity
    store.validate_existing()
    initialized.assert_not_called()
    executed.assert_called_once()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_discovery_cannot_recover_an_unbound_hot_store(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.observations import ObservationStore

    _, store = _unstarted_run(inputs, tmp_path)
    _hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes())
    recover = Mock(side_effect=AssertionError("discovery cannot grant recovery authority"))
    monkeypatch.setattr(ObservationStore, "recover_existing", recover)
    result = CliRunner().invoke(
        app,
        [
            "alternatives",
            "discover",
            str(tmp_path / "plan"),
            "--observation-store",
            str(store.path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "alternatives-unbound-store-recovery-unsupported"
    assert "new private store" in report["message"]
    assert (store.path.read_bytes(), journal.read_bytes()) == before
    recover.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("condition", ["terminal", "unbound", "replaced", "unsupported"])
def test_hot_store_recovery_refuses_without_active_bound_authority(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    from ithrl.alternatives.storage import replace_state
    from ithrl.cli import alternatives
    from ithrl.observations import ObservationStore, ObservationStoreError

    state_file, store = _unstarted_run(inputs, tmp_path)
    if condition == "terminal":
        with state_file.acquire_lock():
            state = state_file.load(store)
            state_file.write(
                replace_state(state, phase="stopped", refusal="alternatives-no-selection")
            )
    elif condition == "unbound":
        payload = json.loads(state_file.path.read_text())
        del payload["observation_store_identity"]
        state_file.path.write_text(json.dumps(payload))
    elif condition == "replaced":
        replacement = tmp_path / "replacement.sqlite"
        replacement.write_bytes(store.path.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(store.path)
    _hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes())
    recover = Mock(
        side_effect=ObservationStoreError("PRIVATE_RECOVERY_DIAGNOSTIC")
        if condition == "unsupported"
        else AssertionError("recovery is not authorized")
    )
    preflight = Mock(side_effect=AssertionError("must not preflight"))
    monkeypatch.setattr(ObservationStore, "recover_existing", recover)
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    result = CliRunner().invoke(
        app, ["alternatives", "resume", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["run_id"] == state_file.path.parent.name
    assert report["provider_call_accounting"] == "unknown"
    assert report["error_code"] == (
        {
            "terminal": "alternatives-recovery-required",
            "unsupported": "alternatives-store-recovery-unsupported",
        }.get(condition, "alternatives-observation-store-unbound")
    )
    assert "PRIVATE_RECOVERY_DIAGNOSTIC" not in result.output
    assert (store.path.read_bytes(), journal.read_bytes()) == before
    if condition == "unsupported":
        recover.assert_called_once()
    else:
        recover.assert_not_called()
    preflight.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize("phase", ["initial-calibration", "stopped"])
@pytest.mark.parametrize("hot", [False, True])
def test_invalid_confirmation_refuses_before_recovery_preflight_or_terminal_snapshot(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, hot: bool
) -> None:
    from ithrl.alternatives import engine
    from ithrl.alternatives.storage import replace_state
    from ithrl.cli import alternatives

    state_file, store = _unstarted_run(inputs, tmp_path)
    if phase == "stopped":
        with state_file.acquire_lock():
            state = state_file.load(store)
            state_file.write(
                replace_state(state, phase="stopped", refusal="alternatives-no-selection")
            )
    if hot:
        _hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes() if journal.exists() else None)
    modes = (
        stat.S_IMODE(store.path.stat().st_mode),
        stat.S_IMODE(journal.stat().st_mode) if journal.exists() else None,
    )
    recover = Mock(side_effect=AssertionError("invalid confirmation must not recover"))
    preflight = Mock(side_effect=AssertionError("invalid confirmation must not preflight"))
    snapshot = Mock(
        side_effect=AssertionError("invalid confirmation must not publish a terminal snapshot")
    )
    monkeypatch.setattr(ObservationStore, "recover_existing", recover)
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    monkeypatch.setattr(engine, "snapshot_alternatives", snapshot)
    result = CliRunner().invoke(
        app, ["alternatives", "confirm", str(state_file.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == "alternatives-calibration-review-required"
    assert (store.path.read_bytes(), journal.read_bytes() if journal.exists() else None) == before
    assert (
        stat.S_IMODE(store.path.stat().st_mode),
        stat.S_IMODE(journal.stat().st_mode) if journal.exists() else None,
    ) == modes
    recover.assert_not_called()
    preflight.assert_not_called()
    snapshot.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_native_hot_store_recovery_requires_acknowledgment_before_writes(
    native_receipt: tuple[CaseWorkspace, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.alternatives.engine import create_alternatives_run
    from ithrl.cli import alternatives

    workspace, _, _ = native_receipt
    output = tmp_path / "plan"
    runner = CliRunner()
    result = runner.invoke(app, receipt_arguments(native_receipt, output))
    assert result.exit_code == 0, result.output
    profile = load_alternatives_profile(output)
    plan = profile.execution_plan
    prepared = PreparedExperiment(
        experiment=profile.experiment,
        runner=_RecordedNativeRunner(profile),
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
    state_file = create_alternatives_run(
        case_path=workspace.root,
        evidence=workspace.load(),
        prepared=prepared,
        profile=profile,
        store=store,
    )
    _hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = (store.path.read_bytes(), journal.read_bytes())
    recover = ObservationStore.recover_existing
    identities: list[tuple[int, int]] = []

    def tracked_recovery(self: ObservationStore, *, expected_identity: tuple[int, int]) -> None:
        identities.append(expected_identity)
        recover(self, expected_identity=expected_identity)

    monkeypatch.setattr(ObservationStore, "recover_existing", tracked_recovery)
    preflight = Mock(side_effect=AssertionError("must not preflight before acknowledgement"))
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    values = ["alternatives", "resume", str(state_file.path.parent), "--format", "json"]
    result = runner.invoke(app, values)
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "alternatives-execution-acknowledgment-required"
    assert report["provider_call_accounting"] == "unknown"
    assert report["run_id"] == state_file.path.parent.name
    assert (store.path.read_bytes(), journal.read_bytes()) == before
    assert identities == []
    preflight.assert_not_called()
    preflight = Mock(return_value=(workspace.load(), prepared))
    execute = Mock()
    monkeypatch.setattr(alternatives, "_prepare_runtime", preflight)
    monkeypatch.setattr(alternatives, "_execute", execute)
    result = runner.invoke(app, [*values, "--acknowledge-model-execution"])
    assert result.exit_code == 0, result.output
    assert identities == [(store.path.stat().st_dev, store.path.stat().st_ino)]
    assert store.path.read_bytes() == original
    preflight.assert_called_once_with(profile, acknowledged=True)
    execute.assert_called_once()


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        ("unresolved-dispatch", 5),
        ("freshness-expired", 6),
        ("wall-time-budget", 6),
        ("provider-call-budget", 6),
        ("user-interrupt", 130),
        ("ineligible-block", 5),
        ("attempt-limit", 6),
        ("alternatives-collection-incomplete", 5),
        ("alternatives-calibration-failed", 4),
        ("alternatives-no-selection", 4),
    ],
)
def test_returned_collector_refusal_has_nonzero_exit_with_durable_report(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: str, expected: int
) -> None:
    from ithrl.alternatives import engine
    from ithrl.alternatives.storage import replace_state

    async def stopped(*, state_file: AlternativesStateFile, store: ObservationStore, **kwargs: Any):
        with state_file.acquire_lock():
            state = state_file.load(store)
            state_file.write(replace_state(state, refusal=refusal))
        return engine.snapshot_alternatives(state_file, store)

    monkeypatch.setattr(engine, "run_alternatives", stopped)
    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    executed = runner.invoke(app, ["alternatives", "discover", str(output), "--format", "json"])
    assert executed.exit_code == expected, executed.output
    report = json.loads(executed.output)
    assert report["refusal"] == report["error_code"] == refusal
    assert report["usage"]["charged_provider_calls"] == 0
    assert str(tmp_path) not in executed.output


@pytest.mark.parametrize(
    "command",
    [
        ["alternatives", "discover"],
        ["alternatives", "confirm"],
        ["alternatives", "resume"],
        ["inspect", "alternatives"],
        ["prepare", "alternatives"],
    ],
)
def test_staged_commands_explain_their_boundary(command: list[str]) -> None:
    result = CliRunner().invoke(app, [*command, "--help"])
    assert result.exit_code == 0
    assert (
        "original" in result.output.lower()
        or "confirm" in result.output.lower()
        or "saved" in result.output.lower()
        or "review" in result.output.lower()
    )


def test_complete_unconfirmed_report_retains_scientific_outcome_and_exit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ithrl.cli.alternatives import _finish
    from ithrl.cli.output import OutputFormat

    # The result owner supplies a completed family's verdict; rendering must not
    # turn scientific nonconfirmation into an operational error or successful exit.
    report = {
        "run_id": "alternatives-" + "a" * 32,
        "phase": "complete",
        "selected_members": 1,
        "members": [{"member": 1, "confirmed": False, "status": "unresolved", "lower_bound": -0.2}],
        "refusal": None,
    }
    with pytest.raises(typer.Exit) as stopped:
        _finish(deepcopy(report), OutputFormat.JSON)
    assert stopped.value.exit_code == 4
    rendered = json.loads(capsys.readouterr().out)
    assert rendered == report
    assert rendered["members"][0]["confirmed"] is False
    assert "error_code" not in rendered


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_discovery_missing_exact_numerics_has_install_guidance(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, source = inputs
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(workspace, source, output))
    assert prepared.exit_code == 0, prepared.output
    before = (output / "profile.json").read_bytes()
    monkeypatch.setitem(sys.modules, "scipy.special", None)
    result = runner.invoke(app, ["alternatives", "discover", str(output), "--format", "json"])
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "alternatives-extra-required"
    assert "ithrl[alternatives]" in report["message"]
    assert (output / "profile.json").read_bytes() == before
    assert not (workspace.root / ".runs").exists()


@pytest.mark.parametrize("command", ["confirm", "resume", "inspect"])
@pytest.mark.parametrize("numerics_available", [True, False])
@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
def test_operator_completed_family_uses_saved_evidence_and_requires_exact_numerics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    numerics_available: bool,
) -> None:
    from ithrl.alternatives.contracts import alternatives_implementation_digest
    from ithrl.alternatives.results import AlternativesEvidence, write_alternatives_result
    from ithrl.cli import alternatives
    from unit.test_alternatives_results import _snapshot

    # Reuse the validated frozen-block fixture. One observation per final arm is
    # complete but insufficient for its preservation certificate; no runner runs.
    saved = _snapshot(tmp_path, members=1, samples=1)
    # Its unit-test implementation marker is deliberately synthetic. This fresh
    # canonical CLI artifact records the current implementation's actual digest.
    saved = AlternativesEvidence.model_validate(
        {
            **saved.model_dump(),
            "state": {
                **saved.state.model_dump(),
                "implementation_digest": alternatives_implementation_digest(),
            },
        }
    )
    assert saved.state.phase == "complete"
    assert saved.member_preservation(1).confirmed is False
    state_file = AlternativesStateFile.create(saved.state)
    path = saved.state.profile.case_path / "results" / (saved.state.run_id + ".json")
    write_alternatives_result(path, saved)
    before = path.read_bytes()
    runtime = Mock(side_effect=AssertionError("completed evidence must not prepare a runtime"))
    monkeypatch.setattr(alternatives, "_prepare_runtime", runtime)
    if not numerics_available:
        monkeypatch.setitem(sys.modules, "scipy.special", None)
    values = (
        ["inspect", "alternatives", str(path)]
        if command == "inspect"
        else ["alternatives", command, str(state_file.path.parent)]
    )
    result = CliRunner().invoke(app, [*values, "--format", "json"])
    report = json.loads(result.output)
    if numerics_available:
        assert result.exit_code == (0 if command == "inspect" else 4), result.output
        assert report["phase"] == "complete"
        assert report["members"][0]["confirmed"] is False
    else:
        assert result.exit_code == 2, result.output
        assert report["error_code"] == "alternatives-extra-required"
        assert "ithrl[alternatives]" in report["message"]
    assert path.read_bytes() == before
    runtime.assert_not_called()
