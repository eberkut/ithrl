"""Canonical private parent authority and idempotent child-creation intents."""

from __future__ import annotations

from pathlib import Path

from ithrl.alternatives.contracts import (
    MAX_ALTERNATIVES_BYTES,
    AlternativesError,
    AlternativesState,
    FamilyChild,
    alternatives_implementation_digest,
)
from ithrl.case.filesystem import (
    file_identity,
    lstat_regular_file,
    prepare_private_directory,
    read_safe_bytes,
    reject_symlink_components,
    sync_directory,
    validate_existing_root,
)
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.families.storage import (
    PrivateFamilyFile,
    initial_collection_state,
)
from ithrl.families.storage import (
    read_private_json as read_family_json,
)
from ithrl.observations import ObservationIdentity, ObservationStore, SamplingBudgetAllowance
from ithrl.run_state import SampledRunState, SampledRunStateFile

_MAX_CHILD_STAGING_FILES = 32


def read_private_json(path: Path, *, max_bytes: int = MAX_ALTERNATIVES_BYTES) -> str:
    """Read one bounded, private, non-linked input without echoing its content."""

    return read_family_json(
        path,
        max_bytes=max_bytes,
        error=AlternativesError,
        prefix="alternative",
        read_bytes=read_safe_bytes,
    )


def replace_state(state: AlternativesState, **changes: object) -> AlternativesState:
    return AlternativesState.model_validate({**state.model_dump(), **changes})


def _validated_state(state: AlternativesState) -> AlternativesState:
    try:
        return AlternativesState.model_validate_json(state.model_dump_json())
    except (TypeError, ValueError):
        raise AlternativesError("alternative-state-invalid") from None


def initial_child_state(
    state: AlternativesState, child: FamilyChild, *, cost: SamplingAttemptCost
) -> SampledRunState:
    """Construct one exact empty child from its immutable committed parent intent."""

    profile, config = state.profile, state.profile.configuration
    attempts = (
        3 + 12 * config.screens_per_branch
        if child.slot == "discovery"
        else 6 + config.original_samples + config.candidate_samples
    )
    confirmation = config.original_samples + config.candidate_samples
    allowance = SamplingBudgetAllowance(
        run_id=child.run_id,
        max_provider_calls=attempts * cost.provider_calls,
        max_wall_time_seconds=config.limits.max_wall_time_seconds,
        max_candidate_comparisons=8 if child.slot == "discovery" else 1,
        confirmation_provider_calls=(
            0 if child.slot == "discovery" else confirmation * cost.provider_calls
        ),
        confirmation_runner_seconds=(
            1 if child.slot == "discovery" else confirmation * cost.runner_seconds
        ),
        inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
    )
    return initial_collection_state(
        run_id=child.run_id,
        source_case=profile.case_path,
        observation_store=state.observation_store,
        started_at=state.started_at,
        identity=ObservationIdentity(
            case_digest=profile.execution_plan.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=profile.execution_plan.runner_fingerprint,
            execution_plan_digest=profile.execution_plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=child.procedure.digest,
        ),
        reference_candidate_digest=profile.original.digest,
        procedure=child.procedure,
        allowance=allowance,
        provider_calls_per_attempt=cost.provider_calls,
    )


class AlternativesStateFile(PrivateFamilyFile):
    """Own the parent before any child/store lock and refuse foreign canonical paths."""

    error = AlternativesError
    prefix = "alternative"
    max_bytes = MAX_ALTERNATIVES_BYTES

    @classmethod
    def open(cls, path: Path) -> AlternativesStateFile:
        reject_symlink_components(path.absolute())
        return cls(path / "alternatives-state.json" if path.is_dir() else path)

    @classmethod
    def create(cls, state: AlternativesState) -> AlternativesStateFile:
        state = _validated_state(state)
        validate_existing_root(state.profile.case_path)
        runs = state.profile.case_path / ".runs"
        prepare_private_directory(runs)
        sync_directory(state.profile.case_path)
        directory = runs / state.run_id
        directory.mkdir(mode=0o700, exist_ok=False)
        instance = cls(directory / "alternatives-state.json")
        with instance.acquire_lock():
            instance.write(state)
        sync_directory(runs)
        return instance

    def load(
        self, store: ObservationStore, *, require_current_implementation: bool = True
    ) -> AlternativesState:
        self.require_lock()
        try:
            state = AlternativesState.model_validate_json(read_private_json(self.path))
        except (TypeError, ValueError):
            raise AlternativesError("alternative-state-invalid") from None
        expected = state.profile.case_path / ".runs" / state.run_id / "alternatives-state.json"
        if self.path != expected or state.observation_store != store.path.absolute():
            raise AlternativesError("alternative-state-location-mismatch")
        try:
            current_store = lstat_regular_file(store.path, label="alternative observation store")
            if file_identity(current_store) != state.observation_store_identity:
                raise AlternativesError("alternative-observation-store-replaced")
        except AlternativesError:
            raise
        except (OSError, ValueError):
            raise AlternativesError("alternative-observation-store-unavailable") from None
        if (
            require_current_implementation
            and state.implementation_digest != alternatives_implementation_digest()
        ):
            raise AlternativesError("alternative-implementation-changed")
        return state

    def write(self, state: AlternativesState) -> None:
        self.require_lock()
        state = _validated_state(state)
        expected = state.profile.case_path / ".runs" / state.run_id / "alternatives-state.json"
        if self.path != expected:
            raise AlternativesError("alternative-state-location-mismatch")
        self.publish_json(
            state,
            read_existing=read_private_json,
            sync=sync_directory,
            max_bytes=MAX_ALTERNATIVES_BYTES,
        )

    def child_file(self, state: AlternativesState, child: FamilyChild) -> SampledRunStateFile:
        self.require_lock()
        if child not in (state.discovery, *state.members):
            raise AlternativesError("alternative-foreign-child")
        return SampledRunStateFile(
            state.profile.case_path / ".runs" / child.run_id / "sampled-state.json"
        )

    def ensure_child(
        self,
        state: AlternativesState,
        child: FamilyChild,
        store: ObservationStore,
        *,
        cost: SamplingAttemptCost,
    ) -> SampledRunStateFile:
        """Finish only the already committed exact intent, including a crash after mkdir."""

        instance = self.child_file(state, child)
        if self.load(store) != state:
            raise AlternativesError("alternative-child-intent-not-committed")
        expected = initial_child_state(state, child, cost=cost)
        return self.ensure_collection_child(
            instance,
            expected,
            store,
            max_staging_files=_MAX_CHILD_STAGING_FILES,
            sync=sync_directory,
        )
