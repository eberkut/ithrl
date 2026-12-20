"""Ablation refusals retain durable charges without exposing private evidence."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, NoReturn, override
from unittest.mock import Mock

import pytest
import typer
from test_ablation_cli import Inputs, arguments
from test_ablation_cli import inputs as inputs
from typer.testing import CliRunner

from ithrl.ablation import engine, results
from ithrl.ablation.contracts import AblationError
from ithrl.ablation.results import AblationEvidence
from ithrl.ablation.storage import AblationStateFile
from ithrl.case.filesystem import atomic_write
from ithrl.cli import ablation as ablation_cli
from ithrl.cli import app
from ithrl.cli.output import OutputFormat
from ithrl.mutation import ContextSelection
from ithrl.runner import PreparedAttempt, RunResult
from native_support.ablation import campaign, run
from native_support.comparison import ComparisonFixture, CountedFixtureRunner

linux_publication = pytest.mark.skipif(
    sys.platform != "linux", reason="publication requires Linux atomic no-replace rename"
)

type CompletedFamily = tuple[ComparisonFixture, AblationStateFile, AblationEvidence]


@pytest.fixture(scope="module")
def completed_family(tmp_path_factory: pytest.TempPathFactory) -> CompletedFamily:
    class RecordedCalls(CountedFixtureRunner):
        @override
        async def run(
            self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
        ) -> RunResult:
            result = await super().run(attempt, runtime_deadline=runtime_deadline)
            return result.model_copy(
                update={
                    "provider": attempt.execution_plan.capability.provider,
                    "endpoint": attempt.execution_plan.capability.endpoint,
                    "accounting": result.accounting.model_copy(
                        update={"provider_calls_started": 1, "provider_calls_completed": 1}
                    ),
                }
            )

    fixture, _, parent = campaign(
        tmp_path_factory.mktemp("ablation-cli-refusals"), runner=RecordedCalls()
    )
    assert run(fixture, parent).state.phase == "review"
    complete = run(fixture, parent, "confirm")
    assert complete.state.phase == "complete"
    return fixture, parent, complete


@linux_publication
@pytest.mark.parametrize("action", ["resume", "confirm"])
@pytest.mark.parametrize("failure", ["source", "report", "snapshot", "accounting"])
def test_report_only_continuation_never_turns_saved_usage_into_zero_calls(
    completed_family: CompletedFamily,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    failure: str,
) -> None:
    fixture, parent, complete = completed_family
    expected_usage = results.ablation_report(complete)["usage"]
    assert expected_usage["charged_provider_calls"] > 0
    before = parent.path.read_bytes(), fixture.store.path.read_bytes()
    attempts = len(fixture.runner.attempts)
    runtime = Mock(
        side_effect=AssertionError("report-only continuation must not prepare a runtime")
    )
    monkeypatch.setattr(ablation_cli, "_prepare_runtime", runtime)
    if failure in {"source", "accounting"}:
        monkeypatch.setattr(
            "ithrl.ablation.inference.require_exact_numerics",
            Mock(side_effect=ImportError("PRIVATE_MISSING_NUMERICS")),
        )
    elif failure == "report":
        monkeypatch.setattr(
            results, "ablation_report", Mock(side_effect=ImportError("PRIVATE_MISSING_NUMERICS"))
        )
    else:
        monkeypatch.setattr(
            engine, "snapshot_ablation", Mock(side_effect=ImportError("PRIVATE_SNAPSHOT_FAILURE"))
        )
    if failure == "accounting":
        monkeypatch.setattr(
            "ithrl.families.results.family_usage",
            Mock(side_effect=RuntimeError("PRIVATE_ACCOUNTING_FAILURE")),
        )
    result = CliRunner().invoke(
        app, ["ablate", action, str(parent.path.parent), "--format", "json"]
    )
    assert result.exit_code == (2 if failure == "snapshot" else 70), result.output
    report = json.loads(result.output)
    if failure in {"source", "report"}:
        assert report["provider_call_accounting"] == "durable"
        assert report["usage"] == expected_usage
    else:
        assert report["provider_call_accounting"] == "unknown"
        assert "usage" not in report
    assert "provider_calls" not in report
    assert "confirmed" not in report
    assert "members" not in report
    assert len(fixture.runner.attempts) == attempts
    assert (parent.path.read_bytes(), fixture.store.path.read_bytes()) == before
    runtime.assert_not_called()
    _assert_private(result.output, complete.state.profile.case_path)


def _assert_private(output: str, root: Path) -> None:
    assert "PRIVATE_" not in output
    assert str(root) not in output


@linux_publication
def test_execution_failure_keeps_a_real_unresolved_dispatch_charged(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.sampling as sampling

    async def lose_dispatch(**_kwargs: Any) -> NoReturn:
        raise RuntimeError("PRIVATE_EXECUTION_DIAGNOSTIC")

    monkeypatch.setattr(sampling, "observe_once", lose_dispatch)
    plan = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(inputs, plan))
    assert prepared.exit_code == 0, prepared.output
    before = {
        path: path.read_bytes()
        for path in (inputs.profile, inputs.selection, plan / "profile.json")
    }
    executed = runner.invoke(
        app,
        [
            "ablate",
            "calibrate",
            str(plan),
            "--observation-store",
            str(tmp_path / "observations.sqlite"),
            "--format",
            "json",
        ],
    )
    assert executed.exit_code == 70, executed.output
    report = json.loads(executed.output)
    assert report["error_code"] == "ablation-execution-stopped"
    assert report["pending_dispatches"] == 1
    assert report["usage"]["pending_runner_seconds"] == 1
    assert report["usage"]["charged_provider_calls"] == 0
    snapshot = results.load_ablation_result(
        inputs.workspace.root / "results" / (report["run_id"] + ".json")
    )
    assert sum(child.pending is not None for child in snapshot.runs) == 1
    assert not any(block.attempts for block in snapshot.blocks)
    assert all(path.read_bytes() == content for path, content in before.items())
    _assert_private(executed.output, tmp_path)


@linux_publication
@pytest.mark.parametrize(
    ("failure", "expected_exit", "expected_error"),
    [
        ("runtime", 70, "ablation-execution-stopped"),
        ("domain", 2, "ablation-current-execution-mismatch"),
        ("cancelled", 130, "ablation-interrupted"),
        ("interrupt", 130, "ablation-interrupted"),
    ],
)
def test_execution_boundary_recovers_completed_durable_usage_after_failure(
    completed_family: CompletedFamily,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    expected_exit: int,
    expected_error: str,
) -> None:
    fixture, parent, complete = completed_family
    expected_usage = results.ablation_report(complete)["usage"]
    attempts_before = len(fixture.runner.attempts)
    store_before = fixture.store.path.read_bytes()

    async def fail_execution(**_kwargs: Any) -> NoReturn:
        if failure == "domain":
            raise AblationError("ablation-current-execution-mismatch")
        if failure == "cancelled":
            raise asyncio.CancelledError("PRIVATE_EXECUTION_DIAGNOSTIC")
        if failure == "interrupt":
            raise KeyboardInterrupt("PRIVATE_EXECUTION_DIAGNOSTIC")
        raise RuntimeError("PRIVATE_EXECUTION_DIAGNOSTIC")

    monkeypatch.setattr(engine, "run_ablation", fail_execution)
    with pytest.raises(typer.Exit) as error:
        ablation_cli._execute(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action="resume",
            output_format=OutputFormat.JSON,
        )
    assert error.value.exit_code == expected_exit
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["error_code"] == expected_error
    assert report["run_id"] == complete.state.run_id
    assert report["phase"] == "complete"
    assert report["usage"] == expected_usage
    assert report["pending_dispatches"] == 0
    assert len(fixture.runner.attempts) == attempts_before
    assert fixture.store.path.read_bytes() == store_before
    _assert_private(output, complete.state.profile.case_path)


@linux_publication
@pytest.mark.parametrize("failure", ["snapshot", "accounting"])
def test_unrecoverable_execution_evidence_reports_unknown_instead_of_zero(
    completed_family: CompletedFamily,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    fixture, parent, complete = completed_family

    async def fail_execution(**_kwargs: Any) -> NoReturn:
        raise RuntimeError("PRIVATE_EXECUTION_DIAGNOSTIC")

    monkeypatch.setattr(engine, "run_ablation", fail_execution)
    if failure == "snapshot":
        monkeypatch.setattr(
            engine,
            "snapshot_ablation",
            Mock(side_effect=RuntimeError("PRIVATE_SNAPSHOT_DIAGNOSTIC")),
        )
    else:
        monkeypatch.setattr(
            results,
            "ablation_report",
            Mock(side_effect=ValueError("PRIVATE_REPORT_DIAGNOSTIC")),
        )
        monkeypatch.setattr(
            "ithrl.families.results.family_usage",
            Mock(side_effect=ValueError("PRIVATE_ACCOUNTING_DIAGNOSTIC")),
        )
    with pytest.raises(typer.Exit) as error:
        ablation_cli._execute(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action="resume",
            output_format=OutputFormat.JSON,
        )
    assert error.value.exit_code == 70
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["error_code"] == "ablation-recovery-required"
    assert report["provider_call_accounting"] == "unknown"
    assert report["run_id"] == complete.state.run_id
    assert "provider_calls" not in report
    assert "usage" not in report
    _assert_private(output, complete.state.profile.case_path)


@linux_publication
@pytest.mark.parametrize("cancelled", [False, True])
def test_result_interpretation_failure_keeps_usage_without_statistical_claims(
    completed_family: CompletedFamily,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cancelled: bool,
) -> None:
    fixture, parent, complete = completed_family
    expected_usage = results.ablation_report(complete)["usage"]
    attempts_before = len(fixture.runner.attempts)

    def fail_report(_result: AblationEvidence) -> NoReturn:
        if cancelled:
            raise asyncio.CancelledError("PRIVATE_REPORT_DIAGNOSTIC")
        raise ValueError("PRIVATE_REPORT_DIAGNOSTIC")

    monkeypatch.setattr(results, "ablation_report", fail_report)
    with pytest.raises(typer.Exit) as error:
        ablation_cli._execute(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action="resume",
            output_format=OutputFormat.JSON,
        )
    assert error.value.exit_code == (130 if cancelled else 70)
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["error_code"] == "ablation-report-unavailable"
    assert report["provider_call_accounting"] == "durable"
    assert report["usage"] == expected_usage
    assert report["pending_dispatches"] == 0
    assert "confirmed" not in report
    assert "members" not in report
    assert len(fixture.runner.attempts) == attempts_before
    _assert_private(output, complete.state.profile.case_path)


@pytest.mark.parametrize("fault", ["case-path", "timeout", "fixed-input", "missing-workspace"])
def test_preparation_refuses_mismatched_or_unsupported_inputs_without_publication(
    inputs: Inputs, tmp_path: Path, fault: str
) -> None:
    output = tmp_path / "plan"
    values = arguments(inputs, output)
    if fault == "case-path":
        payload = json.loads(inputs.profile.read_text())
        payload["case_path"] = str(tmp_path / "PRIVATE_OTHER_CASE")
        inputs.profile.write_text(json.dumps(payload))
        expected = "ablation-profile-case-mismatch"
    elif fault == "missing-workspace":
        payload = json.loads(inputs.profile.read_text())
        payload["original_workspace"] = str(tmp_path / "PRIVATE_MISSING_WORKSPACE")
        inputs.profile.write_text(json.dumps(payload))
        expected = "ablation-input-invalid"
    elif fault == "timeout":
        settings = tmp_path / "settings.toml"
        atomic_write(settings, "[limits]\nattempt_timeout_seconds=2\n")
        values.extend(["--settings", str(settings)])
        expected = "ablation-recorded-timeout-mismatch"
    else:
        fixed = next(
            node.id for node in inputs.workspace.load().context.nodes if node.path == "/input/6"
        )
        inputs.selection.write_text(
            ContextSelection(removed_context_ids=(fixed,)).model_dump_json()
        )
        expected = "ablation-fixed-input-change"
    protected = {path: path.read_bytes() for path in (inputs.profile, inputs.selection)}
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error_code"] == expected
    assert all(path.read_bytes() == content for path, content in protected.items())
    assert not output.exists()
    assert not (inputs.workspace.root / ".runs").exists()
    _assert_private(result.output, tmp_path)


@pytest.mark.parametrize("changed", ["selection", "case"])
def test_preparation_detects_changes_after_materialization(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    bind = ablation_cli.bind_ablation_profile
    profile_before = inputs.profile.read_bytes()
    request_path = inputs.workspace.root / "request.json"
    request_before = request_path.read_bytes()

    def concurrent_writer(*args: Any, **kwargs: Any) -> Any:
        profile = bind(*args, **kwargs)
        if changed == "selection":
            inputs.selection.write_text(inputs.selection.read_text() + "\n")
        else:
            manifest = inputs.workspace.root / "case.toml"
            captured = inputs.workspace.load().manifest.captured_at
            manifest.write_text(manifest.read_text().replace(captured, "2026-01-01T00:00:00Z"))
        return profile

    monkeypatch.setattr(ablation_cli, "bind_ablation_profile", concurrent_writer)
    output = tmp_path / "plan"
    result = CliRunner().invoke(app, arguments(inputs, output))
    assert result.exit_code == 2, result.output
    expected = "ablation-input-changed" if changed == "selection" else "ablation-source-changed"
    assert json.loads(result.output)["error_code"] == expected
    assert inputs.profile.read_bytes() == profile_before
    assert request_path.read_bytes() == request_before
    assert not output.exists()
    _assert_private(result.output, tmp_path)


@linux_publication
def test_human_preparation_summary_renders_nested_values_without_source_ids(
    inputs: Inputs, tmp_path: Path
) -> None:
    values = arguments(inputs, tmp_path / "plan")
    values[values.index("--format") + 1] = "human"
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 0, result.output
    assert "maximum attempts: 78" in result.output
    assert "distinct neighbors: 2" in result.output
    assert (
        'confirmation samples: {"original": 10, "candidate": 10, "neighbor": 10}' in result.output
    )
    assert '"closure-reaches-fixed-input"' in result.output
    assert "provider calls: 0" in result.output
    assert "prior confirmation sample credit: 0" in result.output
    profile = ablation_cli.load_ablation_profile(tmp_path / "plan")
    assert all(root.context_id not in result.output for root in profile.roots)
    _assert_private(result.output, tmp_path)


@pytest.mark.parametrize("command", ["prepare", "calibrate", "confirm", "resume", "inspect"])
def test_optional_dependency_failure_identifies_the_extra_without_private_diagnostics(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    unavailable = Mock(side_effect=ImportError("PRIVATE_DEPENDENCY_DIAGNOSTIC"))
    plan = tmp_path / "plan"
    if command == "prepare":
        monkeypatch.setattr(ablation_cli, "bind_ablation_profile", unavailable)
        values = arguments(inputs, plan)
    elif command == "calibrate":
        monkeypatch.setattr(ablation_cli, "load_ablation_profile", unavailable)
        values = ["ablate", command, str(plan), "--format", "json"]
    elif command == "inspect":
        monkeypatch.setattr(results, "load_ablation_result", unavailable)
        values = [
            "inspect",
            "ablate",
            str(tmp_path / "PRIVATE_RESULT.json"),
            "--case",
            str(inputs.workspace.root),
            "--format",
            "json",
        ]
    else:
        monkeypatch.setattr(ablation_cli, "_continue", unavailable)
        values = ["ablate", command, str(plan), "--format", "json"]
    result = CliRunner().invoke(app, values)
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "ablation-extra-required"
    assert "ithrl[ablation]" in report["message"]
    assert not plan.exists()
    _assert_private(result.output, tmp_path)


@linux_publication
def test_new_calibration_preserves_an_unbound_hot_store_for_operator_recovery(
    inputs: Inputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.observations import ObservationStore
    from storage_support import leave_hot_journal

    plan = tmp_path / "plan"
    runner = CliRunner()
    prepared = runner.invoke(app, arguments(inputs, plan))
    assert prepared.exit_code == 0, prepared.output
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    leave_hot_journal(store.path)
    journal = store.path.with_name(store.path.name + "-journal")
    before = {path: path.read_bytes() for path in (store.path, journal, plan / "profile.json")}
    recovery = Mock(side_effect=AssertionError("an unbound store must not be recovered"))
    runtime = Mock(side_effect=AssertionError("unresolved accounting must precede runtime setup"))
    monkeypatch.setattr(ObservationStore, "recover_existing", recovery)
    monkeypatch.setattr(ablation_cli, "_prepare_runtime", runtime)
    result = runner.invoke(
        app,
        [
            "ablate",
            "calibrate",
            str(plan),
            "--observation-store",
            str(store.path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "ablation-unbound-store-recovery-unsupported"
    assert report["status"] == "refused"
    assert "Preserve the database and journal" in report["message"]
    assert "new private store" in report["message"]
    assert all(path.read_bytes() == content for path, content in before.items())
    assert not (inputs.workspace.root / ".runs").exists()
    recovery.assert_not_called()
    runtime.assert_not_called()
    _assert_private(result.output, tmp_path)


@linux_publication
def test_native_recovery_requires_acknowledgment_before_touching_the_journal(
    tmp_path: Path,
) -> None:
    from storage_support import leave_hot_journal

    fixture, _, parent = campaign(tmp_path, runner=CountedFixtureRunner())
    leave_hot_journal(fixture.store.path)
    journal = fixture.store.path.with_name(fixture.store.path.name + "-journal")
    before = {path: path.read_bytes() for path in (fixture.store.path, journal, parent.path)}
    result = CliRunner().invoke(
        app, ["ablate", "resume", str(parent.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["error_code"] == "ablation-execution-acknowledgment-required"
    assert report["provider_call_accounting"] == "unknown"
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not fixture.runner.attempts


@linux_publication
@pytest.mark.parametrize("command", ["confirm", "resume"])
@pytest.mark.parametrize(
    "fault", ["unbound-private-name", "missing-profile", "relocated", "noncanonical-store"]
)
def test_continuation_rejects_unbound_or_relocated_metadata_before_database_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    fault: str,
) -> None:
    from ithrl.observations import ObservationStore

    _, _, parent = campaign(tmp_path)
    payload = json.loads(parent.path.read_text())
    if fault == "unbound-private-name":
        del payload["observation_store_identity"]
        directory = tmp_path / "PRIVATE_RUN_NAME"
    elif fault == "noncanonical-store":
        payload["observation_store"] = "//" + payload["observation_store"].lstrip("/")
        directory = parent.path.parent
    else:
        if fault == "missing-profile":
            del payload["profile"]
        directory = tmp_path / parent.path.parent.name
    directory.mkdir(mode=0o700, exist_ok=True)
    destination = directory / parent.path.name
    if destination.exists():
        destination.write_text(json.dumps(payload))
    else:
        atomic_write(destination, json.dumps(payload))
    before = destination.read_bytes()
    database = Mock(side_effect=AssertionError("invalid metadata must not open a database"))
    monkeypatch.setattr(ObservationStore, "__init__", database)
    result = CliRunner().invoke(app, ["ablate", command, str(destination), "--format", "json"])
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert (
        report["error_code"]
        == {
            "unbound-private-name": "ablation-observation-store-unbound",
            "missing-profile": "ablation-input-invalid",
            "relocated": "ablation-canonical-run-required",
            "noncanonical-store": "ablation-observation-store-mismatch",
        }[fault]
    )
    if fault == "unbound-private-name":
        assert report["provider_call_accounting"] == "unknown"
        assert "run_id" not in report
    assert destination.read_bytes() == before
    database.assert_not_called()
    _assert_private(result.output, tmp_path)


@linux_publication
@pytest.mark.parametrize(
    "refusal",
    [
        "ablation-observation-store-replaced",
        "ablation-observation-store-unavailable",
        "ablation-implementation-changed",
    ],
)
def test_continuation_cannot_treat_unresolved_bound_store_authority_as_zero_usage(
    completed_family: CompletedFamily,
    monkeypatch: pytest.MonkeyPatch,
    refusal: str,
) -> None:
    fixture, parent, complete = completed_family
    parent_before = parent.path.read_bytes()
    store_before = fixture.store.path.read_bytes()
    monkeypatch.setattr(
        AblationStateFile, "load_for_recovery", Mock(side_effect=AblationError(refusal))
    )
    runtime = Mock(side_effect=AssertionError("unresolved authority must not prepare a runtime"))
    monkeypatch.setattr(ablation_cli, "_prepare_runtime", runtime)
    result = CliRunner().invoke(
        app, ["ablate", "resume", str(parent.path.parent), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["provider_call_accounting"] == "unknown"
    assert report["error_code"] == (
        refusal
        if refusal == "ablation-implementation-changed"
        else "ablation-observation-store-unbound"
    )
    assert "usage" not in report
    assert "provider_calls" not in report
    assert parent.path.read_bytes() == parent_before
    assert fixture.store.path.read_bytes() == store_before
    runtime.assert_not_called()
    _assert_private(result.output, complete.state.profile.case_path)


@pytest.mark.parametrize(
    ("phase", "refusal", "confirmed", "expected_exit"),
    [
        ("stopped", "user-interrupt", None, 130),
        ("stopped", "provider-call-budget", None, 6),
        ("stopped", "calibration-failed", None, 5),
        ("complete", None, False, 4),
    ],
)
def test_reported_terminal_outcome_sets_the_operator_exit_status(
    capsys: pytest.CaptureFixture[str],
    phase: str,
    refusal: str | None,
    confirmed: bool | None,
    expected_exit: int,
) -> None:
    report = {"phase": phase, "refusal": refusal, "confirmed": confirmed}
    with pytest.raises(typer.Exit) as error:
        ablation_cli._finish(report, OutputFormat.JSON)
    assert error.value.exit_code == expected_exit
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["phase"] == phase
    assert rendered["confirmed"] is confirmed
    if refusal is not None:
        assert rendered["error_code"] == refusal
        assert rendered["exit_code"] == expected_exit


def test_calibration_invalid_plan_is_a_content_safe_workflow_refusal(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app, ["ablate", "calibrate", str(tmp_path / "PRIVATE_MISSING_PLAN"), "--format", "json"]
    )
    assert result.exit_code == 2, result.output
    report = json.loads(result.output)
    assert report["kind"] == "ablation-error"
    assert report["status"] == "refused"
    assert report["error_code"] == "ablation-profile-invalid"
    _assert_private(result.output, tmp_path)
