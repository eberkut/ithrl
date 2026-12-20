"""Private physical persistence shared by typed parent-family workflows."""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

from filelock import Timeout

from ithrl.case.filesystem import (
    atomic_replace_bytes,
    file_signature,
    lstat_regular_file,
    read_safe_bytes,
    reject_symlink_components,
    sync_directory,
    validate_existing_root,
)
from ithrl.context import MAX_JSON_ITEMS, validate_json_limits
from ithrl.experiment import SampledFamilyCollectionPlan
from ithrl.families.contracts import FamilyState
from ithrl.observations import (
    ObservationIdentity,
    ObservationStore,
    ObservationStoreError,
    SamplingBlockEvidence,
    SamplingBudgetAllowance,
)
from ithrl.path_safety import private_file_lock
from ithrl.results.validation import loads_json
from ithrl.run_state import (
    RunStateError,
    SampledRunState,
    SampledRunStateFile,
    SamplingBudgetApproval,
)

MAX_FAMILY_BYTES = 64 * 1024 * 1024
type ErrorFactory = type[ValueError]


class FamilyStorageError(ValueError):
    """Content-safe physical-family refusal for callers without a workflow error type."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def encode_family_json(content: str, max_bytes: int) -> bytes:
    """Encode parent state and snapshots within the reader's limits."""
    encoded = content.encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValueError("family byte limit exceeded")
    # Each JSON entry takes at least one character. Avoid decoding small
    # snapshots again on every dispatch solely to count their entries.
    if len(content) > MAX_JSON_ITEMS:
        validate_json_limits(json.loads(content), max_items=MAX_JSON_ITEMS)
    return encoded


def read_private_input(
    path: Path,
    *,
    max_bytes: int = MAX_FAMILY_BYTES,
    error: ErrorFactory = FamilyStorageError,
    prefix: str = "family",
    read_bytes: Callable[..., bytes] = read_safe_bytes,
) -> str:
    """Capture bounded private UTF-8 without following links or exposing its contents."""

    try:
        reject_symlink_components(path.absolute())
        metadata = lstat_regular_file(path, label="family metadata")
        if metadata.st_nlink != 1 or (
            os.name == "posix" and stat.S_IMODE(metadata.st_mode) != 0o600
        ):
            raise error(prefix + "-input-unsafe")
        raw = read_bytes(path, max_bytes=max_bytes, label="family metadata")
        finished = lstat_regular_file(path, label="family metadata")
        if file_signature(metadata) != file_signature(finished):
            raise error(prefix + "-input-changed")
        return raw.decode("utf-8")
    except error:
        raise
    except (OSError, ValueError):
        raise error(prefix + "-input-invalid") from None


def read_private_json(
    path: Path,
    *,
    max_bytes: int = MAX_FAMILY_BYTES,
    error: ErrorFactory = FamilyStorageError,
    prefix: str = "family",
    read_bytes: Callable[..., bytes] = read_safe_bytes,
) -> str:
    """Validate captured JSON before typed decoding can discard duplicate keys."""

    try:
        validate_existing_root(path.absolute().parent)
        text = read_private_input(
            path, max_bytes=max_bytes, error=error, prefix=prefix, read_bytes=read_bytes
        )
        loads_json(text, label="family metadata")
    except error:
        raise
    except (OSError, ValueError):
        raise error(prefix + "-input-invalid") from None
    return text


def validate_child_intent(
    actual: SampledRunState,
    expected: SampledRunState,
    *,
    error: ErrorFactory = FamilyStorageError,
    prefix: str = "family",
) -> None:
    """Allow progress while preserving the complete committed child authority."""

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
        raise error(prefix + "-child-intent-mismatch")


def initial_collection_state(
    *,
    run_id: str,
    source_case: Path,
    observation_store: Path,
    started_at: datetime,
    identity: ObservationIdentity,
    reference_candidate_digest: str,
    procedure: SampledFamilyCollectionPlan,
    allowance: SamplingBudgetAllowance,
    provider_calls_per_attempt: int,
) -> SampledRunState:
    """Build an empty child; the workflow supplies its exact arm and budget policy."""

    return SampledRunState(
        run_id=run_id,
        source_case=str(source_case),
        observation_store=str(observation_store),
        started_at=started_at,
        original_identity=identity,
        original_candidate_digest=reference_candidate_digest,
        provider_calls_per_attempt=provider_calls_per_attempt,
        approvals=(
            SamplingBudgetApproval(
                approval_id="initial-" + procedure.slot,
                approved_at=started_at,
                allowance=allowance,
            ),
        ),
        family_collection=procedure,
    )


class PrivateFamilyFile:
    """Physical parent lock and publication; subclasses own typed/canonical bindings."""

    error: ErrorFactory = FamilyStorageError
    prefix = "family"
    max_bytes = MAX_FAMILY_BYTES

    def __init__(self, path: Path) -> None:
        self.path = path.absolute()
        self._parent_synced = False
        self._implementation: str | None = None
        self._owner: tuple[int, int] | None = None

    @contextmanager
    def acquire_lock(self) -> Generator[None]:
        if self._owner is not None:
            raise self.error(self.prefix + "-parent-already-owned")
        validate_existing_root(self.path.parent)
        lock = private_file_lock(self.path.with_name("family.lock"))
        try:
            lock.acquire()
        except Timeout:
            raise self.error(self.prefix + "-parent-busy") from None
        try:
            self._owner = (os.getpid(), threading.get_ident())
            yield
        finally:
            self._parent_synced = False
            self._implementation = None
            self._owner = None
            lock.release()

    def require_lock(self) -> None:
        if self._owner != (os.getpid(), threading.get_ident()):
            raise self.error(self.prefix + "-parent-not-owned")

    def check_implementation(self, expected: str, compute: Callable[[], str]) -> None:
        """Fingerprint once per owned invocation and recheck on every resume."""
        self.require_lock()
        if self._implementation is None:
            self._implementation = compute()
        if expected != self._implementation:
            raise self.error(self.prefix + "-implementation-changed")

    def publish_json(
        self,
        state: FamilyState,
        *,
        read_existing: Callable[[Path], str] | None = None,
        sync: Callable[[Path], None] | None = None,
        max_bytes: int | None = None,
    ) -> None:
        """Atomically replace only checked private metadata under the parent lock."""

        self.require_lock()
        validate_existing_root(self.path.parent)
        rendered = state.model_dump_json(indent=2) + "\n"
        limit = self.max_bytes if max_bytes is None else max_bytes
        try:
            encoded = encode_family_json(rendered, limit)
        except ValueError:
            raise self.error(self.prefix + "-state-capacity") from None
        if os.path.lexists(self.path):
            if read_existing is None:
                raw = read_private_json(
                    self.path, max_bytes=self.max_bytes, error=self.error, prefix=self.prefix
                )
            else:
                raw = read_existing(self.path)
            previous = type(state).model_validate_json(raw)
            if (
                state.initialized_children[: len(previous.initialized_children)]
                != previous.initialized_children
            ):
                raise self.error(self.prefix + "-child-initialization-regressed")
        self._parent_synced = False
        atomic_replace_bytes(self.path, encoded, prefix=f".{self.prefix}-state-")
        self.sync_parent(sync)

    def sync_parent(self, sync: Callable[[Path], None] | None = None) -> None:
        """A renamed parent must survive a crash before its snapshot can advance."""
        self.require_lock()
        if not self._parent_synced:
            (sync if sync is not None else sync_directory)(self.path.parent)
            self._parent_synced = True

    def sync_initialized(
        self, store: ObservationStore, children: Iterable[SampledRunStateFile]
    ) -> None:
        """Reestablish durability after a rename whose directory sync may have failed."""
        self.sync_parent()
        for instance in children:
            with instance.acquire_lock(store, recover_store=False):
                sync_directory(instance.path.parent)

    def validate_collection_child(
        self,
        instance: SampledRunStateFile,
        expected: SampledRunState,
        store: ObservationStore,
        *,
        initialized: bool,
        discovery_limit: int | None = None,
        snapshot_blocks: list[SamplingBlockEvidence] | None = None,
    ) -> SampledRunState | None:
        """A missing committed child or unreferenced observation cannot grant a retry."""
        self.require_lock()
        # Snapshot reads own the child and store together. Admission can already
        # hold a child lock and only needs the checked state and inventory here.
        exists = os.path.lexists(instance.path)
        with (
            instance.acquire_lock(store, recover_store=False)
            if snapshot_blocks is not None and exists
            else nullcontext()
        ):
            actual = None
            if exists:
                try:
                    actual = SampledRunState.model_validate_json(
                        read_private_json(instance.path, error=self.error, prefix=self.prefix)
                    )
                except ValueError:
                    raise self.error(self.prefix + "-child-progress-invalid") from None
                validate_child_intent(actual, expected, error=self.error, prefix=self.prefix)
                if not initialized and actual != expected:
                    raise self.error(self.prefix + "-uninitialized-child-progress")
            elif initialized:
                raise self.error(self.prefix + "-initialized-child-missing")
            procedure = expected.family_collection
            if procedure is None:
                raise self.error(self.prefix + "-child-intent-mismatch")
            maximum = discovery_limit or (
                6
                + procedure.confirmation.original.max_attempts
                + procedure.confirmation.candidate.max_attempts
            )
            try:
                self._validate_observation_inventory(
                    actual if actual is not None else expected, store, maximum
                )
            except (ObservationStoreError, RunStateError):
                raise self.error(self.prefix + "-orphan-observations") from None
            # A visible empty file can still disappear after a failed directory sync.
            # Only the parent initialization record commits it to snapshot history.
            if not initialized:
                return None
            if snapshot_blocks is not None and actual is not None:
                _, blocks = instance._validate_authority(actual, store)
                snapshot_blocks.extend(blocks)
        return actual

    def _validate_observation_inventory(
        self, run: SampledRunState, store: ObservationStore, maximum: int
    ) -> None:
        actual = store.compatible_observation_ids(run.original_identity, limit=maximum)
        referenced = {
            reference.observation_id
            for progress in run.blocks
            for reference in progress.observations
        }
        referenced.update(run.calibration_observation_ids)
        pending = SampledRunStateFile.pending_reference(run, store)
        if pending is not None:
            referenced.add(pending.observation_id)
        if actual != referenced:
            raise self.error(self.prefix + "-orphan-observations")

    def initialize_collection_child[State: FamilyState](
        self,
        state: State,
        instance: SampledRunStateFile,
        expected: SampledRunState,
        store: ObservationStore,
        *,
        max_staging_files: int = 32,
        sync: Callable[[Path], None] = sync_directory,
    ) -> State:
        """Return the next parent only once its exact empty child is durable."""
        self.require_lock()
        procedure = expected.family_collection
        if procedure is None:
            raise self.error(self.prefix + "-child-intent-mismatch")
        updated = type(state).model_validate(
            {
                **state.model_dump(),
                "initialized_children": (*state.initialized_children, procedure.slot),
            }
        )
        if not os.path.lexists(instance.path):
            if instance.path.parent.exists():
                validate_existing_root(instance.path.parent)
            else:
                instance.path.parent.mkdir(mode=0o700)
            sync(instance.path.parent.parent)
        with instance.acquire_lock(store, recover_store=False):
            if not os.path.lexists(instance.path):
                self._validate_interrupted_child(instance.path.parent, max_staging_files)
                instance._validate_authority(expected, store)
                instance._write(expected)
            if instance.load(store) != expected:
                raise self.error(self.prefix + "-uninitialized-child-progress")
            self._validate_observation_inventory(expected, store, 1)
            sync_directory(instance.path.parent)
        return updated

    def _validate_interrupted_child(self, directory: Path, maximum: int) -> None:
        # Staging grants no progress credit. Preserve bounded private orphans without
        # opening, reusing or deleting them, then recreate the committed exact intent.
        with os.scandir(directory) as entries:
            staging = 0
            for entry in entries:
                if entry.name == "run.lock":
                    continue  # The acquired child lock already validated this leaf.
                staging += 1
                if (
                    staging > maximum
                    or re.fullmatch(r"\.sampled-state-[A-Za-z0-9_-]{1,64}", entry.name) is None
                ):
                    raise self.error(self.prefix + "-child-creation-conflict")
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except OSError:
                    raise self.error(self.prefix + "-child-creation-conflict") from None
                if (
                    not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or metadata.st_size > self.max_bytes
                    or (
                        os.name == "posix"
                        and (
                            stat.S_IMODE(metadata.st_mode) != 0o600
                            or metadata.st_uid != os.geteuid()
                        )
                    )
                ):
                    raise self.error(self.prefix + "-child-creation-conflict")
