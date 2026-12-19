"""Pure complete-domain enumeration preserves closures, exclusions and aliases."""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.ablation.contracts import (
    AblationConfiguration,
    AblationError,
    AblationProfile,
    AblationSlot,
)
from ithrl.ablation.preparation import (
    bind_ablation_profile,
    load_ablation_profile,
    validate_ablation_profile,
)
from ithrl.adapters import enumerate_decisions
from ithrl.adapters.registry import parse_session_bytes
from ithrl.behavior import FinalResponseTarget
from ithrl.case import CaptureFacts, CaseEvidence, CaseManifest, ProvenanceFacts, ReplayFacts
from ithrl.context import ContextGraph, ContextNode, JsonObject, JsonValue, content_digest
from ithrl.execution import ResourceLimits
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    SampledFamilyCollectionPlan,
    StructuralOracleConfig,
)
from ithrl.extraction import extract_decision
from ithrl.families.contracts import FamilyLimits
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.workflow import prepare_experiment
from native_support.codex import _tool_output_text_records as codex_records
from native_support.copilot import _tool_output_text_records as copilot_records


def toy(
    *,
    texts: tuple[str, ...] = ("A", "B", "C", "D", "T"),
    dependencies: dict[int, tuple[int, ...]] | None = None,
    protected: tuple[int, ...] = (),
) -> CaseEvidence:
    inputs: list[JsonValue] = [{"role": "user", "content": text} for text in texts]
    request: JsonObject = {
        "model": "fake-deterministic-v1",
        "input": inputs,
        "store": False,
    }
    return CaseEvidence(
        manifest=CaseManifest(
            adapter="synthetic",
            adapter_version="1",
            captured_at="2026-12-09T00:00:00+00:00",
            capture=CaptureFacts(request="provider-request", completeness="complete"),
            replay=ReplayFacts(state="self-contained", environment="local"),
            provenance=ProvenanceFacts(source="generated", trace_schema="generated-v1"),
        ),
        request=request,
        context=ContextGraph(
            nodes=tuple(
                ContextNode(
                    id=f"node-{i}",
                    kind="message",
                    path=f"/input/{i}",
                    mutable=True,
                    protected=i in protected,
                    depends_on=tuple(f"node-{j}" for j in (dependencies or {}).get(i, ())),
                    source="source/request.json",
                    digest=content_digest(value),
                )
                for i, value in enumerate(inputs)
            )
        ),
        default_experiment="",
    )


def bind(
    evidence: CaseEvidence,
    tmp_path: Path,
    selection: ContextSelection | None = None,
    **kwargs: Any,
) -> AblationProfile:
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(text_equals="MATCH"),
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(required_markers=("A",), final_text="MATCH"),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    prepared = prepare_experiment(
        evidence,
        experiment=experiment,
        require_observed_match=False,
        resource_limits=ResourceLimits(max_wall_time_seconds=1),
    )
    configuration = AblationConfiguration(
        margin=0.2,
        alpha=0.05,
        original_samples=8,
        candidate_samples=20,
        neighbor_samples=8,
        seed=3,
        freshness_seconds=1000,
        limits=FamilyLimits(
            max_provider_calls=0, max_wall_time_seconds=1000, attempt_timeout_seconds=1
        ),
    )
    return bind_ablation_profile(
        evidence,
        case_path=tmp_path / "case",
        original_workspace=None,
        experiment=experiment,
        execution_plan=prepared.execution_plan,
        configuration=configuration,
        selection=selection or ContextSelection(),
        **kwargs,
    )


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("continuation", [False, True])
def test_native_ablation_keeps_the_request_across_tool_continuations(
    tmp_path: Path, harness: str, continuation: bool
) -> None:
    if harness == "codex":
        records = codex_records("Diagnostic evidence")
        request, result, follow_up = 3, 8, 9
    else:
        records = copilot_records("Diagnostic evidence", "final-response")
        request, result, follow_up = 1, 5, 7
    if continuation:
        del records[follow_up]
    session = parse_session_bytes(b"\n".join(json.dumps(row).encode() for row in records))
    decision = enumerate_decisions(session)[-1]
    evidence = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    ).load()
    nodes = evidence.context.nodes
    expected = {nodes[request].id, nodes[result].id} if continuation else {nodes[follow_up].id}
    fixed, owners = evidence.removal_domain()
    assert fixed == expected
    if harness == "copilot":
        group = {n.id for n in nodes[3:6]}
        for root in group:
            assert evidence.context.dependency_closure([root], removal_owners=owners) == group
    else:
        assert owners == {}


def test_pure_preparation_never_dispatches_or_constructs_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("external operation")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    evidence = toy()
    before = evidence.digest, evidence.request, evidence.context
    profile = bind(evidence, tmp_path)
    assert tuple(root.context_id for root in profile.roots) == tuple(
        node.id for node in evidence.context.nodes
    )
    assert len(profile.neighbors) == 4
    assert profile.roots[-1].exclusion == "closure-reaches-fixed-input"
    assert profile.selection_status == "unconfirmed"
    assert profile.selection_profile_compatible is None
    validate_ablation_profile(evidence, profile)
    assert before == (evidence.digest, evidence.request, evidence.context)


def test_duplicate_delivered_neighbors_keep_each_distinct_removal_mapping(tmp_path: Path) -> None:
    evidence = toy(texts=("A", "A", "T"))
    profile = bind(evidence, tmp_path)
    assert len(profile.neighbors) == 1
    assert [root.neighbor_slot for root in profile.roots[:2]] == ["neighbor-1", "neighbor-1"]
    assert profile.roots[0].removed_context_ids == ("node-0",)
    assert profile.roots[1].removed_context_ids == ("node-1",)
    assert (
        profile.roots[0].incremental_removed_context_ids
        != profile.roots[1].incremental_removed_context_ids
    )


def test_generated_dependency_graphs_match_independent_closure_and_exclusion_reference(
    tmp_path: Path,
) -> None:
    for seed in range(24):
        mask = seed * 173 % 1024
        dependencies = {
            i: tuple(j for j in range(i) if mask >> (i * (i - 1) // 2 + j) & 1) for i in range(5)
        }
        protected = (3,) if seed % 2 else ()
        evidence = toy(dependencies=dependencies, protected=protected)
        expected = {}
        for root in range(5):
            closure = {root}
            while True:
                expanded = closure | {
                    i for i, parents in dependencies.items() if set(parents) & closure
                }
                if expanded == closure:
                    break
                closure = expanded
            if root in protected:
                expected[root] = ("protected-or-immutable", None)
            elif set(protected) & closure:
                expected[root] = ("closure-reaches-protected-or-immutable", None)
            elif 4 in closure:
                expected[root] = ("closure-reaches-fixed-input", None)
            else:
                expected[root] = (None, tuple(f"node-{i}" for i in range(5) if i in closure))
        if all(disposition is not None for disposition, _ in expected.values()):
            with pytest.raises(AblationError, match="ablation-empty-neighborhood"):
                bind(evidence, tmp_path)
            continue
        profile = bind(evidence, tmp_path)
        assert len(profile.roots) == 5
        for index, root in enumerate(profile.roots):
            exclusion, removal = expected[index]
            assert root.exclusion == exclusion
            if removal is not None:
                assert root.removed_context_ids == removal


def test_frozen_paragraph_and_fixed_input_remain_exact(tmp_path: Path) -> None:
    evidence = toy(texts=("A", "KEEP\n\nDROP", "T"))
    catalog = next(
        section for section in evidence.text_sections() if section.context_id == "node-1"
    )
    mutation = TextMutation(edits=(catalog.removal((catalog.sections[1].id,)),))
    profile = bind(evidence, tmp_path, ContextSelection(mutation=mutation))
    assert len(profile.neighbors) == 1
    assert profile.roots[1].exclusion == "closure-reaches-frozen-edit"
    assert all(neighbor.candidate.mutation == mutation for neighbor in profile.neighbors)
    assert profile.original.mutation.is_empty
    with pytest.raises(AblationError, match="ablation-fixed-input-change"):
        bind(evidence, tmp_path, ContextSelection(removed_context_ids=("node-2",)))


@pytest.mark.parametrize(
    "status",
    ["not-run", "confirmed-preserving", "failed", "loses", "inconclusive", "incomplete", "refused"],
)
@pytest.mark.parametrize("compatible", [False, True])
def test_historical_disposition_is_reported_without_new_confirmation_credit(
    tmp_path: Path, status: str, compatible: bool
) -> None:
    profile = bind(
        toy(), tmp_path, selection_status=status, selection_profile_compatible=compatible
    )
    assert profile.selection_status == status
    assert profile.selected_from_result
    assert profile.selection_profile_compatible is compatible


def test_empty_and_oversized_families_refuse_without_truncating(tmp_path: Path) -> None:
    with pytest.raises(AblationError, match="ablation-empty-neighborhood"):
        bind(
            toy(),
            tmp_path,
            ContextSelection(removed_context_ids=("node-0", "node-1", "node-2", "node-3")),
        )
    with pytest.raises(AblationError, match="ablation-neighbor-limit"):
        bind(toy(texts=tuple(str(i) for i in range(11))), tmp_path)


def test_unchanged_materialization_refuses_before_duplicate_aliasing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "ithrl.ablation.preparation.recorded_candidate_materialization", lambda *args: "a" * 64
    )
    with pytest.raises(AblationError, match="ablation-unchanged-neighbor"):
        bind(toy(), tmp_path)


@pytest.mark.parametrize("constant", ["MAX_PREPARATION_WORK", "MAX_ABLATION_BYTES"])
def test_examined_work_and_serialized_roots_are_bounded_during_enumeration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, constant: str
) -> None:
    monkeypatch.setattr("ithrl.ablation.preparation." + constant, 1)
    with pytest.raises(AblationError, match=r"ablation-(preparation-work-limit|evidence-capacity)"):
        bind(toy(), tmp_path)


def test_private_profile_rejects_duplicate_keys_and_public_permissions(tmp_path: Path) -> None:
    profile = bind(toy(), tmp_path)
    path = tmp_path / "profile.json"
    path.write_text(profile.model_dump_json())
    path.chmod(0o600)
    assert load_ablation_profile(path) == profile
    path.write_text(
        profile.model_dump_json().replace(
            '"schema_version":1', '"schema_version":2,"schema_version":1', 1
        )
    )
    with pytest.raises(AblationError, match="ablation-profile-invalid"):
        load_ablation_profile(path)
    path.write_text(profile.model_dump_json())
    path.chmod(0o644)
    with pytest.raises(AblationError, match="ablation-profile-invalid"):
        load_ablation_profile(path)


def test_slot_extension_does_not_allow_interaction_reference_on_ablation(tmp_path: Path) -> None:
    profile = bind(toy(), tmp_path)
    from ithrl.ablation.contracts import ablation_collection_plan

    plan = ablation_collection_plan(profile, "a" * 64, "preservation")
    with pytest.raises(ValidationError):
        SampledFamilyCollectionPlan.model_validate(
            {**plan.model_dump(), "reference": ContextSelection()}
        )


def test_source_bytes_and_dependency_edges_are_charged_before_reconstruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation
    from ithrl.context import canonical_json_bytes

    evidence = toy(texts=("A", "A", "T"), dependencies={1: (0,)})
    materialize = preparation.recorded_candidate_materialization
    dispatched = []

    def recorded(*args: Any) -> str:
        dispatched.append(args[-1])
        return materialize(*args)

    monkeypatch.setattr(preparation, "recorded_candidate_materialization", recorded)
    profile = bind(evidence, tmp_path)
    request_bytes = len(canonical_json_bytes(evidence.request))
    # Selection equals the original. Only the two removals need further reconstruction.
    # The fixed input still incurs its closure examination before being excluded.
    assert len(dispatched) == 3
    assert profile.examined_materialization_bytes == 3 * request_bytes
    assert profile.examined_work == 7 * (3 + 1)
    dispatched.clear()
    monkeypatch.setattr(preparation, "MAX_PREPARATION_BYTES", 2 * request_bytes)
    with pytest.raises(AblationError, match="ablation-preparation-byte-limit"):
        bind(evidence, tmp_path)
    assert len(dispatched) == 2


def test_expanded_evidence_structure_is_reserved_before_profile_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation

    # The profile itself fits this budget; its complete parent, child plans and
    # future observations do not. This exercises the expansion, not byte size.
    profile = bind(toy(), tmp_path)
    from ithrl.context import validate_json_limits

    own_items = validate_json_limits(profile.model_dump(mode="json"))
    monkeypatch.setattr(preparation, "MAX_JSON_ITEMS", own_items + 1)
    with pytest.raises(AblationError, match="ablation-evidence-structure-capacity"):
        preparation.recorded_ablation_cost(profile)


def test_many_aliases_with_large_existing_removal_refuse_during_enumeration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation

    evidence = toy(texts=("A",) * 9999 + ("T",))
    selection = ContextSelection(removed_context_ids=tuple(f"node-{i}" for i in range(9900)))
    examined = 0

    def materialized(*args: Any) -> str:
        nonlocal examined
        examined += 1
        return content_digest(len(args[-1].removed_context_ids))

    monkeypatch.setattr(preparation, "recorded_candidate_materialization", materialized)
    with pytest.raises(AblationError, match="ablation-preparation-work-limit"):
        bind(evidence, tmp_path, selection)
    assert 2 < examined < 100


def test_observation_structure_reservation_covers_maximal_nongraded_shape() -> None:
    from datetime import UTC, datetime

    from ithrl.ablation.preparation import _OBSERVATION_STRUCTURE_ALLOWANCE
    from ithrl.context import validate_json_limits
    from ithrl.observations import (
        Observation,
        ObservationArm,
        ObservationOutcome,
        ObservationRole,
        SamplingAttempt,
    )
    from ithrl.run_state import SamplingObservationReference
    from ithrl.runner import (
        NativeOutputReference,
        ProviderAcceptanceState,
        RunAccounting,
        TokenUsage,
    )
    from ithrl.runner.evidence import AttemptEvidence

    attempt = AttemptEvidence(
        attempt_id="attempt-" + "0" * 32,
        attempt_digest="0" * 64,
        termination_reason="failed",
        provider_acceptance_state=ProviderAcceptanceState.UNKNOWN,
        reason_code="inference-failed",
        provider_calls_possible=1,
        effective_policy_digest="0" * 64,
        model_requested="requested",
        model_returned="returned",
        provider="provider",
        endpoint="https://example.invalid",
        service_tier="tier",
        usage=TokenUsage(input_tokens=1, output_tokens=1, cached_input_tokens=1),
        accounting=RunAccounting(provider_calls_started=1, provider_calls_completed=1),
        native_output=NativeOutputReference(
            artifact_id="output", sha256="0" * 64, media_type="application/json", size_bytes=1
        ),
    )
    observation = Observation(
        observation_id="id",
        recorded_at=datetime(2000, 1, 1, tzinfo=UTC),
        case_digest="0" * 64,
        candidate_digest="0" * 64,
        experiment_digest="0" * 64,
        runner_fingerprint="0" * 64,
        execution_plan_digest="0" * 64,
        target_digest="0" * 64,
        algorithm_digest="0" * 64,
        role=ObservationRole.CALIBRATION,
        arm=ObservationArm.BASELINE,
        attempt=1,
        outcome=ObservationOutcome.RUNNER_ERROR,
        error_category="contract",
        attempt_evidence=attempt,
    )
    sampled = SamplingAttempt(
        schedule_position=0, observation=observation, independence_evidence_digest="0" * 64
    )
    reference = SamplingObservationReference(
        observation_id="id",
        attempt_id=attempt.attempt_id,
        attempt_digest=attempt.attempt_digest,
        schedule_position=0,
        independence_evidence_digest="0" * 64,
    )
    # The envelope stores the full sampled observation once and its child-state
    # reference once. Every optional nongraded nested object is populated above.
    assert (
        validate_json_limits(
            {
                "attempt": sampled.model_dump(mode="json"),
                "reference": reference.model_dump(mode="json"),
            }
        )
        < _OBSERVATION_STRUCTURE_ALLOWANCE
    )


@pytest.mark.parametrize(
    ("slot", "seed", "expected_seed", "expected_schedule"),
    [
        (
            "preservation",
            0,
            14437474729963641756,
            ("baseline", "candidate", "candidate", "baseline", "baseline", "candidate"),
        ),
        (
            "neighbor-1",
            42,
            2157232677373598663,
            ("baseline", "candidate", "baseline", "candidate", "baseline", "candidate"),
        ),
        (
            "neighbor-8",
            2**63,
            11799835158662664566,
            ("baseline", "candidate", "candidate", "baseline", "candidate", "baseline"),
        ),
    ],
)
def test_calibration_identity_keeps_reproducible_seeds_and_schedules(
    slot: AblationSlot, seed: int, expected_seed: int, expected_schedule: tuple[str, ...]
) -> None:
    from ithrl.ablation.contracts import ablation_calibration_identity
    from ithrl.observations import sampling_schedule

    # Frozen ablation run identities use the unchanged canonical hash and shuffle.
    block_id, schedule_seed = ablation_calibration_identity(
        run_id="abl-" + "1" * 32 + "-" + slot, slot=slot, seed=seed
    )
    assert block_id == "calibration-" + slot
    assert schedule_seed == expected_seed
    assert sampling_schedule(3, 3, schedule_seed) == expected_schedule


@pytest.mark.parametrize(
    ("settings", "limit_settings", "code"),
    [
        ({"candidate_samples": 1}, {}, "ablation-confirmation-unattainable"),
        ({}, {"max_wall_time_seconds": 100}, "ablation-time-budget-insufficient"),
        ({"freshness_seconds": 1}, {}, "ablation-confirmation-freshness-insufficient"),
    ],
)
def test_recorded_cost_refuses_unfunded_or_unattainable_complete_family(
    tmp_path: Path, settings: dict[str, Any], limit_settings: dict[str, Any], code: str
) -> None:
    from ithrl.ablation.preparation import recorded_ablation_cost

    profile = bind(toy(), tmp_path)
    limits = FamilyLimits.model_validate(
        {**profile.configuration.limits.model_dump(), **limit_settings}
    )
    config = AblationConfiguration.model_validate(
        {**profile.configuration.model_dump(), **settings, "limits": limits}
    )
    changed = AblationProfile.model_validate({**profile.model_dump(), "configuration": config})
    with pytest.raises(AblationError, match=code):
        recorded_ablation_cost(changed)


def test_recorded_cost_counts_all_attempts_and_future_pacing(tmp_path: Path) -> None:
    from ithrl.ablation.preparation import recorded_ablation_cost

    profile = bind(toy(), tmp_path)
    limits = FamilyLimits.model_validate(
        {**profile.configuration.limits.model_dump(), "inter_attempt_delay_seconds": 2}
    )
    config = AblationConfiguration.model_validate(
        {**profile.configuration.model_dump(), "limits": limits}
    )
    changed = AblationProfile.model_validate({**profile.model_dump(), "configuration": config})
    cost = recorded_ablation_cost(changed)
    expected = 5 * 6 + 8 + 20 + 4 * (8 + 8)
    assert cost.maximum_attempts == expected
    assert cost.maximum_provider_calls == 0
    assert cost.maximum_runner_seconds == expected
    assert cost.maximum_pacing_seconds == 2 * (expected - 1)


def test_expanded_metadata_and_observation_bytes_refuse_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation

    profile = bind(toy(), tmp_path)
    monkeypatch.setattr(preparation, "MAX_ABLATION_BYTES", profile.maximum_attempts * 65536)
    with pytest.raises(AblationError, match="ablation-evidence-capacity"):
        preparation.recorded_ablation_cost(profile)
    assert not profile.case_path.exists()


def test_structural_overflow_and_private_materializer_diagnostics_are_content_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation
    from ithrl.context import validate_json_limits

    evidence = toy()
    profile = bind(evidence, tmp_path)
    monkeypatch.setattr(
        preparation,
        "validate_json_limits",
        lambda value: validate_json_limits(value, max_items=100),
    )
    with pytest.raises(AblationError, match="ablation-evidence-structure-capacity"):
        preparation.recorded_ablation_cost(profile)
    monkeypatch.setattr(preparation, "validate_json_limits", validate_json_limits)

    def unsupported(*args: object) -> str:
        raise ValueError("PRIVATE_NATIVE_CONTENT")

    monkeypatch.setattr(preparation, "recorded_candidate_materialization", unsupported)
    with pytest.raises(AblationError, match="ablation-unsupported-reconstruction") as refused:
        bind(evidence, tmp_path)
    assert "PRIVATE_NATIVE_CONTENT" not in str(refused.value)
    assert refused.value.__cause__ is None


def test_root_structure_and_source_bound_counter_are_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ithrl.ablation.preparation as preparation

    evidence = toy()
    profile = bind(evidence, tmp_path)
    changed = AblationProfile.model_validate(
        {**profile.model_dump(), "examined_work": profile.examined_work + 1}
    )
    with pytest.raises(AblationError, match="ablation-profile-source-mismatch"):
        validate_ablation_profile(evidence, changed)
    monkeypatch.setattr(preparation, "MAX_JSON_ITEMS", 1)
    with pytest.raises(AblationError, match="ablation-evidence-structure-capacity"):
        bind(evidence, tmp_path)


def test_unsupported_background_and_unknown_source_selection_refuse(tmp_path: Path) -> None:
    evidence = toy(texts=("A\n\nB", "C\n\nD", "T"))
    from ithrl.tool_output_text import ToolOutputTextSpanRemoval

    mutation = TextMutation(
        edits=(
            ToolOutputTextSpanRemoval(
                context_id="node-0",
                field_id="tool-output-text-" + "0" * 64,
                original_text_digest=content_digest("A\n\nB"),
                start=0,
                end=1,
                removed_text_digest=content_digest("A"),
            ),
        )
    )
    with pytest.raises(AblationError, match="ablation-background-unsupported"):
        bind(evidence, tmp_path, ContextSelection(mutation=mutation))
    with pytest.raises(AblationError, match="ablation-preparation-contract-mismatch"):
        bind(evidence, tmp_path, ContextSelection(removed_context_ids=("unknown-private-source",)))


def test_nonsampled_and_graded_profiles_refuse_before_grading_inputs(tmp_path: Path) -> None:
    from functools import partial

    from ithrl.experiment import DeterministicPhase, ExperimentDefinition
    from ithrl.grading.contracts import PatchGradingConfig

    evidence = toy()
    profile = bind(evidence, tmp_path)
    prepare = partial(
        bind_ablation_profile,
        evidence,
        case_path=profile.case_path,
        original_workspace=None,
        execution_plan=profile.execution_plan,
        configuration=profile.configuration,
        selection=ContextSelection(),
    )
    experiment = ExperimentDefinition(
        target=profile.experiment.target,
        oracle=profile.experiment.oracle,
        runner=FakeRunnerConfig(required_markers=("A",), final_text="MATCH"),
        calibration=DeterministicPhase(role="calibration"),
        search=DeterministicPhase(role="search"),
        confirmation=DeterministicPhase(role="confirmation"),
    )
    with pytest.raises(AblationError, match="ablation-sampled-profile-required"):
        prepare(experiment=experiment)
    grading = PatchGradingConfig(
        bundle_path=str(tmp_path / "missing-bundle"),
        bundle_digest="a" * 64,
        environment_path=str(tmp_path / "missing-environment"),
        environment_digest="b" * 64,
    )
    graded = SampledExperimentDefinition(
        target=FinalResponseTarget(),
        oracle=profile.experiment.oracle,
        runner=profile.experiment.runner,
        calibration=profile.experiment.calibration,
        grading=grading,
    )
    with pytest.raises(AblationError, match="ablation-grading-unsupported"):
        prepare(experiment=graded)
    assert not (tmp_path / "missing-bundle").exists()
    assert not (tmp_path / "missing-environment").exists()
