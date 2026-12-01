"""Provider-free binding of declared components to one four-context source."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ithrl.case import CaseEvidence
from ithrl.context import content_digest
from ithrl.execution import ResolvedExecutionPlan, resolve_execution_plan
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.experiment import AnyExperimentDefinition, SampledExperimentDefinition
from ithrl.extraction import validate_experiment_target, validate_extracted_case
from ithrl.families.storage import read_private_json
from ithrl.interactions.contracts import (
    CELL_NAMES,
    MAX_INTERACTION_BYTES,
    InteractionCell,
    InteractionConfiguration,
    InteractionError,
    InteractionProfile,
)
from ithrl.interactions.inference import interaction_attainable_bound
from ithrl.runner import prepare_candidate
from ithrl.workflow import OraclePrerequisiteError, validate_oracle_prerequisites


@dataclass(frozen=True, slots=True)
class PreparedInteraction:
    """Complete prospective family cost from recorded execution facts."""

    cost: SamplingAttemptCost
    maximum_attempts: int
    maximum_provider_calls: int
    maximum_runner_seconds: int
    maximum_pacing_seconds: int = 0


def recorded_interaction_cost(profile: InteractionProfile) -> PreparedInteraction:
    """Refuse unattainable or unaffordable plans without constructing a runner."""

    config = profile.configuration
    best = interaction_attainable_bound(
        required=(config.samples,) * 4,
        alpha=config.alpha,
        threshold=config.threshold,
        direction=config.direction,
    )
    if best <= config.threshold:
        raise InteractionError("interaction-confirmation-unattainable")
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    attempts = config.maximum_attempts
    if len(profile.model_dump_json().encode()) * 4 + attempts * 65536 > MAX_INTERACTION_BYTES:
        raise InteractionError("interaction-evidence-capacity")
    calls = attempts * cost.provider_calls
    seconds = attempts * cost.runner_seconds
    pauses = max(0, attempts - 1) * config.limits.inter_attempt_delay_seconds
    if calls > config.limits.max_provider_calls:
        raise InteractionError("interaction-provider-budget-insufficient")
    if seconds + pauses > config.limits.max_wall_time_seconds:
        raise InteractionError("interaction-time-budget-insufficient")
    # Reserve one common confirmation window, including the first outstanding
    # pause. Opening another child or resuming never renews this deadline.
    required_freshness = max(6, 4 * config.samples) * (
        cost.runner_seconds + config.limits.inter_attempt_delay_seconds
    )
    if required_freshness >= config.freshness_seconds:
        raise InteractionError("interaction-confirmation-freshness-insufficient")
    return PreparedInteraction(cost, attempts, calls, seconds, pauses)


def load_interaction_profile(path: Path) -> InteractionProfile:
    """Read a private draft; the draft grants no execution or sample credit."""

    try:
        source = path / "profile.json" if path.is_dir() else path
        return InteractionProfile.model_validate_json(
            read_private_json(
                source,
                max_bytes=MAX_INTERACTION_BYTES,
                error=InteractionError,
                prefix="interaction",
            )
        )
    except (OSError, ValueError):
        raise InteractionError("interaction-profile-invalid") from None


def _cells(
    evidence: CaseEvidence,
    execution_plan: ResolvedExecutionPlan,
    configuration: InteractionConfiguration,
    *,
    trigger: str | None,
) -> tuple[InteractionCell, ...]:
    """Derive cells while requiring complete, disjoint declared component groups."""

    graph = evidence.context
    common = graph.dependency_closure(configuration.common_removed_context_ids)
    a = frozenset(configuration.component_a_context_ids)
    b = frozenset(configuration.component_b_context_ids)
    if (a | b) & common:
        raise InteractionError("interaction-components-overlap")
    without_a = graph.dependency_closure(common | a)
    without_b = graph.dependency_closure(common | b)
    without_both = graph.dependency_closure(common | a | b)
    if without_a != common | a or without_b != common | b or without_both != common | a | b:
        raise InteractionError("interaction-undeclared-dependency-change")
    if any(edit.context_id in without_both for edit in configuration.background.edits):
        raise InteractionError("interaction-background-overlap")
    if trigger is not None and trigger in without_both:
        raise InteractionError("interaction-fixed-input-removal")
    if evidence.has_request:
        evidence._protect_section_fixed_input(without_both)
    cells = tuple(
        InteractionCell(
            name=name,
            candidate=prepare_candidate(
                evidence, execution_plan, removed, mutation=configuration.background
            ),
        )
        for name, removed in zip(
            CELL_NAMES, (common, without_b, without_a, without_both), strict=True
        )
    )
    if evidence.has_request:
        materializations = {
            content_digest(
                evidence.materialize(
                    cell.candidate.removed_context_ids, mutation=cell.candidate.mutation
                )
            )
            for cell in cells
        }
        if len(materializations) != 4:
            raise InteractionError("interaction-cell-collision")
    return cells


def bind_interaction_profile(
    evidence: CaseEvidence,
    *,
    case_path: Path,
    original_workspace: Path | None,
    experiment: AnyExperimentDefinition,
    execution_plan: ResolvedExecutionPlan,
    configuration: InteractionConfiguration,
) -> InteractionProfile:
    """Revalidate immutable recorded facts and derive all cells without native probes."""

    try:
        configuration = InteractionConfiguration.model_validate(configuration.model_dump())
        if not isinstance(experiment, SampledExperimentDefinition):
            raise InteractionError("interaction-sampled-profile-required")
        if execution_plan.grading is not None or experiment.grading is not None:
            raise InteractionError("interaction-grading-unsupported")
        session = validate_extracted_case(evidence)
        trigger = None
        if session is not None and evidence.decision is not None:
            from ithrl.adapters.registry import decision_input_node_id

            trigger = decision_input_node_id(
                session, evidence.decision.selector, evidence.context, records=session.records
            )
        if evidence.decision is not None:
            validate_experiment_target(
                evidence.decision, experiment.target, require_observed_match=False
            )
        validate_oracle_prerequisites(evidence, experiment)
        resolved = resolve_execution_plan(
            execution_plan.capability,
            experiment,
            evidence=evidence,
            runner_fingerprint=execution_plan.runner_fingerprint,
            safety_policy=execution_plan.safety_policy,
            resource_limits=execution_plan.resource_limits,
        )
        if not resolved.ready or resolved.plan != execution_plan:
            raise InteractionError("interaction-recorded-execution-mismatch")
        profile = InteractionProfile(
            case_path=case_path.absolute(),
            original_workspace=original_workspace,
            configuration=configuration,
            experiment=experiment,
            execution_plan=execution_plan,
            original=prepare_candidate(evidence, execution_plan),
            cells=_cells(evidence, execution_plan, configuration, trigger=trigger),
        )
        recorded_interaction_cost(profile)
        return profile
    except InteractionError:
        raise
    except (TypeError, ValueError, OraclePrerequisiteError):
        raise InteractionError("interaction-preparation-contract-mismatch") from None


def validate_interaction_profile(evidence: CaseEvidence, profile: InteractionProfile) -> None:
    """Refuse changed evidence, declarations, cells or execution identities."""

    rebound = bind_interaction_profile(
        evidence,
        case_path=profile.case_path,
        original_workspace=profile.original_workspace,
        experiment=profile.experiment,
        execution_plan=profile.execution_plan,
        configuration=profile.configuration,
    )
    if rebound != profile:
        raise InteractionError("interaction-profile-source-mismatch")
