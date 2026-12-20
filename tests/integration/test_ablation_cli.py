"""Provider-free complete-neighborhood preparation and reviewed CLI collection."""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from ithrl.ablation.preparation import load_ablation_profile
from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.cli import app
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import ComparisonProfile, save_comparison_profile
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.context import MAX_JSON_DEPTH
from ithrl.experiment import parse_experiment_toml
from ithrl.mutation import ContextSelection
from ithrl.synthetic import extract_inference

linux_publication = pytest.mark.skipif(
    sys.platform != "linux", reason="publication requires Linux atomic no-replace rename"
)


@dataclass(frozen=True)
class Inputs:
    workspace: CaseWorkspace
    profile: Path
    selection: Path


@pytest.fixture
def inputs(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    nodes = {node.path: node.id for node in evidence.context.nodes}
    arm = {"required_valid": 3, "max_attempts": 3}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [nodes["/input/0"]]},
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
    source = tmp_path / "source-profile.json"
    save_comparison_profile(source, profile)
    selection = tmp_path / "selection.json"
    atomic_write(
        selection,
        ContextSelection(
            removed_context_ids=tuple(nodes[f"/input/{index}"] for index in (1, 3, 4, 5))
        ).model_dump_json(),
    )
    return Inputs(workspace, source, selection)


def arguments(inputs: Inputs, output: Path) -> list[str]:
    return [
        "prepare",
        "ablate",
        str(inputs.workspace.root),
        "--profile",
        str(inputs.profile),
        "--selection",
        str(inputs.selection),
        "--output",
        str(output),
        "--margin",
        "0.35",
        "--alpha",
        "0.05",
        "--original-samples",
        "10",
        "--candidate-samples",
        "10",
        "--neighbor-samples",
        "10",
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


@linux_publication
def test_preparation_and_dry_run_do_not_detect_or_create_a_store(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.cli import native
    from ithrl.observations import ObservationStore

    detect = Mock(side_effect=AssertionError("native detection forbidden"))
    store = Mock(side_effect=AssertionError("store access forbidden"))
    monkeypatch.setattr(native, "native_selection", detect)
    monkeypatch.setattr(ObservationStore, "initialize", store)
    snapshots = {path: path.read_bytes() for path in (inputs.profile, inputs.selection)}
    output = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(inputs, output))
    assert prepared.exit_code == 0, prepared.output
    report = json.loads(prepared.output)
    assert report["distinct_neighbors"] == 2
    assert {root["neighbor_slot"] for root in report["roots"] if root["neighbor_slot"]} == {
        "neighbor-1",
        "neighbor-2",
    }
    assert any(root["exclusion"] == "closure-reaches-fixed-input" for root in report["roots"])
    assert all(
        root.context_id not in prepared.output for root in load_ablation_profile(output).roots
    )
    assert report["maximum_attempts"] == 78
    assert report["endpoint_tail_error"] == 0.025
    assert report["provider_calls"] == report["actions_executed"] == 0
    assert report["prior_confirmation_sample_credit"] == 0
    assert str(tmp_path) not in prepared.output
    assert all(path.read_bytes() == value for path, value in snapshots.items())
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o700
        assert stat.S_IMODE((output / "profile.json").stat().st_mode) == 0o600
    dry = runner.invoke(app, ["ablate", "calibrate", str(output), "--dry-run", "--format", "json"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.output) == report
    assert not (inputs.workspace.root / ".runs").exists()
    detect.assert_not_called()
    store.assert_not_called()


@linux_publication
def test_selection_sources_are_explicit_and_unconfirmed(inputs: Inputs, tmp_path: Path) -> None:
    runner = CliRunner()
    output = tmp_path / "plan"
    values = arguments(inputs, output)
    index = values.index("--selection")
    del values[index : index + 2]
    result = runner.invoke(app, values)
    assert result.exit_code == 2
    assert json.loads(result.output)["error_code"] == "ablation-selection-required"
    assert "--selection" in result.output
    assert "--result" in result.output
    assert not output.exists()
    result = runner.invoke(app, [*arguments(inputs, output), "--result", str(tmp_path / "missing")])
    assert result.exit_code == 2
    assert json.loads(result.output)["error_code"] == "ablation-selection-required"
    result = runner.invoke(app, arguments(inputs, output))
    assert result.exit_code == 0, result.output
    profile = load_ablation_profile(output)
    assert profile.selection_status == "unconfirmed"
    assert profile.selection_profile_compatible is None
    assert not profile.selected_from_result


def test_missing_settings_identify_the_required_options(inputs: Inputs, tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        [
            "prepare",
            "ablate",
            str(inputs.workspace.root),
            "--profile",
            str(inputs.profile),
            "--selection",
            str(inputs.selection),
            "--output",
            str(tmp_path / "plan"),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "ablation-settings-required"
    for flag in (
        "--margin",
        "--alpha",
        "--original-samples",
        "--candidate-samples",
        "--neighbor-samples",
        "--max-wall-time",
    ):
        assert flag in report["message"]


@pytest.mark.parametrize("which", ["profile", "selection"])
@pytest.mark.parametrize("corruption", ["duplicate", "nonfinite", "depth"])
def test_private_json_validation_precedes_typed_parsing(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
    corruption: str,
) -> None:
    path = inputs.profile if which == "profile" else inputs.selection
    text = path.read_text()
    if corruption == "duplicate":
        text = text.replace(
            "{",
            '{"schema_version":9,' if which == "profile" else '{"removed_context_ids":["foreign"],',
            1,
        )
    elif corruption == "nonfinite":
        text = text.replace("{", '{"private":NaN,', 1)
    else:
        text = '{"private":' + "[" * (MAX_JSON_DEPTH + 1) + "0" + "]" * (MAX_JSON_DEPTH + 1) + "}"
    path.write_text(text)
    model = ComparisonProfile if which == "profile" else ContextSelection
    typed_parser = Mock(wraps=model.model_validate_json)
    monkeypatch.setattr(model, "model_validate_json", typed_parser)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 2, result.output
    assert not output.exists()
    assert "foreign" not in result.output
    typed_parser.assert_not_called()


@linux_publication
@pytest.mark.parametrize("after_rename", [False, True])
def test_preparation_reports_whether_a_plan_was_published_before_sync_failure(
    inputs: Inputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    after_rename: bool,
) -> None:
    from ithrl.cli import comparison_preparation

    output = tmp_path / "plan"
    sync = comparison_preparation._sync_directory

    def fail_sync(path: Path) -> None:
        if output.exists() == after_rename:
            raise OSError("PRIVATE_SYNC_FAILURE")
        sync(path)

    monkeypatch.setattr(comparison_preparation, "_sync_directory", fail_sync)
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert output.exists() is after_rename
    assert "PRIVATE_SYNC_FAILURE" not in result.output
    if after_rename:
        assert report["error_code"] == "preparation-published-durability-unconfirmed"
        assert "preserve it; do not retry at the same path" in report["message"]
        before = (output / "profile.json").read_bytes()
        retry = CliRunner().invoke(app, arguments(inputs, output))
        assert retry.exit_code == 2
        assert (output / "profile.json").read_bytes() == before
    else:
        assert report["error_code"] == "ablation-input-invalid"
        assert "was published" not in report["message"]


@pytest.mark.parametrize("command", [["ablate", "unknown"], ["ablate", "calibrate"]])
def test_command_line_errors_keep_the_json_contract(command: list[str]) -> None:
    result = CliRunner().invoke(app, [*command, "--format", "json"])
    assert result.exit_code == 2
    report = json.loads(result.output)
    assert report["error_code"] == "invalid-command-line"
    assert report["command"] == "ablate"


@linux_publication
def test_saved_reduction_selection_retains_historical_disposition(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    reduced = runner.invoke(
        app,
        [
            "shrink",
            str(inputs.workspace.root),
            "--max-candidates",
            "1",
            "--observation-store",
            str(tmp_path / "search.sqlite"),
            "--format",
            "json",
        ],
    )
    assert reduced.exit_code == 6, reduced.output
    snapshots = tuple((inputs.workspace.root / "results").iterdir())
    assert len(snapshots) == 1
    values = arguments(inputs, tmp_path / "plan")
    index = values.index("--selection")
    values[index : index + 2] = ["--result", str(snapshots[0])]
    prepared = runner.invoke(app, values)
    assert prepared.exit_code == 0, prepared.output
    profile = load_ablation_profile(tmp_path / "plan")
    assert profile.selected_from_result
    assert profile.selection_status == "not-run"
    assert profile.selection_profile_compatible is False
    report = json.loads(prepared.output)
    assert report["candidate_preservation"] == "unconfirmed-current-family"
    assert report["prior_confirmation_sample_credit"] == 0

    from ithrl.cli import ablation as ablation_cli

    bind = ablation_cli.bind_ablation_profile

    def change_snapshot(*args: Any, **kwargs: Any) -> Any:
        bound = bind(*args, **kwargs)
        summary = snapshots[0] / "summary.json"
        summary.write_text(summary.read_text() + "\n")
        return bound

    monkeypatch.setattr(ablation_cli, "bind_ablation_profile", change_snapshot)
    retry = tmp_path / "retry"
    values[values.index(str(tmp_path / "plan"))] = str(retry)
    refused = runner.invoke(app, values)
    assert refused.exit_code == 2, refused.output
    assert json.loads(refused.output)["error_code"] == "ablation-input-changed"
    assert not retry.exists()


@linux_publication
def test_reusable_settings_allow_explicit_overrides(inputs: Inputs, tmp_path: Path) -> None:
    settings = tmp_path / "settings.toml"
    atomic_write(
        settings,
        """margin = 0.35
alpha = 0.1
original_samples = 10
candidate_samples = 10
neighbor_samples = 10
seed = 1
freshness_seconds = 3600
[limits]
max_provider_calls = 0
max_wall_time_seconds = 1000
""",
    )
    result = CliRunner().invoke(
        app,
        [
            "prepare",
            "ablate",
            str(inputs.workspace.root),
            "--profile",
            str(inputs.profile),
            "--selection",
            str(inputs.selection),
            "--output",
            str(tmp_path / "plan"),
            "--settings",
            str(settings),
            "--alpha",
            "0.05",
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["alpha"] == 0.05


@pytest.mark.parametrize("which", ["profile", "selection"])
@pytest.mark.parametrize("unsafe", ["permissions", "symlink"])
def test_unsafe_selection_inputs_are_refused_without_publication(
    inputs: Inputs, tmp_path: Path, which: str, unsafe: str
) -> None:
    path = inputs.profile if which == "profile" else inputs.selection
    if unsafe == "permissions":
        if os.name != "posix":
            pytest.skip("private file modes are POSIX-specific")
        path.chmod(0o644)
    else:
        original = path.with_suffix(".original")
        path.rename(original)
        path.symlink_to(original)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 2, result.output
    assert not output.exists()
    assert str(path) not in result.output


@linux_publication
def test_calibration_review_confirmation_and_offline_non_replay(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    plan, store = tmp_path / "plan", tmp_path / "observations.sqlite"
    result = runner.invoke(app, arguments(inputs, plan))
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        app,
        [
            "ablate",
            "calibrate",
            str(plan),
            "--observation-store",
            str(store),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    review = json.loads(result.output)
    assert review["phase"] == "review"
    run = inputs.workspace.root / ".runs" / review["run_id"]
    from ithrl.cli import ablation as ablation_cli
    from ithrl.observations import ObservationStore, ObservationStoreRecoveryRequiredError

    forbidden = Mock(side_effect=AssertionError("review resume must not access the native runtime"))
    recovery = Mock(side_effect=AssertionError("review resume must not recover a store"))
    read = ablation_cli.read_private_input

    def stale_phase(path: Path) -> str:
        # Calibration finishes between the preliminary read and the parent lock.
        payload = json.loads(read(path))
        payload["phase"] = "calibration"
        return json.dumps(payload)

    with monkeypatch.context() as patch:
        patch.setattr(ablation_cli, "read_private_input", stale_phase)
        patch.setattr(ablation_cli, "_prepare_runtime", forbidden)
        patch.setattr(ObservationStore, "recover_existing", recovery)
        result = runner.invoke(app, ["ablate", "resume", str(run), "--format", "json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["phase"] == "review"
        patch.setattr(
            ablation_cli,
            "_validated_store",
            Mock(side_effect=ObservationStoreRecoveryRequiredError("recovery required")),
        )
        result = runner.invoke(app, ["ablate", "resume", str(run), "--format", "json"])
        assert result.exit_code == 2, result.output
        assert json.loads(result.output)["error_code"] == "ablation-review-store-recovery-required"
    forbidden.assert_not_called()
    recovery.assert_not_called()
    result = runner.invoke(app, ["ablate", "confirm", str(run), "--format", "json"])
    assert result.exit_code == 0, result.output
    complete = json.loads(result.output)
    assert complete["phase"] == "complete"
    assert complete["confirmed"] is True
    before = store.read_bytes()
    resumed = runner.invoke(app, ["ablate", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.output) == complete
    assert store.read_bytes() == before
    for path in tmp_path.glob("observations.sqlite*"):
        path.unlink()
    inspected = runner.invoke(app, ["inspect", "ablate", str(run), "--format", "json"])
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.output) == complete
    assert not tuple(tmp_path.glob("observations.sqlite*"))
    snapshot = inputs.workspace.root / "results" / (complete["run_id"] + ".json")
    copied = tmp_path / "copied.json"
    atomic_write(copied, snapshot.read_text())
    missing_case = runner.invoke(app, ["inspect", "ablate", str(copied), "--format", "json"])
    assert missing_case.exit_code == 2, missing_case.output
    assert json.loads(missing_case.output)["error_code"] == "ablation-inspection-case-required"
    archive = tmp_path / "archive" / "results" / ("ablation-" + "0" * 32 + ".json")
    archive.parent.mkdir(parents=True, mode=0o700)
    atomic_write(archive, snapshot.read_text())
    for copy in (copied, archive):
        copied_report = runner.invoke(
            app,
            [
                "inspect",
                "ablate",
                str(copy),
                "--case",
                str(inputs.workspace.root),
                "--format",
                "json",
            ],
        )
        assert copied_report.exit_code == 0, copied_report.output
        assert json.loads(copied_report.output) == complete
    renamed = snapshot.with_name("ablation-" + "0" * 32 + ".json")
    atomic_write(renamed, snapshot.read_text())
    wrong_name = runner.invoke(app, ["inspect", "ablate", str(renamed), "--format", "json"])
    assert wrong_name.exit_code == 2, wrong_name.output
    assert json.loads(wrong_name.output)["error_code"] == "ablation-canonical-run-required"
    copied_case = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "copied-case",
    )
    assert copied_case.load().digest == inputs.workspace.load().digest
    overridden = runner.invoke(
        app,
        ["inspect", "ablate", str(renamed), "--case", str(copied_case.root), "--format", "json"],
    )
    assert overridden.exit_code == 2, overridden.output
    assert json.loads(overridden.output)["error_code"] == "ablation-canonical-run-required"
    copied_run = copied_case.root / ".runs" / run.name
    copied_run.mkdir(parents=True, mode=0o700)
    (copied_case.root / "results").mkdir(mode=0o700)
    atomic_write(copied_case.root / "results" / snapshot.name, snapshot.read_text())
    for directory in (copied_case.root, copied_run):
        refused = runner.invoke(app, ["inspect", "ablate", str(directory), "--format", "json"])
        assert refused.exit_code == 2, refused.output
        assert json.loads(refused.output)["error_code"] == "ablation-canonical-run-required"
    request_path = inputs.workspace.root / "request.json"
    original_request = request_path.read_bytes()
    changed = json.loads(original_request)
    changed["input"][0]["content"] = "PRIVATE_CONTENT_MUST_NOT_BE_PRINTED"
    request_path.write_text(json.dumps(changed))
    changed_source = runner.invoke(app, ["inspect", "ablate", str(run), "--format", "json"])
    assert changed_source.exit_code == 2, changed_source.output
    assert "PRIVATE_CONTENT_MUST_NOT_BE_PRINTED" not in changed_source.output
    request_path.write_bytes(original_request)


@linux_publication
def test_active_resume_recovers_bound_hot_journal_and_committed_pending_observation(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.sampling as sampling
    from ithrl.observations import (
        ObservationStore,
        ObservationStoreError,
        ObservationStoreRecoveryRequiredError,
    )
    from storage_support import leave_hot_journal

    runner = CliRunner()
    plan, store_path = tmp_path / "plan", tmp_path / "observations.sqlite"
    result = runner.invoke(app, arguments(inputs, plan))
    assert result.exit_code == 0, result.output
    ObservationStore(store_path).initialize()
    observe = sampling.observe_once

    async def lose_process(**kwargs: Any) -> Any:
        await observe(**kwargs)
        raise SystemExit("loss after durable observation")

    with monkeypatch.context() as patch:
        patch.setattr(sampling, "observe_once", lose_process)
        result = runner.invoke(
            app,
            [
                "ablate",
                "calibrate",
                str(plan),
                "--observation-store",
                str(store_path),
                "--format",
                "json",
            ],
        )
    assert result.exit_code != 0
    run = next((inputs.workspace.root / ".runs").glob("ablation-*"))
    metadata = store_path.stat()
    identity = metadata.st_dev, metadata.st_ino
    store = ObservationStore(store_path)
    leave_hot_journal(store_path)
    with pytest.raises(ObservationStoreRecoveryRequiredError):
        store.validate_existing()
    with monkeypatch.context() as patch:
        patch.setattr(
            ObservationStore, "recover_existing", Mock(side_effect=ObservationStoreError("failed"))
        )
        failed = runner.invoke(app, ["ablate", "resume", str(run), "--format", "json"])
        assert failed.exit_code == 2, failed.output
        assert json.loads(failed.output)["error_code"] == "ablation-store-recovery-unsupported"
        with pytest.raises(ObservationStoreRecoveryRequiredError):
            store.validate_existing()
    resumed = runner.invoke(app, ["ablate", "resume", str(run), "--format", "json"])
    assert resumed.exit_code == 0, resumed.output
    report = json.loads(resumed.output)
    assert report["phase"] == "review"
    assert report["pending_dispatches"] == 0
    assert (
        sum(
            arm["dispatched"]
            for member in report["members"]
            for arm in member["counts"]["calibration"].values()
        )
        == 18
    )
    assert (store_path.stat().st_dev, store_path.stat().st_ino) == identity
    assert not store_path.with_name(store_path.name + "-journal").exists()
    profile = load_ablation_profile(plan)
    rows = store.read_snapshot(
        case_digest=profile.original.case_digest,
        experiment_digest=profile.execution_plan.experiment_digest,
    )
    assert len(rows) == 18
