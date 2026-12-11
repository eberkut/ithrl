"""Locked parent admission for neutral four-cell collection and one family deadline."""

from __future__ import annotations

from datetime import datetime

from ithrl.case import CaseWorkspace
from ithrl.context import content_digest
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.families.authority import (
    FamilyRun,
    family_capacity,
    family_pacing_delay,
    final_selections_refusal,
    previous_members_refusal,
    read_family_runs,
    remaining_attempts,
)
from ithrl.families.collection import make_confirmation_plan
from ithrl.families.storage import read_private_json
from ithrl.interactions.contracts import InteractionChild, InteractionError, InteractionState
from ithrl.interactions.preparation import validate_interaction_profile
from ithrl.interactions.storage import InteractionStateFile, initial_child_state
from ithrl.observations import ObservationStore, SamplingBlockPlan
from ithrl.run_state import FamilyAdmission, SampledRunStateFile


class InteractionAuthority:
    """Every child mutation requires the canonical parent; snapshots expire at waits."""

    def __init__(
        self,
        state_file: InteractionStateFile,
        store: ObservationStore,
        *,
        cost: SamplingAttemptCost,
    ) -> None:
        state_file.require_lock()
        state = state_file.load(store)
        if cost != sampling_attempt_cost(
            state.profile.execution_plan.capability, state.profile.execution_plan.resource_limits
        ):
            raise InteractionError("interaction-attempt-cost-mismatch")
        self.state_file, self.store, self.cost = state_file, store, cost
        self.evidence = CaseWorkspace.open(state.profile.case_path).load()
        validate_interaction_profile(self.evidence, state.profile)

    def _state(self, store: ObservationStore) -> InteractionState:
        self.state_file.require_lock()
        if store.path.absolute() != self.store.path.absolute():
            raise InteractionError("interaction-observation-store-mismatch")
        return self.state_file.load(store)

    def _runs(self, state: InteractionState) -> tuple[FamilyRun[InteractionChild], ...]:
        return read_family_runs(
            state.members,
            child_file=lambda child: self.state_file.child_file(state, child),
            expected_state=lambda child: initial_child_state(state, child, cost=self.cost),
            store=self.store,
            read_json=lambda path: read_private_json(
                path, error=InteractionError, prefix="interaction"
            ),
            error=InteractionError,
            runner_seconds=self.cost.runner_seconds,
            prefix="interaction",
        )

    def _bound(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
    ) -> tuple[InteractionState, tuple[FamilyRun[InteractionChild], ...], InteractionChild]:
        state = self._state(store)
        state_file._require_lock(store)
        child = next(
            (
                child
                for child in state.members
                if self.state_file.child_file(state, child).path == state_file.path
            ),
            None,
        )
        if child is None:
            raise InteractionError("interaction-foreign-child")
        runs = self._runs(state)
        current = next((run for run in runs if run.child == child), None)
        if current is None:
            raise InteractionError("interaction-child-intent-mismatch")
        if now.tzinfo is None or now.utcoffset() is None or now < state.started_at:
            raise InteractionError("interaction-clock-invalid")
        if plan.frozen_at > now:
            raise InteractionError("interaction-clock-precedes-plan")
        if (
            plan.procedure != child.procedure
            or plan.original_identity != current.state.original_identity
            or plan.candidate_identity != current.state.original_identity
            or plan.original_candidate_digest != child.reference.digest
            or plan.candidate_digest != child.candidate.digest
            or plan.provider_calls_per_attempt != self.cost.provider_calls
        ):
            raise InteractionError("interaction-plan-binding-mismatch")
        existing = next(
            (block.plan for block in current.blocks if block.plan.block_id == plan.block_id), None
        )
        if existing is not None and existing != plan:
            raise InteractionError("interaction-frozen-plan-changed")
        if plan.role == "confirmation":
            self._confirmation(state, child, plan, runs)
        elif plan.role == "calibration" and state.phase == "calibration":
            block_id = "calibration-" + child.slot
            seed = int(
                content_digest(
                    {
                        "run_id": child.run_id,
                        "block_id": block_id,
                        "seed": state.profile.configuration.seed,
                    }
                )[:16],
                16,
            )
            if (
                plan.block_id != block_id
                or plan.schedule_seed != seed
                or plan.frozen_at < state.selected_at
            ):
                raise InteractionError("interaction-calibration-plan-mismatch")
        else:
            raise InteractionError("interaction-calibration-phase-mismatch")
        return state, runs, child

    def _confirmation(
        self,
        state: InteractionState,
        child: InteractionChild,
        plan: SamplingBlockPlan,
        runs: tuple[FamilyRun[InteractionChild], ...],
    ) -> None:
        if state.phase != "confirmation" or state.confirmation_opened_at is None:
            raise InteractionError("interaction-confirmation-phase-mismatch")
        calibrations = []
        for member, final in zip(state.members, state.confirmation_plans, strict=True):
            run = next((run for run in runs if run.child == member), None)
            if (
                run is None
                or not run.blocks
                or run.blocks[0].plan.role != "calibration"
                or not run.state.blocks[0].archived
                or not run.blocks[0].complete
                or not run.blocks[0].eligible
                or any(
                    item.observation.recorded_at > state.confirmation_opened_at
                    for item in run.blocks[0].attempts
                )
            ):
                raise InteractionError("interaction-confirmation-manifest-invalid")
            expected = make_confirmation_plan(
                run_id=member.run_id,
                procedure=member.procedure,
                identity=run.state.original_identity,
                reference_candidate_digest=member.reference.digest,
                candidate_digest=member.candidate.digest,
                selected_at=state.selected_at,
                frozen_at=state.confirmation_opened_at,
                provider_calls_per_attempt=self.cost.provider_calls,
            )
            if final != expected or (member == child and plan != final):
                raise InteractionError("interaction-confirmation-plan-mismatch")
            calibrations.append(run.blocks[0].model_dump(mode="json"))
        if state.calibration_review_digest != content_digest(calibrations):
            raise InteractionError("interaction-calibration-review-mismatch")

    def validate(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
    ) -> None:
        self._bound(state_file=state_file, store=store, plan=plan, now=now)

    def admit(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
        remaining_attempts: int,
        attempt_cost: SamplingAttemptCost,
    ) -> FamilyAdmission:
        state, runs, child = self._bound(state_file=state_file, store=store, plan=plan, now=now)
        if attempt_cost != self.cost:
            raise InteractionError("interaction-attempt-cost-mismatch")
        if any(run.state.pending is not None for run in runs):
            return FamilyAdmission("interaction-unresolved-dispatch")
        refusal = previous_members_refusal(
            state.members,
            runs,
            member_index=state.members.index(child),
            role=plan.role,
            prefix="interaction",
        )
        if refusal is not None:
            return FamilyAdmission(refusal)
        if plan.role == "confirmation":
            refusal = final_selections_refusal(
                state.members,
                runs,
                state.confirmation_plans,
                selection_digest=state.selection_digest,
                selected_at=state.selected_at,
                prefix="interaction",
            )
            if refusal is not None:
                return FamilyAdmission(refusal)
        refusal = self._capacity(state, runs, now=now)
        if refusal is not None:
            return FamilyAdmission(refusal)
        return FamilyAdmission(
            pacing_delay_seconds=family_pacing_delay(
                runs,
                now=now,
                delay=state.profile.configuration.limits.inter_attempt_delay_seconds,
                error=InteractionError,
                prefix="interaction",
            )
        )

    def _capacity(
        self,
        state: InteractionState,
        runs: tuple[FamilyRun[InteractionChild], ...],
        *,
        now: datetime,
    ) -> str | None:
        """Compute capacity after bound-child validation establishes a live phase."""

        config = state.profile.configuration
        reserve = 0
        for child in state.members:
            run = next((run for run in runs if run.child == child), None)
            reserve += remaining_attempts(run, "calibration", 6)
            reserve += remaining_attempts(run, "confirmation", 2 * config.samples)
        return family_capacity(
            runs,
            now=now,
            started_at=state.started_at,
            confirmation_opened_at=state.confirmation_opened_at,
            freshness_seconds=config.freshness_seconds,
            max_provider_calls=config.limits.max_provider_calls,
            max_wall_time_seconds=config.limits.max_wall_time_seconds,
            cost=self.cost,
            reserve=reserve,
            inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
            error=InteractionError,
            prefix="interaction",
        )
