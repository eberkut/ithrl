"""Private source-bound inputs for a declared four-cell interaction."""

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
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.observations import SamplingBlockPlan
from ithrl.runner import Candidate
from ithrl.text_sections import TextSectionRemoval

MAX_INTERACTION_BYTES = 64 * 1024 * 1024
type CellName = Literal["11", "10", "01", "00"]
CELL_NAMES: tuple[CellName, ...] = ("11", "10", "01", "00")


class InteractionError(ValueError):
    """A bounded refusal without source content or runtime exception text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class InteractionConfiguration(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["interaction"] = "interaction"
    component_a_context_ids: Annotated[
        tuple[NodeId, ...], Field(min_length=1, max_length=MAX_CONTEXT_NODES, repr=False)
    ]
    component_b_context_ids: Annotated[
        tuple[NodeId, ...], Field(min_length=1, max_length=MAX_CONTEXT_NODES, repr=False)
    ]
    common_removed_context_ids: Annotated[
        tuple[NodeId, ...], Field(max_length=MAX_CONTEXT_NODES, repr=False)
    ] = ()
    background: TextMutation = Field(default_factory=TextMutation, repr=False)
    direction: Literal["positive", "negative"]
    threshold: Annotated[float, Field(ge=0, lt=2, allow_inf_nan=False)]
    alpha: Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]
    samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    seed: Annotated[int, Field(ge=0, le=2**64 - 1)]
    freshness_seconds: Annotated[int, Field(ge=1, le=MAX_SAMPLING_FRESHNESS_SECONDS)]
    limits: FamilyLimits

    @model_validator(mode="after")
    def declared_components(self) -> InteractionConfiguration:
        groups = (
            self.component_a_context_ids,
            self.component_b_context_ids,
            self.common_removed_context_ids,
        )
        if any(len(set(group)) != len(group) for group in groups):
            raise ValueError("interaction declarations require unique context IDs")
        a, b, common = (set(group) for group in groups)
        if a & b or (a | b) & common:
            raise ValueError("interaction components and common omissions must be disjoint")
        if len(self.background.edits) > 1 or any(
            not isinstance(edit, TextSectionRemoval) for edit in self.background.edits
        ):
            raise ValueError("interaction background permits only one frozen paragraph removal")
        return self

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    @property
    def maximum_attempts(self) -> int:
        return 12 + 4 * self.samples


class InteractionCell(Contract):
    """One derived context; coordinates indicate retained components."""

    name: CellName
    candidate: Candidate = Field(repr=False)


class InteractionProfile(Contract):
    """Recorded execution facts and derived cells, without execution authority."""

    schema_version: Literal[1] = 1
    kind: Literal["interaction-profile"] = "interaction-profile"
    case_path: Path = Field(repr=False)
    original_workspace: Path | None = Field(default=None, repr=False)
    configuration: InteractionConfiguration = Field(repr=False)
    experiment: SampledExperimentDefinition = Field(repr=False)
    execution_plan: ResolvedExecutionPlan = Field(repr=False)
    original: Candidate = Field(repr=False)
    cells: Annotated[tuple[InteractionCell, ...], Field(min_length=4, max_length=4, repr=False)]

    @field_validator("case_path", "original_workspace")
    @classmethod
    def absolute_path(cls, path: Path | None) -> Path | None:
        if path is not None and (
            not path.is_absolute() or ".." in path.parts or "\x00" in str(path)
        ):
            raise ValueError("interaction paths must be absolute without traversal")
        return path

    @model_validator(mode="after")
    def bound_inputs(self) -> InteractionProfile:
        plan, experiment, config = self.execution_plan, self.experiment, self.configuration
        runner = experiment.runner
        if (
            plan.experiment_digest != experiment.digest
            or plan.target_digest != experiment.target.digest
            or self.original.case_digest != plan.case_digest
            or self.original.execution_plan_digest != plan.digest
            or self.original.removed_context_ids
            or not self.original.mutation.is_empty
            or plan.resource_limits.max_wall_time_seconds != config.limits.attempt_timeout_seconds
            or tuple(cell.name for cell in self.cells) != CELL_NAMES
            or len({cell.candidate.digest for cell in self.cells}) != 4
        ):
            raise ValueError("interaction profile differs from its frozen identities")
        source_ids = set(self.original.retained_context_ids)
        common = set(self.cells[0].candidate.removed_context_ids)
        a, b = set(config.component_a_context_ids), set(config.component_b_context_ids)
        expected_removals = (common, common | b, common | a, common | a | b)
        if (
            not set(config.common_removed_context_ids) <= common
            or common & (a | b)
            or not (a | b) <= source_ids
        ):
            raise ValueError("interaction components differ from their common background")
        for cell, removed in zip(self.cells, expected_removals, strict=True):
            candidate = cell.candidate
            if (
                candidate.case_digest != self.original.case_digest
                or candidate.execution_plan_digest != plan.digest
                or candidate.mutation != config.background
                or set(candidate.removed_context_ids) != removed
                or candidate.removed_context_ids
                != tuple(node for node in self.original.retained_context_ids if node in removed)
                or candidate.retained_context_ids
                != tuple(node for node in self.original.retained_context_ids if node not in removed)
                or candidate.source_artifact_digests != self.original.source_artifact_digests
                or candidate.materialization != self.original.materialization
                or set(candidate.retained_context_ids) | set(candidate.removed_context_ids)
                != source_ids
            ):
                raise ValueError("interaction cells must preserve their source and background")
        if isinstance(runner, NativeRunnerConfig) and (
            self.original_workspace is None
            or (runner.model is not None and runner.model != plan.model_requested)
            or (runner.provider is not None and runner.provider != plan.capability.provider)
            or runner.reasoning_effort != plan.reasoning_effort
        ):
            raise ValueError("interaction native settings differ from their recorded profile")
        return self

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))


type InteractionSlot = Literal["cells-1", "cells-2"]
type InteractionRefusal = Literal[
    "unresolved-dispatch",
    "freshness-expired",
    "wall-time-budget",
    "provider-call-budget",
    "user-interrupt",
    "ineligible-block",
    "attempt-limit",
    "interaction-collection-incomplete",
]


def collection_refusal(reason: str) -> InteractionRefusal:
    """Keep collector diagnostics in a closed, content-safe public vocabulary."""
    codes: dict[str, InteractionRefusal] = {
        "unresolved-dispatch": "unresolved-dispatch",
        "interaction-unresolved-dispatch": "unresolved-dispatch",
        "freshness-expired": "freshness-expired",
        "freshness-budget": "freshness-expired",
        "interaction-confirmation-freshness": "freshness-expired",
        "wall-time-exhausted": "wall-time-budget",
        "wall-time-budget": "wall-time-budget",
        "interaction-wall-time-budget": "wall-time-budget",
        "provider-call-budget": "provider-call-budget",
        "interaction-provider-call-budget": "provider-call-budget",
        "user-interrupt": "user-interrupt",
        "ineligible-prior-block": "ineligible-block",
        "unsafe-prior-attempt": "ineligible-block",
        "unsafe-attempt": "ineligible-block",
        "ineligible-exclusion": "ineligible-block",
        "provider-call-bound-exceeded": "ineligible-block",
        "stale-observation": "freshness-expired",
        "attempt-limit": "attempt-limit",
    }
    return codes.get(reason, "interaction-collection-incomplete")


def interaction_collection_plan(
    profile: InteractionProfile, family_digest: str, slot: InteractionSlot
) -> SampledFamilyCollectionPlan:
    """Bind sampler arms to one fixed cell pair; arm names carry no inferential sign."""
    config = profile.configuration
    index = 0 if slot == "cells-1" else 2
    reference = profile.cells[index].candidate
    calibration = FamilySamplingArmTarget(required_valid=3, max_attempts=3)
    final = SamplingArmTarget(required_valid=config.samples, max_attempts=config.samples)
    return SampledFamilyCollectionPlan(
        family_digest=family_digest,
        slot=slot,
        mode="member",
        cell_pair=(profile.cells[index].name, profile.cells[index + 1].name),
        reference=ContextSelection(
            removed_context_ids=reference.removed_context_ids, mutation=reference.mutation
        ),
        calibration=FamilySamplingPairTargets(original=calibration, candidate=calibration),
        search=SamplingPairTargets(
            original=SamplingArmTarget(required_valid=3, max_attempts=3),
            candidate=SamplingArmTarget(required_valid=3, max_attempts=3),
        ),
        confirmation=SamplingPairTargets(original=final, candidate=final),
        background=config.background,
        freshness_seconds=config.freshness_seconds,
    )


class InteractionChild(Contract):
    """Durable intent binding two distinct delivered cells to a collection-only child."""

    slot: InteractionSlot
    run_id: Annotated[str, Field(pattern=r"^int-[0-9a-f]{32}-cells-[12]$")]
    reference: Candidate = Field(repr=False)
    candidate: Candidate = Field(repr=False)
    reference_materialization_digest: Digest
    materialization_digest: Digest
    procedure: SampledFamilyCollectionPlan = Field(repr=False)

    @model_validator(mode="after")
    def bound_slot(self) -> InteractionChild:
        if (
            self.procedure.slot != self.slot
            or not self.run_id.endswith("-" + self.slot)
            or self.reference.digest == self.candidate.digest
            or self.reference_materialization_digest == self.materialization_digest
        ):
            raise ValueError("interaction child must bind its distinct declared cell pair")
        return self


class InteractionState(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["interaction-state"] = "interaction-state"
    run_id: Annotated[str, Field(pattern=r"^interaction-[0-9a-f]{32}$")]
    profile: InteractionProfile = Field(repr=False)
    observation_store: Path = Field(repr=False)
    observation_store_identity: tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]] = (
        Field(repr=False)
    )
    started_at: datetime
    implementation_digest: Digest
    phase: Literal["calibration", "review", "confirmation", "complete", "stopped"] = "calibration"
    members: Annotated[tuple[InteractionChild, ...], Field(min_length=2, max_length=2, repr=False)]
    confirmation_plans: Annotated[
        tuple[SamplingBlockPlan, ...], Field(max_length=2, repr=False)
    ] = ()
    confirmation_opened_at: datetime | None = None
    calibration_review_digest: Digest | None = None
    refusal: InteractionRefusal | None = None

    @field_validator("started_at", "confirmation_opened_at")
    @classmethod
    def aware_time(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("interaction timestamps require an offset")
            try:
                return value.astimezone(UTC)
            except OverflowError:
                raise ValueError("interaction timestamp cannot be represented in UTC") from None
        return value

    @model_validator(mode="after")
    def validate_lifecycle(self) -> InteractionState:
        if not self.observation_store.is_absolute() or ".." in self.observation_store.parts:
            raise ValueError("interaction observation store must be absolute")
        suffix = self.run_id.removeprefix("interaction-")
        family_digest: str | None = None
        for index, child in enumerate(self.members):
            slot: InteractionSlot = "cells-1" if index == 0 else "cells-2"
            if (
                child.slot != slot
                or child.run_id != f"int-{suffix}-{slot}"
                or child.reference != self.profile.cells[2 * index].candidate
                or child.candidate != self.profile.cells[2 * index + 1].candidate
            ):
                raise ValueError("interaction child differs from the frozen four-cell mapping")
            if family_digest is None:
                family_digest = self.family_digest
            if child.procedure != interaction_collection_plan(self.profile, family_digest, slot):
                raise ValueError("interaction child differs from the frozen four-cell mapping")
        if (
            len(
                {
                    digest
                    for child in self.members
                    for digest in (
                        child.reference_materialization_digest,
                        child.materialization_digest,
                    )
                }
            )
            != 4
        ):
            raise ValueError("interaction cells require four distinct delivered contexts")
        final = bool(self.confirmation_plans)
        if (
            final != (self.confirmation_opened_at is not None)
            or final != (self.calibration_review_digest is not None)
            or (final and len(self.confirmation_plans) != 2)
            or (self.phase in {"confirmation", "complete"} and not final)
            or (self.phase in {"calibration", "review"} and final)
        ):
            raise ValueError("interaction confirmation requires one complete reviewed manifest")
        if (
            self.confirmation_opened_at is not None
            and self.confirmation_opened_at <= self.started_at
        ):
            raise ValueError("interaction confirmation must follow frozen selection")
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


def validate_interaction_action(
    state: InteractionState, action: Literal["calibrate", "confirm", "resume"]
) -> None:
    if action == "confirm" and state.phase not in {"review", "confirmation", "complete"}:
        raise InteractionError("interaction-calibration-review-required")
    if action == "calibrate" and state.phase not in {"calibration", "review", "stopped"}:
        raise InteractionError("interaction-calibration-closed")


def interaction_implementation_digest() -> str:
    """Refuse active continuation under changed collection or reconstruction code."""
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
                "runner/model_identity.py",
                "runner/codex/runner.py",
                "runner/copilot/runner.py",
            )
        ),
    )
    return content_digest(
        {
            str(path.relative_to(shared)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths)
        }
    )
