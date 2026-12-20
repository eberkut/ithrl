"""Provider-free family identity validation and durable alternatives collection."""

from __future__ import annotations

from typing import Any

import pytest

from ithrl.alternatives.storage import AlternativesStateFile
from ithrl.context import content_digest
from ithrl.experiment import SampledFamilyCollectionPlan, _family_collection_digest
from native_support.alternatives import campaign, run
from native_support.comparison import ComparisonFixture
from unit.test_family_collection import _procedure

pytestmark = pytest.mark.benchmark


@pytest.mark.parametrize("working_set", [1, 32], ids=["one-family", "many-families"])
def test_repeated_family_identity(benchmark: Any, working_set: int) -> None:
    original = _procedure()
    plans = tuple(
        original.model_copy(update={"family_digest": f"{index:064x}"})
        for index in range(working_set)
    )
    sources = tuple(plan.model_dump_json() for plan in plans)
    expected = tuple(content_digest(plan.model_dump(mode="json")) for plan in plans)

    def hydrate() -> tuple[str, ...]:
        return tuple(
            SampledFamilyCollectionPlan.model_validate_json(sources[index % working_set]).digest
            for index in range(128)
        )

    def setup() -> tuple[tuple[()], dict[str, object]]:
        _family_collection_digest.cache_clear()
        for plan in plans:
            _ = plan.digest
        return (), {}

    result = benchmark.pedantic(hydrate, setup=setup, rounds=10, iterations=1)
    assert result == tuple(expected[index % working_set] for index in range(128))


def test_complete_alternatives_family(
    benchmark: Any, tmp_path_factory: pytest.TempPathFactory
) -> None:
    def setup() -> tuple[tuple[ComparisonFixture, AlternativesStateFile], dict[str, object]]:
        fixture, _, state = campaign(tmp_path_factory.mktemp("alternatives"))
        return (fixture, state), {}

    def collect(fixture: ComparisonFixture, state: AlternativesStateFile) -> tuple[str, str, int]:
        discovery = run(fixture, state)
        completed = run(fixture, state, "confirm")
        return discovery.state.phase, completed.state.phase, len(fixture.runner.attempts)

    result = benchmark.pedantic(collect, setup=setup, rounds=3, iterations=1)
    assert result == ("review", "complete", 23)
