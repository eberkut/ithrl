"""Strict shared metadata contracts; workflows own their experimental policies."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ithrl.execution.contracts import MAX_WALL_TIME_SECONDS
from ithrl.execution.implementation import implementation_digest

type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type NodeId = Annotated[str, Field(min_length=1, max_length=256)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    @field_validator("schema_version", mode="before", check_fields=False)
    @classmethod
    def exact_schema(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version must be integer 1")
        return value


class FamilyLimits(Contract):
    max_provider_calls: Annotated[int, Field(ge=0)]
    max_wall_time_seconds: Annotated[int, Field(ge=1)]
    attempt_timeout_seconds: Annotated[int, Field(ge=1, le=MAX_WALL_TIME_SECONDS)]
    inter_attempt_delay_seconds: Annotated[int, Field(ge=0, le=MAX_WALL_TIME_SECONDS)] = 0


class FamilyState(Contract):
    """Only a durably initialized child may receive a dispatch."""

    initialized_children: Annotated[tuple[str, ...], Field(max_length=9)] = ()

    def validate_initialization(self, slots: tuple[str, ...], *, require_all: bool) -> None:
        if self.initialized_children != slots[: len(self.initialized_children)]:
            raise ValueError("initialized children require canonical monotone order")
        if require_all and self.initialized_children != slots:
            raise ValueError("phase requires every child initialization committed")


def family_implementation_digest(workflow: Path) -> str:
    return implementation_digest(workflow, Path(__file__).parent)
