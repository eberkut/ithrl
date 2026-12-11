"""Canonical private authority for a fixed complete-neighborhood ablation family."""

from __future__ import annotations

import os
from pathlib import Path

from ithrl.ablation.contracts import (
    MAX_ABLATION_BYTES,
    AblationChild,
    AblationError,
    AblationState,
    ablation_implementation_digest,
)
from ithrl.case.filesystem import (
    file_identity,
    lstat_regular_file,
    prepare_private_directory,
    reject_symlink_components,
    sync_directory,
    validate_existing_root,
)
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.families.storage import (
    PrivateFamilyFile,
    initial_collection_state,
    read_private_json,
    validate_child_intent,
)
from ithrl.observations import (
    ObservationArm,
    ObservationIdentity,
    ObservationRole,
    ObservationStore,
    ObservationStoreError,
    SamplingBudgetAllowance,
)
from ithrl.run_state import RunStateError, SampledRunState, SampledRunStateFile


def replace_state(state: AblationState, **changes: object) -> AblationState:
    return AblationState.model_validate({**state.model_dump(), **changes})


def initial_child_state(
    state: AblationState, child: AblationChild, *, cost: SamplingAttemptCost
) -> SampledRunState:
    config, profile = state.profile.configuration, state.profile
    final = (
        child.procedure.confirmation.original.max_attempts
        + child.procedure.confirmation.candidate.max_attempts
    )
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


class AblationStateFile(PrivateFamilyFile):
    """Hold parent authority before any child or observation-store lock."""

    error = AblationError
    prefix = "ablation"
    max_bytes = MAX_ABLATION_BYTES

    @classmethod
    def open(cls, path: Path) -> AblationStateFile:
        reject_symlink_components(path.absolute())
        return cls(path / "ablation-state.json" if path.is_dir() else path)

    @classmethod
    def create(cls, state: AblationState) -> AblationStateFile:
        state = AblationState.model_validate_json(state.model_dump_json())
        validate_existing_root(state.profile.case_path)
        runs = state.profile.case_path / ".runs"
        prepare_private_directory(runs)
        sync_directory(state.profile.case_path)
        directory = runs / state.run_id
        directory.mkdir(mode=0o700, exist_ok=False)
        instance = cls(directory / "ablation-state.json")
        with instance.acquire_lock():
            instance.write(state)
        sync_directory(runs)
        return instance

    def load(
        self, store: ObservationStore, *, require_current_implementation: bool = True
    ) -> AblationState:
        state = self._load_parent(
            store, require_current_implementation=require_current_implementation
        )
        self._validate_initialized_children(state, store)
        return state

    def load_for_recovery(self, store: ObservationStore) -> AblationState:
        """Check only bound parent authority before exact-store rollback recovery.

        This grants no child or collection authority. Callers must perform full
        load immediately after separately authorized recovery, under this lock.
        """
        return self._load_parent(store, require_current_implementation=True)

    def _load_parent(
        self, store: ObservationStore, *, require_current_implementation: bool = True
    ) -> AblationState:
        self.require_lock()
        try:
            state = AblationState.model_validate_json(
                read_private_json(self.path, error=AblationError, prefix="ablation")
            )
        except ValueError:
            raise AblationError("ablation-state-invalid") from None
        expected = state.profile.case_path / ".runs" / state.run_id / "ablation-state.json"
        if self.path != expected or state.observation_store != store.path.absolute():
            raise AblationError("ablation-state-location-mismatch")
        try:
            metadata = lstat_regular_file(store.path, label="ablation observation store")
            if file_identity(metadata) != state.observation_store_identity:
                raise AblationError("ablation-observation-store-replaced")
        except AblationError:
            raise
        except (OSError, ValueError):
            raise AblationError("ablation-observation-store-unavailable") from None
        if (
            require_current_implementation
            and state.implementation_digest != ablation_implementation_digest()
        ):
            raise AblationError("ablation-implementation-changed")
        return state

    def _validate_initialized_children(self, state: AblationState, store: ObservationStore) -> None:
        cost = sampling_attempt_cost(
            state.profile.execution_plan.capability, state.profile.execution_plan.resource_limits
        )
        for child in state.members:
            instance = self.child_file(state, child)
            initialized = child.slot in state.initialized_children
            exists = os.path.lexists(instance.path)
            if initialized and not exists:
                raise AblationError("ablation-initialized-child-missing")
            expected = initial_child_state(state, child, cost=cost)
            actual = expected
            if exists:
                try:
                    actual = SampledRunState.model_validate_json(
                        read_private_json(instance.path, error=AblationError, prefix="ablation")
                    )
                except ValueError:
                    raise AblationError("ablation-child-progress-invalid") from None
                validate_child_intent(actual, expected, error=AblationError, prefix="ablation")
                if not initialized and actual != expected:
                    raise AblationError("ablation-uninitialized-child-progress")
            try:
                self._validate_observation_inventory(actual, store)
            except (ObservationStoreError, RunStateError):
                raise AblationError("ablation-orphan-observations") from None

    @staticmethod
    def _validate_observation_inventory(run: SampledRunState, store: ObservationStore) -> None:
        procedure = run.family_collection
        if procedure is None:
            raise AblationError("ablation-child-intent-mismatch")
        maximum = (
            6
            + procedure.confirmation.original.max_attempts
            + procedure.confirmation.candidate.max_attempts
        )
        actual = store.compatible_observation_ids(run.original_identity, limit=maximum)
        referenced = {
            reference.observation_id
            for progress in run.blocks
            for reference in progress.observations
        }
        referenced.update(run.calibration_observation_ids)
        reservation = run.pending
        if reservation is not None:
            plan = run.blocks[-1].plan
            digest = (
                plan.original_candidate_digest
                if reservation.arm == "baseline"
                else plan.candidate_digest
            )
            observation = store.get_attempt(
                run.original_identity,
                candidate_digest=digest,
                role=ObservationRole(plan.role),
                arm=ObservationArm(reservation.arm),
                attempt=reservation.attempt,
            )
            if observation is not None:
                SampledRunStateFile._reserved_reference(run, observation, None)
                referenced.add(observation.observation_id)
        if actual != referenced:
            raise AblationError("ablation-orphan-observations")

    def write(self, state: AblationState) -> None:
        self.require_lock()
        state = AblationState.model_validate_json(state.model_dump_json())
        expected = state.profile.case_path / ".runs" / state.run_id / "ablation-state.json"
        if self.path != expected:
            raise AblationError("ablation-state-location-mismatch")
        if os.path.lexists(self.path):
            previous = AblationState.model_validate_json(
                read_private_json(self.path, error=AblationError, prefix="ablation")
            )
            if (
                state.initialized_children[: len(previous.initialized_children)]
                != previous.initialized_children
            ):
                raise AblationError("ablation-child-initialization-regressed")
        self.publish_json(state)

    def child_file(self, state: AblationState, child: AblationChild) -> SampledRunStateFile:
        self.require_lock()
        if child not in state.members:
            raise AblationError("ablation-foreign-child")
        return SampledRunStateFile(
            state.profile.case_path / ".runs" / child.run_id / "sampled-state.json"
        )

    def ensure_child(
        self,
        state: AblationState,
        child: AblationChild,
        store: ObservationStore,
        *,
        cost: SamplingAttemptCost,
    ) -> SampledRunStateFile:
        instance = self.child_file(state, child)
        if self.load(store) != state:
            raise AblationError("ablation-child-intent-not-committed")
        if child.slot in state.initialized_children:
            if not os.path.lexists(instance.path):
                raise AblationError("ablation-initialized-child-missing")
            return instance
        expected = initial_child_state(state, child, cost=cost)
        instance = self.ensure_collection_child(instance, expected, store)
        with instance.acquire_lock(store, recover_store=False):
            if instance.load(store) != expected:
                raise AblationError("ablation-uninitialized-child-progress")
            sync_directory(instance.path.parent)
        self._validate_observation_inventory(expected, store)
        self.write(
            replace_state(state, initialized_children=(*state.initialized_children, child.slot))
        )
        return instance
