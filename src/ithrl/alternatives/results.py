"""Private alternative-family evidence and source-bound offline interpretation."""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ithrl.alternatives.contracts import (
    MAX_ALTERNATIVES_BYTES,
    AlternativesState,
    Contract,
    FamilyChild,
)
from ithrl.alternatives.inference import AlternativePreservation, confirm_preservation
from ithrl.alternatives.search import (
    CandidateSelection,
    DiscoveryTrial,
    incomparable,
    next_proposal,
    screen_preservation,
    select_alternatives,
)
from ithrl.alternatives.storage import read_private_json
from ithrl.case import CaseEvidence
from ithrl.case.filesystem import (
    prepare_private_directory,
    reject_symlink_components,
    rename_noreplace,
    sync_directory,
)
from ithrl.context import content_digest
from ithrl.execution import ExecutionPlanMetadata
from ithrl.observations import ObservationIdentity, SamplingBlockEvidence
from ithrl.path_safety import private_file_lock, validate_directory_chain
from ithrl.run_state import SampledRunState, SampledRunStateFile, SamplingBlockProgress
from ithrl.runner import Candidate, prepare_candidate
from ithrl.statistics import BinomialSample
from ithrl.text_sections import TextSectionRemoval


class AlternativesEvidence(Contract):
    """Resolved child observations; stored state never supplies a statistical verdict."""

    schema_version: Literal[1] = 1
    kind: Literal["alternatives-evidence"] = "alternatives-evidence"
    state: AlternativesState = Field(repr=False)
    runs: tuple[SampledRunState, ...] = Field(repr=False)
    blocks: tuple[SamplingBlockEvidence, ...] = Field(repr=False)
    execution_metadata: ExecutionPlanMetadata
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("alternative evidence time requires an offset")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_evidence(self) -> AlternativesEvidence:
        state, profile = self.state, self.state.profile
        if self.execution_metadata != profile.execution_plan.inspection_metadata:
            raise ValueError("alternative execution metadata differs from its profile")
        if any(
            time is not None and time > self.recorded_at
            for time in (state.started_at, state.selected_at, state.confirmation_opened_at)
        ):
            raise ValueError("alternative evidence precedes its recorded lifecycle")
        children = {child.run_id: child for child in (state.discovery, *state.members)}
        if len(state.selected) == 2 and not incomparable(*state.selected):
            raise ValueError("alternative selected contexts must remain structurally incomparable")
        runs = {run.run_id: run for run in self.runs}
        if len(runs) != len(self.runs) or not runs.keys() <= children.keys():
            raise ValueError("alternative evidence has duplicate or foreign child runs")
        block_map = {block.plan.block_id: block for block in self.blocks}
        if len(block_map) != len(self.blocks):
            raise ValueError("alternative evidence has duplicate block identities")
        expected_blocks = {progress.plan.block_id for run in self.runs for progress in run.blocks}
        if expected_blocks != block_map.keys() or sum(len(run.blocks) for run in self.runs) != len(
            self.blocks
        ):
            raise ValueError("alternative resolved blocks differ from child progress")
        if state.confirmation_plans and len(state.confirmation_plans) != len(state.members):
            raise ValueError("alternative final plans require the complete selected family")
        observations: set[str] = set()
        attempts: set[str] = set()
        for child in children.values():
            self._validate_child_intent(child)
        for run in self.runs:
            child = children[run.run_id]
            self._validate_run(run, child)
            for progress in run.blocks:
                block = block_map[progress.plan.block_id]
                if block.plan != progress.plan or len(block.attempts) != len(progress.observations):
                    raise ValueError("alternative block differs from its persisted references")
                for reference, attempt in zip(progress.observations, block.attempts, strict=True):
                    observation = attempt.observation
                    if (
                        not reference.matches_attempt(attempt)
                        or not run.started_at <= observation.recorded_at <= self.recorded_at
                        or observation.observation_id in observations
                        or observation.attempt_evidence.attempt_id in attempts
                    ):
                        raise ValueError("alternative observations have conflicting identities")
                    policy = observation.attempt_evidence.effective_policy_digest
                    if (
                        policy is not None
                        and policy != self.execution_metadata.safety_policy_digest
                    ):
                        raise ValueError("alternative observation effective policy differs")
                    observations.add(observation.observation_id)
                    attempts.add(observation.attempt_evidence.attempt_id)
            if run.pending is not None:
                pending_block = block_map[run.pending.block_id]
                if (
                    run.pending.attempt_id in attempts
                    or not run.started_at <= run.pending.reserved_at <= self.recorded_at
                    or run.pending.schedule_position != pending_block.next_schedule_position
                    or any(
                        item.observation.recorded_at > run.pending.reserved_at
                        for item in pending_block.attempts
                    )
                ):
                    raise ValueError("alternative pending dispatch conflicts with its evidence")
                attempts.add(run.pending.attempt_id)
        for plan, child in zip(state.confirmation_plans, state.members, strict=False):
            if (
                plan.role != "confirmation"
                or plan.procedure != child.procedure
                or plan.candidate_digest != child.candidate.digest
                or plan.original_candidate_digest != profile.original.digest
                or plan.selected_at != state.selected_at
                or state.confirmation_opened_at is None
                or plan.frozen_at != state.confirmation_opened_at
            ):
                raise ValueError("alternative final plan differs from its selected member")
            run = runs.get(child.run_id)
            if run is not None and run.selection is not None and run.selection.plan != plan:
                raise ValueError("alternative child selection differs from the parent plan")
        calibrations = tuple(
            block
            for child in state.members
            for block in self.blocks
            if block.plan.procedure == child.procedure and block.plan.role == "calibration"
        )
        if (
            state.calibration_review_digest is not None
            and len(calibrations) == len(state.members)
            and state.calibration_review_digest
            != content_digest([block.model_dump(mode="json") for block in calibrations])
        ):
            raise ValueError("alternative calibration review differs from its recorded evidence")
        validate_discovery(self)
        _validate_member_order(self)
        return self

    def _validate_child_intent(self, child: FamilyChild) -> None:
        profile = self.state.profile
        configuration, original = profile.configuration, profile.original
        procedure, candidate = child.procedure, child.candidate
        removed = frozenset(candidate.removed_context_ids)
        if (
            procedure.family_digest != self.state.family_digest
            or procedure.slot != child.slot
            or procedure.background != configuration.background
            or procedure.freshness_seconds != configuration.freshness_seconds
            or procedure.confirmation.original.required_valid != configuration.original_samples
            or procedure.confirmation.candidate.required_valid != configuration.candidate_samples
            or candidate.case_digest != original.case_digest
            or candidate.execution_plan_digest != original.execution_plan_digest
            or candidate.source_artifact_digests != original.source_artifact_digests
            or candidate.materialization != original.materialization
            or set(candidate.retained_context_ids) | set(candidate.removed_context_ids)
            != set(original.retained_context_ids)
            or candidate.mutation != configuration.background
            or candidate.retained_context_ids
            != tuple(node_id for node_id in original.retained_context_ids if node_id not in removed)
            or candidate.removed_context_ids
            != tuple(node_id for node_id in original.retained_context_ids if node_id in removed)
        ):
            raise ValueError("alternative child differs from its frozen profile")
        if child.slot == "discovery" and candidate.removed_context_ids:
            raise ValueError("alternative discovery intent must retain the original partition")

    def _validate_run(self, run: SampledRunState, child: FamilyChild) -> None:
        profile = self.state.profile
        expected = ObservationIdentity(
            case_digest=profile.original.case_digest,
            experiment_digest=profile.experiment.digest,
            runner_fingerprint=profile.execution_plan.runner_fingerprint,
            execution_plan_digest=profile.execution_plan.digest,
            target_digest=profile.experiment.target.digest,
            algorithm_digest=child.procedure.digest,
        )
        if (
            run.family_collection != child.procedure
            or run.original_identity != expected
            or run.original_candidate_digest != profile.original.digest
            or run.source_case != str(profile.case_path)
            or run.observation_store != str(self.state.observation_store)
            or run.provider_calls_per_attempt
            != profile.execution_plan.capability.provider_calls_per_attempt
            or not self.state.started_at <= run.started_at <= self.recorded_at
        ):
            raise ValueError("alternative child run differs from its parent authority")
        if run.selection is not None and (
            run.selection.plan not in self.state.confirmation_plans
            or run.selection.selected_at != self.state.selected_at
            or run.selection.checkpoint_digest != self.state.selection_digest
        ):
            raise ValueError("alternative child selection lacks frozen parent authority")
        previous_time = run.started_at
        resolved = {block.plan.block_id: block for block in self.blocks}
        for progress in run.blocks:
            plan = progress.plan
            if (
                plan.procedure != child.procedure
                or plan.original_identity != expected
                or plan.candidate_identity != expected
                or plan.original_candidate_digest != profile.original.digest
                or plan.provider_calls_per_attempt != run.provider_calls_per_attempt
                or not run.started_at <= plan.frozen_at <= self.recorded_at
                or plan.frozen_at < previous_time
                or (
                    child.slot != "discovery"
                    and self.state.selected_at is not None
                    and plan.frozen_at < self.state.selected_at
                )
                or (child.slot != "discovery" and plan.candidate_digest != child.candidate.digest)
                or (
                    child.slot == "discovery"
                    and plan.role == "calibration"
                    and plan.candidate_digest != child.candidate.digest
                )
            ):
                raise ValueError("alternative sampling block differs from its child intent")
            if plan.role == "confirmation" and plan not in self.state.confirmation_plans:
                raise ValueError("alternative confirmation lacks a frozen parent plan")
            block = resolved[plan.block_id]
            previous_time = (
                block.attempts[-1].observation.recorded_at if block.attempts else plan.frozen_at
            )

    def validate_for_case(self, evidence: CaseEvidence) -> None:
        """Re-derive partitions and frozen edits without loading a runner or database."""

        from ithrl.adapters.registry import decision_input_node_id
        from ithrl.extraction import validate_extracted_case

        profile = self.state.profile
        if evidence.digest != profile.execution_plan.case_digest:
            raise ValueError("alternative evidence belongs to different case evidence")
        session = validate_extracted_case(evidence)
        trigger = (
            decision_input_node_id(
                session, evidence.decision.selector, evidence.context, records=session.records
            )
            if session is not None and evidence.decision is not None
            else None
        )
        for candidate in (
            profile.original,
            self.state.discovery.candidate,
            *(child.candidate for child in self.state.members),
        ):
            expected = prepare_candidate(
                evidence,
                profile.execution_plan,
                candidate.removed_context_ids,
                mutation=candidate.mutation,
            )
            if candidate != expected or trigger in candidate.removed_context_ids:
                raise ValueError("alternative context differs from its immutable source")
            if evidence.has_request:
                evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
            else:
                for edit in candidate.mutation.edits:
                    if not isinstance(edit, TextSectionRemoval):
                        raise ValueError("alternative background requires paragraph removals")
                    evidence.validate_text_sections(edit)
        validate_discovery(self, case_evidence=evidence)

    def member_preservation(self, member: int) -> AlternativePreservation:
        """Release a bound only after the complete eligible selected family is available."""

        if type(member) is not int or not 1 <= member <= len(self.state.members):
            raise ValueError("member must identify a selected slot")
        unresolved = AlternativePreservation(None, None, None, None, None)
        state = self.state
        if state.phase != "complete" or len(state.confirmation_plans) != len(state.members):
            return unresolved
        run_map = {run.run_id: run for run in self.runs}
        block_map = {block.plan.block_id: block for block in self.blocks}
        confirmations: list[SamplingBlockEvidence] = []
        for child, plan in zip(state.members, state.confirmation_plans, strict=True):
            run = run_map.get(child.run_id)
            block = block_map.get(plan.block_id)
            if run is None or run.pending is not None or run.selection is None or block is None:
                return unresolved
            calibration = next(
                (block_map[p.plan.block_id] for p in run.blocks if p.plan.role == "calibration"),
                None,
            )
            progress = next((item for item in run.blocks if item.plan == plan), None)
            if (
                block.plan != plan
                or run.selection.plan != plan
                or not block.complete
                or progress is None
                or not progress.archived
                or not _block_eligible(self, block)
                or calibration is None
                or not calibration.complete
                or not _block_eligible(self, calibration)
                or calibration.original_counts.matches < 2
                or calibration.candidate_counts.matches < 2
                or state.selected_at is None
                or calibration.plan.frozen_at < state.selected_at
            ):
                return unresolved
            confirmations.append(block)
        block = confirmations[member - 1]
        configuration = state.profile.configuration
        return confirm_preservation(
            BinomialSample(
                matches=block.candidate_counts.matches, valid=block.candidate_counts.valid
            ),
            BinomialSample(
                matches=block.original_counts.matches, valid=block.original_counts.valid
            ),
            required_candidate=configuration.candidate_samples,
            required_original=configuration.original_samples,
            alpha=configuration.alpha,
            margin=configuration.margin,
            k_max=configuration.k_max,
        )


def _trial_candidate(state: AlternativesState, trial: DiscoveryTrial) -> Candidate | None:
    original = state.profile.original
    source_order = original.retained_context_ids
    removed = frozenset(trial.effective_removals)
    if not removed <= set(source_order) or trial.effective_removals != tuple(
        node for node in source_order if node in removed
    ):
        raise ValueError("alternative trial has a noncanonical source partition")
    if trial.candidate_digest is None:
        if trial.materialization_digest is not None:
            raise ValueError("alternative trial materialization lacks its candidate identity")
        return None
    candidate = Candidate(
        case_digest=original.case_digest,
        execution_plan_digest=original.execution_plan_digest,
        source_artifact_digests=original.source_artifact_digests,
        retained_context_ids=tuple(node for node in source_order if node not in removed),
        removed_context_ids=trial.effective_removals,
        materialization=original.materialization,
        mutation=state.profile.configuration.background,
    )
    if candidate.digest != trial.candidate_digest or trial.materialization_digest is None:
        raise ValueError("alternative trial differs from its source-bound candidate identity")
    return candidate


def _within_family_deadline(evidence: AlternativesEvidence, block: SamplingBlockEvidence) -> bool:
    seconds = evidence.state.profile.configuration.limits.max_wall_time_seconds
    return all(
        (attempt.observation.recorded_at - evidence.state.started_at).total_seconds() <= seconds
        for attempt in block.attempts
    )


def _matching_model(evidence: AlternativesEvidence, block: SamplingBlockEvidence) -> bool:
    requested = evidence.state.profile.execution_plan.model_requested
    return requested is None or all(
        item.observation.attempt_evidence.model_requested in {None, requested}
        and item.observation.attempt_evidence.model_returned in {None, requested}
        for item in block.attempts
    )


def _block_eligible(evidence: AlternativesEvidence, block: SamplingBlockEvidence) -> bool:
    return (
        block.eligible
        and _within_family_deadline(evidence, block)
        and _matching_model(evidence, block)
    )


def _validate_member_order(evidence: AlternativesEvidence) -> None:
    runs = {run.run_id: run for run in evidence.runs}
    blocks = {block.plan.block_id: block for block in evidence.blocks}
    calibrations: list[tuple[SamplingBlockProgress, SamplingBlockEvidence]] = []
    confirmation_activity = False
    for role in ("calibration", "confirmation"):
        previous: tuple[SamplingBlockProgress, SamplingBlockEvidence] | None = None
        for index, child in enumerate(evidence.state.members):
            run = runs.get(child.run_id)
            progress = (
                None
                if run is None
                else next((progress for progress in run.blocks if progress.plan.role == role), None)
            )
            block = None if progress is None else blocks[progress.plan.block_id]
            activity = (
                ()
                if block is None
                else tuple(item.observation.recorded_at for item in block.attempts)
            )
            if (
                run is not None
                and run.pending is not None
                and progress is not None
                and (run.pending.block_id == progress.plan.block_id)
            ):
                activity = (*activity, run.pending.reserved_at)
            if (
                index
                and activity
                and (
                    previous is None
                    or not previous[0].archived
                    or not previous[1].complete
                    or not _block_eligible(evidence, previous[1])
                    or previous[1].attempts[-1].observation.recorded_at > min(activity)
                )
            ):
                raise ValueError("alternative members violate frozen sequential collection order")
            if role == "calibration" and progress is not None and block is not None:
                calibrations.append((progress, block))
            elif role == "confirmation":
                confirmation_activity |= bool(activity)
            previous = None if progress is None or block is None else (progress, block)
    # A mismatched calibration is retained as audit evidence, never as permission to
    # advance to review or collect a confirmation from any selected member.
    requires_calibration = confirmation_activity or evidence.state.phase not in {
        "calibration",
        "stopped",
    }
    if requires_calibration and any(
        block.plan.role == "calibration"
        and block.plan.procedure != evidence.state.discovery.procedure
        and not _matching_model(evidence, block)
        for block in evidence.blocks
    ):
        raise ValueError("alternative progression requires matching calibration models")
    if requires_calibration and (
        len(calibrations) != len(evidence.state.members)
        or any(
            not progress.archived
            or not block.complete
            or not _block_eligible(evidence, block)
            or block.original_counts.matches < 2
            or block.candidate_counts.matches < 2
            for progress, block in calibrations
        )
    ):
        raise ValueError("alternative progression requires complete passing calibration")
    opened = evidence.state.confirmation_opened_at
    if opened is not None and any(
        attempt.observation.recorded_at > opened
        for _, block in calibrations
        for attempt in block.attempts
    ):
        raise ValueError("alternative members violate frozen sequential collection order")


def validate_discovery(
    evidence: AlternativesEvidence, *, case_evidence: CaseEvidence | None = None
) -> None:
    """Replay discovery and selection from controls and exact immutable screen evidence.

    Source-free snapshots bind recorded partitions and reconstruction identities. Supplying
    the case additionally rederives dependency closure and exact-request materialization;
    no concrete runner, observation database or execution authority is constructed.
    """

    state, configuration = evidence.state, evidence.state.profile.configuration
    run = next((run for run in evidence.runs if run.run_id == state.discovery.run_id), None)
    resolved = {block.plan.block_id: block for block in evidence.blocks}
    blocks = () if run is None else tuple(resolved[p.plan.block_id] for p in run.blocks)
    initial = blocks[0] if blocks else None
    explored = bool(
        state.trials
        or state.active_proposal is not None
        or state.selected
        or state.phase not in {"initial-calibration", "stopped"}
        or any(block.plan.role == "discovery" for block in blocks)
        or any(child.run_id != state.discovery.run_id for child in evidence.runs)
    )
    if explored and (
        run is None
        or initial is None
        or initial.plan.role != "calibration"
        or not initial.complete
        or not _block_eligible(evidence, initial)
        or initial.original_counts.valid != 3
        or initial.original_counts.matches < 2
        or initial.candidate_counts.dispatched != 0
        or not run.blocks[0].archived
    ):
        raise ValueError("alternative discovery requires passing initial original controls")
    if initial is not None and initial.plan.role != "calibration":
        raise ValueError("alternative discovery must begin with original calibration")
    if state.selected and state.phase in {"initial-calibration", "discovery"}:
        raise ValueError("alternative selection cannot reopen exploratory phases")
    if case_evidence is not None and case_evidence.digest != state.profile.original.case_digest:
        raise ValueError("alternative discovery belongs to different source evidence")
    if case_evidence is not None:
        catalog = tuple(
            node.id for node in case_evidence.context.nodes if node.mutable and not node.protected
        )
        background = prepare_candidate(
            case_evidence, state.profile.execution_plan, mutation=configuration.background
        )
        if catalog != state.profile.catalog or background != state.discovery.candidate:
            raise ValueError("alternative discovery differs from its source catalog or background")
        if (
            case_evidence.has_request
            and content_digest(
                case_evidence.materialize(
                    background.removed_context_ids, mutation=background.mutation
                )
            )
            != state.discovery.materialization_digest
        ):
            raise ValueError("alternative background differs from exact reconstructed inputs")
    seen = {state.discovery.materialization_digest}
    used: set[str] = set()
    accepted: list[CandidateSelection] = []
    progress_by_id: dict[str, SamplingBlockProgress] = (
        {} if run is None else {p.plan.block_id: p for p in run.blocks}
    )
    # The search owner checks every durable trial against its next generated proposal.
    # Replay once rather than rebuilding all preceding prefixes for every trial.
    try:
        proposal = next_proposal(
            state.profile.catalog,
            state.trials,
            max_examined=configuration.max_proposals,
            max_screens_per_branch=configuration.screens_per_branch,
        )
    except ValueError:
        raise ValueError(
            "alternative trial differs from deterministic discovery traversal"
        ) from None
    for index, trial in enumerate(state.trials):
        candidate = _trial_candidate(state, trial)
        if case_evidence is not None and (candidate is not None or trial.effective_removals):
            derived = prepare_candidate(
                case_evidence,
                state.profile.execution_plan,
                (*trial.proposal.base_removals, *trial.proposal.requested_removals),
                mutation=configuration.background,
            )
            if derived.removed_context_ids != trial.effective_removals or (
                candidate is not None and derived != candidate
            ):
                raise ValueError("alternative trial differs from source dependency closure")
            if (
                candidate is not None
                and case_evidence.has_request
                and content_digest(
                    case_evidence.materialize(
                        candidate.removed_context_ids, mutation=candidate.mutation
                    )
                )
                != trial.materialization_digest
            ):
                raise ValueError("alternative trial differs from exact reconstructed inputs")
        if trial.sampled:
            block = resolved.get(trial.block_id or "")
            if (
                candidate is None
                or trial.status not in {"accepted", "rejected"}
                or trial.block_id != f"discovery-{index:02d}"
                or block is None
                or block.plan.block_id not in progress_by_id
                or block.plan.procedure != state.discovery.procedure
                or block.plan.role != "discovery"
                or block.plan.candidate_digest != candidate.digest
                or not block.complete
                or not _block_eligible(evidence, block)
                or block.original_counts.valid != 3
                or block.candidate_counts.valid != 3
                or trial.materialization_digest in seen
                or run is None
                or not progress_by_id[block.plan.block_id].archived
            ):
                raise ValueError("alternative trial lacks its complete eligible frozen screen")
            screened = screen_preservation(
                BinomialSample(block.candidate_counts.matches, block.candidate_counts.valid),
                BinomialSample(block.original_counts.matches, block.original_counts.valid),
                margin=configuration.margin,
            )
            if (trial.status == "accepted") != screened:
                raise ValueError(
                    "alternative trial acceptance differs from its screen observations"
                )
            if (
                state.selected_at is not None
                and block.attempts[-1].observation.recorded_at > state.selected_at
            ):
                raise ValueError("alternative selection precedes its exploratory evidence")
            used.add(block.plan.block_id)
        elif trial.status == "duplicate" and (
            candidate is None or trial.materialization_digest not in seen
        ):
            raise ValueError("alternative duplicate lacks a previously reconstructed identity")
        if trial.status == "accepted":
            if candidate is None or trial.materialization_digest is None:
                raise ValueError("alternative accepted trial lacks its candidate identity")
            accepted.append(
                CandidateSelection(
                    removed_context_ids=candidate.removed_context_ids,
                    retained_context_ids=candidate.retained_context_ids,
                    candidate_digest=candidate.digest,
                    materialization_digest=trial.materialization_digest,
                )
            )
        if trial.materialization_digest is not None:
            seen.add(trial.materialization_digest)
    if state.active_proposal is not None and state.active_proposal != proposal:
        raise ValueError("alternative active proposal differs from deterministic traversal")
    unbound = tuple(
        block
        for block in blocks
        if block.plan.role == "discovery" and block.plan.block_id not in used
    )
    if unbound and (
        len(unbound) != 1
        or state.active_proposal is None
        or unbound[0].plan.block_id != f"discovery-{len(state.trials):02d}"
    ):
        raise ValueError("alternative discovery contains an unbound sampling block")
    if state.selected_at is not None:
        selected = select_alternatives(
            accepted, source_order=state.profile.original.retained_context_ids
        )
        if proposal is not None or state.selected != selected:
            raise ValueError("alternative frozen selection differs from deterministic discovery")
    if case_evidence is not None and unbound:
        active = state.active_proposal
        if active is None:
            raise ValueError("alternative active screen lacks its committed proposal")
        candidate = prepare_candidate(
            case_evidence,
            state.profile.execution_plan,
            (*active.base_removals, *active.requested_removals),
            mutation=configuration.background,
        )
        if unbound[0].plan.candidate_digest != candidate.digest:
            raise ValueError("alternative active screen differs from source reconstruction")


def _block_report(evidence: AlternativesEvidence, block: SamplingBlockEvidence) -> dict[str, Any]:
    return {
        "role": block.plan.role,
        "complete": block.complete,
        "eligible": _block_eligible(evidence, block),
        "original": block.original_counts.model_dump(),
        "candidate": block.candidate_counts.model_dump(),
    }


def alternatives_report(
    evidence: AlternativesEvidence, member: int | None = None
) -> dict[str, Any]:
    """Return content-safe family progress, conservative charges and recomputed bounds."""

    if member is not None and (
        type(member) is not int or not 1 <= member <= len(evidence.state.members)
    ):
        raise ValueError("member must identify a selected slot")
    totals = {
        "actual_provider_calls": 0,
        "possible_provider_calls": 0,
        "pending_provider_calls": 0,
        "charged_provider_calls": 0,
        "known_tokens": 0,
        "unknown_token_attempts": 0,
        "unknown_provider_attempts": 0,
    }
    block_map = {block.plan.block_id: block for block in evidence.blocks}
    for run in evidence.runs:
        usage = SampledRunStateFile._usage(
            run, (), tuple(block_map[p.plan.block_id] for p in run.blocks), now=evidence.recorded_at
        )
        for key in totals:
            totals[key] += getattr(usage, key)
    members = []
    for index, child in enumerate(evidence.state.members, 1):
        if member is not None and index != member:
            continue
        result = evidence.member_preservation(index)
        run = next((run for run in evidence.runs if run.run_id == child.run_id), None)
        blocks = () if run is None else tuple(block_map[p.plan.block_id] for p in run.blocks)
        members.append(
            {
                "member": index,
                "status": "confirmed"
                if result.confirmed is True
                else "unresolved"
                if result.confirmed is False
                else "partial"
                if blocks
                else "unresolved",
                "confirmed": result.confirmed,
                "retained_context_count": len(child.candidate.retained_context_ids),
                "removed_context_count": len(child.candidate.removed_context_ids),
                "difference": result.difference,
                "lower_bound": result.lower_bound,
                "candidate_lower_bound": result.candidate_lower_bound,
                "original_upper_bound": result.original_upper_bound,
                "blocks": [_block_report(evidence, block) for block in blocks],
            }
        )
    return {
        "run_id": evidence.state.run_id,
        "phase": evidence.state.phase,
        "selected_members": len(evidence.state.members),
        "members": members,
        "discovery": [
            _block_report(evidence, block)
            for block in evidence.blocks
            if block.plan.procedure == evidence.state.discovery.procedure
        ],
        "examined_proposals": len(evidence.state.trials),
        "max_provider_calls": evidence.state.profile.configuration.limits.max_provider_calls,
        "max_wall_time_seconds": evidence.state.profile.configuration.limits.max_wall_time_seconds,
        "wall_time_seconds": (evidence.recorded_at - evidence.state.started_at).total_seconds(),
        "usage": totals,
        "refusal": evidence.state.refusal,
    }


def load_alternatives_result(
    path: Path, case_evidence: CaseEvidence | None = None
) -> AlternativesEvidence:
    """Read strict private evidence without native execution or SQLite access."""

    try:
        raw = read_private_json(path.absolute(), max_bytes=MAX_ALTERNATIVES_BYTES)
        result = AlternativesEvidence.model_validate_json(raw)
        if case_evidence is not None:
            result.validate_for_case(case_evidence)
        return result
    except (OSError, ValueError):
        raise ValueError("cannot load private alternative evidence") from None


def _validate_extension(previous: AlternativesEvidence, result: AlternativesEvidence) -> None:
    old, new = previous.state, result.state
    stages = (
        "initial-calibration",
        "discovery",
        "calibration",
        "review",
        "confirmation",
        "complete",
    )
    if (
        old.family_digest != new.family_digest
        or old.started_at != new.started_at
        or old.observation_store != new.observation_store
        or old.observation_store_identity != new.observation_store_identity
        or old.implementation_digest != new.implementation_digest
        or old.discovery != new.discovery
        or result.recorded_at < previous.recorded_at
        or new.trials[: len(old.trials)] != old.trials
        or (
            old.selected
            and (old.selected, old.selected_at, old.members)
            != (new.selected, new.selected_at, new.members)
        )
        or (old.confirmation_plans and old.confirmation_plans != new.confirmation_plans)
        or (
            old.confirmation_opened_at is not None
            and old.confirmation_opened_at != new.confirmation_opened_at
        )
        or (
            old.calibration_review_digest is not None
            and old.calibration_review_digest != new.calibration_review_digest
        )
        or (old.phase in {"complete", "stopped"} and old != new)
        or (
            old.phase in stages
            and new.phase in stages
            and stages.index(new.phase) < stages.index(old.phase)
        )
    ):
        raise ValueError("alternative snapshot cannot replace its frozen history")
    new_runs = {run.run_id: run for run in result.runs}
    new_blocks = {block.plan.block_id: block for block in result.blocks}
    for run in previous.runs:
        updated = new_runs.get(run.run_id)
        if updated is None or len(updated.blocks) < len(run.blocks):
            raise ValueError("alternative snapshot loses child progress")
        if run.model_dump(exclude={"blocks", "pending", "selection"}) != updated.model_dump(
            exclude={"blocks", "pending", "selection"}
        ) or (run.selection is not None and run.selection != updated.selection):
            raise ValueError("alternative snapshot changes its child identity")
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
                raise ValueError("alternative snapshot loses an unresolved dispatch")
            try:
                SampledRunStateFile._reserved_reference(
                    run, attempt.observation, attempt.independence_evidence_digest
                )
            except ValueError:
                raise ValueError("alternative snapshot loses an unresolved dispatch") from None
        for earlier, later in zip(run.blocks, updated.blocks, strict=False):
            if (
                earlier.plan != later.plan
                or (earlier.archived and not later.archived)
                or later.observations[: len(earlier.observations)] != earlier.observations
            ):
                raise ValueError("alternative snapshot changes persisted observations")
    for block in previous.blocks:
        updated = new_blocks[block.plan.block_id]
        if updated.plan != block.plan or updated.attempts[: len(block.attempts)] != block.attempts:
            raise ValueError("alternative snapshot changes resolved observations")


def _publish_noreplace(staging: Path, destination: Path) -> None:
    """Publish a single-link staged file with an atomic refusal of existing leaves."""

    try:
        rename_noreplace(staging, destination)
    except NotImplementedError:
        raise ValueError("alternative atomic publication is unsupported") from None
    except FileExistsError:
        raise ValueError("alternative publication destination already exists") from None


def write_alternatives_result(path: Path, evidence: AlternativesEvidence) -> Path:
    """Atomically publish or extend a private snapshot belonging to the same family."""

    result = AlternativesEvidence.model_validate_json(evidence.model_dump_json())
    content = result.model_dump_json(indent=2) + "\n"
    if len(content.encode("utf-8")) > MAX_ALTERNATIVES_BYTES:
        raise ValueError("alternative evidence exceeds its size limit")
    path = path.absolute()
    prepare_private_directory(path.parent)
    validate_directory_chain(path.parent)
    reject_symlink_components(path)
    with private_file_lock(path.with_name(f".{path.name}.lock")):
        replacing = os.path.lexists(path)
        if replacing:
            previous = load_alternatives_result(path)
            _validate_extension(previous, result)
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if replacing:
                temporary.replace(path)
            else:
                _publish_noreplace(temporary, path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)
    return path
