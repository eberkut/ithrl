"""Credential-free alternatives campaigns with real private parent, children and store."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesLimits,
    AlternativesProfile,
)
from ithrl.alternatives.engine import create_alternatives_run, run_alternatives
from ithrl.alternatives.preparation import bind_alternatives_profile
from ithrl.alternatives.results import AlternativesEvidence
from ithrl.alternatives.storage import AlternativesStateFile
from native_support.comparison import ComparisonFixture, CountingRunner, _fixture


def campaign(
    tmp_path: Path, *, original_matches: bool = True, max_proposals: int = 2, samples: int = 1
) -> tuple[ComparisonFixture, AlternativesProfile, AlternativesStateFile]:
    runner = CountingRunner()
    runner.required_markers = frozenset({"A" if original_matches else "MISSING"})
    runner.alternative_marker_sets = (frozenset({"C"}),) if original_matches else ()
    fixture = _fixture(tmp_path, runner=runner)
    config = AlternativesConfiguration(
        margin=0.5,
        alpha=0.05,
        original_samples=samples,
        candidate_samples=samples,
        seed=42,
        freshness_seconds=1000,
        max_proposals=max_proposals,
        screens_per_branch=2,
        limits=AlternativesLimits(
            max_provider_calls=0,
            max_wall_time_seconds=1000,
            attempt_timeout_seconds=1,
        ),
    )
    profile = bind_alternatives_profile(
        fixture.evidence,
        case_path=tmp_path / "case",
        original_workspace=None,
        experiment=fixture.prepared.experiment,
        execution_plan=fixture.prepared.execution_plan,
        configuration=config,
    )
    state = create_alternatives_run(
        case_path=profile.case_path,
        evidence=fixture.evidence,
        prepared=fixture.prepared,
        profile=profile,
        store=fixture.store,
    )
    return fixture, profile, state


def run(
    fixture: ComparisonFixture,
    state: AlternativesStateFile,
    action: Literal["discover", "confirm", "resume"] = "discover",
) -> AlternativesEvidence:
    return asyncio.run(
        run_alternatives(
            evidence=fixture.evidence,
            prepared=fixture.prepared,
            state_file=state,
            store=fixture.store,
            action=action,
        )
    )
