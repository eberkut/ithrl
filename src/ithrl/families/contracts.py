"""Strict shared metadata contracts; workflows own their experimental policies."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ithrl.context import content_digest
from ithrl.execution.contracts import MAX_WALL_TIME_SECONDS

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


def family_implementation_digest(workflow: Path) -> str:
    """Bind active runs to their workflow and shared collection and reconstruction code."""
    root = Path(__file__).parent.parent
    paths = (
        *workflow.glob("*.py"),
        *(root / "families").glob("*.py"),
        *(root / "runner/copilot/protocol").glob("*.py"),
        *(
            root / name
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
                "case/evidence.py",
                "case/filesystem.py",
                "extraction.py",
                "adapters/registry.py",
                "adapters/codex/context.py",
                "adapters/copilot/context.py",
                "native_materialization.py",
                "runner/contracts.py",
                "runner/fake.py",
                "runner/model_identity.py",
                "runner/codex/runner.py",
                "runner/codex/materialize.py",
                "runner/copilot/runner.py",
                "runner/copilot/materialize.py",
                "runner/copilot/worker.py",
            )
        ),
    )
    return content_digest(
        {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths)
        }
    )
