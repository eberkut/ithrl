"""Shared comparison CLI inputs for provider-free tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ithrl.case import CaseWorkspace
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import save_comparison_profile
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.experiment import AnyExperimentDefinition, parse_experiment_toml
from ithrl.synthetic import extract_inference


@dataclass(frozen=True)
class Inputs:
    workspace: CaseWorkspace
    source_profile: Path
    original: Path
    remove: str
    retained_omission: str


def inputs(
    tmp_path: Path,
    *,
    trace: Path | None = None,
    workspace: CaseWorkspace | None = None,
    experiment: AnyExperimentDefinition | None = None,
) -> Inputs:
    if workspace is None:
        workspace = extract_inference(
            trace or Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
            inference_call_id="synthetic-ac-001",
            case_path=tmp_path / "case",
        )
    evidence = workspace.load()
    nodes = {node.path: node.id for node in evidence.context.nodes}
    configuration = ComparisonConfiguration.model_validate_json(
        json.dumps(
            {
                "objective": "degradation",
                "reference": {},
                "candidate": {"removed_context_ids": [nodes["/input/0"]]},
                "calibration": {
                    "reference": {"required_valid": 2, "max_attempts": 2},
                    "candidate": {"required_valid": 2, "max_attempts": 2},
                    "positive_minimum_matches": 2,
                    "negative_maximum_matches": 0,
                },
                "confirmation": {
                    "reference": {"required_valid": 20, "max_attempts": 20},
                    "candidate": {"required_valid": 20, "max_attempts": 20},
                    "alpha": 0.05,
                },
                "minimum_effect": 0.1,
                "seed": 1,
                "eligibility_policy": "independent-safe-preaccept-only",
                "freshness_seconds": 86400,
                "limits": {
                    "max_provider_calls": 0,
                    "max_wall_time_seconds": 10000,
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
        experiment=experiment or parse_experiment_toml(evidence.default_experiment),
    )
    source_profile = tmp_path / "source-profile.json"
    save_comparison_profile(source_profile, profile)
    original = tmp_path / "original"
    original.mkdir(mode=0o700)
    return Inputs(workspace, source_profile, original, nodes["/input/0"], nodes["/input/1"])


def arguments(source: Inputs, output: Path) -> list[str]:
    return [
        "prepare",
        "compare",
        str(source.workspace.root),
        "--baseline",
        "original",
        "--remove",
        source.remove,
        "--profile",
        str(source.source_profile),
        "--original-workspace",
        str(source.original),
        "--output",
        str(output),
        "--calibration-samples",
        "2",
        "--confirmation-samples",
        "20",
        "--positive-minimum-matches",
        "2",
        "--negative-maximum-matches",
        "0",
        "--alpha",
        "0.05",
        "--minimum-effect",
        "0.1",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
        "--format",
        "json",
    ]
