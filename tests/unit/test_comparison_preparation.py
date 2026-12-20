"""Offline ablation binds exact interventions without constructing a native runner."""

from __future__ import annotations

import copy
import json
import socket
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaseEvidence
from ithrl.comparison import preparation
from ithrl.comparison.engine import bind_comparison, prepare_comparison
from ithrl.comparison.preparation import ComparisonPreparationSettings, prepare_ablation
from ithrl.context import content_digest
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    ExperimentDefinition,
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledConfirmationPhase,
    SampledExperimentDefinition,
    SampledReductionPlan,
    SampledSearchPhase,
    SamplingArmTarget,
    StructuralOracleConfig,
    UnavailableRunnerConfig,
    parse_experiment_toml,
)
from ithrl.mutation import ContextSelection, TextAppend, TextMutation
from ithrl.observations import SamplingBudgetAllowance
from ithrl.preparation import PreparationError
from ithrl.reduce import SampledReductionCheckpoint
from ithrl.results import SampledReductionEvidence
from ithrl.results.inspection import RetainedResult
from ithrl.run_state import SampledRunState, SamplingBudgetApproval
from ithrl.runner import prepare_candidate
from ithrl.synthetic import extract_inference
from ithrl.text_sections import TextSectionRemoval
from ithrl.workflow import PreparedExperiment, prepare_experiment

_TEXT = "KEEP\n\nOLD\n\nNEW\n\nEND"


@pytest.fixture
def recorded(tmp_path: Path) -> tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]]:
    trace: dict[str, Any] = {
        "schema_version": 1,
        "trace_schema": "ithrl.synthetic.v1",
        "inferences": [
            {
                "inference_call_id": "ablation",
                "captured_at": "2026-11-28T00:00:00+00:00",
                "provider": "fake",
                "endpoint": "local",
                "request": {
                    "model": "fake-deterministic-v1",
                    "input": [
                        {"role": "user", "content": _TEXT},
                        {"role": "user", "content": "OMIT"},
                        {
                            "type": "function_call",
                            "name": "lookup",
                            "call_id": "c",
                            "arguments": "{}",
                        },
                        {"type": "function_call_output", "call_id": "c", "output": "GROUP"},
                        {"role": "user", "content": "TRIGGER"},
                    ],
                    "tools": [{"type": "function", "name": "observe", "parameters": {}}],
                },
                "response": {
                    "model_returned": "fake-deterministic-v1",
                    "tool_calls": [{"name": "observe", "arguments": {}}],
                },
                "fake_behavior": {"tool_name": "observe", "required_markers": [_TEXT]},
            }
        ],
    }
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(trace))
    evidence = extract_inference(
        path, inference_call_id="ablation", case_path=tmp_path / "case"
    ).load()
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(text_equals="BLUE"),
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(required_markers=("KEEP",), final_text="BLUE"),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    return evidence, prepared, {node.path: node.id for node in evidence.context.nodes}


def settings(**updates: Any) -> ComparisonPreparationSettings:
    value = {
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
            "max_provider_calls": 0,
            "max_wall_time_seconds": 100,
            "attempt_timeout_seconds": 1,
        },
    }
    value.update(updates)
    return ComparisonPreparationSettings.model_validate_json(json.dumps(value))


@pytest.mark.parametrize("schema_version", [True, False, 1.0, "1", 0, 2])
def test_preparation_settings_require_an_exact_integer_schema_tag(schema_version: object) -> None:
    payload = {**settings().model_dump(mode="json"), "schema_version": schema_version}
    with pytest.raises(ValidationError, match="schema_version must be integer 1"):
        ComparisonPreparationSettings.model_validate_json(json.dumps(payload))


def test_preparation_settings_preserve_integer_and_default_schema_tags() -> None:
    explicit = settings(schema_version=1)
    assert explicit == settings()
    assert type(explicit.schema_version) is int


def test_preparation_settings_parse_toml_and_hide_invalid_input() -> None:
    import tomli_w

    document = tomli_w.dumps(settings().model_dump(mode="json"))
    assert ComparisonPreparationSettings.from_toml(document) == settings()
    for invalid in ('seed = "PRIVATE-SECRET"', "[PRIVATE-SECRET", document + "\nextra = true"):
        with pytest.raises(PreparationError) as error:
            ComparisonPreparationSettings.from_toml(invalid)
        assert error.value.code == "invalid-comparison-preparation-settings"
        assert "PRIVATE-SECRET" not in str(error.value)


def test_unavailable_runner_is_refused_before_recorded_resolution(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, _, _ = recorded
    source = parse_experiment_toml(evidence.default_experiment)
    assert isinstance(source, ExperimentDefinition)
    experiment = ExperimentDefinition.model_validate(
        {
            **source.model_dump(),
            "runner": UnavailableRunnerConfig(harness="unsupported-harness"),
        }
    )

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unavailable runner reached resolution")

    monkeypatch.setattr(preparation, "resolve_execution_plan", forbidden)
    with pytest.raises(PreparationError, match="comparison-runner-unavailable"):
        preparation.project_comparison_experiment(experiment)


def test_preparation_refuses_input_token_ceiling_and_unknown_baseline_mode(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, original, nodes = recorded
    report = preparation.resolve_execution_plan(
        original.execution_plan.capability.model_copy(
            update={"input_token_limit_enforcement": "pre-dispatch"}
        ),
        original.experiment,
        evidence=evidence,
        runner_fingerprint=original.execution_plan.runner_fingerprint,
        safety_policy=original.safety_policy,
        resource_limits=ResourceLimits(max_wall_time_seconds=1, max_input_tokens=1000),
    )
    assert report.ready
    assert report.plan is not None
    removal = ContextSelection(removed_context_ids=(nodes["/input/1"],))
    with pytest.raises(PreparationError, match="comparison-input-token-limit-unrepresentable"):
        prepare_ablation(evidence, original.experiment, report.plan, settings(), removal=removal)
    with pytest.raises(PreparationError, match="invalid-retained-mode"):
        prepare_ablation(
            evidence,
            original.experiment,
            original.execution_plan,
            settings(),
            removal=removal,
            mode="PRIVATE-SECRET",  # ty: ignore[invalid-argument-type]
        )


@pytest.mark.parametrize("mode", ["recorded-preserving", "proposal"])
@pytest.mark.parametrize("saved_call_cap", [0, 1])
def test_retained_call_bound_must_match_reconstructed_capability_in_both_modes(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
    unfinished_retained: tuple[RetainedResult, PreparedExperiment],
    mode: preparation.BaselineMode,
    saved_call_cap: int,
) -> None:
    evidence, _, nodes = recorded
    retained, prepared = unfinished_retained
    assert retained.sampled is not None
    checkpoint = retained.sampled.checkpoint
    now = datetime(2026, 11, 28, tzinfo=UTC)
    state = SampledRunState(
        run_id="retained-call-bound",
        source_case="/private/case",
        observation_store="/private/observations.sqlite",
        started_at=now,
        original_identity=prepared.identity,
        original_candidate_digest=checkpoint.original_candidate_digest,
        provider_calls_per_attempt=saved_call_cap,
        approvals=(
            SamplingBudgetApproval(
                approval_id="initial",
                approved_at=now,
                allowance=SamplingBudgetAllowance(
                    run_id="retained-call-bound",
                    max_provider_calls=100,
                    max_wall_time_seconds=100,
                    max_candidate_comparisons=10,
                    confirmation_provider_calls=0,
                    confirmation_runner_seconds=2,
                ),
            ),
        ),
        checkpoint=checkpoint,
    )
    retained = replace(retained, sampled_state=state)
    expected = (
        "retained-provider-call-bound-mismatch"
        if saved_call_cap
        else "retained-preservation-unproven"
        if mode == "recorded-preserving"
        else "retained-baseline-is-full-original"
    )
    with pytest.raises(PreparationError, match=expected):
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan,
            settings(),
            removal=ContextSelection(removed_context_ids=(nodes["/input/1"],)),
            retained_result=retained,
            mode=mode,
        )


@pytest.fixture
def unfinished_retained(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> tuple[RetainedResult, PreparedExperiment]:
    evidence, original, _ = recorded
    arm = SamplingArmTarget(required_valid=1, max_attempts=1)
    reduction = SampledReductionPlan(
        search=SampledSearchPhase(original=arm, candidate=arm),
        confirmation=SampledConfirmationPhase(
            original=arm, candidate=arm, one_sided_confidence=0.95
        ),
        margin=0.2,
        freshness_seconds=60,
    )
    experiment = SampledExperimentDefinition.model_validate(
        {**original.experiment.model_dump(), "reduction": reduction}
    )
    prepared = prepare_experiment(
        evidence,
        experiment=experiment,
        # A resource limit is a ceiling and need not equal the capability's cost (zero).
        resource_limits=ResourceLimits(max_provider_calls=2, max_wall_time_seconds=1),
    )
    candidate = prepare_candidate(evidence, prepared.execution_plan)
    checkpoint = SampledReductionCheckpoint(
        reduction=reduction,
        original_identity=prepared.identity,
        original_candidate_digest=candidate.digest,
        best_candidate_digest=candidate.digest,
        removed_context_ids=(),
    )
    return (
        RetainedResult(
            evidence=evidence,
            experiment=experiment,
            retained_ids=candidate.retained_context_ids,
            execution_metadata=prepared.execution_plan.inspection_metadata,
            sampled=SampledReductionEvidence(
                checkpoint=checkpoint,
                search_result="search-incomplete",
                selected_candidate_digest=candidate.digest,
                selected_at=datetime(2026, 11, 28, tzinfo=UTC),
            ),
        ),
        prepared,
    )


def test_unfinished_retained_evidence_is_compatible_but_supplies_no_new_samples(
    unfinished_retained: tuple[RetainedResult, PreparedExperiment],
) -> None:
    retained, prepared = unfinished_retained
    compatible = preparation._compatible_retained(
        retained.evidence, retained, prepared.experiment, prepared.execution_plan
    )
    assert compatible
    report = preparation._historical_report(retained, compatible)
    assert report["new_sample_credit"] == 0
    assert report["confirmation_result"] == "not-run"
    assert report["confirmation_complete"] is False
    assert report["search_evidence"]["selection_search_stop_reason"] == "unknown"
    assert report["search_evidence"]["error_categories"] == {}
    assert report["reported_summary"]["verification"] == "reported-unverified"


@pytest.mark.parametrize("changed", ["target", "resource-limits"])
def test_retained_behavior_compatibility_is_reconstructed_from_recorded_facts(
    unfinished_retained: tuple[RetainedResult, PreparedExperiment], changed: str
) -> None:
    retained, prepared = unfinished_retained
    assert preparation._compatible_retained(
        retained.evidence, retained, prepared.experiment, prepared.execution_plan
    )
    experiment = prepared.experiment
    limits = prepared.resource_limits
    if changed == "target":
        experiment = SampledExperimentDefinition.model_validate(
            {**experiment.model_dump(), "target": FinalResponseTarget(text_contains="BLUE")}
        )
    else:
        limits = limits.model_copy(update={"max_wall_time_seconds": 2})
    report = preparation.resolve_execution_plan(
        prepared.execution_plan.capability,
        experiment,
        evidence=retained.evidence,
        runner_fingerprint=prepared.execution_plan.runner_fingerprint,
        safety_policy=prepared.safety_policy,
        resource_limits=limits,
    )
    assert report.ready
    assert report.plan is not None
    assert not preparation._compatible_retained(
        retained.evidence, retained, experiment, report.plan
    )
    assert preparation._historical_report(retained, False)["new_sample_credit"] == 0


def test_retained_input_requires_the_same_case_and_an_ungraded_experiment(
    unfinished_retained: tuple[RetainedResult, PreparedExperiment], tmp_path: Path
) -> None:
    retained, prepared = unfinished_retained
    other = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "other",
    ).load()
    with pytest.raises(PreparationError, match="retained-case-mismatch"):
        preparation._compatible_retained(
            other, retained, prepared.experiment, prepared.execution_plan
        )
    graded = retained.experiment.model_copy(update={"grading": object()})
    with pytest.raises(PreparationError, match="graded-retained-input-unsupported"):
        preparation._compatible_retained(
            retained.evidence,
            replace(retained, experiment=graded),
            prepared.experiment,
            prepared.execution_plan,
        )


def test_deterministic_history_supplies_no_sampled_evidence(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]], tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from ithrl.cli import app
    from ithrl.results.inspection import load_retained_result

    evidence, prepared, _ = recorded
    case = tmp_path / "case"
    result = CliRunner().invoke(app, ["shrink", str(case), "--format", "json"])
    assert result.exit_code == 0, result.output
    retained = load_retained_result(case, Path(json.loads(result.stdout)["result_path"]))
    old = retained.experiment.model_copy(
        update={"runner": UnavailableRunnerConfig(harness="unsupported-harness")}
    )
    retained = replace(retained, experiment=old)
    compatible = preparation._compatible_retained(
        evidence, retained, prepared.experiment, prepared.execution_plan
    )
    assert not compatible
    report = preparation._historical_report(retained, compatible)
    assert report["kind"] == "reduction"
    assert report["new_sample_credit"] == 0
    assert "search_evidence" not in report
    assert "preservation_policy" not in report


def test_retained_result_and_explicit_baseline_are_mutually_exclusive(
    unfinished_retained: tuple[RetainedResult, PreparedExperiment],
) -> None:
    retained, prepared = unfinished_retained
    with pytest.raises(PreparationError, match="conflicting-baseline-inputs"):
        prepare_ablation(
            retained.evidence,
            prepared.experiment,
            prepared.execution_plan,
            settings(),
            baseline=ContextSelection(),
            retained_result=retained,
            removal=ContextSelection(),
        )


def test_offline_binding_preserves_recorded_experiment_and_closes_group(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, prepared, nodes = recorded
    before = evidence.digest, content_digest(evidence.request)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("offline authoring crossed a runtime boundary")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    result = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        settings(),
        removal=ContextSelection(removed_context_ids=(nodes["/input/2"],)),
    )
    assert result.experiment == prepared.experiment
    assert result.projected_experiment.calibration.required_valid == 1
    assert result.projected_experiment.digest != result.experiment.digest
    assert result.execution_plan.digest != prepared.execution_plan.digest
    assert result.binding.reference.removed_context_ids == ()
    assert set(result.binding.candidate.removed_context_ids) == {
        nodes["/input/2"],
        nodes["/input/3"],
    }
    assert set(result.report["effective_additional_removals"]) == {
        nodes["/input/2"],
        nodes["/input/3"],
    }
    assert result.report["sample_credit"] == 0
    assert result.report["execution_authorized"] is False
    assert result.budget.planned_provider_calls == 0
    assert (evidence.digest, content_digest(evidence.request)) == before
    # Existing executable preparation uses exactly the same structural binding.
    projected = prepare_experiment(
        evidence, experiment=result.projected_experiment, resource_limits=prepared.resource_limits
    )
    assert prepare_comparison(evidence, projected, result.configuration).binding == result.binding


def test_retained_paragraph_survives_new_group_and_same_field_union(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, prepared, nodes = recorded
    catalog = next(c for c in evidence.text_sections() if c.context_id == nodes["/input/0"])
    baseline = ContextSelection(
        removed_context_ids=(nodes["/input/1"],),
        mutation=TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),)),
    )
    result = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        settings(),
        baseline=baseline,
        mode="proposal",
        removal=ContextSelection(removed_context_ids=(nodes["/input/2"],)),
    )
    expected: dict[str, Any] = copy.deepcopy(evidence.request)
    del expected["input"][1]
    expected["input"][0]["content"] = "KEEP\n\nNEW\n\nEND"
    reference = result.binding.reference
    assert (
        evidence.materialize(reference.removed_context_ids, mutation=reference.mutation) == expected
    )
    del expected["input"][1:3]
    candidate = result.binding.candidate
    assert (
        evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation) == expected
    )
    union = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        settings(),
        baseline=baseline,
        mode="proposal",
        removal=ContextSelection(
            mutation=TextMutation(edits=(catalog.removal((catalog.sections[2].id,)),))
        ),
    )
    assert union.configuration.reference == baseline
    edit = union.configuration.candidate.mutation.edits[0]
    assert isinstance(edit, TextSectionRemoval)
    assert edit.section_ids == (catalog.sections[1].id, catalog.sections[2].id)
    assert union.configuration.candidate.removed_context_ids == baseline.removed_context_ids


@pytest.mark.parametrize(
    "failure",
    [
        "no-op",
        "fixed",
        "foreign",
        "repeat-record",
        "repeat-section",
        "delete-edited",
        "append",
        "retained-append",
        "different-fields",
    ],
)
def test_invalid_interventions_refuse_with_content_safe_codes(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]], failure: str
) -> None:
    evidence, prepared, nodes = recorded
    catalogs = {c.context_id: c for c in evidence.text_sections()}
    catalog = catalogs[nodes["/input/0"]]
    baseline = None
    removal = ContextSelection()
    if failure in {"fixed", "foreign"}:
        removal = ContextSelection(
            removed_context_ids=(nodes["/input/4"] if failure == "fixed" else "PRIVATE-FOREIGN-ID",)
        )
    elif failure == "repeat-record":
        baseline = removal = ContextSelection(removed_context_ids=(nodes["/input/1"],))
    elif failure in {"repeat-section", "delete-edited", "different-fields"}:
        baseline = ContextSelection(
            mutation=TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),))
        )
        if failure == "repeat-section":
            removal = baseline
        elif failure == "delete-edited":
            removal = ContextSelection(removed_context_ids=(nodes["/input/0"],))
        else:
            other = catalogs[nodes["/input/1"]]
            removal = ContextSelection(
                mutation=TextMutation(edits=(other.removal((other.sections[0].id,)),))
            )
    elif failure in {"append", "retained-append"}:
        append = TextAppend(
            context_id=nodes["/input/0"],
            content_index=0,
            original_text_digest=catalog.original_text_digest,
            text="PRIVATE-APPENDED-TEXT",
        )
        removal = ContextSelection(mutation=TextMutation(edits=(append,)))
        if failure == "retained-append":
            baseline, removal = removal, ContextSelection(removed_context_ids=(nodes["/input/1"],))
    with pytest.raises(PreparationError) as error:
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan,
            settings(),
            baseline=baseline,
            removal=removal,
            mode="proposal" if baseline else "recorded-preserving",
        )
    assert "PRIVATE" not in str(error.value)
    assert "PRIVATE" not in repr(error.value)


def test_explicit_selection_requires_proposal_and_nonfull_reference(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, prepared, nodes = recorded
    removal = ContextSelection(removed_context_ids=(nodes["/input/2"],))
    with pytest.raises(PreparationError, match="explicit-selection-requires-proposal-mode"):
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan,
            settings(),
            baseline=ContextSelection(removed_context_ids=(nodes["/input/1"],)),
            removal=removal,
        )
    with pytest.raises(PreparationError, match="retained-baseline-is-full-original"):
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan,
            settings(),
            baseline=ContextSelection(),
            mode="proposal",
            removal=removal,
        )


@pytest.mark.parametrize("source", ["experiment", "plan"])
def test_grading_is_refused_before_resolving_or_probing(
    source: str,
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, prepared, nodes = recorded

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("graded input reached execution resolution")

    monkeypatch.setattr(preparation, "resolve_execution_plan", forbidden)
    experiment, plan = prepared.experiment, prepared.execution_plan
    if source == "experiment":
        experiment = experiment.model_copy(update={"grading": object()})
    else:
        plan = plan.model_copy(update={"grading": object()})
    with pytest.raises(PreparationError, match="graded-comparison-preparation-unsupported"):
        prepare_ablation(
            evidence,
            experiment,
            plan,
            settings(),
            removal=ContextSelection(removed_context_ids=(nodes["/input/2"],)),
        )


def test_source_identity_and_budget_refuse_before_preparation(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, prepared, nodes = recorded
    removal = ContextSelection(removed_context_ids=(nodes["/input/2"],))
    with pytest.raises(PreparationError, match="recorded-experiment-mismatch"):
        prepare_ablation(
            evidence,
            prepared.experiment,
            prepared.execution_plan.model_copy(update={"case_digest": "a" * 64}),
            settings(),
            removal=removal,
        )
    small = settings(
        limits={"max_provider_calls": 0, "max_wall_time_seconds": 5, "attempt_timeout_seconds": 1}
    )
    with pytest.raises(PreparationError, match="wall-time-budget"):
        prepare_ablation(
            evidence, prepared.experiment, prepared.execution_plan, small, removal=removal
        )


def test_structural_bind_rejects_plan_from_different_experiment(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, prepared, nodes = recorded
    result = prepare_ablation(
        evidence,
        prepared.experiment,
        prepared.execution_plan,
        settings(),
        removal=ContextSelection(removed_context_ids=(nodes["/input/2"],)),
    )
    with pytest.raises(ValueError, match="source experiment"):
        bind_comparison(
            evidence, result.projected_experiment, prepared.execution_plan, result.configuration
        )


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("common_removal", [False, True])
def test_native_text_span_binds_without_native_runtime(
    tmp_path: Path, harness: str, common_removal: bool
) -> None:
    from typing import Literal, cast

    from native_support.comparison import _tool_output_text_fixture

    fixture = _tool_output_text_fixture(
        tmp_path, harness=cast(Literal["codex", "copilot"], harness), common_removal=common_removal
    )
    baseline = fixture.configuration.reference if common_removal else None
    result = prepare_ablation(
        fixture.evidence,
        fixture.prepared.experiment,
        fixture.prepared.execution_plan,
        settings(),
        baseline=baseline,
        mode="proposal" if common_removal else "recorded-preserving",
        removal=ContextSelection(mutation=fixture.configuration.candidate.mutation),
    )
    assert result.binding.reference == fixture.admission.binding.reference
    assert result.binding.candidate == fixture.admission.binding.candidate
    assert fixture.runner.attempts == []
    assert result.report["readiness"] == "structurally-prepared; native-admission-unchecked"


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_recorded_native_facts_preserve_absent_overrides(
    tmp_path: Path, harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Literal, cast

    from ithrl.execution import SafetyPolicy, resolve_execution_plan
    from ithrl.experiment import NativeRunnerConfig, parse_experiment_toml
    from native_support import codex, copilot

    if harness == "codex":
        _, evidence = codex._case(tmp_path, context_sensitive=True)
        capability = copilot._capability("final-response").model_copy(
            update={
                "runner_type": "codex",
                "harness": "codex",
                "source_schema": "codex-rollout-jsonl",
                "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
                "provider_calls_per_attempt": 3,
            }
        )
    else:
        _, _, evidence = copilot._case(tmp_path, "final-response", context_sensitive=True)
        capability = copilot._capability("final-response")
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type=cast(Literal["codex", "copilot"], harness),
            required_capability_digest=capability.digest,
        ),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="constructed-recorded-native-facts",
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
    chosen = evidence.editable_text()[0].context_id

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("recorded-fact preparation started a native process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    result = prepare_ablation(
        evidence,
        experiment,
        report.plan,
        settings(
            limits={
                "max_provider_calls": 500,
                "max_wall_time_seconds": 7200,
                "attempt_timeout_seconds": 120,
            }
        ),
        removal=ContextSelection(removed_context_ids=(chosen,)),
    )
    assert isinstance(result.experiment.runner, NativeRunnerConfig)
    assert result.experiment.runner.model is None
    assert result.projected_experiment.runner == experiment.runner
    assert result.configuration.model is None
    assert result.configuration.provider is None
    assert result.configuration.reasoning_effort is None
    assert result.report["resolved_execution"]["model_requested"] == report.plan.model_requested
    assert (
        result.report["required_detection"]["max_provider_calls_per_attempt"]
        == capability.provider_calls_per_attempt
    )


def test_oracle_prerequisite_failure_never_echoes_private_identifiers(
    recorded: tuple[CaseEvidence, PreparedExperiment, dict[str | None, str]],
) -> None:
    evidence, prepared, nodes = recorded
    private_id = "PRIVATE-SECRET-ORACLE-ID"
    experiment = prepared.experiment.model_copy(
        update={"oracle": StructuralOracleConfig(protected_context_ids=(private_id,))}
    )
    with pytest.raises(PreparationError) as error:
        prepare_ablation(
            evidence,
            experiment,
            prepared.execution_plan,
            settings(),
            removal=ContextSelection(removed_context_ids=(nodes["/input/2"],)),
        )
    assert error.value.code == "comparison-preparation-contract-mismatch"
    assert private_id not in str(error.value)
    assert private_id not in repr(error.value)


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_validated_profile_can_prepare_a_historically_nonmatching_target(
    tmp_path: Path, harness: str
) -> None:
    from typing import Literal, cast

    from ithrl.behavior import ShellActionTarget, evaluate_target
    from ithrl.cli.comparison_session import ComparisonProfile
    from ithrl.execution import resolve_execution_plan
    from native_support.comparison import _tool_output_text_fixture

    fixture = _tool_output_text_fixture(
        tmp_path, harness=cast(Literal["codex", "copilot"], harness)
    )
    assert fixture.evidence.decision is not None
    target = (
        FinalResponseTarget(text_equals="Prospective not captured response.")
        if harness == "codex"
        else ShellActionTarget(tool_name_equals="bash", command_equals="prospective-not-captured")
    )
    assert not evaluate_target(target, fixture.evidence.decision.observation)
    assert isinstance(fixture.prepared.experiment, SampledExperimentDefinition)
    experiment = fixture.prepared.experiment.model_copy(update={"target": target})
    old = fixture.prepared.execution_plan
    report = resolve_execution_plan(
        old.capability,
        experiment,
        evidence=fixture.evidence,
        runner_fingerprint=old.runner_fingerprint,
        safety_policy=old.safety_policy,
        resource_limits=old.resource_limits,
    )
    assert report.ready
    assert report.plan is not None
    plan = report.plan
    binding = bind_comparison(fixture.evidence, experiment, plan, fixture.configuration)
    profile = ComparisonProfile(
        case_path=tmp_path / "case",
        original_workspace=None,
        configuration=fixture.configuration,
        experiment=experiment,
        execution_plan=plan,
        binding=binding,
        identity=fixture.prepared.identity.model_copy(
            update={
                "experiment_digest": experiment.digest,
                "target_digest": target.digest,
                "execution_plan_digest": plan.digest,
            }
        ),
    )
    profile = ComparisonProfile.model_validate_json(profile.model_dump_json())
    result = prepare_ablation(
        fixture.evidence,
        profile.experiment,
        profile.execution_plan,
        settings(),
        removal=ContextSelection(mutation=fixture.configuration.candidate.mutation),
    )
    assert result.experiment.target == target
    assert result.configuration.candidate.mutation == fixture.configuration.candidate.mutation
    assert fixture.runner.attempts == []


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("indirect", [False, True])
def test_adapter_fixed_input_is_protected_directly_and_through_closure(
    tmp_path: Path, harness: str, indirect: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Literal, cast

    from ithrl.adapters import registry
    from ithrl.comparison.contracts import ComparisonConfiguration
    from ithrl.extraction import validate_extracted_case
    from native_support.comparison import _tool_output_text_fixture

    fixture = _tool_output_text_fixture(
        tmp_path, harness=cast(Literal["codex", "copilot"], harness)
    )
    evidence = fixture.evidence
    session = validate_extracted_case(evidence)
    assert session is not None
    assert evidence.decision is not None
    trigger = registry.decision_input_node_id(
        session, evidence.decision.selector, evidence.context, records=session.records
    )
    assert trigger is not None
    requested = trigger
    if indirect:
        # Current user triggers have no prerequisites. This inert adapter fixture
        # declares a dependent result as fixed, exercising the closure guarantee.
        dependent = next(
            node for node in evidence.context.nodes if node.mutable and node.depends_on
        )

        def fixed_dependent(*args: Any, **kwargs: Any) -> str:
            return dependent.id

        monkeypatch.setattr(registry, "decision_input_node_id", fixed_dependent)
        trigger = dependent.id
        requested = dependent.depends_on[0]
    assert trigger in evidence.context.dependency_closure((requested,))
    configuration = ComparisonConfiguration.model_validate(
        {
            **fixture.configuration.model_dump(),
            "reference": ContextSelection(),
            "candidate": ContextSelection(removed_context_ids=(requested,)),
        }
    )
    assert isinstance(fixture.prepared.experiment, SampledExperimentDefinition)
    with pytest.raises(ValueError, match="fixed decision input"):
        bind_comparison(
            evidence, fixture.prepared.experiment, fixture.prepared.execution_plan, configuration
        )
    with pytest.raises(PreparationError, match="comparison-preparation-contract-mismatch"):
        prepare_ablation(
            evidence,
            fixture.prepared.experiment,
            fixture.prepared.execution_plan,
            settings(),
            removal=ContextSelection(removed_context_ids=(requested,)),
        )
    assert fixture.runner.attempts == []
