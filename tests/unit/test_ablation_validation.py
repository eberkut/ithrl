"""Private ablation artifacts cannot replace source, family or observation authority."""

from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.ablation.contracts import (
    AblationConfiguration,
    AblationError,
    ablation_collection_plan,
    collection_refusal,
    validate_ablation_action,
)
from ithrl.ablation.results import (
    AblationEvidence,
    ablation_report,
    load_ablation_result,
    write_ablation_result,
)
from ithrl.observations import SamplingBlockPlan, sampling_schedule
from ithrl.run_state import SamplingDispatchReservation
from ithrl.synthetic import extract_inference
from native_support.ablation import campaign, run
from native_support.comparison import FIXTURE, ComparisonFixture

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)

type Family = tuple[ComparisonFixture, AblationEvidence, AblationEvidence]


@pytest.fixture(scope="module")
def family(tmp_path_factory: pytest.TempPathFactory) -> Family:
    fixture, _, parent = campaign(
        tmp_path_factory.mktemp("ablation-validation"), freshness_seconds=500
    )
    review = run(fixture, parent)
    complete = run(fixture, parent, "confirm")
    assert review.state.phase == "review"
    assert complete.state.phase == "complete"
    assert complete.confirmation().confirmed is True
    return fixture, review, complete


@pytest.fixture(scope="module")
def paced_family(tmp_path_factory: pytest.TempPathFactory) -> Family:
    current = datetime.now(UTC)

    def clock() -> datetime:
        nonlocal current
        current += timedelta(seconds=1)
        return current

    fixture, _, parent = campaign(
        tmp_path_factory.mktemp("paced-ablation-validation"),
        pacing_seconds=1,
        wall_seconds=5000,
        freshness_seconds=5000,
        clock=clock,
    )
    review = run(fixture, parent, clock=clock)
    complete = run(fixture, parent, "confirm", clock=clock)
    assert complete.confirmation().confirmed is True
    return fixture, review, complete


def _confirmation_gap(payload: dict[str, Any], boundary: str, gap: float) -> None:
    final = [block for block in payload["blocks"] if block["plan"]["role"] == "confirmation"]
    if boundary == "within-block":
        previous, current = final[0]["attempts"][-2:]
    else:
        previous, current = final[0]["attempts"][-1], final[1]["attempts"][0]
    current["observation"]["recorded_at"] = (
        datetime.fromisoformat(previous["observation"]["recorded_at"]) + timedelta(seconds=gap)
    ).isoformat()


@pytest.mark.parametrize("boundary", ["within-block", "between-children"])
@pytest.mark.parametrize("gap", [0, 0.999999, 1])
def test_loader_enforces_the_frozen_pacing_across_confirmation(
    paced_family: Family, tmp_path: Path, boundary: str, gap: float
) -> None:
    payload = paced_family[2].model_dump(mode="json")
    _confirmation_gap(payload, boundary, gap)
    path = _private_json(tmp_path, payload)
    if gap < 1:
        with pytest.raises(ValueError, match="cannot load private ablation evidence"):
            load_ablation_result(path)
    else:
        assert load_ablation_result(path).confirmation().confirmed is True


@pytest.mark.parametrize("boundary", ["within-block", "between-children"])
def test_zero_pacing_allows_equal_confirmation_observation_times(
    family: Family, tmp_path: Path, boundary: str
) -> None:
    payload = family[2].model_dump(mode="json")
    _confirmation_gap(payload, boundary, 0)
    assert load_ablation_result(_private_json(tmp_path, payload)).confirmation().confirmed is True


def _private_json(tmp_path: Path, payload: dict[str, Any]) -> Path:
    path = tmp_path / "private" / "result.json"
    path.parent.mkdir(mode=0o700)
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)
    return path


def _assert_unresolved(result: AblationEvidence) -> None:
    confirmation = result.confirmation()
    assert confirmation.confirmed is None
    assert confirmation.marginal_bounds is None
    assert confirmation.numerical_gates is None
    assert confirmation.differences is None
    report = ablation_report(result)
    assert report["status"] == "unresolved"
    assert all(member["marginal_bound"] is None for member in report["members"])
    assert all(member["numerical_gate"] is None for member in report["members"])


def test_real_completed_family_round_trips_with_source_binding(
    family: Family, tmp_path: Path
) -> None:
    fixture, _, complete = family
    path = write_ablation_result(tmp_path / "private" / "result.json", complete)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_ablation_result(path, fixture.evidence) == complete


@pytest.mark.parametrize(
    "violation",
    [
        "foreign-case",
        "foreign-source-artifact",
        "foreign-execution-profile",
        "foreign-target",
        "noncanonical-partition",
        "missing-root",
        "out-of-order-roots",
        "unknown-neighbor-alias",
        "root-without-disposition",
        "root-with-alias-and-exclusion",
        "duplicate-delivered-neighbor",
        "missing-child",
        "duplicate-child",
        "out-of-order-children",
        "missing-confirmation-plan",
        "duplicate-confirmation-plan",
        "out-of-order-confirmation-plans",
        "foreign-child-run",
        "duplicate-child-run",
        "missing-complete-child",
        "missing-complete-final-block",
        "unarchived-complete-final-block",
        "extra-final-observation",
        "relative-case-path",
        "relative-store-path",
        "naive-selection-time",
        "naive-recording-time",
        "recorded-before-collection",
        "incomplete-initialization",
        "noncanonical-initialization",
        "confirmation-before-selection",
        "spoofed-historical-confirmation",
        "saved-selection-without-compatibility",
        "root-preservation-alias",
        "root-missing-self",
        "duplicate-root-removal",
        "incremental-outside-closure",
        "incremental-includes-background",
        "neighbor-preservation-slot",
        "noncanonical-neighbor-slot",
        "unmapped-neighbor",
        "changed-calibration-receipt",
        "changed-child-source",
        "changed-selection-receipt",
        "changed-effective-policy",
        "changed-inspection-metadata",
        "unsupported-frozen-background",
        "child-slot-differs-from-procedure",
        "child-delivery-differs-from-profile",
        "unrepresentable-utc-selection-time",
        "unrepresentable-utc-recording-time",
        "changed-child-procedure",
    ],
)
def test_loader_refuses_forged_complete_family(
    family: Family, tmp_path: Path, violation: str
) -> None:
    fixture, _, complete = family
    payload = complete.model_dump(mode="json")
    state = payload["state"]
    profile = state["profile"]
    selected = profile["selected_candidate"]
    if violation == "foreign-case":
        selected["case_digest"] = "f" * 64
    elif violation == "foreign-source-artifact":
        selected["source_artifact_digests"] = ["f" * 64]
    elif violation == "foreign-execution-profile":
        selected["execution_plan_digest"] = "f" * 64
    elif violation == "foreign-target":
        profile["execution_plan"]["target_digest"] = "f" * 64
    elif violation == "noncanonical-partition":
        selected["retained_context_ids"].reverse()
    elif violation == "missing-root":
        profile["roots"].pop()
    elif violation == "out-of-order-roots":
        profile["roots"].reverse()
    elif violation == "unknown-neighbor-alias":
        next(root for root in profile["roots"] if root["neighbor_slot"])["neighbor_slot"] = (
            "neighbor-8"
        )
    elif violation == "root-without-disposition":
        next(root for root in profile["roots"] if root["exclusion"])["exclusion"] = None
    elif violation == "root-with-alias-and-exclusion":
        next(root for root in profile["roots"] if root["neighbor_slot"])["exclusion"] = (
            "closure-reaches-fixed-input"
        )
    elif violation == "duplicate-delivered-neighbor":
        profile["neighbors"][1]["materialization_digest"] = profile["neighbors"][0][
            "materialization_digest"
        ]
    elif violation == "missing-child":
        state["members"].pop()
    elif violation == "duplicate-child":
        state["members"][1] = copy.deepcopy(state["members"][0])
    elif violation == "out-of-order-children":
        state["members"].reverse()
    elif violation == "missing-confirmation-plan":
        state["confirmation_plans"].pop()
    elif violation == "duplicate-confirmation-plan":
        state["confirmation_plans"][1] = copy.deepcopy(state["confirmation_plans"][0])
    elif violation == "out-of-order-confirmation-plans":
        state["confirmation_plans"].reverse()
    elif violation == "foreign-child-run":
        payload["runs"][0]["run_id"] = "foreign-run"
    elif violation == "duplicate-child-run":
        payload["runs"].append(copy.deepcopy(payload["runs"][0]))
    elif violation == "missing-complete-child":
        removed = payload["runs"].pop()
        ids = {progress["plan"]["block_id"] for progress in removed["blocks"]}
        payload["blocks"] = [b for b in payload["blocks"] if b["plan"]["block_id"] not in ids]
    elif violation == "missing-complete-final-block":
        removed = payload["runs"][-1]["blocks"].pop()
        payload["blocks"] = [
            b for b in payload["blocks"] if b["plan"]["block_id"] != removed["plan"]["block_id"]
        ]
    elif violation == "unarchived-complete-final-block":
        payload["runs"][-1]["blocks"][-1]["archived"] = False
    elif violation == "extra-final-observation":
        payload["blocks"][-1]["attempts"].append(
            copy.deepcopy(payload["blocks"][-1]["attempts"][-1])
        )
    elif violation == "relative-case-path":
        profile["case_path"] = "case"
    elif violation == "relative-store-path":
        state["observation_store"] = "observations.sqlite"
    elif violation == "naive-selection-time":
        state["started_at"] = "2026-12-09T00:00:00"
    elif violation == "naive-recording-time":
        payload["recorded_at"] = "2026-12-09T00:00:00"
    elif violation == "recorded-before-collection":
        payload["recorded_at"] = state["started_at"]
    elif violation == "incomplete-initialization":
        state["initialized_children"].pop()
    elif violation == "noncanonical-initialization":
        state["initialized_children"].reverse()
    elif violation == "confirmation-before-selection":
        state["confirmation_opened_at"] = state["started_at"]
    elif violation == "spoofed-historical-confirmation":
        profile["selection_status"] = "confirmed-preserving"
    elif violation == "saved-selection-without-compatibility":
        profile["selected_from_result"] = True
    elif violation == "root-preservation-alias":
        next(root for root in profile["roots"] if root["neighbor_slot"])["neighbor_slot"] = (
            "preservation"
        )
    elif violation == "root-missing-self":
        root = next(root for root in profile["roots"] if root["neighbor_slot"])
        root["incremental_removed_context_ids"] = []
    elif violation == "duplicate-root-removal":
        root = next(root for root in profile["roots"] if root["neighbor_slot"])
        root["removed_context_ids"].append(root["removed_context_ids"][0])
    elif violation == "incremental-outside-closure":
        root = next(root for root in profile["roots"] if root["neighbor_slot"])
        root["incremental_removed_context_ids"].append("foreign-node")
    elif violation == "incremental-includes-background":
        root = next(root for root in profile["roots"] if root["neighbor_slot"])
        root["incremental_removed_context_ids"].append(selected["removed_context_ids"][0])
    elif violation == "neighbor-preservation-slot":
        profile["neighbors"][0]["slot"] = "preservation"
    elif violation == "noncanonical-neighbor-slot":
        profile["neighbors"][1]["slot"] = "neighbor-3"
    elif violation == "unmapped-neighbor":
        for root in profile["roots"]:
            if root["neighbor_slot"] == "neighbor-2":
                root["neighbor_slot"] = "neighbor-1"
    elif violation == "changed-calibration-receipt":
        state["calibration_review_digest"] = "f" * 64
    elif violation == "changed-child-source":
        payload["runs"][0]["source_case"] = str(tmp_path / "other-case")
    elif violation == "changed-selection-receipt":
        payload["runs"][0]["selection"]["checkpoint_digest"] = "f" * 64
    elif violation == "changed-effective-policy":
        payload["blocks"][-1]["attempts"][-1]["observation"]["attempt_evidence"][
            "effective_policy_digest"
        ] = "f" * 64
    elif violation == "changed-inspection-metadata":
        payload["execution_metadata"]["model_requested"] = "different-model"
    elif violation == "unsupported-frozen-background":
        selected["mutation"]["edits"] = [
            {
                "operation": "remove-tool-output-text-span",
                "context_id": selected["retained_context_ids"][0],
                "field_id": "tool-output-text-" + "f" * 64,
                "original_text_digest": "f" * 64,
                "start": 0,
                "end": 1,
                "removed_text_digest": "f" * 64,
            }
        ]
    elif violation == "child-slot-differs-from-procedure":
        state["members"][0]["procedure"]["slot"] = "neighbor-1"
    elif violation == "child-delivery-differs-from-profile":
        state["members"][0]["materialization_digest"] = "f" * 64
    elif violation == "changed-child-procedure":
        state["members"][0]["procedure"]["freshness_seconds"] += 1
    elif violation == "unrepresentable-utc-recording-time":
        payload["recorded_at"] = "0001-01-01T00:00:00+01:00"
    else:
        state["started_at"] = "0001-01-01T00:00:00+01:00"
    path = _private_json(tmp_path, payload)
    with pytest.raises(ValueError, match=r"^cannot load private ablation evidence$"):
        load_ablation_result(path, fixture.evidence)


@pytest.mark.parametrize(
    ("violation", "reason"),
    [
        ("foreign-schedule", "fixed schedule"),
        ("future-plan", "original/context intent"),
        ("missing-calibration", "complete eligible calibration"),
        ("grading", "grading evidence is unsupported"),
    ],
)
def test_review_requires_the_prescribed_ungraded_calibrations(
    family: Family, violation: str, reason: str
) -> None:
    payload = family[1].model_dump(mode="json")
    block = payload["blocks"][-1]
    progress = payload["runs"][-1]["blocks"][-1]
    if violation == "foreign-schedule":
        for plan in (block["plan"], progress["plan"]):
            plan["block_id"] = "other-calibration"
    elif violation == "future-plan":
        progress.update(observations=[], archived=False)
        block["attempts"] = []
        for plan in (block["plan"], progress["plan"]):
            plan["frozen_at"] = (family[1].recorded_at + timedelta(seconds=1)).isoformat()
    elif violation == "missing-calibration":
        payload["blocks"].pop()
        payload["runs"][-1]["blocks"].pop()
    else:
        observation = block["attempts"][-1]["observation"]
        observation["outcome"] = "no_match"
        attempt = observation["attempt_evidence"]
        attempt["grading"] = {
            "config_digest": "0" * 64,
            "candidate_digest": observation["candidate_digest"],
            "response_digest": "0" * 64,
            "attempt_id": attempt["attempt_id"],
            "status": "fail",
            "elapsed_milliseconds": 0,
        }
    with pytest.raises(ValueError, match=reason):
        AblationEvidence.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("violation", ["partial", "late", "model-drift"])
def test_unfinished_or_ineligible_final_family_releases_no_inferential_diagnostics(
    family: Family, tmp_path: Path, violation: str
) -> None:
    payload = family[2].model_dump(mode="json")
    payload["state"]["phase"] = "confirmation"
    block = payload["blocks"][-1]
    if violation == "partial":
        block["attempts"].pop()
        progress = payload["runs"][-1]["blocks"][-1]
        progress["observations"].pop()
        progress["archived"] = False
    elif violation == "late":
        opened = family[2].state.confirmation_opened_at
        assert opened is not None
        late = opened + timedelta(seconds=500)
        block["attempts"][-1]["observation"]["recorded_at"] = late.isoformat()
        payload["recorded_at"] = late.isoformat()
    else:
        block["attempts"][-1]["observation"]["attempt_evidence"]["model_returned"] = (
            "different-model"
        )
    result = load_ablation_result(_private_json(tmp_path, payload), family[0].evidence)
    _assert_unresolved(result)


def _pending_payload(complete: AblationEvidence) -> dict[str, Any]:
    payload = complete.model_dump(mode="json")
    payload["state"]["phase"] = "confirmation"
    block = payload["blocks"][-1]
    child = payload["runs"][-1]
    last = block["attempts"].pop()
    child["blocks"][-1]["observations"].pop()
    child["blocks"][-1]["archived"] = False
    plan = SamplingBlockPlan.model_validate_json(json.dumps(block["plan"]))
    observation = last["observation"]
    child["pending"] = SamplingDispatchReservation(
        block_id=plan.block_id,
        block_digest=plan.digest,
        schedule_position=last["schedule_position"],
        arm=observation["arm"],
        attempt=observation["attempt"],
        attempt_id=observation["attempt_evidence"]["attempt_id"],
        attempt_digest=observation["attempt_evidence"]["attempt_digest"],
        reserved_at=datetime.fromisoformat(observation["recorded_at"]),
        provider_calls=plan.provider_calls_per_attempt,
        runner_seconds=1,
    ).model_dump(mode="json")
    return payload


def test_pending_dispatch_remains_visible_without_a_verdict(family: Family, tmp_path: Path) -> None:
    result = load_ablation_result(_private_json(tmp_path, _pending_payload(family[2])))
    _assert_unresolved(result)
    assert ablation_report(result)["pending_dispatches"] == 1
    assert ablation_report(result)["usage"]["pending_runner_seconds"] == 1


@pytest.mark.parametrize("violation", ["complete-phase", "duplicate-attempt", "wrong-position"])
def test_loader_refuses_conflicting_pending_dispatch(
    family: Family, tmp_path: Path, violation: str
) -> None:
    payload = _pending_payload(family[2])
    pending = payload["runs"][-1]["pending"]
    if violation == "complete-phase":
        payload["state"]["phase"] = "complete"
    elif violation == "duplicate-attempt":
        pending["attempt_id"] = payload["blocks"][-1]["attempts"][-1]["observation"][
            "attempt_evidence"
        ]["attempt_id"]
    else:
        pending["schedule_position"] = 0
        pending["arm"] = payload["blocks"][-1]["plan"]["schedule"][0]
    with pytest.raises(ValueError, match=r"^cannot load private ablation evidence$"):
        load_ablation_result(_private_json(tmp_path, payload))


def test_source_assisted_loader_refuses_a_different_immutable_case(
    family: Family, tmp_path: Path
) -> None:
    capture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    capture["inferences"][0]["request"]["input"][1]["content"] = "OTHER"
    source = tmp_path / "other-trace.json"
    source.write_text(json.dumps(capture), encoding="utf-8")
    source.chmod(0o600)
    other = extract_inference(
        source, inference_call_id="synthetic-ac-001", case_path=tmp_path / "other-case"
    ).load()
    path = _private_json(tmp_path, family[2].model_dump(mode="json"))
    assert load_ablation_result(path) == family[2]
    with pytest.raises(ValueError, match=r"^cannot load private ablation evidence$"):
        load_ablation_result(path, other)


@pytest.mark.parametrize("rewrite", ["stale-review", "store-identity", "outcome"])
def test_publication_refuses_replacing_frozen_history(
    family: Family, tmp_path: Path, rewrite: str
) -> None:
    path = write_ablation_result(tmp_path / "published" / "result.json", family[2])
    before = path.read_bytes()
    payload = family[2].model_dump(mode="json")
    if rewrite == "stale-review":
        payload = family[1].model_dump(mode="json")
    elif rewrite == "store-identity":
        payload["state"]["observation_store_identity"][1] += 1
    else:
        observation = payload["blocks"][-1]["attempts"][-1]["observation"]
        observation["outcome"] = "no_match" if observation["outcome"] == "match" else "match"
    updated = load_ablation_result(_private_json(tmp_path, payload))
    with pytest.raises(ValueError, match=r"ablation snapshot (cannot replace|changes)"):
        write_ablation_result(path, updated)
    assert path.read_bytes() == before


@pytest.mark.parametrize("rewrite", ["candidate", "selection-time", "schedule", "early-open"])
def test_loader_rederives_final_plans_before_any_confirmation_observation(
    family: Family, tmp_path: Path, rewrite: str
) -> None:
    payload = family[2].model_dump(mode="json")
    payload["state"]["phase"] = "confirmation"
    payload["blocks"] = [b for b in payload["blocks"] if b["plan"]["role"] == "calibration"]
    for child in payload["runs"]:
        child["selection"] = None
        child["blocks"] = [p for p in child["blocks"] if p["plan"]["role"] == "calibration"]
    # This is an admissible, reviewed family before final child selection or dispatch.
    path = _private_json(tmp_path, payload)
    _assert_unresolved(load_ablation_result(path, family[0].evidence))
    plan = payload["state"]["confirmation_plans"][0]
    if rewrite == "early-open":
        opened = family[1].blocks[-1].attempts[-1].observation.recorded_at - timedelta(
            microseconds=1
        )
        payload["state"]["confirmation_opened_at"] = opened.isoformat()
        for final in payload["state"]["confirmation_plans"]:
            final["frozen_at"] = opened.isoformat()
    elif rewrite == "candidate":
        plan["candidate_digest"] = "f" * 64
    elif rewrite == "selection-time":
        plan["selected_at"] = (
            datetime.fromisoformat(plan["selected_at"]) - timedelta(microseconds=1)
        ).isoformat()
    else:
        plan["schedule_seed"] += 1
        config = family[2].state.profile.configuration
        plan["schedule"] = sampling_schedule(
            config.original_samples, config.candidate_samples, plan["schedule_seed"]
        )
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^cannot load private ablation evidence$"):
        load_ablation_result(path, family[0].evidence)


@pytest.mark.parametrize("malformed", ["duplicate-key", "nonfinite", "public-mode", "link"])
def test_loader_rejects_hostile_private_input_without_echoing_content(
    family: Family, tmp_path: Path, malformed: str
) -> None:
    path = _private_json(tmp_path, family[2].model_dump(mode="json"))
    marker = "PRIVATE-UNTRUSTED-CONTENT"
    if malformed == "duplicate-key":
        path.write_text('{"kind":"' + marker + '","kind":"duplicate"}', encoding="utf-8")
    elif malformed == "nonfinite":
        path.write_text('{"kind":"' + marker + '","value":NaN}', encoding="utf-8")
    elif malformed == "public-mode":
        path.chmod(0o644)
    else:
        target = path.with_name("target.json")
        path.rename(target)
        path.symlink_to(target)
    with pytest.raises(ValueError, match=r"^cannot load private ablation evidence$") as error:
        load_ablation_result(path)
    assert marker not in str(error.value)


@pytest.mark.parametrize("neighbors", [-1, 0, 9, True])
def test_confirmation_allocation_refuses_an_invalid_complete_domain(
    family: Family, neighbors: int
) -> None:
    config = family[2].state.profile.configuration
    with pytest.raises(ValueError, match="ablation requires one to eight neighbors"):
        config.confirmation_targets(neighbors)


def test_frozen_configuration_identity_survives_serialization_and_changes_with_margin(
    family: Family,
) -> None:
    config = family[2].state.profile.configuration
    restored = AblationConfiguration.model_validate_json(config.model_dump_json())
    assert restored.digest == config.digest
    changed = AblationConfiguration.model_validate({**config.model_dump(), "margin": 0.3})
    assert changed.digest != config.digest


def test_frozen_collection_plan_cannot_add_an_undeclared_neighbor(family: Family) -> None:
    state = family[2].state
    with pytest.raises(ValueError, match="ablation collection requires a declared slot"):
        ablation_collection_plan(state.profile, state.family_digest, "neighbor-8")


def test_completed_family_cannot_reopen_calibration(family: Family) -> None:
    with pytest.raises(AblationError, match="ablation-calibration-closed"):
        validate_ablation_action(family[2].state, "calibrate")


@pytest.mark.parametrize(
    ("reason", "status"),
    [
        ("ablation-unresolved-dispatch", "unresolved-dispatch"),
        ("stale-observation", "freshness-expired"),
        ("wall-time-exhausted", "wall-time-budget"),
        ("provider-call-budget", "provider-call-budget"),
        ("user-interrupt", "user-interrupt"),
        ("attempt-limit", "attempt-limit"),
        ("unsafe-attempt", "ineligible-block"),
        ("unrecognized-collection-refusal", "ablation-collection-incomplete"),
    ],
)
def test_collection_refusals_remain_operational_family_statuses(reason: str, status: str) -> None:
    assert collection_refusal(reason) == status


@pytest.mark.parametrize("failure", ["invalid-observation", "unverified-protected-state"])
def test_frozen_final_observation_failure_remains_ineligible_instead_of_behavioral_loss(
    family: Family, tmp_path: Path, failure: str
) -> None:
    payload = family[2].model_dump(mode="json")
    payload["state"]["phase"] = "confirmation"
    observation = payload["blocks"][-1]["attempts"][-1]["observation"]
    if failure == "invalid-observation":
        observation["outcome"] = "invalid_observation"
        observation["error_category"] = "grading"
    else:
        observation["attempt_evidence"]["accounting"]["source_store_effect"] = "may-change"
    result = load_ablation_result(_private_json(tmp_path, payload), family[0].evidence)
    block = result.blocks[-1]
    assert block.eligible is False
    reason = block.eligibility_refusal
    assert reason is not None
    assert collection_refusal(reason) == "ineligible-block"
    if failure == "invalid-observation":
        original, candidate = block.original_counts, block.candidate_counts
        assert original.invalid_observations + candidate.invalid_observations == 1
        assert original.valid + candidate.valid == len(block.attempts) - 1
    _assert_unresolved(result)
