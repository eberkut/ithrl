"""Hydrated sampled children reject family histories without their frozen owner."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from ithrl.observations import SamplingBlockPlan, sampling_schedule
from ithrl.run_state import SampledRunState
from unit.test_family_collection import _collect, _family


@pytest.mark.parametrize(
    "fault",
    [
        "missing-owner",
        "calibration",
        "algorithm",
        "approval",
        "arm",
        "block-calls",
        "block-chronology",
    ],
)
def test_family_history_rejects_unrelated_authority_after_json_hydration(
    tmp_path: Path, fault: str
) -> None:
    fixture, prepared, file, authority, plan = _family(tmp_path)
    assert _collect(fixture, prepared, file, plan, authority).complete
    with file.acquire_lock(fixture.store):
        current = file.load(fixture.store)
    data = json.loads(current.model_dump_json())
    message = "frozen run authority"
    if fault == "missing-owner":
        data["family_collection"] = None
        message = "owning collection procedure"
    elif fault == "calibration":
        data["calibration_observation_ids"] = ["foreign-calibration"]
    elif fault == "algorithm":
        data["family_collection"]["freshness_seconds"] += 1
    elif fault == "approval":
        extra = json.loads(current.approvals[0].model_dump_json())
        extra["approval_id"] = "foreign-extension"
        extra["allowance"]["max_wall_time_seconds"] += 1
        data["approvals"].append(extra)
    elif fault == "arm":
        data["blocks"][0]["plan"]["candidate_identity"]["execution_plan_digest"] = "f" * 64
        message = "one exact execution identity"
    elif fault == "block-calls":
        data["blocks"][0]["plan"]["provider_calls_per_attempt"] = 1
        message = "exact run profile call bound"
    else:
        data["blocks"][0]["plan"]["frozen_at"] = (
            current.started_at - timedelta(seconds=1)
        ).isoformat()
        message = "run chronology"
    with pytest.raises(ValidationError, match=message):
        SampledRunState.model_validate_json(json.dumps(data))
    assert len(fixture.runner.attempts) == 3


def test_family_member_cannot_restart_calibration_in_a_second_block(tmp_path: Path) -> None:
    fixture, prepared, file, authority, plan = _family(tmp_path, mode="member")
    assert _collect(fixture, prepared, file, plan, authority).complete
    with file.acquire_lock(fixture.store):
        file.archive_block(fixture.store)
        current = file.load(fixture.store)
    data = json.loads(current.model_dump_json())
    repeated = json.loads(json.dumps(data["blocks"][0]))
    repeated["plan"]["block_id"] = "repeated-calibration"
    repeated["observations"] = []
    repeated["archived"] = False
    data["blocks"].append(repeated)
    with pytest.raises(ValidationError, match="calibration then one confirmation"):
        SampledRunState.model_validate_json(json.dumps(data))
    assert len(fixture.runner.attempts) == 6


@pytest.mark.parametrize("overflow", [False, True])
def test_family_discovery_preserves_initial_calibration_and_eight_screen_limit(
    tmp_path: Path, overflow: bool
) -> None:
    fixture, prepared, file, authority, plan = _family(tmp_path)
    assert _collect(fixture, prepared, file, plan, authority).complete
    with file.acquire_lock(fixture.store):
        file.archive_block(fixture.store)
        current = file.load(fixture.store)
    data = json.loads(current.model_dump_json())
    for index in range(9 if overflow else 1):
        next_plan = SamplingBlockPlan.model_validate(
            {
                **plan.model_dump(),
                "block_id": f"extra-{index}",
                "role": "discovery" if overflow else "calibration",
                "schedule": sampling_schedule(3, 3, plan.schedule_seed)
                if overflow
                else plan.schedule,
            }
        )
        data["blocks"].append(
            {"plan": json.loads(next_plan.model_dump_json()), "observations": [], "archived": True}
        )
    message = "eight screens" if overflow else "initial calibration then exploration"
    with pytest.raises(ValidationError, match=message):
        SampledRunState.model_validate_json(json.dumps(data))
    assert len(fixture.runner.attempts) == 3
