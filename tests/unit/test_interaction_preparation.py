"""Four source-derived cells preserve declared components and their common background."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import atomic_write
from ithrl.comparison.contracts import project_comparison_experiment
from ithrl.context import ContextGraph, JsonObject, content_digest
from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.families.contracts import FamilyLimits
from ithrl.grading.contracts import PatchGradingConfig
from ithrl.interactions.contracts import (
    InteractionConfiguration,
    InteractionError,
    InteractionProfile,
)
from ithrl.interactions.preparation import (
    bind_interaction_profile,
    load_interaction_profile,
    recorded_interaction_cost,
    validate_interaction_profile,
)
from ithrl.mutation import TextMutation
from ithrl.synthetic import extract_inference
from ithrl.workflow import prepare_experiment

type Inputs = tuple[CaseWorkspace, CaseEvidence, InteractionProfile]


def _bind(
    evidence: CaseEvidence, case_path: Path, configuration: InteractionConfiguration
) -> InteractionProfile:
    experiment = project_comparison_experiment(parse_experiment_toml(evidence.default_experiment))
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    return bind_interaction_profile(
        evidence,
        case_path=case_path,
        original_workspace=None,
        experiment=experiment,
        execution_plan=prepared.execution_plan,
        configuration=configuration,
    )


def _evidence(evidence: CaseEvidence, *, changes: dict[int, dict[str, Any]]) -> CaseEvidence:
    return CaseEvidence(
        manifest=evidence.manifest,
        request=evidence.request,
        context=ContextGraph(
            nodes=tuple(
                node.model_copy(update=changes.get(index, {}))
                for index, node in enumerate(evidence.context.nodes)
            )
        ),
        default_experiment=evidence.default_experiment,
        source_artifacts=evidence.source_artifacts,
        decision=evidence.decision,
    )


@pytest.fixture
def profile(tmp_path: Path) -> Inputs:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    configuration = InteractionConfiguration.model_validate_json(
        json.dumps(
            {
                "component_a_context_ids": [evidence.context.nodes[0].id],
                "component_b_context_ids": [evidence.context.nodes[1].id],
                "direction": "positive",
                "threshold": 0.1,
                "alpha": 0.05,
                "samples": 20,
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
    return workspace, evidence, _bind(evidence, workspace.root, configuration)


def test_cells_indicate_retained_components_and_preserve_original(
    profile: Inputs, tmp_path: Path
) -> None:
    workspace, evidence, bound = profile
    assert tuple(cell.name for cell in bound.cells) == ("11", "10", "01", "00")
    a, b = evidence.context.nodes[:2]
    assert tuple(set(cell.candidate.removed_context_ids) for cell in bound.cells) == (
        set(),
        {b.id},
        {a.id},
        {a.id, b.id},
    )
    inputs = evidence.request["input"]
    assert isinstance(inputs, list)
    assert tuple(
        evidence.materialize(cell.candidate.removed_context_ids)["input"] for cell in bound.cells
    ) == (
        inputs,
        [inputs[i] for i in (0, 2, 3, 4, 5, 6)],
        inputs[1:],
        inputs[2:],
    )
    assert bound.original.removed_context_ids == ()
    assert bound.original.mutation.is_empty
    assert bound.configuration.maximum_attempts == 92
    assert workspace.load().digest == evidence.digest
    destination = tmp_path / "profile.json"
    atomic_write(destination, bound.model_dump_json())
    assert load_interaction_profile(destination) == bound
    assert load_interaction_profile(tmp_path) == bound
    validate_interaction_profile(evidence, bound)


def test_common_omissions_are_closed_once_and_preserved_in_every_cell(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    common, dependant = evidence.context.nodes[2:4]
    evidence = _evidence(evidence, changes={3: {"depends_on": (common.id,)}})
    configuration = bound.configuration.model_copy(
        update={"common_removed_context_ids": (common.id,)}
    )
    bound = _bind(evidence, workspace.root, configuration)
    common_removed = {common.id, dependant.id}
    assert set(bound.cells[0].candidate.removed_context_ids) == common_removed
    for cell in bound.cells:
        assert common_removed <= set(cell.candidate.removed_context_ids)


def test_third_record_dependency_refuses_even_when_all_four_deliveries_differ(
    profile: Inputs,
) -> None:
    workspace, evidence, bound = profile
    a, b = evidence.context.nodes[:2]
    evidence = _evidence(evidence, changes={2: {"depends_on": (a.id, b.id)}})
    requests = {
        content_digest(evidence.materialize(ids)) for ids in ((), (a.id,), (b.id,), (a.id, b.id))
    }
    assert len(requests) == 4
    with pytest.raises(InteractionError, match="interaction-undeclared-dependency-change"):
        _bind(evidence, workspace.root, bound.configuration)


def test_explicit_complete_dependency_group_is_accepted(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    a, _, dependant = evidence.context.nodes[:3]
    evidence = _evidence(evidence, changes={2: {"depends_on": (a.id,)}})
    configuration = bound.configuration.model_copy(
        update={"component_a_context_ids": (a.id, dependant.id)}
    )
    bound = _bind(evidence, workspace.root, configuration)
    assert set(bound.cells[2].candidate.removed_context_ids) == {a.id, dependant.id}
    assert set(bound.cells[3].candidate.removed_context_ids) == {
        a.id,
        dependant.id,
        evidence.context.nodes[1].id,
    }


@pytest.mark.parametrize("group", ["a", "b"])
def test_common_closure_cannot_absorb_a_component(profile: Inputs, group: str) -> None:
    workspace, evidence, bound = profile
    common = evidence.context.nodes[2]
    if group == "a":
        changes = {2: {"depends_on": (evidence.context.nodes[0].id,)}}
        configuration = bound.configuration.model_copy(
            update={"component_a_context_ids": (common.id,)}
        )
    else:
        changes = {2: {"depends_on": (evidence.context.nodes[1].id,)}}
        configuration = bound.configuration.model_copy(
            update={"component_b_context_ids": (common.id,)}
        )
    evidence = _evidence(evidence, changes=changes)
    # Removing a common root closes over the component, despite disjoint names.
    root = evidence.context.nodes[0 if group != "b" else 1].id
    configuration = configuration.model_copy(update={"common_removed_context_ids": (root,)})
    with pytest.raises(InteractionError, match="interaction-components-overlap"):
        _bind(evidence, workspace.root, configuration)


@pytest.mark.parametrize("kind", ["protected", "frozen", "unknown", "fixed-input"])
def test_invalid_component_refuses_before_dispatch(profile: Inputs, kind: str) -> None:
    workspace, evidence, bound = profile
    if kind == "protected":
        evidence = _evidence(evidence, changes={0: {"protected": True}})
        configuration = bound.configuration
    elif kind == "frozen":
        evidence = _evidence(evidence, changes={0: {"mutable": False}})
        configuration = bound.configuration
    else:
        configuration = bound.configuration.model_copy(
            update={
                "component_a_context_ids": ("private-unknown-node",)
                if kind == "unknown"
                else (evidence.context.nodes[6].id,)
            }
        )
    with pytest.raises(
        InteractionError, match="interaction-preparation-contract-mismatch"
    ) as captured:
        _bind(evidence, workspace.root, configuration)
    assert "private-unknown-node" not in str(captured.value)
    assert not (workspace.root / ".runs").exists()


def test_paragraph_background_is_identical_in_every_cell(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    catalog = next(
        item for item in evidence.text_sections() if item.context_id == evidence.context.nodes[2].id
    )
    background = TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    configuration = bound.configuration.model_copy(update={"background": background})
    bound = _bind(evidence, workspace.root, configuration)
    assert all(cell.candidate.mutation == background for cell in bound.cells)
    assert all(catalog.context_id in cell.candidate.retained_context_ids for cell in bound.cells)
    assert bound.original.mutation.is_empty
    assert workspace.load().digest == evidence.digest


@pytest.mark.parametrize("where", ["component", "common"])
def test_background_node_cannot_be_removed(profile: Inputs, where: str) -> None:
    workspace, evidence, bound = profile
    catalog = evidence.text_sections()[0 if where == "component" else 2]
    updates: dict[str, Any] = {
        "background": TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),))
    }
    if where == "common":
        updates["common_removed_context_ids"] = (catalog.context_id,)
    with pytest.raises(InteractionError, match="interaction-background-overlap"):
        _bind(evidence, workspace.root, bound.configuration.model_copy(update=updates))


def test_materialized_cell_collision_refuses(
    profile: Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, evidence, bound = profile

    def unchanged(*_args: object, **_kwargs: object) -> JsonObject:
        return evidence.request

    monkeypatch.setattr(CaseEvidence, "materialize", unchanged)
    with pytest.raises(InteractionError, match="interaction-cell-collision"):
        _bind(evidence, workspace.root, bound.configuration)


@pytest.mark.parametrize("invalid", ["duplicate", "nonfinite", "deep"])
def test_profile_json_is_strict_before_typed_parsing(
    profile: Inputs, tmp_path: Path, invalid: str
) -> None:
    source = profile[2].model_dump_json()
    source = (
        source.replace('"schema_version":1', '"schema_version":2,"schema_version":1', 1)
        if invalid == "duplicate"
        else source.replace('"alpha":0.05', '"alpha":NaN', 1)
        if invalid == "nonfinite"
        else source[:-1] + ',"unknown":' + "[" * 130 + "0" + "]" * 130 + "}"
    )
    destination = tmp_path / "profile.json"
    from ithrl.interactions.storage import read_private_json

    atomic_write(destination, profile[2].model_dump_json())
    assert json.loads(read_private_json(destination)) == profile[2].model_dump(mode="json")
    destination.write_text(source)
    with pytest.raises(ValueError, match="family-input-invalid"):
        read_private_json(destination)
    with pytest.raises(InteractionError, match="interaction-profile-invalid"):
        load_interaction_profile(destination)


@pytest.mark.skipif(os.name != "posix", reason="POSIX private-mode contract")
@pytest.mark.parametrize("unsafe", ["mode", "hardlink", "symlink"])
def test_profile_refuses_nonprivate_or_linked_file(
    profile: Inputs, tmp_path: Path, unsafe: str
) -> None:
    destination = tmp_path / "profile.json"
    atomic_write(destination, profile[2].model_dump_json())
    if unsafe == "mode":
        destination.chmod(0o644)
    else:
        linked = tmp_path / "linked.json"
        if unsafe == "hardlink":
            os.link(destination, linked)
        else:
            linked.symlink_to(destination)
        destination = linked
    with pytest.raises(InteractionError, match="interaction-profile-invalid"):
        load_interaction_profile(destination)


@pytest.mark.parametrize("change", ["cell-order", "cell-candidate", "component-order", "source"])
def test_revalidation_rejects_stale_or_caller_authored_cells(profile: Inputs, change: str) -> None:
    _, evidence, bound = profile
    if change == "cell-order":
        forged = bound.model_copy(update={"cells": tuple(reversed(bound.cells))})
    elif change == "cell-candidate":
        cells = (
            *bound.cells[:1],
            bound.cells[1].model_copy(update={"candidate": bound.cells[2].candidate}),
            *bound.cells[2:],
        )
        forged = bound.model_copy(update={"cells": cells})
    elif change == "component-order":
        forged = bound.model_copy(
            update={
                "configuration": bound.configuration.model_copy(
                    update={
                        "component_a_context_ids": bound.configuration.component_b_context_ids,
                        "component_b_context_ids": bound.configuration.component_a_context_ids,
                    }
                )
            }
        )
    else:
        evidence = _evidence(evidence, changes={4: {"protected": True}})
        forged = bound
    with pytest.raises(
        InteractionError,
        match=r"interaction-profile-source-mismatch|interaction-recorded-execution-mismatch",
    ):
        validate_interaction_profile(evidence, forged)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("samples", True),
        ("samples", 0),
        ("seed", True),
        ("direction", "either"),
        ("threshold", 2.0),
        ("threshold", float("nan")),
        ("alpha", float("inf")),
        ("schema_version", True),
        ("schema_version", 2),
    ],
)
def test_configuration_rejects_invalid_frozen_settings(
    profile: Inputs, field: str, value: Any
) -> None:
    with pytest.raises(ValidationError):
        InteractionConfiguration.model_validate(
            {**profile[2].configuration.model_dump(), field: value}
        )


@pytest.mark.parametrize("change", ["duplicate", "overlap", "common-overlap", "empty"])
def test_component_declarations_are_unique_nonempty_and_disjoint(
    profile: Inputs, change: str
) -> None:
    config = profile[2].configuration
    a, b = config.component_a_context_ids, config.component_b_context_ids
    updates = {
        "duplicate": {"component_a_context_ids": a + a},
        "overlap": {"component_b_context_ids": a},
        "common-overlap": {"common_removed_context_ids": b},
        "empty": {"component_a_context_ids": ()},
    }[change]
    with pytest.raises(ValidationError):
        InteractionConfiguration.model_validate({**config.model_dump(), **updates})


@pytest.mark.parametrize(("wall_time", "accepted"), [(273, False), (274, True)])
def test_whole_family_budget_includes_every_pause(
    profile: Inputs, wall_time: int, accepted: bool
) -> None:
    bound = profile[2]
    limits = bound.configuration.limits.model_copy(
        update={"inter_attempt_delay_seconds": 2, "max_wall_time_seconds": wall_time}
    )
    draft = bound.model_copy(
        update={"configuration": bound.configuration.model_copy(update={"limits": limits})}
    )
    if accepted:
        cost = recorded_interaction_cost(draft)
        assert cost.maximum_attempts == 92
        assert cost.maximum_runner_seconds == 92
        assert cost.maximum_pacing_seconds == 182
        assert cost.maximum_provider_calls == 0
    else:
        with pytest.raises(InteractionError, match="interaction-time-budget-insufficient"):
            recorded_interaction_cost(draft)


@pytest.mark.parametrize(("freshness", "accepted"), [(240, False), (241, True)])
def test_freshness_reserves_the_complete_four_cell_confirmation(
    profile: Inputs, freshness: int, accepted: bool
) -> None:
    bound = profile[2]
    limits = bound.configuration.limits.model_copy(update={"inter_attempt_delay_seconds": 2})
    config = bound.configuration.model_copy(
        update={"limits": limits, "freshness_seconds": freshness}
    )
    draft = bound.model_copy(update={"configuration": config})
    if accepted:
        recorded_interaction_cost(draft)
    else:
        with pytest.raises(
            InteractionError, match="interaction-confirmation-freshness-insufficient"
        ):
            recorded_interaction_cost(draft)


@pytest.mark.parametrize(
    ("settings", "code"),
    [
        ({"samples": 1}, "interaction-confirmation-unattainable"),
        ({"samples": MAX_SAMPLING_ATTEMPTS}, "interaction-evidence-capacity"),
        ({"alpha": 1e-200}, "interaction-preparation-contract-mismatch"),
    ],
)
def test_unattainable_oversized_or_unrepresentable_plan_refuses(
    profile: Inputs, settings: dict[str, Any], code: str
) -> None:
    workspace, evidence, bound = profile
    with pytest.raises(InteractionError, match=code):
        _bind(evidence, workspace.root, bound.configuration.model_copy(update=settings))


def test_changed_recorded_timeout_refuses(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    limits = bound.configuration.limits.model_copy(update={"attempt_timeout_seconds": 2})
    with pytest.raises(InteractionError, match="interaction-preparation-contract-mismatch"):
        _bind(evidence, workspace.root, bound.configuration.model_copy(update={"limits": limits}))


def test_deterministic_profile_cannot_supply_sampled_execution(profile: Inputs) -> None:
    workspace, evidence, bound = profile
    experiment = parse_experiment_toml(evidence.default_experiment)
    prepared = prepare_experiment(
        evidence, experiment=experiment, resource_limits=ResourceLimits(max_wall_time_seconds=1)
    )
    with pytest.raises(InteractionError, match="interaction-sampled-profile-required"):
        bind_interaction_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=experiment,
            execution_plan=prepared.execution_plan,
            configuration=bound.configuration,
        )


def test_grading_refuses_before_external_inputs_are_read(profile: Inputs, tmp_path: Path) -> None:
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
    with pytest.raises(InteractionError, match="interaction-grading-unsupported"):
        bind_interaction_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=None,
            experiment=experiment,
            execution_plan=bound.execution_plan,
            configuration=bound.configuration,
        )
    assert not (tmp_path / "missing-bundle").exists()


def test_requested_settings_do_not_leak_private_declarations(profile: Inputs) -> None:
    bound = profile[2]
    for node in bound.original.retained_context_ids:
        assert node not in repr(bound)
        assert node not in repr(bound.configuration)
        assert node not in repr(bound.cells[0])


@pytest.mark.parametrize("invalid", [None, "fixed-input", "provider-budget"])
def test_native_recorded_facts_bind_without_runtime_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: str | None
) -> None:
    from native_support import codex, copilot

    workspace, evidence = codex._case(tmp_path, context_sensitive=True)
    capability = copilot._capability("final-response").model_copy(
        update={
            "runner_type": "codex",
            "harness": "codex",
            "source_schema": "codex-rollout-jsonl",
            "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
            "provider_calls_per_attempt": 3,
        }
    )
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(type="codex", required_capability_digest=capability.digest),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="constructed-recorded-native-facts",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(
            max_provider_calls=3, max_wall_time_seconds=120, max_disposable_state_bytes=1024 * 1024
        ),
    )
    assert report.ready
    assert report.plan is not None
    messages = [node for node in evidence.context.nodes if node.kind == "response_item.message"]
    fixed_input = next(
        node
        for node in evidence.context.nodes
        if node.kind == "response_item.custom_tool_call_output"
    )
    configuration = InteractionConfiguration(
        component_a_context_ids=(messages[0].id,),
        component_b_context_ids=(fixed_input.id if invalid == "fixed-input" else messages[1].id,),
        direction="positive",
        threshold=0.1,
        alpha=0.05,
        samples=20,
        seed=1,
        freshness_seconds=86400,
        limits=FamilyLimits(
            max_provider_calls=275 if invalid == "provider-budget" else 276,
            max_wall_time_seconds=20000,
            attempt_timeout_seconds=120,
        ),
    )

    def forbidden(*_args: object, **_kwargs: object) -> Any:
        pytest.fail("recorded-fact binding must not construct or probe a native process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    if invalid is not None:
        with pytest.raises(
            InteractionError,
            match={
                "fixed-input": "interaction-fixed-input-removal",
                "provider-budget": "interaction-provider-budget-insufficient",
            }[invalid],
        ):
            bind_interaction_profile(
                evidence,
                case_path=workspace.root,
                original_workspace=tmp_path / "original-workspace",
                experiment=experiment,
                execution_plan=report.plan,
                configuration=configuration,
            )
    else:
        bound = bind_interaction_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=tmp_path / "original-workspace",
            experiment=experiment,
            execution_plan=report.plan,
            configuration=configuration,
        )
        cost = recorded_interaction_cost(bound)
        assert cost.maximum_provider_calls == 276
        assert cost.maximum_attempts == 92
        assert all(cell.candidate.materialization == "source-backed" for cell in bound.cells)
        assert isinstance(bound.experiment.runner, NativeRunnerConfig)
        assert bound.experiment.runner.model is None
        validate_interaction_profile(evidence, bound)
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
