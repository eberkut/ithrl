"""Parent-owned dispatch admission and accounting for one alternative family."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from ithrl.alternatives.contracts import AlternativesError, AlternativesState, FamilyChild
from ithrl.alternatives.search import DiscoveryProposal
from ithrl.alternatives.storage import (
    AlternativesStateFile,
    initial_child_state,
    read_private_json,
)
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
from ithrl.observations import (
    ObservationStore,
    SamplingBlockPlan,
)
from ithrl.run_state import FamilyAdmission, SampledRunStateFile
from ithrl.runner import prepare_candidate

type _ChildEvidence = FamilyRun[FamilyChild]


class FamilyAuthority:
    """Require a held parent lock; a child file or digest alone grants no dispatch.

    Sibling files are read under the parent lock without acquiring another child
    or store lock. Every legitimate child mutation also requires this parent.
    The current child collector already owns its child and observation-store locks.
    """

    def __init__(
        self,
        state_file: AlternativesStateFile,
        store: ObservationStore,
        *,
        cost: SamplingAttemptCost,
    ) -> None:
        state_file.require_lock()
        state = state_file.load(store)
        expected = sampling_attempt_cost(
            state.profile.execution_plan.capability, state.profile.execution_plan.resource_limits
        )
        if cost != expected:
            raise AlternativesError("alternative-attempt-cost-mismatch")
        self.state_file = state_file
        self.store = store
        self.cost = cost
        self._evidence = CaseWorkspace.open(state.profile.case_path).load()
        if self._evidence.digest != state.profile.original.case_digest:
            raise AlternativesError("alternative-source-changed")
        self._fixed, self._owners = self._evidence.removal_domain()

    def proposal_closure(self, proposal: DiscoveryProposal) -> frozenset[str]:
        """Bind the engine and each dispatch to the same verified source groups."""
        removed = proposal.closure(self._evidence.context, self._owners)
        if removed & self._fixed:
            raise AlternativesError("alternative-plan-binding-mismatch")
        return removed

    def _state(self, store: ObservationStore) -> AlternativesState:
        self.state_file.require_lock()
        if store.path.absolute() != self.store.path.absolute():
            raise AlternativesError("alternative-observation-store-mismatch")
        return self.state_file.load(store)

    def _runs(self, state: AlternativesState) -> tuple[_ChildEvidence, ...]:
        config = state.profile.configuration
        runs = read_family_runs(
            (state.discovery, *state.members),
            child_file=lambda child: self.state_file.child_file(state, child),
            expected_state=lambda child: initial_child_state(state, child, cost=self.cost),
            store=self.store,
            read_json=read_private_json,
            error=AlternativesError,
            runner_seconds=self.cost.runner_seconds,
            prefix="alternative",
        )
        for current in runs:
            child = current.child
            removed = child.candidate.removed_context_ids
            if (
                child.procedure.background != config.background
                or child.procedure.freshness_seconds != config.freshness_seconds
                or child.procedure.confirmation.original.required_valid != config.original_samples
                or child.procedure.confirmation.candidate.required_valid != config.candidate_samples
                or not self._fixed.isdisjoint(removed)
                or child.candidate
                != prepare_candidate(
                    self._evidence,
                    state.profile.execution_plan,
                    self._evidence.context.dependency_closure(removed, removal_owners=self._owners),
                    mutation=config.background,
                )
            ):
                raise AlternativesError("alternative-child-intent-mismatch")
        return runs

    def validate(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
    ) -> None:
        self._validate_bound_child(state_file=state_file, store=store, plan=plan, now=now)

    def _validate_bound_child(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
    ) -> tuple[AlternativesState, tuple[_ChildEvidence, ...]]:
        state = self._state(store)
        state_file._require_lock(store)
        children = (state.discovery, *state.members)
        child = next(
            (
                child
                for child in children
                if self.state_file.child_file(state, child).path == state_file.path
            ),
            None,
        )
        if child is None:
            raise AlternativesError("alternative-foreign-child")
        runs = self._runs(state)
        current = next((run for run in runs if run.child == child), None)
        # _runs just resolved this canonical child's exact state and observations
        # under the held parent/current-child/store locks. Reuse that one fresh
        # read throughout this synchronous admission; no callback or wait intervenes.
        if current is None:
            raise AlternativesError("alternative-child-intent-mismatch")
        if now.tzinfo is None or now.utcoffset() is None or now < state.started_at:
            raise AlternativesError("alternative-clock-invalid")
        if plan.frozen_at > now:
            raise AlternativesError("alternative-clock-precedes-plan")
        if (
            plan.procedure != child.procedure
            or plan.original_identity != current.state.original_identity
            or plan.candidate_identity != current.state.original_identity
            or plan.original_candidate_digest != state.profile.original.digest
            or plan.provider_calls_per_attempt != self.cost.provider_calls
        ):
            raise AlternativesError("alternative-plan-binding-mismatch")
        existing = next(
            (block.plan for block in current.blocks if block.plan.block_id == plan.block_id), None
        )
        if existing is not None and existing != plan:
            raise AlternativesError("alternative-frozen-plan-changed")
        if plan.role == "confirmation":
            self._validate_confirmation(state, child, plan, runs)
            return state, runs
        if child.slot == "discovery":
            if plan.role == "calibration" and state.phase == "initial-calibration":
                candidate = child.candidate
                block_id = "calibration-discovery"
            elif (
                plan.role == "discovery"
                and state.phase == "discovery"
                and state.active_proposal is not None
            ):
                proposal = state.active_proposal
                candidate = prepare_candidate(
                    self._evidence,
                    state.profile.execution_plan,
                    self.proposal_closure(proposal),
                    mutation=state.profile.configuration.background,
                )
                block_id = f"discovery-{len(state.trials):02d}"
            else:
                raise AlternativesError("alternative-discovery-phase-mismatch")
        elif plan.role == "calibration" and state.phase == "calibration":
            if state.selected_at is None or plan.frozen_at < state.selected_at:
                raise AlternativesError("alternative-calibration-precedes-selection")
            candidate = child.candidate
            block_id = "calibration-" + child.slot
        else:
            raise AlternativesError("alternative-calibration-phase-mismatch")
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
            or plan.candidate_digest != candidate.digest
        ):
            raise AlternativesError("alternative-plan-binding-mismatch")
        return state, runs

    @staticmethod
    def _validate_confirmation(
        state: AlternativesState,
        child: FamilyChild,
        plan: SamplingBlockPlan,
        runs: tuple[_ChildEvidence, ...],
    ) -> None:
        if state.phase != "confirmation" or child.slot == "discovery":
            raise AlternativesError("alternative-confirmation-phase-mismatch")
        calibration = []
        for member, final in zip(state.members, state.confirmation_plans, strict=True):
            run = next((run for run in runs if run.child == member), None)
            if (
                run is None
                or not run.blocks
                or run.blocks[0].plan.role != "calibration"
                or not run.state.blocks[0].archived
                or not run.blocks[0].complete
                or not run.blocks[0].eligible
                or run.blocks[0].original_counts.matches < 2
                or run.blocks[0].candidate_counts.matches < 2
                or state.selected_at is None
                or run.blocks[0].plan.frozen_at < state.selected_at
                or any(
                    attempt.observation.recorded_at > final.frozen_at
                    for attempt in run.blocks[0].attempts
                )
                or state.confirmation_opened_at is None
                or final
                != make_confirmation_plan(
                    run_id=member.run_id,
                    procedure=member.procedure,
                    identity=run.state.original_identity,
                    reference_candidate_digest=state.profile.original.digest,
                    candidate_digest=member.candidate.digest,
                    selected_at=state.selected_at,
                    frozen_at=state.confirmation_opened_at,
                    provider_calls_per_attempt=run.state.provider_calls_per_attempt,
                )
            ):
                raise AlternativesError("alternative-confirmation-manifest-invalid")
            if member == child and final != plan:
                raise AlternativesError("alternative-confirmation-plan-mismatch")
            calibration.append(run.blocks[0].model_dump(mode="json"))
        if state.calibration_review_digest != content_digest(calibration):
            raise AlternativesError("alternative-calibration-review-mismatch")

    _remaining = staticmethod(remaining_attempts)

    def _capacity(
        self,
        state: AlternativesState,
        runs: tuple[_ChildEvidence, ...],
        *,
        now: datetime,
        current_remaining: int,
    ) -> str | None:
        """Compute capacity after bound-child validation establishes phase and clock."""

        config = state.profile.configuration
        holdout = config.original_samples + config.candidate_samples
        if state.phase in {"initial-calibration", "discovery"}:
            reserve = config.k_max * (6 + holdout)
            if state.phase == "initial-calibration":
                discovery = next((run for run in runs if run.child.slot == "discovery"), None)
                reserve += self._remaining(discovery, "calibration", 3)
            else:
                reserve += current_remaining
        else:
            reserve = 0
            for child in state.members:
                run = next((run for run in runs if run.child == child), None)
                reserve += self._remaining(run, "calibration", 6)
                reserve += self._remaining(run, "confirmation", holdout)
        return family_capacity(
            runs,
            now=now,
            started_at=state.started_at,
            confirmation_opened_at=(
                state.confirmation_opened_at if state.phase == "confirmation" else None
            ),
            freshness_seconds=config.freshness_seconds,
            max_provider_calls=config.limits.max_provider_calls,
            max_wall_time_seconds=config.limits.max_wall_time_seconds,
            cost=self.cost,
            reserve=reserve,
            inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
            error=AlternativesError,
            prefix="alternative",
        )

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
        state, runs = self._validate_bound_child(
            state_file=state_file, store=store, plan=plan, now=now
        )
        if attempt_cost != self.cost:
            raise AlternativesError("alternative-attempt-cost-mismatch")
        if any(run.state.pending is not None for run in runs):
            return FamilyAdmission("alternative-unresolved-dispatch")
        member_index = next(
            (
                index
                for index, member in enumerate(state.members)
                if self.state_file.child_file(state, member).path == state_file.path
            ),
            None,
        )
        if member_index is not None:
            refusal = previous_members_refusal(
                state.members,
                runs,
                member_index=member_index,
                role=plan.role,
                prefix="alternative",
            )
            if refusal is not None:
                return FamilyAdmission(refusal)
        if plan.role == "confirmation":
            refusal = final_selections_refusal(
                state.members,
                runs,
                state.confirmation_plans,
                selection_digest=state.selection_digest,
                selected_at=cast(datetime, state.selected_at),
                prefix="alternative",
            )
            if refusal is not None:
                return FamilyAdmission(refusal)
        refusal = self._capacity(state, runs, now=now, current_remaining=remaining_attempts)
        if refusal is not None:
            return FamilyAdmission(refusal)
        return FamilyAdmission(
            pacing_delay_seconds=family_pacing_delay(
                runs,
                now=now,
                delay=state.profile.configuration.limits.inter_attempt_delay_seconds,
                error=AlternativesError,
                prefix="alternative",
            )
        )
