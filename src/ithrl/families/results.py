"""Offline child-evidence integrity and private family snapshot publication.

Workflow owners validate their frozen parent manifests and interpret calibration
and confirmation. These mechanisms grant neither a verdict nor execution authority.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, Self

from pydantic import Field

from ithrl.case.filesystem import (
    prepare_private_directory,
    reject_symlink_components,
    rename_noreplace,
    sync_directory,
    write_descriptor,
)
from ithrl.execution import ExecutionPlanMetadata
from ithrl.families.contracts import Contract, FamilyState
from ithrl.families.storage import PrivateFamilyFile, encode_family_json
from ithrl.observations import SamplingBlockEvidence
from ithrl.path_safety import private_file_lock, validate_directory_chain
from ithrl.run_state import SampledRunState, SampledRunStateFile, SamplingBlockProgress


class FamilyEvidence[State: FamilyState, Kind: str](Contract):
    """The parent and its resolved child evidence at one durable publication."""

    schema_version: Literal[1] = 1
    kind: Kind
    state: State = Field(repr=False)
    runs: tuple[SampledRunState, ...] = Field(repr=False)
    blocks: tuple[SamplingBlockEvidence, ...] = Field(repr=False)
    execution_metadata: ExecutionPlanMetadata
    recorded_at: datetime

    @classmethod
    def snapshot(
        cls,
        owner: PrivateFamilyFile,
        state: State,
        children: tuple[tuple[object, SampledRunState], ...],
        resolved: list[SamplingBlockEvidence],
        *,
        path: Path,
        terminal: bool,
        load: Callable[[Path], Self],
        write: Callable[[Path, Self], Path],
        metadata: ExecutionPlanMetadata,
        clock: Callable[[], datetime],
    ) -> Self:
        """Recheck terminal evidence against the current children before reusing it."""
        owner.require_lock()
        runs = tuple(run for _, run in children)
        blocks = tuple(resolved)
        if terminal and path.exists():
            previous = load(path)
            if previous.state == state:
                if previous.runs != runs or previous.blocks != blocks:
                    raise owner.error(owner.prefix + "-terminal-evidence-changed")
                return previous
        result = cls.model_validate(
            {
                "state": state,
                "runs": runs,
                "blocks": blocks,
                "execution_metadata": metadata,
                "recorded_at": clock(),
            }
        )
        owner.sync_parent()
        write(path, result)
        return result


def block_matches_model(block: SamplingBlockEvidence, model_requested: str | None) -> bool:
    """Unknown reported model identities supply no positive mismatch evidence."""

    return model_requested is None or all(
        item.observation.attempt_evidence.model_requested in {None, model_requested}
        and item.observation.attempt_evidence.model_returned in {None, model_requested}
        for item in block.attempts
    )


def family_block_eligible(
    block: SamplingBlockEvidence,
    *,
    started_at: datetime,
    max_wall_time_seconds: int,
    model_requested: str | None,
) -> bool:
    """Apply common block, model and elapsed-budget conditions to recorded evidence.

    The workflow separately enforces phase-specific freshness and calibration rules.
    """

    return (
        block.eligible
        and all(
            (item.observation.recorded_at - started_at).total_seconds() <= max_wall_time_seconds
            for item in block.attempts
        )
        and block_matches_model(block, model_requested)
    )


def family_usage(
    runs: tuple[SampledRunState, ...], blocks: tuple[SamplingBlockEvidence, ...], *, now: datetime
) -> dict[str, int]:
    """Sum durable charges without invoking statistical interpretation."""

    totals = dict.fromkeys(
        (
            "actual_provider_calls",
            "possible_provider_calls",
            "pending_provider_calls",
            "charged_provider_calls",
            "known_tokens",
            "unknown_token_attempts",
            "unknown_provider_attempts",
            "pending_runner_seconds",
            "unknown_runner_attempts",
        ),
        0,
    )
    by_id = {block.plan.block_id: block for block in blocks}
    for run in runs:
        usage = SampledRunStateFile._usage(
            run, (), tuple(by_id[p.plan.block_id] for p in run.blocks), now=now
        )
        for key in totals:
            totals[key] += getattr(usage, key)
    return totals


def validate_initialized_runs(
    initialized: tuple[str, ...], runs: tuple[SampledRunState, ...]
) -> None:
    """An interrupted creation may leave an empty child, never unowned progress."""
    remaining = set(initialized)
    for run in runs:
        procedure = run.family_collection
        if procedure is None:
            raise ValueError("family snapshot lacks a child procedure")
        if procedure.slot in remaining:
            remaining.remove(procedure.slot)
        elif run.blocks or run.selection is not None or run.pending is not None:
            raise ValueError("family snapshot contains uninitialized child progress")
    if remaining:
        raise ValueError("family snapshot loses child progress from an initialized slot")


def validate_family_observations(
    runs: tuple[SampledRunState, ...],
    blocks: tuple[SamplingBlockEvidence, ...],
    *,
    started_at: datetime,
    recorded_at: datetime,
    policy_digest: str,
    runner_seconds: int,
    label: str = "family",
) -> None:
    """Resolve every persisted reference once, retaining exact pending chronology."""

    resolved = {block.plan.block_id: block for block in blocks}
    if len(resolved) != len(blocks):
        raise ValueError(f"{label} evidence has duplicate block identities")
    expected = {progress.plan.block_id for run in runs for progress in run.blocks}
    if expected != resolved.keys() or sum(len(run.blocks) for run in runs) != len(blocks):
        raise ValueError(f"{label} resolved blocks differ from child progress")
    observations: set[str] = set()
    attempts: set[str] = set()
    for run in runs:
        if not started_at <= run.started_at <= recorded_at:
            raise ValueError(f"{label} child run differs from its parent authority")
        for progress in run.blocks:
            block = resolved[progress.plan.block_id]
            if block.plan != progress.plan or len(block.attempts) != len(progress.observations):
                raise ValueError(f"{label} block differs from its persisted references")
            for reference, attempt in zip(progress.observations, block.attempts, strict=True):
                observation = attempt.observation
                if (
                    not reference.matches_attempt(attempt)
                    or not run.started_at <= observation.recorded_at <= recorded_at
                    or observation.observation_id in observations
                    or observation.attempt_evidence.attempt_id in attempts
                ):
                    raise ValueError(f"{label} observations have conflicting identities")
                policy = observation.attempt_evidence.effective_policy_digest
                if policy is not None and policy != policy_digest:
                    raise ValueError(f"{label} observation effective policy differs")
                observations.add(observation.observation_id)
                attempts.add(observation.attempt_evidence.attempt_id)
        if run.pending is not None:
            pending_block = resolved[run.pending.block_id]
            if (
                run.pending.attempt_id in attempts
                or run.pending.runner_seconds != runner_seconds
                or not run.started_at <= run.pending.reserved_at <= recorded_at
                or run.pending.schedule_position != pending_block.next_schedule_position
                or any(
                    item.observation.recorded_at > run.pending.reserved_at
                    for item in pending_block.attempts
                )
            ):
                raise ValueError(f"{label} pending dispatch conflicts with its evidence")
            attempts.add(run.pending.attempt_id)


def validate_collection_order(
    member_run_ids: tuple[str, ...],
    runs: tuple[SampledRunState, ...],
    blocks: tuple[SamplingBlockEvidence, ...],
    *,
    eligible: Callable[[SamplingBlockEvidence], bool],
    inter_attempt_delay_seconds: int = 0,
    label: str = "family",
) -> tuple[tuple[tuple[SamplingBlockProgress, SamplingBlockEvidence], ...], bool]:
    """Require same-phase sibling collection to follow archived eligible progress.

    Enforce optional minimum gaps across children and phases. Return calibration
    progress and whether any final dispatch has occurred. The caller owns the
    calibration interpretation and permission to advance phases.
    """

    run_map = {run.run_id: run for run in runs}
    block_map = {block.plan.block_id: block for block in blocks}
    calibrations: list[tuple[SamplingBlockProgress, SamplingBlockEvidence]] = []
    confirmation_activity = False
    previous_activity: datetime | None = None
    for role in ("calibration", "confirmation"):
        previous: tuple[SamplingBlockProgress, SamplingBlockEvidence] | None = None
        for index, run_id in enumerate(member_run_ids):
            run = run_map.get(run_id)
            progress = (
                None
                if run is None
                else next((item for item in run.blocks if item.plan.role == role), None)
            )
            block = None if progress is None else block_map[progress.plan.block_id]
            activity = (
                ()
                if block is None
                else tuple(item.observation.recorded_at for item in block.attempts)
            )
            if (
                run is not None
                and run.pending is not None
                and progress is not None
                and run.pending.block_id == progress.plan.block_id
            ):
                activity = (*activity, run.pending.reserved_at)
            if (
                index
                and activity
                and (
                    previous is None
                    or not previous[0].archived
                    or not previous[1].complete
                    or not eligible(previous[1])
                    or previous[1].attempts[-1].observation.recorded_at > min(activity)
                )
            ):
                raise ValueError(f"{label} members violate frozen sequential collection order")
            if inter_attempt_delay_seconds:
                for timestamp in activity:
                    if (
                        previous_activity is not None
                        and (timestamp - previous_activity).total_seconds()
                        < inter_attempt_delay_seconds
                    ):
                        raise ValueError(f"{label} activity violates frozen inter-attempt pacing")
                    previous_activity = timestamp
            if role == "calibration" and progress is not None and block is not None:
                calibrations.append((progress, block))
            elif role == "confirmation":
                confirmation_activity |= bool(activity)
            previous = None if progress is None or block is None else (progress, block)
    return tuple(calibrations), confirmation_activity


def validate_family_extension(
    previous_runs: tuple[SampledRunState, ...],
    previous_blocks: tuple[SamplingBlockEvidence, ...],
    runs: tuple[SampledRunState, ...],
    blocks: tuple[SamplingBlockEvidence, ...],
    *,
    label: str = "family",
) -> None:
    """Keep child authority, observations and exact reservation reconciliation immutable."""

    new_runs = {run.run_id: run for run in runs}
    new_blocks = {block.plan.block_id: block for block in blocks}
    for run in previous_runs:
        updated = new_runs.get(run.run_id)
        if updated is None or len(updated.blocks) < len(run.blocks):
            raise ValueError(f"{label} snapshot loses child progress")
        if run.model_dump(exclude={"blocks", "pending", "selection"}) != updated.model_dump(
            exclude={"blocks", "pending", "selection"}
        ) or (run.selection is not None and run.selection != updated.selection):
            raise ValueError(f"{label} snapshot changes its child identity")
        if run.pending is not None and run.pending != updated.pending:
            block = new_blocks.get(run.pending.block_id)
            attempt = (
                next(
                    (
                        item
                        for item in block.attempts
                        if item.schedule_position == run.pending.schedule_position
                    ),
                    None,
                )
                if block is not None
                else None
            )
            if attempt is None:
                raise ValueError(f"{label} snapshot loses an unresolved dispatch")
            try:
                SampledRunStateFile._reserved_reference(
                    run, attempt.observation, attempt.independence_evidence_digest
                )
            except ValueError:
                raise ValueError(f"{label} snapshot loses an unresolved dispatch") from None
        for earlier, later in zip(run.blocks, updated.blocks, strict=False):
            if (
                earlier.plan != later.plan
                or (earlier.archived and not later.archived)
                or later.observations[: len(earlier.observations)] != earlier.observations
            ):
                raise ValueError(f"{label} snapshot changes persisted observations")
    for block in previous_blocks:
        updated = new_blocks.get(block.plan.block_id)
        if (
            updated is None
            or updated.plan != block.plan
            or updated.attempts[: len(block.attempts)] != block.attempts
        ):
            raise ValueError(f"{label} snapshot changes resolved observations")


def _publish_noreplace(staging: Path, destination: Path, *, label: str) -> None:
    try:
        rename_noreplace(staging, destination)
    except NotImplementedError:
        raise ValueError(f"{label} atomic publication is unsupported") from None
    except FileExistsError:
        raise ValueError(f"{label} publication destination already exists") from None


def write_family_snapshot(
    path: Path,
    content: str,
    *,
    max_bytes: int,
    validate_previous: Callable[[Path], None],
    label: str = "family",
    publish_new: Callable[[Path, Path], None] | None = None,
) -> Path:
    """Publish typed, rendered evidence after validating any prior snapshot under lock."""

    try:
        encoded = encode_family_json(content, max_bytes)
    except ValueError:
        raise ValueError(f"{label} evidence exceeds its size limit") from None
    path = path.absolute()
    prepare_private_directory(path.parent)
    validate_directory_chain(path.parent)
    reject_symlink_components(path)
    with private_file_lock(path.with_name(f".{path.name}.lock")):
        replacing = os.path.lexists(path)
        if replacing:
            validate_previous(path)
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        try:
            write_descriptor(descriptor, encoded)
            if replacing:
                temporary.replace(path)
            elif publish_new is None:
                _publish_noreplace(temporary, path, label=label)
            else:
                publish_new(temporary, path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)
    return path
