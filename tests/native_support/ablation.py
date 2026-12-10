"""Credential-free complete ablation families built through production owners."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ithrl.ablation.contracts import AblationConfiguration, AblationProfile
from ithrl.ablation.engine import create_ablation_run, run_ablation
from ithrl.ablation.preparation import bind_ablation_profile
from ithrl.ablation.results import AblationEvidence
from ithrl.ablation.storage import AblationStateFile
from ithrl.families.contracts import FamilyLimits
from ithrl.mutation import ContextSelection
from native_support.comparison import ComparisonFixture, CountingRunner, _fixture


def now() -> datetime:
    return datetime.now(UTC)


def campaign(
    tmp_path: Path,
    *,
    runner: CountingRunner | None = None,
    redundant: bool = False,
    original_samples: int = 5,
    candidate_samples: int = 11,
    neighbor_samples: int = 5,
    margin: float = 0.2,
    wall_seconds: int = 1000,
    freshness_seconds: int = 1000,
    pacing_seconds: int = 0,
    clock: Callable[[], datetime] = now,
) -> tuple[ComparisonFixture, AblationProfile, AblationStateFile]:
    runner = runner or CountingRunner()
    if redundant:
        runner.required_markers = frozenset({"A"})
    fixture = _fixture(tmp_path, runner=runner)
    original_workspace = None
    if fixture.prepared.execution_plan.capability.provider_calls_per_attempt:
        original_workspace = tmp_path / "original"
        original_workspace.mkdir(mode=0o700)
    nodes = {node.path: node.id for node in fixture.evidence.context.nodes}
    selection = ContextSelection(
        removed_context_ids=tuple(nodes[f"/input/{index}"] for index in (1, 3, 4, 5))
    )
    # Small attainable synthetic counts exercise real lifecycle and recovery;
    # independent numerical tests and the CLI lifecycle retain alpha=0.05 coverage.
    config = AblationConfiguration(
        margin=margin,
        alpha=0.2,
        original_samples=original_samples,
        candidate_samples=candidate_samples,
        neighbor_samples=neighbor_samples,
        seed=42,
        freshness_seconds=freshness_seconds,
        limits=FamilyLimits(
            max_provider_calls=1000
            * fixture.prepared.execution_plan.capability.provider_calls_per_attempt,
            max_wall_time_seconds=wall_seconds,
            attempt_timeout_seconds=1,
            inter_attempt_delay_seconds=pacing_seconds,
        ),
    )
    profile = bind_ablation_profile(
        fixture.evidence,
        case_path=tmp_path / "case",
        original_workspace=original_workspace,
        experiment=fixture.prepared.experiment,
        execution_plan=fixture.prepared.execution_plan,
        configuration=config,
        selection=selection,
    )
    parent = create_ablation_run(
        case_path=profile.case_path,
        evidence=fixture.evidence,
        prepared=fixture.prepared,
        profile=profile,
        store=fixture.store,
        clock=clock,
    )
    return fixture, profile, parent


def run(
    fixture: ComparisonFixture,
    parent: AblationStateFile,
    action: Literal["calibrate", "confirm", "resume"] = "calibrate",
    *,
    clock: Callable[[], datetime] = now,
) -> AblationEvidence:
    return asyncio.run(
        run_ablation(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=parent,
            store=fixture.store,
            action=action,
            clock=clock,
        )
    )
