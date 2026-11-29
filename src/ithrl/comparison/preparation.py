"""Author exact comparison pairs from recorded execution facts without native work."""

from __future__ import annotations

import json
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ithrl.case import CaseEvidence
from ithrl.comparison.contracts import (
    BoundComparison,
    ComparisonCalibration,
    ComparisonConfiguration,
    ComparisonConfirmation,
    ComparisonLimits,
)
from ithrl.comparison.contracts import (
    project_comparison_experiment as _project_comparison_experiment,
)
from ithrl.comparison.engine import (
    ComparisonBudgetBounds,
    bind_comparison,
    comparison_budget_bounds,
    comparison_budget_refusal,
)
from ithrl.context import content_digest
from ithrl.execution import ResolvedExecutionPlan, resolve_execution_plan
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.experiment import (
    MAX_SAMPLING_FRESHNESS_SECONDS,
    AnyExperimentDefinition,
    NativeRunnerConfig,
    SampledExperimentDefinition,
    SamplingEligibilityPolicy,
    UnavailableRunnerConfig,
)
from ithrl.extraction import validate_experiment_target, validate_extracted_case
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.preparation import PreparationError
from ithrl.reduce import SampledInvalidCandidateTrial
from ithrl.results.inspection import RetainedResult
from ithrl.runner import prepare_candidate
from ithrl.runner.contracts import RunnerErrorCode
from ithrl.text_sections import TextSectionRemoval
from ithrl.tool_output_text import ToolOutputTextSpanRemoval
from ithrl.workflow import OraclePrerequisiteError, validate_oracle_prerequisites

type BaselineMode = Literal["recorded-preserving", "proposal"]

_SEARCH_STOP_REASONS = frozenset(
    {
        "candidate-limit",
        "trial-limit",
        "provider-call-budget",
        "wall-time-budget",
        "freshness-budget",
        "attempt-limit",
        "wall-time-exhausted",
        "no-retained-fields",
    }
)
_ERROR_CATEGORIES = frozenset(code.value for code in RunnerErrorCode) | {"grading-error"}


class ComparisonPreparationSettings(BaseModel):
    """Explicit prospective settings, independent of source selections and native choices."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    schema_version: Literal[1] = 1
    kind: Literal["comparison-preparation"] = "comparison-preparation"
    objective: Literal["repair", "degradation"] = "degradation"
    calibration: ComparisonCalibration
    confirmation: ComparisonConfirmation
    minimum_effect: Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)]
    seed: Annotated[int, Field(ge=0, le=2**64 - 1)]
    eligibility_policy: SamplingEligibilityPolicy = "independent-safe-preaccept-only"
    freshness_seconds: Annotated[int, Field(ge=1, le=MAX_SAMPLING_FRESHNESS_SECONDS)]
    limits: ComparisonLimits

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_schema_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version must be integer 1")
        return value

    @classmethod
    def from_toml(cls, source: str) -> ComparisonPreparationSettings:
        """Read settings without accepting caller-authored arms, targets or native bindings."""

        try:
            return cls.model_validate_json(json.dumps(tomllib.loads(source)))
        except (TypeError, ValueError):
            raise PreparationError("invalid-comparison-preparation-settings") from None


@dataclass(frozen=True, slots=True, repr=False)
class PreparedAblation:
    """Structurally prepared pair; current native admission remains unchecked."""

    experiment: AnyExperimentDefinition
    projected_experiment: SampledExperimentDefinition
    execution_plan: ResolvedExecutionPlan
    configuration: ComparisonConfiguration
    binding: BoundComparison
    budget: ComparisonBudgetBounds
    report: dict[str, Any] = field(repr=False)


def project_comparison_experiment(
    experiment: AnyExperimentDefinition,
) -> SampledExperimentDefinition:
    """Use the existing compare projection, refusing grading before any resolver runs."""

    if isinstance(experiment, SampledExperimentDefinition) and experiment.grading is not None:
        raise PreparationError("graded-comparison-preparation-unsupported")
    if isinstance(experiment.runner, UnavailableRunnerConfig):
        raise PreparationError("comparison-runner-unavailable")
    return _project_comparison_experiment(experiment)


def _resolve_recorded(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    source: ResolvedExecutionPlan,
) -> ResolvedExecutionPlan:
    if source.grading is not None or (
        isinstance(experiment, SampledExperimentDefinition) and experiment.grading is not None
    ):
        raise PreparationError("graded-comparison-preparation-unsupported")
    report = resolve_execution_plan(
        source.capability,
        experiment,
        evidence=evidence,
        runner_fingerprint=source.runner_fingerprint,
        safety_policy=source.safety_policy,
        resource_limits=source.resource_limits,
    )
    if not report.ready or report.plan is None:
        raise PreparationError("recorded-execution-incompatible")
    return report.plan


def _compatible_retained(
    evidence: CaseEvidence,
    retained: RetainedResult,
    experiment: AnyExperimentDefinition,
    source: ResolvedExecutionPlan,
) -> bool:
    old = retained.experiment
    if isinstance(old, SampledExperimentDefinition) and old.grading is not None:
        raise PreparationError("graded-retained-input-unsupported")
    if retained.evidence.digest != evidence.digest:
        raise PreparationError("retained-case-mismatch")
    # Reconstruction checks the entire old metadata, including its full-plan content
    # digest. New procedure identities may differ without changing behavior.
    try:
        old_plan = _resolve_recorded(evidence, old, source)
    except PreparationError:
        return False
    if old_plan.inspection_metadata != retained.execution_metadata:
        return False
    if (
        retained.sampled_state is not None
        and retained.sampled_state.provider_calls_per_attempt
        != old_plan.capability.provider_calls_per_attempt
    ):
        raise PreparationError("retained-provider-call-bound-mismatch")
    if old.target != experiment.target or old.oracle != experiment.oracle:
        return False
    return all(
        getattr(old_plan, name) == getattr(source, name)
        for name in (
            "case_digest",
            "capture_type",
            "candidate_materialization",
            "capability",
            "harness",
            "source_harness_version",
            "source_schema",
            "model_requested",
            "reasoning_effort",
            "codex_replay",
            "decision_digest",
            "runner_fingerprint",
            "safety_policy",
            "resource_limits",
            "target_digest",
            "target_type",
            "grading",
        )
    )


def _compose(
    evidence: CaseEvidence,
    plan: ResolvedExecutionPlan,
    reference: ContextSelection,
    removal: ContextSelection,
) -> tuple[ContextSelection, ContextSelection]:
    baseline = prepare_candidate(
        evidence, plan, reference.removed_context_ids, mutation=reference.mutation
    )
    common = set(baseline.removed_context_ids)
    if any(item in common for item in removal.removed_context_ids):
        raise PreparationError("requested-context-already-removed")
    old = reference.mutation.edits[0] if reference.mutation.edits else None
    if old is not None and not isinstance(old, TextSectionRemoval):
        raise PreparationError("unsupported-retained-mutation")
    new = removal.mutation.edits[0] if removal.mutation.edits else None
    if new is not None and not isinstance(new, (TextSectionRemoval, ToolOutputTextSpanRemoval)):
        raise PreparationError("unsupported-additional-mutation")
    mutation = reference.mutation
    if old is not None and new is not None:
        if not isinstance(new, TextSectionRemoval) or (
            old.context_id != new.context_id or old.content_index != new.content_index
        ):
            raise PreparationError("unsupported-mutation-composition")
        catalog = evidence.validate_text_sections(old)
        evidence.validate_text_sections(new)
        if set(old.section_ids) & set(new.section_ids):
            raise PreparationError("requested-section-already-removed")
        ids = set(old.section_ids) | set(new.section_ids)
        edit = catalog.removal(
            tuple(section.id for section in catalog.sections if section.id in ids)
        )
        mutation = TextMutation(edits=(edit,))
    elif new is not None:
        mutation = removal.mutation
    removed = evidence.context.dependency_closure(
        (*baseline.removed_context_ids, *removal.removed_context_ids)
    )
    # This also refuses dropping an edited node through dependency closure.
    candidate = prepare_candidate(evidence, plan, frozenset(removed), mutation=mutation)
    if baseline.digest == candidate.digest:
        raise PreparationError("ablation-no-op")
    return (
        ContextSelection(
            removed_context_ids=baseline.removed_context_ids, mutation=baseline.mutation
        ),
        ContextSelection(
            removed_context_ids=candidate.removed_context_ids, mutation=candidate.mutation
        ),
    )


def _historical_report(retained: RetainedResult, compatible: bool) -> dict[str, Any]:
    report: dict[str, Any] = {
        "kind": retained.kind,
        "confirmation_result": retained.confirmation_result,
        "confirmation_complete": retained.confirmation_complete,
        "confirmation_eligible": retained.confirmation_eligible,
        "search_complete": retained.search_complete,
        "unresolved_dispatch": retained.unresolved_dispatch,
        "behavior_profile_compatible": compatible,
        "experiment_digest": retained.experiment.digest,
        "execution_plan_digest": retained.execution_metadata.digest,
        "snapshot_file_digests": dict(retained.snapshot_file_digests),
        "reported_summary": {
            "verification": "reported-unverified",
            "status": retained.reported_status,
            "stop_reason": retained.reported_stop_reason,
        },
        "new_sample_credit": 0,
    }
    if retained.sampled is not None:
        checkpoint = retained.sampled.checkpoint
        blocks = checkpoint.blocks  # Completed coarse/fine blocks and any active block.
        error_categories = Counter(
            item.observation.error_category
            if item.observation.error_category in _ERROR_CATEGORIES
            else "unknown"
            for block in blocks
            for item in block.attempts
            if item.observation.error_category is not None
        )
        state = retained.sampled_state
        report["search_evidence"] = {
            "eligibility_refusals": sorted(
                {
                    block.eligibility_refusal
                    for block in blocks
                    if block.eligibility_refusal is not None
                }
            ),
            "incomplete_blocks": sum(not block.complete for block in blocks),
            "error_categories": dict(sorted(error_categories.items())),
            "invalid_reconstruction_trials": sum(
                isinstance(trial, SampledInvalidCandidateTrial) for trial in checkpoint.trials
            )
            + sum(trial.comparison is None for trial in checkpoint.fine_trials),
            "coarse_stop_reason": (
                checkpoint.coarse_stop_reason
                if checkpoint.coarse_stop_reason is None
                or checkpoint.coarse_stop_reason in _SEARCH_STOP_REASONS
                else "unknown"
            ),
            "selection_search_stop_reason": (
                state.selection.search_stop_reason
                if state is not None and state.selection is not None
                else "unknown"
            ),
        }
        report["preservation_policy"] = checkpoint.reduction.model_dump(
            mode="json", exclude={"section_search"}
        )
        confirmation = retained.sampled.confirmation
        if confirmation is not None:
            report["reference_counts"] = confirmation.evidence.original_counts.model_dump(
                mode="json"
            )
            report["candidate_counts"] = confirmation.evidence.candidate_counts.model_dump(
                mode="json"
            )
            report["operational_refusal"] = confirmation.operational_refusal
    return report


def prepare_ablation(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    source_plan: ResolvedExecutionPlan,
    settings: ComparisonPreparationSettings,
    *,
    removal: ContextSelection,
    baseline: ContextSelection | None = None,
    retained_result: RetainedResult | None = None,
    mode: BaselineMode = "recorded-preserving",
) -> PreparedAblation:
    """Prepare one additional removal from recorded facts; never create a native runner."""

    try:
        return _prepare_ablation(
            evidence,
            experiment,
            source_plan,
            settings,
            removal=removal,
            baseline=baseline,
            retained_result=retained_result,
            mode=mode,
        )
    except PreparationError:
        raise
    except (TypeError, ValueError, OraclePrerequisiteError):
        raise PreparationError("comparison-preparation-contract-mismatch") from None


def _prepare_ablation(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    source_plan: ResolvedExecutionPlan,
    settings: ComparisonPreparationSettings,
    *,
    removal: ContextSelection,
    baseline: ContextSelection | None,
    retained_result: RetainedResult | None,
    mode: BaselineMode,
) -> PreparedAblation:
    projected = project_comparison_experiment(experiment)
    if source_plan.grading is not None:
        raise PreparationError("graded-comparison-preparation-unsupported")
    validate_extracted_case(evidence)
    if evidence.decision is not None:
        validate_experiment_target(
            evidence.decision, experiment.target, require_observed_match=False
        )
    validate_oracle_prerequisites(evidence, experiment)
    if (
        source_plan.case_digest != evidence.digest
        or source_plan.experiment_digest != experiment.digest
        or source_plan.target_digest != experiment.target.digest
        or _resolve_recorded(evidence, experiment, source_plan) != source_plan
    ):
        raise PreparationError("recorded-experiment-mismatch")
    if source_plan.resource_limits.max_input_tokens is not None:
        raise PreparationError("comparison-input-token-limit-unrepresentable")
    if mode not in ("recorded-preserving", "proposal"):
        raise PreparationError("invalid-retained-mode")
    if baseline is not None and retained_result is not None:
        raise PreparationError("conflicting-baseline-inputs")
    compatible: bool | None = None
    historical = None
    if retained_result is not None:
        compatible = _compatible_retained(evidence, retained_result, experiment, source_plan)
        historical = _historical_report(retained_result, compatible)
        if mode == "recorded-preserving" and not (
            retained_result.kind == "sampled"
            and retained_result.confirmation_result == "confirmed-preserving"
            and retained_result.confirmation_complete
            and retained_result.confirmation_eligible is True
            and not retained_result.unresolved_dispatch
            and compatible
        ):
            raise PreparationError("retained-preservation-unproven")
        reference = retained_result.selection
    elif baseline is not None:
        if mode != "proposal":
            raise PreparationError("explicit-selection-requires-proposal-mode")
        reference = baseline
    else:
        reference = ContextSelection()
    plan = _resolve_recorded(evidence, projected, source_plan)
    # Validate original structural admission before either intervention arm.
    prepare_candidate(evidence, plan)
    if (baseline is not None or retained_result is not None) and reference == ContextSelection():
        raise PreparationError("retained-baseline-is-full-original")
    reference, candidate = _compose(evidence, plan, reference, removal)
    runner = projected.runner
    configuration = ComparisonConfiguration(
        **settings.model_dump(exclude={"schema_version", "kind"}),
        reference=reference,
        candidate=candidate,
        model=runner.model if isinstance(runner, NativeRunnerConfig) else None,
        provider=runner.provider if isinstance(runner, NativeRunnerConfig) else None,
        reasoning_effort=runner.reasoning_effort
        if isinstance(runner, NativeRunnerConfig)
        else None,
    )
    binding = bind_comparison(evidence, projected, plan, configuration)
    cost = sampling_attempt_cost(plan.capability, plan.resource_limits)
    refusal = comparison_budget_refusal(configuration, cost)
    if refusal is not None:
        raise PreparationError(refusal)
    budget = comparison_budget_bounds(
        configuration,
        cost,
        inter_attempt_delay_seconds=configuration.limits.inter_attempt_delay_seconds,
    )
    baseline_kind = "full-original" if baseline is None and retained_result is None else mode
    common = set(reference.removed_context_ids)
    report: dict[str, Any] = {
        "schema_version": 1,
        "kind": "ablation-preparation",
        "readiness": "structurally-prepared; native-admission-unchecked",
        "case_digest": evidence.digest,
        "baseline_mode": baseline_kind,
        "historical": historical,
        "requested_removal": removal.model_dump(mode="json"),
        "common_omissions": list(reference.removed_context_ids),
        "effective_additional_removals": [
            item for item in candidate.removed_context_ids if item not in common
        ],
        "reference": reference.model_dump(mode="json"),
        "candidate": candidate.model_dump(mode="json"),
        "reference_candidate_digest": binding.reference.digest,
        "candidate_digest": binding.candidate.digest,
        "comparison_binding_digest": binding.digest,
        "configuration_digest": configuration.digest,
        "input_experiment_digest": experiment.digest,
        "input_execution_plan_digest": source_plan.digest,
        "projected_experiment_digest": projected.digest,
        "expected_execution_plan_digest": plan.digest,
        "expected_execution_metadata": plan.inspection_metadata.model_dump(mode="json"),
        "resolved_execution": {
            "runner_type": plan.capability.runner_type,
            "model_requested": plan.model_requested,
            "provider": plan.capability.provider,
            "reasoning_effort": plan.reasoning_effort,
        },
        "required_detection": {
            "max_provider_calls_per_attempt": plan.resource_limits.max_provider_calls,
            "attempt_timeout_seconds": plan.resource_limits.max_wall_time_seconds,
            "model": configuration.model,
            "provider": configuration.provider,
            "reasoning_effort": configuration.reasoning_effort,
        },
        "budget": asdict(budget),
        "sample_credit": 0,
        "execution_authorized": False,
    }
    report["preparation_digest"] = content_digest(report)
    return PreparedAblation(experiment, projected, plan, configuration, binding, budget, report)
