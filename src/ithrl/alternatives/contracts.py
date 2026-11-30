"""Private frozen inputs and parent authority for bounded alternative workflows."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ithrl.alternatives.search import CandidateSelection, DiscoveryProposal, DiscoveryTrial
from ithrl.context import MAX_CONTEXT_NODES, content_digest
from ithrl.execution import ResolvedExecutionPlan
from ithrl.execution.contracts import MAX_WALL_TIME_SECONDS
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    MAX_SAMPLING_FRESHNESS_SECONDS,
    NativeRunnerConfig,
    SampledExperimentDefinition,
    SampledFamilyCollectionPlan,
)
from ithrl.mutation import TextMutation
from ithrl.observations import SamplingBlockPlan
from ithrl.runner import Candidate
from ithrl.text_sections import TextSectionRemoval

MAX_ALTERNATIVES_BYTES = 64 * 1024 * 1024
type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type NodeId = Annotated[str, Field(min_length=1, max_length=256)]
type Slot = Literal["discovery", "member-1", "member-2"]
type AlternativeRefusal = Literal[
    "alternatives-calibration-failed",
    "alternatives-no-selection",
    "unresolved-dispatch",
    "freshness-expired",
    "wall-time-budget",
    "provider-call-budget",
    "user-interrupt",
    "ineligible-block",
    "attempt-limit",
    "alternatives-collection-incomplete",
]


def collection_refusal(reason: str) -> AlternativeRefusal:
    """Map trusted collector dispositions to a closed public vocabulary."""

    codes: dict[str, AlternativeRefusal] = {
        "unresolved-dispatch": "unresolved-dispatch",
        "alternative-unresolved-dispatch": "unresolved-dispatch",
        "freshness-expired": "freshness-expired",
        "freshness-budget": "freshness-expired",
        "alternative-confirmation-freshness": "freshness-expired",
        "wall-time-exhausted": "wall-time-budget",
        "wall-time-budget": "wall-time-budget",
        "alternative-wall-time-budget": "wall-time-budget",
        "provider-call-budget": "provider-call-budget",
        "alternative-provider-call-budget": "provider-call-budget",
        "user-interrupt": "user-interrupt",
        "ineligible-prior-block": "ineligible-block",
        "unsafe-prior-attempt": "ineligible-block",
        "unsafe-attempt": "ineligible-block",
        "ineligible-exclusion": "ineligible-block",
        "provider-call-bound-exceeded": "ineligible-block",
        "stale-observation": "freshness-expired",
        "attempt-limit": "attempt-limit",
    }
    return codes.get(reason, "alternatives-collection-incomplete")


class AlternativesError(ValueError):
    """A bounded content-safe refusal, without private source or runtime text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    @field_validator("schema_version", mode="before", check_fields=False)
    @classmethod
    def exact_schema(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version must be integer 1")
        return value


class AlternativesLimits(Contract):
    max_provider_calls: Annotated[int, Field(ge=0)]
    max_wall_time_seconds: Annotated[int, Field(ge=1)]
    attempt_timeout_seconds: Annotated[int, Field(ge=1, le=MAX_WALL_TIME_SECONDS)]
    inter_attempt_delay_seconds: Annotated[int, Field(ge=0, le=MAX_WALL_TIME_SECONDS)] = 0


class AlternativesConfiguration(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["alternatives"] = "alternatives"
    margin: Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)]
    alpha: Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]
    original_samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    candidate_samples: Annotated[int, Field(ge=1, le=MAX_SAMPLING_ATTEMPTS)]
    seed: Annotated[int, Field(ge=0, le=2**64 - 1)]
    freshness_seconds: Annotated[int, Field(ge=1, le=MAX_SAMPLING_FRESHNESS_SECONDS)]
    limits: AlternativesLimits
    max_proposals: Annotated[int, Field(ge=1, le=32)] = 32
    screens_per_branch: Annotated[int, Field(ge=1, le=4)] = 4
    k_max: Literal[2] = 2
    background: TextMutation = Field(default_factory=TextMutation, repr=False)

    @model_validator(mode="after")
    def supported_background(self) -> AlternativesConfiguration:
        if any(not isinstance(edit, TextSectionRemoval) for edit in self.background.edits):
            raise ValueError("alternatives permit only frozen paragraph background edits")
        return self

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    @property
    def maximum_attempts(self) -> int:
        return (
            3
            + 12 * self.screens_per_branch
            + self.k_max * (6 + self.original_samples + self.candidate_samples)
        )


class AlternativesProfile(Contract):
    """Recorded execution facts and a prospective plan; observations grant no sample credit."""

    schema_version: Literal[1] = 1
    kind: Literal["alternatives-profile"] = "alternatives-profile"
    case_path: Path = Field(repr=False)
    original_workspace: Path | None = Field(default=None, repr=False)
    configuration: AlternativesConfiguration = Field(repr=False)
    experiment: SampledExperimentDefinition = Field(repr=False)
    execution_plan: ResolvedExecutionPlan = Field(repr=False)
    original: Candidate = Field(repr=False)
    catalog: Annotated[tuple[NodeId, ...], Field(max_length=MAX_CONTEXT_NODES, repr=False)]

    @field_validator("case_path", "original_workspace")
    @classmethod
    def absolute_path(cls, path: Path | None) -> Path | None:
        if path is not None and (
            not path.is_absolute() or ".." in path.parts or "\x00" in str(path)
        ):
            raise ValueError("alternative paths must be absolute without traversal")
        return path

    @model_validator(mode="after")
    def bound_inputs(self) -> AlternativesProfile:
        plan, experiment = self.execution_plan, self.experiment
        runner = experiment.runner
        if (
            plan.experiment_digest != experiment.digest
            or plan.target_digest != experiment.target.digest
            or self.original.case_digest != plan.case_digest
            or self.original.execution_plan_digest != plan.digest
            or self.original.removed_context_ids
            or not self.original.mutation.is_empty
            or len(set(self.catalog)) != len(self.catalog)
            or not set(self.catalog) <= set(self.original.retained_context_ids)
            or plan.resource_limits.max_wall_time_seconds
            != self.configuration.limits.attempt_timeout_seconds
        ):
            raise ValueError("alternative profile inputs do not match their frozen identities")
        if isinstance(runner, NativeRunnerConfig) and (
            self.original_workspace is None
            or (runner.model is not None and runner.model != plan.model_requested)
            or (runner.provider is not None and runner.provider != plan.capability.provider)
            or runner.reasoning_effort != plan.reasoning_effort
        ):
            raise ValueError("alternative native settings differ from their recorded profile")
        return self

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))


class FamilyChild(Contract):
    """A durable creation intent with an exact slot, candidate and sampling procedure."""

    slot: Slot
    run_id: Annotated[str, Field(pattern=r"^alt-[0-9a-f]{32}-(?:discovery|member-[12])$")]
    candidate: Candidate = Field(repr=False)
    materialization_digest: Digest
    procedure: SampledFamilyCollectionPlan = Field(repr=False)

    @model_validator(mode="after")
    def bound_slot(self) -> FamilyChild:
        if self.procedure.slot != self.slot or not self.run_id.endswith("-" + self.slot):
            raise ValueError("family child must preserve its declared slot")
        return self


class AlternativesState(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["alternatives-state"] = "alternatives-state"
    run_id: Annotated[str, Field(pattern=r"^alternatives-[0-9a-f]{32}$")]
    profile: AlternativesProfile = Field(repr=False)
    observation_store: Path = Field(repr=False)
    observation_store_identity: tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]] = (
        Field(repr=False)
    )
    started_at: datetime
    implementation_digest: Digest
    phase: Literal[
        "initial-calibration",
        "discovery",
        "calibration",
        "review",
        "confirmation",
        "complete",
        "stopped",
    ] = "initial-calibration"
    discovery: FamilyChild = Field(repr=False)
    trials: Annotated[tuple[DiscoveryTrial, ...], Field(max_length=32)] = ()
    active_proposal: DiscoveryProposal | None = Field(default=None, repr=False)
    selected: Annotated[tuple[CandidateSelection, ...], Field(max_length=2, repr=False)] = ()
    selected_at: datetime | None = None
    members: Annotated[tuple[FamilyChild, ...], Field(max_length=2, repr=False)] = ()
    confirmation_plans: Annotated[
        tuple[SamplingBlockPlan, ...], Field(max_length=2, repr=False)
    ] = ()
    confirmation_opened_at: datetime | None = None
    calibration_review_digest: Digest | None = None
    refusal: AlternativeRefusal | None = None

    @field_validator("started_at", "selected_at", "confirmation_opened_at")
    @classmethod
    def aware_time(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("alternative timestamps require an offset")
            return value.astimezone(UTC)
        return value

    @model_validator(mode="after")
    def validate_lifecycle(self) -> AlternativesState:
        if not self.observation_store.is_absolute() or ".." in self.observation_store.parts:
            raise ValueError("alternative observation store must be absolute")
        if self.discovery.slot != "discovery":
            raise ValueError("discovery requires its canonical slot")
        children = (self.discovery, *self.members)
        if any(child.procedure.family_digest != self.family_digest for child in children):
            raise ValueError("children must bind their exact parent family")
        if len({child.run_id for child in children}) != len(children):
            raise ValueError("child run identities must be distinct")
        if len(self.trials) > self.profile.configuration.max_proposals:
            raise ValueError("discovery exceeds its frozen proposal ceiling")
        if self.phase not in {"initial-calibration", "discovery", "stopped"} and (
            not self.selected or self.selected_at is None
        ):
            raise ValueError("postselection work requires a frozen nonempty selection")
        if self.selected_at is not None and self.selected_at < self.started_at:
            raise ValueError("selection cannot precede family start")
        if self.selected_at is not None and self.active_proposal is not None:
            raise ValueError("selected families cannot continue discovery")
        if len(self.members) != len(self.selected):
            raise ValueError("selection and concrete child intents must be committed together")
        for index, (member, selection) in enumerate(
            zip(self.members, self.selected, strict=True), 1
        ):
            if (
                member.slot != f"member-{index}"
                or member.candidate.digest != selection.candidate_digest
                or member.materialization_digest != selection.materialization_digest
                or member.candidate.removed_context_ids != selection.removed_context_ids
                or member.candidate.retained_context_ids != selection.retained_context_ids
            ):
                raise ValueError("member intent differs from its frozen selection")
        if self.phase in {"confirmation", "complete"} and (
            self.confirmation_opened_at is None
            or self.calibration_review_digest is None
            or len(self.confirmation_plans) != len(self.members)
        ):
            raise ValueError("confirmation requires the complete reviewed final plan family")
        if self.confirmation_opened_at is not None and (
            self.selected_at is None or self.confirmation_opened_at <= self.selected_at
        ):
            raise ValueError("confirmation must open after candidate selection")
        return self

    @property
    def family_digest(self) -> str:
        return content_digest({"run_id": self.run_id, "profile_digest": self.profile.digest})

    @property
    def selection_digest(self) -> str:
        return content_digest(
            {
                "family_digest": self.family_digest,
                "selected_at": None if self.selected_at is None else self.selected_at.isoformat(),
                "selected": [item.model_dump(mode="json") for item in self.selected],
            }
        )


def validate_alternatives_action(
    state: AlternativesState, action: Literal["discover", "confirm", "resume"]
) -> None:
    """Refuse closed stages before recovery, runtime setup or dispatch can begin."""

    if action == "confirm" and state.phase not in {"review", "confirmation", "complete"}:
        raise AlternativesError("alternatives-calibration-review-required")
    if action == "discover" and state.phase not in {
        "initial-calibration",
        "discovery",
        "calibration",
        "review",
        "stopped",
    }:
        raise AlternativesError("alternatives-discovery-closed")


def alternatives_implementation_digest() -> str:
    """Prevent an old active campaign from resuming under changed orchestration code."""

    root = Path(__file__).parent
    shared = root.parent
    paths = (
        *root.glob("*.py"),
        *(
            shared / name
            for name in (
                "sampling.py",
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
