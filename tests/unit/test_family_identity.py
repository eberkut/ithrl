"""Family identity follows immutable field values across reconstruction and copies."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ithrl.context import content_digest
from ithrl.experiment import SampledFamilyCollectionPlan
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.text_sections import TEXT_SECTION_POLICY_DIGEST, TextSectionRemoval
from unit.test_family_collection import _procedure


def test_family_identity_survives_json_hydration_and_copy_without_stale_values() -> None:
    original = _procedure()
    expected = content_digest(original.model_dump(mode="json"))
    assert original.digest == expected
    for copied in (
        SampledFamilyCollectionPlan.model_validate_json(original.model_dump_json()),
        original.model_copy(),
        original.model_copy(deep=True),
    ):
        assert copied.digest == expected
    updated = original.model_copy(update={"freshness_seconds": original.freshness_seconds + 1})
    assert updated.digest == content_digest(updated.model_dump(mode="json"))
    assert updated.digest != expected
    assert original.digest == expected


def test_family_identity_tracks_frozen_paragraph_background_on_copies() -> None:
    original = _procedure()
    original_digest = original.digest
    background = TextMutation(
        edits=(
            TextSectionRemoval(
                context_id="context",
                content_index=0,
                original_text_digest="a" * 64,
                policy_digest=TEXT_SECTION_POLICY_DIGEST,
                section_ids=("section-" + "b" * 64,),
            ),
        )
    )
    copied = original.model_copy(update={"background": background})
    assert copied.digest == content_digest(copied.model_dump(mode="json"))
    assert copied.digest != original_digest
    assert original.digest == original_digest


@pytest.mark.parametrize(("slot", "cells"), [("cells-1", ("11", "10")), ("cells-2", ("01", "00"))])
def test_family_identity_binds_interaction_reference_and_cell_mapping(
    slot: str, cells: tuple[str, str]
) -> None:
    original = _procedure("member")
    plan = SampledFamilyCollectionPlan.model_validate(
        {
            **original.model_dump(),
            "slot": slot,
            "cell_pair": cells,
            "reference": ContextSelection(removed_context_ids=("component-a",)),
        }
    )
    restored = SampledFamilyCollectionPlan.model_validate_json(plan.model_dump_json())
    assert restored == plan
    assert restored.digest == content_digest(plan.model_dump(mode="json"))
    assert restored.digest != original.digest
    changed = SampledFamilyCollectionPlan.model_validate(
        {**plan.model_dump(), "reference": ContextSelection()}
    )
    assert changed.digest != plan.digest


@pytest.mark.parametrize(
    "changes",
    [
        {"slot": "cells-1"},
        {"slot": "cells-1", "reference": ContextSelection()},
        {"slot": "cells-1", "cell_pair": ("01", "00"), "reference": ContextSelection()},
        {"slot": "cells-2", "cell_pair": ("11", "10"), "reference": ContextSelection()},
        {"cell_pair": ("11", "10")},
        {"reference": ContextSelection()},
    ],
)
def test_collection_refuses_foreign_cell_mappings(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SampledFamilyCollectionPlan.model_validate({**_procedure("member").model_dump(), **changes})
