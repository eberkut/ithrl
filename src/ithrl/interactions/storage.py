"""Canonical private authority for a fixed four-cell interaction family."""

from __future__ import annotations

from pathlib import Path

from ithrl.case.filesystem import (
    file_identity,
    lstat_regular_file,
    prepare_private_directory,
    reject_symlink_components,
    sync_directory,
    validate_existing_root,
)
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.families.storage import PrivateFamilyFile, initial_collection_state, read_private_json
from ithrl.interactions.contracts import (
    MAX_INTERACTION_BYTES,
    InteractionChild,
    InteractionError,
    InteractionState,
    interaction_implementation_digest,
)
from ithrl.observations import (
    ObservationIdentity,
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBudgetAllowance,
)
from ithrl.run_state import SampledRunState, SampledRunStateFile


def replace_state(state: InteractionState, **changes: object) -> InteractionState:
    return InteractionState.model_validate({**state.model_dump(), **changes})


def initial_child_state(
    state: InteractionState, child: InteractionChild, *, cost: SamplingAttemptCost
) -> SampledRunState:
    config, profile = state.profile.configuration, state.profile
    final = 2 * config.samples
    return initial_collection_state(
        run_id=child.run_id,
        source_case=profile.case_path,
        observation_store=state.observation_store,
        started_at=state.started_at,
        identity=ObservationIdentity(
            case_digest=profile.original.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=profile.execution_plan.runner_fingerprint,
            execution_plan_digest=profile.execution_plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=child.procedure.digest,
        ),
        reference_candidate_digest=child.reference.digest,
        procedure=child.procedure,
        provider_calls_per_attempt=cost.provider_calls,
        allowance=SamplingBudgetAllowance(
            run_id=child.run_id,
            max_provider_calls=(6 + final) * cost.provider_calls,
            max_wall_time_seconds=config.limits.max_wall_time_seconds,
            max_candidate_comparisons=1,
            confirmation_provider_calls=final * cost.provider_calls,
            confirmation_runner_seconds=final * cost.runner_seconds,
            inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
        ),
    )


class InteractionStateFile(PrivateFamilyFile):
    """Hold parent authority before any child or observation-store lock."""

    error = InteractionError
    prefix = "interaction"
    max_bytes = MAX_INTERACTION_BYTES

    @classmethod
    def open(cls, path: Path) -> InteractionStateFile:
        reject_symlink_components(path.absolute())
        return cls(path / "interaction-state.json" if path.is_dir() else path)

    @classmethod
    def create(cls, state: InteractionState) -> InteractionStateFile:
        state = InteractionState.model_validate_json(state.model_dump_json())
        validate_existing_root(state.profile.case_path)
        runs = state.profile.case_path / ".runs"
        prepare_private_directory(runs)
        sync_directory(state.profile.case_path)
        directory = runs / state.run_id
        directory.mkdir(mode=0o700, exist_ok=False)
        instance = cls(directory / "interaction-state.json")
        with instance.acquire_lock():
            instance.write(state)
        sync_directory(runs)
        return instance

    def load(
        self, store: ObservationStore, *, require_current_implementation: bool = True
    ) -> InteractionState:
        state, _ = self.load_with_children(
            store, require_current_implementation=require_current_implementation
        )
        return state

    def load_with_children(
        self,
        store: ObservationStore,
        *,
        require_current_implementation: bool = True,
        snapshot_blocks: list[SamplingBlockEvidence] | None = None,
    ) -> tuple[InteractionState, tuple[tuple[InteractionChild, SampledRunState], ...]]:
        state = self.load_for_recovery(
            store, require_current_implementation=require_current_implementation
        )
        cost = sampling_attempt_cost(
            state.profile.execution_plan.capability, state.profile.execution_plan.resource_limits
        )
        children: list[tuple[InteractionChild, SampledRunState]] = []
        for child in state.members:
            run = self.validate_collection_child(
                self.child_file(state, child),
                initial_child_state(state, child, cost=cost),
                store,
                initialized=child.slot in state.initialized_children,
                snapshot_blocks=snapshot_blocks,
            )
            if run is not None:
                children.append((child, run))
        return state, tuple(children)

    def load_for_recovery(
        self, store: ObservationStore, *, require_current_implementation: bool = True
    ) -> InteractionState:
        """Bind the parent before SQLite recovery. Full load must follow recovery."""
        self.require_lock()
        try:
            state = InteractionState.model_validate_json(
                read_private_json(self.path, error=InteractionError, prefix="interaction")
            )
        except ValueError:
            raise InteractionError("interaction-state-invalid") from None
        expected = state.profile.case_path / ".runs" / state.run_id / "interaction-state.json"
        if self.path != expected or state.observation_store != store.path.absolute():
            raise InteractionError("interaction-state-location-mismatch")
        try:
            metadata = lstat_regular_file(store.path, label="interaction observation store")
            if file_identity(metadata) != state.observation_store_identity:
                raise InteractionError("interaction-observation-store-replaced")
        except InteractionError:
            raise
        except (OSError, ValueError):
            raise InteractionError("interaction-observation-store-unavailable") from None
        if require_current_implementation:
            self.check_implementation(
                state.implementation_digest, interaction_implementation_digest
            )
        return state

    def write(self, state: InteractionState) -> None:
        self.require_lock()
        state = InteractionState.model_validate_json(state.model_dump_json())
        expected = state.profile.case_path / ".runs" / state.run_id / "interaction-state.json"
        if self.path != expected:
            raise InteractionError("interaction-state-location-mismatch")
        self.publish_json(state)

    def child_file(self, state: InteractionState, child: InteractionChild) -> SampledRunStateFile:
        self.require_lock()
        if child not in state.members:
            raise InteractionError("interaction-foreign-child")
        return SampledRunStateFile(
            state.profile.case_path / ".runs" / child.run_id / "sampled-state.json"
        )

    def ensure_child(
        self,
        state: InteractionState,
        child: InteractionChild,
        store: ObservationStore,
        *,
        cost: SamplingAttemptCost,
    ) -> SampledRunStateFile:
        instance = self.child_file(state, child)
        if self.load(store) != state:
            raise InteractionError("interaction-child-intent-not-committed")
        if cost != sampling_attempt_cost(
            state.profile.execution_plan.capability, state.profile.execution_plan.resource_limits
        ):
            raise InteractionError("interaction-child-intent-mismatch")
        if child.slot not in state.initialized_children:
            updated = self.initialize_collection_child(
                state, instance, initial_child_state(state, child, cost=cost), store
            )
            self.write(updated)
        return instance
