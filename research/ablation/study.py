"""Provider-free ablation examples and prospective fixed-family cost calculations."""

# Assertions check constructed examples and mathematical invariants, not runtime security.
# ruff: noqa: S101

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import sys
from functools import cache
from math import comb, fsum, isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, override

from ithrl.behavior import FinalResponseTarget, evaluate_target
from ithrl.comparison.contracts import (
    ComparisonCalibration,
    ComparisonConfiguration,
    ComparisonConfirmation,
    ComparisonLimits,
)
from ithrl.comparison.engine import (
    comparison_budget_bounds,
    comparison_budget_refusal,
    prepare_comparison,
)
from ithrl.context import ContextGraph, content_digest
from ithrl.execution import ResourceLimits
from ithrl.execution.budget import SamplingAttemptCost, sampling_freshness_refusal
from ithrl.experiment import (
    FakeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    SamplingArmTarget,
    StructuralOracleConfig,
)
from ithrl.measurement import RunnerExecutionError, normalize_run_result, observe_once
from ithrl.mutation import ContextSelection, TextAppend, TextMutation
from ithrl.observations import ObservationOutcome, ObservationStore
from ithrl.results.validation import loads_json
from ithrl.runner import PreparedAttempt
from ithrl.runner.contracts import RunnerError, RunnerErrorCode, RunResult
from ithrl.runner.fake import FakeRunner
from ithrl.statistics import BinomialSample, confirm_exact_change
from ithrl.synthetic import extract_inference
from ithrl.workflow import PreparedExperiment, prepare_experiment

if not __debug__:
    raise SystemExit("Ablation study requires assertions enabled; do not use Python optimization.")

FAMILY_ALPHA = 0.05
CONTRASTS = 4
ALPHA = FAMILY_ALPHA / CONTRASTS
CONFIRMATION = 20
FRONTIER_COUNTS = (20, 40, 60, 80)
RATE_GRID = ((1.0, 0.0), (0.95, 0.05), (0.9, 0.1), (0.8, 0.2), (0.7, 0.3), (0.5, 0.5))
MINIMUM_EFFECT = 0.1
REFERENCE = Path(__file__).with_name("results.json")
ORIGINAL_RESULT_DIGEST = "2d0ebc3e59fe96ba82de6c0f9a7b74288a8369219b79750b3fcd26ac6f9c91d3"
PARAGRAPH_ORIGINAL = "KEEP-A\n\nREMOVE-OLD\n\nREMOVE-NEW\n\nKEEP-Z"
PARAGRAPH_REFERENCE = "KEEP-A\n\nREMOVE-NEW\n\nKEEP-Z"
PARAGRAPH_UNION = "KEEP-A\n\nKEEP-Z"


def configuration(
    reference: ContextSelection,
    candidate: ContextSelection,
    *,
    provider_calls: int = 0,
    timeout: int = 1,
) -> ComparisonConfiguration:
    """One directed pair, not an implementation of a comparison-family controller."""

    three = SamplingArmTarget(required_valid=3, max_attempts=3)
    twenty = SamplingArmTarget(required_valid=CONFIRMATION, max_attempts=CONFIRMATION)
    return ComparisonConfiguration(
        objective="degradation",
        reference=reference,
        candidate=candidate,
        calibration=ComparisonCalibration(
            reference=three,
            candidate=three,
            positive_minimum_matches=2,
            negative_maximum_matches=1,
        ),
        confirmation=ComparisonConfirmation(reference=twenty, candidate=twenty, alpha=ALPHA),
        minimum_effect=MINIMUM_EFFECT,
        seed=61,
        eligibility_policy="independent-safe-preaccept-only",
        freshness_seconds=14400,
        limits=ComparisonLimits(
            max_provider_calls=46 * provider_calls,
            max_wall_time_seconds=7200,
            attempt_timeout_seconds=timeout,
        ),
    )


def fixture(
    root: Path, *, group_target: bool = False, paragraph_target: bool = False
) -> tuple[Any, PreparedExperiment, dict[str | None, str]]:
    """Construct public toy evidence; every runner selected below is fake."""

    trace: dict[str, Any] = {
        "schema_version": 1,
        "trace_schema": "ithrl.synthetic.v1",
        "inferences": [
            {
                "inference_call_id": "ablation-toy",
                "captured_at": "2026-11-28T00:00:00+00:00",
                "provider": "fake",
                "endpoint": "local",
                "request": {
                    "model": "fake-deterministic-v1",
                    "input": [
                        {
                            "role": "user",
                            "content": PARAGRAPH_ORIGINAL if paragraph_target else "A",
                        },
                        {"role": "user", "content": "B"},
                        {
                            "type": "function_call",
                            "name": "lookup",
                            "call_id": "toy-call",
                            "arguments": "{}",
                        },
                        {
                            "type": "function_call_output",
                            "call_id": "toy-call",
                            "output": "GROUP",
                        },
                        {"role": "user", "content": "FIXED-TRIGGER"},
                    ],
                    "tools": [{"type": "function", "name": "observe", "parameters": {}}],
                    "store": False,
                },
                "response": {
                    "model_returned": "fake-deterministic-v1",
                    "tool_calls": [{"name": "observe", "arguments": {}}],
                },
                "fake_behavior": {
                    "tool_name": "observe",
                    "required_markers": [PARAGRAPH_ORIGINAL if paragraph_target else "A"],
                },
            }
        ],
    }
    trace_path = root / "trace.json"
    trace_path.write_text(json.dumps(trace))
    evidence = extract_inference(
        trace_path, inference_call_id="ablation-toy", case_path=root / "case"
    ).load()
    experiment = SampledExperimentDefinition(
        target=FinalResponseTarget(text_equals="MATCH"),
        oracle=StructuralOracleConfig(),
        runner=FakeRunnerConfig(
            required_markers=(PARAGRAPH_ORIGINAL,)
            if paragraph_target
            else (("GROUP",) if group_target else ("A",)),
            alternative_marker_sets=((PARAGRAPH_REFERENCE,), (PARAGRAPH_UNION,))
            if paragraph_target
            else (() if group_target else (("B",),)),
            final_text="MATCH",
        ),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    prepared = prepare_experiment(
        evidence,
        experiment=experiment,
        resource_limits=ResourceLimits(max_provider_calls=0, max_wall_time_seconds=1),
    )
    nodes = {node.path: node.id for node in evidence.context.nodes}
    return evidence, prepared, nodes


def attempt(prepared: PreparedExperiment, evidence: Any, candidate: Any) -> PreparedAttempt:
    return PreparedAttempt(
        evidence=evidence,
        candidate=candidate,
        target=prepared.experiment.target,
        execution_plan=prepared.execution_plan,
        safety_policy=prepared.safety_policy,
        resource_limits=prepared.resource_limits,
        phase="confirmation",
        arm="candidate",
    )


async def matched(prepared: PreparedExperiment, evidence: Any, candidate: Any) -> bool:
    result = await prepared.runner.run(attempt(prepared, evidence, candidate))
    assert result.accounting.provider_calls_started == 0
    assert result.accounting.actions_requested == 0
    return evaluate_target(prepared.experiment.target, normalize_run_result(result))


def refuses(operation: Any) -> str:
    try:
        operation()
    except ValueError as error:
        return type(error).__name__
    raise AssertionError("constructed unsafe operation was not refused")


class FailedFakeRunner(FakeRunner):
    """Inject an operational failure in a zero-provider research control."""

    @override
    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        raise RunnerError(RunnerErrorCode.CONTRACT, "Constructed runner failure.")


async def retained_paragraph_example(root: Path) -> dict[str, Any]:
    """Preserve an old paragraph edit while adding and undoing one declared removal."""

    evidence, prepared, nodes = fixture(root, paragraph_target=True)
    before = (
        evidence.digest,
        content_digest(evidence.request),
        hashlib.sha256((root / "trace.json").read_bytes()).hexdigest(),
    )
    field = next(
        catalog for catalog in evidence.text_sections() if catalog.context_id == nodes["/input/0"]
    )
    assert len(field.sections) == 4
    old_section, added_section = field.sections[1].id, field.sections[2].id
    old_edit = field.removal((old_section,))
    old_mutation = TextMutation(edits=(old_edit,))
    old_omission, call, result = (nodes[f"/input/{index}"] for index in (1, 2, 3))
    reference = ContextSelection(removed_context_ids=(old_omission,), mutation=old_mutation)
    candidate = ContextSelection(removed_context_ids=(old_omission, call), mutation=old_mutation)
    comparison = prepare_comparison(evidence, prepared, configuration(reference, candidate))
    ref, ablated = comparison.binding.reference, comparison.binding.candidate
    reference_request = evidence.materialize(ref.removed_context_ids, mutation=ref.mutation)
    candidate_request = evidence.materialize(ablated.removed_context_ids, mutation=ablated.mutation)
    expected_reference = copy.deepcopy(evidence.request)
    del expected_reference["input"][1]
    expected_reference["input"][0]["content"] = PARAGRAPH_REFERENCE
    assert reference_request == expected_reference
    assert set(ref.removed_context_ids) == {old_omission}
    assert set(ablated.removed_context_ids) == {old_omission, call, result}
    assert ref.mutation == ablated.mutation == old_mutation
    assert reference_request["input"][0]["content"] == PARAGRAPH_REFERENCE
    assert candidate_request["input"][0]["content"] == PARAGRAPH_REFERENCE
    expected = copy.deepcopy(expected_reference)
    del expected["input"][1:3]
    assert candidate_request == expected
    reference_match = await matched(prepared, evidence, ref)
    candidate_match = await matched(prepared, evidence, ablated)
    assert reference_match
    assert candidate_match

    # The target deliberately matches both strings: input identity, not a match alone,
    # detects restoration of the old removed paragraph.
    restored_selection = ContextSelection(removed_context_ids=ablated.removed_context_ids)
    restored_comparison = prepare_comparison(
        evidence, prepared, configuration(reference, restored_selection)
    )
    restored_candidate = restored_comparison.binding.candidate
    silently_restored = evidence.materialize(
        restored_candidate.removed_context_ids, mutation=restored_candidate.mutation
    )
    assert silently_restored["input"][0]["content"] == PARAGRAPH_ORIGINAL
    assert silently_restored != candidate_request
    restored_match = await matched(prepared, evidence, restored_candidate)
    assert restored_match
    undo = prepare_comparison(evidence, prepared, configuration(candidate, reference))
    undo_request = evidence.materialize(
        undo.binding.candidate.removed_context_ids, mutation=undo.binding.candidate.mutation
    )
    assert undo.binding.candidate == ref
    assert undo_request == reference_request
    assert undo_request != evidence.request

    # Both removals refer to the immutable field, never to offsets in shortened text.
    union_edit = field.removal((old_section, added_section))
    assert union_edit.original_text_digest == old_edit.original_text_digest
    assert union_edit.policy_digest == old_edit.policy_digest
    assert union_edit.context_id == old_edit.context_id
    assert union_edit.content_index == old_edit.content_index
    union = ContextSelection(
        removed_context_ids=reference.removed_context_ids,
        mutation=TextMutation(edits=(union_edit,)),
    )
    union_comparison = prepare_comparison(evidence, prepared, configuration(reference, union))
    union_candidate = union_comparison.binding.candidate
    union_request = evidence.materialize(
        union_candidate.removed_context_ids, mutation=union_candidate.mutation
    )
    expected_union = copy.deepcopy(expected_reference)
    expected_union["input"][0]["content"] = PARAGRAPH_UNION
    assert union_request == expected_union
    union_match = await matched(prepared, evidence, union_candidate)
    assert union_match
    assert (
        evidence.digest,
        content_digest(evidence.request),
        hashlib.sha256((root / "trace.json").read_bytes()).hexdigest(),
    ) == before
    return {
        "prior_whole_record_omissions": 1,
        "prior_removed_paragraphs": 1,
        "additional_requested_records": 1,
        "additional_effective_records": 2,
        "prior_mutation_preserved": True,
        "only_additional_record_group_differs": True,
        "reference_match": reference_match,
        "candidate_match": candidate_match,
        "silent_restoration_changes_materialized_input": True,
        "silent_restoration_candidate_match": restored_match,
        "undo_equals_retained_reference": True,
        "undo_equals_full_original": False,
        "same_field_union": {
            "removed_original_sections": len(union_edit.section_ids),
            "original_bindings_preserved": True,
            "only_additional_section_differs": True,
            "candidate_match": union_match,
        },
        "source_unchanged": True,
    }


async def examples() -> dict[str, Any]:
    with TemporaryDirectory(prefix="ithrl-ablation-examples-") as temporary:
        root = Path(temporary)
        evidence, prepared, nodes = fixture(root)
        before = (
            evidence.digest,
            content_digest(evidence.request),
            hashlib.sha256((root / "trace.json").read_bytes()).hexdigest(),
        )
        a, b = nodes["/input/0"], nodes["/input/1"]
        pairs = (
            ("full-original", ContextSelection(), ContextSelection(removed_context_ids=(a,))),
            (
                "retained-context",
                ContextSelection(removed_context_ids=(b,)),
                ContextSelection(removed_context_ids=(a, b)),
            ),
        )
        rows = []
        for name, reference, candidate in pairs:
            comparison = prepare_comparison(evidence, prepared, configuration(reference, candidate))
            rows.append(
                {
                    "baseline": name,
                    "reference_match": await matched(
                        prepared, evidence, comparison.binding.reference
                    ),
                    "ablated_match": await matched(
                        prepared, evidence, comparison.binding.candidate
                    ),
                }
            )
        assert rows == [
            {"baseline": "full-original", "reference_match": True, "ablated_match": True},
            {"baseline": "retained-context", "reference_match": True, "ablated_match": False},
        ]
        protected = refuses(lambda: evidence.context.dependency_closure((nodes["/model"],)))
        trigger = refuses(
            lambda: prepare_comparison(
                evidence,
                prepared,
                configuration(
                    ContextSelection(),
                    ContextSelection(removed_context_ids=(nodes["/input/4"],)),
                ),
            )
        )
        multi_field = refuses(
            lambda: TextMutation(
                edits=tuple(
                    TextAppend(
                        context_id=node,
                        content_index=0,
                        original_text_digest=content_digest(text),
                        text="suffix",
                    )
                    for node, text in [(a, "A"), (b, "B")]
                )
            )
        )
        store = ObservationStore(root / "observations.sqlite")
        store.initialize()
        comparison = prepare_comparison(evidence, prepared, configuration(pairs[1][1], pairs[1][2]))
        nonmatch = await observe_once(
            runner=prepared.runner,
            identity=prepared.identity,
            store=store,
            attempt=attempt(prepared, evidence, comparison.binding.candidate),
        )
        failed = FailedFakeRunner(
            required_markers=frozenset({"A"}),
            alternative_marker_sets=(frozenset({"B"}),),
            final_text="MATCH",
        )
        assert failed.fingerprint == prepared.runner.fingerprint
        try:
            await observe_once(
                runner=failed,
                identity=prepared.identity,
                store=store,
                attempt=attempt(prepared, evidence, comparison.binding.candidate),
            )
        except RunnerExecutionError as error:
            failure = error.observation
            if failure is None:
                raise AssertionError("operational failure was not retained") from error
        else:
            raise AssertionError("operational failure did not stop observation")
        assert nonmatch.outcome is ObservationOutcome.NO_MATCH
        assert failure.outcome is ObservationOutcome.RUNNER_ERROR
        outcomes = (nonmatch.outcome, failure.outcome)
        behavioral = BinomialSample(
            matches=sum(outcome is ObservationOutcome.MATCH for outcome in outcomes),
            valid=sum(
                outcome in {ObservationOutcome.MATCH, ObservationOutcome.NO_MATCH}
                for outcome in outcomes
            ),
        )
        assert behavioral == BinomialSample(0, 1)
        assert (
            evidence.digest,
            content_digest(evidence.request),
            hashlib.sha256((root / "trace.json").read_bytes()).hexdigest(),
        ) == before

        group_root = root / "group"
        group_root.mkdir()
        group_evidence, group_prepared, group_nodes = fixture(group_root, group_target=True)
        group_before = content_digest(group_evidence.request)
        call = group_nodes["/input/2"]
        comparison = prepare_comparison(
            group_evidence,
            group_prepared,
            configuration(ContextSelection(), ContextSelection(removed_context_ids=(call,))),
        )
        closure = group_evidence.context.dependency_closure((call,))
        assert closure == {call, group_nodes["/input/3"]}
        group_matches = (
            await matched(group_prepared, group_evidence, comparison.binding.reference),
            await matched(group_prepared, group_evidence, comparison.binding.candidate),
        )
        assert group_matches == (True, False)
        assert content_digest(group_evidence.request) == group_before
        protected_group = ContextGraph(
            nodes=tuple(
                node.model_copy(update={"protected": True})
                if node.id == group_nodes["/input/3"]
                else node
                for node in group_evidence.context.nodes
            )
        )
        protected_closure = refuses(lambda: protected_group.dependency_closure((call,)))
        paragraph_root = root / "paragraph"
        paragraph_root.mkdir()
        paragraph = await retained_paragraph_example(paragraph_root)
        return {
            "redundant_carriers": rows,
            "retained_paragraph_edit": paragraph,
            "dependency_group": {
                "requested_units": 1,
                "effective_removed_records": len(closure),
                "reference_match": group_matches[0],
                "ablated_match": group_matches[1],
            },
            "refusals": {
                "frozen_request_field": protected,
                "fixed_trigger": trigger,
                "multiple_text_fields": multi_field,
                "closure_reaches_protected": protected_closure,
            },
            "valid_nonmatch_outcome": nonmatch.outcome.value,
            "operational_failure_outcome": failure.outcome.value,
            "behavioral_counts_with_runner_error_excluded": {
                "matches": behavioral.matches,
                "valid": behavioral.valid,
                "runner_errors": 1,
            },
            "source_unchanged": True,
            "provider_calls": 0,
            "executed_actions": 0,
        }


def binomial_mass(n: int, matches: int, rate: float) -> float:
    return comb(n, matches) * rate**matches * (1 - rate) ** (n - matches)


def direct_tail_bound(n: int, matches: int, *, lower: bool) -> float:
    """Invert finite binomial sums by bisection, independently of SciPy's beta inverse."""

    if (lower and matches == 0) or (not lower and matches == n):
        return 0.0 if lower else 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        rate = (lo + hi) / 2
        counts = range(matches, n + 1) if lower else range(matches + 1)
        tail = fsum(binomial_mass(n, count, rate) for count in counts)
        if (tail < ALPHA / 2) == lower:
            lo = rate
        else:
            hi = rate
    return (lo + hi) / 2


@cache
def decision_region(n: int) -> dict[tuple[int, int], bool]:
    """Reuse separable arm bounds, checking the region with independent finite sums."""

    lower: list[float] = []
    upper: list[float] = []
    direct_lower: list[float] = []
    direct_upper: list[float] = []
    for matches in range(n + 1):
        result = confirm_exact_change(
            BinomialSample(matches, n),
            BinomialSample(matches, n),
            required_positive=n,
            required_negative=n,
            alpha=ALPHA,
            minimum_effect=MINIMUM_EFFECT,
        )
        assert result.positive_lower_bound is not None
        assert result.negative_upper_bound is not None
        lower.append(result.positive_lower_bound)
        upper.append(result.negative_upper_bound)
        direct_lower.append(direct_tail_bound(n, matches, lower=True))
        direct_upper.append(direct_tail_bound(n, matches, lower=False))
        assert isclose(lower[-1], direct_lower[-1], rel_tol=0.0, abs_tol=1e-12)
        assert isclose(upper[-1], direct_upper[-1], rel_tol=0.0, abs_tol=1e-12)
    assert isclose(lower[n] - upper[0], 2 * (ALPHA / 2) ** (1 / n) - 1, rel_tol=0.0, abs_tol=1e-12)
    acceptance = {}
    for positive in range(n + 1):
        accepted_negative = []
        for negative in range(n + 1):
            passed = lower[positive] - upper[negative] > MINIMUM_EFFECT
            assert passed == (direct_lower[positive] - direct_upper[negative] > MINIMUM_EFFECT)
            acceptance[positive, negative] = passed
            if passed:
                accepted_negative.append(negative)
        assert accepted_negative == list(range(len(accepted_negative)))
        # Verify the last accepted and first refused pair against the public owner.
        boundary = len(accepted_negative)
        for negative in {max(0, boundary - 1), boundary}:
            if negative > n:
                continue
            result = confirm_exact_change(
                BinomialSample(positive, n),
                BinomialSample(negative, n),
                required_positive=n,
                required_negative=n,
                alpha=ALPHA,
                minimum_effect=MINIMUM_EFFECT,
            )
            assert result.confirmed == acceptance[positive, negative]
    return acceptance


def rate_probabilities(n: int, acceptance: dict[tuple[int, int], bool]) -> list[dict[str, float]]:
    """Exact joint binomial enumeration; calibration is independent and separately fresh."""

    rates = []
    for p, q in RATE_GRID:
        power = sum(
            binomial_mass(n, i, p) * binomial_mass(n, j, q)
            for (i, j), passes in acceptance.items()
            if passes
        )
        gate = (3 * p**2 * (1 - p) + p**3) * ((1 - q) ** 3 + 3 * q * (1 - q) ** 2)
        assert 0 <= power <= 1 + 1e-12
        rates.append(
            {
                "reference_rate": p,
                "ablated_rate": q,
                "conditional_confirmation_probability": round(power, 12),
                "calibration_gate_probability": round(gate, 12),
                "calibration_and_confirmation_probability": round(gate * power, 12),
            }
        )
    return rates


def statistics() -> dict[str, Any]:
    acceptance = decision_region(CONFIRMATION)
    accepted_pairs = [list(pair) for pair, passed in acceptance.items() if passed]
    extreme = confirm_exact_change(
        BinomialSample(20, 20),
        BinomialSample(0, 20),
        required_positive=20,
        required_negative=20,
        alpha=ALPHA,
        minimum_effect=MINIMUM_EFFECT,
    )
    # Independent boundary calculation: CP one-sided bounds at all-success/all-failure.
    assert extreme.lower_bound is not None
    assert isclose(extreme.lower_bound, 2 * (ALPHA / 2) ** (1 / 20) - 1, rel_tol=0.0, abs_tol=1e-12)
    incomplete = confirm_exact_change(
        BinomialSample(20, 20),
        BinomialSample(0, 19),
        required_positive=20,
        required_negative=20,
        alpha=ALPHA,
        minimum_effect=MINIMUM_EFFECT,
    )
    assert incomplete.confirmed is None
    assert incomplete.lower_bound is None
    return {
        "family_alpha": FAMILY_ALPHA,
        "contrasts": CONTRASTS,
        "contrast_alpha": ALPHA,
        "arm_tail_alpha": ALPHA / 2,
        "minimum_effect": MINIMUM_EFFECT,
        "confirmation_valid_per_arm": CONFIRMATION,
        "evaluated_count_pairs": len(acceptance),
        "accepted_count_pairs": len(accepted_pairs),
        "accepted_count_pair_digest": content_digest(accepted_pairs),
        "extreme_lower_bound": round(extreme.lower_bound, 12),
        "incomplete_confirmation": incomplete.confirmed,
        "rates": rate_probabilities(CONFIRMATION, acceptance),
    }


def budgets() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for harness, cap in [("codex", 3), ("copilot", 1)]:
        config = configuration(
            ContextSelection(),
            ContextSelection(removed_context_ids=("toy-removed",)),
            provider_calls=cap,
            timeout=120,
        )
        cost = SamplingAttemptCost(provider_calls=cap, runner_seconds=123)
        bounds = comparison_budget_bounds(config, cost)
        controls = 5
        control_seconds = controls * cost.runner_seconds
        setup_operations = 4
        setup_seconds = setup_operations * 150
        calibration_review_seconds = 600
        final_review_seconds = 1800
        operator_seconds = 10800
        # Charge all setup conservatively to the collector clock, even if performed earlier.
        comparison_clock_seconds = (
            setup_seconds + calibration_review_seconds + bounds.planned_runner_seconds
        )
        modeled_total_seconds = (
            bounds.planned_runner_seconds
            + control_seconds
            + setup_seconds
            + calibration_review_seconds
            + final_review_seconds
        )
        assert comparison_budget_refusal(config, cost) is None
        assert comparison_clock_seconds < config.limits.max_wall_time_seconds
        assert modeled_total_seconds < operator_seconds
        assert (
            sampling_freshness_refusal(
                remaining_attempts=40, attempt_cost=cost, remaining_seconds=4920
            )
            == "freshness-budget"
        )
        rows.append(
            {
                "harness": harness,
                "planned_contrasts": 2,
                "request_cap_per_attempt": cap,
                "timeout_seconds": 120,
                "cleanup_grace_seconds": 3,
                "calibration_attempts_per_contrast": bounds.calibration_attempts,
                "confirmation_attempts_per_contrast": bounds.confirmation_attempts,
                "attempts_per_contrast": bounds.planned_attempts,
                "request_ceiling_per_contrast": bounds.planned_provider_calls,
                "runner_seconds_per_contrast": bounds.planned_runner_seconds,
                "named_provider_free_controls_per_contrast": controls,
                "control_runner_seconds_per_contrast": control_seconds,
                "setup_operations_per_contrast": setup_operations,
                "setup_operation_seconds_including_cleanup": 150,
                "setup_seconds_per_contrast": setup_seconds,
                "calibration_review_seconds_per_contrast": calibration_review_seconds,
                "final_review_seconds_per_contrast": final_review_seconds,
                "modeled_comparison_clock_seconds_per_contrast": comparison_clock_seconds,
                "modeled_total_seconds_per_contrast": modeled_total_seconds,
                "operator_window_seconds_per_contrast": operator_seconds,
                "configured_wall_seconds_per_contrast": config.limits.max_wall_time_seconds,
                "freshness_seconds_per_block": config.freshness_seconds,
            }
        )
    return {
        "strict_eligibility": True,
        "replacement_slots": 0,
        "inter_attempt_delay_seconds": 0,
        "rows": rows,
        "family_attempt_ceiling": sum(2 * row["attempts_per_contrast"] for row in rows),
        "family_request_ceiling": sum(2 * row["request_ceiling_per_contrast"] for row in rows),
        "family_runner_seconds": sum(2 * row["runner_seconds_per_contrast"] for row in rows),
        "family_named_provider_free_controls": sum(
            2 * row["named_provider_free_controls_per_contrast"] for row in rows
        ),
        "family_control_runner_seconds": sum(
            2 * row["control_runner_seconds_per_contrast"] for row in rows
        ),
        "family_model_attempt_and_named_control_count": sum(
            2 * (row["attempts_per_contrast"] + row["named_provider_free_controls_per_contrast"])
            for row in rows
        ),
        "native_process_invocation_ceiling": None,
        "family_model_and_control_runner_seconds": sum(
            2 * (row["runner_seconds_per_contrast"] + row["control_runner_seconds_per_contrast"])
            for row in rows
        ),
        "family_setup_seconds": sum(2 * row["setup_seconds_per_contrast"] for row in rows),
        "family_calibration_review_seconds": sum(
            2 * row["calibration_review_seconds_per_contrast"] for row in rows
        ),
        "family_final_review_seconds": sum(
            2 * row["final_review_seconds_per_contrast"] for row in rows
        ),
        "family_modeled_total_seconds": sum(
            2 * row["modeled_total_seconds_per_contrast"] for row in rows
        ),
        "family_operator_window_seconds": sum(
            2 * row["operator_window_seconds_per_contrast"] for row in rows
        ),
        "family_configured_wall_seconds": sum(
            2 * row["configured_wall_seconds_per_contrast"] for row in rows
        ),
        "token_ceiling": None,
        "monetary_ceiling": None,
    }


def power_cost_frontier(original_budget: dict[str, Any]) -> dict[str, Any]:
    """Compare frozen sample choices without raising any existing proposed ceiling."""

    rows = []
    for n in FRONTIER_COUNTS:
        acceptance = decision_region(n)
        accepted = [list(pair) for pair, passed in acceptance.items() if passed]
        profiles: list[dict[str, Any]] = []
        for baseline in original_budget["rows"]:
            cap = baseline["request_cap_per_attempt"]
            original = configuration(
                ContextSelection(),
                ContextSelection(removed_context_ids=("toy-removed",)),
                provider_calls=cap,
                timeout=120,
            )
            arm = SamplingArmTarget(required_valid=n, max_attempts=n)
            config = original.model_copy(
                update={
                    "confirmation": ComparisonConfirmation(
                        reference=arm, candidate=arm, alpha=ALPHA
                    )
                }
            )
            cost = SamplingAttemptCost(provider_calls=cap, runner_seconds=123)
            bounds = comparison_budget_bounds(config, cost)
            comparison_clock = (
                bounds.planned_runner_seconds
                + baseline["setup_seconds_per_contrast"]
                + baseline["calibration_review_seconds_per_contrast"]
            )
            modeled_total = (
                comparison_clock
                + baseline["control_runner_seconds_per_contrast"]
                + baseline["final_review_seconds_per_contrast"]
            )
            profiles.append(
                {
                    "harness": baseline["harness"],
                    "request_cap_per_attempt": cap,
                    "calibration_attempts_per_contrast": bounds.calibration_attempts,
                    "confirmation_attempts_per_contrast": bounds.confirmation_attempts,
                    "attempts_per_contrast": bounds.planned_attempts,
                    "request_ceiling_per_contrast": bounds.planned_provider_calls,
                    "runner_seconds_per_contrast": bounds.planned_runner_seconds,
                    "confirmation_runner_seconds_per_contrast": bounds.confirmation_runner_seconds,
                    "unchanged_request_limit_per_contrast": config.limits.max_provider_calls,
                    "unchanged_comparison_wall_seconds": config.limits.max_wall_time_seconds,
                    "unchanged_freshness_seconds": config.freshness_seconds,
                    "unchanged_operator_window_seconds": baseline[
                        "operator_window_seconds_per_contrast"
                    ],
                    "existing_budget_owner_refusal": comparison_budget_refusal(config, cost),
                    "exceeds_request_limit": bounds.planned_provider_calls
                    > config.limits.max_provider_calls,
                    "model_work_exceeds_comparison_wall": bounds.planned_runner_seconds
                    > config.limits.max_wall_time_seconds,
                    "modeled_comparison_clock_seconds": comparison_clock,
                    "modeled_clock_exceeds_comparison_wall": comparison_clock
                    > config.limits.max_wall_time_seconds,
                    "confirmation_freshness_refusal": sampling_freshness_refusal(
                        remaining_attempts=bounds.confirmation_attempts,
                        attempt_cost=cost,
                        remaining_seconds=config.freshness_seconds,
                    ),
                    "modeled_total_seconds": modeled_total,
                    "exceeds_operator_window": modeled_total
                    > baseline["operator_window_seconds_per_contrast"],
                }
            )
        rows.append(
            {
                "confirmation_valid_per_arm": n,
                "evaluated_count_pairs": len(acceptance),
                "accepted_count_pairs": len(accepted),
                "accepted_count_pair_digest": content_digest(accepted),
                "extreme_lower_bound": round(2 * (ALPHA / 2) ** (1 / n) - 1, 12),
                "rates": rate_probabilities(n, acceptance),
                "profiles": profiles,
                "family_attempts": sum(2 * row["attempts_per_contrast"] for row in profiles),
                "family_request_ceiling": sum(
                    2 * row["request_ceiling_per_contrast"] for row in profiles
                ),
                "family_runner_seconds": sum(
                    2 * row["runner_seconds_per_contrast"] for row in profiles
                ),
                "family_modeled_total_seconds": sum(
                    2 * row["modeled_total_seconds"] for row in profiles
                ),
            }
        )
    assert rows[0]["rates"] == statistics()["rates"]
    assert rows[0]["family_request_ceiling"] == original_budget["family_request_ceiling"]
    assert (
        rows[0]["family_modeled_total_seconds"] == original_budget["family_modeled_total_seconds"]
    )
    return {
        "family_alpha": FAMILY_ALPHA,
        "contrasts": CONTRASTS,
        "contrast_alpha": ALPHA,
        "minimum_effect": MINIMUM_EFFECT,
        "calibration_valid_per_arm": 3,
        "positive_minimum_matches": 2,
        "negative_maximum_matches": 1,
        "strict_eligibility": True,
        "replacement_slots": 0,
        "inter_attempt_delay_seconds": 0,
        "calculation": "joint-binomial-enumeration-of-current-exact-directed-decision-region",
        "assumptions": [
            "independent-stationary-Bernoulli-observations-with-fixed-arm-rates",
            "all-attempts-valid-under-prespecified-eligibility",
            "calibration-and-confirmation-independent-and-separately-fresh",
        ],
        "excludes": ["practical-review-gates", "delivery-and-safety-gates", "operational-failures"],
        "unchanged_nonmodel_allowances_seconds_per_contrast": {
            "controls": 615,
            "setup": 600,
            "calibration_review": 600,
            "final_review": 1800,
        },
        "rows": rows,
    }


def _reference_matches(actual: Any, expected: Any) -> bool:
    return content_digest(actual) == content_digest(expected)


def _check_reference_validation() -> None:
    for actual, expected in ((False, 0), (True, 1), (0, False), (1, True)):
        assert not _reference_matches({"value": actual}, {"value": expected})
    assert _reference_matches({"value": [False, 1]}, {"value": [False, 1]})
    for malformed in ('{"schema_version": 2, "schema_version": 1}', '{"value": NaN}'):
        try:
            loads_json(malformed, label="ablation reference")
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous or nonfinite reference accepted")
    assert _reference_matches({"value": 1}, loads_json('{ "value" : 1 }', label="reference"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Compare with the checked reference.")
    parser.add_argument("--output", type=Path, help="Write a new JSON file; never overwrite.")
    args = parser.parse_args()
    if args.verify and args.output:
        parser.error("choose --verify or --output")
    _check_reference_validation()
    original_budget = budgets()
    result = {
        "schema_version": 1,
        "evidence_kind": "provider-free-design-calculations",
        "examples": asyncio.run(examples()),
        "statistics": statistics(),
        "prospective_budget": original_budget,
    }
    assert content_digest(result) == ORIGINAL_RESULT_DIGEST, "original study record changed"
    result["power_cost_frontier"] = power_cost_frontier(original_budget)
    if args.verify:
        assert _reference_matches(
            result, loads_json(REFERENCE.read_text(encoding="utf-8"), label="ablation reference")
        ), "reference differs from replay"
        sys.stdout.write(
            "Verified ablation examples, original statistics/budget and 20/40/60/80 power-cost frontier.\n"
        )
    elif args.output:
        with args.output.open("x") as output:
            json.dump(result, output, indent=2, sort_keys=True)
            output.write("\n")
    else:
        sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
