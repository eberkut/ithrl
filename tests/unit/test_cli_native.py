"""Credential-free tests of native CLI selection, never installed harnesses."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

import ithrl.cli.native as native
from ithrl.adapters import enumerate_decisions, parse_session
from ithrl.case import CaseEvidence, CaseFormatError, CaseWorkspace
from ithrl.cli import ExitCode, app
from ithrl.execution import (
    CapabilityProfile,
    PreflightIssue,
    PreflightReport,
    calibration_budget_bounds,
    resolve_execution_plan,
)
from ithrl.experiment import (
    CodexReplayConfig,
    ExperimentDefinition,
    FakeRunnerConfig,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledConfirmationPhase,
    SampledExperimentDefinition,
    SampledReductionPlan,
    SampledSearchPhase,
    SamplingArmTarget,
    UnavailableRunnerConfig,
)
from ithrl.extraction import extract_decision
from ithrl.runner import PreparedAttempt, prepare_candidate
from ithrl.runner.codex.capability import CodexCapabilityErrorCode
from ithrl.runner.codex.configuration import CodexConfigurationErrorCode
from ithrl.runner.codex.materialize import materialize_codex_attempt
from ithrl.runner.copilot.capability import CopilotCapabilityErrorCode
from ithrl.runner.copilot.configuration import CopilotConfigurationErrorCode
from ithrl.workflow import OraclePrerequisiteError, PreflightRefusedError

FIXTURE = Path(__file__).parents[1] / "fixtures/codex-session/rollout.jsonl"
PHASE = SampledCalibrationPhase(required_valid=2, minimum_matches=1, max_attempts=3)
_EXECUTABLE = native._executable


@pytest.mark.parametrize("limit", [0, 17, True])
def test_native_selection_rejects_invalid_per_attempt_caps_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    limit: int,
) -> None:
    workspace, evidence, original = native_case
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            calibration=PHASE,
            max_provider_calls_per_attempt=limit,
        )
    assert refused.value.code == "invalid-provider-call-limit"
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize(
    ("fault", "code"),
    [
        ("fake-runner", "sampled-experiment-required"),
        ("unknown-harness", "unsupported-harness"),
        ("copilot-call-cap", "unsupported-provider-call-limit"),
        ("harness-mismatch", "runner-evidence-mismatch"),
        ("missing-source", "source-evidence-unavailable"),
    ],
)
def test_native_selection_refuses_incompatible_source_and_runner_inputs(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    fault: str,
    code: str,
) -> None:
    workspace, evidence, original = native_case
    experiment = ExperimentDefinition.from_toml(evidence.default_experiment)
    if fault == "fake-runner":
        runner = FakeRunnerConfig(required_markers=("fixture",), final_text="Fixture complete.")
        experiment = experiment.model_copy(update={"runner": runner})
    elif fault in {"unknown-harness", "copilot-call-cap", "harness-mismatch"}:
        experiment = experiment.model_copy(
            update={
                "runner": UnavailableRunnerConfig(
                    harness="unknown" if fault == "unknown-harness" else "copilot"
                )
            }
        )
    elif fault == "missing-source":
        evidence._source_artifacts = ()
    evidence._default_experiment = experiment.to_toml()
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            calibration=PHASE,
            max_provider_calls_per_attempt=2 if fault == "copilot-call-cap" else None,
        )
    assert refused.value.code == code
    mocked_runtime[0].assert_not_called()


def test_native_limits_reject_unknown_harness() -> None:
    with pytest.raises(ValueError, match="unsupported native harness"):
        native.native_resource_limits("unknown", max_provider_calls=1)


@pytest.mark.parametrize("missing", ["provider", "model_requested"])
def test_changed_codex_identity_requires_complete_source_identity_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    missing: str,
) -> None:
    workspace, original_evidence, original = native_case
    evidence = CaseEvidence(
        manifest=original_evidence.manifest.model_copy(update={missing: None}),
        request=None,
        context=original_evidence.context,
        default_experiment=original_evidence.default_experiment,
        source_artifacts=original_evidence.source_artifacts,
        decision=original_evidence.decision,
    )
    with pytest.raises(native.NativeSelectionError) as caught:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            calibration=PHASE,
            model="different-model" if missing == "provider" else None,
            provider="other" if missing == "model_requested" else None,
        )
    assert caught.value.code == (
        "provider-unavailable" if missing == "provider" else "model-unavailable"
    )
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_native_runner_builders_refuse_unsupported_targets_before_runtime_lookup(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    harness: str,
) -> None:
    lookup = Mock(side_effect=AssertionError("runtime lookup before target validation"))
    monkeypatch.setattr(native, "_executable", lookup)
    options = {
        "state_parent": tmp_path / "state",
        "output_root": tmp_path / "output",
        "sources": (),
        "workspaces": (),
    }
    build = (
        partial(native._codex_runner, None, native_case[1], "shell-action", **options)
        if harness == "codex"
        else partial(native._copilot_runner, None, "unknown", **options)
    )
    with pytest.raises(native.NativeSelectionError) as caught:
        build()
    assert caught.value.code == "unsupported-target"
    lookup.assert_not_called()


def test_codex_builder_refuses_missing_provider_before_runtime_lookup(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    tmp_path: Path,
) -> None:
    original = native_case[1]
    evidence = CaseEvidence(
        manifest=original.manifest.model_copy(update={"provider": None}),
        request=None,
        context=original.context,
        default_experiment=original.default_experiment,
        source_artifacts=original.source_artifacts,
        decision=original.decision,
    )
    with pytest.raises(native.NativeSelectionError) as caught:
        native._codex_runner(
            None,
            evidence,
            "final-response",
            state_parent=tmp_path / "state",
            output_root=tmp_path / "output",
            sources=(),
            workspaces=(),
        )
    assert caught.value.code == "provider-unavailable"
    mocked_runtime[0].assert_not_called()


def test_codex_builder_refuses_a_missing_python_runtime_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(native, "sys", SimpleNamespace(executable=""))
    with pytest.raises(native.NativeSelectionError) as caught:
        native._codex_runner(
            None,
            native_case[1],
            "final-response",
            state_parent=tmp_path / "state",
            output_root=tmp_path / "output",
            sources=(),
            workspaces=(),
        )
    assert caught.value.code == "runtime-unavailable"
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_private_storage_failure_is_content_safe_and_never_probes(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    workspace, evidence, original = native_case
    monkeypatch.setattr(
        native, "private_data_root", Mock(side_effect=error_type("PRIVATE-STORAGE"))
    )
    with pytest.raises(native.NativeSelectionError) as caught:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)
    assert caught.value.code == "storage-unavailable"
    assert "PRIVATE-STORAGE" not in str(caught.value)
    mocked_runtime[0].assert_not_called()


def test_executable_lookup_returns_the_discovered_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "fixture-runtime"
    lookup = Mock(return_value=str(path))
    monkeypatch.setattr(native.shutil, "which", lookup)
    assert _EXECUTABLE("fixture-runtime") == path
    lookup.assert_called_once_with("fixture-runtime")


@pytest.mark.parametrize("kind", ["file", "parent-traversal", "symlink"])
def test_original_workspace_refuses_unsafe_paths(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "workspace"
    if kind == "file":
        path.write_text("fixture")
    elif kind == "parent-traversal":
        path = path / ".."
    else:
        path.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(native.NativeSelectionError) as refused:
        native._original_workspace(path)
    assert refused.value.code == "original-workspace-unavailable"


@pytest.mark.parametrize("value", ["", "relative"])
def test_harness_home_refuses_empty_or_relative_override(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("FIXTURE_HARNESS_HOME", value)
    with pytest.raises(native.NativeSelectionError) as refused:
        native._harness_home("FIXTURE_HARNESS_HOME", ".fixture")
    assert refused.value.code == "configuration-home-invalid"


@pytest.mark.parametrize(
    ("error", "code", "exit_code"),
    [
        (CaseFormatError("PRIVATE-SELECTION-DETAIL"), "invalid-sampled-input", ExitCode.USAGE),
        (
            OraclePrerequisiteError("PRIVATE-SELECTION-DETAIL"),
            "oracle-prerequisite",
            ExitCode.UNSUPPORTED,
        ),
        (
            PreflightRefusedError(
                PreflightReport(
                    ready=False,
                    plan=None,
                    issues=(
                        PreflightIssue(
                            code="runner-unavailable", message="PRIVATE-SELECTION-DETAIL"
                        ),
                    ),
                )
            ),
            "runner-unavailable",
            ExitCode.UNSUPPORTED,
        ),
        (KeyboardInterrupt(), "native-selection-interrupted", ExitCode.CANCELLED),
        (asyncio.CancelledError(), "native-selection-interrupted", ExitCode.CANCELLED),
        (RuntimeError("PRIVATE-SELECTION-DETAIL"), "native-selection-internal", ExitCode.INTERNAL),
    ],
)
def test_native_selection_failures_have_safe_structured_diagnostics(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    code: str,
    exit_code: ExitCode,
) -> None:
    workspace, _, original = native_case
    select = Mock(side_effect=error)
    monkeypatch.setattr(native, "native_selection", select)
    result = CliRunner().invoke(
        app,
        [
            "shrink",
            str(workspace.root),
            "--dry-run",
            "--original-workspace",
            str(original),
            "--required-valid",
            "2",
            "--minimum-matches",
            "1",
            "--max-attempts",
            "3",
            "--format",
            "json",
        ],
    )
    assert result.exit_code == exit_code, result.output
    report = json.loads(result.stdout)
    assert report["error_code"] == code
    assert report["provider_calls"] == 0
    assert "PRIVATE-SELECTION-DETAIL" not in result.output
    select.assert_called_once()


@pytest.fixture
def native_case(tmp_path: Path) -> tuple[CaseWorkspace, CaseEvidence, Path]:
    session = parse_session(FIXTURE)
    decision = enumerate_decisions(session)[0]
    workspace = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    )
    original = tmp_path / "original"
    original.mkdir()
    return workspace, workspace.load(), original


@pytest.fixture
def profile() -> CapabilityProfile:
    return CapabilityProfile(
        runner_type="codex",
        runner_version="1",
        harness="codex",
        runtime_harness_version="fixture",
        protocol_version="fixture-schema",
        source_schema="codex-rollout-jsonl",
        deterministic=False,
        supported_capture_types=("logical-session",),
        supported_materializations=("source-backed",),
        supported_context_operations=("dependency-closed-removal",),
        reconstruction_method="codex-app-server-inject-checkpoint-v1",
        supported_targets=("final-response",),
        provider_transport="required",
        provider_calls_per_attempt=2,
        tool_network_access="forbidden",
        action_visibility="not-applicable",
        action_denial="enforced",
        action_execution="denied",
        source_store_effect="unchanged",
        original_workspace_effect="unchanged",
        protected_state_enforcement="preventive",
        disposable_state_effect="writes",
        disposable_state_limit_enforcement="enforced",
        process_containment="process-group",
        supports_timeout=True,
        supports_cancellation=True,
        cancellation_grace_seconds=3,
        reports_usage=True,
        provider="fixture-provider",
        endpoint="https://example.invalid/responses",
    )


@pytest.fixture
def mocked_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: CapabilityProfile
) -> tuple[Mock, Mock]:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))

    def executable(name: str) -> Path:
        return tmp_path / name

    monkeypatch.setattr(native, "_executable", executable)
    monkeypatch.setattr(native, "CodexRuntime", Mock(return_value=SimpleNamespace()))
    monkeypatch.setattr(
        native,
        "resolve_codex_configuration",
        Mock(return_value=SimpleNamespace(authentication="openai-chatgpt-file")),
    )
    detector = Mock(return_value=profile)
    constructor = Mock(
        return_value=SimpleNamespace(capability_profile=profile, fingerprint="fixture-native-v1")
    )
    monkeypatch.setattr(native, "detect_codex_capability", detector)
    monkeypatch.setattr(native, "CodexRunner", constructor)
    return detector, constructor


def test_ordinary_case_resolves_explicit_samples_without_rewriting_evidence(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    original_experiment = (workspace.root / "experiments/default.toml").read_bytes()
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        calibration=PHASE,
        attempt_timeout_seconds=12,
        max_provider_calls=6,
    )

    assert selection.experiment.schema_version == 1
    assert selection.experiment.kind == "sampled"
    assert selection.experiment.calibration == PHASE
    assert selection.experiment.reduction is None
    assert isinstance(selection.experiment.runner, NativeRunnerConfig)
    assert selection.experiment.runner.required_capability_digest == profile.digest
    bounds = calibration_budget_bounds(PHASE, profile, selection.resource_limits)
    assert (bounds.attempts, bounds.provider_calls, bounds.runner_seconds) == (3, 6, 45)
    assert bounds.input_tokens is None
    assert selection.safety_policy.allowed_endpoint == profile.endpoint
    assert (workspace.root / "experiments/default.toml").read_bytes() == original_experiment
    assert workspace.load().digest == evidence.digest
    detector, constructor = mocked_runtime
    detector.assert_called_once()
    assert detector.call_args.kwargs["max_provider_calls_per_attempt"] == 16
    constructor.assert_called_once()
    assert constructor.call_args.kwargs["source_paths"][0].path == workspace.root
    assert constructor.call_args.kwargs["workspace_paths"][0].path == original
    assert selection.registry.resolve(selection.experiment.runner, evidence).issue is None
    wrong = selection.experiment.runner.model_copy(update={"required_capability_digest": "0" * 64})
    assert selection.registry.resolve(wrong, evidence).issue is not None


@pytest.mark.parametrize("saved", [False, True])
def test_explicit_provider_and_model_persist_selection_and_resolve_native_policy(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    profile: CapabilityProfile,
    saved: bool,
) -> None:
    workspace, evidence, original = native_case
    replay = CodexReplayConfig(provider="replay-provider", model="replay-model")
    effective_profile = profile.model_copy(update={"provider": replay.provider})
    detector, constructor = mocked_runtime
    detector.return_value = effective_profile
    constructor.return_value.capability_profile = effective_profile
    experiment = None
    if saved:
        experiment = SampledExperimentDefinition(
            target=ExperimentDefinition.from_toml(evidence.default_experiment).target,
            oracle=ExperimentDefinition.from_toml(evidence.default_experiment).oracle,
            runner=NativeRunnerConfig(
                type="codex",
                required_capability_digest=effective_profile.digest,
                model=replay.model,
                provider=replay.provider,
            ),
            calibration=PHASE,
        )
    resolver = Mock(return_value=SimpleNamespace(authentication="openai-chatgpt-file"))
    monkeypatch.setattr(native, "resolve_codex_configuration", resolver)
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        experiment=experiment,
        calibration=PHASE,
        model=None if saved else replay.model,
        provider=None if saved else replay.provider,
    )
    assert resolver.call_args.kwargs["provider_id"] == replay.provider
    assert constructor.call_args.kwargs["codex_replay"] == replay
    assert isinstance(selection.experiment.runner, NativeRunnerConfig)
    assert selection.experiment.runner.provider == replay.provider
    report = resolve_execution_plan(
        effective_profile,
        selection.experiment,
        evidence=evidence,
        runner_fingerprint="fixture-native-v1",
        safety_policy=selection.safety_policy,
        resource_limits=selection.resource_limits,
    )
    assert report.ready
    assert report.plan is not None
    assert report.plan.model_requested == replay.model
    assert report.plan.codex_replay == replay
    assert report.plan.inspection_metadata.reasoning_omitted


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("reasoning_effort", [None, "medium"])
def test_native_model_selection_binds_execution_without_changing_source(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    profile: CapabilityProfile,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    saved: bool,
    reasoning_effort: str | None,
) -> None:
    workspace, evidence, original = native_case
    if harness == "copilot":
        from native_support.copilot import _capability, _case

        root = tmp_path / "copilot"
        root.mkdir()
        _, workspace, evidence = _case(root, "final-response")
        profile = _capability("final-response")
    source_digest = evidence.digest
    source_model = evidence.manifest.model_requested
    decision = evidence.decision
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    baseline = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig.model_validate(
            {"type": harness, "required_capability_digest": profile.digest}
        ),
        calibration=PHASE,
    )
    replay = (
        CodexReplayConfig(provider="fixture-provider", model="gpt-6-luna")
        if harness == "codex"
        else None
    )
    configured = baseline.model_copy(
        update={
            "runner": baseline.runner.model_copy(
                update={
                    "model": "gpt-6-luna",
                    "reasoning_effort": reasoning_effort,
                }
            )
        }
    )
    runner = SimpleNamespace(capability_profile=profile, fingerprint="fixture-native-v1")
    monkeypatch.setattr(native, f"_{harness}_runner", Mock(return_value=runner))
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        experiment=configured if saved else baseline,
        model=None if saved else "gpt-6-luna",
        reasoning_effort=None if saved else reasoning_effort,
    )
    assert selection.experiment == configured
    assert isinstance(selection.experiment.runner, NativeRunnerConfig)
    assert selection.experiment.runner.provider is None
    plans = []
    for experiment in (baseline, selection.experiment):
        report = resolve_execution_plan(
            profile,
            experiment,
            evidence=evidence,
            runner_fingerprint=runner.fingerprint,
            safety_policy=selection.safety_policy,
            resource_limits=selection.resource_limits,
        )
        assert report.ready, report.issues
        assert report.plan is not None
        plans.append(report.plan)
        if harness == "codex":
            materialized = materialize_codex_attempt(
                PreparedAttempt(
                    evidence=evidence,
                    candidate=prepare_candidate(evidence, report.plan),
                    target=experiment.target,
                    execution_plan=report.plan,
                    safety_policy=selection.safety_policy,
                    resource_limits=selection.resource_limits,
                    phase="calibration",
                    arm="baseline",
                )
            )
            assert materialized.model == report.plan.model_requested
            if experiment is selection.experiment and reasoning_effort is not None:
                assert materialized.effort == reasoning_effort
            assert report.plan.inspection_metadata.reasoning_omitted is (
                report.plan.codex_replay is not None
            )
    assert plans[0].model_requested == source_model
    assert plans[1].model_requested == "gpt-6-luna"
    assert plans[1].codex_replay == replay
    assert plans[1].reasoning_effort == reasoning_effort
    assert plans[1].inspection_metadata.reasoning_effort == reasoning_effort
    assert plans[0].reasoning_effort is None
    assert "reasoning_effort" not in plans[0].model_dump()
    assert "reasoning_effort" not in plans[0].inspection_metadata.model_dump()
    assert plans[0].digest != plans[1].digest
    assert plans[0].target_digest == plans[1].target_digest == default.target.digest
    assert workspace.load().digest == source_digest
    assert workspace.load().manifest.model_requested == source_model
    assert workspace.load().decision == decision


@pytest.mark.parametrize("saved", [False, True])
def test_codex_changed_model_resolves_captured_provider_and_omits_reasoning(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
    saved: bool,
) -> None:
    workspace, evidence, original = native_case
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex",
            required_capability_digest=profile.digest,
            model="changed-model" if saved else None,
        ),
        calibration=PHASE,
    )
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        experiment=experiment,
        model=None if saved else "changed-model",
    )
    assert isinstance(selection.experiment.runner, NativeRunnerConfig)
    assert selection.experiment.runner.model == "changed-model"
    assert mocked_runtime[1].call_args.kwargs["codex_replay"] == CodexReplayConfig(
        provider="fixture-provider", model="changed-model", reasoning="omit"
    )
    assert workspace.load().manifest.provider == evidence.manifest.provider


def test_codex_explicit_captured_model_preserves_native_execution_identity(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        calibration=PHASE,
        model=evidence.manifest.model_requested,
    )
    report = resolve_execution_plan(
        profile,
        selection.experiment,
        evidence=evidence,
        runner_fingerprint="fixture-native-v1",
        safety_policy=selection.safety_policy,
        resource_limits=selection.resource_limits,
    )
    assert report.ready
    assert report.plan is not None
    materialized = materialize_codex_attempt(
        PreparedAttempt(
            evidence=evidence,
            candidate=prepare_candidate(evidence, report.plan),
            target=selection.experiment.target,
            execution_plan=report.plan,
            safety_policy=selection.safety_policy,
            resource_limits=selection.resource_limits,
            phase="calibration",
            arm="baseline",
        )
    )
    assert materialized.model == report.plan.model_requested == evidence.manifest.model_requested
    assert materialized.provider == evidence.manifest.provider
    assert report.plan.codex_replay is None


def test_native_model_mismatch_refuses_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex",
            required_capability_digest=profile.digest,
            model="gpt-6-luna",
        ),
        calibration=PHASE,
    )
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            experiment=experiment,
            model="other-model",
        )
    assert refused.value.code == "model-mismatch"
    mocked_runtime[0].assert_not_called()


def test_saved_provider_mismatch_refuses_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=profile.digest, provider="saved-provider"
        ),
        calibration=PHASE,
    )
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            experiment=experiment,
            provider="other-provider",
        )
    assert refused.value.code == "provider-mismatch"
    mocked_runtime[0].assert_not_called()


def test_copilot_refuses_a_different_provider_before_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from native_support.copilot import _case

    _, workspace, evidence = _case(tmp_path, "final-response")
    probe = Mock()
    monkeypatch.setattr(native, "_copilot_runner", probe)
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=tmp_path,
            calibration=PHASE,
            provider="other-provider",
        )
    assert refused.value.code == "unsupported-provider"
    probe.assert_not_called()


@pytest.mark.parametrize(
    ("missing_samples", "missing_workspace", "provider_cap", "input_cap", "expected"),
    [
        (True, False, None, None, "calibration-settings-required"),
        (False, True, None, None, "original-workspace-required"),
        (False, False, 5, None, "provider-call-limit-too-small"),
        (False, False, None, 100, "input-token-limit-unenforceable"),
    ],
)
def test_native_selection_refuses_missing_inputs_and_unenforceable_budgets(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    missing_samples: bool,
    missing_workspace: bool,
    provider_cap: int | None,
    input_cap: int | None,
    expected: str,
) -> None:
    workspace, evidence, original = native_case
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=None if missing_workspace else original,
            calibration=None if missing_samples else PHASE,
            max_provider_calls=provider_cap,
            max_input_tokens=input_cap,
        )
    assert raised.value.code == expected
    if expected.endswith("required"):
        mocked_runtime[0].assert_not_called()
    else:
        assert raised.value.harness_started is True


def test_persisted_sampled_experiment_requires_exact_detected_profile(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path], mocked_runtime: tuple[Mock, Mock]
) -> None:
    workspace, evidence, original = native_case
    persisted = ExperimentDefinition.from_toml(evidence.default_experiment)
    sampled = SampledExperimentDefinition(
        schema_version=1,
        target=persisted.target,
        oracle=persisted.oracle,
        runner=NativeRunnerConfig(type="codex", required_capability_digest="0" * 64),
        calibration=PHASE,
    )
    case = CaseEvidence(
        manifest=evidence.manifest,
        request=None,
        context=evidence.context,
        default_experiment=sampled.to_toml(),
        source_artifacts=evidence.source_artifacts,
        decision=evidence.decision,
    )
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(workspace, case, original_workspace=original)
    assert raised.value.code == "capability-profile-mismatch"
    assert raised.value.harness_started is True
    mocked_runtime[0].assert_called_once()
    mocked_runtime[1].assert_not_called()


def _reduction_experiment(
    evidence: CaseEvidence, profile: CapabilityProfile
) -> SampledExperimentDefinition:
    persisted = ExperimentDefinition.from_toml(evidence.default_experiment)
    return SampledExperimentDefinition(
        target=persisted.target,
        oracle=persisted.oracle,
        runner=NativeRunnerConfig(type="codex", required_capability_digest=profile.digest),
        calibration=PHASE,
        reduction=SampledReductionPlan(
            search=SampledSearchPhase(
                original=SamplingArmTarget(required_valid=4, max_attempts=8),
                candidate=SamplingArmTarget(required_valid=5, max_attempts=9),
            ),
            confirmation=SampledConfirmationPhase(
                original=SamplingArmTarget(required_valid=20, max_attempts=24),
                candidate=SamplingArmTarget(required_valid=21, max_attempts=25),
                one_sided_confidence=0.95,
            ),
            margin=0.2,
            freshness_seconds=600,
        ),
    )


def test_native_selection_preserves_complete_persisted_reduction(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    sampled = _reduction_experiment(evidence, profile)
    case = CaseEvidence(
        manifest=evidence.manifest,
        request=None,
        context=evidence.context,
        default_experiment=sampled.to_toml(),
        source_artifacts=evidence.source_artifacts,
        decision=evidence.decision,
    )
    selection = native.native_selection(workspace, case, original_workspace=original)
    assert selection.experiment == sampled
    assert selection.experiment.digest == sampled.digest
    assert selection.experiment.reduction == sampled.reduction
    assert selection.registry.resolve(selection.experiment.runner, case).issue is None
    mocked_runtime[0].assert_called_once()


def test_explicit_experiment_preserves_reduction_with_calibration_override(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    sampled = _reduction_experiment(evidence, profile)
    phase = SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=5)
    original_toml = (workspace.root / "experiments/default.toml").read_bytes()
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        experiment=sampled,
        calibration=phase,
        max_provider_calls=10,
    )
    expected = sampled.model_copy(update={"calibration": phase})
    assert selection.experiment == expected
    assert selection.experiment.digest == expected.digest
    assert selection.experiment.reduction == sampled.reduction
    assert sampled.calibration == PHASE
    assert selection.registry.resolve(selection.experiment.runner, evidence).issue is None
    assert calibration_budget_bounds(phase, profile, selection.resource_limits).provider_calls == 10
    assert (workspace.root / "experiments/default.toml").read_bytes() == original_toml
    mocked_runtime[0].assert_called_once()


def test_explicit_experiment_still_requires_its_capability_pin(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    sampled = _reduction_experiment(evidence, profile).model_copy(
        update={"runner": NativeRunnerConfig(type="codex", required_capability_digest="0" * 64)}
    )
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(
            workspace, evidence, original_workspace=original, experiment=sampled
        )
    assert raised.value.code == "capability-profile-mismatch"
    mocked_runtime[0].assert_called_once()
    mocked_runtime[1].assert_not_called()


def test_explicit_experiment_cannot_change_captured_harness(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    sampled = _reduction_experiment(evidence, profile).model_copy(
        update={
            "runner": NativeRunnerConfig(type="copilot", required_capability_digest=profile.digest)
        }
    )
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(
            workspace, evidence, original_workspace=original, experiment=sampled
        )
    assert raised.value.code == "runner-evidence-mismatch"
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize(
    "options", [[], ["--max-candidates", "1"], ["--dry-run", "--calibrate-only"]]
)
def test_unsupported_native_modes_refuse_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    options: list[str],
) -> None:
    workspace, _, _ = native_case
    result = CliRunner().invoke(app, ["shrink", str(workspace.root), *options, "--format", "json"])
    assert result.exit_code == ExitCode.UNSUPPORTED, result.output
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1
    assert report["kind"] == "sampled"
    assert report["provider_call_accounting"] == "not-started"
    assert report["harness_started"] is False
    mocked_runtime[0].assert_not_called()


def test_missing_runtime_is_content_safe_and_never_probes(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, evidence, original = native_case
    monkeypatch.setattr(native, "_executable", _EXECUTABLE)
    monkeypatch.setattr(native.shutil, "which", Mock(return_value=None))
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)
    assert raised.value.code == "runtime-unavailable"
    assert str(original) not in str(raised.value)
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize(
    ("owner", "code", "started"),
    [
        ("resolve_codex_configuration", "runtime-unavailable", False),
        ("detect_codex_capability", "codex-probe-failed", None),
        ("CodexRunner", "runner-unavailable", True),
    ],
)
def test_native_startup_failures_preserve_stage_without_private_exception_text(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    code: str,
    started: bool | None,
) -> None:
    workspace, evidence, original = native_case
    failing = Mock(side_effect=OSError("PRIVATE-STARTUP-DETAIL"))
    monkeypatch.setattr(native, owner, failing)

    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)

    assert refused.value.code == code
    assert refused.value.harness_started is started
    assert "PRIVATE-STARTUP-DETAIL" not in str(refused.value)
    failing.assert_called_once()
    if owner != "CodexRunner":
        mocked_runtime[1].assert_not_called()


def test_probe_diagnostic_failure_does_not_replace_the_original_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = native.CopilotCapabilityError(CopilotCapabilityErrorCode.PROBE_FAILED, "probe failed")
    monkeypatch.setattr(native, "prepare_private_directory", Mock(side_effect=OSError("private")))

    assert native._copilot_probe_diagnostic(error, tmp_path) is None
    assert str(error) == "probe failed"


@pytest.mark.parametrize(
    ("owner", "error", "code", "started"),
    [
        (
            "resolve_codex_configuration",
            native.CodexConfigurationError(
                CodexConfigurationErrorCode.MALFORMED_AUTHENTICATION, "PRIVATE-STARTUP-DETAIL"
            ),
            "codex-malformed-authentication",
            False,
        ),
        (
            "detect_codex_capability",
            native.CodexCapabilityError(
                CodexCapabilityErrorCode.UNSAFE_POLICY, "PRIVATE-STARTUP-DETAIL"
            ),
            "codex-unsafe-policy",
            None,
        ),
    ],
)
def test_typed_codex_failures_preserve_category_and_hide_private_details(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    error: Exception,
    code: str,
    started: bool | None,
) -> None:
    workspace, evidence, original = native_case
    monkeypatch.setattr(native, owner, Mock(side_effect=error))
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)
    assert refused.value.code == code
    assert refused.value.harness_started is started
    assert "PRIVATE-STARTUP-DETAIL" not in str(refused.value)
    mocked_runtime[1].assert_not_called()


def test_reasoning_mismatch_refuses_before_native_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    experiment = _reduction_experiment(evidence, profile)
    experiment = experiment.model_copy(
        update={"runner": experiment.runner.model_copy(update={"reasoning_effort": "medium"})}
    )
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            experiment=experiment,
            reasoning_effort="high",
        )
    assert refused.value.code == "reasoning-effort-mismatch"
    mocked_runtime[0].assert_not_called()


def test_missing_native_destination_refuses_after_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
) -> None:
    workspace, evidence, original = native_case
    missing_endpoint = profile.model_copy(update={"endpoint": None})
    mocked_runtime[0].return_value = missing_endpoint
    mocked_runtime[1].return_value.capability_profile = missing_endpoint
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)
    assert refused.value.code == "provider-destination-unavailable"
    assert refused.value.harness_started is True
    mocked_runtime[0].assert_called_once()


def test_symlink_harness_home_is_invalid_before_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setenv("FIXTURE_HARNESS_HOME", str(home))
    with pytest.raises(native.NativeSelectionError) as refused:
        native._harness_home("FIXTURE_HARNESS_HOME", ".fixture")
    assert refused.value.code == "configuration-home-invalid"


@pytest.mark.parametrize(
    ("owner", "error", "code", "started"),
    [
        (
            "resolve_copilot_configuration",
            native.CopilotConfigurationError(
                CopilotConfigurationErrorCode.MALFORMED_AUTHENTICATION, "PRIVATE-STARTUP-DETAIL"
            ),
            "copilot-malformed-authentication",
            False,
        ),
        ("CopilotRuntime", OSError("PRIVATE-STARTUP-DETAIL"), "runtime-unavailable", False),
        (
            "detect_copilot_capability",
            OSError("PRIVATE-STARTUP-DETAIL"),
            "copilot-probe-failed",
            None,
        ),
        ("CopilotRunner", OSError("PRIVATE-STARTUP-DETAIL"), "runner-unavailable", True),
    ],
)
def test_copilot_startup_failures_preserve_stage_and_hide_private_details(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: CapabilityProfile,
    owner: str,
    error: Exception,
    code: str,
    started: bool | None,
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))

    def executable(name: str) -> Path:
        return tmp_path / name

    monkeypatch.setattr(native, "_executable", executable)
    runtime = Mock(return_value=SimpleNamespace())
    configuration = Mock(return_value=SimpleNamespace(authentication="managed-config"))
    detector = Mock(return_value=SimpleNamespace(profile=profile))
    constructor = Mock()
    monkeypatch.setattr(native, "CopilotRuntime", runtime)
    monkeypatch.setattr(native, "resolve_copilot_configuration", configuration)
    monkeypatch.setattr(native, "detect_copilot_capability", detector)
    monkeypatch.setattr(native, "CopilotRunner", constructor)
    failing = Mock(side_effect=error)
    monkeypatch.setattr(native, owner, failing)
    with pytest.raises(native.NativeSelectionError) as refused:
        native._copilot_runner(
            None,
            "final-response",
            state_parent=tmp_path / "state",
            output_root=tmp_path / "output",
            sources=(),
            workspaces=(),
        )
    assert refused.value.code == code
    assert refused.value.harness_started is started
    assert "PRIVATE-STARTUP-DETAIL" not in str(refused.value)
    failing.assert_called_once()
    if owner != "CopilotRunner":
        constructor.assert_not_called()


def test_default_extracted_case_reaches_native_detection(
    tmp_path: Path, mocked_runtime: tuple[Mock, Mock]
) -> None:
    decision = enumerate_decisions(parse_session(FIXTURE))[0]
    result = CliRunner().invoke(
        app,
        [
            "extract",
            str(FIXTURE),
            "--decision",
            decision.decision_id,
            "--target",
            decision.targets[0].target_id,
            "--format",
            "json",
        ],
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    case = CaseWorkspace(Path(json.loads(result.stdout)["case_path"]))
    evidence = case.load()
    original = tmp_path / "original"
    original.mkdir()
    native.native_selection(case, evidence, original_workspace=original, calibration=PHASE)
    mocked_runtime[0].assert_called_once()
    assert case.load().digest == evidence.digest


@pytest.mark.parametrize(
    "relative",
    [
        "..",
        ".",
        "cases",
        "cases-other/example",
        "native-attempts",
        "native-attempts/job",
        "native-output",
        "native-output/job",
    ],
)
def test_reserved_storage_refuses_case_before_initialization(
    tmp_path: Path, mocked_runtime: tuple[Mock, Mock], relative: str
) -> None:
    root = native.user_data_path("ithrl")
    with pytest.raises(native.NativeSelectionError) as refused:
        native._storage_paths(CaseWorkspace(root / relative), tmp_path / "original")
    assert refused.value.code == "storage-overlap"
    assert not root.exists()


@pytest.mark.parametrize("directory", ["native-attempts", "native-output"])
def test_runner_directory_cannot_alias_default_case(
    tmp_path: Path, mocked_runtime: tuple[Mock, Mock], directory: str
) -> None:
    root = native.user_data_path("ithrl")
    case = root / "cases/example"
    case.mkdir(parents=True)
    (root / directory).symlink_to(case, target_is_directory=True)
    with pytest.raises(native.NativeSelectionError) as refused:
        native._storage_paths(CaseWorkspace(case), tmp_path / "original")
    assert refused.value.code == "storage-unavailable"


@pytest.mark.parametrize("relative", ["private", ".", ".."])
def test_native_storage_overlap_refuses_before_probe(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    relative: str,
) -> None:
    workspace, evidence, parent = native_case
    original = parent / "project"
    original.mkdir()
    monkeypatch.setattr(native, "user_data_path", Mock(return_value=original / relative))
    with pytest.raises(native.NativeSelectionError) as raised:
        native.native_selection(workspace, evidence, original_workspace=original, calibration=PHASE)
    assert raised.value.code == "storage-overlap"
    mocked_runtime[0].assert_not_called()


def test_native_dry_run_resolves_bounds_without_dispatch_or_case_results(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path], mocked_runtime: tuple[Mock, Mock]
) -> None:
    workspace, _, original = native_case
    result = CliRunner().invoke(
        app,
        [
            "shrink",
            str(workspace.root),
            "--dry-run",
            "--original-workspace",
            str(original),
            "--required-valid",
            "2",
            "--minimum-matches",
            "1",
            "--max-attempts",
            "3",
            "--attempt-timeout",
            "12",
            "--format",
            "json",
        ],
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1
    assert report["kind"] == "sampled"
    assert report["status"] == "ready"
    assert report["max_provider_calls"] == 6
    assert report["max_provider_calls_per_attempt"] == 2
    assert "--max-provider-calls-per-attempt 2" in report["next_command"]
    assert report["max_runner_seconds"] == 45
    assert report["provider_calls"] == report["attempts_used"] == report["actions_executed"] == 0
    assert report["provider_call_accounting"] == "not-started"
    assert not (workspace.root / "results").exists()
    mocked_runtime[0].assert_called_once()


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ([], "calibration-settings-required"),
        (["--required-valid", "2"], "calibration-settings-required"),
        (
            ["--required-valid", "2", "--minimum-matches", "3", "--max-attempts", "3"],
            "calibration-settings-invalid",
        ),
    ],
)
def test_cli_does_not_invent_samples_or_probe_invalid_counts(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    counts: list[str],
    expected: str,
) -> None:
    workspace, _, original = native_case
    result = CliRunner().invoke(
        app,
        [
            "shrink",
            str(workspace.root),
            "--dry-run",
            "--original-workspace",
            str(original),
            *counts,
            "--format",
            "json",
        ],
    )
    report = json.loads(result.stdout)
    assert report["error_code"] == expected
    assert report["harness_started"] is False
    assert report["provider_call_accounting"] == "not-started"
    mocked_runtime[0].assert_not_called()


@pytest.mark.parametrize("target", ["final-response", "shell-action"])
def test_copilot_selector_passes_exact_target_and_detected_profile(
    tmp_path: Path,
    profile: CapabilityProfile,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    copilot_profile = profile.model_copy(update={"runner_type": "copilot", "harness": "copilot"})
    detected = SimpleNamespace(profile=copilot_profile)
    detector = Mock(return_value=detected)
    constructor = Mock(return_value=SimpleNamespace(capability_profile=copilot_profile))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))

    def executable(name: str) -> Path:
        return tmp_path / name

    monkeypatch.setattr(native, "_executable", executable)
    monkeypatch.setattr(native, "CopilotRuntime", Mock(return_value=SimpleNamespace()))
    monkeypatch.setattr(
        native,
        "resolve_copilot_configuration",
        Mock(return_value=SimpleNamespace(authentication="managed-config")),
    )
    monkeypatch.setattr(native, "detect_copilot_capability", detector)
    monkeypatch.setattr(native, "CopilotRunner", constructor)

    runner = native._copilot_runner(
        copilot_profile.digest,
        target,
        state_parent=tmp_path / "state",
        output_root=tmp_path / "output",
        sources=(),
        workspaces=(),
    )
    assert runner.capability_profile.digest == copilot_profile.digest
    assert detector.call_args.kwargs == {"target": target}
    assert constructor.call_args.kwargs["detected_capability"] is detected

    with pytest.raises(native.NativeSelectionError) as raised:
        native._copilot_runner(
            "0" * 64,
            target,
            state_parent=tmp_path / "state",
            output_root=tmp_path / "output",
            sources=(),
            workspaces=(),
        )
    assert raised.value.code == "capability-profile-mismatch"
    assert raised.value.harness_started is True
    constructor.assert_called_once()


@pytest.mark.parametrize("limit", [1, 7, 16])
def test_selected_per_attempt_limit_is_detected_and_used_before_total_budget_admission(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    profile: CapabilityProfile,
    limit: int,
) -> None:
    workspace, evidence, original = native_case
    detector, constructor = mocked_runtime
    selected = profile.model_copy(update={"provider_calls_per_attempt": limit})
    detector.return_value = selected
    constructor.return_value = SimpleNamespace(capability_profile=selected)
    selection = native.native_selection(
        workspace,
        evidence,
        original_workspace=original,
        calibration=PHASE,
        max_provider_calls_per_attempt=limit,
        max_provider_calls=3 * limit,
    )
    assert detector.call_args.kwargs["max_provider_calls_per_attempt"] == limit
    assert selection.resource_limits.max_provider_calls == limit
    assert isinstance(selection.experiment.runner, NativeRunnerConfig)
    assert selection.experiment.runner.required_capability_digest == selected.digest
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            original_workspace=original,
            calibration=PHASE,
            max_provider_calls_per_attempt=limit,
            max_provider_calls=3 * limit - 1,
        )
    assert refused.value.code == "provider-call-limit-too-small"


@pytest.mark.parametrize("limit", [0, 17])
@pytest.mark.parametrize("command", ["shrink", "fuzz"])
def test_cli_per_attempt_limit_bounds_refuse_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path],
    mocked_runtime: tuple[Mock, Mock],
    limit: int,
    command: str,
) -> None:
    workspace, _, _ = native_case
    result = CliRunner().invoke(
        app, [command, str(workspace.root), "--max-provider-calls-per-attempt", str(limit)]
    )
    assert result.exit_code == ExitCode.USAGE
    mocked_runtime[0].assert_not_called()


def test_copilot_explicit_limit_above_one_refuses_before_detection(
    native_case: tuple[CaseWorkspace, CaseEvidence, Path], mocked_runtime: tuple[Mock, Mock]
) -> None:
    workspace, evidence, original = native_case
    persisted = ExperimentDefinition.from_toml(evidence.default_experiment)
    copilot = SampledExperimentDefinition(
        schema_version=1,
        target=persisted.target,
        oracle=persisted.oracle,
        runner=NativeRunnerConfig(type="copilot", required_capability_digest="0" * 64),
        calibration=PHASE,
    )
    with pytest.raises(native.NativeSelectionError) as refused:
        native.native_selection(
            workspace,
            evidence,
            experiment=copilot,
            original_workspace=original,
            calibration=PHASE,
            max_provider_calls_per_attempt=2,
        )
    assert refused.value.code == "unsupported-provider-call-limit"
    mocked_runtime[0].assert_not_called()
