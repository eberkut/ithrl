"""Deterministic plans and bounded collection composition for family workflows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from ithrl.case import CaseEvidence
from ithrl.context import content_digest
from ithrl.experiment import SampledFamilyCollectionPlan
from ithrl.families.storage import ErrorFactory
from ithrl.observations import (
    ObservationIdentity,
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    sampling_schedule,
)
from ithrl.run_state import FamilyCollectionAuthority, SampledRunState, SampledRunStateFile
from ithrl.runner import Candidate, PreparedAttempt
from ithrl.runner.contracts import CandidateAdmission, CandidateMaterialization
from ithrl.runner.model_identity import FixedModelRunner
from ithrl.sampling import SamplingCollectionResult, _collect_sampling_block_owned
from ithrl.workflow import PreparedExperiment

type FamilyProgress = Callable[
    [tuple[SampledRunState, ...], tuple[SamplingBlockEvidence, ...]], object
]


def candidate_materialization(
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    candidate: Candidate,
    *,
    error: ErrorFactory,
) -> str:
    """Validate pure reconstruction and identify the actual prospective input bytes."""

    attempt = PreparedAttempt(
        evidence=evidence,
        candidate=candidate,
        target=prepared.experiment.target,
        execution_plan=prepared.execution_plan,
        safety_policy=prepared.safety_policy,
        resource_limits=prepared.resource_limits,
        phase="discovery",
        arm="candidate",
    )
    if not evidence.has_request:
        if not isinstance(prepared.runner, CandidateMaterialization):
            raise error("materialization-identity-unavailable")
        return prepared.runner.candidate_materialization_digest(attempt)
    if isinstance(prepared.runner, CandidateAdmission):
        prepared.runner.validate_candidate(attempt)
    return content_digest(
        evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
    )


def make_confirmation_plan(
    *,
    run_id: str,
    procedure: SampledFamilyCollectionPlan,
    identity: ObservationIdentity,
    reference_candidate_digest: str,
    candidate_digest: str,
    selected_at: datetime,
    frozen_at: datetime,
    provider_calls_per_attempt: int,
) -> SamplingBlockPlan:
    """Derive the child's single holdout without reading outcomes or choosing a sign."""

    digest = content_digest({"run_id": run_id, "role": "confirmation"})
    seed = int(digest[:16], 16)
    return SamplingBlockPlan(
        block_id="confirmation-" + digest,
        role="confirmation",
        procedure=procedure,
        original_identity=identity,
        candidate_identity=identity,
        original_candidate_digest=reference_candidate_digest,
        candidate_digest=candidate_digest,
        frozen_at=frozen_at,
        selected_at=selected_at,
        schedule_seed=seed,
        schedule=sampling_schedule(
            procedure.confirmation.original.max_attempts,
            procedure.confirmation.candidate.max_attempts,
            seed,
        ),
        provider_calls_per_attempt=provider_calls_per_attempt,
    )


async def collect_family_block(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    candidate: Candidate,
    plan: SamplingBlockPlan,
    state_file: SampledRunStateFile,
    family_files: tuple[SampledRunStateFile, ...],
    store: ObservationStore,
    authority: FamilyCollectionAuthority,
    started_at: datetime,
    max_wall_time_seconds: int,
    clock: Callable[[], datetime],
    error: ErrorFactory,
    prefix: str = "family",
    on_progress: FamilyProgress | None = None,
) -> SamplingCollectionResult:
    """Collect one parent-owned block without replaying archived work.

    Resolve siblings before acquiring the collector's store lock. Progress updates
    refresh only the currently owned child, so publishing cannot recursively lock
    SQLite. The caller retains the parent lock for this entire operation.
    """

    if state_file.path not in {file.path for file in family_files}:
        raise error(prefix + "-foreign-child")
    with state_file.acquire_lock(store, recover_store=False):
        run, calibration, blocks = state_file._read_validated(store)
        archived = next(
            (progress for progress in run.blocks if progress.plan == plan and progress.archived),
            None,
        )
        if archived is not None:
            authority.validate(state_file=state_file, store=store, plan=plan, now=clock())
            block = next(block for block in blocks if block.plan == plan)
            if not block.complete or not block.eligible:
                raise error(prefix + "-archived-block-incomplete")
            if (
                block.attempts[-1].observation.recorded_at - started_at
            ).total_seconds() > max_wall_time_seconds:
                raise error(prefix + "-completion-outside-budget")
            return SamplingCollectionResult(
                block,
                state_file._usage(run, calibration, blocks, now=clock()),
                None,
                already_archived=True,
            )
    original = replace(
        prepared,
        identity=plan.original_identity,
        runner=FixedModelRunner(prepared.runner),
    )
    cache: dict[str, tuple[SampledRunState, tuple[SamplingBlockEvidence, ...]]] = {}
    if on_progress is not None:
        for sibling in family_files:
            if sibling.path == state_file.path:
                # Reserve the child's position. The collector supplies its fresh evidence.
                cache[run.run_id] = (run, blocks)
            elif sibling.path.exists():
                with sibling.acquire_lock(store, recover_store=False):
                    current, _, sibling_blocks = sibling._read_validated(store)
                    cache[current.run_id] = (current, sibling_blocks)

        def progress(current: SampledRunState, blocks: tuple[SamplingBlockEvidence, ...]) -> None:
            cache[current.run_id] = (current, blocks)
            on_progress(
                tuple(value[0] for value in cache.values()),
                tuple(block for value in cache.values() for block in value[1]),
            )
    else:
        progress = None

    with state_file.acquire_lock(store, recover_store=False):
        result = await _collect_sampling_block_owned(
            evidence=evidence,
            original=original,
            candidate=original,
            removed_context_ids=candidate.removed_context_ids,
            plan=plan,
            state_file=state_file,
            store=store,
            clock=clock,
            mutation=candidate.mutation,
            family_authority=authority,
            on_resolved=progress,
        )
        if result.complete:
            # A progress callback may already have archived the completed block.
            state_file.archive_block(store, allow_archived=True)
    return result
