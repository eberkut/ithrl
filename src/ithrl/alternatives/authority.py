"""Parent-owned dispatch admission and accounting for one alternative family."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

from ithrl.alternatives.contracts import AlternativesError, AlternativesState, FamilyChild
from ithrl.alternatives.storage import (
    AlternativesStateFile,
    initial_child_state,
    read_private_json,
    validate_child_intent,
)
from ithrl.case import CaseWorkspace
from ithrl.context import content_digest
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.observations import (
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    sampling_schedule,
)
from ithrl.run_state import SampledFinalSelection, SampledRunState, SampledRunStateFile
from ithrl.runner import prepare_candidate


@dataclass(frozen=True)
class _ChildEvidence:
    child: FamilyChild
    state: SampledRunState
    blocks: tuple[SamplingBlockEvidence, ...]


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

    def _state(self, store: ObservationStore) -> AlternativesState:
        self.state_file.require_lock()
        if store.path.absolute() != self.store.path.absolute():
            raise AlternativesError("alternative-observation-store-mismatch")
        return self.state_file.load(store)

    def _runs(self, state: AlternativesState) -> tuple[_ChildEvidence, ...]:
        runs: list[_ChildEvidence] = []
        config = state.profile.configuration
        for child in (state.discovery, *state.members):
            file = self.state_file.child_file(state, child)
            if not os.path.lexists(file.path):
                continue  # A committed creation intent still reserves all of its work.
            try:
                run = SampledRunState.model_validate_json(read_private_json(file.path))
                _, blocks = SampledRunStateFile._validate_authority(run, self.store)
            except ValueError:
                raise AlternativesError("alternative-child-evidence-invalid") from None
            validate_child_intent(run, initial_child_state(state, child, cost=self.cost))
            if (
                child.procedure.background != config.background
                or child.procedure.freshness_seconds != config.freshness_seconds
                or child.procedure.confirmation.original.required_valid != config.original_samples
                or child.procedure.confirmation.candidate.required_valid != config.candidate_samples
                or child.candidate
                != prepare_candidate(
                    self._evidence,
                    state.profile.execution_plan,
                    child.candidate.removed_context_ids,
                    mutation=config.background,
                )
            ):
                raise AlternativesError("alternative-child-intent-mismatch")
            runs.append(_ChildEvidence(child, run, blocks))
        return tuple(runs)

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
                    (*proposal.base_removals, *proposal.requested_removals),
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
            holdout = content_digest({"run_id": member.run_id, "role": "confirmation"})
            seed = int(holdout[:16], 16)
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
                or final.role != "confirmation"
                or final.procedure != member.procedure
                or final.block_id != "confirmation-" + holdout
                or final.schedule_seed != seed
                or final.schedule
                != sampling_schedule(
                    member.procedure.confirmation.original.max_attempts,
                    member.procedure.confirmation.candidate.max_attempts,
                    seed,
                )
                or final.original_identity != run.state.original_identity
                or final.candidate_identity != run.state.original_identity
                or final.original_candidate_digest != state.profile.original.digest
                or final.candidate_digest != member.candidate.digest
                or final.provider_calls_per_attempt != run.state.provider_calls_per_attempt
                or final.selected_at != state.selected_at
                or final.frozen_at != state.confirmation_opened_at
            ):
                raise AlternativesError("alternative-confirmation-manifest-invalid")
            if member == child and final != plan:
                raise AlternativesError("alternative-confirmation-plan-mismatch")
            calibration.append(run.blocks[0].model_dump(mode="json"))
        if state.calibration_review_digest != content_digest(calibration):
            raise AlternativesError("alternative-calibration-review-mismatch")

    def pacing_delay(self, *, now: datetime) -> float:
        state = self._state(self.store)
        return self._delay(state, self._runs(state), now)

    @staticmethod
    def _delay(state: AlternativesState, runs: tuple[_ChildEvidence, ...], now: datetime) -> float:
        latest = max(
            (
                attempt.observation.recorded_at
                for run in runs
                for block in run.blocks
                for attempt in block.attempts
            ),
            default=None,
        )
        if latest is None:
            return 0.0
        if now < latest:
            raise AlternativesError("alternative-clock-precedes-progress")
        return max(
            0.0,
            state.profile.configuration.limits.inter_attempt_delay_seconds
            - (now - latest).total_seconds(),
        )

    @staticmethod
    def _remaining(run: _ChildEvidence | None, role: str, total: int) -> int:
        if run is None:
            return total
        spent = sum(len(block.attempts) for block in run.blocks if block.plan.role == role)
        if run.state.pending is not None and run.state.blocks[-1].plan.role == role:
            spent += 1
        return max(0, total - spent)

    def _capacity(
        self,
        state: AlternativesState,
        runs: tuple[_ChildEvidence, ...],
        *,
        now: datetime,
        current_remaining: int,
    ) -> str | None:
        if now.tzinfo is None or now.utcoffset() is None or now < state.started_at:
            raise AlternativesError("alternative-clock-invalid")
        config = state.profile.configuration
        holdout = config.original_samples + config.candidate_samples
        if state.phase in {"initial-calibration", "discovery"}:
            reserve = config.k_max * (6 + holdout)
            if state.phase == "initial-calibration":
                discovery = next((run for run in runs if run.child.slot == "discovery"), None)
                reserve += self._remaining(discovery, "calibration", 3)
            else:
                reserve += current_remaining
        elif state.phase in {"calibration", "review", "confirmation"}:
            reserve = 0
            for child in state.members:
                run = next((run for run in runs if run.child == child), None)
                reserve += self._remaining(run, "calibration", 6)
                reserve += self._remaining(run, "confirmation", holdout)
        else:
            return "alternative-family-terminal"
        usage = [SampledRunStateFile._usage(run.state, (), run.blocks, now=now) for run in runs]
        calls = sum(item.charged_provider_calls for item in usage)
        pending = sum(item.pending_runner_seconds for item in usage)
        if calls + reserve * self.cost.provider_calls > config.limits.max_provider_calls:
            return "alternative-provider-call-budget"
        pauses = 0.0
        if reserve:
            delay = config.limits.inter_attempt_delay_seconds
            # A pending attempt has no completion time yet. Every later attempt
            # still needs a complete pause after that unresolved completion.
            pauses = (
                reserve * delay
                if any(run.state.pending is not None for run in runs)
                else self._delay(state, runs, now) + (reserve - 1) * delay
            )
        duration = pending + reserve * self.cost.runner_seconds + pauses
        if (
            now - state.started_at
        ).total_seconds() + duration > config.limits.max_wall_time_seconds:
            return "alternative-wall-time-budget"
        if state.phase == "confirmation":
            if state.confirmation_opened_at is None:
                raise AlternativesError("alternative-confirmation-manifest-invalid")
            if (
                now - state.confirmation_opened_at
            ).total_seconds() + duration >= config.freshness_seconds:
                return "alternative-confirmation-freshness"
        return None

    def admit(
        self,
        *,
        state_file: SampledRunStateFile,
        store: ObservationStore,
        plan: SamplingBlockPlan,
        now: datetime,
        remaining_attempts: int,
        attempt_cost: SamplingAttemptCost,
    ) -> str | None:
        state, runs = self._validate_bound_child(
            state_file=state_file, store=store, plan=plan, now=now
        )
        if attempt_cost != self.cost:
            raise AlternativesError("alternative-attempt-cost-mismatch")
        if any(run.state.pending is not None for run in runs):
            return "alternative-unresolved-dispatch"
        member_index = next(
            (
                index
                for index, member in enumerate(state.members)
                if self.state_file.child_file(state, member).path == state_file.path
            ),
            None,
        )
        if member_index is not None:
            for member in state.members[:member_index]:
                earlier = next((run for run in runs if run.child == member), None)
                if earlier is None:
                    return "alternative-earlier-member-incomplete"
                index = next(
                    (
                        index
                        for index, block in enumerate(earlier.blocks)
                        if block.plan.role == plan.role
                    ),
                    None,
                )
                if index is None or not (
                    earlier.blocks[index].complete
                    and earlier.blocks[index].eligible
                    and earlier.state.blocks[index].archived
                ):
                    return "alternative-earlier-member-incomplete"
        if plan.role == "confirmation":
            if state.selected_at is None:
                raise AlternativesError("alternative-selection-missing")
            for run in runs:
                if run.child.slot == "discovery":
                    continue
                final = state.confirmation_plans[state.members.index(run.child)]
                expected = SampledFinalSelection(
                    checkpoint_digest=state.selection_digest,
                    selected_at=state.selected_at,
                    plan=final,
                )
                if run.state.selection != expected:
                    return "alternative-confirmation-not-ready"
        return self._capacity(state, runs, now=now, current_remaining=remaining_attempts)
