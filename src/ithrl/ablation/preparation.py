"""Pure complete-neighborhood preparation from immutable recorded execution facts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from ithrl.ablation.contracts import (
    MAX_ABLATION_BYTES,
    MAX_NEIGHBORS,
    MAX_PREPARATION_BYTES,
    MAX_PREPARATION_WORK,
    AblationConfiguration,
    AblationError,
    AblationNeighbor,
    AblationProfile,
    AblationRoot,
    AblationSlot,
    AblationState,
    RootExclusion,
    SelectionStatus,
    ablation_members,
)
from ithrl.ablation.inference import minimality_attainable
from ithrl.case import CaseEvidence
from ithrl.context import (
    MAX_JSON_ITEMS,
    UnsafeRemovalError,
    canonical_json_bytes,
    decode_pointer,
    validate_json_limits,
)
from ithrl.execution import ResolvedExecutionPlan, resolve_execution_plan
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.experiment import AnyExperimentDefinition, SampledExperimentDefinition
from ithrl.extraction import validate_experiment_target, validate_extracted_case
from ithrl.families.storage import read_private_json
from ithrl.mutation import ContextSelection
from ithrl.native_materialization import recorded_candidate_materialization
from ithrl.results.validation import loads_json
from ithrl.runner import Candidate, prepare_candidate
from ithrl.text_sections import TextSectionRemoval
from ithrl.workflow import OraclePrerequisiteError, validate_oracle_prerequisites

# SamplingAttempt/Observation/AttemptEvidence plus its SamplingObservationReference;
# grading is refused, and native output persists only NativeOutputReference fields.
_OBSERVATION_STRUCTURE_ALLOWANCE = 256
_OBSERVATION_BYTE_ALLOWANCE = 65536


@dataclass(slots=True)
class _PreparationBudget:
    graph_work: int
    input_bytes: int
    examined_work: int = 0
    examined_bytes: int = 0

    def graph(self) -> None:
        self.examined_work += self.graph_work
        if self.examined_work > MAX_PREPARATION_WORK:
            raise AblationError("ablation-preparation-work-limit")

    def reconstruction(self) -> None:
        self.graph()
        if self.input_bytes > MAX_PREPARATION_BYTES - self.examined_bytes:
            raise AblationError("ablation-preparation-byte-limit")
        self.examined_bytes += self.input_bytes


def _preparation_budget(evidence: CaseEvidence) -> _PreparationBudget:
    size = (
        len(canonical_json_bytes(evidence._exact_request()))
        if evidence.has_request
        else sum(artifact.size_bytes for artifact in evidence.source_artifacts)
    )
    return _PreparationBudget(
        len(evidence.context.nodes) + sum(len(node.depends_on) for node in evidence.context.nodes),
        size,
    )


@dataclass(frozen=True, slots=True)
class PreparedAblation:
    cost: SamplingAttemptCost
    maximum_attempts: int
    maximum_provider_calls: int
    maximum_runner_seconds: int
    maximum_pacing_seconds: int = 0


def recorded_ablation_cost(profile: AblationProfile) -> PreparedAblation:
    config = profile.configuration
    targets = config.confirmation_targets(len(profile.neighbors))
    if not minimality_attainable(required=targets, alpha=config.alpha, margin=config.margin):
        raise AblationError("ablation-confirmation-unattainable")
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    attempts = profile.maximum_attempts
    _validate_capacity(profile, cost)
    calls, seconds = attempts * cost.provider_calls, attempts * cost.runner_seconds
    pauses = max(0, attempts - 1) * config.limits.inter_attempt_delay_seconds
    if calls > config.limits.max_provider_calls:
        raise AblationError("ablation-provider-budget-insufficient")
    if seconds + pauses > config.limits.max_wall_time_seconds:
        raise AblationError("ablation-time-budget-insufficient")
    final = sum(sum(pair) for pair in targets)
    if (
        max(6, final) * (cost.runner_seconds + config.limits.inter_attempt_delay_seconds)
        >= config.freshness_seconds
    ):
        raise AblationError("ablation-confirmation-freshness-insufficient")
    return PreparedAblation(cost, attempts, calls, seconds, pauses)


def _validate_capacity(profile: AblationProfile, cost: SamplingAttemptCost) -> None:
    """Reserve expanded parent/child metadata and fixed-shape observation evidence."""
    from ithrl.ablation.storage import initial_child_state
    from ithrl.families.collection import make_confirmation_plan
    from ithrl.run_state import SampledFinalSelection

    try:
        rendered = profile.model_dump_json()
        profile_data = loads_json(rendered, label="ablation profile")
        epoch = datetime(2000, 1, 1, tzinfo=UTC)
        members = ablation_members(profile, "0" * 32)
        initial = AblationState(
            run_id="ablation-" + "0" * 32,
            profile=profile,
            observation_store=Path("/private/observations.sqlite"),
            observation_store_identity=(0, 0),
            started_at=epoch,
            implementation_digest="0" * 64,
            members=members,
        )
        child_states = tuple(initial_child_state(initial, child, cost=cost) for child in members)
        plans = tuple(
            make_confirmation_plan(
                run_id=child.run_id,
                procedure=child.procedure,
                identity=run.original_identity,
                reference_candidate_digest=child.reference.digest,
                candidate_digest=child.candidate.digest,
                selected_at=epoch,
                frozen_at=epoch + timedelta(seconds=1),
                provider_calls_per_attempt=cost.provider_calls,
            )
            for child, run in zip(members, child_states, strict=True)
        )
        initial_data = {
            **initial.model_dump(mode="json", exclude={"profile", "members"}),
            "profile": profile_data,
            "members": [member.model_dump(mode="json") for member in members],
        }
        final_data = {
            **initial_data,
            "phase": "complete",
            "initialized_children": [child.slot for child in members],
            "confirmation_plans": [plan.model_dump(mode="json") for plan in plans],
            "confirmation_opened_at": (epoch + timedelta(seconds=1)).isoformat(),
            "calibration_review_digest": "0" * 64,
        }
        runs, blocks = [], []
        for run, plan in zip(child_states, plans, strict=True):
            plan_data = plan.model_dump(mode="json")
            # Calibration has at most this metadata shape and six schedule slots.
            calibration_data = {**plan_data, "schedule": ["baseline"] * max(6, len(plan.schedule))}
            selection = SampledFinalSelection(
                checkpoint_digest=initial.selection_digest, selected_at=epoch, plan=plan
            ).model_dump(mode="json")
            runs.append(
                {
                    **run.model_dump(mode="json"),
                    "selection": selection,
                    "blocks": [
                        {"plan": data, "observations": [], "archived": True}
                        for data in (calibration_data, plan_data)
                    ],
                }
            )
            blocks.extend({"plan": data, "attempts": []} for data in (calibration_data, plan_data))
        envelope = {
            "state": final_data,
            "runs": runs,
            "blocks": blocks,
            "execution_metadata": profile.execution_plan.inspection_metadata.model_dump(
                mode="json"
            ),
            "recorded_at": epoch.isoformat(),
        }
        items = validate_json_limits(envelope)
        # Observations persist bounded scalar identities/accounting, never model
        # text or arguments; grading is outside this initial workflow.
        if profile.maximum_attempts * _OBSERVATION_STRUCTURE_ALLOWANCE > MAX_JSON_ITEMS - items:
            raise AblationError("ablation-evidence-structure-capacity")
        remaining_bytes = (
            MAX_ABLATION_BYTES - profile.maximum_attempts * _OBSERVATION_BYTE_ALLOWANCE
        )
        for chunk in json.JSONEncoder(indent=2).iterencode(envelope):
            remaining_bytes -= len(chunk.encode())
            if remaining_bytes < 0:
                raise AblationError("ablation-evidence-capacity")
        for data in (initial_data, final_data):
            # Both parents are subtrees of the bounded expanded envelope.
            text = json.dumps(data, indent=2)
            if len(text.encode()) > MAX_ABLATION_BYTES:
                raise AblationError("ablation-evidence-capacity")
            loads_json(text, label="ablation parent reservation")
            AblationState.model_validate_json(text)
    except AblationError:
        raise
    except (TypeError, ValueError):
        raise AblationError("ablation-evidence-structure-capacity") from None


def load_ablation_profile(path: Path) -> AblationProfile:
    try:
        source = path / "profile.json" if path.is_dir() else path
        return AblationProfile.model_validate_json(
            read_private_json(
                source, max_bytes=MAX_ABLATION_BYTES, error=AblationError, prefix="ablation"
            )
        )
    except (OSError, ValueError):
        raise AblationError("ablation-profile-invalid") from None


def _materialization(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    plan: ResolvedExecutionPlan,
    candidate: Candidate,
    budget: _PreparationBudget,
) -> str:
    budget.reconstruction()
    try:
        return recorded_candidate_materialization(evidence, experiment, plan, candidate)
    except Exception:
        # Native materializer diagnostics may include private source text.
        raise AblationError("ablation-unsupported-reconstruction") from None


def _fixed_input(evidence: CaseEvidence) -> frozenset[str]:
    fixed = set()
    session = validate_extracted_case(evidence)
    if session is not None and evidence.decision is not None:
        from ithrl.adapters.registry import decision_input_node_id

        trigger = decision_input_node_id(
            session, evidence.decision.selector, evidence.context, records=session.records
        )
        if trigger is not None:
            fixed.add(trigger)
    if evidence.has_request:
        inputs = evidence._exact_request().get("input")
        if isinstance(inputs, list) and inputs:
            current = ("input", str(len(inputs) - 1))
            for node in evidence.context.nodes:
                if node.path is not None:
                    pointer = decode_pointer(node.path)
                    if pointer[: len(current)] == current or current[: len(pointer)] == pointer:
                        fixed.add(node.id)
    return frozenset(fixed)


def _neighborhood(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    plan: ResolvedExecutionPlan,
    selected: Candidate,
    fixed: frozenset[str],
    selected_digest: str,
    budget: _PreparationBudget,
) -> tuple[tuple[AblationRoot, ...], tuple[AblationNeighbor, ...]]:
    graph = evidence.context
    selected_removed = set(selected.removed_context_ids)
    edited = {edit.context_id for edit in selected.mutation.edits}
    roots: list[AblationRoot] = []
    neighbors: list[AblationNeighbor] = []
    aliases: dict[str, AblationSlot] = {}
    encoded, structural_items = 0, 0
    for node in graph.nodes:
        if node.id in selected_removed:
            continue
        exclusion: RootExclusion | None = None
        if node.protected or not node.mutable:
            exclusion = "protected-or-immutable"
        else:
            budget.graph()
            try:
                removed = graph.dependency_closure((*selected.removed_context_ids, node.id))
            except UnsafeRemovalError:
                exclusion = "closure-reaches-protected-or-immutable"
            else:
                if removed & fixed:
                    exclusion = "closure-reaches-fixed-input"
                elif removed & edited:
                    exclusion = "closure-reaches-frozen-edit"
        if exclusion is not None:
            root = AblationRoot(context_id=node.id, exclusion=exclusion)
        else:
            neighbor = prepare_candidate(evidence, plan, removed, mutation=selected.mutation)
            digest = _materialization(evidence, experiment, plan, neighbor, budget)
            if digest == selected_digest:
                raise AblationError("ablation-unchanged-neighbor")
            if digest not in aliases:
                if len(neighbors) == MAX_NEIGHBORS:
                    raise AblationError("ablation-neighbor-limit")
                slot = cast(AblationSlot, f"neighbor-{len(neighbors) + 1}")
                aliases[digest] = slot
                neighbors.append(
                    AblationNeighbor(slot=slot, candidate=neighbor, materialization_digest=digest)
                )
            root = AblationRoot(
                context_id=node.id,
                removed_context_ids=neighbor.removed_context_ids,
                incremental_removed_context_ids=tuple(
                    item for item in neighbor.removed_context_ids if item not in selected_removed
                ),
                neighbor_slot=aliases[digest],
            )
        structural_items += validate_json_limits(root.model_dump(mode="json")) + 1
        if structural_items > MAX_JSON_ITEMS:
            raise AblationError("ablation-evidence-structure-capacity")
        encoded += len(root.model_dump_json().encode())
        if encoded > MAX_ABLATION_BYTES // 4:
            raise AblationError("ablation-evidence-capacity")
        roots.append(root)
    if not neighbors:
        raise AblationError("ablation-empty-neighborhood")
    return tuple(roots), tuple(neighbors)


def bind_ablation_profile(
    evidence: CaseEvidence,
    *,
    case_path: Path,
    original_workspace: Path | None,
    experiment: AnyExperimentDefinition,
    execution_plan: ResolvedExecutionPlan,
    configuration: AblationConfiguration,
    selection: ContextSelection,
    selection_status: SelectionStatus = "unconfirmed",
    selection_profile_compatible: bool | None = None,
) -> AblationProfile:
    """Derive the entire declared domain without runtime construction or requests."""
    try:
        configuration = AblationConfiguration.model_validate(configuration.model_dump())
        selection = ContextSelection.model_validate(selection.model_dump())
        if not isinstance(experiment, SampledExperimentDefinition):
            raise AblationError("ablation-sampled-profile-required")
        if execution_plan.grading is not None or experiment.grading is not None:
            raise AblationError("ablation-grading-unsupported")
        if len(selection.mutation.edits) > 1 or any(
            not isinstance(edit, TextSectionRemoval) for edit in selection.mutation.edits
        ):
            raise AblationError("ablation-background-unsupported")
        budget = _preparation_budget(evidence)
        budget.graph()
        fixed = _fixed_input(evidence)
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
            raise AblationError("ablation-recorded-execution-mismatch")
        original = prepare_candidate(evidence, execution_plan)
        selected = prepare_candidate(
            evidence, execution_plan, selection.removed_context_ids, mutation=selection.mutation
        )
        if (
            set(selected.removed_context_ids) & fixed
            or {edit.context_id for edit in selected.mutation.edits} & fixed
        ):
            raise AblationError("ablation-fixed-input-change")
        original_digest = _materialization(evidence, experiment, execution_plan, original, budget)
        selected_digest = _materialization(evidence, experiment, execution_plan, selected, budget)
        roots, neighbors = _neighborhood(
            evidence, experiment, execution_plan, selected, fixed, selected_digest, budget
        )
        profile = AblationProfile(
            case_path=case_path.absolute(),
            original_workspace=original_workspace,
            configuration=configuration,
            experiment=experiment,
            execution_plan=execution_plan,
            original=original,
            selected_candidate=selected,
            original_materialization_digest=original_digest,
            selected_materialization_digest=selected_digest,
            roots=roots,
            neighbors=neighbors,
            examined_work=budget.examined_work,
            examined_materialization_bytes=budget.examined_bytes,
            selection_status=selection_status,
            selection_profile_compatible=selection_profile_compatible,
            selected_from_result=selection_profile_compatible is not None,
        )
        recorded_ablation_cost(profile)
        return profile
    except AblationError:
        raise
    except (TypeError, ValueError, OraclePrerequisiteError):
        raise AblationError("ablation-preparation-contract-mismatch") from None


def validate_ablation_profile(evidence: CaseEvidence, profile: AblationProfile) -> None:
    rebound = bind_ablation_profile(
        evidence,
        case_path=profile.case_path,
        original_workspace=profile.original_workspace,
        experiment=profile.experiment,
        execution_plan=profile.execution_plan,
        configuration=profile.configuration,
        selection=ContextSelection(
            removed_context_ids=profile.selected_candidate.removed_context_ids,
            mutation=profile.selected_candidate.mutation,
        ),
        selection_status=profile.selection_status,
        selection_profile_compatible=profile.selection_profile_compatible,
    )
    if rebound != profile:
        raise AblationError("ablation-profile-source-mismatch")
