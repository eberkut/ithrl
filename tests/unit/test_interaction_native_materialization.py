"""Four-cell pure native reconstruction preserves every undeclared input."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import pytest

import ithrl.runner.codex.runner as codex_module
import ithrl.runner.copilot.runner as copilot_module
from ithrl.adapters import enumerate_decisions, parse_session
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.experiment import (
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.extraction import extract_decision
from ithrl.families.contracts import FamilyLimits
from ithrl.interactions.contracts import InteractionConfiguration, InteractionProfile
from ithrl.interactions.engine import prepare_interaction
from ithrl.interactions.preparation import bind_interaction_profile
from ithrl.mutation import TextMutation
from ithrl.runner import PreparedAttempt, RunnerRegistry
from ithrl.runner.codex import CodexRunner
from ithrl.runner.codex.materialize import materialize_codex_attempt
from ithrl.runner.copilot import CopilotRunner
from ithrl.runner.copilot.materialize import materialize_copilot_attempt
from ithrl.workflow import PreparedExperiment, prepare_experiment
from native_support.codex import FIXTURES
from native_support.copilot import _record, _tool_output_text_records
from unit.runner.codex.test_codex_runner import _attempt as codex_attempt
from unit.runner.codex.test_codex_runner import _runner as codex_runner
from unit.runner.copilot.test_runner import _attempt as copilot_attempt
from unit.runner.copilot.test_runner import _runner as copilot_runner

type Harness = Literal["codex", "copilot"]
type NativeRunner = CodexRunner | CopilotRunner
type FileSnapshot = dict[Path, tuple[bytes, int, int]]

_BACKGROUND = "Remove this common paragraph.\n\nRetain this common paragraph.\n"
_RETAINED_BACKGROUND = "Retain this common paragraph.\n"


def _codex_records() -> tuple[list[dict[str, Any]], dict[str, tuple[str, ...]]]:
    records = [
        json.loads(line)
        for line in (FIXTURES / "codex-session/rollout.jsonl").read_text().splitlines()
    ]
    for record in records:
        if record["payload"].get("id") == "message-fixture-user-001":
            record["payload"]["content"][0]["text"] = _BACKGROUND
    extras = []
    for ordinal, identity, text in (
        (20, "component-a", "Component A context."),
        (21, "component-b", "Component B context."),
        (22, "common-omission", "Omit this common record."),
    ):
        extras.append(
            {
                "ordinal": ordinal,
                "timestamp": "2026-01-01T00:00:02.500Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "id": identity,
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )
    records[3:3] = extras
    return records, {
        "a": ("component-a",),
        "b": ("component-b",),
        "common": ("common-omission",),
        "background": ("message-fixture-user-001",),
    }


def _copilot_records() -> tuple[list[dict[str, Any]], dict[str, tuple[str, ...]]]:
    records = _tool_output_text_records("Fixed prior tool result.", "final-response")
    extras = [
        _record(30, "system.message", {"role": "system", "content": "Fixed system guidance."}),
        _record(31, "user.message", {"content": "Component B context.", "turnId": "component-b"}),
        _record(32, "user.message", {"content": "Omit this common record.", "turnId": "omitted"}),
        _record(33, "user.message", {"content": _BACKGROUND, "turnId": "background"}),
    ]
    records[1:1] = extras
    tool_group = tuple(
        record["id"]
        for record in records
        if record["type"]
        in {"assistant.message", "tool.execution_start", "tool.execution_complete"}
        and record["data"].get("turnId") == "prior-turn"
    )
    assert len(tool_group) == 3
    return records, {
        "a": tool_group,
        "b": (extras[1]["id"],),
        "common": (extras[2]["id"],),
        "background": (extras[3]["id"],),
    }


def _identity(record: dict[str, Any], harness: Harness) -> str | None:
    value = record["payload"].get("id") if harness == "codex" else record["id"]
    assert value is None or isinstance(value, str)
    return value


def _setup(
    tmp_path: Path, harness: Harness
) -> tuple[
    NativeRunner,
    PreparedExperiment,
    InteractionProfile,
    CaseEvidence,
    list[dict[str, Any]],
    dict[str, tuple[str, ...]],
    FileSnapshot,
]:
    records, groups = _codex_records() if harness == "codex" else _copilot_records()
    source = tmp_path / "source" / ("rollout.jsonl" if harness == "codex" else "events.jsonl")
    source.parent.mkdir()
    source.write_text(
        "".join(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            for record in records
        )
    )
    session = parse_session(source)
    decision = enumerate_decisions(session)[-1]
    workspace: CaseWorkspace = extract_decision(
        session,
        decision_id=decision.decision_id,
        target_id=decision.targets[0].target_id,
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    if harness == "codex":
        selected_codex = codex_runner(tmp_path, workspace)
        initial = codex_attempt(evidence, selected_codex)
        runner: NativeRunner = selected_codex
    else:
        selected_copilot = copilot_runner(tmp_path, source, workspace, target="final-response")[0]
        initial = copilot_attempt(evidence, selected_copilot)
        runner = selected_copilot
    before = _files(tmp_path)
    default = parse_experiment_toml(evidence.default_experiment)
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type=harness, required_capability_digest=runner.capability_profile.digest
        ),
        calibration=SampledCalibrationPhase(required_valid=3, minimum_matches=2, max_attempts=3),
    )
    prepared = prepare_experiment(
        evidence,
        experiment=experiment,
        registry=RunnerRegistry({harness: lambda _configuration, _evidence: runner}),
        safety_policy=initial.safety_policy,
        resource_limits=initial.resource_limits,
    )
    by_record = {
        _identity(records[node.selector.line - 1], harness): node.id
        for node in evidence.context.nodes
        if node.selector is not None
    }
    ids = {name: tuple(by_record[identity] for identity in group) for name, group in groups.items()}
    catalog = next(
        item for item in evidence.text_sections() if item.context_id == ids["background"][0]
    )
    assert len(catalog.sections) == 2
    config = InteractionConfiguration(
        component_a_context_ids=ids["a"],
        component_b_context_ids=ids["b"],
        common_removed_context_ids=ids["common"],
        background=TextMutation(edits=(catalog.removal((catalog.sections[0].id,)),)),
        direction="positive",
        threshold=0.1,
        alpha=0.05,
        samples=7,
        seed=7,
        freshness_seconds=1000,
        limits=FamilyLimits(
            max_provider_calls=40 * runner.capability_profile.provider_calls_per_attempt,
            max_wall_time_seconds=10000,
            attempt_timeout_seconds=prepared.resource_limits.max_wall_time_seconds,
        ),
    )
    profile = bind_interaction_profile(
        evidence,
        case_path=workspace.root,
        original_workspace=tmp_path / "original-workspace",
        experiment=experiment,
        execution_plan=prepared.execution_plan,
        configuration=config,
    )
    return runner, prepared, profile, evidence, records, groups, before


def _files(root: Path) -> FileSnapshot:
    return {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def _attempts(
    prepared: PreparedExperiment, profile: InteractionProfile, evidence: CaseEvidence
) -> tuple[PreparedAttempt, ...]:
    return tuple(
        PreparedAttempt(
            evidence=evidence,
            candidate=cell.candidate,
            target=prepared.experiment.target,
            execution_plan=prepared.execution_plan,
            safety_policy=prepared.safety_policy,
            resource_limits=prepared.resource_limits,
            phase="calibration",
            arm="candidate",
        )
        for cell in profile.cells
    )


def _expected_records(
    records: list[dict[str, Any]],
    groups: dict[str, tuple[str, ...]],
    cell: str,
    harness: Harness,
) -> list[dict[str, Any]]:
    removed = set(groups["common"])
    if cell[0] == "0":
        removed.update(groups["a"])
    if cell[1] == "0":
        removed.update(groups["b"])
    expected = []
    for record in records:
        identity = _identity(record, harness)
        if identity in removed:
            continue
        record = copy.deepcopy(record)
        if identity in groups["background"]:
            if harness == "codex":
                record["payload"]["content"][0]["text"] = _RETAINED_BACKGROUND
            else:
                record["data"]["content"] = _RETAINED_BACKGROUND
        expected.append(record)
    return expected


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_native_four_cell_materialization_changes_only_declared_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: Harness
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> Any:
        pytest.fail(
            "pure native four-cell admission attempted a probe, process or network operation"
        )

    for name in (
        "subprocess.Popen",
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
        "socket.socket",
        "socket.create_connection",
        "ithrl.runner.codex.capability.detect_codex_capability",
        "ithrl.runner.copilot.capability.detect_copilot_capability",
    ):
        monkeypatch.setattr(name, forbidden)
    runner, prepared, profile, evidence, records, groups, before = _setup(tmp_path, harness)
    module = codex_module if harness == "codex" else copilot_module
    monkeypatch.setattr(runner, "run", forbidden)
    monkeypatch.setattr(runner, "_validate_attempt", forbidden)
    monkeypatch.setattr(module, "run_isolated_process", forbidden)
    monkeypatch.setattr(module, f"prepare_{harness}_process", forbidden)
    attempts = _attempts(prepared, profile, evidence)
    admission = prepare_interaction(evidence, prepared, profile)
    assert admission.budget.maximum_attempts == 40
    expected_digests = tuple(
        runner.candidate_materialization_digest(attempt) for attempt in attempts
    )
    assert admission.materialization_digests == expected_digests
    assert len(set(expected_digests)) == 4
    for attempt in attempts:
        runner.validate_candidate(attempt)
        assert attempt.execution_plan == prepared.execution_plan
        assert attempt.target == prepared.experiment.target
        assert attempt.safety_policy == prepared.safety_policy
        assert attempt.resource_limits == prepared.resource_limits
    if harness == "codex":
        materializations = tuple(materialize_codex_attempt(attempt) for attempt in attempts)
        first = materializations[0]
        assert first.model == "fixture-model"
        assert first.provider == "fixture-provider"
        assert first.base_instructions == "Fixture instructions."
        assert first.turn_input.checkpoint_continuation is True
        assert first.turn_input.items == ()
        for cell, materialized in zip(profile.cells, materializations, strict=True):
            expected = _expected_records(records, groups, cell.name, harness)
            assert materialized.history == tuple(
                record["payload"] for record in expected if record["type"] == "response_item"
            )
            assert replace(materialized, history=()) == replace(first, history=())
            # The checkpoint's native call/output identities and all metadata survive unchanged.
            output = next(
                record["payload"]
                for record in records
                if record["payload"].get("type") == "custom_tool_call_output"
            )
            assert materialized.history[-1] == output
            assert (
                sum(item.get("call_id") == output["call_id"] for item in materialized.history) == 2
            )
    else:
        restored = tuple(materialize_copilot_attempt(attempt) for attempt in attempts)
        decision = evidence.decision
        assert decision is not None
        original_prefix = records[: decision.selector.context_before_line]
        fixed_trigger = next(
            record
            for record in original_prefix
            if record["type"] == "user.message"
            and record["data"].get("content") == "Private direct trigger."
        )
        for cell, materialized in zip(profile.cells, restored, strict=True):
            expected = _expected_records(original_prefix, groups, cell.name, harness)
            expected_bytes = "".join(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                for record in expected
            ).encode()
            assert materialized.native_session == expected_bytes
            assert materialized.session_id == "20000000-0000-4000-8000-000000000001"
            assert materialized.system_message == "Fixed system guidance."
            delivered = [json.loads(line) for line in materialized.native_session.splitlines()]
            assert delivered[-1] == original_prefix[-1]
            assert fixed_trigger in delivered
            assert {record["id"] for record in delivered if record["id"] in groups["a"]} == (
                set(groups["a"]) if cell.name[0] == "1" else set()
            )
    assert _files(tmp_path) == before
    assert not (tmp_path / "attempts").exists()
    assert list((tmp_path / "output").iterdir()) == []
