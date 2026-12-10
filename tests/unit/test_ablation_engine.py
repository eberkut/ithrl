"""A complete fixed family owns calibration, reviewed confirmation and non-replay."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ithrl.ablation.contracts import AblationError
from ithrl.ablation.results import ablation_report, load_ablation_result
from native_support.ablation import campaign, run
from native_support.comparison import CountingRunner

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="real family fixtures require atomic no-replace publication"
)


@pytest.mark.parametrize("rollback", ["opening", "publication"])
def test_clock_rollback_during_review_leaves_confirmation_uncommitted(
    tmp_path: Path,
    rollback: str,
) -> None:
    from ithrl.ablation.engine import _Campaign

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
