"""Both reviewed workflows require a committed transition before dispatch."""

from __future__ import annotations

import sys
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest

from ithrl.ablation import engine as ablation_engine
from ithrl.interactions import engine as interaction_engine
from native_support import ablation, interaction


@pytest.mark.skipif(
    sys.platform != "linux", reason="real families require atomic no-replace publication"
)
@pytest.mark.parametrize("workflow", ["ablation", "interaction"])
def test_confirm_requires_a_committed_transition_before_dispatch(
    tmp_path: Path, workflow: str
) -> None:
    if workflow == "ablation":
        fixture, _, parent = ablation.campaign(tmp_path)
        run = partial(ablation.run, fixture, parent)
        owner = ablation_engine._Campaign
    else:
        fixture, _, parent = interaction.campaign(tmp_path)
        run = partial(interaction.run, fixture, parent)
        owner = interaction_engine._Campaign

    review = run()
    assert review.state.phase == "review"
    before = parent.path.read_bytes()
    attempts = tuple(fixture.runner.attempts)
    # A request to confirm is insufficient if the opener did not publish the plans.
    with patch.object(owner, "open_confirmation", return_value=None) as opener:
        result = run("confirm")

    opener.assert_called_once_with()
    assert result.state == review.state
    assert result.runs == review.runs
    assert result.blocks == review.blocks
    assert parent.path.read_bytes() == before
    assert tuple(fixture.runner.attempts) == attempts
