"""Private four-cell evidence, strict offline interpretation and snapshot extension."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ithrl.case import CaseEvidence
from ithrl.context import content_digest
from ithrl.execution import ExecutionPlanMetadata
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.families.collection import make_confirmation_plan
from ithrl.families.contracts import Contract
from ithrl.families.results import (
    family_block_eligible,
    validate_collection_order,
    validate_family_extension,
    validate_family_observations,
    write_family_snapshot,
)
from ithrl.families.storage import read_private_json, validate_child_intent
from ithrl.interactions.contracts import (
    CELL_NAMES,
    MAX_INTERACTION_BYTES,
    CellName,
    InteractionState,
)
from ithrl.interactions.inference import InteractionConfirmation, confirm_interaction
from ithrl.interactions.storage import initial_child_state
from ithrl.observations import SamplingBlockEvidence
from ithrl.run_state import SampledFinalSelection, SampledRunState, SampledRunStateFile
from ithrl.statistics import BinomialSample


class InteractionEvidence(Contract):
    """Observations remain authoritative; a stored status never supplies a verdict."""

    schema_version: Literal[1] = 1
    kind: Literal["interaction-evidence"] = "interaction-evidence"
    state: InteractionState = Field(repr=False)
    runs: tuple[SampledRunState, ...] = Field(repr=False)
    blocks: tuple[SamplingBlockEvidence, ...] = Field(repr=False)
    execution_metadata: ExecutionPlanMetadata
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("interaction evidence time requires an offset")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_evidence(self) -> InteractionEvidence:
        state, profile = self.state, self.state.profile
        if (
            self.execution_metadata != profile.execution_plan.inspection_metadata
            or state.started_at > self.recorded_at
            or (
                state.confirmation_opened_at is not None
                and state.confirmation_opened_at > self.recorded_at
            )
        ):
            raise ValueError("interaction evidence differs from its frozen lifecycle")
        children = {child.run_id: child for child in state.members}
        runs = {run.run_id: run for run in self.runs}
        if len(runs) != len(self.runs) or not runs.keys() <= children.keys():
            raise ValueError("interaction evidence has duplicate or foreign child runs")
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
            label="interaction",
        )
        block_map = {block.plan.block_id: block for block in self.blocks}
        for run in self.runs:
            child = children[run.run_id]
            validate_child_intent(
                run, initial_child_state(state, child, cost=cost), prefix="interaction"
            )
            if run.selection is not None and (
                run.selection.plan not in state.confirmation_plans
                or run.selection.selected_at != state.selected_at
                or run.selection.checkpoint_digest != state.selection_digest
            ):
                raise ValueError("interaction child selection lacks frozen parent authority")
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
                    raise ValueError("interaction block differs from its cell-pair intent")
                if plan.role == "calibration":
                    seed = int(
                        content_digest(
                            {
                                "run_id": child.run_id,
                                "block_id": "calibration-" + child.slot,
                                "seed": profile.configuration.seed,
                            }
                        )[:16],
                        16,
                    )
                    if plan.block_id != "calibration-" + child.slot or plan.schedule_seed != seed:
                        raise ValueError("interaction calibration differs from its fixed schedule")
                elif plan not in state.confirmation_plans:
                    raise ValueError("interaction confirmation lacks a frozen parent plan")
                block = block_map[plan.block_id]
                previous_time = (
                    block.attempts[-1].observation.recorded_at if block.attempts else plan.frozen_at
                )
        for child, plan in zip(state.members, state.confirmation_plans, strict=False):
            run = runs.get(child.run_id)
            if run is None or state.confirmation_opened_at is None:
                raise ValueError("interaction final manifest requires every calibrated child")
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
                raise ValueError("interaction final plan differs from its frozen cell pair")
        calibrations, activity = validate_collection_order(
            tuple(children),
            self.runs,
            self.blocks,
            eligible=self.block_eligible,
            label="interaction",
        )
        if (activity or state.phase not in {"calibration", "stopped"}) and (
            len(calibrations) != 2
            or any(
                not progress.archived or not block.complete or not self.block_eligible(block)
                for progress, block in calibrations
            )
        ):
            raise ValueError("interaction progression requires complete eligible calibration")
        if state.confirmation_opened_at is not None and any(
            item.observation.recorded_at > state.confirmation_opened_at
            for _, block in calibrations
            for item in block.attempts
        ):
            raise ValueError("interaction confirmation precedes its calibration")
        if (
            state.calibration_review_digest is not None
            and state.calibration_review_digest
            != content_digest([block.model_dump(mode="json") for _, block in calibrations])
        ):
            raise ValueError("interaction review differs from its recorded calibration")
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
        """Re-derive all four contexts and fixed background without a runner or SQLite."""
        from ithrl.interactions.preparation import validate_interaction_profile

        validate_interaction_profile(evidence, self.state.profile)
        if evidence.has_request:
            expected = tuple(
                content_digest(
                    evidence.materialize(
                        cell.candidate.removed_context_ids, mutation=cell.candidate.mutation
                    )
                )
                for cell in self.state.profile.cells
            )
            recorded = tuple(
                digest
                for child in self.state.members
                for digest in (child.reference_materialization_digest, child.materialization_digest)
            )
            if expected != recorded:
                raise ValueError("interaction materializations differ from their immutable source")

    def confirmation(self) -> InteractionConfirmation:
        """Release inference only for the complete, archived, eligible four-cell family."""
        unresolved = InteractionConfirmation(None, None, None, None)
        if self.state.phase != "complete":
            return unresolved
        run_map = {run.run_id: run for run in self.runs}
        block_map = {block.plan.block_id: block for block in self.blocks}
        samples: list[BinomialSample] = []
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
            samples.extend(
                (
                    BinomialSample(block.original_counts.matches, block.original_counts.valid),
                    BinomialSample(block.candidate_counts.matches, block.candidate_counts.valid),
                )
            )
        config = self.state.profile.configuration
        return confirm_interaction(
            tuple(samples),
            required=(config.samples,) * 4,
            alpha=config.alpha,
            threshold=config.threshold,
            direction=config.direction,
        )


def interaction_report(
    evidence: InteractionEvidence, *, cell: CellName | None = None
) -> dict[str, Any]:
    if cell is not None and cell not in CELL_NAMES:
        raise ValueError("cell must identify 11, 10, 01 or 00")
    state, config = evidence.state, evidence.state.profile.configuration
    verdict = evidence.confirmation()
    usage = [
        SampledRunStateFile._usage(
            run,
            (),
            tuple(
                block for block in evidence.blocks if block.plan.procedure == run.family_collection
            ),
            now=evidence.recorded_at,
        )
        for run in evidence.runs
    ]
    totals = {
        key: sum(getattr(item, key) for item in usage)
        for key in (
            "actual_provider_calls",
            "possible_provider_calls",
            "pending_provider_calls",
            "charged_provider_calls",
            "known_tokens",
            "unknown_token_attempts",
            "unknown_provider_attempts",
            "pending_runner_seconds",
            "unknown_runner_attempts",
        )
    }
    cells = []
    for index, name in enumerate(CELL_NAMES):
        if cell is not None and name != cell:
            continue
        child = state.members[index // 2]
        blocks = [block for block in evidence.blocks if block.plan.procedure == child.procedure]
        counts = {}
        for block in blocks:
            count = block.original_counts if index % 2 == 0 else block.candidate_counts
            counts[block.plan.role] = count.model_dump(mode="json")
        candidate = state.profile.cells[index].candidate
        cells.append(
            {
                "cell": name,
                "candidate_digest": candidate.digest,
                "materialization_digest": child.reference_materialization_digest
                if index % 2 == 0
                else child.materialization_digest,
                "retained_count": len(candidate.retained_context_ids),
                "removed_count": len(candidate.removed_context_ids),
                "counts": counts,
            }
        )
    return {
        "schema_version": 1,
        "kind": "interaction-result",
        "run_id": state.run_id,
        "phase": state.phase,
        "refusal": state.refusal,
        "estimand": "J=p11-p10-p01+p00",
        "scale": "probability",
        "direction": config.direction,
        "threshold": config.threshold,
        "alpha": config.alpha,
        "tail_error": config.alpha / 4,
        "samples_per_cell": config.samples,
        "cells": cells,
        "confirmed": verdict.confirmed,
        "estimate": verdict.estimate,
        "directional_lower_bound": verdict.lower_bound,
        "cell_bounds": verdict.cell_bounds,
        "usage": totals,
        "max_provider_calls": config.limits.max_provider_calls,
        "max_wall_time_seconds": config.limits.max_wall_time_seconds,
        "pending_dispatches": sum(run.pending is not None for run in evidence.runs),
        "wall_time_seconds": (evidence.recorded_at - state.started_at).total_seconds(),
        "interpretation": (
            "The prespecified directional interaction exceeds its threshold."
            if verdict.confirmed
            else "Interaction remains unresolved; this does not establish no interaction."
        ),
        "assumptions": "Independent stationary valid Bernoulli attempts under the frozen four-context profile; no sample sharing.",
        "limits": "A probability-scale context contrast does not establish historical cause, individual necessity or a logical mechanism.",
    }


def load_interaction_result(
    path: Path, case_evidence: CaseEvidence | None = None
) -> InteractionEvidence:
    try:
        result = InteractionEvidence.model_validate_json(
            read_private_json(path.absolute(), max_bytes=MAX_INTERACTION_BYTES)
        )
        if case_evidence is not None:
            result.validate_for_case(case_evidence)
        return result
    except (OSError, ValueError):
        raise ValueError("cannot load private interaction evidence") from None


def _validate_extension(previous: InteractionEvidence, result: InteractionEvidence) -> None:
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
        or (old.phase in {"complete", "stopped"} and old != new)
        or (
            old.phase in stages
            and new.phase in stages
            and stages.index(new.phase) < stages.index(old.phase)
        )
    ):
        raise ValueError("interaction snapshot cannot replace its frozen history")
    validate_family_extension(
        previous.runs, previous.blocks, result.runs, result.blocks, label="interaction"
    )


def write_interaction_result(path: Path, evidence: InteractionEvidence) -> Path:
    result = InteractionEvidence.model_validate_json(evidence.model_dump_json())
    return write_family_snapshot(
        path,
        result.model_dump_json(indent=2) + "\n",
        max_bytes=MAX_INTERACTION_BYTES,
        validate_previous=lambda previous: _validate_extension(
            load_interaction_result(previous), result
        ),
        label="interaction",
    )
