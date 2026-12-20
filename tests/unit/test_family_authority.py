"""Shared family budgets retain pending charges, pacing and a single elapsed clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ithrl.families.authority import (
    FamilyRun,
    family_capacity,
    family_pacing_delay,
    previous_members_refusal,
    remaining_attempts,
)
from ithrl.interactions.contracts import InteractionChild, InteractionError
from ithrl.interactions.engine import _Campaign
from ithrl.run_state import SamplingDispatchReservation
from native_support.comparison import CountedFixtureRunner
from native_support.interaction import campaign


def _protected_source(root: Path) -> dict[Path, bytes]:
    return {
        path: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not {".runs", "results"}.intersection(path.relative_to(root).parts)
    }


def _pending(tmp_path: Path) -> tuple[_Campaign, tuple[FamilyRun[InteractionChild], ...]]:
    now = datetime.now(UTC)
    fixture, _, parent = campaign(tmp_path, runner=CountedFixtureRunner(), clock=lambda: now)
    before = _protected_source(tmp_path / "case")
    with parent.acquire_lock():
        owned = _Campaign(fixture.evidence, fixture.prepared, parent, fixture.store, lambda: now)
        child = owned.state.members[0]
        file, plan = owned.child(child), owned.calibration_plan(child)
        with file.acquire_lock(fixture.store):
            file.admit_block(fixture.store, plan)
            file.reserve_dispatch(
                fixture.store,
                SamplingDispatchReservation(
                    block_id=plan.block_id,
                    block_digest=plan.digest,
                    schedule_position=0,
                    arm=plan.schedule[0],
                    attempt=1,
                    attempt_id="attempt-" + "f" * 32,
                    attempt_digest="f" * 64,
                    reserved_at=now,
                    provider_calls=owned.cost.provider_calls,
                    runner_seconds=owned.cost.runner_seconds,
                ),
            )
        _, runs = owned.authority._state_and_runs()
    assert fixture.runner.attempts == []
    assert _protected_source(tmp_path / "case") == before
    return owned, runs


def _capacity(
    owned: _Campaign, runs: tuple[FamilyRun[InteractionChild], ...], **changes: Any
) -> str | None:
    settings: dict[str, Any] = {
        "now": owned.state.started_at,
        "started_at": owned.state.started_at,
        "confirmation_opened_at": None,
        "freshness_seconds": 100,
        "max_provider_calls": 4,
        "max_wall_time_seconds": 10,
        "cost": owned.cost,
        "reserve": 3,
        "inter_attempt_delay_seconds": 2,
        "error": InteractionError,
        "prefix": "interaction",
    }
    settings.update(changes)
    return family_capacity(runs, **settings)


def test_remaining_work_deducts_a_pending_slot_without_dropping_its_cost(tmp_path: Path) -> None:
    owned, runs = _pending(tmp_path)
    assert len(runs) == 1
    assert remaining_attempts(runs[0], "calibration", 6) == 5
    assert remaining_attempts(runs[0], "confirmation", 14) == 14
    assert remaining_attempts(None, "calibration", 6) == 6
    # One pending call and three future calls; each future attempt needs a pause.
    assert _capacity(owned, runs) is None
    assert _capacity(owned, runs, max_provider_calls=3) == "interaction-provider-call-budget"
    # One pending second + three future seconds + three two-second pauses = ten.
    assert _capacity(owned, runs, max_wall_time_seconds=9) == "interaction-wall-time-budget"
    assert _capacity(owned, runs, reserve=0, max_wall_time_seconds=1) is None


@pytest.mark.parametrize("clock", ["naive", "backwards"])
def test_shared_capacity_rejects_an_invalid_clock_with_pending_work(
    tmp_path: Path, clock: str
) -> None:
    owned, runs = _pending(tmp_path)
    now = owned.state.started_at
    now = now.replace(tzinfo=None) if clock == "naive" else now - timedelta(microseconds=1)
    with pytest.raises(InteractionError, match="interaction-clock-invalid"):
        _capacity(owned, runs, now=now)


def test_pending_work_cannot_renew_the_common_confirmation_deadline(tmp_path: Path) -> None:
    owned, runs = _pending(tmp_path)
    opened = owned.state.started_at
    assert _capacity(owned, runs, confirmation_opened_at=opened, freshness_seconds=11) is None
    assert (
        _capacity(owned, runs, confirmation_opened_at=opened, freshness_seconds=10)
        == "interaction-confirmation-freshness"
    )


def test_previous_member_must_have_a_block_for_the_current_phase(tmp_path: Path) -> None:
    owned, runs = _pending(tmp_path)
    for available in ((), runs):
        assert (
            previous_members_refusal(
                owned.state.members,
                available,
                member_index=1,
                role="confirmation",
                prefix="interaction",
            )
            == "interaction-earlier-member-incomplete"
        )


def test_global_pacing_refuses_a_clock_before_recorded_progress(tmp_path: Path) -> None:
    from native_support.interaction import run

    fixture, _, parent = campaign(tmp_path)
    review = run(fixture, parent)
    before = len(fixture.runner.attempts)
    source = _protected_source(tmp_path / "case")
    with parent.acquire_lock():
        owned = _Campaign(
            fixture.evidence, fixture.prepared, parent, fixture.store, lambda: datetime.now(UTC)
        )
        _, runs = owned.authority._state_and_runs()
        latest = max(
            item.observation.recorded_at for block in review.blocks for item in block.attempts
        )
        with pytest.raises(InteractionError, match="interaction-clock-precedes-progress"):
            family_pacing_delay(
                runs,
                now=latest - timedelta(microseconds=1),
                delay=2,
                error=InteractionError,
                prefix="interaction",
            )
    assert len(fixture.runner.attempts) == before == 12
    assert _protected_source(tmp_path / "case") == source
