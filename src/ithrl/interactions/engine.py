"""Neutral calibration, reviewed confirmation and durable four-cell collection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ithrl.case import CaseEvidence
from ithrl.case.filesystem import file_identity
from ithrl.context import content_digest
from ithrl.families.collection import (
    candidate_materialization,
    collect_family_block,
    make_confirmation_plan,
)
from ithrl.interactions.authority import InteractionAuthority
from ithrl.interactions.contracts import (
    InteractionChild,
    InteractionError,
    InteractionProfile,
    InteractionSlot,
    InteractionState,
    collection_refusal,
    interaction_collection_plan,
    interaction_implementation_digest,
    validate_interaction_action,
)
from ithrl.interactions.preparation import (
    PreparedInteraction,
    recorded_interaction_cost,
    validate_interaction_profile,
)
from ithrl.interactions.results import (
    InteractionEvidence,
    load_interaction_result,
    write_interaction_result,
)
from ithrl.interactions.storage import InteractionStateFile, replace_state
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


@dataclass(frozen=True, slots=True)
class InteractionAdmission:
    """One current pure reconstruction; no snapshot survives a callback or wait."""

    budget: PreparedInteraction
    materialization_digests: tuple[str, ...]


def _materializations(
    evidence: CaseEvidence, prepared: PreparedExperiment, profile: InteractionProfile
) -> tuple[str, ...]:
    candidate_materialization(evidence, prepared, profile.original, error=InteractionError)
    hashes = tuple(
        candidate_materialization(evidence, prepared, cell.candidate, error=InteractionError)
        for cell in profile.cells
    )
    if len(set(hashes)) != 4:
        raise InteractionError("interaction-materialization-collision")
    return hashes


def prepare_interaction(
    evidence: CaseEvidence, prepared: PreparedExperiment, profile: InteractionProfile
) -> InteractionAdmission:
    """Revalidate all four pure reconstructions without a runtime probe or execution."""
    validate_interaction_profile(evidence, profile)
    if (
        prepared.experiment != profile.experiment
        or prepared.execution_plan != profile.execution_plan
        or prepared.safety_policy != profile.execution_plan.safety_policy
        or prepared.resource_limits != profile.execution_plan.resource_limits
    ):
        raise InteractionError("interaction-current-execution-mismatch")
    return InteractionAdmission(
        recorded_interaction_cost(profile), _materializations(evidence, prepared, profile)
    )


def create_interaction_run(
    *,
    case_path: Path,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    profile: InteractionProfile,
    store: ObservationStore,
    clock: Callable[[], datetime] = _now,
) -> InteractionStateFile:
    """Commit the complete four-cell family and both child intents before collection."""
    admission = prepare_interaction(evidence, prepared, profile)
    if case_path.absolute() != profile.case_path:
        raise InteractionError("interaction-case-location-mismatch")
    store.validate_existing()
    hashes = admission.materialization_digests
    suffix = uuid4().hex
    run_id = "interaction-" + suffix
    family = content_digest({"run_id": run_id, "profile_digest": profile.digest})
    members = []
    for index in range(2):
        slot: InteractionSlot = "cells-1" if index == 0 else "cells-2"
        members.append(
            InteractionChild(
                slot=slot,
                run_id=f"int-{suffix}-{slot}",
                reference=profile.cells[2 * index].candidate,
                candidate=profile.cells[2 * index + 1].candidate,
                reference_materialization_digest=hashes[2 * index],
                materialization_digest=hashes[2 * index + 1],
                procedure=interaction_collection_plan(profile, family, slot),
            )
        )
    return InteractionStateFile.create(
        InteractionState(
            run_id=run_id,
            profile=profile,
            observation_store=store.path.absolute(),
            observation_store_identity=file_identity(store.path.lstat()),
            started_at=clock(),
            implementation_digest=interaction_implementation_digest(),
            members=tuple(members),
        )
    )


class _Campaign:
    def __init__(
        self,
        evidence: CaseEvidence,
        prepared: PreparedExperiment,
        state_file: InteractionStateFile,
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
        admission = prepare_interaction(evidence, prepared, self.state.profile)
        self.cost = admission.budget.cost
        hashes = admission.materialization_digests
        if hashes != tuple(
            digest
            for child in self.state.members
            for digest in (child.reference_materialization_digest, child.materialization_digest)
        ):
            raise InteractionError("interaction-current-materialization-mismatch")
        self.authority = InteractionAuthority(state_file, store, cost=self.cost)

    def update(self, **changes: object) -> None:
        updated = replace_state(self.state, **changes)
        self.file.write(updated)
        self.state = updated

    def child(self, child: InteractionChild) -> SampledRunStateFile:
        instance = self.file.ensure_child(self.state, child, self.store, cost=self.cost)
        if child.slot not in self.state.initialized_children:
            self.state = self.file.load(self.store)
        elif not instance.path.exists():
            raise InteractionError("interaction-initialized-child-missing")
        return instance

    def snapshot(self) -> InteractionEvidence:
        result = _snapshot_owned(self.file, self.store, self.clock)
        self.state = result.state
        return result

    def publish(
        self, runs: tuple[SampledRunState, ...], blocks: tuple[SamplingBlockEvidence, ...]
    ) -> None:
        result = InteractionEvidence(
            state=self.state,
            runs=runs,
            blocks=blocks,
            execution_metadata=self.state.profile.execution_plan.inspection_metadata,
            recorded_at=self.clock(),
        )
        write_interaction_result(
            self.state.profile.case_path / "results" / (self.state.run_id + ".json"), result
        )

    def calibration_plan(self, child: InteractionChild) -> SamplingBlockPlan:
        file = self.child(child)
        with file.acquire_lock(self.store, recover_store=False):
            run = file.load(self.store)
        if run.blocks:
            return run.blocks[0].plan
        block_id = "calibration-" + child.slot
        seed = int(
            content_digest(
                {
                    "run_id": child.run_id,
                    "block_id": block_id,
                    "seed": self.state.profile.configuration.seed,
                }
            )[:16],
            16,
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
        self, child: InteractionChild, plan: SamplingBlockPlan
    ) -> SamplingCollectionResult:
        result = await collect_family_block(
            evidence=self.evidence,
            prepared=self.prepared,
            candidate=child.candidate,
            plan=plan,
            state_file=self.child(child),
            family_files=tuple(
                self.file.child_file(self.state, member)
                for member in self.state.members
                if member.slot in self.state.initialized_children
            ),
            store=self.store,
            authority=self.authority,
            started_at=self.state.started_at,
            max_wall_time_seconds=self.state.profile.configuration.limits.max_wall_time_seconds,
            clock=self.clock,
            error=InteractionError,
            prefix="interaction",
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
        # Match rates and their ordering are deliberately irrelevant to this gate.
        self.update(phase="review", refusal=None)

    def open_confirmation(self) -> None:
        if self.state.phase != "review":
            raise InteractionError("interaction-calibration-review-required")
        opened = max(self.clock(), self.state.selected_at + timedelta(microseconds=1))
        plans: list[SamplingBlockPlan] = []
        calibration: list[SamplingBlockEvidence] = []
        for member in self.state.members:
            file = self.child(member)
            with file.acquire_lock(self.store, recover_store=False):
                run, _, blocks = file._read_validated(self.store)
            if (
                len(blocks) != 1
                or not blocks[0].complete
                or not blocks[0].eligible
                or not run.blocks[0].archived
            ):
                raise InteractionError("interaction-calibration-review-required")
            if any(item.observation.recorded_at > opened for item in blocks[0].attempts):
                raise InteractionError("interaction-clock-precedes-progress")
            calibration.append(blocks[0])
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
        self.update(
            phase="confirmation",
            confirmation_opened_at=opened,
            confirmation_plans=tuple(plans),
            calibration_review_digest=content_digest(
                [block.model_dump(mode="json") for block in calibration]
            ),
            refusal=None,
        )
        self.snapshot()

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
                    raise InteractionError("interaction-child-selection-mismatch")
        for child, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            if not (await self.collect(child, plan)).complete:
                return
        self.update(phase="complete", refusal=None)


async def run_interaction(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: InteractionStateFile,
    store: ObservationStore,
    action: Literal["calibrate", "confirm", "resume"],
    clock: Callable[[], datetime] = _now,
) -> InteractionEvidence:
    """Resume only an already authorized phase; review never opens confirmation itself."""
    if action not in {"calibrate", "confirm", "resume"}:
        raise InteractionError("interaction-action-invalid")
    with state_file.acquire_lock():
        state = state_file.load(store)
        validate_interaction_action(state, action)
        if state.phase in {"complete", "stopped"}:
            result = _snapshot_owned(state_file, store, clock)
            result.validate_for_case(evidence)
            return result
        if state.phase != "review" or action == "confirm":
            state_file.sync_initialized(
                store,
                (
                    state_file.child_file(state, child)
                    for child in state.members
                    if child.slot in state.initialized_children
                ),
            )
        campaign = _Campaign(evidence, prepared, state_file, store, clock)
        initial = campaign.snapshot()
        initial.validate_for_case(evidence)
        if state.phase == "review" and action != "confirm":
            return initial
        try:
            if action == "confirm" and campaign.state.phase == "review":
                campaign.open_confirmation()
            if campaign.state.phase == "calibration":
                await campaign.calibrate()
            elif campaign.state.phase == "confirmation":
                await campaign.confirm()
            return campaign.snapshot()
        except BaseException as execution_error:
            try:
                campaign.snapshot()
            except Exception as snapshot_error:
                raise execution_error from snapshot_error
            raise


def snapshot_interaction(
    state_file: InteractionStateFile,
    store: ObservationStore,
    *,
    clock: Callable[[], datetime] = _now,
) -> InteractionEvidence:
    with state_file.acquire_lock():
        return _snapshot_owned(state_file, store, clock)


def _snapshot_owned(
    state_file: InteractionStateFile, store: ObservationStore, clock: Callable[[], datetime]
) -> InteractionEvidence:
    resolved: list[SamplingBlockEvidence] = []
    state, children = state_file.load_with_children(store, snapshot_blocks=resolved)
    return InteractionEvidence.snapshot(
        state_file,
        state,
        children,
        resolved,
        path=state.profile.case_path / "results" / (state.run_id + ".json"),
        terminal=state.phase in {"complete", "stopped"},
        load=load_interaction_result,
        write=write_interaction_result,
        metadata=state.profile.execution_plan.inspection_metadata,
        clock=clock,
    )
