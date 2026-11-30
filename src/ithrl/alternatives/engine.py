"""Bounded alternative discovery and independently confirmed private families."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ithrl.alternatives.contracts import (
    AlternativesError,
    AlternativesProfile,
    AlternativesState,
    FamilyChild,
    alternatives_implementation_digest,
    collection_refusal,
    validate_alternatives_action,
)
from ithrl.alternatives.preparation import (
    PreparedAlternatives,
    recorded_alternatives_cost,
    validate_alternatives_profile,
)
from ithrl.alternatives.results import (
    AlternativesEvidence,
    load_alternatives_result,
    write_alternatives_result,
)
from ithrl.alternatives.search import (
    CandidateSelection,
    DiscoveryTrial,
    next_proposal,
    proposal_refusal,
    screen_preservation,
    select_alternatives,
)
from ithrl.alternatives.storage import AlternativesStateFile, replace_state
from ithrl.case import CaseEvidence
from ithrl.case.filesystem import file_identity
from ithrl.context import UnsafeRemovalError, content_digest
from ithrl.experiment import (
    FamilySamplingArmTarget,
    FamilySamplingPairTargets,
    SampledFamilyCollectionPlan,
    SamplingArmTarget,
    SamplingPairTargets,
)
from ithrl.observations import (
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    sampling_schedule,
)
from ithrl.run_state import SampledFinalSelection, SampledRunState, SampledRunStateFile
from ithrl.runner import Candidate, PreparedAttempt, prepare_candidate
from ithrl.runner.contracts import (
    CandidateAdmission,
    CandidateInvalidError,
    CandidateMaterialization,
)
from ithrl.runner.model_identity import FixedModelRunner
from ithrl.sampling import SamplingCollectionResult, collect_sampling_block
from ithrl.statistics import BinomialSample, require_exact_numerics
from ithrl.workflow import PreparedExperiment


def _now() -> datetime:
    return datetime.now(UTC)


def _materialization(
    evidence: CaseEvidence, prepared: PreparedExperiment, candidate: Candidate
) -> str:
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
            raise AlternativesError("materialization-identity-unavailable")
        return prepared.runner.candidate_materialization_digest(attempt)
    if isinstance(prepared.runner, CandidateAdmission):
        prepared.runner.validate_candidate(attempt)
    return content_digest(
        evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
    )


def prepare_alternatives(
    evidence: CaseEvidence, prepared: PreparedExperiment, profile: AlternativesProfile
) -> PreparedAlternatives:
    """Validate current pure reconstruction without probing or executing a runner."""

    validate_alternatives_profile(evidence, profile)
    if (
        prepared.experiment != profile.experiment
        or prepared.execution_plan != profile.execution_plan
        or prepared.safety_policy != profile.execution_plan.safety_policy
        or prepared.resource_limits != profile.execution_plan.resource_limits
    ):
        raise AlternativesError("alternatives-current-execution-mismatch")
    config = profile.configuration
    require_exact_numerics()
    _materialization(evidence, prepared, profile.original)
    background = prepare_candidate(evidence, prepared.execution_plan, mutation=config.background)
    _materialization(evidence, prepared, background)
    return recorded_alternatives_cost(profile)


def _procedure(
    profile: AlternativesProfile, family_digest: str, slot: str
) -> SampledFamilyCollectionPlan:
    config = profile.configuration

    def arm(count: int) -> SamplingArmTarget:
        return SamplingArmTarget(required_valid=count, max_attempts=count)

    return SampledFamilyCollectionPlan(
        family_digest=family_digest,
        slot=slot,
        mode="discovery" if slot == "discovery" else "member",
        calibration=FamilySamplingPairTargets(
            original=FamilySamplingArmTarget(required_valid=3, max_attempts=3),
            candidate=FamilySamplingArmTarget(
                required_valid=0 if slot == "discovery" else 3,
                max_attempts=0 if slot == "discovery" else 3,
            ),
        ),
        search=SamplingPairTargets(original=arm(3), candidate=arm(3)),
        confirmation=SamplingPairTargets(
            original=arm(config.original_samples), candidate=arm(config.candidate_samples)
        ),
        background=config.background,
        freshness_seconds=config.freshness_seconds,
    )


def create_alternatives_run(
    *,
    case_path: Path,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    profile: AlternativesProfile,
    store: ObservationStore,
    clock: Callable[[], datetime] = _now,
) -> AlternativesStateFile:
    """Commit the exact parent and discovery creation intent before creating a child."""

    prepare_alternatives(evidence, prepared, profile)
    if case_path.absolute() != profile.case_path:
        raise AlternativesError("alternatives-case-location-mismatch")
    store.validate_existing()
    suffix = uuid4().hex
    run_id = "alternatives-" + suffix
    family = content_digest({"run_id": run_id, "profile_digest": profile.digest})
    candidate = prepare_candidate(
        evidence, prepared.execution_plan, mutation=profile.configuration.background
    )
    return AlternativesStateFile.create(
        AlternativesState(
            run_id=run_id,
            profile=profile,
            observation_store=store.path.absolute(),
            observation_store_identity=file_identity(store.path.lstat()),
            started_at=clock(),
            implementation_digest=alternatives_implementation_digest(),
            discovery=FamilyChild(
                slot="discovery",
                run_id=f"alt-{suffix}-discovery",
                candidate=candidate,
                materialization_digest=_materialization(evidence, prepared, candidate),
                procedure=_procedure(profile, family, "discovery"),
            ),
        )
    )


class _Campaign:
    """One owned parent; children retain authoritative observations and dispatch state."""

    def __init__(
        self,
        evidence: CaseEvidence,
        prepared: PreparedExperiment,
        state_file: AlternativesStateFile,
        store: ObservationStore,
        clock: Callable[[], datetime],
    ) -> None:
        from ithrl.alternatives.authority import FamilyAuthority

        self.evidence, self.prepared = evidence, prepared
        self.file, self.store, self.clock = state_file, store, clock
        self.state = state_file.load(store)
        admission = prepare_alternatives(evidence, prepared, self.state.profile)
        self.cost = admission.cost
        self.authority = FamilyAuthority(state_file, store, cost=self.cost)
        for child in (self.state.discovery, *self.state.members):
            current = prepare_candidate(
                evidence,
                prepared.execution_plan,
                child.candidate.removed_context_ids,
                mutation=self.state.profile.configuration.background,
            )
            if (
                current != child.candidate
                or _materialization(evidence, prepared, current) != child.materialization_digest
            ):
                raise AlternativesError("alternatives-current-materialization-mismatch")

    def update(self, **changes: object) -> None:
        updated = replace_state(self.state, **changes)
        self.file.write(updated)
        self.state = updated

    def child(self, child: FamilyChild) -> SampledRunStateFile:
        return self.file.ensure_child(self.state, child, self.store, cost=self.cost)

    def snapshot(self) -> AlternativesEvidence:
        # A write may fail before or after rename. Only the durable parent authorizes
        # a published result, including snapshots made while unwinding an exception.
        result = _snapshot_owned(self.file, self.store, self.clock)
        self.state = result.state
        return result

    def publish(
        self, runs: tuple[SampledRunState, ...], blocks: tuple[SamplingBlockEvidence, ...]
    ) -> AlternativesEvidence:
        result = AlternativesEvidence(
            state=self.state,
            runs=runs,
            blocks=blocks,
            execution_metadata=self.state.profile.execution_plan.inspection_metadata,
            recorded_at=self.clock(),
        )
        write_alternatives_result(
            self.state.profile.case_path / "results" / (self.state.run_id + ".json"), result
        )
        return result

    def _plan(
        self,
        child: FamilyChild,
        candidate: Candidate,
        role: Literal["calibration", "discovery", "confirmation"],
        block_id: str,
    ) -> SamplingBlockPlan:
        file = self.child(child)
        with file.acquire_lock(self.store):
            run = file.load(self.store)
            existing = next((b.plan for b in run.blocks if b.plan.block_id == block_id), None)
        if existing is not None:
            if existing.candidate_digest != candidate.digest or existing.role != role:
                raise AlternativesError("alternatives-block-intent-mismatch")
            return existing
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
        if role == "calibration":
            original, selected = 3, 0 if child.slot == "discovery" else 3
        else:
            original, selected = 3, 3
        return SamplingBlockPlan(
            block_id=block_id,
            role=role,
            procedure=child.procedure,
            original_identity=run.original_identity,
            candidate_identity=run.original_identity,
            original_candidate_digest=self.state.profile.original.digest,
            candidate_digest=candidate.digest,
            frozen_at=self.clock(),
            schedule_seed=seed,
            schedule=sampling_schedule(original, selected, seed) if selected else ("baseline",) * 3,
            provider_calls_per_attempt=self.cost.provider_calls,
        )

    async def collect(
        self, child: FamilyChild, candidate: Candidate, plan: SamplingBlockPlan
    ) -> SamplingCollectionResult:
        file = self.child(child)
        with file.acquire_lock(self.store):
            run = file.load(self.store)
            archived = next(
                (
                    progress
                    for progress in run.blocks
                    if progress.plan == plan and progress.archived
                ),
                None,
            )
            if archived is not None:
                self.authority.validate(
                    state_file=file, store=self.store, plan=plan, now=self.clock()
                )
                block = next(block for block in file.evidence(self.store) if block.plan == plan)
                if not block.complete or not block.eligible:
                    raise AlternativesError("alternatives-archived-block-incomplete")
                if (
                    block.attempts[-1].observation.recorded_at - self.state.started_at
                ).total_seconds() > self.state.profile.configuration.limits.max_wall_time_seconds:
                    raise AlternativesError("alternatives-completion-outside-budget")
                return SamplingCollectionResult(
                    block, file.usage(self.store, now=self.clock()), None
                )
        prepared = replace(
            self.prepared,
            identity=plan.original_identity,
            runner=FixedModelRunner(self.prepared.runner),
        )
        # Cache siblings outside the collector's store lock; only the currently owned child
        # changes while the parent is held. Progress snapshots never recursively lock SQLite.
        cache: dict[str, tuple[SampledRunState, tuple[SamplingBlockEvidence, ...]]] = {}
        for intent in (self.state.discovery, *self.state.members):
            sibling = self.file.child_file(self.state, intent)
            if sibling.path.exists():
                with sibling.acquire_lock(self.store):
                    current, _, blocks = sibling._read_validated(self.store)
                    cache[intent.run_id] = (current, blocks)

        def progress(_block: SamplingBlockEvidence) -> None:
            current, _, blocks = file._read_validated(self.store)
            cache[child.run_id] = (current, blocks)
            self.publish(
                tuple(value[0] for value in cache.values()),
                tuple(block for value in cache.values() for block in value[1]),
            )

        result = await collect_sampling_block(
            evidence=self.evidence,
            original=prepared,
            candidate=prepared,
            removed_context_ids=candidate.removed_context_ids,
            plan=plan,
            state_file=file,
            store=self.store,
            clock=self.clock,
            mutation=candidate.mutation,
            family_authority=self.authority,
            on_progress=progress,
        )
        if result.complete:
            with file.acquire_lock(self.store):
                run = file.load(self.store)
                if not run.blocks[-1].archived:
                    file.archive_block(self.store)
        elif result.stop_reason is not None:
            # Core reasons are controlled codes; never persist arbitrary exception text.
            self.update(refusal=collection_refusal(result.stop_reason))
        self.snapshot()
        return result

    async def calibration(self, child: FamilyChild) -> bool:
        plan = self._plan(child, child.candidate, "calibration", "calibration-" + child.slot)
        result = await self.collect(child, child.candidate, plan)
        if not result.complete:
            return False
        block = result.evidence
        if block.original_counts.matches < 2 or (
            child.slot != "discovery" and block.candidate_counts.matches < 2
        ):
            self.update(phase="stopped", refusal="alternatives-calibration-failed")
            self.snapshot()
            return False
        return True

    async def discover(self) -> None:
        if self.state.phase == "initial-calibration":
            if not await self.calibration(self.state.discovery):
                return
            self.update(phase="discovery", refusal=None)
        if self.state.phase == "discovery":
            while True:
                proposal = next_proposal(
                    self.state.profile.catalog,
                    self.state.trials,
                    max_examined=self.state.profile.configuration.max_proposals,
                    max_screens_per_branch=self.state.profile.configuration.screens_per_branch,
                )
                if self.state.active_proposal not in (None, proposal):
                    raise AlternativesError("alternatives-discovery-replay-mismatch")
                if proposal is None:
                    break
                self.update(active_proposal=proposal, refusal=None)
                trial = await self.examine()
                if trial is None:
                    return
                self.update(trials=(*self.state.trials, trial), active_proposal=None)
                self.snapshot()
            self.select()
        if self.state.phase == "calibration":
            for member in self.state.members:
                if not await self.calibration(member):
                    return
            self.update(phase="review", refusal=None)
            self.snapshot()

    async def examine(self) -> DiscoveryTrial | None:
        proposal = self.state.active_proposal
        if proposal is None:
            raise AlternativesError("alternatives-proposal-missing")
        try:
            closure = self.evidence.context.dependency_closure(
                (*proposal.base_removals, *proposal.requested_removals)
            )
        except UnsafeRemovalError:
            return DiscoveryTrial(proposal=proposal, status="invalid", refusal="candidate-invalid")
        if any(
            edit.context_id in closure for edit in self.state.profile.configuration.background.edits
        ):
            return DiscoveryTrial(proposal=proposal, status="invalid", refusal="background-overlap")
        candidate = prepare_candidate(
            self.evidence,
            self.prepared.execution_plan,
            tuple(closure),
            mutation=self.state.profile.configuration.background,
        )
        refusal = proposal_refusal(proposal, candidate.removed_context_ids)
        if refusal is not None:
            return DiscoveryTrial(
                proposal=proposal,
                status="invalid",
                refusal=refusal,
                effective_removals=candidate.removed_context_ids,
            )
        try:
            materialization = _materialization(self.evidence, self.prepared, candidate)
        except CandidateInvalidError:
            return DiscoveryTrial(proposal=proposal, status="invalid", refusal="candidate-invalid")
        values = {
            "effective_removals": candidate.removed_context_ids,
            "candidate_digest": candidate.digest,
            "materialization_digest": materialization,
        }
        if materialization == self.state.discovery.materialization_digest or any(
            trial.materialization_digest == materialization for trial in self.state.trials
        ):
            return DiscoveryTrial(proposal=proposal, status="duplicate", **values)
        plan = self._plan(
            self.state.discovery, candidate, "discovery", f"discovery-{len(self.state.trials):02d}"
        )
        result = await self.collect(self.state.discovery, candidate, plan)
        if not result.complete:
            return None
        block = result.evidence
        accepted = screen_preservation(
            BinomialSample(
                matches=block.candidate_counts.matches, valid=block.candidate_counts.valid
            ),
            BinomialSample(
                matches=block.original_counts.matches, valid=block.original_counts.valid
            ),
            margin=self.state.profile.configuration.margin,
        )
        return DiscoveryTrial(
            proposal=proposal,
            status="accepted" if accepted else "rejected",
            block_id=plan.block_id,
            **values,
        )

    def select(self) -> None:
        candidates = tuple(
            CandidateSelection(
                removed_context_ids=trial.effective_removals,
                retained_context_ids=tuple(
                    node.id
                    for node in self.evidence.context.nodes
                    if node.id not in trial.effective_removals
                ),
                candidate_digest=trial.candidate_digest,
                materialization_digest=trial.materialization_digest,
            )
            for trial in self.state.trials
            if trial.status == "accepted"
            and trial.candidate_digest is not None
            and trial.materialization_digest is not None
        )
        selected = select_alternatives(
            candidates, source_order=tuple(node.id for node in self.evidence.context.nodes)
        )
        if not selected:
            self.update(phase="stopped", refusal="alternatives-no-selection")
            self.snapshot()
            return
        members: list[FamilyChild] = []
        for index, selection in enumerate(selected, 1):
            slot: Literal["member-1", "member-2"] = "member-1" if index == 1 else "member-2"
            candidate = prepare_candidate(
                self.evidence,
                self.prepared.execution_plan,
                selection.removed_context_ids,
                mutation=self.state.profile.configuration.background,
            )
            if (
                candidate.digest != selection.candidate_digest
                or _materialization(self.evidence, self.prepared, candidate)
                != selection.materialization_digest
            ):
                raise AlternativesError("alternatives-selection-identity-mismatch")
            members.append(
                FamilyChild(
                    slot=slot,
                    run_id=self.state.discovery.run_id.removesuffix("discovery") + slot,
                    candidate=candidate,
                    materialization_digest=selection.materialization_digest,
                    procedure=_procedure(self.state.profile, self.state.family_digest, slot),
                )
            )
        selected_at = self.clock()
        discovery = self.child(self.state.discovery)
        with discovery.acquire_lock(self.store):
            blocks = discovery.evidence(self.store)
        if any(
            attempt.observation.recorded_at > selected_at
            for block in blocks
            for attempt in block.attempts
        ):
            raise AlternativesError("alternative-clock-precedes-progress")
        self.update(
            selected=selected,
            selected_at=selected_at,
            members=tuple(members),
            phase="calibration",
            refusal=None,
        )
        self.snapshot()

    def open_confirmation(self) -> None:
        if self.state.phase != "review":
            raise AlternativesError("alternatives-calibration-review-required")
        calibration: list[SamplingBlockEvidence] = []
        opened = self.clock()
        if self.state.selected_at is None:
            raise AlternativesError("alternatives-selection-missing")
        opened = max(opened, self.state.selected_at + timedelta(microseconds=1))
        plans: list[SamplingBlockPlan] = []
        for member in self.state.members:
            file = self.child(member)
            with file.acquire_lock(self.store):
                run, _, blocks = file._read_validated(self.store)
            if (
                len(blocks) != 1
                or not blocks[0].complete
                or not blocks[0].eligible
                or (blocks[0].original_counts.matches < 2 or blocks[0].candidate_counts.matches < 2)
            ):
                raise AlternativesError("alternatives-calibration-review-required")
            if any(attempt.observation.recorded_at > opened for attempt in blocks[0].attempts):
                raise AlternativesError("alternative-clock-precedes-progress")
            calibration.extend(blocks)
            digest = content_digest({"run_id": member.run_id, "role": "confirmation"})
            seed = int(digest[:16], 16)
            config = self.state.profile.configuration
            plans.append(
                SamplingBlockPlan(
                    block_id="confirmation-" + digest,
                    role="confirmation",
                    procedure=member.procedure,
                    original_identity=run.original_identity,
                    candidate_identity=run.original_identity,
                    original_candidate_digest=self.state.profile.original.digest,
                    candidate_digest=member.candidate.digest,
                    frozen_at=opened,
                    selected_at=self.state.selected_at,
                    schedule_seed=seed,
                    schedule=sampling_schedule(
                        config.original_samples, config.candidate_samples, seed
                    ),
                    provider_calls_per_attempt=self.cost.provider_calls,
                )
            )
        self.update(
            phase="confirmation",
            confirmation_opened_at=opened,
            confirmation_plans=tuple(plans),
            calibration_review_digest=content_digest(
                [b.model_dump(mode="json") for b in calibration]
            ),
            refusal=None,
        )
        self.snapshot()

    async def confirm(self) -> None:
        selected_at = self.state.selected_at
        if selected_at is None:
            raise AlternativesError("alternatives-selection-missing")
        # Parent commits all plans first; a crash may leave only a prefix of child selections.
        # Complete that publication idempotently before allowing the first final dispatch.
        for member, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            file = self.child(member)
            with file.acquire_lock(self.store):
                run = file.load(self.store)
                expected = SampledFinalSelection(
                    checkpoint_digest=self.state.selection_digest,
                    selected_at=selected_at,
                    plan=plan,
                )
                if run.selection is None:
                    file.select_family_candidate(
                        self.store, expected, authority=self.authority, now=self.clock()
                    )
                elif run.selection != expected:
                    raise AlternativesError("alternatives-child-selection-mismatch")
        for member, plan in zip(self.state.members, self.state.confirmation_plans, strict=True):
            result = await self.collect(member, member.candidate, plan)
            if not result.complete:
                return
        self.update(phase="complete", refusal=None)
        self.snapshot()


async def run_alternatives(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: AlternativesStateFile,
    store: ObservationStore,
    action: Literal["discover", "confirm", "resume"],
    clock: Callable[[], datetime] = _now,
) -> AlternativesEvidence:
    """Continue only committed phases; resume never opens the confirmation gate."""

    if action not in {"discover", "confirm", "resume"}:
        raise AlternativesError("alternatives-action-invalid")
    with state_file.acquire_lock():
        state = state_file.load(store)
        validate_alternatives_action(state, action)
        if state.phase in {"complete", "stopped"}:
            result = _snapshot_owned(state_file, store, clock)
            result.validate_for_case(evidence)
            return result
        campaign = _Campaign(evidence, prepared, state_file, store, clock)
        # Revalidate the complete durable history before an invocation can authorize
        # another dispatch. The same model validates published offline evidence.
        campaign.snapshot().validate_for_case(evidence)
        if action == "confirm" and campaign.state.phase == "review":
            campaign.open_confirmation()
        try:
            if campaign.state.phase in {"initial-calibration", "discovery", "calibration"}:
                await campaign.discover()
            elif campaign.state.phase == "confirmation":
                await campaign.confirm()
        except BaseException as execution_error:
            try:
                campaign.snapshot()
            except Exception as snapshot_error:
                raise execution_error from snapshot_error
            raise
        return campaign.snapshot()


def snapshot_alternatives(
    state_file: AlternativesStateFile,
    store: ObservationStore,
    *,
    clock: Callable[[], datetime] = _now,
) -> AlternativesEvidence:
    """Resolve owned durable evidence after a failure without reconstructing a runner."""

    with state_file.acquire_lock():
        return _snapshot_owned(state_file, store, clock)


def _snapshot_owned(
    state_file: AlternativesStateFile, store: ObservationStore, clock: Callable[[], datetime]
) -> AlternativesEvidence:
    state = state_file.load(store)
    path = state.profile.case_path / "results" / (state.run_id + ".json")
    if state.phase in {"complete", "stopped"} and path.exists():
        published = load_alternatives_result(path)
        if published.state == state:
            return published
    runs: list[SampledRunState] = []
    blocks: list[SamplingBlockEvidence] = []
    for child in (state.discovery, *state.members):
        file = state_file.child_file(state, child)
        if file.path.exists():
            with file.acquire_lock(store):
                current, _, resolved = file._read_validated(store)
                runs.append(current)
                blocks.extend(resolved)
    result = AlternativesEvidence(
        state=state,
        runs=tuple(runs),
        blocks=tuple(blocks),
        execution_metadata=state.profile.execution_plan.inspection_metadata,
        recorded_at=clock(),
    )
    write_alternatives_result(path, result)
    return result
