"""Fresh child resolution and aggregate collection admission for parent families."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from ithrl.execution.budget import SamplingAttemptCost
from ithrl.families.storage import ErrorFactory
from ithrl.observations import ObservationStore, SamplingBlockEvidence, SamplingBlockPlan
from ithrl.run_state import SampledFinalSelection, SampledRunState, SampledRunStateFile


@dataclass(frozen=True)
class FamilyRun[ChildT]:
    child: ChildT
    state: SampledRunState
    blocks: tuple[SamplingBlockEvidence, ...]


def resolve_family_runs[ChildT](
    children: tuple[tuple[ChildT, SampledRunState], ...],
    *,
    store: ObservationStore,
    error: ErrorFactory,
    runner_seconds: int,
    prefix: str,
) -> tuple[FamilyRun[ChildT], ...]:
    """Hydrate freshly checked children under the same parent lock, without a second file read."""

    runs: list[FamilyRun[ChildT]] = []
    for child, state in children:
        try:
            _, blocks = SampledRunStateFile._validate_authority(state, store)
        except ValueError:
            raise error(prefix + "-child-evidence-invalid") from None
        if state.pending is not None and state.pending.runner_seconds != runner_seconds:
            raise error(prefix + "-pending-cost-mismatch")
        runs.append(FamilyRun(child, state, blocks))
    return tuple(runs)


def family_pacing_delay[ChildT](
    runs: Sequence[FamilyRun[ChildT]],
    *,
    now: datetime,
    delay: int,
    error: ErrorFactory,
    prefix: str = "family",
) -> float:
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
        raise error(prefix + "-clock-precedes-progress")
    return max(0.0, delay - (now - latest).total_seconds())


def remaining_attempts[ChildT](run: FamilyRun[ChildT] | None, role: str, total: int) -> int:
    if run is None:
        return total
    spent = sum(len(block.attempts) for block in run.blocks if block.plan.role == role)
    if run.state.pending is not None and run.state.blocks[-1].plan.role == role:
        spent += 1
    return max(0, total - spent)


def family_capacity[ChildT](
    runs: Sequence[FamilyRun[ChildT]],
    *,
    now: datetime,
    started_at: datetime,
    confirmation_opened_at: datetime | None,
    freshness_seconds: int,
    max_provider_calls: int,
    max_wall_time_seconds: int,
    cost: SamplingAttemptCost,
    reserve: int,
    inter_attempt_delay_seconds: int,
    error: ErrorFactory,
    prefix: str = "family",
) -> str | None:
    """Admit all mandatory future attempts against one elapsed clock and deadline."""

    if now.tzinfo is None or now.utcoffset() is None or now < started_at:
        raise error(prefix + "-clock-invalid")
    usage = [SampledRunStateFile._usage(run.state, (), run.blocks, now=now) for run in runs]
    calls = sum(item.charged_provider_calls for item in usage)
    pending = sum(item.pending_runner_seconds for item in usage)
    if calls + reserve * cost.provider_calls > max_provider_calls:
        return prefix + "-provider-call-budget"
    pauses = 0.0
    if reserve:
        # A pending attempt has no completion time yet. Every subsequent attempt
        # still needs a complete pause after that unresolved completion.
        pauses = (
            reserve * inter_attempt_delay_seconds
            if any(run.state.pending is not None for run in runs)
            else family_pacing_delay(
                runs, now=now, delay=inter_attempt_delay_seconds, error=error, prefix=prefix
            )
            + (reserve - 1) * inter_attempt_delay_seconds
        )
    duration = pending + reserve * cost.runner_seconds + pauses
    if (now - started_at).total_seconds() + duration > max_wall_time_seconds:
        return prefix + "-wall-time-budget"
    if (
        confirmation_opened_at is not None
        and (now - confirmation_opened_at).total_seconds() + duration >= freshness_seconds
    ):
        return prefix + "-confirmation-freshness"
    return None


def previous_members_refusal[ChildT](
    members: Sequence[ChildT],
    runs: Sequence[FamilyRun[ChildT]],
    *,
    member_index: int,
    role: str,
    prefix: str = "family",
) -> str | None:
    """Require archived eligible same-phase predecessors in the frozen child order."""

    for member in members[:member_index]:
        earlier = next((run for run in runs if run.child == member), None)
        if earlier is None:
            return prefix + "-earlier-member-incomplete"
        index = next(
            (index for index, block in enumerate(earlier.blocks) if block.plan.role == role), None
        )
        if index is None or not (
            earlier.blocks[index].complete
            and earlier.blocks[index].eligible
            and earlier.state.blocks[index].archived
        ):
            return prefix + "-earlier-member-incomplete"
    return None


def final_selections_refusal[ChildT](
    members: Sequence[ChildT],
    runs: Sequence[FamilyRun[ChildT]],
    plans: Sequence[SamplingBlockPlan],
    *,
    selection_digest: str,
    selected_at: datetime,
    prefix: str = "family",
) -> str | None:
    """Complete publication of every child selection before any final dispatch."""

    for member, plan in zip(members, plans, strict=True):
        run = next((run for run in runs if run.child == member), None)
        expected = SampledFinalSelection(
            checkpoint_digest=selection_digest, selected_at=selected_at, plan=plan
        )
        if run is None or run.state.selection != expected:
            return prefix + "-confirmation-not-ready"
    return None
