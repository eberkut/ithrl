"""A complete fixed family owns calibration, reviewed confirmation and non-replay."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.ablation.contracts import AblationError
from ithrl.ablation.engine import _Campaign, create_ablation_run, snapshot_ablation
from ithrl.ablation.results import ablation_report, load_ablation_result
from native_support.ablation import campaign, now, run
from native_support.comparison import CountingRunner

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)


@pytest.mark.parametrize("change", ["materialization", "execution", "location"])
def test_changed_preparation_refuses_new_family(
    tmp_path: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ithrl.ablation import engine

    fixture, profile, _ = campaign(tmp_path)
    runs = profile.case_path / ".runs"
    before = set(runs.iterdir())
    prepared, path = fixture.prepared, profile.case_path
    if change == "materialization":
        monkeypatch.setattr(engine, "candidate_materialization", lambda *args, **kwargs: "f" * 64)
        error = "ablation-current-materialization-mismatch"
    elif change == "execution":
        prepared = replace(
            prepared,
            resource_limits=prepared.resource_limits.model_copy(
                update={"max_wall_time_seconds": 2}
            ),
        )
        error = "ablation-current-execution-mismatch"
    else:
        path = tmp_path / "other"
        error = "ablation-case-location-mismatch"
    with pytest.raises(AblationError, match=error):
        create_ablation_run(
            case_path=path,
            evidence=fixture.evidence,
            prepared=prepared,
            profile=profile,
            store=fixture.store,
        )
    assert set(runs.iterdir()) == before
    assert not fixture.runner.attempts


def test_invalid_action_cannot_start_collection(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    action: Any = "discover"
    with pytest.raises(AblationError, match="ablation-action-invalid"):
        run(fixture, parent, action)
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        with pytest.raises(AblationError, match="ablation-calibration-review-required"):
            owner.open_confirmation()
    assert not fixture.runner.attempts


@pytest.mark.parametrize("rollback", ["opening", "publication"])
def test_clock_rollback_during_review_leaves_confirmation_uncommitted(
    tmp_path: Path,
    rollback: str,
) -> None:
    fixture, _, parent = campaign(tmp_path)
    review = run(fixture, parent)
    assert review.state.phase == "review"
    before = parent.path.read_bytes()
    opened = datetime.now(UTC) + timedelta(seconds=1)
    times = iter((opened, opened - timedelta(microseconds=1)))
    with parent.acquire_lock():
        owner = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: next(times)
        )
        if rollback == "opening":
            owner.clock = lambda: opened + timedelta(seconds=1)
            owner.snapshot()
            owner.clock = lambda: opened
        with pytest.raises(AblationError, match="ablation-clock-precedes-progress"):
            owner.open_confirmation()
        assert parent.path.read_bytes() == before
        assert owner.state.phase == "review"
        assert not owner.state.confirmation_plans
        assert len(fixture.runner.attempts) == 18
        owner.clock = lambda: opened + timedelta(seconds=2)
        owner.open_confirmation()
        assert owner.state.phase == "confirmation"
        assert len(fixture.runner.attempts) == 18


def test_minimal_family_requires_review_and_confirms_all_neighbors(tmp_path: Path) -> None:
    fixture, profile, parent = campaign(tmp_path)
    assert len(profile.neighbors) == 2
    assert [root.exclusion for root in profile.roots].count("closure-reaches-fixed-input") == 1
    with pytest.raises(AblationError, match="ablation-calibration-review-required"):
        run(fixture, parent, "confirm")
    calibrated = run(fixture, parent)
    assert calibrated.state.phase == "review"
    assert len(fixture.runner.attempts) == 18
    assert all(block.original_counts.matches == 3 for block in calibrated.blocks)
    assert [block.candidate_counts.matches for block in calibrated.blocks] == [3, 0, 0]
    assert calibrated.confirmation().marginal_bounds is None
    resumed = run(fixture, parent, "resume")
    assert resumed.state == calibrated.state
    assert resumed.blocks == calibrated.blocks
    assert len(fixture.runner.attempts) == 18
    final = run(fixture, parent, "confirm")
    assert final.state.phase == "complete"
    report = ablation_report(final)
    assert report["status"] == "minimality-confirmed"
    assert report["confirmed"] is True
    assert len(fixture.runner.attempts) == profile.maximum_attempts
    assert all(member["numerical_gate"] for member in report["members"])
    rendered = json.dumps(report)
    assert len(report["roots"]) == len(profile.roots)
    assert all(root.context_id not in rendered for root in profile.roots)
    before = len(fixture.runner.attempts)
    assert run(fixture, parent, "resume") == final
    assert run(fixture, parent, "confirm") == final
    assert len(fixture.runner.attempts) == before
    result = profile.case_path / "results" / (final.state.run_id + ".json")
    assert load_ablation_result(result, fixture.evidence) == final


def test_redundant_neighbor_leaves_whole_minimality_unresolved(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path, redundant=True)
    assert run(fixture, parent).state.phase == "review"
    final = run(fixture, parent, "confirm")
    report = ablation_report(final)
    assert report["status"] == "unresolved"
    assert report["confirmed"] is False
    assert report["members"][0]["numerical_gate"] is True
    assert any(member["numerical_gate"] is False for member in report["members"][1:])
    assert "not standalone" in report["limits"]


def test_candidate_calibration_failure_is_terminal_without_confirmation(tmp_path: Path) -> None:
    runner = CountingRunner()
    runner.required_markers = frozenset({"B"})
    fixture, _, parent = campaign(tmp_path, runner=runner)
    final = run(fixture, parent)
    assert final.state.phase == "stopped"
    assert final.state.refusal == "calibration-failed"
    assert final.confirmation().confirmed is None
    assert final.confirmation().marginal_bounds is None
    before = len(fixture.runner.attempts)
    assert run(fixture, parent, "resume") == final
    assert len(fixture.runner.attempts) == before


def test_confirmation_rechecks_canonical_calibration_and_selection(tmp_path: Path) -> None:
    fixture, _, parent = campaign(tmp_path)
    early = snapshot_ablation(parent, fixture.store)
    review = run(fixture, parent)
    with parent.acquire_lock():
        owner = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, now)
        path = owner.state.profile.case_path / "results" / (owner.state.run_id + ".json")
        # A stale snapshot cannot hide a clock rollback before the observed attempts.
        path.write_text(early.model_dump_json(), encoding="utf-8")
        owner.clock = lambda: early.recorded_at
        with pytest.raises(AblationError, match="ablation-clock-precedes-progress"):
            owner.open_confirmation()
        path.write_text(review.model_dump_json(), encoding="utf-8")
        owner.clock = now
        child = owner.child(owner.state.members[0])
        saved = child.path.read_bytes()
        payload = json.loads(saved)
        payload["blocks"][0]["archived"] = False
        child.path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(AblationError, match="ablation-calibration-review-required"):
            owner.open_confirmation()
        child.path.write_bytes(saved)
        owner.open_confirmation()
        payload = json.loads(saved)
        payload["selection"] = {
            "checkpoint_digest": "f" * 64,
            "selected_at": owner.state.selected_at.isoformat(),
            "plan": owner.state.confirmation_plans[0].model_dump(mode="json"),
        }
        child.path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(AblationError, match="ablation-child-selection-mismatch"):
            asyncio.run(owner.confirm())
    assert len(fixture.runner.attempts) == 18


def test_snapshot_failure_preserves_execution_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _, parent = campaign(tmp_path)

    async def fail(owner: _Campaign) -> None:
        def unavailable(self: _Campaign) -> None:
            raise OSError("snapshot unavailable")

        monkeypatch.setattr(_Campaign, "snapshot", unavailable)
        raise RuntimeError("collection failed")

    monkeypatch.setattr(_Campaign, "calibrate", fail)
    with pytest.raises(RuntimeError, match="collection failed") as caught:
        run(fixture, parent)
    assert isinstance(caught.value.__cause__, OSError)
    assert not fixture.runner.attempts
