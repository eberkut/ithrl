"""Logical recovery prototype, not a native or production family runner.

JSON round trips below model durable ordering only. They establish no filesystem
atomicity, locking, concurrent-writer safety, harness qualification, or inference.
A future family owner would authorize strict collection-only two-arm children over
existing collection machinery; it must not reinterpret comparison verdicts or add
several confirmations to an existing comparison run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any


class Refusal(ValueError):
    """A logical recovery or admission boundary was not established."""


@dataclass(frozen=True)
class Child:
    name: str
    cells: tuple[str, str]
    alpha: float = 0.025
    budget: int = 12


@dataclass(frozen=True)
class Selection:
    kind: str = "alternatives"
    source: str = "synthetic-source-v1"
    target: str = "synthetic-target-v1"
    profile: str = "synthetic-collection-only"
    children: tuple[Child, ...] = (
        Child("alternative-a", ("O_a", "A")),
        Child("alternative-b", ("O_b", "B")),
    )
    n: int = 2
    calibration_n: int = 1
    seeds: tuple[int, ...] = (11, 23)
    alpha: float = 0.05
    parent_budget: int = 24
    pause: int = 2
    attempt_seconds: int = 1
    confirmation_window: int = 25


def _copy(value: Any) -> Any:
    return json.loads(json.dumps(value, sort_keys=True))


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class Family:
    """An in-memory event model with immutable selected plans and fake observations."""

    def __init__(self, selection: Selection = Selection()) -> None:
        cells = [cell for child in selection.children for cell in child.cells]
        if (
            len(set(cells)) != len(cells)
            or len({child.name for child in selection.children}) != len(selection.children)
            or len(selection.seeds) != len(selection.children)
            or sum(child.budget for child in selection.children) > selection.parent_budget
            or sum(child.alpha for child in selection.children) > selection.alpha + 1e-12
            or selection.n < 1
            or selection.calibration_n < 1
        ):
            raise Refusal("invalid-fixed-selection-or-allocation")
        self.selection = selection
        frozen = _copy(asdict(selection))
        family_id = _digest(frozen)
        self.state: dict[str, Any] = {
            "selection": frozen,
            "family_id": family_id,
            "discovery_closed": True,
            "plans_committed": True,
            "reservations": [],
            "observations": [],
            "next_at": 0,
            "deadline": None,
            "reviewed": False,
            "result": None,
        }
        self.slots = [
            {
                "family_id": family_id,
                "plan_id": _digest([family_id, child.name, selection.seeds[index]]),
                "child": child.name,
                "cell": cell,
                "stage": stage,
                "sample": sample,
            }
            for stage, n in (("calibration", selection.calibration_n), ("final", selection.n))
            for index, child in enumerate(selection.children)
            for sample in range(n)
            for cell in child.cells
        ]
        for index, slot in enumerate(self.slots):
            slot["attempt_id"] = f"{family_id}-{index}"

    def checkpoint(self) -> dict[str, Any]:
        return _copy(self.state)

    @classmethod
    def reload(cls, saved: dict[str, Any], selection: Selection = Selection()) -> Family:
        family = cls(selection)
        if saved["selection"] != family.state["selection"]:
            raise Refusal("selection-changed")
        family.state = _copy(saved)
        family.reconcile()
        return family

    def reconcile(self) -> None:
        """Rebuild caches from observations, refusing unresolved dispatches."""
        state = self.state
        if (
            state["selection"] != _copy(asdict(self.selection))
            or not state["discovery_closed"]
            or not state["plans_committed"]
        ):
            raise Refusal("selection-or-committed-plans-changed")
        if state["family_id"] != _digest(state["selection"]):
            raise Refusal("foreign-family")
        self._validate_opening()
        reservations = state["reservations"]
        if reservations != self.slots[: len(reservations)]:
            raise Refusal("foreign-wrong-cell-or-duplicate-reservation")
        seen: set[str] = set()
        for observation in state["observations"]:
            attempt_id = observation["attempt_id"]
            if attempt_id in seen:
                raise Refusal("duplicate-observation")
            seen.add(attempt_id)
            expected = next((r for r in reservations if r["attempt_id"] == attempt_id), None)
            if expected is None or any(
                observation[key] != value for key, value in expected.items()
            ):
                raise Refusal("foreign-or-wrong-cell-observation")
            calls = observation["calls"]
            if calls is not None and (type(calls) is not int or not 0 <= calls <= 2):
                raise Refusal("invalid-call-count")
        if seen != {r["attempt_id"] for r in reservations}:
            raise Refusal("unresolved-reservation-no-redispatch")
        state["counts"] = self.counts()
        # Cached/terminal counts are derived again, never trusted as the denominator.
        if state["result"] is not None and state["result"]["counts"] != state["counts"]:
            raise Refusal("terminal-count-mismatch")
        if state["result"] is not None:
            status = state["result"]["status"]
            canonical = self._terminal_result(status)
            if status == "complete-collection":
                self._require_complete_collection()
            if json.dumps(state["result"], sort_keys=True) != json.dumps(canonical, sort_keys=True):
                raise Refusal("terminal-derived-fields-mismatch")
        # An authoritative error closes the family even if the process crashed
        # before persisting its derived terminal summary.
        if any(not observation["valid"] for observation in state["observations"]):
            state["result"] = self._terminal_result("incomplete-operational-error")

    def counts(self) -> dict[str, dict[str, int]]:
        return {
            cell: {
                "valid": sum(
                    o["valid"]
                    for o in self.state["observations"]
                    if o["stage"] == "final" and o["cell"] == cell
                ),
                "matches": sum(
                    o["valid"] and o["match"]
                    for o in self.state["observations"]
                    if o["stage"] == "final" and o["cell"] == cell
                ),
            }
            for child in self.selection.children
            for cell in child.cells
        }

    def _validate_opening(self) -> None:
        deadline, reviewed = self.state["deadline"], self.state["reviewed"]
        if deadline is None:
            if reviewed is not False or any(
                slot["stage"] == "final" for slot in self.state["reservations"]
            ):
                raise Refusal("incoherent-confirmation-opening")
            return
        calibration = [o for o in self.state["observations"] if o["stage"] == "calibration"]
        if (
            type(deadline) is not int
            or reviewed is not True
            or not self._calibration_ready(calibration)
        ):
            raise Refusal("incoherent-confirmation-opening")

    def _calibration_ready(self, calibration: list[dict[str, Any]]) -> bool:
        required = 2 * len(self.selection.children) * self.selection.calibration_n
        return len(calibration) == required and all(o["valid"] for o in calibration)

    def charges(self) -> dict[str, int]:
        observations = {o["attempt_id"]: o for o in self.state["observations"]}
        charges = {child.name: 0 for child in self.selection.children}
        for reservation in self.state["reservations"]:
            observation = observations.get(reservation["attempt_id"])
            calls = observation["calls"] if observation else None
            charges[reservation["child"]] += 2 if calls is None else calls
        return charges

    def open_confirmation(self, now: int, *, semantic_review: bool) -> None:
        self.reconcile()
        if self.state["deadline"] is not None:
            raise Refusal("confirmation-window-already-open")
        calibration = [o for o in self.state["observations"] if o["stage"] == "calibration"]
        if not self._calibration_ready(calibration):
            raise Refusal("calibration-incomplete-or-invalid")
        if not semantic_review:
            raise Refusal("practical-semantic-review-required")
        # Calibration is separate. Interaction has no order/rate gate; zero positive
        # calibration matches are allowed. Optional alternative match gates are absent.
        deadline = now + self.selection.confirmation_window
        self.admit(now, deadline=deadline)
        self.state["reviewed"] = True
        self.state["deadline"] = deadline

    def admit(self, now: int, *, deadline: int | None = None) -> None:
        remaining = self.slots[len(self.state["reservations"]) :]
        charges = self.charges()
        for child in self.selection.children:
            worst = charges[child.name] + 2 * sum(s["child"] == child.name for s in remaining)
            if worst > child.budget:
                raise Refusal("fixed-child-budget-exhausted")
        if sum(charges.values()) + 2 * len(remaining) > self.selection.parent_budget:
            raise Refusal("parent-budget-exhausted")
        deadline = self.state["deadline"] if deadline is None else deadline
        if deadline is not None and remaining:
            finish = (
                max(now, self.state["next_at"])
                + len(remaining) * self.selection.attempt_seconds
                + (len(remaining) - 1) * self.selection.pause
            )
            if finish >= deadline:
                raise Refusal("remaining-family-exceeds-frozen-deadline")

    def reserve(self, now: int) -> dict[str, Any]:
        self.reconcile()
        if self.state["result"] is not None:
            raise Refusal("terminal-no-new-dispatch")
        index = len(self.state["reservations"])
        if index == len(self.slots):
            raise Refusal("fixed-n-no-oversampling")
        slot = self.slots[index]
        if slot["stage"] == "final" and self.state["deadline"] is None:
            raise Refusal("confirmation-not-open")
        self.admit(now)
        if now < self.state["next_at"]:
            raise Refusal("global-pacing-not-elapsed")
        self.state["reservations"].append(_copy(slot))
        self.state["next_at"] = now + self.selection.attempt_seconds + self.selection.pause
        return slot

    def observe(
        self,
        reservation: dict[str, Any],
        *,
        valid: bool = True,
        match: bool = True,
        calls: int | None = 1,
    ) -> None:
        # Append is the simulated durable outcome record, before any cached summary.
        self.state["observations"].append(
            {**reservation, "valid": valid, "match": match, "calls": calls}
        )
        self.reconcile()

    def _terminal_result(self, status: str) -> dict[str, Any]:
        if type(status) is not str or status not in {
            "complete-collection",
            "incomplete-operational-error",
        }:
            raise Refusal("unsupported-terminal-status")
        return {
            "status": status,
            "counts": self.counts(),
            "charges": self.charges(),
            "family_inference": False,
            "completed_members": "descriptive-or-conditional-only",
        }

    def _require_complete_collection(self) -> None:
        if (
            self.state["reservations"] != self.slots
            or any(cell["valid"] != self.selection.n for cell in self.counts().values())
            or self.state["deadline"] is None
        ):
            raise Refusal("incomplete-family-no-promotion")

    def finish(self, status: str = "complete-collection") -> dict[str, Any]:
        self.reconcile()
        if self.state["result"] is not None:
            return _copy(self.state["result"])
        if status == "complete-collection":
            self._require_complete_collection()
        result = self._terminal_result(status)
        self.state["result"] = result
        return _copy(result)


def _calibrated(selection: Selection = Selection(), *, review: bool = True) -> tuple[Family, int]:
    family = Family(selection)
    now = 0
    for _ in range(2 * len(selection.children) * selection.calibration_n):
        slot = family.reserve(now)
        family.observe(slot, match=False)
        now = family.state["next_at"]
    family.open_confirmation(now - selection.pause, semantic_review=review)
    return family, now


def _refusal(action: Any) -> str:
    try:
        action()
    except Refusal as error:
        return str(error)
    raise AssertionError("expected refusal")


def _reference_accounting(state: dict[str, Any]) -> dict[str, int]:
    """Independent observed/pending accounting, without using Family caches or flags."""
    actual = {o["attempt_id"]: o["calls"] for o in state["observations"]}
    observed_known = sum(value for value in actual.values() if value is not None)
    unknown = sum(value is None for value in actual.values())
    pending = sum(r["attempt_id"] not in actual for r in state["reservations"])
    return {
        "unique_observations": len(actual),
        "actual_known_calls": observed_known,
        "unknown_observations": unknown,
        "pending_attempts": pending,
        "conservative_calls": observed_known + 2 * (pending + unknown),
    }


def _exercise(selection: Selection) -> dict[str, Any]:
    family, now = _calibrated(selection)
    traces: dict[str, Any] = {}
    before = family.checkpoint()
    family = Family.reload(before, selection)
    traces["before_reservation_crash"] = {
        "reservation_count_unchanged": len(family.state["reservations"]) == 4,
        "next_attempt": family.slots[4]["attempt_id"],
    }
    traces["pacing_boundary"] = {
        "one_second_early": _refusal(lambda: family.reserve(now - 1)),
        "next_at": family.state["next_at"],
        "deadline": family.state["deadline"],
    }
    slot = family.reserve(now)
    pending = family.checkpoint()
    traces["after_reservation_without_observation"] = {
        "resume": _refusal(lambda: Family.reload(pending, selection)),
        "accounting": _reference_accounting(pending),
    }
    family.observe(slot)
    after_observation = family.checkpoint()
    after_observation["counts"] = {"stale": True}
    recovered = Family.reload(after_observation, selection)
    traces["after_observation_before_cache"] = {
        "reservation_count": len(recovered.state["reservations"]),
        "valid_final_count": sum(c["valid"] for c in recovered.counts().values()),
        "accounting": _reference_accounting(recovered.state),
    }
    traces["freshness_resume"] = {
        "deadline_preserved": recovered.state["deadline"] == before["deadline"],
        "late_resume": _refusal(lambda: recovered.reserve(recovered.state["next_at"] + 1)),
        "cannot_reopen": _refusal(lambda: recovered.open_confirmation(now, semantic_review=True)),
    }
    corruptions: tuple[tuple[str, Callable[[dict[str, Any]], None]], ...] = (
        ("foreign", lambda saved: saved["observations"][0].update(family_id="other")),
        ("wrong_cell", lambda saved: saved["observations"][0].update(cell="foreign-cell")),
        ("duplicate", lambda saved: saved["observations"].append(saved["observations"][0])),
    )
    for name, mutate in corruptions:
        corrupt = family.checkpoint()
        mutate(corrupt)
        traces[name] = _refusal(lambda corrupt=corrupt: Family.reload(corrupt, selection))
    partial = Family.reload(family.checkpoint(), selection)
    # Finish one child, then stop the second: no partial family promotion.
    while len(partial.state["reservations"]) < 8:
        partial.observe(partial.reserve(partial.state["next_at"]))
    partial_slot = partial.reserve(partial.state["next_at"])
    partial.state["observations"].append(
        {**partial_slot, "valid": False, "match": False, "calls": None}
    )
    # Simulate a crash after the durable error but before counts or terminal cache.
    crashed_invalid = partial.checkpoint()
    partial = Family.reload(crashed_invalid, selection)
    traces["after_invalid_observation_before_terminal_cache"] = {
        "stored_result_before_reload": crashed_invalid["result"],
        "recovered_status": partial.state["result"]["status"],
        "reservation_count": len(partial.state["reservations"]),
        "next_dispatch": _refusal(lambda: partial.reserve(partial.state["next_at"])),
        "accounting": _reference_accounting(partial.state),
    }
    traces["partial_family"] = {
        "result": partial.finish(),
        "accounting": _reference_accounting(partial.state),
        "next_dispatch": _refusal(lambda: partial.reserve(partial.state["next_at"])),
    }
    while len(family.state["reservations"]) < len(family.slots):
        if len(family.state["reservations"]) == 8:
            family = Family.reload(family.checkpoint(), selection)
            traces["child_advancement_resume"] = {
                "deadline": family.state["deadline"],
                "next_at": family.state["next_at"],
                "early_dispatch": _refusal(
                    lambda family=family: family.reserve(family.state["next_at"] - 1)
                ),
            }
        slot = family.reserve(family.state["next_at"])
        family.observe(slot)
    result = family.finish()
    resumed = Family.reload(family.checkpoint(), selection)
    traces["terminal_nonreplay"] = {
        "stored_result_unchanged": resumed.finish() == result,
        "reservation_count": len(resumed.state["reservations"]),
        "new_dispatch": _refusal(lambda: resumed.reserve(resumed.state["next_at"])),
        "accounting": _reference_accounting(resumed.state),
    }
    empty = Family(selection)
    forged = empty.checkpoint()
    forged["result"] = empty._terminal_result("complete-collection")
    completion_refusals = {
        "empty_forged_result": _refusal(lambda: Family.reload(forged, selection)),
    }
    for key, value in (("reviewed", False), ("deadline", None)):
        corrupt = resumed.checkpoint()
        corrupt[key] = value
        completion_refusals[f"missing_{key}"] = _refusal(
            lambda corrupt=corrupt: Family.reload(corrupt, selection)
        )
    traces["forged_cached_completion"] = completion_refusals
    corrupt_openings: dict[str, Any] = {}
    for name, key, value in (
        ("missing_review", "reviewed", False),
        ("numeric_review", "reviewed", 1),
        ("boolean_deadline", "deadline", True),
        ("fractional_deadline", "deadline", 35.5),
        ("missing_deadline", "deadline", None),
    ):
        corrupt = _copy(before)
        corrupt[key] = value
        reload_refusal = _refusal(lambda corrupt=corrupt: Family.reload(corrupt, selection))
        live = Family(selection)
        live.state = _copy(corrupt)
        reserve_refusal = _refusal(lambda live=live: live.reserve(live.state["next_at"]))
        if live.checkpoint() != corrupt:
            raise AssertionError("corrupt-opening-dispatched-or-mutated-state")
        corrupt_openings[name] = {
            "reload": reload_refusal,
            "reserve": reserve_refusal,
            "checkpoint_unchanged": True,
        }
    traces["corrupted_resumed_opening"] = corrupt_openings
    forged_terminal_fields: dict[str, dict[str, str]] = {}
    for name, fields in (
        ("zero_charges", {"charges": dict.fromkeys(resumed.charges(), 0)}),
        ("inference_claim", {"family_inference": True}),
        ("numeric_inference_flag", {"family_inference": 0}),
        ("member_claim", {"completed_members": "confirmed"}),
        ("unsupported_status", {"status": "confirmed"}),
        (
            "zero_charges_and_inference",
            {"charges": dict.fromkeys(resumed.charges(), 0), "family_inference": True},
        ),
    ):
        corrupt = resumed.checkpoint()
        corrupt["result"].update(fields)
        reload_refusal = _refusal(lambda corrupt=corrupt: Family.reload(corrupt, selection))
        live = Family(selection)
        live.state = _copy(corrupt)
        forged_terminal_fields[name] = {
            "reload": reload_refusal,
            "finish": _refusal(lambda live=live: live.finish()),
        }
    traces["forged_terminal_fields"] = forged_terminal_fields
    reference = _reference_accounting(resumed.state)
    if (
        reference["unique_observations"] != 12
        or reference["actual_known_calls"] != 12
        or reference["conservative_calls"] != sum(resumed.charges().values())
        or any(c["valid"] != selection.n for c in resumed.counts().values())
    ):
        raise AssertionError("complete-family-reference-mismatch")
    pending_reference = _reference_accounting(pending)
    if pending_reference["pending_attempts"] != 1 or pending_reference["conservative_calls"] != 6:
        raise AssertionError("pending-conservative-reference-mismatch")
    traces["calibration_policy"] = {
        "valid_calibration_observations": 4,
        "positive_matches": 0,
        "separate_from_final_denominators": True,
        "interaction_order_or_rate_gate": False,
        "alternative_match_gate": "optional-not-enabled-in-this-design-check",
        "review_required": _refusal(lambda: _calibrated(selection, review=False)),
    }
    changed = family.checkpoint()
    changed["selection"]["seeds"][0] += 1
    traces["selection_frozen"] = _refusal(lambda: Family.reload(changed, selection))
    unequal = replace(
        selection,
        children=(
            replace(selection.children[0], budget=11),
            replace(selection.children[1], budget=13),
        ),
    )
    traces["budget_boundary"] = {
        "allocated": sum(child.budget for child in selection.children),
        "parent_24": "admitted-before-first-dispatch",
        "unused_child_budget_not_transferable": _refusal(lambda: Family(unequal).reserve(0)),
        "parent_23": _refusal(lambda: Family(Selection(parent_budget=23))),
        "confirmation_window_25": "whole-family-admitted",
        "confirmation_window_24": _refusal(
            lambda: _calibrated(replace(selection, confirmation_window=24))
        ),
    }
    short_selection = replace(selection, confirmation_window=24)
    unopened = Family(short_selection)
    for _ in range(2 * len(selection.children) * selection.calibration_n):
        unopened.observe(unopened.reserve(unopened.state["next_at"]), match=False)
    before_rejection = unopened.checkpoint()
    rejection = _refusal(
        lambda: unopened.open_confirmation(
            unopened.state["next_at"] - selection.pause, semantic_review=True
        )
    )
    if unopened.checkpoint() != before_rejection:
        raise AssertionError("rejected-opening-mutated-checkpoint")
    reopened = Family.reload(unopened.checkpoint(), short_selection)
    if reopened.checkpoint() != before_rejection:
        raise AssertionError("rejected-opening-reload-mutated-checkpoint")
    # Let calibration's pacing pause elapse before opening the same frozen window.
    reopened.open_confirmation(reopened.state["next_at"], semantic_review=True)
    reopened.observe(reopened.reserve(reopened.state["next_at"]))
    traces["rejected_opening_recovery"] = {
        "refusal": rejection,
        "checkpoint_unchanged": True,
        "reload_remains_unopened": before_rejection["deadline"] is None
        and before_rejection["reviewed"] is False,
        "opening_after_pacing_admitted": reopened.state["reviewed"],
        "final_observations_after_recovery": sum(
            cell["valid"] for cell in reopened.counts().values()
        ),
    }
    return {
        "scope": "synthetic logical checkpoint/reload only",
        "selection": before["selection"],
        "traces": traces,
        "complete_result": result,
        "limits": [
            "No filesystem atomicity or concurrent-writer proof",
            "No production child-state implementation or native qualification",
            "No statistical family verdict; calibration is not confirmation",
        ],
    }


def run_lifecycle() -> dict[str, Any]:
    """Exercise two separate synthetic families, without native, provider or disk state.

    These are future strict child-procedure contracts, not a way to reuse existing
    comparison calibration or verdicts. The legacy positive calibration gate
    (at least one match) is not neutral collection and must not be repurposed.
    Each child has exactly one balanced final
    block. Freshness bounds elapsed time; stationarity throughout that window is
    an explicit experimental assumption and is not established by this simulation.
    """
    alternatives = Selection()
    interaction = Selection(
        kind="interaction",
        children=(
            Child("interaction-upper", ("I11", "I10")),
            Child("interaction-lower", ("I01", "I00")),
        ),
    )
    return {"alternatives": _exercise(alternatives), "interaction": _exercise(interaction)}
