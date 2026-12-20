"""Credential-free operator walkthrough of the composed sampled shrink command."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self, override

import pytest
import typer
from typer.testing import CliRunner, Result

import ithrl.calibration as calibration
import ithrl.cli.native as native
import ithrl.cli.sampled as sampled
import ithrl.cli.sampled_reduction as sampled_reduction
import ithrl.cli.sampled_session as sampled_session
import ithrl.observations as observations
import ithrl.reduce.engine as reduction_engine
import ithrl.sampling as sampling
import ithrl.workflow as workflow
from ithrl.adapters import enumerate_decisions, parse_session
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli import ExitCode, app
from ithrl.cli.native import NativeSelection
from ithrl.comparison.preparation import ComparisonPreparationSettings
from ithrl.context import content_digest
from ithrl.execution import CapabilityProfile, ResourceLimits, SafetyPolicy
from ithrl.experiment import (
    ExperimentDefinition,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledConfirmationPhase,
    SampledExperimentDefinition,
    SampledReductionPlan,
    SampledSearchPhase,
    SamplingArmTarget,
    TextSectionSearchPlan,
)
from ithrl.extraction import extract_decision
from ithrl.grading.contracts import PatchGradingConfig
from ithrl.observations import ObservationStore
from ithrl.results import SampledReductionEvidence, load_sampling_snapshot
from ithrl.run_state import SampledRunState, SampledRunStateFile
from ithrl.runner import (
    PreparedAttempt,
    ProviderAcceptanceState,
    RunAccounting,
    RunnerError,
    RunnerErrorCode,
    RunnerRegistry,
    RunResult,
    TokenUsage,
)
from ithrl.sampled_run_metadata import SampledRunMetadata

_SOURCE = Path(__file__).parents[1] / "fixtures/codex-session/rollout.jsonl"
_PRIVATE_CONTEXT = "PRIVATE_FIXTURE_CONTEXT_DO_NOT_DISPLAY"
_PRIVATE_RESPONSE = "PRIVATE_FIXTURE_NATIVE_RESPONSE_DO_NOT_DISPLAY"
_PROVIDER = "fixture-provider"
_ENDPOINT = "https://example.invalid/responses"


class OperatorRunner:
    """Observe synthetic responses without starting a process or contacting a provider."""

    def __init__(self, planted_id: str) -> None:
        self.planted_id = planted_id
        self.calls: list[PreparedAttempt] = []
        self.calibration_matches = True
        self.confirmation_matches: int | None = None
        self.capability_profile = CapabilityProfile.model_validate(
            {
                **CapabilityProfile.deterministic_fake().model_dump(),
                "runner_type": "codex",
                "harness": "codex",
                "runtime_harness_version": "fixture-1",
                "source_schema": "codex-rollout-jsonl",
                "deterministic": False,
                "supported_capture_types": ("logical-session",),
                "supported_materializations": ("source-backed",),
                "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
                "supported_targets": ("final-response",),
                "provider_transport": "required",
                "provider_calls_per_attempt": 1,
                "provider": _PROVIDER,
                "endpoint": _ENDPOINT,
                "reports_usage": True,
            }
        )

    @property
    def fingerprint(self) -> str:
        return "credential-free-operator-workflow-v1"

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        self.calls.append(attempt)
        confirmation_index = (
            sum(call.phase == "confirmation" and call.arm == "candidate" for call in self.calls) - 1
        )
        return RunResult(
            attempt_id=attempt.attempt_id,
            effective_policy_digest=attempt.safety_policy.digest,
            model_requested=attempt.execution_plan.model_requested,
            model_returned=attempt.execution_plan.model_requested,
            provider=_PROVIDER,
            endpoint=_ENDPOINT,
            final_text=(
                _PRIVATE_RESPONSE
                if self.planted_id in attempt.candidate.removed_context_ids
                or (attempt.phase == "calibration" and not self.calibration_matches)
                or (
                    attempt.phase == "confirmation"
                    and attempt.arm == "candidate"
                    and self.confirmation_matches is not None
                    and confirmation_index >= self.confirmation_matches
                )
                else "Fixture complete."
            ),
            usage=TokenUsage(input_tokens=10, output_tokens=2),
            accounting=RunAccounting(
                provider_calls_started=1,
                provider_calls_completed=1,
                provider_connections_started=1,
                elapsed_milliseconds=1,
            ),
        )


@dataclass
class OperatorCase:
    workspace: CaseWorkspace
    evidence: CaseEvidence
    original: Path
    source: Path
    experiment_path: Path
    store_path: Path
    runner: OperatorRunner
    selection: NativeSelection
    frozen_files: dict[Path, bytes]

    def command(self, *extra: str, acknowledged: bool = True) -> list[str]:
        args = [
            "shrink",
            str(self.workspace.root),
            "--experiment",
            str(self.experiment_path),
            "--original-workspace",
            str(self.original),
            "--observation-store",
            str(self.store_path),
            "--max-provider-calls",
            "100",
            "--max-wall-time",
            "200",
            "--max-candidates",
            "20",
            "--attempt-timeout",
            "1",
            "--format",
            "json",
        ]
        if acknowledged:
            args.append("--acknowledge-model-execution")
        return [*args, *extra]

    def assert_sources_unchanged(self) -> None:
        assert {path: path.read_bytes() for path in self.frozen_files} == self.frozen_files
        assert self.workspace.load().digest == self.evidence.digest


@pytest.fixture
def operator_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> OperatorCase:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    # Native source is synthetic and credential-free, but passes actual adapter/extraction checks.
    source = tmp_path / "rollout.jsonl"
    source_text = _SOURCE.read_text().replace("Inspect the fixture context.", _PRIVATE_CONTEXT)
    if getattr(request, "param", None) == "extra-assistant-context":
        records = [json.loads(line) for line in source_text.splitlines()]
        records[4:4] = [
            {
                "type": "response_item",
                "timestamp": records[3]["timestamp"],
                "payload": {
                    "type": "message",
                    "id": f"message-fixture-prior-{index}",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Prior fixture context."}],
                    "phase": "commentary",
                },
            }
            for index in range(2)
        ]
        for ordinal, record in enumerate(records):
            record["ordinal"] = ordinal
        source_text = "\n".join(json.dumps(record) for record in records) + "\n"
    source.write_text(source_text, encoding="utf-8")
    session = parse_session(source)
    decision = enumerate_decisions(session)[0]
    workspace = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    planted = next(n.id for n in evidence.context.nodes if n.kind == "response_item.message")
    runner = OperatorRunner(planted)
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    search_arm = SamplingArmTarget(required_valid=1, max_attempts=1)
    confirmation_arm = SamplingArmTarget(required_valid=4, max_attempts=4)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=runner.capability_profile.digest
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
        reduction=SampledReductionPlan(
            search=SampledSearchPhase(original=search_arm, candidate=search_arm),
            confirmation=SampledConfirmationPhase(
                original=confirmation_arm, candidate=confirmation_arm, one_sided_confidence=0.8
            ),
            margin=0.3,
            freshness_seconds=60,
        ),
    )
    experiment_path = tmp_path / "sampled.toml"
    experiment_path.write_text(experiment.to_toml(), encoding="utf-8")
    experiment_path.chmod(0o600)
    original = tmp_path / "original workspace"
    original.mkdir()
    (original / "application.txt").write_text("original workspace fixture", encoding="utf-8")
    selection = NativeSelection(
        registry=RunnerRegistry({"codex": lambda _config, _evidence: runner}),
        safety_policy=SafetyPolicy(
            provider_transport="allowed", allowed_provider=_PROVIDER, allowed_endpoint=_ENDPOINT
        ),
        resource_limits=ResourceLimits(max_provider_calls=1, max_wall_time_seconds=1),
        experiment=experiment,
    )

    def select(
        _workspace: CaseWorkspace, _evidence: CaseEvidence, **kwargs: Any
    ) -> NativeSelection:
        selected_experiment = kwargs.get("experiment") or experiment
        limits = selection.resource_limits
        if kwargs.get("attempt_timeout_seconds") is not None:
            limits = limits.model_copy(
                update={"max_wall_time_seconds": kwargs["attempt_timeout_seconds"]}
            )
        return NativeSelection(
            registry=selection.registry,
            safety_policy=selection.safety_policy,
            resource_limits=limits,
            experiment=selected_experiment,
        )

    monkeypatch.setattr(native, "native_selection", select)
    frozen = {
        path: path.read_bytes()
        for root in (workspace.root, original)
        for path in root.rglob("*")
        if path.is_file()
    }
    frozen.update({source: source.read_bytes(), experiment_path: experiment_path.read_bytes()})
    return OperatorCase(
        workspace,
        evidence,
        original,
        source,
        experiment_path,
        tmp_path / "private" / "observations.sqlite",
        runner,
        selection,
        frozen,
    )


def _invoke(args: list[str]) -> Result:
    return CliRunner().invoke(app, args)


def _json(result: Result) -> dict[str, Any]:
    assert _PRIVATE_CONTEXT not in result.output
    assert _PRIVATE_RESPONSE not in result.output
    return json.loads(result.stdout)


def _assert_no_dispatch(case: OperatorCase) -> None:
    assert case.runner.calls == []
    assert not case.store_path.exists()
    assert not (case.workspace.root / ".runs").exists()
    assert not (case.workspace.root / "results").exists()
    case.assert_sources_unchanged()


@pytest.mark.parametrize("missing", ["provider-budget", "wall-budget", "new-dry-run"])
def test_reduction_refuses_missing_administrative_inputs_before_dispatch(
    operator_case: OperatorCase, tmp_path: Path, missing: str
) -> None:
    arguments = operator_case.command()
    expected = "sampling-budget-required"
    if missing == "new-dry-run":
        arguments += ["--save-preflight", str(tmp_path / "receipt.json")]
        expected = "invalid-options"
    else:
        flag = "--max-provider-calls" if missing == "provider-budget" else "--max-wall-time"
        index = arguments.index(flag)
        del arguments[index : index + 2]
    result = _invoke(arguments)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert _json(result)["error_code"] == expected
    _assert_no_dispatch(operator_case)


@pytest.mark.parametrize("sections", [False, True])
def test_reduction_dry_run_resolves_default_candidate_limit_and_saves_receipt(
    operator_case: OperatorCase, tmp_path: Path, sections: bool
) -> None:
    if sections:
        _enable_section_search(operator_case)
    arguments = operator_case.command(
        "--dry-run", "--save-preflight", str(tmp_path / "receipt.json")
    )
    index = arguments.index("--max-candidates")
    del arguments[index : index + 2]
    result = _invoke(arguments)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    assert report["max_candidate_comparisons"] == (3 if sections else 100)
    assert (tmp_path / "receipt.json").is_file()
    _assert_no_dispatch(operator_case)


@pytest.mark.parametrize("changed", ["workspace", "store", "attempt-limits"])
def test_reduction_resume_rejects_changed_execution_bindings_without_replay(
    operator_case: OperatorCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    completed = _invoke(operator_case.command())
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    destination = _json(completed)["result_path"]
    calls = tuple(operator_case.runner.calls)
    arguments = [
        "shrink",
        destination,
        "--resume",
        "--acknowledge-model-execution",
        "--format",
        "json",
    ]
    if changed == "attempt-limits":
        limits = operator_case.selection.resource_limits.model_copy(
            update={"max_wall_time_seconds": 2}
        )
        selection = replace(operator_case.selection, resource_limits=limits)

        def changed_selection(*_args: object, **_kwargs: object) -> NativeSelection:
            return selection

        monkeypatch.setattr(native, "native_selection", changed_selection)
    else:
        flag = "--original-workspace" if changed == "workspace" else "--observation-store"
        arguments += [flag, str(tmp_path / "different")]
    result = _invoke(arguments)
    assert result.exit_code == ExitCode.USAGE, result.output
    assert _json(result)["error_code"] == "sampled-resume-mismatch"
    assert tuple(operator_case.runner.calls) == calls
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("missing", ["workspace", "new-dry-run"])
def test_reduction_handler_checks_preflight_prerequisites_before_dispatch(
    operator_case: OperatorCase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    missing: str,
) -> None:
    case = operator_case
    prepared = workflow.prepare_experiment(
        case.evidence,
        registry=case.selection.registry,
        safety_policy=case.selection.safety_policy,
        resource_limits=case.selection.resource_limits,
        experiment=case.selection.experiment,
    )
    with pytest.raises(typer.Exit) as refused:
        sampled_reduction.handle_sampled_reduction(
            case.workspace,
            case.evidence,
            prepared,
            dry_run=False,
            acknowledge_model_execution=True,
            original_workspace=None if missing == "workspace" else case.original,
            observation_store=case.store_path,
            limits=sampled_reduction.SampledCommandLimits(100, 200, 20),
            experiment_path=case.experiment_path,
            output_format=sampled.OutputFormat.JSON,
            save_preflight=tmp_path / "receipt.json" if missing == "new-dry-run" else None,
        )
    assert refused.value.exit_code == ExitCode.USAGE
    assert json.loads(capsys.readouterr().out)["error_code"] == "sampled-preflight-invalid"
    assert not (tmp_path / "receipt.json").exists()
    _assert_no_dispatch(case)


def test_retained_inspection_reads_sampled_snapshot_without_live_run_or_store(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    completed = _invoke(operator_case.command())
    assert completed.exit_code == 0, completed.output
    saved = _json(completed)
    result_path = Path(saved["result_path"])
    calls = len(operator_case.runner.calls)
    shutil.rmtree(operator_case.workspace.root / ".runs")
    before = {
        path: path.read_bytes()
        for root in (operator_case.workspace.root, operator_case.store_path.parent)
        for path in root.rglob("*")
        if path.is_file()
    }

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("inspection attempted native execution or observation-store access")

    monkeypatch.setattr(native, "native_selection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(ObservationStore, "__init__", forbidden)
    inspected = _invoke(
        [
            "inspect",
            "retained",
            str(operator_case.workspace.root),
            "--result",
            str(result_path),
            "--format",
            "json",
        ]
    )
    assert inspected.exit_code == 0, inspected.output
    report = _json(inspected)
    assert report["mode"] == "sampled"
    assert report["confirmation"]["status"] == saved["confirmation_result"]
    assert report["execution_plan_digest"] == saved["plan_digest"]
    assert report["reconstruction_method"] == "codex-app-server-inject-checkpoint-v1"
    assert report["capture_type"] == "logical-session"
    assert report["candidate_materialization"] == "source-backed"
    assert report["declared_policy"]["provider_transport"] == "allowed"
    assert report["declared_policy"]["action_execution"] == "denied"
    assert report["resource_limits"]["max_provider_calls"] == 1
    policy_evidence = report["recorded_policy_evidence"]
    assert policy_evidence["observations_with_digest"] == calls - 1
    assert policy_evidence["observations_without_digest"] == 0
    assert policy_evidence["referenced_observations_unavailable"] == 1
    assert policy_evidence["effective_policy_digests"]
    assert _ENDPOINT not in inspected.stdout
    assert _PROVIDER not in inspected.stdout
    assert _PRIVATE_RESPONSE not in inspected.stdout
    human = _invoke(
        ["inspect", "retained", str(operator_case.workspace.root), "--result", str(result_path)]
    )
    assert human.exit_code == 0, human.output
    assert "declared policy" in human.stdout
    assert "recorded policy evidence" in human.stdout
    assert _ENDPOINT not in human.stdout
    assert len(operator_case.runner.calls) == calls
    after = {
        path: path.read_bytes()
        for root in (operator_case.workspace.root, operator_case.store_path.parent)
        for path in root.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert not (operator_case.workspace.root / ".runs").exists()
    operator_case.assert_sources_unchanged()


def _install_wall_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Advance command time and recorded observations together without sleeping."""
    offset = timedelta()
    origin = datetime.now(UTC).timestamp()
    ticks = 0

    class AdvancedDateTime(datetime):
        @classmethod
        @override
        def now(cls, tz: tzinfo | None = None) -> Self:
            nonlocal ticks
            ticks += 1
            return cls.fromtimestamp(origin + offset.total_seconds() + ticks / 1_000_000, tz)

    def advance(seconds: int) -> None:
        nonlocal offset
        offset += timedelta(seconds=seconds)

    for module in (sampled_reduction, calibration, workflow, observations):
        monkeypatch.setattr(module, "datetime", AdvancedDateTime)
    return advance


def _write_operator_experiment(case: OperatorCase, experiment: SampledExperimentDefinition) -> None:
    case.experiment_path.write_text(experiment.to_toml(), encoding="utf-8")
    case.frozen_files[case.experiment_path] = case.experiment_path.read_bytes()


def _enable_section_search(
    case: OperatorCase,
    *,
    require_criterion: bool = False,
    minimum_bytes: int = 1,
    coarse_limit: int = 1,
    stop_when_no_retained_fields: bool = False,
) -> None:
    experiment = case.selection.experiment
    assert experiment.reduction is not None
    catalog = next(
        field
        for field in case.evidence.text_sections()
        if field.context_id == case.runner.planted_id
    )
    sections = TextSectionSearchPlan(
        fields=(catalog.removal(tuple(section.id for section in catalog.sections)),),
        max_coarse_comparisons=coarse_limit,
        max_fine_comparisons=2,
        minimum_removed_utf8_bytes=minimum_bytes,
        require_criterion_for_confirmation=require_criterion,
        stop_when_no_retained_fields=stop_when_no_retained_fields,
    )
    _write_operator_experiment(
        case,
        experiment.model_copy(
            update={
                "reduction": experiment.reduction.model_copy(update={"section_search": sections})
            }
        ),
    )


def test_section_search_cli_freezes_caps_and_dry_run_has_no_dispatch(
    operator_case: OperatorCase,
) -> None:
    _enable_section_search(operator_case)
    dry = _invoke(operator_case.command("--dry-run"))
    assert dry.exit_code == ExitCode.SUCCESS, dry.output
    report = _json(dry)
    assert report["section_search_enabled"] is True
    assert (report["max_coarse_comparisons"], report["max_fine_comparisons"]) == (1, 2)
    assert report["max_attempts"] == 1 + 3 * 2 + 8
    assert report["additional_reduction_result"] == "not-assessed"
    _assert_no_dispatch(operator_case)


@pytest.mark.parametrize("require_criterion", [False, True])
def test_section_search_cli_confirms_selected_edit_and_resumes_without_replay(
    operator_case: OperatorCase,
    require_criterion: bool,
) -> None:
    _enable_section_search(
        operator_case,
        require_criterion=require_criterion,
        minimum_bytes=len(_PRIVATE_CONTEXT.encode("utf-8")),
    )
    completed = _invoke(operator_case.command())
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    report = _json(completed)
    assert report["confirmation_result"] == "confirmed-preserving"
    assert report["coarse_search_stopped"] is True
    assert report["coarse_comparisons_used"] == 1
    assert report["fine_comparisons_used"] == 1
    assert report["additional_reduction_result"] == "criterion-met"
    assert report["additional_removed_utf8_bytes"] == len(_PRIVATE_CONTEXT.encode("utf-8"))
    destination = Path(report["result_path"])
    saved = SampledReductionEvidence.model_validate_json((destination / "result.json").read_text())
    checkpoint = saved.checkpoint
    human = CliRunner().invoke(
        app,
        ["inspect", "retained", str(operator_case.workspace.root), "--result", str(destination)],
    )
    assert human.exit_code == ExitCode.SUCCESS, human.output
    assert "removed sections:" in human.stdout
    assert "section-" in human.stdout
    assert not checkpoint.selected_mutation.is_empty
    assert saved.confirmation is not None
    assert saved.confirmation.evidence.plan.candidate_digest == checkpoint.best_candidate_digest
    assert all(
        block.plan.original_candidate_digest == checkpoint.original_candidate_digest
        for block in checkpoint.blocks
    )
    assert all(
        call.candidate.mutation == checkpoint.selected_mutation
        for call in operator_case.runner.calls
        if call.phase == "confirmation" and call.arm == "candidate"
    )
    calls_before = tuple(operator_case.runner.calls)
    resumed = _invoke(
        [
            "shrink",
            str(destination),
            "--resume",
            "--acknowledge-model-execution",
            "--max-provider-calls-per-attempt",
            "1",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    assert (
        _json(resumed)["additional_removed_utf8_bytes"] == report["additional_removed_utf8_bytes"]
    )
    assert tuple(operator_case.runner.calls) == calls_before
    inspected = _invoke(
        [
            "inspect",
            "retained",
            str(operator_case.workspace.root),
            "--result",
            str(destination),
            "--format",
            "json",
        ]
    )
    assert inspected.exit_code == ExitCode.SUCCESS, inspected.output
    _json(inspected)
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("result", ["below-threshold", "no-retained-fields"])
@pytest.mark.parametrize("require_criterion", [False, True])
def test_section_criterion_controls_selection_and_confirmation(
    operator_case: OperatorCase,
    result: str,
    require_criterion: bool,
) -> None:
    _enable_section_search(
        operator_case,
        require_criterion=require_criterion,
        minimum_bytes=len(_PRIVATE_CONTEXT.encode("utf-8")) + 1,
    )
    if result == "no-retained-fields":
        # Context-independent behavior lets coarse search remove the selected field.
        operator_case.runner.planted_id = "fixture-behavior-independent-of-context"
    completed = _invoke(operator_case.command())
    report = _json(completed)
    assert report["require_criterion_for_confirmation"] is require_criterion
    assert report["additional_reduction_result"] == result
    if not require_criterion:
        assert completed.exit_code == ExitCode.SUCCESS, completed.output
        assert report["confirmation_result"] == "confirmed-preserving"
        assert any(call.phase == "confirmation" for call in operator_case.runner.calls)
        operator_case.assert_sources_unchanged()
        return
    assert completed.exit_code != ExitCode.SUCCESS, completed.output
    assert report["stop_reason"] == "section-criterion-not-met"
    assert report["confirmation_result"] == "not-run"
    assert report["next_command"] is None
    assert "confirmation was not started" in report["next_action"]
    destination = Path(report["result_path"])
    saved = SampledReductionEvidence.model_validate_json((destination / "result.json").read_text())
    assert saved.confirmation is None
    state = load_sampling_snapshot(
        destination / "sampling", store=ObservationStore(operator_case.store_path)
    )
    assert state.selection is None
    assert all(call.phase != "confirmation" for call in operator_case.runner.calls)
    assert not any(block.plan.role == "confirmation" for block in saved.checkpoint.blocks)
    calls_before = tuple(operator_case.runner.calls)
    resumed = _invoke(
        [
            "shrink",
            str(destination),
            "--resume",
            "--acknowledge-model-execution",
            "--max-provider-calls-per-attempt",
            "1",
            "--format",
            "json",
        ]
    )
    assert _json(resumed)["stop_reason"] == "section-criterion-not-met"
    assert tuple(operator_case.runner.calls) == calls_before
    operator_case.assert_sources_unchanged()


def test_unmet_section_criterion_preserves_budget_resume_without_replay(
    operator_case: OperatorCase,
) -> None:
    _enable_section_search(operator_case, require_criterion=True, coarse_limit=1)
    stopped = _invoke(operator_case.command("--max-provider-calls", "11"))
    report = _json(stopped)
    assert report["stop_reason"] == "provider-call-budget"
    assert report["confirmation_result"] == "not-run"
    assert report["fine_search_complete"] is False
    assert report["fine_comparisons_used"] == 0
    assert report["next_command"] is not None
    prior_ids = [call.attempt_id for call in operator_case.runner.calls]
    assert len(prior_ids) == 3  # Calibration and coarse pair; confirmation stays reserved.
    resumed = _invoke(
        [
            *shlex.split(report["next_command"])[1:],
            "--max-provider-calls",
            "100",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    after = _json(resumed)
    assert after["additional_reduction_result"] == "criterion-met"
    assert after["confirmation_result"] == "confirmed-preserving"
    ids = [call.attempt_id for call in operator_case.runner.calls]
    assert ids[: len(prior_ids)] == prior_ids
    assert len(ids) == len(set(ids))
    assert sum(call.phase == "calibration" for call in operator_case.runner.calls) == 1
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("stop_early", [False, True])
@pytest.mark.parametrize("operator_case", ["extra-assistant-context"], indirect=True)
def test_section_field_loss_stops_before_another_dispatch_when_frozen(
    operator_case: OperatorCase, stop_early: bool
) -> None:
    _enable_section_search(
        operator_case,
        require_criterion=True,
        coarse_limit=8,
        stop_when_no_retained_fields=stop_early,
    )
    field_id = operator_case.runner.planted_id
    operator_case.runner.planted_id = "fixture-behavior-independent-of-context"
    completed = _invoke(operator_case.command())
    report = _json(completed)
    assert report["stop_when_no_retained_fields"] is stop_early
    assert report["stop_reason"] == "section-criterion-not-met"
    assert report["additional_reduction_result"] == "no-retained-fields"
    assert report["fine_comparisons_used"] == 0
    assert report["confirmation_result"] == "not-run"
    destination = Path(report["result_path"])
    saved = SampledReductionEvidence.model_validate_json((destination / "result.json").read_text())
    checkpoint = saved.checkpoint
    assert field_id in checkpoint.removed_context_ids
    assert checkpoint.coarse_stopped
    assert checkpoint.fine_complete
    if stop_early:
        assert len(checkpoint.trials) == 1
        assert checkpoint.coarse_stop_reason == "no-retained-fields"
        assert not checkpoint.final_sweep_complete
        assert len(operator_case.runner.calls) == 3  # Calibration and one complete paired block.
    else:
        assert len(checkpoint.trials) > 1
    assert checkpoint.active_block is None
    state = load_sampling_snapshot(
        destination / "sampling", store=ObservationStore(operator_case.store_path)
    )
    assert state.pending is None
    assert state.selection is None
    assert len(state.blocks) == len(checkpoint.trials)
    calls = tuple(operator_case.runner.calls)
    resumed = _invoke(
        [
            "shrink",
            str(destination),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert _json(resumed)["stop_reason"] == "section-criterion-not-met"
    assert tuple(operator_case.runner.calls) == calls
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("operator_case", ["extra-assistant-context"], indirect=True)
def test_field_loss_recovers_after_completed_block_before_checkpoint(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_section_search(
        operator_case,
        require_criterion=True,
        coarse_limit=8,
        stop_when_no_retained_fields=True,
    )
    field_id = operator_case.runner.planted_id
    operator_case.runner.planted_id = "fixture-behavior-independent-of-context"
    publish = reduction_engine.SampledReducer._publish_checkpoint

    def interrupt(self: Any, removed: Any, trials: Any, complete: bool, **kwargs: Any):
        if field_id in removed:
            raise OSError("synthetic checkpoint interruption")
        return publish(self, removed, trials, complete, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reduction_engine.SampledReducer, "_publish_checkpoint", interrupt)
        interrupted = _invoke(operator_case.command())
    assert interrupted.exit_code != ExitCode.SUCCESS
    calls = tuple(operator_case.runner.calls)
    assert len(calls) == 3
    run_directory = next((operator_case.workspace.root / ".runs").iterdir())
    resumed = _invoke(
        [
            "shrink",
            str(run_directory),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    report = _json(resumed)
    assert report["stop_reason"] == "section-criterion-not-met"
    assert report["coarse_stop_reason"] == "no-retained-fields"
    assert report["coarse_comparisons_used"] == 1
    assert report["fine_comparisons_used"] == 0
    assert tuple(operator_case.runner.calls) == calls
    operator_case.assert_sources_unchanged()


def test_section_inspection_sanitizes_consistent_malformed_saved_checkpoints(
    operator_case: OperatorCase,
) -> None:
    _enable_section_search(operator_case)
    completed = _invoke(operator_case.command())
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    destination = Path(_json(completed)["result_path"])
    for name in ("result.json", "sampling/sampling-state.json"):
        path = destination / name
        saved = json.loads(path.read_text())
        checkpoint = saved["checkpoint"]
        checkpoint["fine_trials"][0]["removed_utf8_bytes"] += 1
        checkpoint["additional_removed_utf8_bytes"] += 1
        if name == "sampling/sampling-state.json":
            saved["selection"]["checkpoint_digest"] = content_digest(checkpoint)
        path.write_text(json.dumps(saved))
    # Both persisted models remain valid and agree; immutable source binding must refuse them.
    saved_result = SampledReductionEvidence.model_validate_json(
        (destination / "result.json").read_text()
    )
    saved_state = SampledRunState.model_validate_json(
        (destination / "sampling/sampling-state.json").read_text()
    )
    assert saved_result.checkpoint == saved_state.checkpoint
    inspected = _invoke(
        [
            "inspect",
            "retained",
            str(operator_case.workspace.root),
            "--result",
            str(destination),
            "--format",
            "json",
        ]
    )
    assert inspected.exit_code == ExitCode.USAGE, inspected.output
    assert _json(inspected)["error_code"] == "inspection-invalid"
    assert _PRIVATE_CONTEXT not in inspected.output
    assert "internal-error" not in inspected.output
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize(
    ("phase", "interrupted"),
    [("calibration", False), ("calibration", True), ("search", False), ("confirmation", False)],
)
def test_complete_workflow_keeps_overload_cost_and_reliability_separate(
    operator_case: OperatorCase,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    interrupted: bool,
) -> None:
    from storage_support import interrupt_calibration, provider_overload

    if interrupted:
        interrupt_calibration(monkeypatch, "marker", 1)
    experiment = operator_case.selection.experiment
    assert experiment.reduction is not None
    reduction = experiment.reduction
    _write_operator_experiment(
        operator_case,
        experiment.model_copy(
            update={
                "reduction": reduction.model_copy(
                    update={
                        "eligibility_policy": "safe-provider-overload",
                        "search": reduction.search.model_copy(
                            update={
                                "original": reduction.search.original.model_copy(
                                    update={"max_attempts": 2}
                                ),
                                "candidate": reduction.search.candidate.model_copy(
                                    update={"max_attempts": 2}
                                ),
                            }
                        ),
                        "confirmation": reduction.confirmation.model_copy(
                            update={
                                "original": reduction.confirmation.original.model_copy(
                                    update={"max_attempts": 5}
                                ),
                                "candidate": reduction.confirmation.candidate.model_copy(
                                    update={"max_attempts": 5}
                                ),
                            }
                        ),
                    }
                ),
                "calibration": experiment.calibration.model_copy(
                    update={"max_attempts": 1 if interrupted else 3}
                ),
            }
        ),
    )
    runner = operator_case.runner
    runner.capability_profile = runner.capability_profile.model_copy(
        update={"protected_state_enforcement": "preventive"}
    )
    # The fixture's capability changes before the plan is pinned, never during execution.
    revised = SampledExperimentDefinition.from_toml(operator_case.experiment_path.read_text())
    _write_operator_experiment(
        operator_case,
        revised.model_copy(
            update={
                "runner": revised.runner.model_copy(
                    update={"required_capability_digest": runner.capability_profile.digest}
                ),
            }
        ),
    )
    original_run = runner.run
    failed = False

    async def overload_once(attempt: PreparedAttempt) -> RunResult:
        nonlocal failed
        if attempt.phase == phase and not failed:
            failed = True
            runner.calls.append(attempt)
            raise provider_overload(attempt)
        return await original_run(attempt)

    monkeypatch.setattr(runner, "run", overload_once)
    result = _invoke(operator_case.command())
    report = _json(result)
    if interrupted:
        assert result.exit_code == ExitCode.CANCELLED
        assert report["next_command"] is None
        assert report["calibration_result"] == "incomplete"
        assert report["charged_provider_calls"] == len(runner.calls) == 1
        return
    assert result.exit_code == ExitCode.SUCCESS, report
    assert report["confirmation_result"] == "confirmed-preserving"
    assert report["evidence_eligibility"] == "eligible"
    assert report["reliability_status"] == "incomplete"
    assert report["runner_errors"] == 1
    assert report["unknown_acceptance_attempts"] == 1
    assert report["unknown_token_attempts"] == 1
    assert report["actual_provider_calls"] == report["charged_provider_calls"] == len(runner.calls)
    assert report["eligibility_policy"] == "safe-provider-overload"
    assert "independent-stationary-attempts-with-prespecified-validity" in report["assumptions"]
    assert len({call.attempt_id for call in runner.calls}) == len(runner.calls)
    operator_case.assert_sources_unchanged()


def test_paced_operator_flow_keeps_delay_on_resume_and_refuses_override(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    advance = _install_wall_clock(monkeypatch)
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        advance(math.ceil(seconds))

    async def async_wait(seconds: float) -> None:
        wait(seconds)

    monkeypatch.setattr(calibration.time, "sleep", wait)
    monkeypatch.setattr(sampling.asyncio, "sleep", async_wait)
    experiment = operator_case.selection.experiment
    assert isinstance(experiment, SampledExperimentDefinition)
    experiment = experiment.model_copy(
        update={
            "calibration": SampledCalibrationPhase(
                required_valid=3, minimum_matches=3, max_attempts=3
            )
        }
    )
    _write_operator_experiment(operator_case, experiment)
    result = _invoke(operator_case.command("--inter-attempt-delay", "2"))
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    assert report["inter_attempt_delay_seconds"] == 2
    assert report["confirmation_result"] == "confirmed-preserving"
    assert len(waits) == len(operator_case.runner.calls) - 1
    assert all(0 < seconds <= 2 for seconds in waits)
    calls = len(operator_case.runner.calls)
    source = report["run_state_path"]
    resumed = _invoke(
        ["shrink", source, "--resume", "--acknowledge-model-execution", "--format", "json"]
    )
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    assert _json(resumed)["inter_attempt_delay_seconds"] == 2
    changed = _invoke(
        [
            "shrink",
            source,
            "--resume",
            "--acknowledge-model-execution",
            "--inter-attempt-delay",
            "0",
            "--format",
            "json",
        ]
    )
    assert changed.exit_code == ExitCode.USAGE, changed.output
    assert len(operator_case.runner.calls) == calls
    operator_case.assert_sources_unchanged()


def test_pacing_dry_run_includes_pauses_in_admission(
    operator_case: OperatorCase,
) -> None:
    result = _invoke(
        operator_case.command("--dry-run", "--inter-attempt-delay", "2", acknowledged=False)
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    assert report["inter_attempt_delay_seconds"] == 2
    assert report["minimum_wall_time_seconds"] == 33
    assert "--inter-attempt-delay 2" in report["next_command"]
    refused = _invoke(
        operator_case.command(
            "--dry-run", "--inter-attempt-delay", "2", "--max-wall-time", "32", acknowledged=False
        )
    )
    assert refused.exit_code == ExitCode.USAGE, refused.output
    assert _json(refused)["error_code"] == "sampling-budget-too-small"
    _assert_no_dispatch(operator_case)


def test_interrupted_calibration_pause_has_no_inflight_reservation(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = operator_case.selection.experiment
    assert isinstance(experiment, SampledExperimentDefinition)
    _write_operator_experiment(
        operator_case,
        experiment.model_copy(
            update={
                "calibration": SampledCalibrationPhase(
                    required_valid=3, minimum_matches=3, max_attempts=3
                )
            }
        ),
    )

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(calibration.time, "sleep", interrupt)
    result = _invoke(operator_case.command("--inter-attempt-delay", "2"))
    report = _json(result)
    assert report["stop_reason"] == "user-interrupt"
    assert len(operator_case.runner.calls) == 1
    assert not calibration._inflight_path(ObservationStore(operator_case.store_path)).exists()
    operator_case.assert_sources_unchanged()


def _standalone_calibration_command(case: OperatorCase) -> list[str]:
    _write_operator_experiment(
        case,
        case.selection.experiment.model_copy(
            update={
                "reduction": None,
                "calibration": SampledCalibrationPhase(
                    required_valid=3, minimum_matches=3, max_attempts=3
                ),
            }
        ),
    )
    command = case.command("--inter-attempt-delay", "2")
    candidates = command.index("--max-candidates")
    del command[candidates : candidates + 2]
    return command


@pytest.mark.parametrize("acknowledgement_delay", [0, 300])
def test_standalone_calibration_keeps_pacing_across_compatible_continuation(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, acknowledgement_delay: int
) -> None:
    command = _standalone_calibration_command(operator_case)
    advance = _install_wall_clock(monkeypatch)
    monkeypatch.setattr(sampled, "datetime", observations.datetime)
    elapsed = 0.0
    waits: list[float] = []

    def acknowledge(*_args: object) -> None:
        nonlocal elapsed
        elapsed += acknowledgement_delay
        advance(acknowledgement_delay)

    def wait(seconds: float) -> None:
        nonlocal elapsed
        assert not calibration._inflight_path(ObservationStore(operator_case.store_path)).exists()
        waits.append(seconds)
        if len(waits) == 1:
            raise KeyboardInterrupt
        elapsed += math.ceil(seconds)
        advance(math.ceil(seconds))

    monkeypatch.setattr(sampled, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=wait))
    dry_run = _invoke([*command, "--dry-run"])
    preflight = _json(dry_run)
    assert dry_run.exit_code == ExitCode.SUCCESS, dry_run.output
    assert preflight["max_wall_time_seconds"] == 200
    assert preflight["inter_attempt_delay_seconds"] == 2
    _assert_no_dispatch(operator_case)
    interrupted_command = command.copy()
    if acknowledgement_delay:
        interrupted_command.remove("--acknowledge-model-execution")
        monkeypatch.setattr(sampled, "_require_model_acknowledgement", acknowledge)
    interrupted = _invoke([*interrupted_command, "--calibrate-only"])
    partial = _json(interrupted)
    assert interrupted.exit_code == ExitCode.CANCELLED, interrupted.output
    assert partial["stop_reason"] == "user-interrupt"
    assert partial["attempts_used"] == partial["matches"] == partial["provider_calls"] == 1
    assert partial["runner_errors"] == 0
    assert partial["wall_time_seconds"] == 0
    continuation = shlex.split(partial["next_command"])
    assert continuation[continuation.index("--experiment") + 1] == str(
        operator_case.experiment_path
    )
    assert continuation[continuation.index("--max-wall-time") + 1] == "200"
    assert continuation[continuation.index("--inter-attempt-delay") + 1] == "2"
    assert "--resume" not in continuation
    ids = [call.attempt_id for call in operator_case.runner.calls]
    elapsed += 1
    advance(1)
    continued_at = elapsed
    completed = _invoke([*command, "--calibrate-only"])
    report = _json(completed)
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    assert report["status"] == "measurable"
    assert report["attempts_used"] == report["matches"] == report["provider_calls"] == 3
    assert report["provider_call_accounting"] == "accounted"
    assert report["wall_time_seconds"] == elapsed - continued_at
    assert 0 < waits[1] <= 1
    assert 0 < waits[2] <= 2
    assert len(operator_case.runner.calls) == 3
    assert [call.attempt_id for call in operator_case.runner.calls[:1]] == ids
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("stop_after_wait", [False, True])
def test_standalone_calibration_admits_future_pauses_and_rechecks_wall_budget_after_wait(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, stop_after_wait: bool
) -> None:
    command = _standalone_calibration_command(operator_case)
    cost = 1 + operator_case.runner.capability_profile.cancellation_grace_seconds
    command[command.index("--max-wall-time") + 1] = str(200 if stop_after_wait else 3 * cost + 1)
    advance = _install_wall_clock(monkeypatch)
    monkeypatch.setattr(sampled, "datetime", observations.datetime)
    elapsed = 0.0
    waits: list[float] = []

    def wait(seconds: float) -> None:
        nonlocal elapsed
        assert not calibration._inflight_path(ObservationStore(operator_case.store_path)).exists()
        waits.append(seconds)
        elapsed += 200
        advance(200)

    monkeypatch.setattr(sampled, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=wait))
    result = _invoke([*command, "--calibrate-only"])
    report = _json(result)
    attempts = int(stop_after_wait)
    assert result.exit_code == ExitCode.BUDGET, result.output
    assert report["status"] == "incomplete"
    assert report["stop_reason"] == "wall-time-budget"
    assert report["provider_call_accounting"] == "accounted"
    assert report["attempts_used"] == report["matches"] == report["provider_calls"] == attempts
    assert report["no_matches"] == report["runner_errors"] == 0
    assert len(operator_case.runner.calls) == len(waits) == attempts
    assert report["wall_time_seconds"] == elapsed
    assert not calibration._inflight_path(ObservationStore(operator_case.store_path)).exists()
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("stage", ["_reduction_preflight", "render_sampled_reduction"])
def test_interrupted_reduction_preview_reports_no_dispatch(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    def cancel(*args: object, **kwargs: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(sampled_reduction, stage, cancel)
    result = _invoke(operator_case.command("--dry-run", acknowledged=False))
    assert result.exit_code == ExitCode.CANCELLED
    report = _json(result)
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == 0
    assert "did not start" in report["next_action"]
    _assert_no_dispatch(operator_case)


def test_operator_dry_run_exposes_complete_plan_without_creating_run(
    operator_case: OperatorCase,
) -> None:
    result = _invoke(operator_case.command("--dry-run", acknowledged=False))
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    assert report["status"] == "ready"
    assert report["baseline_policy"] == "strict-fresh-original"
    assert report["confirmation_capacity"] == "protected"
    assert report["confirmation_provider_calls"] == 8
    assert report["minimum_provider_calls"] == 11
    assert report["search_candidate_required_valid"] == 1
    assert report["confirmation_candidate_required_valid"] == 4
    assert report["margin"] == 0.3
    assert report["one_sided_confidence"] == 0.8
    assert report["estimand"] == "valid-only"
    assert report["provider_calls"] == report["actions_executed"] == 0
    assert "no-campaign-wide-error-guarantee" in report["assumptions"]
    command = shlex.split(report["next_command"])
    assert command[command.index("--experiment") + 1] == str(operator_case.experiment_path)
    assert "--acknowledge-model-execution" in command
    _assert_no_dispatch(operator_case)


def test_operator_acknowledgement_precedes_persistence(operator_case: OperatorCase) -> None:
    result = _invoke(operator_case.command(acknowledged=False))
    assert result.exit_code == ExitCode.USAGE, result.output
    assert _json(result)["error_code"] == "acknowledgement-required"
    _assert_no_dispatch(operator_case)


@pytest.mark.skipif(os.name != "posix", reason="POSIX controlling-directory contract")
@pytest.mark.parametrize("mode", [0o1777, 0o770], ids=["shared-sticky", "group-writable"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_shared_store_directory_refuses_before_creating_database_or_run(
    operator_case: OperatorCase, tmp_path: Path, mode: int, dry_run: bool
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(mode)
    operator_case.store_path = shared / "observations.sqlite"
    options = ("--dry-run",) if dry_run else ()
    result = _invoke(operator_case.command(*options))
    assert result.exit_code == ExitCode.USAGE, result.output
    report = _json(result)
    assert report["error_code"] == "sampled-preflight-invalid"
    assert report["provider_call_accounting"] == "not-started"
    assert list(shared.iterdir()) == []
    _assert_no_dispatch(operator_case)


@pytest.mark.skipif(os.name != "posix", reason="POSIX private-file mode contract")
def test_public_experiment_file_refuses_without_dispatch(operator_case: OperatorCase) -> None:
    operator_case.experiment_path.chmod(0o644)
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.USAGE, result.output
    assert _json(result)["error_code"] == "invalid-sampled-input"
    _assert_no_dispatch(operator_case)


@pytest.mark.parametrize("interrupt", [None, "record", "marker", "before", "after"])
def test_unmeasurable_calibration_does_not_start_search(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, interrupt: str | None
) -> None:
    operator_case.runner.calibration_matches = False
    if interrupt:
        from storage_support import interrupt_calibration

        interrupt_calibration(monkeypatch, interrupt, 1)
    result = _invoke(operator_case.command())
    assert result.exit_code == (ExitCode.CANCELLED if interrupt else ExitCode.INCONCLUSIVE), (
        result.output
    )
    report = _json(result)
    assert report["status"] == ("interrupted" if interrupt else "inconclusive")
    assert report["next_command"] is None
    assert report["calibration_result"] == "not-measurable"
    assert report["search_result"] == report["confirmation_result"] == "not-run"
    assert report["provider_calls"] == 1
    if interrupt:
        resumed = _invoke(
            [
                "shrink",
                report["run_state_path"],
                "--resume",
                "--acknowledge-model-execution",
                "--format",
                "json",
            ]
        )
        assert resumed.exit_code == ExitCode.INCONCLUSIVE, resumed.output
        assert _json(resumed)["next_command"] is None
    assert [a.phase for a in operator_case.runner.calls] == ["calibration"]
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("shared_parent", [False, True])
def test_full_plan_calibration_only_preserves_existing_workflow(
    operator_case: OperatorCase, tmp_path: Path, shared_parent: bool
) -> None:
    if shared_parent:
        if os.name != "posix":
            pytest.skip("POSIX sticky-directory contract")
        parent = tmp_path / "shared"
        parent.mkdir()
        parent.chmod(0o1777)
        operator_case.store_path = parent / "new-private" / "observations.sqlite"
        preflight = _invoke(operator_case.command("--dry-run"))
        assert preflight.exit_code == ExitCode.SUCCESS, preflight.output
        assert _json(preflight)["status"] == "ready"
        assert not operator_case.store_path.parent.exists()
        _assert_no_dispatch(operator_case)
    args = operator_case.command("--calibrate-only")
    for flag in ("--max-wall-time", "--max-candidates"):
        index = args.index(flag)
        del args[index : index + 2]
    result = _invoke(args)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    assert report["status"] == "measurable"
    assert report["provider_calls"] == 1
    assert "Calibration: original 0/1 valid (0 attempts)" in result.stderr
    assert "Calibration: original 1/1 valid (1 attempts)" in result.stderr
    assert [a.phase for a in operator_case.runner.calls] == ["calibration"]
    assert not (operator_case.workspace.root / ".runs").exists()
    if shared_parent:
        assert operator_case.store_path.parent.stat().st_mode & 0o777 == 0o700
        ObservationStore(operator_case.store_path).validate_existing()
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize(
    ("flag", "value"), [("--max-provider-calls", "10"), ("--max-wall-time", "10")]
)
def test_full_command_budget_refusal_precedes_calibration(
    operator_case: OperatorCase, flag: str, value: str
) -> None:
    result = _invoke(operator_case.command(flag, value))
    assert result.exit_code == ExitCode.USAGE, result.output
    report = _json(result)
    assert report["error_code"] == "sampling-budget-too-small"
    assert report["provider_calls"] == 0
    assert report["minimum_provider_calls"] == 11
    _assert_no_dispatch(operator_case)


@pytest.mark.parametrize(
    ("error_code", "next_action"),
    [
        (
            "confirmation-unattainable",
            "Revise the confirmation sample plan: even all matching samples cannot establish "
            "preservation at the configured margin and confidence.",
        ),
        (
            "sampling-freshness-too-small",
            "Choose attempt deadlines and a declared freshness window that admit a complete "
            "comparison, including cancellation time, before expiry.",
        ),
    ],
)
def test_statistical_preflight_refusals_are_private_and_non_mutating(
    operator_case: OperatorCase, error_code: str, next_action: str
) -> None:
    experiment = operator_case.selection.experiment
    assert experiment.reduction is not None
    plan = experiment.reduction
    if error_code == "confirmation-unattainable":
        arm = SamplingArmTarget(required_valid=1, max_attempts=1)
        reduction = plan.model_copy(
            update={
                "margin": 0.0,
                "confirmation": SampledConfirmationPhase(
                    original=arm, candidate=arm, one_sided_confidence=0.95
                ),
            }
        )
    else:
        # Eight confirmation attempts each need one deadline second plus one grace second.
        operator_case.runner.capability_profile = (
            operator_case.runner.capability_profile.model_copy(
                update={"cancellation_grace_seconds": 1}
            )
        )
        experiment = experiment.model_copy(
            update={
                "runner": NativeRunnerConfig(
                    type="codex",
                    required_capability_digest=operator_case.runner.capability_profile.digest,
                )
            }
        )
        reduction = plan.model_copy(update={"freshness_seconds": 16})
    _write_operator_experiment(
        operator_case, experiment.model_copy(update={"reduction": reduction})
    )
    result = _invoke(operator_case.command("--dry-run"))
    assert result.exit_code == ExitCode.USAGE, result.output
    report = _json(result)
    assert report["error_code"] == error_code
    assert report["status"] == "refused"
    assert report["provider_call_accounting"] == "not-started"
    assert report["provider_calls"] == 0
    assert report["next_action"] == next_action
    assert result.stderr == ""
    _assert_no_dispatch(operator_case)
    human = _invoke(operator_case.command("--dry-run", "--format", "human"))
    assert human.exit_code == ExitCode.USAGE, human.output
    assert f"Sampled run refused before calibration. ({error_code})" in human.stderr
    assert "Provider calls: 0 (model execution did not start)." in human.stderr
    assert next_action in " ".join(human.stderr.split())
    assert _PRIVATE_CONTEXT not in human.output
    assert _PRIVATE_RESPONSE not in human.output
    assert human.stdout == ""
    _assert_no_dispatch(operator_case)


def test_operator_search_confirmation_result_and_exact_resume(operator_case: OperatorCase) -> None:
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.SUCCESS, result.output
    report = _json(result)
    preflight = json.loads(result.stderr.splitlines()[0])
    assert preflight["status"] == "ready"
    assert preflight["provider_calls"] == 0
    assert preflight["confirmation_capacity"] == "protected"
    assert "Calibration: original 0/1 valid (0 attempts)" in result.stderr
    assert "Calibration: original 1/1 valid (1 attempts)" in result.stderr
    assert report["status"] == "confirmed"
    assert report["calibration_result"] == "measurable"
    assert report["search_result"] == "search-reduced"
    assert report["confirmation_result"] == "confirmed-preserving"
    assert report["reliability_status"] == "complete"
    assert report["removed_context_count"] == 2
    assert report["retained_context_count"] == len(operator_case.evidence.context.nodes) - 2
    assert report["confirmation_capacity"] == "consumed"
    assert report["provider_calls"] == len(operator_case.runner.calls)
    assert report["known_tokens"] == 12 * len(operator_case.runner.calls)
    assert report["actions_executed"] == 0
    destination = Path(report["result_path"])
    saved_result = SampledReductionEvidence.model_validate_json(
        (destination / "result.json").read_text()
    )
    assert saved_result.confirmation is not None
    assert saved_result.confirmation.evidence.complete
    assert len(saved_result.confirmation.evidence.attempts) == 8
    store = ObservationStore(operator_case.store_path)
    snapshot = load_sampling_snapshot(destination / "sampling", store=store)
    assert snapshot.checkpoint == saved_result.checkpoint
    assert snapshot.selection is not None
    assert snapshot.selection.plan == saved_result.confirmation.evidence.plan
    private_before = {p: p.read_bytes() for p in destination.rglob("*") if p.is_file()}
    calls_before = len(operator_case.runner.calls)
    for source in (Path(report["run_state_path"]), destination):
        resumed = _invoke(
            [
                "shrink",
                str(source),
                "--resume",
                "--acknowledge-model-execution",
                "--max-provider-calls-per-attempt",
                "1",
                "--format",
                "json",
            ]
        )
        assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
        resumed_report = _json(resumed)
        assert resumed_report["confirmation_result"] == "confirmed-preserving"
        assert resumed_report["max_provider_calls"] == 100
        assert resumed_report["max_provider_calls_per_attempt"] == 1
        assert resumed_report["max_wall_time_seconds"] == 200
        assert resumed_report["max_candidate_comparisons"] == 20
        assert len(operator_case.runner.calls) == calls_before
    assert {p: p.read_bytes() for p in private_before} == private_before
    if os.name == "posix":
        for path in destination.rglob("*"):
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    operator_case.assert_sources_unchanged()


def test_human_walkthrough_reports_the_same_composed_outcome(operator_case: OperatorCase) -> None:
    result = _invoke(operator_case.command("--format", "human", "--verbose"))
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "Sampled shrink: confirmed" in result.stdout
    assert "measurable" in result.stdout
    assert "search-reduced" in result.stdout
    assert "confirmed-preserving" in result.stdout
    assert "removed" in result.stdout
    assert "one-sided" in result.stdout
    assert "independent valid observations" in result.stdout
    assert "consumed" in result.stdout
    assert _PRIVATE_CONTEXT not in result.output
    assert _PRIVATE_RESPONSE not in result.output
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize(("matches", "expected"), [(0, "loses"), (2, "inconclusive")])
def test_terminal_confirmation_is_not_resampled(
    operator_case: OperatorCase, matches: int, expected: str
) -> None:
    operator_case.runner.confirmation_matches = matches
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.INCONCLUSIVE, result.output
    report = _json(result)
    assert report["confirmation_result"] == expected
    assert report["search_result"] == "search-reduced"
    assert report["next_command"] is None
    assert report["confirmation_capacity"] == "consumed"
    destination = Path(report["result_path"])
    private_before = {p: p.read_bytes() for p in destination.rglob("*") if p.is_file()}
    calls = len(operator_case.runner.calls)
    resumed = _invoke(
        [
            "shrink",
            str(destination),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.INCONCLUSIVE, resumed.output
    assert _json(resumed)["confirmation_result"] == expected
    assert len(operator_case.runner.calls) == calls
    assert sum(a.phase == "confirmation" for a in operator_case.runner.calls) == 8
    assert {p: p.read_bytes() for p in private_before} == private_before
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("standalone", [False, True])
def test_interrupt_after_last_calibration_observation_requires_resume(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    args = operator_case.command()
    if standalone:
        args.append("--calibrate-only")
        for flag in ("--max-wall-time", "--max-candidates"):
            index = args.index(flag)
            del args[index : index + 2]
    from storage_support import interrupt_calibration

    with monkeypatch.context() as patch:
        interrupt_calibration(patch, "record", 1)
        stopped = _invoke(args)
    assert stopped.exit_code == ExitCode.CANCELLED, stopped.output
    report = _json(stopped)
    assert report["stop_reason"] == "user-interrupt"
    assert report["provider_calls"] == len(operator_case.runner.calls) == 1
    if standalone:
        assert report["next_command"] is None
        assert report["matches"] == 1
        return
    assert report["calibration_result"] == "measurable"
    resumed = _invoke([*shlex.split(report["next_command"])[1:], "--format", "json"])
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    assert sum(a.phase == "calibration" for a in operator_case.runner.calls) == 1


@pytest.mark.parametrize(("phase", "attempts"), [("search", 2), ("confirmation", 8)])
def test_late_resume_reconciles_complete_timely_block_without_repeating_it(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, phase: str, attempts: int
) -> None:
    advance = _install_wall_clock(monkeypatch)
    reconcile = SampledRunStateFile.reconcile

    def stop_before_publication(
        self: SampledRunStateFile, store: ObservationStore, **kwargs: Any
    ) -> SampledRunState:
        if sum(a.phase == phase for a in operator_case.runner.calls) == attempts:
            raise SystemExit(77)
        return reconcile(self, store, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(SampledRunStateFile, "reconcile", stop_before_publication)
        stopped = _invoke(operator_case.command())
    assert stopped.exit_code == 77, stopped.output
    run = next((operator_case.workspace.root / ".runs").glob("*/sampled-state.json")).parent
    calls = tuple(operator_case.runner.calls)
    advance(75)
    resumed = _invoke(
        ["shrink", str(run), "--resume", "--acknowledge-model-execution", "--format", "json"]
    )
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    report = _json(resumed)
    assert report["confirmation_result"] == "confirmed-preserving"
    assert report["pending_provider_calls"] == 0
    assert report["actual_provider_calls"] == len(operator_case.runner.calls)
    if phase == "confirmation":
        assert tuple(operator_case.runner.calls) == calls
        return
    state_file = SampledRunStateFile.open(run)
    store = ObservationStore(operator_case.store_path)
    with state_file.acquire_lock(store):
        block = next(b for b in state_file.evidence(store) if b.plan.role == phase)
    assert block.attempt_ids == tuple(a.attempt_id for a in calls if a.phase == phase)
    assert sum(a.phase == "confirmation" for a in operator_case.runner.calls) == 8


@pytest.mark.parametrize("phase", ["search", "confirmation"])
def test_cancelled_runner_stops_sampled_collection_without_retry(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    runner = operator_case.runner
    run = runner.run

    async def cancel(attempt: PreparedAttempt) -> RunResult:
        if attempt.phase == phase:
            runner.calls.append(attempt)
            raise asyncio.CancelledError
        return await run(attempt)

    monkeypatch.setattr(runner, "run", cancel)
    result = _invoke(operator_case.command())
    report = _json(result)
    assert result.exit_code == ExitCode.CANCELLED, (report["status"], report["stop_reason"])
    assert report["status"] == "interrupted"
    assert report["stop_reason"] == "user-interrupt"
    assert report["charged_provider_calls"] == len(runner.calls)
    assert report["next_command"] is None
    assert sum(a.phase == phase for a in runner.calls) == 1


@pytest.mark.parametrize("phase", ["search", "confirmation"])
def test_operator_resumes_same_durable_block_after_interruption(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    observe = sampling.observe_once
    interrupted = False

    async def stop_after_observation(**kwargs: Any):
        nonlocal interrupted
        observation = await observe(**kwargs)
        if kwargs["attempt"].phase == phase and not interrupted:
            interrupted = True
            raise asyncio.CancelledError
        return observation

    with monkeypatch.context() as patch:
        patch.setattr(sampling, "observe_once", stop_after_observation)
        stopped = _invoke(operator_case.command())
    assert stopped.exit_code == ExitCode.CANCELLED, stopped.output
    report = _json(stopped)
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "accounted"
    assert report["pending_provider_calls"] == 0
    command = shlex.split(report["next_command"])
    assert command[:2] == ["ithrl", "shrink"]
    run_file = SampledRunStateFile.open(Path(report["run_state_path"]))
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        before = run_file.load(store)
        blocks = run_file.evidence(store)
    partial = next(block for block in blocks if block.plan.role == phase)
    assert len(partial.attempts) == 1
    assert before.pending is None
    calls_before = len(operator_case.runner.calls)
    resumed = _invoke([*command[1:], "--format", "json"])
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    assert _json(resumed)["confirmation_result"] == "confirmed-preserving"
    with run_file.acquire_lock(store):
        after = run_file.load(store)
        resumed_block = next(
            block
            for block in run_file.evidence(store)
            if block.plan.block_id == partial.plan.block_id
        )
    assert resumed_block.plan == partial.plan
    assert resumed_block.attempts[:1] == partial.attempts
    assert after.allowance == before.allowance
    assert sum(a.phase == "calibration" for a in operator_case.runner.calls) == 1
    if phase == "confirmation":
        assert len(operator_case.runner.calls) == calls_before + 7
        assert after.selection == before.selection
    ids = [attempt.attempt_id for attempt in operator_case.runner.calls]
    assert len(ids) == len(set(ids))
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("output_format", ["json", "human"])
def test_reserved_dispatch_without_observation_stays_charged_and_never_replays(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, output_format: str
) -> None:
    reserved_attempts: list[PreparedAttempt] = []

    async def interrupt_before_observation(**kwargs: Any) -> None:
        # The collector has already persisted its reservation. No observation can prove
        # whether dispatch reached a provider, even though this synthetic runner is idle.
        reserved_attempts.append(kwargs["attempt"])
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(sampling, "observe_once", interrupt_before_observation)
        stopped = _invoke(operator_case.command("--format", output_format))
    assert stopped.exit_code == ExitCode.UNSUPPORTED, stopped.output
    assert _PRIVATE_CONTEXT not in stopped.output
    assert _PRIVATE_RESPONSE not in stopped.output
    assert len(reserved_attempts) == 1
    assert [a.phase for a in operator_case.runner.calls] == ["calibration"]
    if output_format == "json":
        report = _json(stopped)
        assert report["status"] == "refused"
        assert report["stop_reason"] == "unresolved-dispatch"
        assert report["provider_call_accounting"] == "started-unknown"
        assert report["provider_calls"] is None
        assert report["actual_provider_calls"] == 1
        assert report["pending_provider_calls"] == 1
        assert report["charged_provider_calls"] == 2
        assert report["reliability_status"] == "unknown"
        assert report["next_command"] is None
    else:
        assert "Sampled shrink: refused" in stopped.stdout
        assert "unknown actual; 2 charged / 100 maximum" in stopped.stdout
        assert "1 pending" in stopped.stdout
        assert "unresolved-dispatch" in stopped.stdout
    run_path = next((operator_case.workspace.root / ".runs").glob("*/sampled-state.json"))
    run_file = SampledRunStateFile.open(run_path.parent)
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        before = run_file.load(store)
        blocks_before = run_file.evidence(store)
    assert before.pending is not None
    assert before.pending.attempt_id == reserved_attempts[0].attempt_id
    assert len(blocks_before) == 1
    assert blocks_before[0].attempts == ()
    assert before.selection is None
    resumed = _invoke(
        [
            "shrink",
            str(run_path.parent),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.UNSUPPORTED, resumed.output
    resumed_report = _json(resumed)
    assert resumed_report["stop_reason"] == "unresolved-dispatch"
    assert resumed_report["pending_provider_calls"] == 1
    assert resumed_report["charged_provider_calls"] == 2
    assert resumed_report["provider_calls"] is None
    assert resumed_report["next_command"] is None
    with run_file.acquire_lock(store):
        assert run_file.load(store) == before
        assert run_file.evidence(store) == blocks_before
    assert [a.phase for a in operator_case.runner.calls] == ["calibration"]
    operator_case.assert_sources_unchanged()


def test_session_size_limit_preserves_published_resume_metadata(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.SUCCESS, result.output
    root = Path(_json(result)["run_state_path"])
    session = sampled_session.load_cli_session(root)
    before = (root / "cli-session.json").read_bytes()
    calls = tuple(operator_case.runner.calls)
    monkeypatch.setattr(sampled_session, "_MAX_SESSION_BYTES", 1)
    with pytest.raises(sampled_session.SampledCliSessionError, match="cannot save private"):
        sampled_session.save_cli_session(root, session)
    assert (root / "cli-session.json").read_bytes() == before
    assert tuple(operator_case.runner.calls) == calls


@pytest.mark.parametrize("metadata", ["missing", "malformed"])
def test_interrupted_session_publication_does_not_propose_unusable_resume(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, metadata: str
) -> None:
    def interrupt_session_publication(_root: Path, _session: Any) -> None:
        if metadata == "malformed":
            path = _root / "cli-session.json"
            path.write_text(_PRIVATE_CONTEXT, encoding="utf-8")
            path.chmod(0o600)
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(sampled_reduction, "save_cli_session", interrupt_session_publication)
        stopped = _invoke(operator_case.command())
    assert stopped.exit_code == ExitCode.CANCELLED, stopped.output
    report = _json(stopped)
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "accounted"
    assert report["provider_calls"] == report["charged_provider_calls"] == 0
    assert report["attempts_used"] == 0
    assert operator_case.runner.calls == []
    run_root = Path(report["run_state_path"])
    assert (run_root / "sampled-state.json").is_file()
    assert (run_root / "cli-session.json").exists() == (metadata == "malformed")
    state_before = (run_root / "sampled-state.json").read_bytes()
    # The durable state cannot reconstruct CLI inputs without its private session pointer.
    # A proposed --resume command would deterministically refuse before dispatch.
    unusable_resume = _invoke(
        [
            "shrink",
            str(run_root),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert unusable_resume.exit_code == ExitCode.USAGE, unusable_resume.output
    assert _json(unusable_resume)["error_code"] == (
        "invalid-input" if metadata == "missing" else "sampled-resume-mismatch"
    )
    assert operator_case.runner.calls == []
    assert (run_root / "sampled-state.json").read_bytes() == state_before
    assert report["next_command"] is None
    assert report["next_command_shell"] is None
    assert "new run" in report["next_action"]
    assert not (operator_case.workspace.root / "results").exists()
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("metadata", ["missing", "malformed"])
def test_unavailable_resume_metadata_preserves_recorded_work_accounting(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, metadata: str
) -> None:
    observe = sampling.observe_once

    async def stop_after_observation_without_metadata(**kwargs: Any):
        observation = await observe(**kwargs)
        if kwargs["attempt"].phase == "search":
            path = next((operator_case.workspace.root / ".runs").glob("*/cli-session.json"))
            if metadata == "missing":
                path.unlink()
            else:
                path.write_text(_PRIVATE_CONTEXT, encoding="utf-8")
            raise asyncio.CancelledError
        return observation

    with monkeypatch.context() as patch:
        patch.setattr(sampling, "observe_once", stop_after_observation_without_metadata)
        stopped = _invoke(operator_case.command())
    # The observation is durable; result publication subsequently refuses the missing metadata.
    assert stopped.exit_code == ExitCode.UNSUPPORTED, stopped.output
    report = _json(stopped)
    assert report["status"] == "refused"
    assert report["stop_reason"] == "execution-refused"
    assert report["provider_call_accounting"] == "accounted"
    assert report["provider_calls"] == report["charged_provider_calls"] == 2
    assert report["attempts_used"] == 2
    assert report["pending_provider_calls"] == 0
    assert report["next_command"] is report["next_command_shell"] is None
    assert "Inspect the private run evidence" in report["next_action"]
    assert "no attempt was dispatched" not in report["next_action"]
    assert [attempt.phase for attempt in operator_case.runner.calls] == ["calibration", "search"]
    run_file = SampledRunStateFile.open(Path(report["run_state_path"]))
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        state = run_file.load(store)
        assert state.pending is None
        assert len(run_file.evidence(store)[0].attempts) == 1
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("section_search", [False, True])
def test_interruption_after_session_publication_can_resume_without_recreating_run(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, section_search: bool
) -> None:
    if section_search:
        _enable_section_search(operator_case)
    save_session = sampled_reduction.save_cli_session

    def stop_after_publication(root: Path, session: SampledRunMetadata) -> None:
        save_session(root, session)
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(sampled_reduction, "save_cli_session", stop_after_publication)
        stopped = _invoke(operator_case.command())
    assert stopped.exit_code == ExitCode.CANCELLED, stopped.output
    before = _json(stopped)
    assert before["provider_calls"] == before["attempts_used"] == 0
    assert operator_case.runner.calls == []
    run_path = Path(before["run_state_path"])
    assert (run_path / "cli-session.json").is_file()
    resumed = _invoke([*shlex.split(before["next_command"])[1:], "--format", "json"])
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    after = _json(resumed)
    assert after["run_state_path"] == before["run_state_path"]
    assert after["confirmation_result"] == "confirmed-preserving"
    assert len(list((operator_case.workspace.root / ".runs").iterdir())) == 1
    operator_case.assert_sources_unchanged()


def test_interrupted_sampled_recovery_keeps_run_path_and_unknown_usage(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancel(*args: object, **kwargs: object) -> None:
        raise asyncio.CancelledError(_PRIVATE_RESPONSE)

    monkeypatch.setattr(sampled_reduction, "save_cli_result", cancel)
    monkeypatch.setattr(sampled_reduction, "recover_owned_calibration", cancel)
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.CANCELLED, result.output
    report = _json(result)
    assert report["status"] == "interrupted"
    assert report["provider_call_accounting"] == "started-unknown"
    assert report["provider_calls"] is None
    assert operator_case.runner.calls
    assert (Path(report["diagnostic_path"]) / "sampled-state.json").is_file()


@pytest.mark.parametrize("output_format", ["json", "human"])
def test_result_publication_failure_recovers_without_repeating_confirmation(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch, output_format: str
) -> None:
    sync_directory = sampled_session._sync_directory

    def fail_before_publication(directory: Path) -> None:
        if directory.name == "result" and directory.parent.name.startswith(".sampled-"):
            raise OSError(_PRIVATE_RESPONSE)
        sync_directory(directory)

    with monkeypatch.context() as patch:
        # Fail after private result files and snapshot are staged, before atomic rename.
        patch.setattr(sampled_session, "_sync_directory", fail_before_publication)
        stopped = _invoke(operator_case.command("--format", output_format))
    assert stopped.exit_code == ExitCode.UNSUPPORTED, stopped.output
    assert _PRIVATE_CONTEXT not in stopped.output
    assert _PRIVATE_RESPONSE not in stopped.output
    if output_format == "json":
        report = _json(stopped)
        assert report["status"] == "refused"
        assert report["stop_reason"] == "execution-refused"
        assert report["confirmation_result"] == "confirmed-preserving"
        assert report["provider_call_accounting"] == "accounted"
        assert report["result_path"] is None
    else:
        assert "Sampled shrink: refused" in stopped.stdout
        assert "confirmed-preserving" in stopped.stdout
        assert "execution-refused" in stopped.stdout
    results_root = operator_case.workspace.root / "results"
    assert results_root.is_dir()
    assert list(results_root.iterdir()) == []
    run_path = next((operator_case.workspace.root / ".runs").glob("*/sampled-state.json"))
    run_file = SampledRunStateFile.open(run_path.parent)
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        before = run_file.load(store)
        blocks_before = run_file.evidence(store)
    confirmation = next(block for block in blocks_before if block.plan.role == "confirmation")
    assert before.pending is None
    assert before.selection is not None
    assert confirmation.complete
    assert len(confirmation.attempts) == 8
    calls_before = tuple(operator_case.runner.calls)
    resumed = _invoke(
        [
            "shrink",
            str(run_path.parent),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    report = _json(resumed)
    assert report["confirmation_result"] == "confirmed-preserving"
    assert report["provider_calls"] == len(calls_before)
    assert report["confirmation_capacity"] == "consumed"
    destination = Path(report["result_path"])
    assert list(results_root.iterdir()) == [destination]
    saved = SampledReductionEvidence.model_validate_json((destination / "result.json").read_text())
    assert saved.confirmation is not None
    assert saved.confirmation.evidence == confirmation
    assert tuple(operator_case.runner.calls) == calls_before
    with run_file.acquire_lock(store):
        assert run_file.load(store) == before
        assert run_file.evidence(store) == blocks_before
    operator_case.assert_sources_unchanged()


def test_calibration_rechecks_overall_wall_budget_before_next_attempt(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = operator_case.selection.experiment.model_copy(
        update={
            "calibration": SampledCalibrationPhase(
                required_valid=2, minimum_matches=2, max_attempts=2
            )
        }
    )
    _write_operator_experiment(operator_case, experiment)
    advance = _install_wall_clock(monkeypatch)
    observe = calibration.observe_once

    async def advance_after_durable_observation(**kwargs: Any):
        observation = await observe(**kwargs)
        advance(300)
        return observation

    monkeypatch.setattr(calibration, "observe_once", advance_after_durable_observation)
    stopped = _invoke(operator_case.command())
    assert stopped.exit_code == ExitCode.BUDGET, stopped.output
    report = _json(stopped)
    assert report["stop_reason"] == "wall-time-budget"
    assert report["calibration_result"] == "incomplete"
    assert report["search_result"] == report["confirmation_result"] == "not-run"
    assert report["wall_time_seconds"] >= 300
    assert report["provider_calls"] == 1
    assert [attempt.phase for attempt in operator_case.runner.calls] == ["calibration"]
    run_file = SampledRunStateFile.open(Path(report["run_state_path"]))
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        state = run_file.load(store)
    assert len(state.calibration_observation_ids) == 1
    assert state.checkpoint is None
    assert state.pending is None
    assert state.allowance.max_wall_time_seconds == 200
    recorded = store.get_many(state.calibration_observation_ids)
    assert recorded[0].attempt_evidence.attempt_id == operator_case.runner.calls[0].attempt_id
    proposal = shlex.split(report["next_command"])
    assert int(proposal[proposal.index("--max-wall-time") + 1]) > 300
    assert int(proposal[proposal.index("--max-provider-calls") + 1]) >= 100
    operator_case.assert_sources_unchanged()


def test_expired_wall_allowance_proposes_executable_extension_for_same_block(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = operator_case.selection.experiment
    assert experiment.reduction is not None
    _write_operator_experiment(
        operator_case,
        experiment.model_copy(
            update={"reduction": experiment.reduction.model_copy(update={"freshness_seconds": 600})}
        ),
    )
    advance = _install_wall_clock(monkeypatch)
    observe = sampling.observe_once

    async def pause_after_search_observation(**kwargs: Any):
        observation = await observe(**kwargs)
        if kwargs["attempt"].phase == "search":
            raise asyncio.CancelledError
        return observation

    with monkeypatch.context() as patch:
        patch.setattr(sampling, "observe_once", pause_after_search_observation)
        paused = _invoke(operator_case.command())
    assert paused.exit_code == ExitCode.CANCELLED, paused.output
    paused_report = _json(paused)
    run_file = SampledRunStateFile.open(Path(paused_report["run_state_path"]))
    store = ObservationStore(operator_case.store_path)
    with run_file.acquire_lock(store):
        before = run_file.load(store)
        partial = run_file.evidence(store)[0]
    assert len(partial.attempts) == 1
    assert before.selection is None
    calls = len(operator_case.runner.calls)
    advance(201)
    expired = _invoke(
        [
            "shrink",
            str(run_file.path.parent),
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert expired.exit_code == ExitCode.BUDGET, expired.output
    report = _json(expired)
    assert report["stop_reason"] == "wall-time-exhausted"
    assert report["wall_time_seconds"] >= 201
    assert report["confirmation_result"] == "not-run"
    assert len(operator_case.runner.calls) == calls
    proposal = shlex.split(report["next_command"])
    assert int(proposal[proposal.index("--max-wall-time") + 1]) > 201
    # Invoke the displayed continuation verbatim, including its default human presentation.
    resumed = _invoke(proposal[1:])
    assert resumed.exit_code == ExitCode.SUCCESS, resumed.output
    assert "confirmed-preserving" in resumed.stdout
    assert _PRIVATE_CONTEXT not in resumed.output
    assert _PRIVATE_RESPONSE not in resumed.output
    with run_file.acquire_lock(store):
        after = run_file.load(store)
        blocks = run_file.evidence(store)
    resumed_block = next(block for block in blocks if block.plan.block_id == partial.plan.block_id)
    assert resumed_block.plan == partial.plan
    assert resumed_block.attempts[:1] == partial.attempts
    assert after.original_identity == before.original_identity
    assert after.allowance.max_wall_time_seconds > before.allowance.max_wall_time_seconds
    assert after.approvals[: len(before.approvals)] == before.approvals
    assert after.calibration_observation_ids == before.calibration_observation_ids
    assert after.selection is not None
    confirmation = next(block for block in blocks if block.plan.role == "confirmation")
    assert confirmation.plan == after.selection.plan
    assert len(confirmation.attempts) == 8
    ids = [attempt.attempt_id for attempt in operator_case.runner.calls]
    assert len(ids) == len(set(ids))
    assert sum(attempt.phase == "calibration" for attempt in operator_case.runner.calls) == 1
    operator_case.assert_sources_unchanged()


def test_resume_mismatch_refuses_without_dispatch(operator_case: OperatorCase) -> None:
    completed = _invoke(operator_case.command())
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    report = _json(completed)
    calls = len(operator_case.runner.calls)
    root = Path(report["run_state_path"])
    before = {
        path: path.read_bytes()
        for path in (
            root / "sampled-state.json",
            root / "cli-session.json",
            operator_case.store_path,
        )
    }
    overrides = {
        "workspace": ["--original-workspace", str(operator_case.workspace.root)],
        "attempt": ["--attempt-timeout", "2"],
        "experiment": ["--experiment", str(operator_case.experiment_path)],
        "budget": ["--max-provider-calls", "99"],
        "candidates": ["--max-candidates", "19"],
        "per-attempt": ["--max-provider-calls-per-attempt", "2"],
    }
    for binding, extras in overrides.items():
        resumed = _invoke(
            [
                "shrink",
                report["run_state_path"],
                "--resume",
                "--acknowledge-model-execution",
                "--format",
                "json",
                *extras,
            ]
        )
        assert resumed.exit_code == ExitCode.USAGE, (binding, resumed.output)
        assert _json(resumed)["provider_calls"] == 0, binding
        assert len(operator_case.runner.calls) == calls, binding
        assert {path: path.read_bytes() for path in before} == before, binding
        operator_case.assert_sources_unchanged()


def test_per_attempt_provider_call_limit_is_terminal_budget_exhaustion(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exhausted(attempt: PreparedAttempt) -> RunResult:
        operator_case.runner.calls.append(attempt)
        raise RunnerError(RunnerErrorCode.PROVIDER_CALL_LIMIT, "provider-call-limit")

    monkeypatch.setattr(operator_case.runner, "run", exhausted)
    result = _invoke(operator_case.command())
    assert result.exit_code == ExitCode.BUDGET, result.output
    report = _json(result)
    assert report["runner_error_category"] == "provider-call-limit"
    assert report["runner_errors"] == 1
    assert report["no_matches"] == 0
    assert report["next_command"] is None
    assert "different limit requires a new run" in report["next_action"]
    assert len(operator_case.runner.calls) == 1
    resumed = _invoke(
        [
            "shrink",
            report["run_state_path"],
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == ExitCode.BUDGET, resumed.output
    assert len(operator_case.runner.calls) == 1


def _configure_operator_grading(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> PatchGradingConfig:
    """Exercise workflow composition; isolated executable grading has its own integration tests."""
    import hashlib

    import ithrl.execution.preflight as grading_preflight
    import ithrl.measurement as measurement
    from ithrl.behavior import FinalResponseTarget
    from ithrl.grading.contracts import GradeEvidence, PatchGradingConfig, SuiteEvidence

    config = PatchGradingConfig(
        bundle_path=str(operator_case.workspace.root.parent / "grader"),
        bundle_digest="a" * 64,
        environment_path=str(operator_case.workspace.root.parent / "grader-env"),
        environment_digest="b" * 64,
        timeout_seconds=1,
    )

    def validate(_input: object, *, timeout_seconds: float | None = None) -> None:
        return None

    async def grade(
        frozen: PatchGradingConfig,
        response: str | None,
        *,
        candidate_digest: str,
        attempt_id: str,
        timeout_seconds: float | None = None,
    ) -> GradeEvidence:
        passed = response == "Fixture complete."
        return GradeEvidence(
            config_digest=frozen.digest,
            candidate_digest=candidate_digest,
            response_digest=hashlib.sha256((response or "").encode()).hexdigest(),
            attempt_id=attempt_id,
            status="pass" if passed else "fail",
            elapsed_milliseconds=1,
            suites=(
                SuiteEvidence(
                    role="source",
                    expected=1,
                    collected=1,
                    passed=int(passed),
                    failed=int(not passed),
                    errors=0,
                ),
                SuiteEvidence(
                    role="independent",
                    expected=1,
                    collected=1,
                    passed=int(passed),
                    failed=int(not passed),
                    errors=0,
                ),
            ),
        )

    monkeypatch.setattr(grading_preflight, "validate_grading", validate)
    monkeypatch.setattr(grading_preflight, "validate_grading_runtime", validate)
    monkeypatch.setattr(measurement, "validate_grading", validate)
    monkeypatch.setattr(measurement, "validate_grading_runtime", validate)
    monkeypatch.setattr(measurement, "grade_response", grade)
    experiment = operator_case.selection.experiment
    assert experiment.reduction is not None
    _write_operator_experiment(
        operator_case,
        experiment.model_copy(
            update={
                "target": FinalResponseTarget(),
                "grading": config,
                "reduction": experiment.reduction.model_copy(update={"freshness_seconds": 600}),
            }
        ),
    )
    return config


def test_task_grading_composes_with_search_confirmation_resume_and_offline_inspection(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.execution.preflight as grading_preflight
    import ithrl.measurement as measurement

    config = _configure_operator_grading(operator_case, monkeypatch)
    arguments = operator_case.command("--attempt-timeout", "10")
    completed = _invoke(arguments)
    assert completed.exit_code == 0, completed.output
    saved = _json(completed)
    calls = len(operator_case.runner.calls)
    store = ObservationStore(operator_case.store_path)
    recorded = store.list_for_experiment(
        operator_case.runner.calls[0].execution_plan.experiment_digest
    )
    assert recorded
    assert all(item.attempt_evidence.grading is not None for item in recorded)
    assert sum(item.attempt_evidence.provider_call_charge(1) for item in recorded) == calls
    assert all(item.valid for item in recorded)
    resumed = _invoke(
        [
            "shrink",
            saved["run_state_path"],
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code == completed.exit_code, resumed.output
    assert len(operator_case.runner.calls) == calls

    def forbidden(_config: PatchGradingConfig) -> None:
        raise AssertionError("offline inspection tried to reopen an executable grader")

    monkeypatch.setattr(grading_preflight, "validate_grading", forbidden)
    monkeypatch.setattr(measurement, "validate_grading", forbidden)
    inspected = _invoke(
        [
            "inspect",
            "retained",
            str(operator_case.workspace.root),
            "--result",
            saved["result_path"],
            "--format",
            "json",
        ]
    )
    assert inspected.exit_code == 0, inspected.output
    assert _json(inspected)["grading_config_digest"] == config.digest
    assert len(operator_case.runner.calls) == calls
    operator_case.assert_sources_unchanged()


def test_predispatch_grading_refusal_clears_sampling_reservation_without_call_charge(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.measurement as measurement

    _configure_operator_grading(operator_case, monkeypatch)

    def changed(_inputs: object, *, timeout_seconds: float | None = None) -> None:
        if operator_case.runner.calls:
            raise ValueError("private changed environment")

    monkeypatch.setattr(measurement, "validate_grading_runtime", changed)
    result = _invoke(operator_case.command("--attempt-timeout", "10"))
    assert result.exit_code != ExitCode.SUCCESS, result.output
    report = _json(result)
    assert len(operator_case.runner.calls) == 1  # Calibration only; no search inference.
    assert report["actual_provider_calls"] == report["charged_provider_calls"] == 1
    assert report["pending_provider_calls"] == report["possible_provider_calls"] == 0
    store = ObservationStore(operator_case.store_path)
    state_file = SampledRunStateFile.open(Path(report["run_state_path"]))
    with state_file.acquire_lock(store):
        state = state_file.load(store)
    assert state.pending is None
    [refused] = [
        item
        for item in store.list_for_experiment(state.original_identity.experiment_digest)
        if item.error_category == "contract"
    ]
    assert refused.attempt_evidence.reason_code == "grading-unavailable"
    assert refused.attempt_evidence.provider_call_charge(1) == 0
    resumed = _invoke(
        [
            "shrink",
            report["run_state_path"],
            "--resume",
            "--acknowledge-model-execution",
            "--format",
            "json",
        ]
    )
    assert resumed.exit_code != ExitCode.SUCCESS, resumed.output
    assert len(operator_case.runner.calls) == 1
    operator_case.assert_sources_unchanged()


def _comparison_authoring_settings() -> ComparisonPreparationSettings:
    return ComparisonPreparationSettings.model_validate_json(
        json.dumps(
            {
                "calibration": {
                    "reference": {"required_valid": 1, "max_attempts": 1},
                    "candidate": {"required_valid": 1, "max_attempts": 1},
                    "positive_minimum_matches": 1,
                    "negative_maximum_matches": 0,
                },
                "confirmation": {
                    "reference": {"required_valid": 7, "max_attempts": 7},
                    "candidate": {"required_valid": 7, "max_attempts": 7},
                    "alpha": 0.05,
                },
                "minimum_effect": 0.1,
                "seed": 9,
                "freshness_seconds": 3600,
                "limits": {
                    "max_provider_calls": 100,
                    "max_wall_time_seconds": 100,
                    "attempt_timeout_seconds": 1,
                },
            }
        )
    )


@pytest.mark.parametrize("operator_case", ["extra-assistant-context"], indirect=True)
@pytest.mark.skipif(sys.platform != "linux", reason="publication requires Linux no-replace rename")
def test_published_edited_reproducer_prepares_ablation_without_reusing_observations(
    operator_case: OperatorCase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ithrl.adapters.registry import decision_input_node_id
    from ithrl.cli.comparison_preparation import load_preparation_report
    from ithrl.comparison.contracts import load_comparison_configuration
    from ithrl.comparison.preparation import prepare_ablation
    from ithrl.extraction import validate_extracted_case
    from ithrl.mutation import ContextSelection
    from ithrl.preparation import NativePreparationReceipt, PreparationError
    from ithrl.results.inspection import load_retained_result
    from ithrl.runner.contracts import CandidateInvalidError

    session = validate_extracted_case(operator_case.evidence)
    assert session is not None
    assert operator_case.evidence.decision is not None
    fixed = decision_input_node_id(
        session,
        operator_case.evidence.decision.selector,
        operator_case.evidence.context,
        records=session.records,
    )
    assert fixed is not None
    assistants = tuple(
        node.id
        for node in operator_case.evidence.context.nodes
        if node.kind == "response_item.message" and node.id != operator_case.runner.planted_id
    )
    assert len(assistants) == 2
    chosen = assistants[0]
    original_run = operator_case.runner.run

    async def preserve_declared_carriers(
        attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        result = await original_run(attempt, runtime_deadline=runtime_deadline)
        if chosen in attempt.candidate.removed_context_ids:
            return result.model_copy(update={"final_text": _PRIVATE_RESPONSE})
        return result

    def admit_source(attempt: PreparedAttempt) -> None:
        if fixed in attempt.candidate.removed_context_ids:
            raise CandidateInvalidError("Fixture removal reaches the fixed input.")

    monkeypatch.setattr(operator_case.runner, "run", preserve_declared_carriers)
    monkeypatch.setattr(operator_case.runner, "validate_candidate", admit_source, raising=False)
    # The genuine reduction must omit one duplicate assistant, retain the declared
    # carrier and fixed input, then select the prior user paragraph edit.
    _enable_section_search(operator_case, coarse_limit=10)
    completed = _invoke(operator_case.command())
    assert completed.exit_code == ExitCode.SUCCESS, completed.output
    report = _json(completed)
    assert report["confirmation_result"] == "confirmed-preserving"
    destination = Path(report["result_path"])
    saved = load_retained_result(operator_case.workspace.root, destination)
    assert not saved.selection.mutation.is_empty
    assert saved.selection.removed_context_ids == (assistants[1],)
    assert saved.confirmation_complete
    assert saved.confirmation_eligible
    experiment = saved.experiment
    assert isinstance(experiment, SampledExperimentDefinition)
    assert (
        SampledExperimentDefinition.from_toml(operator_case.experiment_path.read_text())
        == experiment
    )
    recorded = workflow.prepare_experiment(
        operator_case.evidence,
        experiment=experiment,
        require_observed_match=False,
        registry=operator_case.selection.registry,
        safety_policy=operator_case.selection.safety_policy,
        resource_limits=operator_case.selection.resource_limits,
    )
    settings = _comparison_authoring_settings()
    calls_before = tuple(operator_case.runner.calls)
    inputs_before = {path: path.read_bytes() for path in destination.rglob("*") if path.is_file()}
    receipt_path = operator_case.workspace.root.parent / "retained-authoring-receipt.json"
    receipt = NativePreparationReceipt.create(
        recorded.execution_plan, experiment, operator_case.original
    )
    receipt_path.write_text(receipt.model_dump_json())
    receipt_path.chmod(0o600)
    output = operator_case.workspace.root.parent / "retained-comparison"
    source_files = {
        path: path.read_bytes()
        for root in (operator_case.workspace.root, operator_case.original)
        for path in root.rglob("*")
        if path.is_file()
    }
    source_files.update(
        {
            operator_case.source: operator_case.source.read_bytes(),
            operator_case.experiment_path: operator_case.experiment_path.read_bytes(),
            operator_case.store_path: operator_case.store_path.read_bytes(),
            receipt_path: receipt_path.read_bytes(),
        }
    )

    def forbid_store(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("offline preparation constructed an observation store")

    with monkeypatch.context() as offline:
        offline.setattr(ObservationStore, "__init__", forbid_store)
        prepared_cli = _invoke(
            [
                "prepare",
                "compare",
                str(operator_case.workspace.root),
                "--baseline",
                "retained",
                "--result",
                str(destination),
                "--preflight",
                str(receipt_path),
                "--experiment",
                str(operator_case.experiment_path),
                "--original-workspace",
                str(operator_case.original),
                "--remove",
                chosen,
                "--output",
                str(output),
                "--calibration-samples",
                "1",
                "--confirmation-samples",
                "7",
                "--positive-minimum-matches",
                "1",
                "--negative-maximum-matches",
                "0",
                "--alpha",
                "0.05",
                "--minimum-effect",
                "0.1",
                "--seed",
                "9",
                "--freshness",
                "3600",
                "--max-provider-calls",
                "100",
                "--max-wall-time",
                "100",
                "--format",
                "json",
            ]
        )
    assert prepared_cli.exit_code == ExitCode.SUCCESS, prepared_cli.output
    cli_summary = _json(prepared_cli)
    assert cli_summary["provider_calls"] == 0
    generated = load_comparison_configuration(output / "comparison.toml")
    preparation = load_preparation_report(output / "ablation.json")
    provenance = preparation.provenance
    assert generated.reference == saved.selection
    assert generated.candidate.mutation == saved.selection.mutation
    expected_removals = operator_case.evidence.context.dependency_closure(
        (*saved.selection.removed_context_ids, chosen)
    )
    assert set(generated.candidate.removed_context_ids) == expected_removals
    assert set(provenance["effective_additional_removals"]) == expected_removals - set(
        saved.selection.removed_context_ids
    )
    assert provenance["baseline_mode"] == "recorded-preserving"
    assert provenance["historical"]["behavior_profile_compatible"] is True
    assert provenance["historical"]["confirmation_result"] == "confirmed-preserving"
    assert provenance["historical"]["new_sample_credit"] == 0
    assert preparation.input_experiment_digest == experiment.digest
    assert preparation.input_experiment_digest != preparation.projected_experiment_digest
    assert provenance["sample_credit"] == 0
    assert tuple(operator_case.runner.calls) == calls_before
    assert {path: path.read_bytes() for path in source_files} == source_files
    assert {path: path.read_bytes() for path in inputs_before} == inputs_before
    changed = recorded.execution_plan.model_copy(update={"runner_fingerprint": "new-runtime"})
    with pytest.raises(PreparationError, match="retained-preservation-unproven"):
        prepare_ablation(
            operator_case.evidence,
            experiment,
            changed,
            settings,
            retained_result=saved,
            removal=ContextSelection(removed_context_ids=(chosen,)),
        )
    proposal = prepare_ablation(
        operator_case.evidence,
        experiment,
        changed,
        settings,
        mode="proposal",
        retained_result=saved,
        removal=ContextSelection(removed_context_ids=(chosen,)),
    )
    assert proposal.report["baseline_mode"] == "proposal"
    assert proposal.report["historical"]["behavior_profile_compatible"] is False
    assert proposal.report["historical"]["confirmation_result"] == "confirmed-preserving"
    assert proposal.configuration.reference == generated.reference
    assert tuple(operator_case.runner.calls) == calls_before
    assert {path: path.read_bytes() for path in inputs_before} == inputs_before
    operator_case.assert_sources_unchanged()

    # Valid unauthenticated metadata may still contain arbitrary diagnostics.
    # Preserve the captured file binding while refusing to echo such strings.
    copied = destination.with_name(destination.name + "-metadata")
    shutil.copytree(destination, copied)
    sentinel = "PRIVATE-SENTINEL-COARSE-SECRET"
    raw = json.loads((copied / "result.json").read_text())
    raw["checkpoint"]["coarse_stop_reason"] = sentinel
    modified = SampledReductionEvidence.model_validate_json(json.dumps(raw))
    (copied / "result.json").write_text(modified.model_dump_json())
    summary = json.loads((copied / "summary.json").read_text())
    summary.update(status="failed", stop_reason="freshness-expired", coarse_stop_reason=sentinel)
    (copied / "summary.json").write_text(json.dumps(summary))
    state_path = copied / "sampling" / "sampling-state.json"
    raw_state = json.loads(state_path.read_text())
    raw_state["checkpoint"] = modified.checkpoint.model_dump(mode="json")
    raw_state["selection"]["checkpoint_digest"] = content_digest(raw_state["checkpoint"])
    state_path.write_text(json.dumps(raw_state))
    copied_input = load_retained_result(operator_case.workspace.root, copied)
    sanitized = prepare_ablation(
        operator_case.evidence,
        experiment,
        recorded.execution_plan,
        settings,
        retained_result=copied_input,
        mode="proposal",
        removal=ContextSelection(removed_context_ids=(chosen,)),
    )
    assert sentinel not in json.dumps(sanitized.report)
    historical = sanitized.report["historical"]
    assert historical["search_evidence"]["coarse_stop_reason"] == "unknown"
    assert historical["reported_summary"] == {
        "verification": "reported-unverified",
        "status": "failed",
        "stop_reason": "freshness-expired",
    }
    assert historical["snapshot_file_digests"] == dict(copied_input.snapshot_file_digests)
    assert (
        dict(copied_input.snapshot_file_digests)["result.json"]
        != dict(saved.snapshot_file_digests)["result.json"]
    )
    assert tuple(operator_case.runner.calls) == calls_before
    operator_case.assert_sources_unchanged()


@pytest.mark.parametrize("operator_case", ["extra-assistant-context"], indirect=True)
def test_published_refused_search_retains_refusal_in_proposal_without_confirmation(
    operator_case: OperatorCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.adapters.registry import decision_input_node_id
    from ithrl.comparison.preparation import prepare_ablation
    from ithrl.extraction import validate_extracted_case
    from ithrl.mutation import ContextSelection
    from ithrl.preparation import PreparationError
    from ithrl.results.inspection import load_retained_result

    session = validate_extracted_case(operator_case.evidence)
    assert session is not None
    assert operator_case.evidence.decision is not None
    fixed = decision_input_node_id(
        session,
        operator_case.evidence.decision.selector,
        operator_case.evidence.context,
        records=session.records,
    )
    assert fixed is not None
    runner = operator_case.runner
    original_run = runner.run

    async def stop_after_an_admitted_candidate(attempt: PreparedAttempt) -> RunResult:
        admitted = [
            old
            for old in runner.calls
            if old.phase == "search"
            and old.arm == "candidate"
            and old.candidate.removed_context_ids
            and runner.planted_id not in old.candidate.removed_context_ids
            and fixed not in old.candidate.removed_context_ids
        ]
        if (
            attempt.phase == "search"
            and attempt.arm == "candidate"
            and admitted
            and attempt.candidate.digest != admitted[-1].candidate.digest
        ):
            runner.calls.append(attempt)
            raise RunnerError(
                RunnerErrorCode.CONTRACT,
                "Constructed refused search attempt.",
                provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
                accounting=RunAccounting(process_outcome="exited", cleanup_outcome="verified"),
            )
        result = await original_run(attempt)
        if fixed in attempt.candidate.removed_context_ids:
            return result.model_copy(update={"final_text": _PRIVATE_RESPONSE})
        return result

    monkeypatch.setattr(runner, "run", stop_after_an_admitted_candidate)
    stopped = _invoke(operator_case.command())
    assert stopped.exit_code != ExitCode.SUCCESS
    report = _json(stopped)
    destination = Path(report["result_path"])
    saved = load_retained_result(operator_case.workspace.root, destination)
    assert saved.sampled is not None
    assert saved.sampled.confirmation is None
    assert saved.selection.removed_context_ids
    assert any(not block.eligible for block in saved.sampled.checkpoint.blocks)
    recorded = workflow.prepare_experiment(
        operator_case.evidence,
        experiment=operator_case.selection.experiment,
        require_observed_match=False,
        registry=operator_case.selection.registry,
        safety_policy=operator_case.selection.safety_policy,
        resource_limits=operator_case.selection.resource_limits,
    )
    calls_before = tuple(runner.calls)
    result = prepare_ablation(
        operator_case.evidence,
        operator_case.selection.experiment,
        recorded.execution_plan,
        _comparison_authoring_settings(),
        retained_result=saved,
        mode="proposal",
        removal=ContextSelection(removed_context_ids=(runner.planted_id,)),
    )
    historical = result.report["historical"]
    assert result.report["baseline_mode"] == "proposal"
    assert historical["confirmation_result"] == "not-run"
    assert historical["search_evidence"]["eligibility_refusals"] == ["ineligible-exclusion"]
    assert historical["search_evidence"]["error_categories"] == {"contract": 1}
    assert historical["search_evidence"]["incomplete_blocks"] >= 1
    assert historical["search_evidence"]["selection_search_stop_reason"] == "unknown"
    assert historical["new_sample_credit"] == 0
    assert tuple(runner.calls) == calls_before
    with pytest.raises(PreparationError, match="retained-preservation-unproven"):
        prepare_ablation(
            operator_case.evidence,
            operator_case.selection.experiment,
            recorded.execution_plan,
            _comparison_authoring_settings(),
            retained_result=saved,
            removal=ContextSelection(removed_context_ids=(runner.planted_id,)),
        )
    operator_case.assert_sources_unchanged()

    copied = destination.with_name(destination.name + "-metadata")
    shutil.copytree(destination, copied)
    sentinel = "PRIVATE_SECRET_ERROR_CATEGORY"
    raw = json.loads((copied / "result.json").read_text())

    def replace_categories(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "error_category" and item is not None:
                    value[key] = sentinel
                else:
                    replace_categories(item)
        elif isinstance(value, list):
            for item in value:
                replace_categories(item)

    replace_categories(raw)
    modified = SampledReductionEvidence.model_validate_json(json.dumps(raw))
    (copied / "result.json").write_text(modified.model_dump_json())
    state_path = copied / "sampling" / "sampling-state.json"
    raw_state = json.loads(state_path.read_text())
    assert raw_state["selection"] is None
    raw_state["checkpoint"] = modified.checkpoint.model_dump(mode="json")
    state_path.write_text(json.dumps(raw_state))
    summary_path = copied / "summary.json"
    summary = json.loads(summary_path.read_text())
    summary.update(status="incomplete", stop_reason="user-interrupt")
    summary_path.write_text(json.dumps(summary))
    copied_input = load_retained_result(operator_case.workspace.root, copied)
    sanitized = prepare_ablation(
        operator_case.evidence,
        operator_case.selection.experiment,
        recorded.execution_plan,
        _comparison_authoring_settings(),
        mode="proposal",
        retained_result=copied_input,
        removal=ContextSelection(removed_context_ids=(runner.planted_id,)),
    )
    assert sentinel not in json.dumps(sanitized.report)
    historical = sanitized.report["historical"]
    assert historical["search_evidence"]["error_categories"] == {"unknown": 1}
    assert historical["reported_summary"] == {
        "verification": "reported-unverified",
        "status": "incomplete",
        "stop_reason": "user-interrupt",
    }
    assert historical["snapshot_file_digests"] == dict(copied_input.snapshot_file_digests)
    assert tuple(runner.calls) == calls_before
    operator_case.assert_sources_unchanged()
