"""Offline interaction evidence keeps four-cell inference and history authoritative."""

from __future__ import annotations

import copy
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from ithrl.interactions.contracts import InteractionState
from ithrl.interactions.results import (
    InteractionEvidence,
    interaction_report,
    load_interaction_result,
    write_interaction_result,
)
from ithrl.observations import ObservationStore, SamplingBlockPlan
from ithrl.run_state import SamplingDispatchReservation
from ithrl.synthetic import extract_inference
from native_support.comparison import ComparisonFixture
from native_support.interaction import campaign, run

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)


@pytest.fixture(scope="module")
def family(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence]:
    fixture, _, state = campaign(
        tmp_path_factory.mktemp("interaction-results"), samples=13, freshness_seconds=500
    )
    review = run(fixture, state)
    complete = run(fixture, state, "confirm")
    assert review.state.phase == "review"
    assert complete.state.phase == "complete"
    assert complete.confirmation().confirmed is True
    return fixture, review, complete


def _validate(payload: dict[str, Any]) -> InteractionEvidence:
    return InteractionEvidence.model_validate_json(json.dumps(payload))


def _calibration_payload(evidence: InteractionEvidence) -> dict[str, Any]:
    payload = evidence.model_dump(mode="json")
    payload["state"].update(
        phase="calibration",
        confirmation_plans=[],
        confirmation_opened_at=None,
        calibration_review_digest=None,
    )
    payload["blocks"] = [b for b in payload["blocks"] if b["plan"]["role"] == "calibration"]
    for child in payload["runs"]:
        child["selection"] = None
        child["blocks"] = [p for p in child["blocks"] if p["plan"]["role"] == "calibration"]
    return payload


def _first_child_payload(evidence: InteractionEvidence) -> dict[str, Any]:
    payload = _calibration_payload(evidence)
    payload["runs"] = payload["runs"][:1]
    payload["state"]["initialized_children"] = ["cells-1"]
    payload["blocks"] = payload["blocks"][:1]
    return payload


def _saved(path: Path, evidence: InteractionEvidence) -> Path:
    return write_interaction_result(path, evidence)


def test_case_assisted_inspection_rejects_recreated_materialization_fingerprints(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
) -> None:
    fixture, _, complete = family
    payload = complete.model_dump(mode="json")
    payload["state"]["members"][0]["reference_materialization_digest"] = "f" * 64
    forged_state = InteractionState.model_validate_json(json.dumps(payload["state"]))
    # A caller can recreate consistent child selection digests around fabricated
    # materialization metadata. Only source-assisted inspection proves those bytes.
    for child in payload["runs"]:
        child["selection"]["checkpoint_digest"] = forged_state.selection_digest
    forged = _validate(payload)
    assert forged.confirmation().confirmed is True
    path = _saved(tmp_path / "private" / "forged.json", forged)
    assert load_interaction_result(path) == forged
    with pytest.raises(
        ValueError, match="interaction materializations differ from their immutable source"
    ):
        forged.validate_for_case(fixture.evidence)
    with pytest.raises(ValueError, match="cannot load private interaction evidence"):
        load_interaction_result(path, fixture.evidence)


def test_real_family_round_trip_is_private_and_offline(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, _, complete = family
    path = _saved(tmp_path / "private" / "result.json", complete)
    assert path.stat().st_mode & 0o777 == 0o600

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("offline inspection attempted runtime or observation-store access")

    monkeypatch.setattr(ObservationStore, "validate_existing", forbidden)
    monkeypatch.setattr("ithrl.workflow.prepare_experiment", forbidden)
    monkeypatch.setattr(fixture.runner, "run", forbidden)
    loaded = load_interaction_result(path, fixture.evidence)
    assert loaded == complete
    report = interaction_report(loaded)
    assert report["confirmed"] is True
    assert report["estimate"] == 1
    assert tuple(cell["cell"] for cell in report["cells"]) == ("11", "10", "01", "00")
    assert {
        cell["cell"]: cell["counts"]["confirmation"]["matches"] for cell in report["cells"]
    } == {"11": 13, "10": 0, "01": 0, "00": 0}
    assert {cell["cell"]: cell["counts"]["calibration"]["matches"] for cell in report["cells"]} == {
        "11": 3,
        "10": 0,
        "01": 0,
        "00": 0,
    }
    assert report["usage"]["charged_provider_calls"] == 0
    assert report["common_omissions"] == 0
    assert report["background_edit"] == "none"
    assert {item["materialization_digest_status"] for item in report["cells"]} == {"recorded"}
    rendered = json.dumps(report)
    assert str(complete.state.profile.case_path) not in rendered
    assert json.dumps(fixture.evidence.request) not in rendered
    assert all(node.id not in rendered for node in fixture.evidence.context.nodes)
    assert "historical cause" in report["limits"]
    assert "no sample sharing" in report["assumptions"]


def test_source_bound_loading_refuses_different_immutable_evidence(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], tmp_path: Path
) -> None:
    source = json.loads((Path(__file__).parents[1] / "fixtures/synthetic-trace.json").read_text())
    source["inferences"][0]["request"]["input"][-1]["content"] = "Different source context."
    trace = tmp_path / "different-trace.json"
    trace.write_text(json.dumps(source))
    other = extract_inference(
        trace, inference_call_id="synthetic-ac-001", case_path=tmp_path / "other-case"
    ).load()
    path = _saved(tmp_path / "private" / "result.json", family[2])
    with pytest.raises(ValueError, match=r"^cannot load private interaction evidence$"):
        load_interaction_result(path, other)


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_source_assisted_inspection_accepts_logical_evidence_without_native_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: Literal["codex", "copilot"]
) -> None:
    from ithrl.interactions.engine import create_interaction_run, snapshot_interaction
    from unit.test_interaction_native_materialization import _setup

    runner, prepared, profile, evidence, *_ = _setup(tmp_path, harness)
    assert not evidence.has_request

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("source-assisted inspection attempted native execution")

    monkeypatch.setattr(runner, "run", forbidden)
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    parent = create_interaction_run(
        case_path=profile.case_path,
        evidence=evidence,
        prepared=prepared,
        profile=profile,
        store=store,
    )
    saved = snapshot_interaction(parent, store)
    payload = saved.model_dump(mode="json")
    payload["state"]["members"][0]["materialization_digest"] = "f" * 64
    saved = _validate(payload)
    saved.validate_for_case(evidence)
    assert {
        cell["materialization_digest_status"] for cell in interaction_report(saved)["cells"]
    } == {"recorded-unverified"}
    assert saved.confirmation().confirmed is None


@pytest.mark.parametrize("cell", ["11", "10", "01", "00"])
def test_cell_selector_retains_the_complete_family_inference(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], cell: Any
) -> None:
    _, _, complete = family
    report = interaction_report(complete, cell=cell)
    assert [item["cell"] for item in report["cells"]] == [cell]
    assert report["confirmed"] is True
    assert report["estimate"] == interaction_report(complete)["estimate"]


@pytest.mark.parametrize("cell", ["1", "12", 1, True])
def test_cell_selector_refuses_ambiguous_values(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], cell: Any
) -> None:
    with pytest.raises(ValueError, match="cell must identify"):
        interaction_report(family[2], cell=cell)


def test_zero_match_calibration_is_eligible_and_does_not_need_positive_controls(
    tmp_path: Path,
) -> None:
    fixture, _, state = campaign(tmp_path, pattern="zero")
    review = run(fixture, state)
    assert review.state.phase == "review"
    assert len(review.blocks) == 2
    for block in review.blocks:
        assert block.complete
        assert review.block_eligible(block)
        assert block.original_counts.valid == block.candidate_counts.valid == 3
        assert block.original_counts.matches == block.candidate_counts.matches == 0
    assert review.confirmation().confirmed is None
    assert interaction_report(review)["directional_lower_bound"] is None


@pytest.mark.parametrize("missing", ["absent-final", "empty-final", "unarchived-final"])
def test_one_decisive_child_cannot_supply_a_partial_family_claim(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], missing: str
) -> None:
    payload = family[2].model_dump(mode="json")
    last = payload["runs"][-1]
    final = last["blocks"][-1]
    if missing == "absent-final":
        last["blocks"].pop()
        payload["blocks"] = [b for b in payload["blocks"] if b["plan"] != final["plan"]]
        last["selection"] = None
    elif missing == "empty-final":
        final["observations"] = []
        final["archived"] = False
        next(b for b in payload["blocks"] if b["plan"] == final["plan"])["attempts"] = []
    else:
        final["archived"] = False
    result = _validate(payload)
    verdict = result.confirmation()
    assert verdict.confirmed is None
    assert verdict.estimate is None
    assert verdict.lower_bound is None
    assert verdict.cell_bounds is None
    assert "does not establish no interaction" in interaction_report(result)["interpretation"]


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("foreign-run", "foreign child runs"),
        ("duplicate-run", "duplicate or foreign child runs"),
        ("missing-block", "resolved blocks differ from child progress"),
        ("duplicate-block", "duplicate block identities"),
        ("reference", "conflicting identities"),
        ("duplicate-observation", "conflicting identities"),
        ("duplicate-attempt", "conflicting identities"),
        ("policy", "effective policy differs"),
        ("metadata", "frozen lifecycle"),
        ("future", "frozen lifecycle"),
        ("review", "review differs from its recorded calibration"),
        ("selection", "child selection lacks frozen parent authority"),
        ("manifest", "final plan differs from its frozen cell pair"),
        ("naive-time", "time requires an offset"),
        ("utc-underflow", "cannot be represented in UTC"),
        ("utc-overflow", "cannot be represented in UTC"),
        ("missing-child", "requires every calibrated child"),
        ("last-calibration-unarchived", "progression requires complete eligible calibration"),
        ("late-calibration", "confirmation precedes its calibration"),
        ("calibration-schedule", "calibration differs from its fixed schedule"),
        ("block-intent", "block differs from its cell-pair intent"),
    ],
)
def test_offline_loader_rejects_conflicting_authority_and_observation_identities(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tamper: str,
    message: str,
) -> None:
    payload = family[2].model_dump(mode="json")
    if tamper == "foreign-run":
        payload = _calibration_payload(family[2])
        payload["runs"][0]["run_id"] = "foreign"
        for approval in payload["runs"][0]["approvals"]:
            approval["allowance"]["run_id"] = "foreign"
    elif tamper == "duplicate-run":
        payload["runs"].append(copy.deepcopy(payload["runs"][0]))
    elif tamper == "missing-block":
        payload["blocks"].pop()
    elif tamper == "duplicate-block":
        payload["blocks"].append(copy.deepcopy(payload["blocks"][0]))
    elif tamper == "reference":
        payload["runs"][0]["blocks"][0]["observations"][0]["attempt_digest"] = "f" * 64
    elif tamper in {"duplicate-observation", "duplicate-attempt"}:
        earlier = payload["blocks"][0]["attempts"][0]["observation"]
        later = payload["blocks"][-1]["attempts"][0]["observation"]
        reference = payload["runs"][-1]["blocks"][-1]["observations"][0]
        if tamper == "duplicate-observation":
            later["observation_id"] = reference["observation_id"] = earlier["observation_id"]
        else:
            later["attempt_evidence"]["attempt_id"] = reference["attempt_id"] = earlier[
                "attempt_evidence"
            ]["attempt_id"]
    elif tamper == "policy":
        payload["blocks"][0]["attempts"][0]["observation"]["attempt_evidence"][
            "effective_policy_digest"
        ] = "f" * 64
    elif tamper == "metadata":
        payload["execution_metadata"]["plan_content_digest"] = "f" * 64
    elif tamper == "future":
        payload["recorded_at"] = (family[2].state.started_at - timedelta(seconds=1)).isoformat()
    elif tamper == "review":
        payload["state"]["calibration_review_digest"] = "f" * 64
    elif tamper == "selection":
        payload["runs"][0]["selection"]["checkpoint_digest"] = "f" * 64
    elif tamper == "naive-time":
        payload["recorded_at"] = family[2].recorded_at.replace(tzinfo=None).isoformat()
    elif tamper in {"utc-underflow", "utc-overflow"}:
        payload["recorded_at"] = (
            "0001-01-01T00:00:00+01:00"
            if tamper == "utc-underflow"
            else "9999-12-31T23:59:59-01:00"
        )
    elif tamper == "missing-child":
        removed = payload["runs"].pop()
        identities = {progress["plan"]["block_id"] for progress in removed["blocks"]}
        payload["blocks"] = [
            b for b in payload["blocks"] if b["plan"]["block_id"] not in identities
        ]
    elif tamper == "last-calibration-unarchived":
        payload = family[1].model_dump(mode="json")
        payload["runs"][-1]["blocks"][0]["archived"] = False
    elif tamper == "late-calibration":
        payload["state"]["phase"] = "confirmation"
        payload["blocks"] = [b for b in payload["blocks"] if b["plan"]["role"] == "calibration"]
        for child in payload["runs"]:
            child["selection"] = None
            child["blocks"] = [p for p in child["blocks"] if p["plan"]["role"] == "calibration"]
        opened = family[2].state.confirmation_opened_at
        assert opened is not None
        payload["blocks"][-1]["attempts"][-1]["observation"]["recorded_at"] = (
            opened + timedelta(microseconds=1)
        ).isoformat()
    elif tamper in {"calibration-schedule", "block-intent"}:
        payload = _first_child_payload(family[2])
        block, progress = payload["blocks"][0], payload["runs"][0]["blocks"][0]
        block["attempts"] = []
        progress.update(observations=[], archived=False)
        if tamper == "calibration-schedule":
            block["plan"]["block_id"] = "calibration-foreign"
        else:
            block["plan"]["candidate_digest"] = "f" * 64
        progress["plan"] = copy.deepcopy(block["plan"])
    else:
        # The complete manifest must be canonical before any child selects or dispatches.
        payload["state"]["phase"] = "confirmation"
        payload["state"]["confirmation_plans"][0]["block_id"] = "confirmation-" + "f" * 64
        payload["blocks"] = [b for b in payload["blocks"] if b["plan"]["role"] == "calibration"]
        for child in payload["runs"]:
            child["selection"] = None
            child["blocks"] = [p for p in child["blocks"] if p["plan"]["role"] == "calibration"]
    with pytest.raises(ValueError, match=message):
        _validate(payload)


@pytest.mark.parametrize("violation", ["unarchived", "early-second-child"])
def test_calibration_evidence_preserves_frozen_sequential_child_order(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], violation: str
) -> None:
    payload = _calibration_payload(family[2])
    if violation == "unarchived":
        payload["runs"][0]["blocks"][0]["archived"] = False
    else:
        earlier = payload["blocks"][0]["plan"]["frozen_at"]
        plan = payload["blocks"][1]["plan"]
        plan["frozen_at"] = earlier
        payload["runs"][1]["blocks"][0]["plan"] = copy.deepcopy(plan)
        for attempt in payload["blocks"][1]["attempts"]:
            attempt["observation"]["recorded_at"] = earlier
    with pytest.raises(ValueError, match="frozen sequential collection order"):
        _validate(payload)


@pytest.mark.parametrize("violation", ["late", "model-drift"])
def test_ineligible_final_cell_never_supplies_a_bound(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], violation: str
) -> None:
    payload = family[2].model_dump(mode="json")
    last = payload["blocks"][-1]["attempts"][-1]["observation"]
    if violation == "late":
        opened = family[2].state.confirmation_opened_at
        assert opened is not None
        last["recorded_at"] = (
            opened + timedelta(seconds=family[2].state.profile.configuration.freshness_seconds)
        ).isoformat()
        payload["recorded_at"] = last["recorded_at"]
        assert (
            datetime.fromisoformat(last["recorded_at"]) - family[2].state.started_at
        ).total_seconds() < family[2].state.profile.configuration.limits.max_wall_time_seconds
    else:
        assert family[2].state.profile.execution_plan.model_requested is not None
        last["attempt_evidence"]["model_returned"] = "different-model"
    result = _validate(payload)
    assert result.confirmation().confirmed is None
    assert result.confirmation().lower_bound is None


def _pending_payload(evidence: InteractionEvidence) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = _first_child_payload(evidence)
    block, child = payload["blocks"][0], payload["runs"][0]
    first = copy.deepcopy(block["attempts"][0])
    plan = SamplingBlockPlan.model_validate_json(json.dumps(block["plan"]))
    observation = first["observation"]
    child["pending"] = SamplingDispatchReservation(
        block_id=plan.block_id,
        block_digest=plan.digest,
        schedule_position=0,
        arm=plan.schedule[0],
        attempt=observation["attempt"],
        attempt_id=observation["attempt_evidence"]["attempt_id"],
        attempt_digest=observation["attempt_evidence"]["attempt_digest"],
        reserved_at=plan.frozen_at,
        provider_calls=0,
        runner_seconds=1,
    ).model_dump(mode="json")
    block["attempts"] = []
    child["blocks"][0].update(observations=[], archived=False)
    return payload, first


@pytest.mark.parametrize("violation", ["position", "before-progress", "duplicate-attempt"])
def test_pending_dispatch_is_next_and_follows_resolved_progress(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence], violation: str
) -> None:
    payload, first = _pending_payload(family[2])
    pending = payload["runs"][0]["pending"]
    if violation == "position":
        pending["schedule_position"] = 1
        pending["arm"] = payload["blocks"][0]["plan"]["schedule"][1]
    else:
        full = _first_child_payload(family[2])
        payload["blocks"][0]["attempts"] = [first]
        payload["runs"][0]["blocks"][0]["observations"] = full["runs"][0]["blocks"][0][
            "observations"
        ][:1]
        pending["schedule_position"] = 1
        pending["arm"] = payload["blocks"][0]["plan"]["schedule"][1]
        if violation == "before-progress":
            pending["attempt_id"] = "attempt-" + "f" * 32
            pending["reserved_at"] = (
                datetime.fromisoformat(first["observation"]["recorded_at"])
                - timedelta(microseconds=1)
            ).isoformat()
    message = (
        "dispatch cannot repeat a published prepared attempt"
        if violation == "duplicate-attempt"
        else "pending dispatch conflicts"
    )
    with pytest.raises(ValueError, match=message):
        _validate(payload)


@pytest.mark.parametrize("resolution", ["exact", "missing", "wrong-ordinal", "before-reservation"])
def test_snapshot_extension_reconciles_the_exact_durable_dispatch(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
    resolution: str,
) -> None:
    payload, first = _pending_payload(family[2])
    if resolution == "wrong-ordinal":
        payload["runs"][0]["pending"]["attempt"] += 1
    elif resolution == "before-reservation":
        payload["runs"][0]["pending"]["reserved_at"] = (
            datetime.fromisoformat(first["observation"]["recorded_at"]) + timedelta(microseconds=1)
        ).isoformat()
    previous = _validate(payload)
    path = _saved(tmp_path / "private" / "result.json", previous)
    before = path.read_bytes()
    payload["runs"][0]["pending"] = None
    if resolution != "missing":
        full = _first_child_payload(family[2])
        payload["blocks"][0]["attempts"] = [first]
        payload["runs"][0]["blocks"][0]["observations"] = full["runs"][0]["blocks"][0][
            "observations"
        ][:1]
    updated = _validate(payload)
    if resolution == "exact":
        write_interaction_result(path, updated)
        assert load_interaction_result(path) == updated
    else:
        with pytest.raises(ValueError, match="snapshot loses an unresolved dispatch"):
            write_interaction_result(path, updated)
        assert path.read_bytes() == before


@pytest.mark.parametrize("rewrite", ["lost-child", "outcome", "store", "phase-downgrade"])
def test_snapshot_extension_preserves_recorded_history(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
    rewrite: str,
) -> None:
    payload = _first_child_payload(family[2])
    previous = _validate(payload)
    path = _saved(tmp_path / "private" / "result.json", previous)
    before = path.read_bytes()
    if rewrite == "lost-child":
        payload["runs"].clear()
        payload["blocks"].clear()
        payload["state"]["initialized_children"].clear()
        message = "snapshot cannot replace its frozen history"
    elif rewrite == "outcome":
        observation = payload["blocks"][0]["attempts"][0]["observation"]
        observation["outcome"] = "no_match" if observation["outcome"] == "match" else "match"
        message = "snapshot changes resolved observations"
    elif rewrite == "store":
        payload["state"]["observation_store_identity"][1] += 1
        message = "snapshot cannot replace its frozen history"
    else:
        previous = family[1]
        path = _saved(tmp_path / "other-private" / "result.json", previous)
        before = path.read_bytes()
        payload = _calibration_payload(previous)
        message = "snapshot cannot replace its frozen history"
    updated = _validate(payload)
    with pytest.raises(ValueError, match=message):
        write_interaction_result(path, updated)
    assert path.read_bytes() == before


@pytest.mark.parametrize("malformed", ["duplicate", "nonfinite", "depth"])
def test_private_loader_rejects_strict_json_without_echoing_content(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
    malformed: str,
) -> None:
    source = family[2].model_dump_json()
    if malformed == "duplicate":
        source = source.replace('"schema_version":1', '"schema_version":1,"schema_version":1', 1)
    elif malformed == "nonfinite":
        source = source[:-1] + ',"private-sentinel":NaN}'
    else:
        source = "[" * 130 + '"private-sentinel"' + "]" * 130
    path = tmp_path / "result.json"
    from ithrl.interactions.storage import read_private_json

    path.write_text(family[2].model_dump_json())
    path.chmod(0o600)
    assert json.loads(read_private_json(path)) == family[2].model_dump(mode="json")
    path.write_text(source)
    path.chmod(0o600)
    with pytest.raises(ValueError, match="family-input-invalid"):
        read_private_json(path)
    with pytest.raises(ValueError, match=r"^cannot load private interaction evidence$"):
        load_interaction_result(path)


@pytest.mark.parametrize("unsafe", ["mode", "hardlink", "symlink"])
def test_private_loader_refuses_unsafe_input_files(
    family: tuple[ComparisonFixture, InteractionEvidence, InteractionEvidence],
    tmp_path: Path,
    unsafe: str,
) -> None:
    path = _saved(tmp_path / "private" / "result.json", family[2])
    if unsafe == "mode":
        path.chmod(0o644)
    elif unsafe == "hardlink":
        os.link(path, tmp_path / "alias.json")
    else:
        alias = tmp_path / "alias.json"
        alias.symlink_to(path)
        path = alias
    with pytest.raises(ValueError, match=r"^cannot load private interaction evidence$"):
        load_interaction_result(path)
