"""Recorded alternative inputs bind source facts without constructing native runners."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from ithrl.adapters import enumerate_decisions
from ithrl.adapters.registry import parse_session_bytes
from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesError,
    AlternativesProfile,
)
from ithrl.alternatives.preparation import (
    bind_alternatives_profile,
    discovery_catalog,
    load_alternatives_profile,
    read_private_input,
    recorded_alternatives_cost,
    validate_alternatives_profile,
)
from ithrl.alternatives.search import next_proposal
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
from ithrl.extraction import extract_decision
from ithrl.grading.contracts import PatchGradingConfig
from ithrl.mutation import TextMutation
from ithrl.runner import prepare_candidate
from ithrl.synthetic import extract_inference
from ithrl.workflow import prepare_experiment
from native_support.copilot import _add_sibling_call, _record, _tool_output_text_records
from unit.test_ablation_preparation import toy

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
    # The last input is the task even when its graph node is mutable.
    assert bound.catalog == tuple(node.id for node in evidence.context.nodes[:6])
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


def test_native_catalog_keeps_the_task_and_trigger_and_groups_sibling_calls(
    tmp_path: Path, profile: Inputs
) -> None:
    records = _tool_output_text_records("Diagnostic", "final-response")
    group = records[2:7]
    # Keep one task across two tool turns. Only the earlier turn can be removed.
    records[7:8] = [
        _record(20 + i, row["type"], json.loads(json.dumps(row["data"]).replace("prior-", "last-")))
        for i, row in enumerate(group)
    ]
    _add_sibling_call(records, ordinal=30)
    session = parse_session_bytes(b"\n".join(json.dumps(row).encode() for row in records))
    decision = enumerate_decisions(session)[-1]
    evidence = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "native",
    ).load()
    nodes = evidence.context.nodes
    fixed, owners = evidence.removal_domain()
    assert fixed == {nodes[1].id, nodes[12].id}
    catalog = discovery_catalog(evidence, profile[2].configuration, fixed, owners)
    assert catalog == (nodes[3].id,)
    proposal = next_proposal(catalog, ())
    assert proposal is not None
    assert proposal.closure(evidence.context, owners) == {node.id for node in nodes[3:8]}


def test_catalog_excludes_indirect_fixed_and_protected_removals(profile: Inputs) -> None:
    evidence = toy(dependencies={2: (0,), 4: (1,)}, protected=(2,))
    fixed, owners = evidence.removal_domain()
    assert discovery_catalog(evidence, profile[2].configuration, fixed, owners) == ("node-3",)


def test_sparse_catalog_charges_only_visited_pairs(profile: Inputs) -> None:
    pairs = 600
    evidence = toy(
        texts=("record",) * (2 * pairs) + ("editable", "task"),
        dependencies={i + pairs: (i,) for i in range(pairs)},
        protected=tuple(range(pairs, 2 * pairs)),
    )
    assert discovery_catalog(evidence, profile[2].configuration, *evidence.removal_domain()) == (
        f"node-{2 * pairs}",
    )


def test_catalog_charges_shared_edges_even_for_unsafe_removals(
    profile: Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Diamond, protected sink, unrelated editable node and fixed task.
    evidence = toy(
        texts=("A", "B", "C", "D", "E", "T"),
        dependencies={1: (0,), 2: (0,), 3: (1, 2)},
        protected=(3,),
    )
    fixed, owners = evidence.removal_domain()
    # A visits four nodes and four edges, B and C each cost three, E costs one.
    monkeypatch.setattr("ithrl.alternatives.preparation._MAX_CATALOG_WORK", 15)
    assert discovery_catalog(evidence, profile[2].configuration, fixed, owners) == ("node-4",)
    monkeypatch.setattr("ithrl.alternatives.preparation._MAX_CATALOG_WORK", 14)
    with pytest.raises(AlternativesError, match="catalog-work-limit"):
        discovery_catalog(evidence, profile[2].configuration, fixed, owners)


def test_catalog_keeps_prerequisites_of_a_frozen_edit(profile: Inputs) -> None:
    evidence = toy(texts=("A", "B\n\nDetail.", "C", "T"), dependencies={1: (0,)})
    field = next(item for item in evidence.text_sections() if item.context_id == "node-1")
    edit = field.removal((field.sections[0].id,))
    config = profile[2].configuration.model_copy(update={"background": TextMutation(edits=(edit,))})
    fixed, owners = evidence.removal_domain()
    assert discovery_catalog(evidence, config, fixed, owners) == ("node-2",)
    with pytest.raises(AlternativesError, match="fixed-input-change"):
        discovery_catalog(evidence, config, fixed | {edit.context_id}, owners)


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
    assert background.edits[0].context_id not in prepared.catalog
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


@pytest.mark.parametrize(("count", "width"), [(16_000, 5), (4_000, 240)], ids=["items", "bytes"])
def test_capacity_reserves_unsampled_proposals(profile: Inputs, count: int, width: int) -> None:
    # Each rejected proposal can retain both the request and its dependency closure.
    bound = profile[2]
    ids = tuple(str(i).zfill(width) for i in range(count))
    original = bound.original.model_copy(update={"retained_context_ids": ids})
    wide = bound.model_copy(update={"original": original, "catalog": ids[:-1]})
    with pytest.raises(AlternativesError, match="alternatives-evidence-capacity"):
        recorded_alternatives_cost(wide)

    limited = wide.configuration.model_copy(update={"max_proposals": 2})
    cost = recorded_alternatives_cost(wide.model_copy(update={"configuration": limited}))
    assert cost.maximum_attempts == bound.configuration.maximum_attempts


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
