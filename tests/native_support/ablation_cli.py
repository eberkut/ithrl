"""Shared ablation CLI inputs for provider-free tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import save_comparison_profile
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.experiment import parse_experiment_toml
from ithrl.mutation import ContextSelection
from ithrl.synthetic import extract_inference


@dataclass(frozen=True)
class Inputs:
    workspace: CaseWorkspace
    profile: Path
    selection: Path


@pytest.fixture
def inputs(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    nodes = {node.path: node.id for node in evidence.context.nodes}
    arm = {"required_valid": 3, "max_attempts": 3}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [nodes["/input/0"]]},
                "calibration": {
                    "reference": arm,
                    "candidate": arm,
                    "positive_minimum_matches": 2,
                    "negative_maximum_matches": 1,
                },
                "confirmation": {"reference": arm, "candidate": arm, "alpha": 0.05},
                "minimum_effect": 0.1,
                "seed": 1,
                "eligibility_policy": "independent-safe-preaccept-only",
                "freshness_seconds": 3600,
                "limits": {
                    "max_provider_calls": 0,
                    "max_wall_time_seconds": 1000,
                    "attempt_timeout_seconds": 1,
                },
            }
        )
    )
    profile, _ = prepare_comparison_profile(
        workspace,
        configuration,
        None,
        detect=False,
        experiment=parse_experiment_toml(evidence.default_experiment),
    )
    source = tmp_path / "source-profile.json"
    save_comparison_profile(source, profile)
    selection = tmp_path / "selection.json"
    atomic_write(
        selection,
        ContextSelection(
            removed_context_ids=tuple(nodes[f"/input/{index}"] for index in (1, 3, 4, 5))
        ).model_dump_json(),
    )
    return Inputs(workspace, source, selection)


def arguments(inputs: Inputs, output: Path) -> list[str]:
    return [
        "prepare",
        "ablate",
        str(inputs.workspace.root),
        "--profile",
        str(inputs.profile),
        "--selection",
        str(inputs.selection),
        "--output",
        str(output),
        "--margin",
        "0.35",
        "--alpha",
        "0.05",
        "--original-samples",
        "10",
        "--candidate-samples",
        "10",
        "--neighbor-samples",
        "10",
        "--seed",
        "1",
        "--freshness",
        "3600",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "1000",
        "--format",
        "json",
    ]
