"""Credential-free interaction campaigns with real private parent, children and store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ithrl.families.contracts import FamilyLimits
from ithrl.interactions.contracts import InteractionConfiguration, InteractionProfile
from ithrl.interactions.engine import create_interaction_run, run_interaction
from ithrl.interactions.preparation import bind_interaction_profile
from ithrl.interactions.results import InteractionEvidence
from ithrl.interactions.storage import InteractionStateFile
from ithrl.mutation import TextMutation
from native_support.comparison import ComparisonFixture, CountingRunner, _fixture


def now() -> datetime:
    return datetime.now(UTC)


def campaign(
    tmp_path: Path,
    *,
    pattern: Literal["joint", "redundancy", "flat", "zero"] = "joint",
    samples: int = 7,
    wall_seconds: int = 1000,
    freshness_seconds: int = 1000,
    pacing_seconds: int = 0,
    runner: CountingRunner | None = None,
    clock: Callable[[], datetime] = now,
    common_omissions: bool = False,
    paragraph_background: bool = False,
    max_provider_calls: int | None = None,
) -> tuple[ComparisonFixture, InteractionProfile, InteractionStateFile]:
    runner = runner or CountingRunner()
    runner.required_markers = {
        "joint": frozenset({"A", "C"}),
        "redundancy": frozenset({"A"}),
        "flat": frozenset({"G"}),
        "zero": frozenset({"MISSING"}),
    }[pattern]
    runner.alternative_marker_sets = (frozenset({"C"}),) if pattern == "redundancy" else ()
    fixture = _fixture(tmp_path, runner=runner)
    provider_calls = fixture.prepared.execution_plan.capability.provider_calls_per_attempt
    nodes = {node.path: node.id for node in fixture.evidence.context.nodes}
    background = TextMutation()
    if paragraph_background:
        catalog = next(
            item
            for item in fixture.evidence.text_sections()
            if item.context_id == nodes["/input/3"]
        )
        background = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    configuration = InteractionConfiguration(
        component_a_context_ids=(nodes["/input/0"],),
        component_b_context_ids=(nodes["/input/2"],),
        common_removed_context_ids=(nodes["/input/1"],) if common_omissions else (),
        background=background,
        direction="negative" if pattern == "redundancy" else "positive",
        threshold=0.1,
        alpha=0.05,
        samples=samples,
        seed=42,
        freshness_seconds=freshness_seconds,
        limits=FamilyLimits(
            max_provider_calls=(12 + 4 * samples) * provider_calls
            if max_provider_calls is None
            else max_provider_calls,
            max_wall_time_seconds=wall_seconds,
            attempt_timeout_seconds=1,
            inter_attempt_delay_seconds=pacing_seconds,
        ),
    )
    profile = bind_interaction_profile(
        fixture.evidence,
        case_path=tmp_path / "case",
        original_workspace=tmp_path if provider_calls else None,
        experiment=fixture.prepared.experiment,
        execution_plan=fixture.prepared.execution_plan,
        configuration=configuration,
    )
    state = create_interaction_run(
        case_path=profile.case_path,
        evidence=fixture.evidence,
        prepared=fixture.prepared,
        profile=profile,
        store=fixture.store,
        clock=clock,
    )
    return fixture, profile, state


def run(
    fixture: ComparisonFixture,
    state: InteractionStateFile,
    action: Literal["calibrate", "confirm", "resume"] = "calibrate",
    *,
    clock: Callable[[], datetime] = now,
) -> InteractionEvidence:
    return asyncio.run(
        run_interaction(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=state,
            store=fixture.store,
            action=action,
            clock=clock,
        )
    )
