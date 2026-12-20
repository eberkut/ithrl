"""Serialized alternative plans retain their frozen identities and lifecycle gates."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesError,
    AlternativesProfile,
    AlternativesState,
    FamilyChild,
    validate_alternatives_action,
)
from ithrl.alternatives.preparation import bind_alternatives_profile
from ithrl.context import content_digest
from ithrl.execution import ResourceLimits, SafetyPolicy, resolve_execution_plan
from ithrl.experiment import (
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from native_support import copilot
from unit.test_alternatives_results import _snapshot


@pytest.fixture(scope="module")
def frozen_state(tmp_path_factory: pytest.TempPathFactory) -> str:
    # Share only immutable serialized evidence, never an active case/store object.
    return _snapshot(tmp_path_factory.mktemp("contract-facts"), members=2).state.model_dump_json()


@pytest.fixture(scope="module")
def frozen_native_profile(tmp_path_factory: pytest.TempPathFactory, frozen_state: str) -> str:
    root = tmp_path_factory.mktemp("recorded-native-facts")
    _, workspace, evidence = copilot._case(root, "final-response", context_sensitive=True)
    capability = copilot._capability("final-response")
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(type="copilot", required_capability_digest=capability.digest),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    report = resolve_execution_plan(
        capability,
        experiment,
        evidence=evidence,
        runner_fingerprint="recorded-fixture-only",
        safety_policy=SafetyPolicy(
            provider_transport="allowed",
            allowed_provider=capability.provider,
            allowed_endpoint=capability.endpoint,
        ),
        resource_limits=ResourceLimits(max_provider_calls=1, max_wall_time_seconds=120),
    )
    assert report.ready
    assert report.plan is not None
    configuration = json.loads(frozen_state)["profile"]["configuration"]
    configuration["freshness_seconds"] = 86400
    configuration["limits"].update(
        max_provider_calls=200, max_wall_time_seconds=86400, attempt_timeout_seconds=120
    )
    config = AlternativesConfiguration.model_validate_json(json.dumps(configuration))
    protected = root / "protected"
    protected.mkdir(mode=0o700)
    return bind_alternatives_profile(
        evidence,
        case_path=workspace.root,
        original_workspace=protected,
        configuration=config,
        experiment=experiment,
        execution_plan=report.plan,
    ).model_dump_json()


@pytest.mark.parametrize("mismatch", ["workspace", "model", "provider", "reasoning_effort"])
def test_recorded_native_options_cannot_disagree_with_the_frozen_plan(
    frozen_native_profile: str, mismatch: str
) -> None:
    original = AlternativesProfile.model_validate_json(frozen_native_profile)
    assert original.execution_plan.capability.runner_type == "copilot"
    payload = json.loads(frozen_native_profile)
    if mismatch == "workspace":
        payload["original_workspace"] = None
    else:
        payload["experiment"]["runner"][mismatch] = "different"
        experiment = SampledExperimentDefinition.model_validate_json(
            json.dumps(payload["experiment"])
        )
        payload["execution_plan"]["experiment_digest"] = experiment.digest
        plan = type(original.execution_plan).model_validate_json(
            json.dumps(payload["execution_plan"])
        )
        payload["original"]["execution_plan_digest"] = plan.digest
    with pytest.raises(ValidationError, match="native settings differ from their recorded profile"):
        AlternativesProfile.model_validate_json(json.dumps(payload))


def _initial(source: str) -> dict[str, Any]:
    payload = json.loads(source)
    payload.update(
        phase="initial-calibration",
        initialized_children=[],
        selected=[],
        selected_at=None,
        members=[],
        confirmation_plans=[],
        confirmation_opened_at=None,
        calibration_review_digest=None,
        trials=[],
        active_proposal=None,
    )
    return payload


@pytest.mark.parametrize("version", [True, 1.0, "1", 0, 2])
@pytest.mark.parametrize("kind", ["configuration", "profile", "state"])
def test_persisted_schema_tags_require_exact_integer_one(
    frozen_state: str, version: Any, kind: str
) -> None:
    state = json.loads(frozen_state)
    model, payload = (
        (AlternativesConfiguration, state["profile"]["configuration"])
        if kind == "configuration"
        else (AlternativesProfile, state["profile"])
        if kind == "profile"
        else (AlternativesState, state)
    )
    assert model.model_validate_json(json.dumps(payload)).schema_version == 1
    payload["schema_version"] = version
    with pytest.raises(ValidationError, match="schema_version must be integer 1"):
        model.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("field", ["case_path", "original_workspace"])
@pytest.mark.parametrize("path", ["relative", "/private/../other", "/private/invalid\x00path"])
def test_profile_paths_are_absolute_and_traversal_free(
    frozen_state: str, field: str, path: str
) -> None:
    payload = json.loads(frozen_state)["profile"]
    assert AlternativesProfile.model_validate_json(json.dumps(payload))
    payload[field] = path
    with pytest.raises(ValidationError, match="paths must be absolute without traversal"):
        AlternativesProfile.model_validate_json(json.dumps(payload))


def test_background_rejects_appends_but_normalizes_empty_edits(frozen_state: str) -> None:
    payload = json.loads(frozen_state)["profile"]["configuration"]
    original = AlternativesConfiguration.model_validate_json(json.dumps(payload))
    edit = {
        "operation": "append-text",
        "context_id": "context-A",
        "content_index": 0,
        "original_text_digest": "0" * 64,
        "text": "bounded fixture edit",
    }
    payload["background"] = {"edits": [edit]}
    with pytest.raises(ValidationError, match="only frozen paragraph background edits"):
        AlternativesConfiguration.model_validate_json(json.dumps(payload))
    edit["text"] = ""
    assert AlternativesConfiguration.model_validate_json(json.dumps(payload)) == original


@pytest.mark.parametrize(
    "mismatch",
    ["experiment", "target", "case", "plan", "removals", "mutation", "catalog", "timeout"],
)
def test_profile_requires_exact_unedited_original_and_recorded_execution(
    frozen_state: str, mismatch: str
) -> None:
    payload = json.loads(frozen_state)["profile"]
    assert AlternativesProfile.model_validate_json(json.dumps(payload))
    if mismatch in {"experiment", "target"}:
        payload["execution_plan"][f"{mismatch}_digest"] = "0" * 64
    elif mismatch in {"case", "plan"}:
        payload["original"]["case_digest" if mismatch == "case" else "execution_plan_digest"] = (
            "0" * 64
        )
    elif mismatch == "removals":
        removed = payload["catalog"][0]
        payload["original"]["removed_context_ids"] = [removed]
        payload["original"]["retained_context_ids"].remove(removed)
        payload["catalog"].remove(removed)
    elif mismatch == "mutation":
        payload["original"]["mutation"] = {
            "edits": [
                {
                    "operation": "append-text",
                    "context_id": payload["catalog"][0],
                    "content_index": 0,
                    "original_text_digest": "0" * 64,
                    "text": "bounded fixture edit",
                }
            ]
        }
    elif mismatch == "catalog":
        payload["catalog"].append("foreign-context")
    else:
        payload["configuration"]["limits"]["attempt_timeout_seconds"] += 1
    with pytest.raises(
        ValidationError, match="profile inputs do not match their frozen identities"
    ):
        AlternativesProfile.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("field", ["started_at", "selected_at", "confirmation_opened_at"])
def test_lifecycle_timestamps_require_offsets_and_normalize_to_utc(
    frozen_state: str, field: str
) -> None:
    payload = json.loads(frozen_state)
    original = AlternativesState.model_validate_json(frozen_state)
    timestamp = datetime.fromisoformat(payload[field])
    payload[field] = timestamp.astimezone(timezone(timedelta(hours=2))).isoformat()
    assert AlternativesState.model_validate_json(json.dumps(payload)) == original
    payload[field] = timestamp.replace(tzinfo=None).isoformat()
    with pytest.raises(ValidationError, match="timestamps require an offset"):
        AlternativesState.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("slot", ["member-2", "discovery"])
def test_child_slot_is_bound_to_its_procedure_and_run_suffix(frozen_state: str, slot: str) -> None:
    payload = json.loads(frozen_state)["members"][0]
    assert FamilyChild.model_validate_json(json.dumps(payload)).slot == "member-1"
    payload["slot"] = slot
    with pytest.raises(ValidationError, match="child must preserve its declared slot"):
        FamilyChild.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("mismatch", "message"),
    [
        ("relative-store", "observation store must be absolute"),
        ("traversal-store", "observation store must be absolute"),
        ("discovery-slot", "discovery requires its canonical slot"),
        ("family", "children must bind their exact parent family"),
        ("duplicate-child", "child run identities must be distinct"),
        ("proposal-ceiling", "discovery exceeds its frozen proposal ceiling"),
        ("unselected-review", "postselection work requires a frozen nonempty selection"),
        ("early-selection", "selection cannot precede family start"),
        ("active-selection", "selected families cannot continue discovery"),
        ("missing-member", "selection and concrete child intents must be committed together"),
        ("member-digest", "member intent differs from its frozen selection"),
        ("confirmation-time", "complete reviewed final plan family"),
        ("confirmation-review", "complete reviewed final plan family"),
        ("confirmation-plans", "complete reviewed final plan family"),
        ("early-confirmation", "confirmation must open after candidate selection"),
    ],
)
def test_lifecycle_refuses_inconsistent_serialized_authority(
    frozen_state: str, mismatch: str, message: str
) -> None:
    assert AlternativesState.model_validate_json(frozen_state).phase == "complete"
    payload = json.loads(frozen_state)
    if mismatch.endswith("store"):
        payload["observation_store"] = (
            "relative" if mismatch == "relative-store" else "/private/../other"
        )
    elif mismatch == "discovery-slot":
        payload["discovery"] = payload["members"][0]
    elif mismatch == "family":
        payload["discovery"]["procedure"]["family_digest"] = "0" * 64
    elif mismatch == "duplicate-child":
        payload["members"][1] = payload["members"][0]
    elif mismatch == "proposal-ceiling":
        payload["profile"]["configuration"]["max_proposals"] = 1
        profile = AlternativesProfile.model_validate_json(json.dumps(payload["profile"]))
        family = content_digest({"run_id": payload["run_id"], "profile_digest": profile.digest})
        for child in [payload["discovery"], *payload["members"]]:
            child["procedure"]["family_digest"] = family
        assert len(payload["trials"]) > 1
    elif mismatch == "unselected-review":
        payload = _initial(frozen_state)
        payload["phase"] = "review"
    elif mismatch == "early-selection":
        payload["selected_at"] = (
            datetime.fromisoformat(payload["started_at"]) - timedelta(seconds=1)
        ).isoformat()
    elif mismatch == "active-selection":
        payload["active_proposal"] = payload["trials"][0]["proposal"]
    elif mismatch == "missing-member":
        payload["members"] = []
    elif mismatch == "member-digest":
        payload["members"][0]["materialization_digest"] = "0" * 64
    elif mismatch.startswith("confirmation-"):
        key = {
            "confirmation-time": "confirmation_opened_at",
            "confirmation-review": "calibration_review_digest",
            "confirmation-plans": "confirmation_plans",
        }[mismatch]
        payload[key] = [] if mismatch == "confirmation-plans" else None
    else:
        payload["confirmation_opened_at"] = payload["selected_at"]
    with pytest.raises(ValidationError, match=message):
        AlternativesState.model_validate_json(json.dumps(payload))


def test_closed_discovery_gate_preserves_resume_and_terminal_confirmation(
    frozen_state: str,
) -> None:
    complete = AlternativesState.model_validate_json(frozen_state)
    with pytest.raises(AlternativesError, match="alternatives-discovery-closed"):
        validate_alternatives_action(complete, "discover")
    validate_alternatives_action(complete, "confirm")
    validate_alternatives_action(complete, "resume")
    initial = AlternativesState.model_validate_json(json.dumps(_initial(frozen_state)))
    validate_alternatives_action(initial, "discover")
    with pytest.raises(AlternativesError, match="alternatives-calibration-review-required"):
        validate_alternatives_action(initial, "confirm")
