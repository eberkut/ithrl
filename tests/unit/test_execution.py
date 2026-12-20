from __future__ import annotations

import gc
import weakref
from pathlib import Path
from typing import Any

import pytest
from pydantic import Field, ValidationError

import ithrl.execution as execution_module
from ithrl.behavior import ShellActionTarget
from ithrl.context import content_digest
from ithrl.execution import (
    CapabilityProfile,
    ExecutionPlanMetadata,
    PreflightIssue,
    PreflightReport,
    ResourceLimits,
    SafetyPolicy,
    SafetyPolicyDeclarations,
    calibration_budget_bounds,
    resolve_execution_plan,
)
from ithrl.experiment import (
    DeterministicPhase,
    ExperimentDefinition,
    FakeRunnerConfig,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    StructuralOracleConfig,
    UnavailableRunnerConfig,
)
from ithrl.synthetic import extract_inference

FIXTURE = Path(__file__).parents[1] / "fixtures/synthetic-trace.json"


def test_execution_package_preserves_public_contract() -> None:
    assert {
        "CapabilityProfile",
        "PreflightIssue",
        "ResolvedExecutionPlan",
        "ResourceLimits",
        "SafetyPolicy",
        "resolve_execution_plan",
    } <= set(execution_module.__all__)


def _shell_experiment() -> ExperimentDefinition:
    return ExperimentDefinition(
        target=ShellActionTarget(tool_name_equals="bash", command_equals="pwd"),
        oracle=StructuralOracleConfig(protected_context_ids=("ctx-tool-bash",)),
        runner=FakeRunnerConfig(
            required_markers=("A", "C"),
            tool_name="bash",
            command="pwd",
        ),
        calibration=DeterministicPhase(role="calibration"),
        search=DeterministicPhase(role="search"),
        confirmation=DeterministicPhase(role="confirmation"),
    )


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (
            {"provider_transport": "allowed", "allowed_provider": "fixture"},
            "requires a provider and endpoint",
        ),
        (
            {
                "provider_transport": "forbidden",
                "allowed_provider": "fixture",
                "allowed_endpoint": "https://provider.invalid",
            },
            "requires allowed provider transport",
        ),
    ],
)
def test_provider_destination_and_transport_permission_must_agree(
    values: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        SafetyPolicy.model_validate(values)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"action_execution": "possible", "action_denial": "enforced"}, "enforced action denial"),
        ({"runtime_harness_version": "1"}, "requires harness"),
        ({"provider_transport": "required"}, "at least one provider call"),
        (
            {"provider_transport": "required", "provider_calls_per_attempt": 1},
            "known provider and endpoint",
        ),
        ({"supported_targets": ("shell-action", "shell-action")}, "must not contain duplicates"),
    ],
)
def test_capability_cannot_advertise_contradictory_native_safety_guarantees(
    values: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        CapabilityProfile.model_validate(
            {**CapabilityProfile.deterministic_fake().model_dump(), **values}
        )


def _evidence(tmp_path: Path):
    return extract_inference(
        FIXTURE,
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    ).load()


def test_unavailable_runner_refuses_before_resolving_an_execution_plan(tmp_path: Path) -> None:
    experiment = _shell_experiment()
    experiment = ExperimentDefinition.model_validate(
        {**experiment.model_dump(), "runner": UnavailableRunnerConfig(harness="fixture")}
    )
    report = resolve_execution_plan(
        CapabilityProfile.deterministic_fake(),
        experiment,
        evidence=_evidence(tmp_path),
        runner_fingerprint="unavailable",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )
    assert not report.ready
    assert report.plan is None
    assert [issue.code for issue in report.issues] == ["runner-unavailable"]


@pytest.mark.parametrize("native_config", [False, True])
def test_sampled_preflight_refuses_incompatible_deterministic_profiles(
    tmp_path: Path, native_config: bool
) -> None:
    capability = CapabilityProfile.model_validate(
        {**CapabilityProfile.deterministic_fake().model_dump(), "runner_type": "codex"}
    )
    base = _shell_experiment()
    assert isinstance(base.runner, FakeRunnerConfig)
    experiment = SampledExperimentDefinition(
        target=base.target,
        oracle=base.oracle,
        runner=(
            NativeRunnerConfig(type="codex", required_capability_digest=capability.digest)
            if native_config
            else base.runner
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    arguments: dict[str, Any] = {
        "evidence": _evidence(tmp_path),
        "runner_fingerprint": "incompatible-profile",
        "safety_policy": SafetyPolicy.credential_free(),
        "resource_limits": ResourceLimits.credential_free(),
    }
    if native_config:
        report = resolve_execution_plan(capability, experiment, **arguments)
        assert not report.ready
        assert report.plan is None
        assert [issue.code for issue in report.issues] == ["sampled-runner-required"]
    else:
        with pytest.raises(TypeError, match="native or credential-free fake runner"):
            resolve_execution_plan(capability, experiment, **arguments)


@pytest.mark.parametrize("provider", [None, "synthetic-provider"])
@pytest.mark.parametrize("model", [None, "prospective-model"])
def test_synthetic_runner_type_does_not_enable_native_codex_replay(
    tmp_path: Path, provider: str | None, model: str | None
) -> None:
    evidence = _evidence(tmp_path)
    source_digest = evidence.digest
    capability = CapabilityProfile.deterministic_fake().model_copy(
        update={
            "runner_type": "codex",
            "deterministic": False,
            "provider_transport": "required",
            "provider_calls_per_attempt": 1,
            "provider": "synthetic-provider",
            "endpoint": "https://example.invalid",
            "protected_state_enforcement": "preventive",
        }
    )
    original = _shell_experiment()
    experiment = SampledExperimentDefinition(
        target=original.target,
        oracle=original.oracle,
        runner=NativeRunnerConfig(
            type="codex",
            required_capability_digest=capability.digest,
            provider=provider,
            model=model,
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="synthetic-collector",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(max_provider_calls=1),
    )
    assert report.ready, report.issues
    assert report.plan is not None
    assert report.plan.codex_replay is None
    assert report.plan.model_requested == (model or evidence.manifest.model_requested)
    assert not report.plan.inspection_metadata.reasoning_omitted
    assert evidence.digest == source_digest


@pytest.mark.parametrize("provider", [None, "different-provider"])
def test_registry_checks_explicit_provider_without_inferring_a_source_override(
    tmp_path: Path, provider: str | None
) -> None:
    from native_support import codex, copilot

    _, evidence = codex._case(tmp_path)
    capability = copilot._capability("final-response").model_copy(
        update={
            "runner_type": "codex",
            "harness": "codex",
            "source_schema": "codex-rollout-jsonl",
            "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
        }
    )
    assert capability.provider != evidence.manifest.provider
    source = ExperimentDefinition.from_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=source.target,
        oracle=source.oracle,
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=capability.digest, provider=provider
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="registry-owned-provider",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(max_provider_calls=1),
    )
    if provider is None:
        assert report.ready, report.issues
        assert report.plan is not None
        assert report.plan.codex_replay is None
    else:
        assert not report.ready
        assert [issue.code for issue in report.issues] == ["runner-evidence-mismatch"]


def test_fake_capability_resolves_bounded_credential_free_plan(tmp_path: Path) -> None:
    experiment = _shell_experiment()
    capability = CapabilityProfile.deterministic_fake()
    policy = SafetyPolicy.credential_free()
    limits = ResourceLimits.credential_free()

    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=_evidence(tmp_path),
        runner_fingerprint="fake-v1:A,C:bash:pwd",
        safety_policy=policy,
        resource_limits=limits,
    )

    assert report.ready
    assert report.issues == ()
    assert report.network_calls_started == 0
    assert report.provider_calls_started == 0
    assert report.actions_executed == 0
    assert report.plan is not None
    assert report.plan.candidate_materialization == "exact-request"
    assert report.plan.capability.supported_context_operations == (
        "dependency-closed-removal",
        "append-text",
        "remove-text-sections",
    )
    assert report.plan.capability.reconstruction_method == "exact-request-json-pointer-v1"
    assert report.plan.capability.provider_transport == "forbidden"
    assert report.plan.capability.provider_calls_per_attempt == 0
    assert report.plan.capability.tool_network_access == "forbidden"
    assert report.plan.capability.action_execution == "denied"
    assert report.plan.capability.source_store_effect == "unchanged"
    assert report.plan.capability.original_workspace_effect == "unchanged"
    assert report.plan.capability.cancellation_grace_seconds == 0
    assert report.plan.target_digest == experiment.target.digest
    assert report.plan.experiment_digest == experiment.digest
    assert report.plan.capability == capability
    assert report.plan.safety_policy == policy
    assert report.plan.resource_limits == limits
    assert len(report.plan.digest) == 64


def test_capability_requires_explicit_state_limit_and_process_cancellation_facts() -> None:
    payload = CapabilityProfile.deterministic_fake().model_dump(mode="python")

    with pytest.raises(ValueError, match="limit enforcement"):
        CapabilityProfile.model_validate({**payload, "disposable_state_effect": "writes"})
    with pytest.raises(ValueError, match="cancellation grace"):
        CapabilityProfile.model_validate({**payload, "process_containment": "process-group"})


def test_inspection_metadata_binds_private_plan_and_readable_declarations(tmp_path: Path) -> None:
    plan = resolve_execution_plan(
        CapabilityProfile.deterministic_fake(),
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="PRIVATE_RUNTIME_IDENTITY",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    ).plan
    assert plan is not None
    metadata = plan.inspection_metadata
    assert metadata.plan_content_digest == content_digest(plan.model_dump(mode="json"))
    assert metadata.digest == plan.digest
    assert metadata.reconstruction_method == plan.capability.reconstruction_method
    assert metadata.declared_policy == plan.safety_policy.declarations
    assert metadata.resource_limits == plan.resource_limits
    assert ExecutionPlanMetadata.model_validate_json(metadata.model_dump_json()) == metadata
    assert len(metadata.model_dump_json().encode()) < 4096
    assert "PRIVATE_RUNTIME_IDENTITY" not in metadata.model_dump_json()
    changed = plan.model_copy(update={"runner_fingerprint": "ANOTHER_PRIVATE_RUNTIME"})
    assert changed.inspection_metadata.model_dump(exclude={"plan_content_digest"}) == (
        metadata.model_dump(exclude={"plan_content_digest"})
    )
    assert changed.digest != plan.digest
    assert metadata.model_copy(update={"reconstruction_method": "altered-v1"}).digest != plan.digest
    copied = plan.model_copy(
        update={
            "capability": plan.capability.model_copy(
                update={"supported_targets": list(plan.capability.supported_targets)}
            )
        }
    )
    with pytest.warns(UserWarning, match="PydanticSerializationUnexpectedValue"):
        assert copied.digest == plan.digest


@pytest.mark.parametrize(
    ("contract", "changes"),
    [
        (CapabilityProfile.deterministic_fake(), {"runner_version": "2"}),
        (
            SafetyPolicy(
                provider_transport="allowed",
                allowed_provider="fixture",
                allowed_endpoint="https://example.invalid/first",
            ),
            {"allowed_endpoint": "https://example.invalid/second"},
        ),
        (ResourceLimits(), {"max_wall_time_seconds": 31}),
    ],
)
def test_execution_identities_follow_values_across_hydration_and_copy(
    contract: CapabilityProfile | SafetyPolicy | ResourceLimits, changes: dict[str, Any]
) -> None:
    original = contract.digest
    hydrated = type(contract).model_validate_json(contract.model_dump_json())
    assert hydrated.digest == original
    changed = hydrated.model_copy(update=changes)
    assert changed.digest == content_digest(changed.model_dump(mode="json"))
    assert changed.digest != original
    assert contract.digest == original


def test_execution_identity_distinguishes_unvalidated_equal_python_values() -> None:
    limits = ResourceLimits(max_provider_calls=1)
    original = limits.digest
    changed = limits.model_copy(update={"max_provider_calls": 1.0})
    assert changed == limits
    assert hash(changed) == hash(limits)
    with pytest.warns(UserWarning, match="PydanticSerializationUnexpectedValue"):
        assert changed.digest != original


def test_mutable_execution_subtype_digests_follow_its_current_values(tmp_path: Path) -> None:
    from ithrl.workflow import prepare_experiment

    class ExtendedLimits(ResourceLimits):
        annotations: dict[str, int]

    limits = ExtendedLimits(annotations={"fixture": 1})
    plan = prepare_experiment(_evidence(tmp_path), resource_limits=limits).execution_plan
    original = limits.digest
    assert original == content_digest(limits.model_dump(mode="json"))
    assert plan.inspection_metadata.plan_content_digest == content_digest(
        plan.model_dump(mode="json")
    )
    limits.annotations["fixture"] = 2
    assert limits.digest == content_digest(limits.model_dump(mode="json"))
    assert limits.digest != original


def test_large_execution_identities_do_not_enter_the_retained_working_set(tmp_path: Path) -> None:
    from ithrl.execution.contracts import _cached_contract_digest, _inspection_metadata
    from ithrl.workflow import prepare_experiment

    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(),
            "deviations": tuple(f"{index}:" + "x" * 500 for index in range(100)),
        }
    )
    plan = prepare_experiment(_evidence(tmp_path)).execution_plan.model_copy(
        update={"capability": capability}
    )
    digest_cache = _cached_contract_digest.cache_info()
    assert capability.digest == content_digest(capability.model_dump(mode="json"))
    assert _cached_contract_digest.cache_info() == digest_cache
    metadata_cache = _inspection_metadata.cache_info()
    assert plan.inspection_metadata.plan_content_digest == content_digest(
        plan.model_dump(mode="json")
    )
    assert _inspection_metadata.cache_info() == metadata_cache


def test_execution_caches_do_not_retain_hidden_subtype_data(tmp_path: Path) -> None:
    from ithrl.workflow import prepare_experiment

    class ExtendedLimits(ResourceLimits):
        private_payload: str = Field(exclude=True, repr=False)

    def compute() -> weakref.ReferenceType[ExtendedLimits]:
        limits = ExtendedLimits(private_payload="PRIVATE" * 10_000)
        plan = prepare_experiment(_evidence(tmp_path), resource_limits=limits).execution_plan
        assert "PRIVATE" not in plan.model_dump_json()
        assert plan.digest == plan.inspection_metadata.digest
        return weakref.ref(limits)

    reference = compute()
    gc.collect()
    assert reference() is None


def test_policy_declarations_do_not_retain_private_destination() -> None:
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider="PRIVATE_PROVIDER",
        allowed_endpoint="https://private.invalid/SECRET",
    )
    declarations = policy.declarations
    assert type(declarations) is SafetyPolicyDeclarations
    assert declarations.provider_transport == "allowed"
    assert "PRIVATE_PROVIDER" not in repr(declarations)
    assert "SECRET" not in declarations.model_dump_json()


def test_preflight_refuses_postcondition_only_protected_state_checks(tmp_path: Path) -> None:
    capability = CapabilityProfile.deterministic_fake().model_copy(
        update={"protected_state_enforcement": "postcondition"}
    )

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="postcondition-only",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert not report.ready
    assert {issue.code for issue in report.issues} == {"protected-state-enforcement-insufficient"}


def test_preflight_refuses_process_runner_without_preventive_isolation(tmp_path: Path) -> None:
    capability = CapabilityProfile.deterministic_fake().model_copy(
        update={
            "process_containment": "process-group",
            "cancellation_grace_seconds": 3,
        }
    )

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="process-without-isolation",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert not report.ready
    assert {issue.code for issue in report.issues} == {"protected-state-enforcement-insufficient"}


def test_preflight_accepts_process_runner_with_preventive_isolation(tmp_path: Path) -> None:
    capability = CapabilityProfile.deterministic_fake().model_copy(
        update={
            "process_containment": "process-group",
            "protected_state_enforcement": "preventive",
            "cancellation_grace_seconds": 3,
        }
    )

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="process-with-isolation",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert report.ready


def test_preflight_collects_every_incompatible_execution_fact(tmp_path: Path) -> None:
    capability = CapabilityProfile(
        runner_type="other",
        runner_version="1",
        harness="other-harness",
        source_schema="other-source-schema",
        deterministic=False,
        supported_capture_types=("logical-session",),
        supported_materializations=("source-backed",),
        supported_context_operations=("dependency-closed-removal",),
        reconstruction_method="incompatible-test-v1",
        supported_targets=("final-response",),
        provider_transport="required",
        provider_calls_per_attempt=1,
        tool_network_access="possible",
        action_visibility="unknown",
        action_denial="unverified",
        action_execution="possible",
        source_store_effect="may-change",
        original_workspace_effect="may-change",
        disposable_state_effect="writes",
        disposable_state_limit_enforcement="observed",
        supports_timeout=False,
        supports_cancellation=False,
        reports_usage=False,
        provider="other-provider",
        endpoint="https://provider.invalid/inference",
    )

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="other-v1",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert not report.ready
    assert report.plan is None
    assert {issue.code for issue in report.issues} == {
        "runner-type-mismatch",
        "runner-evidence-mismatch",
        "unsupported-capture",
        "unsupported-materialization",
        "unsupported-target",
        "sampled-execution-unsupported",
        "provider-transport-forbidden",
        "provider-call-limit-too-small",
        "provider-destination-mismatch",
        "tool-network-access-possible",
        "action-not-visible",
        "action-denial-unverified",
        "action-execution-possible",
        "source-store-may-change",
        "workspace-may-change",
        "timeout-unsupported",
        "cancellation-unsupported",
    }
    assert report.network_calls_started == 0
    assert report.provider_calls_started == 0
    assert report.actions_executed == 0


def test_preflight_accounts_for_allowed_provider_transport_separately(
    tmp_path: Path,
) -> None:
    capability = CapabilityProfile(
        runner_type="fake",
        runner_version="provider-test",
        deterministic=True,
        supported_capture_types=("provider-request",),
        supported_materializations=("exact-request",),
        supported_context_operations=("dependency-closed-removal",),
        reconstruction_method="provider-test-v1",
        supported_targets=("shell-action",),
        provider_transport="required",
        provider_calls_per_attempt=1,
        tool_network_access="forbidden",
        action_visibility="visible",
        action_denial="enforced",
        action_execution="denied",
        source_store_effect="unchanged",
        original_workspace_effect="unchanged",
        disposable_state_effect="writes",
        disposable_state_limit_enforcement="observed",
        supports_timeout=True,
        supports_cancellation=True,
        reports_usage=True,
        provider="test-provider",
        endpoint="https://provider.invalid/inference",
        deviations=("controlled test surface",),
    )

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="provider-test",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider="test-provider",
            allowed_endpoint="https://provider.invalid/inference",
        ),
        resource_limits=ResourceLimits(max_provider_calls=1),
    )

    assert report.ready
    assert report.plan is not None
    assert report.plan.capability.provider_transport == "required"
    assert report.plan.capability.provider_calls_per_attempt == 1
    assert report.plan.capability.tool_network_access == "forbidden"
    assert report.plan.capability.action_execution == "denied"
    assert report.plan.capability.disposable_state_effect == "writes"
    assert report.plan.capability.deviations == ("controlled test surface",)

    # Revalidate copies independently of preflight, including unchecked nested updates.
    plan = report.plan
    for changes, message in (
        (
            {"safety_policy": plan.safety_policy.model_copy(update={"allowed_provider": "other"})},
            "destination differs",
        ),
        (
            {"resource_limits": ResourceLimits(max_provider_calls=0)},
            "planned provider calls exceed",
        ),
        (
            {"capability": capability.model_copy(update={"provider_calls_per_attempt": 0})},
            "at least one planned call",
        ),
        (
            {"capability": capability.model_copy(update={"provider_transport": "forbidden"})},
            "cannot plan provider calls",
        ),
    ):
        with pytest.raises(ValidationError, match=message):
            type(plan).model_validate(plan.model_copy(update=changes))


def test_transport_permission_does_not_require_transport_use(tmp_path: Path) -> None:
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider="unused-provider",
        allowed_endpoint="https://provider.invalid/unused",
    )

    report = resolve_execution_plan(
        CapabilityProfile.deterministic_fake(),
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="fake-v1:A,C:bash:pwd",
        safety_policy=policy,
        resource_limits=ResourceLimits.credential_free(),
    )

    assert report.ready
    assert report.plan is not None
    assert report.plan.capability.provider_transport == "forbidden"
    assert report.plan.safety_policy == policy


def test_source_backed_capability_requires_native_format_identity() -> None:
    profile = CapabilityProfile.deterministic_fake().model_dump(mode="python")
    profile.update(
        supported_capture_types=("logical-session",),
        supported_materializations=("source-backed",),
        reconstruction_method="source-backed-test-v1",
    )

    with pytest.raises(
        ValidationError,
        match="source-backed materialization requires a harness and source schema",
    ):
        CapabilityProfile.model_validate(profile)


def test_preflight_refuses_sampled_runner_before_sampled_calibration_exists(
    tmp_path: Path,
) -> None:
    capability = CapabilityProfile.deterministic_fake().model_copy(update={"deterministic": False})

    report = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="sampled-test",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert not report.ready
    assert {issue.code for issue in report.issues} == {"sampled-execution-unsupported"}


def test_preflight_refuses_an_unenforceable_input_token_limit(tmp_path: Path) -> None:
    capability = CapabilityProfile.deterministic_fake()
    evidence = _evidence(tmp_path)
    limits = ResourceLimits(max_input_tokens=1000)
    refused = resolve_execution_plan(
        capability,
        _shell_experiment(),
        evidence=evidence,
        runner_fingerprint="fake-v1:A,C:bash:pwd",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=limits,
    )
    accepted = resolve_execution_plan(
        capability.model_copy(update={"input_token_limit_enforcement": "pre-dispatch"}),
        _shell_experiment(),
        evidence=evidence,
        runner_fingerprint="fake-with-token-limit",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=limits,
    )

    assert not refused.ready
    assert {issue.code for issue in refused.issues} == {"input-token-limit-unenforceable"}
    assert accepted.ready
    assert accepted.plan is not None
    assert accepted.plan.capability.input_token_limit_enforcement == "pre-dispatch"


def test_sampled_calibration_bounds_do_not_invent_an_input_token_limit() -> None:
    phase = SampledCalibrationPhase(required_valid=2, minimum_matches=1, max_attempts=3)
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(mode="python"),
            "deterministic": False,
            "provider_transport": "required",
            "provider_calls_per_attempt": 2,
            "provider": "fixture-provider",
            "endpoint": "https://provider.invalid",
            "cancellation_grace_seconds": 4,
        }
    )

    bounds = calibration_budget_bounds(
        phase, capability, ResourceLimits(max_provider_calls=2, max_wall_time_seconds=12)
    )

    assert bounds.attempts == 3
    assert bounds.provider_calls == 6
    assert bounds.input_tokens is None
    assert bounds.runner_seconds == 48


def test_sampled_calibration_bounds_require_enforceable_per_attempt_limits() -> None:
    phase = SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=2)
    capability = CapabilityProfile.model_validate(
        {
            **CapabilityProfile.deterministic_fake().model_dump(mode="python"),
            "deterministic": False,
            "provider_transport": "required",
            "provider_calls_per_attempt": 1,
            "provider": "fixture-provider",
            "endpoint": "https://provider.invalid",
        }
    )

    with pytest.raises(ValueError, match="provider-call limit"):
        calibration_budget_bounds(phase, capability, ResourceLimits())
    with pytest.raises(ValueError, match="input-token limit"):
        calibration_budget_bounds(
            phase, capability, ResourceLimits(max_provider_calls=1, max_input_tokens=100)
        )

    bounded = calibration_budget_bounds(
        phase,
        capability.model_copy(update={"input_token_limit_enforcement": "pre-dispatch"}),
        ResourceLimits(max_provider_calls=1, max_input_tokens=100),
    )
    assert bounded.input_tokens == 200


def test_preflight_requires_action_denial_for_final_response(tmp_path: Path) -> None:
    evidence = _evidence(tmp_path)
    experiment = ExperimentDefinition.from_toml(evidence.default_experiment)
    capability = CapabilityProfile.deterministic_fake().model_copy(
        update={"action_denial": "unverified"}
    )

    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="unverified-denial",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )

    assert not report.ready
    assert {issue.code for issue in report.issues} == {"action-denial-unverified"}


def test_preflight_report_rejects_inconsistent_outcomes() -> None:
    issue = PreflightIssue(code="unsupported-target", message="unsupported")

    with pytest.raises(ValidationError, match="ready preflight requires"):
        PreflightReport(ready=True, plan=None, issues=(issue,))
    with pytest.raises(ValidationError, match="failed preflight requires"):
        PreflightReport(ready=False, plan=None)


def test_capability_contract_is_strict_and_immutable() -> None:
    capability = CapabilityProfile.deterministic_fake()
    field = "deterministic"

    with pytest.raises(ValidationError, match="valid integer"):
        CapabilityProfile.model_validate(
            {**capability.model_dump(), "provider_calls_per_attempt": "0"}
        )
    with pytest.raises(ValidationError, match="frozen"):
        setattr(capability, field, False)


@pytest.mark.parametrize(
    ("plan_changes", "capability_changes", "message"),
    [
        ({"candidate_materialization": "source-backed"}, {}, "materialization"),
        ({}, {"provider_calls_per_attempt": 1}, "provider calls"),
        ({}, {"tool_network_access": "possible"}, "tool network"),
        ({}, {"action_denial": "unverified"}, "action denial"),
        ({}, {"source_store_effect": "may-change"}, "source session"),
        ({}, {"supports_timeout": False}, "timeout and cancellation"),
        (
            {"capture_type": "reconstructed", "candidate_materialization": "source-backed"},
            {},
            "capture type is not supported",
        ),
        ({}, {"supported_targets": ("final-response",)}, "target is not supported"),
        ({}, {"harness": "other-harness"}, "harness differs"),
        ({}, {"source_schema": "other-schema"}, "source schema differs"),
        (
            {},
            {"supported_context_operations": ("append-text",)},
            "dependency-closed context removal",
        ),
        ({}, {"action_visibility": "unknown"}, "keep the action visible"),
        ({}, {"original_workspace_effect": "may-change"}, "original workspace"),
        ({}, {"protected_state_enforcement": "postcondition"}, "cannot prevent"),
        (
            {},
            {"process_containment": "process-group", "cancellation_grace_seconds": 1},
            "preventive",
        ),
        ({"resource_limits": ResourceLimits(max_input_tokens=1)}, {}, "before provider dispatch"),
        (
            {"capture_type": "reconstructed", "candidate_materialization": "source-backed"},
            {"supported_capture_types": ("reconstructed",)},
            "materialization is not supported",
        ),
    ],
)
def test_resolved_plan_rejects_contradictory_execution_facts(
    tmp_path: Path,
    plan_changes: dict[str, object],
    capability_changes: dict[str, object],
    message: str,
) -> None:
    report = resolve_execution_plan(
        CapabilityProfile.deterministic_fake(),
        _shell_experiment(),
        evidence=_evidence(tmp_path),
        runner_fingerprint="fake-v1:A,C:bash:pwd",
        safety_policy=SafetyPolicy.credential_free(),
        resource_limits=ResourceLimits.credential_free(),
    )
    assert report.plan is not None
    payload = {**report.plan.model_dump(mode="python"), **plan_changes}
    payload["capability"] = {
        **report.plan.capability.model_dump(mode="python"),
        **capability_changes,
    }

    with pytest.raises(ValidationError, match=message):
        type(report.plan).model_validate(payload)
