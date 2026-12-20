"""Sampled CLI orchestration with credential-free, bounded service doubles."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
import typer
from typer._click import termui

import ithrl.cli.sampled as sampled
from ithrl.calibration import SampledCalibrationResult
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli.output import ExitCode, OutputFormat, SampledOutput, render_sampled
from ithrl.execution import CapabilityProfile, ResourceLimits, SafetyPolicy
from ithrl.experiment import (
    ExperimentDefinition,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
)
from ithrl.observations import ObservationOutcome
from ithrl.results import CalibrationOutcome, CalibrationStopReason
from ithrl.synthetic import extract_inference
from ithrl.workflow import PreparedExperiment

FIXTURE = Path(__file__).parents[1] / "fixtures/synthetic-trace.json"


@dataclass(frozen=True, slots=True)
class _PreparedCase:
    workspace: CaseWorkspace
    evidence: CaseEvidence
    prepared: SimpleNamespace
    original_workspace: Path
    observation_store: Path


@pytest.fixture
def prepared_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _PreparedCase:
    def fixture_candidate(*_args: object) -> SimpleNamespace:
        return SimpleNamespace(digest="fixture-digest")

    monkeypatch.setattr(
        sampled,
        "prepare_candidate",
        fixture_candidate,
    )
    workspace = extract_inference(
        FIXTURE, inference_call_id="synthetic-ac-001", case_path=tmp_path / "case"
    )
    evidence = workspace.load()
    deterministic = ExperimentDefinition.from_toml(evidence.default_experiment)
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(),
            "runner_type": "codex",
            "deterministic": False,
            "harness": "codex",
            "runtime_harness_version": "fixture-1",
            "provider": "fixture-provider",
            "endpoint": "https://example.invalid/responses",
            "provider_calls_per_attempt": 2,
            "provider_transport": "required",
            "cancellation_grace_seconds": 3,
        }
    )
    experiment = SampledExperimentDefinition(
        schema_version=1,
        target=deterministic.target,
        oracle=deterministic.oracle,
        runner=NativeRunnerConfig(type="codex", required_capability_digest=capability.digest),
        calibration=SampledCalibrationPhase(required_valid=2, minimum_matches=1, max_attempts=3),
    )
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider=capability.provider,
        allowed_endpoint=capability.endpoint,
    )
    limits = ResourceLimits(max_provider_calls=2, max_wall_time_seconds=12)
    # Only orchestration uses this double; native selection/preflight have their
    # own contract tests, so no native runtime or model can be launched here.
    prepared = SimpleNamespace(
        experiment=experiment,
        identity="fixture-identity",
        safety_policy=policy,
        resource_limits=limits,
        execution_plan=SimpleNamespace(
            digest="a" * 64,
            capability=capability,
            target_type=experiment.target.type,
            decision_digest=None,
            model_requested="fixture-model",
        ),
    )
    original = tmp_path / "original workspace"
    original.mkdir()
    store = tmp_path / "private" / "observations.sqlite"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return _PreparedCase(workspace, evidence, prepared, original, store)


def _invoke(
    prepared_case: _PreparedCase,
    *,
    dry_run: bool = False,
    calibrate_only: bool = True,
    acknowledge_model_execution: bool = False,
    observation_store: Path | None = None,
    output_format: OutputFormat = OutputFormat.JSON,
    max_wall_time_seconds: int | None = None,
    inter_attempt_delay_seconds: int = 0,
    experiment_path: Path | None = None,
) -> None:
    sampled.handle_sampled_shrink(
        prepared_case.workspace,
        prepared_case.evidence,
        cast(PreparedExperiment, prepared_case.prepared),
        dry_run=dry_run,
        calibrate_only=calibrate_only,
        acknowledge_model_execution=acknowledge_model_execution,
        original_workspace=prepared_case.original_workspace,
        observation_store=(
            observation_store if observation_store is not None else prepared_case.observation_store
        ),
        output_format=output_format,
        max_wall_time_seconds=max_wall_time_seconds,
        inter_attempt_delay_seconds=inter_attempt_delay_seconds,
        experiment_path=experiment_path,
    )


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock, Mock]:
    store = Mock(return_value=SimpleNamespace(list_compatible=Mock(return_value=())))
    run = Mock(side_effect=AssertionError("calibration must not dispatch"))
    save = Mock(side_effect=AssertionError("results must not be saved"))
    monkeypatch.setattr(sampled, "ObservationStore", store)
    monkeypatch.setattr(sampled, "run_sampled_calibration", run)
    monkeypatch.setattr(sampled, "save_sampled_calibration_result", save)
    return store, run, save


def test_dry_run_has_reproducible_bounds_without_store_or_calibration(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
) -> None:
    experiment_path = prepared_case.workspace.root / "experiments" / "explicit.toml"
    _invoke(
        prepared_case,
        dry_run=True,
        calibrate_only=False,
        max_wall_time_seconds=200,
        inter_attempt_delay_seconds=2,
        experiment_path=experiment_path,
    )
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert output.err == ""
    assert report["schema_version"] == 1
    assert report["kind"] == "sampled"
    assert report["status"] == "ready"
    assert report["max_attempts"] == 3
    assert report["required_valid"] == 2
    assert report["minimum_matches"] == 1
    assert report["max_provider_calls"] == 6
    assert report["max_runner_seconds"] == 45
    assert report["max_wall_time_seconds"] == 200
    assert report["inter_attempt_delay_seconds"] == 2
    assert report["max_tokens"] is None
    assert report["harness_started"] is True
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == report["actions_executed"] == 0
    command = shlex.split(report["next_command"])
    assert command[command.index("--original-workspace") + 1] == str(
        prepared_case.original_workspace
    )
    assert command[command.index("--observation-store") + 1] == str(prepared_case.observation_store)
    for flag, value in (
        ("--required-valid", "2"),
        ("--minimum-matches", "1"),
        ("--max-attempts", "3"),
        ("--attempt-timeout", "12"),
        ("--max-provider-calls", "6"),
        ("--max-wall-time", "200"),
        ("--inter-attempt-delay", "2"),
        ("--experiment", str(experiment_path)),
    ):
        assert command[command.index(flag) + 1] == value
    assert "--acknowledge-model-execution" in command
    assert not prepared_case.observation_store.exists()
    assert not (prepared_case.workspace.root / "results").exists()
    for service in services:
        service.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("harness", "unsafe\nharness", "unsafe or missing harness"),
        ("runtime_harness_version", "unsafe\nversion", "unsafe or missing harness version"),
        ("provider", "unsafe\nprovider", "provider cannot be safely displayed"),
        (
            "endpoint",
            "https://fixture.invalid/unsafe\nendpoint",
            "endpoint cannot be safely displayed",
        ),
    ],
)
def test_preflight_refuses_unsafe_public_identity_fields(
    prepared_case: _PreparedCase, field: str, value: str, message: str
) -> None:
    plan = prepared_case.prepared.execution_plan
    plan.capability = CapabilityProfile.model_validate(
        {**plan.capability.model_dump(), field: value}
    )
    with pytest.raises(ValueError, match=message):
        sampled._preflight_report(
            workspace=prepared_case.workspace,
            prepared=cast(PreparedExperiment, prepared_case.prepared),
            original_workspace=prepared_case.original_workspace,
            observation_store=prepared_case.observation_store,
        )


def test_preflight_forwards_input_cap_and_resolves_default_store_without_opening_it(
    prepared_case: _PreparedCase,
) -> None:
    plan = prepared_case.prepared.execution_plan
    plan.capability = CapabilityProfile.model_validate(
        {**plan.capability.model_dump(), "input_token_limit_enforcement": "pre-dispatch"}
    )
    prepared_case.prepared.resource_limits = ResourceLimits(
        max_provider_calls=2, max_wall_time_seconds=12, max_input_tokens=1000
    )
    report = sampled._preflight_report(
        workspace=prepared_case.workspace,
        prepared=cast(PreparedExperiment, prepared_case.prepared),
        original_workspace=prepared_case.original_workspace,
        observation_store=None,
    )
    assert report.next_command is not None
    command = shlex.split(report.next_command)
    assert command[command.index("--max-input-tokens") + 1] == "1000"
    assert "--observation-store" in command
    assert not Path(command[command.index("--observation-store") + 1]).exists()


def test_preflight_omits_an_overlong_command(prepared_case: _PreparedCase) -> None:
    report = sampled._preflight_report(
        workspace=prepared_case.workspace,
        prepared=cast(PreparedExperiment, prepared_case.prepared),
        original_workspace=Path("/" + "long" * 600),
        observation_store=prepared_case.observation_store,
    )
    assert report.next_command is None
    assert report.next_command_shell is None


def test_preflight_requires_the_sampled_experiment_contract(prepared_case: _PreparedCase) -> None:
    prepared_case.prepared.experiment = ExperimentDefinition.from_toml(
        prepared_case.evidence.default_experiment
    )
    with pytest.raises(ValueError, match="sampled experiment required"):
        sampled._preflight_report(
            workspace=prepared_case.workspace,
            prepared=cast(PreparedExperiment, prepared_case.prepared),
            original_workspace=prepared_case.original_workspace,
            observation_store=prepared_case.observation_store,
        )


@pytest.mark.parametrize("interactive", [False, True])
def test_acknowledgement_required_or_declined_before_store_writes(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interactive: bool,
) -> None:
    monkeypatch.setattr(sampled.sys.stdin, "isatty", lambda: interactive)
    confirm = Mock(return_value=False)
    monkeypatch.setattr(sampled.typer, "confirm", confirm)
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case)
    assert raised.value.exit_code == ExitCode.USAGE
    output = capsys.readouterr()
    preflight = json.loads(output.err)
    report = json.loads(output.out)
    assert preflight["status"] == "ready"
    assert report["error_code"] == (
        "acknowledgement-declined" if interactive else "acknowledgement-required"
    )
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == 0
    assert bool(confirm.call_count) is interactive
    for service in services:
        service.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "status", "exit_code"),
    [
        (RuntimeError("PRIVATE_EXCEPTION"), "incomplete", ExitCode.PROVIDER),
        (KeyboardInterrupt(), "interrupted", ExitCode.CANCELLED),
        (asyncio.CancelledError(), "interrupted", ExitCode.CANCELLED),
    ],
)
def test_post_dispatch_failures_never_claim_zero_or_expose_exception_text(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
    failure: BaseException,
    status: str,
    exit_code: ExitCode,
) -> None:
    services[1].side_effect = failure
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case, acknowledge_model_execution=True)
    assert raised.value.exit_code == exit_code
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["status"] == status
    assert report["provider_call_accounting"] == "started-unknown"
    assert report["provider_calls"] is None
    assert "PRIVATE_EXCEPTION" not in output.out + output.err
    services[0].assert_called_once()
    services[1].assert_called_once()
    services[2].assert_not_called()


@pytest.mark.parametrize(
    ("outcome", "stop_reason", "retry_safe", "remaining", "expected_exit", "continuation"),
    [
        ("measurable", "valid-sample-limit", True, True, None, False),
        ("not-measurable", "valid-sample-limit", True, True, ExitCode.INCONCLUSIVE, False),
        ("inconclusive", "valid-sample-limit", True, True, ExitCode.INCONCLUSIVE, False),
        ("refused", "safety-refusal", False, True, ExitCode.UNSUPPORTED, False),
        ("incomplete", "unsafe-retry", False, True, ExitCode.PROVIDER, False),
        ("incomplete", "attempt-limit", True, False, ExitCode.BUDGET, False),
        ("incomplete", "wall-time-budget", True, True, ExitCode.BUDGET, True),
        ("incomplete", "user-interrupt", True, True, ExitCode.CANCELLED, True),
    ],
)
def test_outcomes_have_truthful_accounting_and_only_safe_continuations(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
    outcome: CalibrationOutcome,
    stop_reason: CalibrationStopReason,
    retry_safe: bool,
    remaining: bool,
    expected_exit: ExitCode | None,
    continuation: bool,
) -> None:
    observations = (
        Mock(valid=True, allows_fresh_attempt=Mock(return_value=True)),
        Mock(
            valid=False,
            allows_fresh_attempt=Mock(return_value=retry_safe),
            outcome=ObservationOutcome.RUNNER_ERROR,
            error_category="transport",
            recorded_at=datetime.now(UTC),
            attempt_evidence=SimpleNamespace(reason_code="child-timeout"),
        ),
    )
    result = SampledCalibrationResult(outcome, stop_reason, observations)
    summary = SimpleNamespace(
        provider_calls_started=2,
        provider_calls_may_have_started=2,
        provider_calls_possible=0,
        stop_reason=stop_reason,
        outcome=outcome,
        observations_recorded=2 if remaining else 3,
        matches=1,
        no_matches=0,
        invalid_observations=0,
        runner_errors=1,
        actions_executed=0,
        elapsed_milliseconds=1200,
    )
    services[1].side_effect = None
    services[1].return_value = result
    services[2].side_effect = None
    services[2].return_value = SimpleNamespace(
        summary=summary, root=prepared_case.workspace.root / "results/fixture"
    )
    if expected_exit is None:
        _invoke(prepared_case, acknowledge_model_execution=True)
    else:
        with pytest.raises(typer.Exit) as raised:
            _invoke(prepared_case, acknowledge_model_execution=True)
        assert raised.value.exit_code == expected_exit
    output = capsys.readouterr()
    assert json.loads(output.err.splitlines()[0])["status"] == "ready"
    assert "Calibration: original 1/2 valid (2 attempts)" in output.err
    report = json.loads(output.out)
    assert report["status"] == ("interrupted" if stop_reason == "user-interrupt" else outcome)
    assert report["provider_call_accounting"] == "accounted"
    assert report["provider_calls"] == 2
    assert report["attempts_used"] == summary.observations_recorded
    assert report["runner_error_category"] == "transport"
    assert report["runner_error_reason_code"] == "child-timeout"
    assert "private native error text" not in json.dumps(report)
    human_report = SampledOutput.model_validate(report)
    render_sampled(human_report, OutputFormat.HUMAN)
    human = capsys.readouterr().out
    assert "last runner error transport: child-timeout" in human
    assert "private native error text" not in human
    assert bool(report["next_command"]) is continuation
    services[2].assert_called_once()


@pytest.mark.parametrize("relative", ["case", "original", "native-attempts", "native-output"])
def test_observation_storage_cannot_overlap_protected_or_disposable_state(
    prepared_case: _PreparedCase,
    tmp_path: Path,
    relative: str,
) -> None:
    workspace = prepared_case.workspace
    original = prepared_case.original_workspace
    roots = {
        "case": workspace.root,
        "original": original,
        "native-attempts": tmp_path / "data/ithrl/native-attempts",
        "native-output": tmp_path / "data/ithrl/native-output",
    }
    with pytest.raises(ValueError, match="overlaps protected state"):
        sampled._observation_store_path(workspace, original, roots[relative] / "store.sqlite")


@pytest.mark.skipif(os.name != "posix", reason="POSIX controlling-directory contract")
@pytest.mark.parametrize("private_child", ["absent", "existing", "planned"])
def test_shared_store_directory_requires_a_private_child(
    prepared_case: _PreparedCase, tmp_path: Path, private_child: str
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    parent = shared
    if private_child != "absent":
        parent = shared / "private"
        if private_child == "existing":
            parent.mkdir(mode=0o700)
    store = parent / "observations.sqlite"
    arguments = (prepared_case.workspace, prepared_case.original_workspace, store)
    if private_child != "absent":
        assert sampled._observation_store_path(*arguments) == store
    else:
        with pytest.raises(ValueError, match="writable by other users"):
            sampled._observation_store_path(*arguments)
    assert not store.exists()
    if private_child == "planned":
        assert not parent.exists()
    if parent.exists():
        assert list(parent.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink-free path contract")
def test_shared_store_directory_cannot_redirect_during_resolution(
    prepared_case: _PreparedCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    parent = shared / "new-private"
    store = parent / "observations.sqlite"
    target = tmp_path / "untouched"
    target.mkdir(mode=0o700)
    resolve = Path.resolve

    def redirect(path: Path, strict: bool = False) -> Path:
        if path == store:
            parent.symlink_to(target, target_is_directory=True)
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", redirect)
    with pytest.raises(ValueError, match="changed during validation"):
        sampled._observation_store_path(
            prepared_case.workspace, prepared_case.original_workspace, store
        )
    assert list(target.iterdir()) == []
    assert not store.exists()


@pytest.mark.parametrize(
    "suffix", ["", ".calibration.lock", ".calibration.inflight", "-wal", "-shm", "-journal"]
)
def test_store_lifecycle_hardlinks_refused_before_ack_or_write(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    suffix: str,
) -> None:
    store = prepared_case.observation_store
    store.parent.mkdir()
    source = tmp_path / "other-file"
    source.write_text("protected content")
    os.link(source, store.with_name(store.name + suffix))
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case, acknowledge_model_execution=True)
    assert raised.value.exit_code == ExitCode.UNSUPPORTED
    report = json.loads(capsys.readouterr().out)
    assert report["error_code"] == "sampled-preflight-invalid"
    assert report["provider_call_accounting"] == "not-started"
    assert source.read_text() == "protected content"
    for service in services:
        service.assert_not_called()


@pytest.mark.parametrize("stage", ["preflight", "render", "store"])
@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, asyncio.CancelledError])
def test_interruption_before_dispatch_is_sampled_and_explicitly_unstarted(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stage: str,
    interrupt: type[BaseException],
) -> None:
    if stage == "preflight":
        monkeypatch.setattr(sampled, "_preflight_report", Mock(side_effect=interrupt))
    elif stage == "render":
        monkeypatch.setattr(sampled, "render_sampled", Mock(side_effect=interrupt))
    else:
        services[0].side_effect = interrupt
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case, acknowledge_model_execution=True)
    assert raised.value.exit_code == ExitCode.CANCELLED
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1
    assert report["kind"] == "sampled"
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == 0
    services[1].assert_not_called()
    services[2].assert_not_called()


@pytest.mark.parametrize("unsafe", ["store-symlink", "parent-symlink", "directory", "dotdot"])
def test_unsafe_store_paths_refused_without_writes(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    unsafe: str,
) -> None:
    store = prepared_case.observation_store
    target = tmp_path / "other"
    target.mkdir()
    if unsafe == "parent-symlink":
        store.parent.symlink_to(target, target_is_directory=True)
    elif unsafe == "store-symlink":
        store.parent.mkdir()
        store.symlink_to(target / "untouched.sqlite")
    elif unsafe == "directory":
        store.mkdir(parents=True)
    else:
        store = tmp_path / "private/../other/store.sqlite"
    with pytest.raises(typer.Exit):
        _invoke(prepared_case, observation_store=store, acknowledge_model_execution=True)
    report = json.loads(capsys.readouterr().out)
    assert report["error_code"] == "sampled-preflight-invalid"
    assert report["provider_call_accounting"] == "not-started"
    assert list(target.iterdir()) == []
    for service in services:
        service.assert_not_called()


def test_human_dry_run_distinguishes_probe_from_provider_calls(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _invoke(prepared_case, dry_run=True, calibrate_only=False, output_format=OutputFormat.HUMAN)
    output = capsys.readouterr().out
    assert "harness started True" in output
    assert "provider calls  0 (execution did not start)" in output
    assert "token bound     unknown" in output
    assert "requested model fixture-model" in output
    assert "actions-denied" in output
    for service in services:
        service.assert_not_called()


@pytest.mark.parametrize(
    ("accounted", "may_have_started", "possible"), [(None, 7, 1), (7, 7, 0), (2, 2, 1)]
)
def test_ambiguous_or_overbound_summary_cannot_be_rendered_as_known_calls(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
    accounted: int | None,
    may_have_started: int,
    possible: int,
) -> None:
    services[1].side_effect = None
    services[1].return_value = SampledCalibrationResult("incomplete", "unsafe-retry", ())
    services[2].side_effect = None
    services[2].return_value = SimpleNamespace(
        root=prepared_case.workspace.root / "results/fixture",
        summary=SimpleNamespace(
            provider_calls_started=accounted,
            provider_calls_may_have_started=may_have_started,
            provider_calls_possible=possible,
            outcome="incomplete",
            stop_reason="unsafe-retry",
            observations_recorded=3,
            matches=0,
            no_matches=0,
            invalid_observations=0,
            runner_errors=3,
            actions_executed=None,
            elapsed_milliseconds=None,
        ),
    )
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case, acknowledge_model_execution=True)
    assert raised.value.exit_code == ExitCode.PROVIDER
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "incomplete"
    assert report["provider_call_accounting"] == "started-unknown"
    assert report["provider_calls"] is None
    assert report["next_command"] is None


def test_actual_typer_confirmation_ctrl_c_is_interrupted_not_declined(
    prepared_case: _PreparedCase,
    services: tuple[Mock, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sampled.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(termui, "visible_prompt_func", Mock(side_effect=KeyboardInterrupt()))
    with pytest.raises(typer.Exit) as raised:
        _invoke(prepared_case)
    assert raised.value.exit_code == ExitCode.CANCELLED
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "interrupted"
    assert report["kind"] == "sampled"
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == 0
    for service in services:
        service.assert_not_called()
