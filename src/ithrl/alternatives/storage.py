"""Canonical private parent authority and idempotent child-creation intents."""

from __future__ import annotations

import os
import re
import stat
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from filelock import Timeout

from ithrl.alternatives.contracts import (
    MAX_ALTERNATIVES_BYTES,
    AlternativesError,
    AlternativesState,
    FamilyChild,
    alternatives_implementation_digest,
)
from ithrl.case.filesystem import (
    file_identity,
    file_signature,
    lstat_regular_file,
    prepare_private_directory,
    read_safe_bytes,
    reject_symlink_components,
    sync_directory,
    validate_existing_root,
)
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.observations import ObservationIdentity, ObservationStore, SamplingBudgetAllowance
from ithrl.path_safety import private_file_lock
from ithrl.results.validation import loads_json
from ithrl.run_state import SampledRunState, SampledRunStateFile, SamplingBudgetApproval

_MAX_CHILD_STAGING_FILES = 32


def _validate_interrupted_child(directory: Path) -> None:
    """Preserve only bounded private staging left before the first atomic rename.

    Staging grants no progress credit. The committed parent intent is recreated;
    none of these incomplete files is opened, interpreted, reused or removed.
    """

    with os.scandir(directory) as entries:
        staging = 0
        for entry in entries:
            if entry.name == "run.lock":
                # The acquired child lock has already validated this leaf.
                continue
            staging += 1
            if (
                staging > _MAX_CHILD_STAGING_FILES
                or re.fullmatch(r"\.sampled-state-[A-Za-z0-9_-]{1,64}", entry.name) is None
            ):
                raise AlternativesError("alternative-child-creation-conflict")
            try:
                metadata = entry.stat(follow_symlinks=False)
            except OSError:
                raise AlternativesError("alternative-child-creation-conflict") from None
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size > MAX_ALTERNATIVES_BYTES
                or (
                    os.name == "posix"
                    and (stat.S_IMODE(metadata.st_mode) != 0o600 or metadata.st_uid != os.geteuid())
                )
            ):
                raise AlternativesError("alternative-child-creation-conflict")


def read_private_json(path: Path, *, max_bytes: int = MAX_ALTERNATIVES_BYTES) -> str:
    """Read one bounded, private, non-linked input without echoing its content."""

    try:
        validate_existing_root(path.absolute().parent)
        reject_symlink_components(path.absolute())
        metadata = lstat_regular_file(path, label="alternative metadata")
        if metadata.st_nlink != 1 or (
            os.name == "posix" and stat.S_IMODE(metadata.st_mode) != 0o600
        ):
            raise AlternativesError("alternative-input-unsafe")
        raw = read_safe_bytes(path, max_bytes=max_bytes, label="alternative metadata")
        finished = lstat_regular_file(path, label="alternative metadata")
        if file_signature(metadata) != file_signature(finished):
            raise AlternativesError("alternative-input-changed")
        text = raw.decode("utf-8")
        loads_json(text, label="alternative metadata")
        return text
    except AlternativesError:
        raise
    except (OSError, ValueError):
        raise AlternativesError("alternative-input-invalid") from None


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
    return SampledRunState(
        run_id=child.run_id,
        source_case=str(profile.case_path),
        observation_store=str(state.observation_store),
        started_at=state.started_at,
        original_identity=ObservationIdentity(
            case_digest=profile.execution_plan.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=profile.execution_plan.runner_fingerprint,
            execution_plan_digest=profile.execution_plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=child.procedure.digest,
        ),
        original_candidate_digest=profile.original.digest,
        provider_calls_per_attempt=cost.provider_calls,
        approvals=(
            SamplingBudgetApproval(
                approval_id="initial-" + child.slot,
                approved_at=state.started_at,
                allowance=allowance,
            ),
        ),
        family_collection=child.procedure,
    )


def validate_child_intent(actual: SampledRunState, expected: SampledRunState) -> None:
    """Permit durable progress while preserving every frozen child ownership field."""

    if (
        actual.run_id != expected.run_id
        or actual.source_case != expected.source_case
        or actual.observation_store != expected.observation_store
        or actual.started_at != expected.started_at
        or actual.original_identity != expected.original_identity
        or actual.original_candidate_digest != expected.original_candidate_digest
        or actual.provider_calls_per_attempt != expected.provider_calls_per_attempt
        or actual.approvals != expected.approvals
        or actual.family_collection != expected.family_collection
    ):
        raise AlternativesError("alternative-child-intent-mismatch")


class AlternativesStateFile:
    """Own the parent before any child/store lock and refuse foreign canonical paths."""

    def __init__(self, path: Path) -> None:
        self.path = path.absolute()
        self._owner: tuple[int, int] | None = None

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

    @contextmanager
    def acquire_lock(self) -> Generator[None]:
        if self._owner is not None:
            raise AlternativesError("alternative-parent-already-owned")
        validate_existing_root(self.path.parent)
        lock = private_file_lock(self.path.with_name("family.lock"))
        try:
            lock.acquire()
        except Timeout:
            raise AlternativesError("alternative-parent-busy") from None
        try:
            self._owner = (os.getpid(), threading.get_ident())
            yield
        finally:
            self._owner = None
            lock.release()

    def require_lock(self) -> None:
        if self._owner != (os.getpid(), threading.get_ident()):
            raise AlternativesError("alternative-parent-not-owned")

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
        validate_existing_root(self.path.parent)
        rendered = state.model_dump_json(indent=2) + "\n"
        if len(rendered.encode()) > MAX_ALTERNATIVES_BYTES:
            raise AlternativesError("alternative-state-capacity")
        if os.path.lexists(self.path):
            read_private_json(self.path)
        descriptor, name = tempfile.mkstemp(prefix=".alternative-state-", dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(rendered)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
            sync_directory(self.path.parent)
        finally:
            temporary.unlink(missing_ok=True)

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
        if not os.path.lexists(instance.path):
            if instance.path.parent.exists():
                validate_existing_root(instance.path.parent)
            else:
                instance.path.parent.mkdir(mode=0o700)
            sync_directory(instance.path.parent.parent)
        with instance.acquire_lock(store):
            if not os.path.lexists(instance.path):
                _validate_interrupted_child(instance.path.parent)
                instance._validate_authority(expected, store)
                instance._write(expected)
            loaded = instance.load(store)
            validate_child_intent(loaded, expected)
        return instance
