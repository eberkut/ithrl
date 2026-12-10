"""Private complete-neighborhood evidence and strict all-or-nothing interpretation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ithrl.ablation.contracts import (
    MAX_ABLATION_BYTES,
    AblationProfile,
    AblationState,
    ablation_calibration_identity,
    calibration_matches,
)
from ithrl.ablation.inference import MinimalityConfirmation, confirm_minimality
from ithrl.ablation.storage import initial_child_state
from ithrl.case import CaseEvidence
from ithrl.context import content_digest
from ithrl.execution import ExecutionPlanMetadata
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.families.collection import make_confirmation_plan
from ithrl.families.contracts import Contract
from ithrl.families.results import (
    family_block_eligible,
    family_usage,
    validate_collection_order,
    validate_family_extension,
    validate_family_observations,
    write_family_snapshot,
)
from ithrl.families.storage import read_private_json, validate_child_intent
from ithrl.observations import SamplingBlockEvidence
from ithrl.run_state import SampledFinalSelection, SampledRunState
from ithrl.statistics import BinomialSample


class AblationEvidence(Contract):
    """Observations remain authoritative; a stored status never supplies a verdict."""

    schema_version: Literal[1] = 1
    kind: Literal["ablation-evidence"] = "ablation-evidence"
    state: AblationState = Field(repr=False)
    runs: tuple[SampledRunState, ...] = Field(repr=False)
    blocks: tuple[SamplingBlockEvidence, ...] = Field(repr=False)
    execution_metadata: ExecutionPlanMetadata
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("ablation evidence time requires an offset")
        try:
            return value.astimezone(UTC)
        except OverflowError:
            raise ValueError("ablation evidence time cannot be represented in UTC") from None

    @model_validator(mode="after")
    def validate_evidence(self) -> AblationEvidence:
        state, profile = self.state, self.state.profile
        if (
            self.execution_metadata != profile.execution_plan.inspection_metadata
            or state.started_at > self.recorded_at
            or (
                state.confirmation_opened_at is not None
                and state.confirmation_opened_at > self.recorded_at
            )
        ):
            raise ValueError("ablation evidence differs from its frozen lifecycle")
        children = {child.run_id: child for child in state.members}
        runs = {run.run_id: run for run in self.runs}
        if len(runs) != len(self.runs) or not runs.keys() <= children.keys():
            raise ValueError("ablation evidence has duplicate or foreign child runs")
        cost = sampling_attempt_cost(
            profile.execution_plan.capability, profile.execution_plan.resource_limits
        )
        validate_family_observations(
            self.runs,
            self.blocks,
            started_at=state.started_at,
            recorded_at=self.recorded_at,
            policy_digest=self.execution_metadata.safety_policy_digest,
            runner_seconds=cost.runner_seconds,
            label="ablation",
        )
        if any(
            attempt.observation.attempt_evidence.grading is not None
            for block in self.blocks
            for attempt in block.attempts
        ):
            raise ValueError("ablation grading evidence is unsupported")
        block_map = {block.plan.block_id: block for block in self.blocks}
        for run in self.runs:
            child = children[run.run_id]
            validate_child_intent(
                run, initial_child_state(state, child, cost=cost), prefix="ablation"
            )
            if run.selection is not None and (
                run.selection.plan not in state.confirmation_plans
                or run.selection.selected_at != state.selected_at
                or run.selection.checkpoint_digest != state.selection_digest
            ):
                raise ValueError("ablation child selection lacks frozen parent authority")
            previous_time = state.started_at
            for progress in run.blocks:
                plan = progress.plan
                if (
                    plan.procedure != child.procedure
                    or plan.original_identity != run.original_identity
                    or plan.candidate_identity != run.original_identity
                    or plan.original_candidate_digest != child.reference.digest
                    or plan.candidate_digest != child.candidate.digest
                    or plan.provider_calls_per_attempt != cost.provider_calls
                    or not previous_time <= plan.frozen_at <= self.recorded_at
                ):
                    raise ValueError("ablation block differs from its original/context intent")
                if plan.role == "calibration":
                    expected = ablation_calibration_identity(
                        run_id=child.run_id, slot=child.slot, seed=profile.configuration.seed
                    )
                    if (plan.block_id, plan.schedule_seed) != expected:
                        raise ValueError("ablation calibration differs from its fixed schedule")
                block = block_map[plan.block_id]
                previous_time = (
                    block.attempts[-1].observation.recorded_at if block.attempts else plan.frozen_at
                )
        for child, plan in zip(state.members, state.confirmation_plans, strict=False):
            run = runs.get(child.run_id)
            if run is None or state.confirmation_opened_at is None:
                raise ValueError("ablation final manifest requires every calibrated child")
            expected = make_confirmation_plan(
                run_id=child.run_id,
                procedure=child.procedure,
                identity=run.original_identity,
                reference_candidate_digest=child.reference.digest,
                candidate_digest=child.candidate.digest,
                selected_at=state.selected_at,
                frozen_at=state.confirmation_opened_at,
                provider_calls_per_attempt=cost.provider_calls,
            )
            if plan != expected:
                raise ValueError(
                    "ablation final plan differs from its frozen original/context pair"
                )
        calibrations, activity = validate_collection_order(
            tuple(children),
            self.runs,
            self.blocks,
            eligible=self.block_eligible,
            inter_attempt_delay_seconds=profile.configuration.limits.inter_attempt_delay_seconds,
            label="ablation",
        )
        if (activity or state.phase not in {"calibration", "stopped"}) and (
            len(calibrations) != len(state.members)
            or any(
                not progress.archived or not block.complete or not self.block_eligible(block)
                for progress, block in calibrations
            )
            or any(
                not calibration_matches(block, preservation=child.slot == "preservation")
                for child, (_, block) in zip(state.members, calibrations, strict=True)
            )
        ):
            raise ValueError("ablation progression requires complete eligible calibration")
        if state.confirmation_opened_at is not None and any(
            item.observation.recorded_at > state.confirmation_opened_at
            for _, block in calibrations
            for item in block.attempts
        ):
            raise ValueError("ablation confirmation precedes its calibration")
        if (
            state.calibration_review_digest is not None
            and state.calibration_review_digest
            != content_digest([block.model_dump(mode="json") for _, block in calibrations])
        ):
            raise ValueError("ablation review differs from its recorded calibration")
        if state.phase == "complete":
            if len(runs) != len(children):
                raise ValueError("complete ablation requires every child")
            for child, plan in zip(state.members, state.confirmation_plans, strict=True):
                run = runs[child.run_id]
                block = block_map.get(plan.block_id)
                progress = next(
                    (progress for progress in run.blocks if progress.plan == plan), None
                )
                if (
                    run.pending is not None
                    or run.selection is None
                    or block is None
                    or progress is None
                    or not progress.archived
                    or not block.complete
                    or not self.block_eligible(block)
                ):
                    raise ValueError(
                        "complete ablation requires all archived eligible final evidence"
                    )
        return self

    def block_eligible(self, block: SamplingBlockEvidence) -> bool:
        profile = self.state.profile
        return family_block_eligible(
            block,
            started_at=self.state.started_at,
            max_wall_time_seconds=profile.configuration.limits.max_wall_time_seconds,
            model_requested=profile.execution_plan.model_requested,
        ) and all(
            block.plan.role != "confirmation"
            or (
                self.state.confirmation_opened_at is not None
                and (
                    item.observation.recorded_at - self.state.confirmation_opened_at
                ).total_seconds()
                < profile.configuration.freshness_seconds
            )
            for item in block.attempts
        )

    def validate_for_case(self, evidence: CaseEvidence) -> None:
        """Re-derive source binding and reconstructed input identities without execution.

        Current native configuration admission and actual delivery remain runtime checks.
        """
        from ithrl.ablation.preparation import validate_ablation_profile

        validate_ablation_profile(evidence, self.state.profile)
        # Pure binding re-derives every closure, alias and reconstructed-input hash.
        # It never establishes actual native delivery or current configuration admission.

    def confirmation(self) -> MinimalityConfirmation:
        """Release all marginal diagnostics only after the complete eligible family."""
        unresolved = MinimalityConfirmation(None, None, None, None)
        if self.state.phase != "complete":
            return unresolved
        run_map = {run.run_id: run for run in self.runs}
        block_map = {block.plan.block_id: block for block in self.blocks}
        samples: list[tuple[BinomialSample, BinomialSample]] = []
        for child, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            run, block = run_map.get(child.run_id), block_map.get(plan.block_id)
            if run is None or block is None or run.pending is not None or run.selection is None:
                return unresolved
            expected = SampledFinalSelection(
                checkpoint_digest=self.state.selection_digest,
                selected_at=self.state.selected_at,
                plan=plan,
            )
            progress = next((p for p in run.blocks if p.plan == plan), None)
            if (
                run.selection != expected
                or progress is None
                or not progress.archived
                or not block.complete
                or not self.block_eligible(block)
            ):
                return unresolved
            samples.append(
                (
                    BinomialSample(block.original_counts.matches, block.original_counts.valid),
                    BinomialSample(block.candidate_counts.matches, block.candidate_counts.valid),
                )
            )
        config = self.state.profile.configuration
        return confirm_minimality(
            tuple(samples),
            required=config.confirmation_targets(len(self.state.profile.neighbors)),
            alpha=config.alpha,
            margin=config.margin,
        )


def ablation_root_report(profile: AblationProfile) -> list[dict[str, Any]]:
    """Show every root disposition without exposing caller-controlled node text."""
    return [
        {
            "root_digest": content_digest(root.context_id),
            "neighbor_slot": root.neighbor_slot,
            "exclusion": root.exclusion,
            "total_removed_count": len(root.removed_context_ids),
            "incremental_removed_count": len(root.incremental_removed_context_ids),
        }
        for root in profile.roots
    ]


def ablation_report(evidence: AblationEvidence) -> dict[str, Any]:
    """Content-safe complete-domain report; marginal gates never become separate claims."""
    state, profile = evidence.state, evidence.state.profile
    config = profile.configuration
    verdict = evidence.confirmation()
    totals = family_usage(evidence.runs, evidence.blocks, now=evidence.recorded_at)
    members = []
    for index, child in enumerate(state.members):
        blocks = [block for block in evidence.blocks if block.plan.procedure == child.procedure]
        members.append(
            {
                "slot": child.slot,
                "candidate_digest": child.candidate.digest,
                "materialization_digest": child.materialization_digest,
                "materialization_digest_status": "recorded-unverified"
                if profile.execution_plan.candidate_materialization == "source-backed"
                else "recorded",
                "retained_count": len(child.candidate.retained_context_ids),
                "removed_count": len(child.candidate.removed_context_ids),
                "counts": {
                    block.plan.role: {
                        "original": block.original_counts.model_dump(mode="json"),
                        "tested": block.candidate_counts.model_dump(mode="json"),
                    }
                    for block in blocks
                },
                "marginal_bound": None
                if verdict.marginal_bounds is None
                else verdict.marginal_bounds[index],
                "numerical_gate": None
                if verdict.numerical_gates is None
                else verdict.numerical_gates[index],
                "observed_difference": None
                if verdict.differences is None
                else verdict.differences[index],
            }
        )
    return {
        "schema_version": 1,
        "kind": "ablation-result",
        "run_id": state.run_id,
        "phase": state.phase,
        "refusal": state.refusal,
        "status": "minimality-confirmed" if verdict.confirmed else "unresolved",
        "confirmed": verdict.confirmed,
        "margin": config.margin,
        "alpha": config.alpha,
        "tail_error": config.alpha / 2,
        "method": "complete-neighborhood-intersection-union",
        "original_samples": config.original_samples,
        "candidate_samples": config.candidate_samples,
        "neighbor_samples": config.neighbor_samples,
        "neighbor_count": len(profile.neighbors),
        "roots": ablation_root_report(profile),
        "members": members,
        "selection_status": profile.selection_status,
        "selected_from_result": profile.selected_from_result,
        "selection_profile_compatible": profile.selection_profile_compatible,
        "historical_confirmation_sample_credit": 0,
        "background_edit": "paragraph-removal"
        if profile.selected_candidate.mutation.edits
        else "none",
        "usage": totals,
        "max_provider_calls": config.limits.max_provider_calls,
        "max_wall_time_seconds": config.limits.max_wall_time_seconds,
        "pending_dispatches": sum(run.pending is not None for run in evidence.runs),
        "wall_time_seconds": (evidence.recorded_at - state.started_at).total_seconds(),
        "interpretation": "The complete declared neighborhood satisfies the original-relative minimality conjunction."
        if verdict.confirmed
        else "Minimality remains unresolved; failed preservation or incomplete evidence establishes no necessity claim.",
        "assumptions": "Independent stationary valid Bernoulli attempts under the frozen target and profile; fresh original observations for every pair.",
        "limits": "One conjunction only. Marginal bounds and gates are diagnostics, not standalone findings; no global optimality, historical cause or protected-material necessity claim.",
    }


def load_ablation_result(path: Path, case_evidence: CaseEvidence | None = None) -> AblationEvidence:
    try:
        result = AblationEvidence.model_validate_json(
            read_private_json(path.absolute(), max_bytes=MAX_ABLATION_BYTES)
        )
        if case_evidence is not None:
            result.validate_for_case(case_evidence)
        return result
    except (OSError, ValueError):
        raise ValueError("cannot load private ablation evidence") from None


def _validate_extension(previous: AblationEvidence, result: AblationEvidence) -> None:
    old, new = previous.state, result.state
    stages = ("calibration", "review", "confirmation", "complete")
    if (
        old.family_digest != new.family_digest
        or old.members != new.members
        or old.started_at != new.started_at
        or old.observation_store != new.observation_store
        or old.observation_store_identity != new.observation_store_identity
        or old.implementation_digest != new.implementation_digest
        or result.recorded_at < previous.recorded_at
        or (old.confirmation_plans and old.confirmation_plans != new.confirmation_plans)
        or (
            old.confirmation_opened_at is not None
            and old.confirmation_opened_at != new.confirmation_opened_at
        )
        or (
            old.calibration_review_digest is not None
            and old.calibration_review_digest != new.calibration_review_digest
        )
        or new.initialized_children[: len(old.initialized_children)] != old.initialized_children
        or (old.phase in {"complete", "stopped"} and old != new)
        or (
            old.phase in stages
            and new.phase in stages
            and stages.index(new.phase) < stages.index(old.phase)
        )
    ):
        raise ValueError("ablation snapshot cannot replace its frozen history")
    validate_family_extension(
        previous.runs, previous.blocks, result.runs, result.blocks, label="ablation"
    )


def write_ablation_result(path: Path, evidence: AblationEvidence) -> Path:
    result = AblationEvidence.model_validate_json(evidence.model_dump_json())
    return write_family_snapshot(
        path,
        result.model_dump_json(indent=2) + "\n",
        max_bytes=MAX_ABLATION_BYTES,
        validate_previous=lambda previous: _validate_extension(
            load_ablation_result(previous), result
        ),
        label="ablation",
    )
