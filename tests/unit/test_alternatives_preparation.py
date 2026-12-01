"""Recorded alternative inputs bind source facts without constructing native runners."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesError,
    AlternativesProfile,
)
from ithrl.alternatives.preparation import (
    bind_alternatives_profile,
    load_alternatives_profile,
    read_private_input,
    recorded_alternatives_cost,
    validate_alternatives_profile,
)
from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.comparison.contracts import project_comparison_experiment
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    MAX_SAMPLING_FRESHNESS_SECONDS,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.grading.contracts import PatchGradingConfig
from ithrl.mutation import TextMutation
from ithrl.runner import prepare_candidate
from ithrl.synthetic import extract_inference
from ithrl.workflow import prepare_experiment

type Inputs = tuple[CaseWorkspace, CaseEvidence, AlternativesProfile]


@pytest.fixture
def profile(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    experiment = project_comparison_experiment(parse_experiment_toml(evidence.default_experiment))
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    configuration = AlternativesConfiguration.model_validate_json(
        json.dumps(
            {
                "margin": 0.2,
                "alpha": 0.05,
                "original_samples": 20,
                "candidate_samples": 20,
                "seed": 1,
                "freshness_seconds": 3600,
                "limits": {
                    "max_provider_calls": 0,
                    "max_wall_time_seconds": 1000,
                    "attempt_timeout_seconds": 1,
                },
            }
        )
    )
    bound = bind_alternatives_profile(
        evidence,
        case_path=workspace.root,
        original_workspace=None,
        experiment=experiment,
        execution_plan=prepared.execution_plan,
        configuration=configuration,
    )
    return workspace, evidence, bound


def test_recorded_profile_retains_full_original_and_rederives_catalog(
    profile: Inputs, tmp_path: Path
) -> None:
    _, evidence, bound = profile
    assert bound.catalog == tuple(
        node.id for node in evidence.context.nodes if node.mutable and not node.protected
    )
    assert bound.original.removed_context_ids == ()
    assert bound.original.mutation.is_empty
    assert bound.configuration.maximum_attempts == 143
    destination = tmp_path / "profile.json"
    atomic_write(destination, bound.model_dump_json())
    assert load_alternatives_profile(destination) == bound
    validate_alternatives_profile(evidence, bound)


def test_revalidation_rejects_caller_authored_catalog(profile: Inputs) -> None:
    _, evidence, bound = profile
    forged = bound.model_copy(update={"catalog": tuple(reversed(bound.catalog))})
    with pytest.raises(AlternativesError, match="profile-source-mismatch"):
        validate_alternatives_profile(evidence, forged)


@pytest.mark.parametrize(
    "invalid",
    ["duplicate", "nonfinite", "deep"],
)
def test_profile_json_is_checked_before_typed_parsing(
    profile: Inputs, tmp_path: Path, invalid: str
) -> None:
    destination = tmp_path / "profile.json"
    source = profile[2].model_dump_json()
    source = (
        source.replace('"schema_version":1', '"schema_version":2,"schema_version":1', 1)
        if invalid == "duplicate"
        else source.replace('"alpha":0.05', '"alpha":NaN', 1)
        if invalid == "nonfinite"
        else source[:-1] + ',"unknown":' + "[" * 130 + "0" + "]" * 130 + "}"
    )
    from ithrl.alternatives.preparation import checked_json

    message = {
        "duplicate": "duplicate key",
        "nonfinite": "non-finite number",
        "deep": "nesting exceeds",
    }[invalid]
    with pytest.raises(ValueError, match=message):
        checked_json(source)
    atomic_write(destination, source)
    with pytest.raises(AlternativesError, match="profile-invalid"):
        load_alternatives_profile(destination)


@pytest.mark.skipif(os.name != "posix", reason="POSIX private-mode contract")
def test_read_refuses_public_mode_hardlinks_and_symlinks(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    atomic_write(source, "{}")
    source.chmod(0o644)
    with pytest.raises(AlternativesError, match="input-unsafe"):
        read_private_input(source)
    source.chmod(0o600)
    linked = tmp_path / "hardlink.json"
    os.link(source, linked)
    with pytest.raises(AlternativesError, match="input-unsafe"):
        read_private_input(linked)
    linked.unlink()
    linked.symlink_to(source)
    with pytest.raises(AlternativesError):
        read_private_input(linked)


def test_changed_recorded_timeout_refuses_before_runner_use(profile: Inputs) -> None:
    _, evidence, bound = profile
    configuration = bound.configuration.model_copy(
        update={
            "limits": bound.configuration.limits.model_copy(update={"attempt_timeout_seconds": 2})
        }
    )
    with pytest.raises(AlternativesError, match="preparation-contract-mismatch"):
        bind_alternatives_profile(
            evidence,
            case_path=bound.case_path,
            original_workspace=None,
            experiment=bound.experiment,
            execution_plan=bound.execution_plan,
            configuration=configuration,
        )


def test_paragraph_background_applies_only_to_candidates(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    catalog = evidence.text_sections()[0]
    background = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    configuration = bound.configuration.model_copy(update={"background": background})
    prepared = bind_alternatives_profile(
        evidence,
        case_path=workspace.root,
        original_workspace=None,
        experiment=bound.experiment,
        execution_plan=bound.execution_plan,
        configuration=configuration,
    )
    candidate = prepare_candidate(
        evidence, prepared.execution_plan, mutation=prepared.configuration.background
    )
    assert prepared.original == bound.original
    assert prepared.original.mutation.is_empty
    assert candidate.mutation == background
    assert candidate.retained_context_ids == bound.original.retained_context_ids
    assert workspace.load().digest == evidence.digest


def test_unrepresentable_family_allocation_is_refused_offline(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    configuration = bound.configuration.model_copy(update={"alpha": 1e-200})
    with pytest.raises(AlternativesError, match="preparation-contract-mismatch"):
        bind_alternatives_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=bound.experiment,
            execution_plan=bound.execution_plan,
            configuration=configuration,
        )


def test_deterministic_execution_profile_is_refused_offline(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    experiment = parse_experiment_toml(evidence.default_experiment)
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    with pytest.raises(AlternativesError, match="alternatives-sampled-profile-required"):
        bind_alternatives_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=experiment,
            execution_plan=prepared.execution_plan,
            configuration=bound.configuration,
        )


@pytest.mark.parametrize(("wall_time", "accepted"), [(426, False), (427, True)])
def test_whole_family_budget_includes_pacing(
    profile: Inputs, wall_time: int, accepted: bool
) -> None:
    bound = profile[2]
    limits = bound.configuration.limits.model_copy(
        update={"inter_attempt_delay_seconds": 2, "max_wall_time_seconds": wall_time}
    )
    configuration = bound.configuration.model_copy(update={"limits": limits})
    draft = bound.model_copy(update={"configuration": configuration})
    if accepted:
        cost = recorded_alternatives_cost(draft)
        assert cost.maximum_attempts == 143
        assert cost.maximum_runner_seconds == 143
        assert cost.maximum_pacing_seconds == 284
    else:
        with pytest.raises(AlternativesError, match="alternatives-time-budget-insufficient"):
            recorded_alternatives_cost(draft)


@pytest.mark.parametrize(("freshness", "accepted"), [(240, False), (241, True)])
def test_complete_family_freshness_requires_headroom(
    profile: Inputs, freshness: int, accepted: bool
) -> None:
    bound = profile[2]
    limits = bound.configuration.limits.model_copy(update={"inter_attempt_delay_seconds": 2})
    configuration = bound.configuration.model_copy(
        update={"limits": limits, "freshness_seconds": freshness}
    )
    draft = bound.model_copy(update={"configuration": configuration})
    if accepted:
        recorded_alternatives_cost(draft)
    else:
        with pytest.raises(
            AlternativesError, match="alternatives-confirmation-freshness-insufficient"
        ):
            recorded_alternatives_cost(draft)


@pytest.mark.parametrize(("freshness", "accepted"), [(18, False), (19, True)])
def test_six_attempt_calibration_sets_the_minimum_freshness(
    profile: Inputs, freshness: int, accepted: bool
) -> None:
    bound = profile[2]
    limits = bound.configuration.limits.model_copy(update={"inter_attempt_delay_seconds": 2})
    configuration = bound.configuration.model_copy(
        update={
            "original_samples": 1,
            "candidate_samples": 1,
            "limits": limits,
            "freshness_seconds": freshness,
        }
    )
    draft = bound.model_copy(update={"configuration": configuration})
    if accepted:
        recorded_alternatives_cost(draft)
    else:
        with pytest.raises(AlternativesError, match="freshness-insufficient"):
            recorded_alternatives_cost(draft)


def test_oversized_prospective_evidence_refuses_before_sampling(profile: Inputs) -> None:
    bound = profile[2]
    configuration = AlternativesConfiguration.model_validate(
        {
            **bound.configuration.model_dump(),
            "original_samples": MAX_SAMPLING_ATTEMPTS,
            "candidate_samples": MAX_SAMPLING_ATTEMPTS,
            "freshness_seconds": MAX_SAMPLING_FRESHNESS_SECONDS,
            "limits": {
                **bound.configuration.limits.model_dump(),
                "max_wall_time_seconds": 10 * MAX_SAMPLING_ATTEMPTS,
            },
        }
    )
    draft = bound.model_copy(update={"configuration": configuration})
    with pytest.raises(AlternativesError, match="alternatives-evidence-capacity"):
        recorded_alternatives_cost(draft)


def test_private_input_changed_during_capture_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.alternatives import preparation

    path = tmp_path / "input.json"
    atomic_write(path, "{}")
    read = preparation.read_safe_bytes

    def changed(*args: Any, **kwargs: Any) -> bytes:
        source = read(*args, **kwargs)
        path.write_text('{"changed":true}')
        return source

    monkeypatch.setattr(preparation, "read_safe_bytes", changed)
    with pytest.raises(AlternativesError, match="alternatives-input-changed"):
        read_private_input(path)
    assert path.read_text() == '{"changed":true}'


def test_graded_experiment_refuses_before_external_grading_inputs(
    profile: Inputs, tmp_path: Path
) -> None:
    workspace, evidence, bound = profile
    grading = PatchGradingConfig(
        bundle_path=str(tmp_path / "missing-bundle"),
        bundle_digest="a" * 64,
        environment_path=str(tmp_path / "missing-environment"),
        environment_digest="b" * 64,
    )
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(),
        oracle=bound.experiment.oracle,
        runner=bound.experiment.runner,
        calibration=bound.experiment.calibration,
        grading=grading,
    )
    with pytest.raises(AlternativesError, match="alternatives-grading-unsupported"):
        bind_alternatives_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=experiment,
            execution_plan=bound.execution_plan,
            configuration=bound.configuration,
        )
    assert not (tmp_path / "missing-bundle").exists()


def test_changed_experiment_cannot_reuse_recorded_execution_facts(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    experiment = SampledExperimentDefinition.model_validate(
        {
            **bound.experiment.model_dump(),
            "runner": {**bound.experiment.runner.model_dump(), "required_markers": ("DIFFERENT",)},
        }
    )
    with pytest.raises(AlternativesError, match="alternatives-recorded-execution-mismatch"):
        bind_alternatives_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=experiment,
            execution_plan=bound.execution_plan,
            configuration=bound.configuration,
        )


def test_fully_frozen_request_has_no_alternative_discovery_catalog(profile: Inputs) -> None:
    from ithrl.context import ContextGraph, ContextNode

    workspace, evidence, bound = profile
    frozen = CaseEvidence(
        manifest=evidence.manifest,
        request=evidence.request,
        context=ContextGraph(
            nodes=tuple(
                ContextNode.model_validate({**node.model_dump(), "mutable": False})
                for node in evidence.context.nodes
            )
        ),
        default_experiment=evidence.default_experiment,
        source_artifacts=evidence.source_artifacts,
    )
    prepared = prepare_experiment(
        frozen, experiment=bound.experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    before = evidence.request
    with pytest.raises(AlternativesError, match="alternatives-no-editable-context"):
        bind_alternatives_profile(
            frozen,
            case_path=workspace.root,
            original_workspace=None,
            experiment=bound.experiment,
            execution_plan=prepared.execution_plan,
            configuration=bound.configuration,
        )
    assert frozen.request == before
    assert all(not node.mutable for node in frozen.context.nodes)
    assert workspace.load().digest == evidence.digest
