"""Frozen inputs and parent authority for complete-neighborhood ablation."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from ithrl.context import MAX_CONTEXT_NODES, content_digest
from ithrl.execution import ResolvedExecutionPlan
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    MAX_SAMPLING_FRESHNESS_SECONDS,
    FamilySamplingArmTarget,
    FamilySamplingPairTargets,
    NativeRunnerConfig,
    SampledExperimentDefinition,
    SampledFamilyCollectionPlan,
    SamplingArmTarget,
    SamplingPairTargets,
)
from ithrl.families.contracts import Contract, Digest, FamilyLimits, NodeId
from ithrl.observations import SamplingBlockEvidence, SamplingBlockPlan
from ithrl.runner import Candidate
from ithrl.text_sections import TextSectionRemoval

MAX_ABLATION_BYTES = 64 * 1024 * 1024
MAX_PREPARATION_WORK = 1_000_000
MAX_PREPARATION_BYTES = 4 * MAX_ABLATION_BYTES
MAX_NEIGHBORS = 8
type AblationSlot = Literal[
    "preservation",
    "neighbor-1",
    "neighbor-2",
    "neighbor-3",
    "neighbor-4",
    "neighbor-5",
    "neighbor-6",
    "neighbor-7",
    "neighbor-8",
]
type SelectionStatus = Literal[
    "unconfirmed",
    "not-run",
    "confirmed-preserving",
    "failed",
    "loses",
    "inconclusive",
    "incomplete",
    "refused",
]
type RootExclusion = Literal[
    "protected-or-immutable",
    "closure-reaches-protected-or-immutable",
    "closure-reaches-fixed-input",
    "closure-reaches-frozen-edit",
]
type AblationRefusal = Literal[
    "unresolved-dispatch",
    "freshness-expired",
    "wall-time-budget",
    "provider-call-budget",
    "user-interrupt",
    "ineligible-block",
    "attempt-limit",
    "calibration-failed",
    "ablation-collection-incomplete",
]


class AblationError(ValueError):
    """A bounded refusal without captured content or runtime exception text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class AblationConfiguration(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["ablation"] = "ablation"
    margin: Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)]
    alpha: Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]
    original_samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    candidate_samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    neighbor_samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    seed: Annotated[int, Field(ge=0, le=2**64 - 1)]
    freshness_seconds: Annotated[int, Field(ge=1, le=MAX_SAMPLING_FRESHNESS_SECONDS)]
    limits: FamilyLimits

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    def confirmation_targets(self, neighbors: int) -> tuple[tuple[int, int], ...]:
        if type(neighbors) is not int or not 1 <= neighbors <= MAX_NEIGHBORS:
            raise ValueError("ablation requires one to eight neighbors")
        return ((self.original_samples, self.candidate_samples),) + (
            (self.original_samples, self.neighbor_samples),
        ) * neighbors


class AblationRoot(Contract):
    """Every retained root maps to an effective neighbor or an explicit exclusion."""

    context_id: NodeId = Field(repr=False)
    removed_context_ids: Annotated[
        tuple[NodeId, ...], Field(max_length=MAX_CONTEXT_NODES, repr=False)
    ] = ()
    incremental_removed_context_ids: Annotated[
        tuple[NodeId, ...], Field(max_length=MAX_CONTEXT_NODES, repr=False)
    ] = ()
    neighbor_slot: AblationSlot | None = None
    exclusion: RootExclusion | None = None

    @model_validator(mode="after")
    def disposition(self) -> AblationRoot:
        if (self.neighbor_slot is None) == (self.exclusion is None):
            raise ValueError("ablation root requires one neighbor or one exclusion")
        if self.neighbor_slot == "preservation":
            raise ValueError("ablation root cannot map to preservation")
        if self.neighbor_slot is not None and (
            self.context_id not in self.incremental_removed_context_ids
            or not set(self.incremental_removed_context_ids) <= set(self.removed_context_ids)
        ):
            raise ValueError("ablation root must belong to its incremental removal")
        if any(
            len(set(ids)) != len(ids)
            for ids in (self.removed_context_ids, self.incremental_removed_context_ids)
        ):
            raise ValueError("ablation root removals require unique IDs")
        return self


class AblationNeighbor(Contract):
    slot: AblationSlot
    candidate: Candidate = Field(repr=False)
    materialization_digest: Digest

    @model_validator(mode="after")
    def neighbor_slot(self) -> AblationNeighbor:
        if self.slot == "preservation":
            raise ValueError("neighbor cannot occupy preservation slot")
        return self


class AblationProfile(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["ablation-profile"] = "ablation-profile"
    case_path: Path = Field(repr=False)
    original_workspace: Path | None = Field(default=None, repr=False)
    configuration: AblationConfiguration = Field(repr=False)
    experiment: SampledExperimentDefinition = Field(repr=False)
    execution_plan: ResolvedExecutionPlan = Field(repr=False)
    original: Candidate = Field(repr=False)
    selected_candidate: Candidate = Field(repr=False)
    original_materialization_digest: Digest
    selected_materialization_digest: Digest
    roots: Annotated[tuple[AblationRoot, ...], Field(max_length=MAX_CONTEXT_NODES, repr=False)]
    neighbors: Annotated[
        tuple[AblationNeighbor, ...], Field(min_length=1, max_length=MAX_NEIGHBORS, repr=False)
    ]
    selection_status: SelectionStatus = "unconfirmed"
    selection_profile_compatible: bool | None = None
    selected_from_result: bool = False
    examined_work: Annotated[int, Field(ge=0, le=MAX_PREPARATION_WORK)]
    examined_materialization_bytes: Annotated[int, Field(ge=0, le=MAX_PREPARATION_BYTES)]

    @field_validator("case_path", "original_workspace")
    @classmethod
    def absolute_path(cls, value: Path | None) -> Path | None:
        if value is not None and (
            not value.is_absolute() or ".." in value.parts or "\x00" in str(value)
        ):
            raise ValueError("ablation paths must be absolute without traversal")
        return value

    @model_validator(mode="after")
    def bound_inputs(self) -> AblationProfile:
        plan, config, original, selected = (
            self.execution_plan,
            self.configuration,
            self.original,
            self.selected_candidate,
        )
        if (
            plan.experiment_digest != self.experiment.digest
            or plan.target_digest != self.experiment.target.digest
            or original.case_digest != plan.case_digest
            or original.execution_plan_digest != plan.digest
            or original.removed_context_ids
            or not original.mutation.is_empty
            or plan.resource_limits.max_wall_time_seconds != config.limits.attempt_timeout_seconds
        ):
            raise ValueError("ablation profile differs from its frozen identities")
        if len(selected.mutation.edits) > 1 or any(
            not isinstance(edit, TextSectionRemoval) for edit in selected.mutation.edits
        ):
            raise ValueError("ablation permits only one frozen paragraph removal")
        if not self.selected_from_result and (
            self.selection_profile_compatible is not None or self.selection_status != "unconfirmed"
        ):
            raise ValueError("explicit selection cannot assert historical result facts")
        if self.selected_from_result and self.selection_profile_compatible is None:
            raise ValueError("saved result requires explicit profile compatibility")
        source = set(original.retained_context_ids)
        selected_removed = set(selected.removed_context_ids)
        for candidate in (selected, *(neighbor.candidate for neighbor in self.neighbors)):
            removed = set(candidate.removed_context_ids)
            if (
                candidate.case_digest != original.case_digest
                or candidate.execution_plan_digest != plan.digest
                or candidate.source_artifact_digests != original.source_artifact_digests
                or candidate.materialization != original.materialization
                or candidate.mutation != selected.mutation
                or candidate.removed_context_ids
                != tuple(node for node in original.retained_context_ids if node in removed)
                or candidate.retained_context_ids
                != tuple(node for node in original.retained_context_ids if node not in removed)
                or set(candidate.retained_context_ids) | removed != source
                or not selected_removed <= removed
            ):
                raise ValueError(
                    "ablation candidates must preserve their immutable source and edit"
                )
        expected_slots = tuple(f"neighbor-{index + 1}" for index in range(len(self.neighbors)))
        if tuple(neighbor.slot for neighbor in self.neighbors) != expected_slots:
            raise ValueError("ablation neighbor slots must be canonical and complete")
        if len({neighbor.materialization_digest for neighbor in self.neighbors}) != len(
            self.neighbors
        ) or self.selected_materialization_digest in {
            neighbor.materialization_digest for neighbor in self.neighbors
        }:
            raise ValueError("ablation effective neighbors must be distinct and changed")
        if tuple(root.context_id for root in self.roots) != selected.retained_context_ids:
            raise ValueError(
                "ablation root catalog must enumerate the complete retained source order"
            )
        neighbor_map = {neighbor.slot: neighbor for neighbor in self.neighbors}
        mapped = set()
        for root in self.roots:
            if root.neighbor_slot is None:
                continue
            neighbor = neighbor_map.get(root.neighbor_slot)
            if neighbor is None:
                raise ValueError("ablation root alias must bind its delivered neighbor")
            if root.incremental_removed_context_ids != tuple(
                node for node in root.removed_context_ids if node not in selected_removed
            ):
                raise ValueError("ablation incremental removal differs from selected background")
            mapped.add(root.neighbor_slot)
        if mapped != set(neighbor_map):
            raise ValueError("ablation requires roots for every effective neighbor")
        runner = self.experiment.runner
        if isinstance(runner, NativeRunnerConfig) and (
            self.original_workspace is None
            or (runner.model is not None and runner.model != plan.model_requested)
            or (runner.provider is not None and runner.provider != plan.capability.provider)
            or runner.reasoning_effort != plan.reasoning_effort
        ):
            raise ValueError("ablation native settings differ from their recorded profile")
        return self

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    @property
    def maximum_attempts(self) -> int:
        return 6 * (len(self.neighbors) + 1) + sum(
            sum(pair) for pair in self.configuration.confirmation_targets(len(self.neighbors))
        )


def ablation_calibration_identity(*, run_id: str, slot: AblationSlot, seed: int) -> tuple[str, int]:
    """Keep calibration collection and both validation owners on one frozen payload."""
    block_id = "calibration-" + slot
    schedule_seed = int(
        content_digest({"run_id": run_id, "block_id": block_id, "seed": seed})[:16], 16
    )
    return block_id, schedule_seed


def ablation_collection_plan(
    profile: AblationProfile, family_digest: str, slot: AblationSlot
) -> SampledFamilyCollectionPlan:
    config = profile.configuration
    tested = config.candidate_samples if slot == "preservation" else config.neighbor_samples
    if slot not in ("preservation", *(neighbor.slot for neighbor in profile.neighbors)):
        raise ValueError("ablation collection requires a declared slot")
    calibration = FamilySamplingArmTarget(required_valid=3, max_attempts=3)
    exploratory = SamplingArmTarget(required_valid=3, max_attempts=3)
    return SampledFamilyCollectionPlan(
        family_digest=family_digest,
        slot=slot,
        mode="member",
        calibration=FamilySamplingPairTargets(original=calibration, candidate=calibration),
        search=SamplingPairTargets(original=exploratory, candidate=exploratory),
        confirmation=SamplingPairTargets(
            original=SamplingArmTarget(
                required_valid=config.original_samples, max_attempts=config.original_samples
            ),
            candidate=SamplingArmTarget(required_valid=tested, max_attempts=tested),
        ),
        background=profile.selected_candidate.mutation,
        freshness_seconds=config.freshness_seconds,
    )


class AblationChild(Contract):
    slot: AblationSlot
    run_id: Annotated[str, Field(pattern=r"^abl-[0-9a-f]{32}-(?:preservation|neighbor-[1-8])$")]
    reference: Candidate = Field(repr=False)
    candidate: Candidate = Field(repr=False)
    reference_materialization_digest: Digest
    materialization_digest: Digest
    procedure: SampledFamilyCollectionPlan = Field(repr=False)

    @model_validator(mode="after")
    def bound_slot(self) -> AblationChild:
        if (
            self.procedure.slot != self.slot
            or not self.run_id.endswith("-" + self.slot)
            or self.reference.removed_context_ids
            or not self.reference.mutation.is_empty
        ):
            raise ValueError("ablation child must bind its declared slot and immutable original")
        return self


def ablation_members(profile: AblationProfile, suffix: str) -> tuple[AblationChild, ...]:
    family = content_digest({"run_id": "ablation-" + suffix, "profile_digest": profile.digest})
    contexts = (
        ("preservation", profile.selected_candidate, profile.selected_materialization_digest),
        *(
            (neighbor.slot, neighbor.candidate, neighbor.materialization_digest)
            for neighbor in profile.neighbors
        ),
    )
    return tuple(
        AblationChild(
            slot=slot,
            run_id=f"abl-{suffix}-{slot}",
            reference=profile.original,
            candidate=candidate,
            reference_materialization_digest=profile.original_materialization_digest,
            materialization_digest=digest,
            procedure=ablation_collection_plan(profile, family, slot),
        )
        for slot, candidate, digest in contexts
    )


class AblationState(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["ablation-state"] = "ablation-state"
    run_id: Annotated[str, Field(pattern=r"^ablation-[0-9a-f]{32}$")]
    profile: AblationProfile = Field(repr=False)
    observation_store: Path = Field(repr=False)
    observation_store_identity: tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]] = (
        Field(repr=False)
    )
    started_at: datetime
    implementation_digest: Digest
    phase: Literal["calibration", "review", "confirmation", "complete", "stopped"] = "calibration"
    members: Annotated[tuple[AblationChild, ...], Field(min_length=2, max_length=9, repr=False)]
    confirmation_plans: Annotated[
        tuple[SamplingBlockPlan, ...], Field(max_length=9, repr=False)
    ] = ()
    initialized_children: Annotated[tuple[AblationSlot, ...], Field(max_length=9)] = ()
    confirmation_opened_at: datetime | None = None
    calibration_review_digest: Digest | None = None
    refusal: AblationRefusal | None = None

    @field_validator("started_at", "confirmation_opened_at")
    @classmethod
    def aware_time(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("ablation timestamps require an offset")
            try:
                return value.astimezone(UTC)
            except OverflowError:
                raise ValueError("ablation timestamp cannot be represented in UTC") from None
        return value

    @model_validator(mode="after")
    def lifecycle(self) -> AblationState:
        if not self.observation_store.is_absolute() or ".." in self.observation_store.parts:
            raise ValueError("ablation observation store must be absolute")
        expected = (
            (
                "preservation",
                self.profile.selected_candidate,
                self.profile.selected_materialization_digest,
            ),
            *(
                (neighbor.slot, neighbor.candidate, neighbor.materialization_digest)
                for neighbor in self.profile.neighbors
            ),
        )
        if len(self.members) != len(expected):
            raise ValueError("ablation state requires the complete frozen family")
        slots = tuple(child.slot for child in self.members)
        if self.initialized_children != slots[: len(self.initialized_children)]:
            raise ValueError("ablation initialized children require canonical monotone order")
        if (
            self.phase in {"review", "confirmation", "complete"}
            and self.initialized_children != slots
        ):
            raise ValueError("ablation phase requires every child initialization committed")
        suffix = self.run_id.removeprefix("ablation-")
        family_digest: str | None = None
        for child, (slot, candidate, digest) in zip(self.members, expected, strict=True):
            if (
                child.slot != slot
                or child.run_id != f"abl-{suffix}-{slot}"
                or child.reference != self.profile.original
                or child.candidate != candidate
                or child.reference_materialization_digest
                != self.profile.original_materialization_digest
                or child.materialization_digest != digest
            ):
                raise ValueError("ablation child differs from its frozen complete family")
            if family_digest is None:
                family_digest = self.family_digest
            if child.procedure != ablation_collection_plan(self.profile, family_digest, slot):
                raise ValueError("ablation child differs from its frozen complete family")
        final = bool(self.confirmation_plans)
        if (
            final != (self.confirmation_opened_at is not None)
            or final != (self.calibration_review_digest is not None)
            or (final and len(self.confirmation_plans) != len(self.members))
            or (self.phase in {"confirmation", "complete"} and not final)
            or (self.phase in {"calibration", "review"} and final)
        ):
            raise ValueError("ablation confirmation requires one complete reviewed manifest")
        if (
            self.confirmation_opened_at is not None
            and self.confirmation_opened_at <= self.started_at
        ):
            raise ValueError("ablation confirmation must follow frozen selection")
        return self

    @property
    def family_digest(self) -> str:
        return content_digest({"run_id": self.run_id, "profile_digest": self.profile.digest})

    @property
    def selected_at(self) -> datetime:
        return self.started_at

    @property
    def selection_digest(self) -> str:
        return content_digest(
            {
                "family_digest": self.family_digest,
                "selected_at": self.started_at.isoformat(),
                "members": [member.model_dump(mode="json") for member in self.members],
            }
        )


def calibration_matches(block: SamplingBlockEvidence, *, preservation: bool) -> bool:
    """Parent-owned match gate; neighbors may have zero behavioral matches."""
    return (
        block.complete
        and block.eligible
        and block.original_counts.valid == 3
        and block.candidate_counts.valid == 3
        and block.original_counts.matches >= 2
        and (not preservation or block.candidate_counts.matches >= 2)
    )


def collection_refusal(reason: str) -> AblationRefusal:
    if reason in ("unresolved-dispatch", "ablation-unresolved-dispatch"):
        return "unresolved-dispatch"
    if reason in (
        "freshness-expired",
        "freshness-budget",
        "ablation-confirmation-freshness",
        "stale-observation",
    ):
        return "freshness-expired"
    if reason in ("wall-time-exhausted", "wall-time-budget", "ablation-wall-time-budget"):
        return "wall-time-budget"
    if reason in ("provider-call-budget", "ablation-provider-call-budget"):
        return "provider-call-budget"
    if reason == "user-interrupt":
        return "user-interrupt"
    if reason == "attempt-limit":
        return "attempt-limit"
    if reason in (
        "ineligible-prior-block",
        "unsafe-prior-attempt",
        "unsafe-attempt",
        "ineligible-exclusion",
        "provider-call-bound-exceeded",
    ):
        return "ineligible-block"
    return "ablation-collection-incomplete"


def validate_ablation_action(
    state: AblationState, action: Literal["calibrate", "confirm", "resume"]
) -> None:
    if action == "confirm" and state.phase not in {"review", "confirmation", "complete"}:
        raise AblationError("ablation-calibration-review-required")
    if action == "calibrate" and state.phase not in {"calibration", "review", "stopped"}:
        raise AblationError("ablation-calibration-closed")


def ablation_implementation_digest() -> str:
    shared = Path(__file__).parent.parent
    paths = (
        *Path(__file__).parent.glob("*.py"),
        *(shared / "families").glob("*.py"),
        *(
            shared / name
            for name in (
                "sampling.py",
                "measurement.py",
                "behavior.py",
                "observations.py",
                "run_state.py",
                "statistics.py",
                "experiment.py",
                "context.py",
                "mutation.py",
                "text_sections.py",
                "case/filesystem.py",
                "runner/contracts.py",
                "runner/fake.py",
                "runner/model_identity.py",
                "runner/codex/runner.py",
                "runner/codex/materialize.py",
                "native_materialization.py",
                "runner/copilot/runner.py",
                "runner/copilot/materialize.py",
            )
        ),
    )
    return content_digest(
        {
            str(path.relative_to(shared)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths)
        }
    )
