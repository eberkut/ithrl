"""Complete calibration, reviewed final selection and durable ablation collection."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ithrl.ablation.authority import AblationAuthority
from ithrl.ablation.contracts import (
    AblationChild,
    AblationError,
    AblationProfile,
    AblationState,
    ablation_calibration_identity,
    ablation_implementation_digest,
    ablation_members,
    calibration_matches,
    collection_refusal,
    validate_ablation_action,
)
from ithrl.ablation.preparation import (
    PreparedAblation,
    recorded_ablation_cost,
    validate_ablation_profile,
)
from ithrl.ablation.results import (
    AblationEvidence,
    load_ablation_result,
    write_ablation_result,
)
from ithrl.ablation.storage import AblationStateFile, replace_state
from ithrl.case import CaseEvidence
from ithrl.case.filesystem import file_identity, sync_directory
from ithrl.context import content_digest
from ithrl.families.collection import (
    candidate_materialization,
    collect_family_block,
    make_confirmation_plan,
)
from ithrl.observations import (
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    sampling_schedule,
)
from ithrl.run_state import SampledFinalSelection, SampledRunState, SampledRunStateFile
from ithrl.sampling import SamplingCollectionResult
from ithrl.workflow import PreparedExperiment


def _now() -> datetime:
    return datetime.now(UTC)


def _validate_materializations(
    evidence: CaseEvidence, prepared: PreparedExperiment, profile: AblationProfile
) -> None:
    candidates = (
        profile.original,
        profile.selected_candidate,
        *(neighbor.candidate for neighbor in profile.neighbors),
    )
    hashes = tuple(
        candidate_materialization(evidence, prepared, candidate, error=AblationError)
        for candidate in candidates
    )
    expected = (
        profile.original_materialization_digest,
        profile.selected_materialization_digest,
        *(neighbor.materialization_digest for neighbor in profile.neighbors),
    )
    if hashes != expected:
        raise AblationError("ablation-current-materialization-mismatch")


def prepare_ablation(
    evidence: CaseEvidence, prepared: PreparedExperiment, profile: AblationProfile
) -> PreparedAblation:
    """Revalidate the complete pure reconstruction family without execution."""
    validate_ablation_profile(evidence, profile)
    if (
        prepared.experiment != profile.experiment
        or prepared.execution_plan != profile.execution_plan
        or prepared.safety_policy != profile.execution_plan.safety_policy
        or prepared.resource_limits != profile.execution_plan.resource_limits
    ):
        raise AblationError("ablation-current-execution-mismatch")
    budget = recorded_ablation_cost(profile)
    _validate_materializations(evidence, prepared, profile)
    return budget


def create_ablation_run(
    *,
    case_path: Path,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    profile: AblationProfile,
    store: ObservationStore,
    clock: Callable[[], datetime] = _now,
) -> AblationStateFile:
    """Commit the entire ablation family and every child intent before collection."""
    prepare_ablation(evidence, prepared, profile)
    if case_path.absolute() != profile.case_path:
        raise AblationError("ablation-case-location-mismatch")
    store.validate_existing()
    suffix = uuid4().hex
    run_id = "ablation-" + suffix
    members = ablation_members(profile, suffix)
    return AblationStateFile.create(
        AblationState(
            run_id=run_id,
            profile=profile,
            observation_store=store.path.absolute(),
            observation_store_identity=file_identity(store.path.lstat()),
            started_at=clock(),
            implementation_digest=ablation_implementation_digest(),
            members=tuple(members),
        )
    )


class _Campaign:
    def __init__(
        self,
        evidence: CaseEvidence,
        prepared: PreparedExperiment,
        state_file: AblationStateFile,
        store: ObservationStore,
        clock: Callable[[], datetime],
    ) -> None:
        self.evidence, self.prepared, self.file, self.store, self.clock = (
            evidence,
            prepared,
            state_file,
            store,
            clock,
        )
        self.state = state_file.load(store)
        self.cost = prepare_ablation(evidence, prepared, self.state.profile).cost
        self.authority = AblationAuthority(state_file, store, cost=self.cost)

    def update(self, **changes: object) -> None:
        updated = replace_state(self.state, **changes)
        self.file.write(updated)
        self.state = updated

    def child(self, child: AblationChild) -> SampledRunStateFile:
        instance = self.file.ensure_child(self.state, child, self.store, cost=self.cost)
        self.state = self.file.load(self.store)
        return instance

    def snapshot(self) -> AblationEvidence:
        result = _snapshot_owned(self.file, self.store, self.clock)
        self.state = result.state
        return result

    def publish(
        self, runs: tuple[SampledRunState, ...], blocks: tuple[SamplingBlockEvidence, ...]
    ) -> None:
        result = AblationEvidence(
            state=self.state,
            runs=runs,
            blocks=blocks,
            execution_metadata=self.state.profile.execution_plan.inspection_metadata,
            recorded_at=self.clock(),
        )
        write_ablation_result(
            self.state.profile.case_path / "results" / (self.state.run_id + ".json"), result
        )

    def calibration_plan(self, child: AblationChild) -> SamplingBlockPlan:
        file = self.child(child)
        with file.acquire_lock(self.store, recover_store=False):
            run = file.load(self.store)
        if run.blocks:
            return run.blocks[0].plan
        block_id, seed = ablation_calibration_identity(
            run_id=child.run_id, slot=child.slot, seed=self.state.profile.configuration.seed
        )
        return SamplingBlockPlan(
            block_id=block_id,
            role="calibration",
            procedure=child.procedure,
            original_identity=run.original_identity,
            candidate_identity=run.original_identity,
            original_candidate_digest=child.reference.digest,
            candidate_digest=child.candidate.digest,
            frozen_at=self.clock(),
            schedule_seed=seed,
            schedule=sampling_schedule(3, 3, seed),
            provider_calls_per_attempt=self.cost.provider_calls,
        )

    async def collect(
        self, child: AblationChild, plan: SamplingBlockPlan
    ) -> SamplingCollectionResult:
        result = await collect_family_block(
            evidence=self.evidence,
            prepared=self.prepared,
            candidate=child.candidate,
            plan=plan,
            state_file=self.child(child),
            family_files=tuple(
                self.file.child_file(self.state, member) for member in self.state.members
            ),
            store=self.store,
            authority=self.authority,
            started_at=self.state.started_at,
            max_wall_time_seconds=self.state.profile.configuration.limits.max_wall_time_seconds,
            clock=self.clock,
            error=AblationError,
            prefix="ablation",
            on_progress=self.publish,
        )
        if not result.complete and result.stop_reason is not None:
            self.update(refusal=collection_refusal(result.stop_reason))
        if not result.already_archived:
            self.snapshot()
        return result

    async def calibrate(self) -> None:
        for child in self.state.members:
            if not (await self.collect(child, self.calibration_plan(child))).complete:
                return
        for child in self.state.members:
            file = self.child(child)
            with file.acquire_lock(self.store, recover_store=False):
                run, _, blocks = file._read_validated(self.store)
            if not run.blocks[0].archived or not calibration_matches(
                blocks[0], preservation=child.slot == "preservation"
            ):
                self.update(phase="stopped", refusal="calibration-failed")
                self.snapshot()
                return
        self.update(phase="review", refusal=None)
        self.snapshot()

    def open_confirmation(self) -> None:
        if self.state.phase != "review":
            raise AblationError("ablation-calibration-review-required")
        path = self.state.profile.case_path / "results" / (self.state.run_id + ".json")
        review = load_ablation_result(path)
        opened = max(self.clock(), self.state.selected_at + timedelta(microseconds=1))
        if opened < review.recorded_at:
            raise AblationError("ablation-clock-precedes-progress")
        plans: list[SamplingBlockPlan] = []
        calibration: list[SamplingBlockEvidence] = []
        runs: list[SampledRunState] = []
        for member in self.state.members:
            file = self.child(member)
            with file.acquire_lock(self.store, recover_store=False):
                run, _, blocks = file._read_validated(self.store)
            if (
                len(blocks) != 1
                or not blocks[0].complete
                or not blocks[0].eligible
                or not run.blocks[0].archived
                or not calibration_matches(blocks[0], preservation=member.slot == "preservation")
            ):
                raise AblationError("ablation-calibration-review-required")
            if any(item.observation.recorded_at > opened for item in blocks[0].attempts):
                raise AblationError("ablation-clock-precedes-progress")
            calibration.append(blocks[0])
            runs.append(run)
            plans.append(
                make_confirmation_plan(
                    run_id=member.run_id,
                    procedure=member.procedure,
                    identity=run.original_identity,
                    reference_candidate_digest=member.reference.digest,
                    candidate_digest=member.candidate.digest,
                    selected_at=self.state.selected_at,
                    frozen_at=opened,
                    provider_calls_per_attempt=self.cost.provider_calls,
                )
            )
        recorded_at = self.clock()
        if recorded_at < opened:
            raise AblationError("ablation-clock-precedes-progress")
        state = replace_state(
            self.state,
            phase="confirmation",
            confirmation_opened_at=opened,
            confirmation_plans=tuple(plans),
            calibration_review_digest=content_digest(
                [block.model_dump(mode="json") for block in calibration]
            ),
            refusal=None,
        )
        result = AblationEvidence(
            state=state,
            runs=tuple(runs),
            blocks=tuple(calibration),
            execution_metadata=state.profile.execution_plan.inspection_metadata,
            recorded_at=recorded_at,
        )
        self.file.write(state)
        self.state = state
        write_ablation_result(path, result)

    async def confirm(self) -> None:
        for child, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            file = self.child(child)
            with file.acquire_lock(self.store, recover_store=False):
                run = file.load(self.store)
                selection = SampledFinalSelection(
                    checkpoint_digest=self.state.selection_digest,
                    selected_at=self.state.selected_at,
                    plan=plan,
                )
                if run.selection is None:
                    file.select_family_candidate(
                        self.store, selection, authority=self.authority, now=self.clock()
                    )
                elif run.selection != selection:
                    raise AblationError("ablation-child-selection-mismatch")
        for child, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            if not (await self.collect(child, plan)).complete:
                return
        self.update(phase="complete", refusal=None)
        self.snapshot()


async def run_ablation(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: AblationStateFile,
    store: ObservationStore,
    action: Literal["calibrate", "confirm", "resume"],
    clock: Callable[[], datetime] = _now,
) -> AblationEvidence:
    """Resume only an already authorized phase; review never opens confirmation itself."""
    if action not in {"calibrate", "confirm", "resume"}:
        raise AblationError("ablation-action-invalid")
    with state_file.acquire_lock():
        state = state_file.load(store)
        validate_ablation_action(state, action)
        if state.phase in {"complete", "stopped"}:
            result = _snapshot_owned(state_file, store, clock)
            result.validate_for_case(evidence)
            return result
        if state.phase != "review" or action == "confirm":
            # A prior rename may be visible after its directory sync failed.
            # Re-establish all canonical authority before any sibling can dispatch.
            sync_directory(state_file.path.parent)
            for child in state.members:
                if child.slot in state.initialized_children:
                    file = state_file.child_file(state, child)
                    with file.acquire_lock(store, recover_store=False):
                        sync_directory(file.path.parent)
        campaign = _Campaign(evidence, prepared, state_file, store, clock)
        campaign.snapshot().validate_for_case(evidence)
        try:
            if action == "confirm" and campaign.state.phase == "review":
                campaign.open_confirmation()
            if campaign.state.phase == "calibration":
                await campaign.calibrate()
            elif campaign.state.phase == "confirmation":
                await campaign.confirm()
        except BaseException as execution_error:
            try:
                campaign.snapshot()
            except Exception as snapshot_error:
                raise execution_error from snapshot_error
            raise
        return campaign.snapshot()


def snapshot_ablation(
    state_file: AblationStateFile,
    store: ObservationStore,
    *,
    clock: Callable[[], datetime] = _now,
) -> AblationEvidence:
    with state_file.acquire_lock():
        return _snapshot_owned(state_file, store, clock)


def _snapshot_owned(
    state_file: AblationStateFile, store: ObservationStore, clock: Callable[[], datetime]
) -> AblationEvidence:
    state = state_file.load(store)
    path = state.profile.case_path / "results" / (state.run_id + ".json")
    runs: list[SampledRunState] = []
    blocks: list[SamplingBlockEvidence] = []
    for child in state.members:
        file = state_file.child_file(state, child)
        if file.path.exists():
            with file.acquire_lock(store, recover_store=False):
                run, _, resolved = file._read_validated(store)
            runs.append(run)
            blocks.extend(resolved)
    result = AblationEvidence(
        state=state,
        runs=tuple(runs),
        blocks=tuple(blocks),
        execution_metadata=state.profile.execution_plan.inspection_metadata,
        recorded_at=clock(),
    )
    if state.phase in {"complete", "stopped"} and path.exists():
        previous = load_ablation_result(path)
        if previous.state == state:
            if previous.model_dump(exclude={"recorded_at"}) != result.model_dump(
                exclude={"recorded_at"}
            ):
                raise AblationError("ablation-terminal-evidence-changed")
            return previous
    write_ablation_result(path, result)
    return result
