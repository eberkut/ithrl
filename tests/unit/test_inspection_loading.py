"""Offline inspection binds saved reductions without runtime or SQLite access."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from ithrl.adapters import enumerate_decisions, parse_session
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli import app
from ithrl.context import ContextGraphError, content_digest
from ithrl.execution import ExecutionPlanMetadata, ResourceLimits, SafetyPolicyDeclarations
from ithrl.experiment import (
    ExperimentDefinition,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledConfirmationPhase,
    SampledExperimentDefinition,
    SampledReductionPlan,
    SampledSearchPhase,
    SamplingArmTarget,
    TextSectionSearchPlan,
)
from ithrl.extraction import extract_decision
from ithrl.mutation import TextMutation
from ithrl.observations import (
    Observation,
    ObservationArm,
    ObservationIdentity,
    ObservationOutcome,
    ObservationRole,
    SamplingAttempt,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    SamplingBudgetAllowance,
    sampling_schedule,
)
from ithrl.reduce import (
    CandidateTrial,
    ReductionCheckpoint,
    SampledCandidateTrial,
    SampledComparison,
    SampledInvalidCandidateTrial,
    SampledReductionCheckpoint,
)
from ithrl.reduce.contracts import SampledSectionTrial, section_trial_key, trial_key
from ithrl.results import ResultSnapshot, ResultSnapshotError, SampledReductionEvidence
from ithrl.results import inspection as inspection_storage
from ithrl.results.inspection import inspect_retained_result, load_retained_result
from ithrl.run_state import (
    SampledRunState,
    SamplingBlockProgress,
    SamplingBudgetApproval,
    SamplingDispatchReservation,
    SamplingObservationReference,
)
from ithrl.runner import AttemptEvidence, Candidate, ProviderAcceptanceState, RunAccounting
from ithrl.text_sections import TextSectionRemoval, remove_text_sections

_FIXTURES = Path(__file__).parents[1] / "fixtures"
_TIME = datetime(2026, 10, 7, tzinfo=UTC)


def _write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value) + "\n")
    path.chmod(0o600)


def _case(tmp_path: Path, harness: str) -> tuple[Path, CaseEvidence]:
    case = tmp_path / "case"
    if harness == "synthetic":
        result = CliRunner().invoke(app, ["extract", "--example", "--output", str(case)])
        assert result.exit_code == 0, result.output
    else:
        name = "rollout.jsonl" if harness == "codex" else "events.jsonl"
        session = parse_session(_FIXTURES / (harness + "-session") / name)
        summary = next(
            s
            for s in enumerate_decisions(session)
            if any(t.type == "final-response" for t in s.targets)
        )
        target = next(t for t in summary.targets if t.type == "final-response")
        extract_decision(
            session, decision_id=summary.decision_id, target_id=target.target_id, case_path=case
        )
    return case, CaseWorkspace.open(case).load()


def _candidate(
    evidence: CaseEvidence,
    identity: ObservationIdentity,
    removed: tuple[str, ...] = (),
    mutation: TextMutation | None = None,
) -> Candidate:
    return Candidate(
        case_digest=evidence.digest,
        execution_plan_digest=identity.execution_plan_digest,
        source_artifact_digests=tuple(a.sha256 for a in evidence.source_artifacts),
        retained_context_ids=tuple(n.id for n in evidence.context.nodes if n.id not in removed),
        removed_context_ids=tuple(n.id for n in evidence.context.nodes if n.id in removed),
        materialization="exact-request" if evidence.has_request else "source-backed",
        mutation=TextMutation() if mutation is None else mutation,
    )


def _sampled(
    tmp_path: Path,
    harness: str = "synthetic",
    *,
    with_trial: bool = False,
    fine: bool = False,
    call_limit: int = 1,
) -> tuple[Path, Path]:
    case, evidence = _case(tmp_path, harness)
    base = ExperimentDefinition.from_toml(evidence.default_experiment)
    arm = SamplingArmTarget(required_valid=2, max_attempts=3)
    reduction = SampledReductionPlan(
        search=SampledSearchPhase(original=arm, candidate=arm),
        confirmation=SampledConfirmationPhase(
            original=arm, candidate=arm, one_sided_confidence=0.95
        ),
        margin=0.2,
        freshness_seconds=60,
    )
    field = None
    catalog = None
    if fine:
        catalog = evidence.text_sections()[0]
        field = catalog.removal(tuple(section.id for section in catalog.sections))
        reduction = reduction.model_copy(
            update={
                "section_search": TextSectionSearchPlan(
                    fields=(field,), max_coarse_comparisons=0, max_fine_comparisons=1
                )
            }
        )
    experiment = SampledExperimentDefinition(
        target=base.target,
        oracle=base.oracle,
        runner=NativeRunnerConfig(
            type="copilot" if harness == "copilot" else "codex", required_capability_digest="a" * 64
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=2),
        reduction=reduction,
    )
    metadata = ExecutionPlanMetadata(
        plan_content_digest="b" * 64,
        capability_digest="a" * 64,
        safety_policy_digest="c" * 64,
        capture_type="provider-request" if evidence.has_request else "logical-session",
        candidate_materialization="exact-request" if evidence.has_request else "source-backed",
        reconstruction_method=f"{harness}-offline-fixture-v1",
        declared_policy=SafetyPolicyDeclarations(provider_transport="allowed"),
        resource_limits=ResourceLimits(max_provider_calls=call_limit),
    )
    identity = ObservationIdentity(
        case_digest=evidence.digest,
        experiment_digest=experiment.digest,
        runner_fingerprint="offline-inspection-fixture",
        execution_plan_digest=metadata.digest,
        target_digest=experiment.target.digest,
        algorithm_digest="d" * 64,
    )
    original = _candidate(evidence, identity)

    def search_plan(key: str, candidate_digest: str) -> SamplingBlockPlan:
        seed = int(content_digest({"run_id": "run-1", "trial_key": key})[:16], 16)
        return SamplingBlockPlan(
            block_id="search-" + key,
            role="search",
            procedure=reduction,
            original_identity=identity,
            candidate_identity=identity,
            original_candidate_digest=original.digest,
            candidate_digest=candidate_digest,
            frozen_at=_TIME + timedelta(seconds=1),
            schedule_seed=seed,
            schedule=sampling_schedule(arm.max_attempts, arm.max_attempts, seed),
            provider_calls_per_attempt=1,
        )

    trials = ()
    blocks = ()
    if with_trial:
        for node in evidence.context.nodes:
            if not node.mutable or node.protected:
                continue
            try:
                removed = tuple(sorted(evidence.context.dependency_closure((node.id,))))
                break
            except ContextGraphError:
                continue
        else:
            raise AssertionError("fixture needs one removable unit")
        key = trial_key("chunk", (), (node.id,))
        plan = search_plan(key, _candidate(evidence, identity, removed).digest)
        block = SamplingBlockEvidence(plan=plan, attempts=())
        trials = (
            SampledCandidateTrial(
                trial_key=key,
                base_removals=(),
                requested_removals=(node.id,),
                effective_removals=removed,
                phase="chunk",
                comparison=SampledComparison.from_evidence(block),
            ),
        )
        blocks = (SamplingBlockProgress(plan=plan),)
    if field is not None:
        assert catalog is not None
        mutation = TextMutation(edits=(field,))
        selected = _candidate(evidence, identity, mutation=mutation)
        key = section_trial_key(field, "chunk", (), field.section_ids)
        plan = search_plan(key, selected.digest)
        counts: Counter[str] = Counter()
        attempts = []
        for position, arm_name in enumerate(plan.schedule):
            if counts[arm_name] == arm.required_valid:
                continue
            counts[arm_name] += 1
            observation = Observation(
                **identity.model_dump(),
                observation_id=f"fine-observation-{position}",
                recorded_at=_TIME + timedelta(seconds=position + 2),
                candidate_digest=original.digest if arm_name == "baseline" else selected.digest,
                role=ObservationRole.SEARCH,
                arm=ObservationArm(arm_name),
                attempt=counts[arm_name],
                outcome=ObservationOutcome.MATCH,
                attempt_evidence=AttemptEvidence(
                    attempt_id=f"attempt-{position:032x}",
                    attempt_digest=content_digest(position),
                    termination_reason="completed",
                    provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
                    effective_policy_digest=metadata.safety_policy_digest,
                    accounting=RunAccounting(),
                ),
            )
            attempts.append(SamplingAttempt(schedule_position=position, observation=observation))
        block = SamplingBlockEvidence(plan=plan, attempts=tuple(attempts))
        checkpoint = SampledReductionCheckpoint(
            reduction=reduction,
            original_identity=identity,
            original_candidate_digest=original.digest,
            best_candidate_digest=selected.digest,
            removed_context_ids=(),
            coarse_stopped=True,
            coarse_candidate_digest=original.digest,
            coarse_stop_reason="candidate-limit",
            fine_trials=(
                SampledSectionTrial(
                    trial_key=key,
                    field=field,
                    base_section_ids=(),
                    requested_section_ids=field.section_ids,
                    mutation=mutation,
                    removed_utf8_bytes=sum(section.utf8_bytes for section in catalog.sections),
                    phase="chunk",
                    comparison=SampledComparison.from_evidence(block),
                ),
            ),
            selected_mutation=mutation,
            additional_removed_utf8_bytes=sum(section.utf8_bytes for section in catalog.sections),
            fine_complete=True,
        )
        blocks = (
            SamplingBlockProgress(
                plan=plan,
                observations=tuple(
                    SamplingObservationReference(
                        observation_id=attempt.observation.observation_id,
                        attempt_id=attempt.observation.attempt_evidence.attempt_id,
                        attempt_digest=attempt.observation.attempt_evidence.attempt_digest,
                        schedule_position=attempt.schedule_position,
                        independence_evidence_digest=attempt.independence_evidence_digest,
                    )
                    for attempt in attempts
                ),
            ),
        )
    else:
        checkpoint = SampledReductionCheckpoint(
            reduction=reduction,
            original_identity=identity,
            original_candidate_digest=original.digest,
            best_candidate_digest=original.digest,
            removed_context_ids=(),
            trials=trials,
        )
    state = SampledRunState(
        run_id="run-1",
        source_case=str(case.absolute()),
        observation_store=str((tmp_path / "missing-observations.sqlite").absolute()),
        started_at=_TIME,
        original_identity=identity,
        original_candidate_digest=original.digest,
        provider_calls_per_attempt=1,
        approvals=(
            SamplingBudgetApproval(
                approval_id="approval-1",
                approved_at=_TIME,
                allowance=SamplingBudgetAllowance(
                    run_id="run-1",
                    max_provider_calls=50,
                    max_wall_time_seconds=500,
                    max_candidate_comparisons=5,
                    confirmation_provider_calls=6,
                    confirmation_runner_seconds=60,
                ),
            ),
        ),
        checkpoint=checkpoint,
        blocks=blocks,
    )
    result = SampledReductionEvidence(
        checkpoint=checkpoint,
        search_result="search-incomplete",
        selected_candidate_digest=checkpoint.best_candidate_digest,
        selected_at=_TIME + timedelta(seconds=10 if fine else 2),
    )
    destination = tmp_path / "detached-result"
    destination.mkdir(mode=0o700)
    (destination / "sampling").mkdir(mode=0o700)
    _write(destination / "result.json", result.model_dump(mode="json"))
    _write(destination / "sampling/sampling-state.json", state.model_dump(mode="json"))
    _write(
        destination / "cli-session.json",
        {
            "run_id": "run-1",
            "run_directory": str(case.absolute() / ".runs/run-1"),
            "source_case": state.source_case,
            "original_workspace": str((tmp_path / "missing-workspace").absolute()),
            "observation_store": state.observation_store,
            "experiment": experiment.model_dump(mode="json"),
            "execution_metadata": metadata.model_dump(mode="json"),
            "original_identity": identity.model_dump(mode="json"),
            "started_at": _TIME.isoformat(),
        },
    )
    summary = {
        "schema_version": 1,
        "kind": "sampled",
        "command": "shrink",
        "plan_digest": identity.execution_plan_digest,
        "target": experiment.target.type,
        "original_context_count": len(evidence.context.nodes),
        "retained_context_count": len(evidence.context.nodes),
        "removed_context_count": 0,
        "search_result": result.search_result,
        "confirmation_result": "not-run",
        "margin": 0.2,
        "one_sided_confidence": 0.95,
    }
    if field is not None:
        sections = reduction.section_search
        assert sections is not None
        summary.update(
            section_search_enabled=True,
            max_coarse_comparisons=sections.max_coarse_comparisons,
            max_fine_comparisons=sections.max_fine_comparisons,
            coarse_comparisons_used=0,
            fine_comparisons_used=1,
            coarse_search_stopped=True,
            coarse_candidate_digest=original.digest,
            coarse_stop_reason="candidate-limit",
            coarse_final_sweep_complete=False,
            fine_search_complete=True,
            additional_removed_utf8_bytes=checkpoint.additional_removed_utf8_bytes,
            minimum_removed_utf8_bytes=sections.minimum_removed_utf8_bytes,
            additional_reduction_result=checkpoint.additional_reduction_result,
        )
    _write(destination / "summary.json", summary)
    path = destination / "experiment.toml"
    path.write_text(experiment.to_toml())
    path.chmod(0o600)
    path = destination / "retained-context.jsonl"
    path.write_text("".join(n.model_dump_json() + "\n" for n in evidence.context.nodes))
    path.chmod(0o600)
    return case, destination


def _forbid_runtime(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("offline inspection must not access processes or SQLite")


@pytest.mark.parametrize("count", [0, 8, 9, 100])
def test_snapshot_entry_scan_stops_at_nine_and_closes_the_iterator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    from ithrl.results.inspection import _entry_names

    consumed: list[int] = []
    closed: list[bool] = []

    def entries() -> Iterator[SimpleNamespace]:
        for index in range(count):
            consumed.append(index)
            assert len(consumed) <= 9
            yield SimpleNamespace(name=str(index))

    @contextmanager
    def scan(path: Path) -> Generator[Iterator[SimpleNamespace]]:
        assert path == tmp_path
        try:
            yield entries()
        finally:
            closed.append(True)

    monkeypatch.setattr("ithrl.results.inspection.os.scandir", scan)
    if count > 8:
        with pytest.raises(ValueError, match="too many entries"):
            _entry_names(tmp_path)
    else:
        assert _entry_names(tmp_path) == frozenset(str(index) for index in range(count))
    assert len(consumed) == min(count, 9)
    assert closed == [True]


def test_inspection_refuses_a_file_that_acquires_a_link_during_its_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, result = _sampled(tmp_path)
    selected = result / "result.json"
    original = selected.read_bytes()
    alias = tmp_path / "unexpected-alias"
    read = inspection_storage.read_safe_text

    def link_after_read(path: Path, **kwargs: Any) -> str:
        value = read(path, **kwargs)
        if path == selected:
            os.link(path, alias)
        return value

    monkeypatch.setattr(inspection_storage, "read_safe_text", link_after_read)
    with pytest.raises(ResultSnapshotError, match="cannot inspect"):
        load_retained_result(case, result)
    assert selected.read_bytes() == alias.read_bytes() == original


@pytest.fixture
def deterministic_saved(tmp_path: Path) -> tuple[CaseEvidence, ResultSnapshot]:
    case, _ = _case(tmp_path, "synthetic")
    outcome = CliRunner().invoke(
        app,
        [
            "shrink",
            str(case),
            "--observation-store",
            str(tmp_path / "store.sqlite"),
            "--format",
            "json",
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    loaded = load_retained_result(case, Path(json.loads(outcome.stdout)["result_path"]))
    assert loaded.deterministic is not None
    return loaded.evidence, loaded.deterministic


@pytest.mark.parametrize(
    "fault", ["parent", "unknown", "false-invalid", "unsafe-observed", "candidate", "final"]
)
def test_deterministic_trial_validation_rejects_source_inconsistent_claims(
    deterministic_saved: tuple[CaseEvidence, ResultSnapshot], fault: str
) -> None:
    evidence, snapshot = deterministic_saved
    node = next(node for node in evidence.context.nodes if node.mutable and not node.protected)
    requested = (node.id,)
    base: tuple[str, ...] = ()
    effective = tuple(sorted(evidence.context.dependency_closure(requested)))
    invalid = fault == "false-invalid"
    if fault == "parent":
        base = effective
    elif fault == "unknown":
        requested = ("ctx-unknown",)
    elif fault == "unsafe-observed":
        requested = (next(n.id for n in evidence.context.nodes if n.protected),)
    if invalid:
        effective = ()
    trial = CandidateTrial(
        trial_key=trial_key("chunk", base, requested),
        candidate_digest=None if invalid else "f" * 64,
        base_removals=base,
        requested_removals=requested,
        effective_removals=effective,
        target_observed=None if invalid else False,
        classification="invalid" if invalid else "loses",
        phase="chunk",
        runner_executed=not invalid,
        observation_id=None if invalid else "fixture-observation",
        observation_attempt=None if invalid else 1,
    )
    checkpoint = ReductionCheckpoint.model_validate(
        {
            **snapshot.checkpoint.model_dump(),
            "trials": () if fault == "final" else (trial,),
            "candidate_runs_used": 0 if fault == "final" or invalid else 1,
            "failed_candidate_observation_ids": (),
            "removed_context_ids": effective if fault == "final" else (),
            "final_sweep_complete": False,
        }
    )
    changed = ResultSnapshot.model_validate({**snapshot.model_dump(), "checkpoint": checkpoint})
    with pytest.raises(ValueError, match=r"trial|retained context"):
        inspection_storage._validate_deterministic_trials(changed, evidence)


@pytest.mark.parametrize("fault", ["calibration", "blocks", "plan"])
def test_sampled_state_and_result_require_identical_recorded_evidence(
    tmp_path: Path, fault: str
) -> None:
    _, root = _sampled(tmp_path, with_trial=True)
    result = SampledReductionEvidence.model_validate_json((root / "result.json").read_text())
    state = SampledRunState.model_validate_json((root / "sampling/sampling-state.json").read_text())
    data = state.model_dump()
    if fault == "calibration":
        data["calibration_observation_ids"] = ("unknown-observation",)
    elif fault == "blocks":
        data["blocks"] = ()
    else:
        data["blocks"][0]["plan"]["schedule_seed"] += 1
        plan = state.blocks[0].plan
        data["blocks"][0]["plan"]["schedule"] = sampling_schedule(
            plan.targets_for("baseline").max_attempts,
            plan.targets_for("candidate").max_attempts,
            data["blocks"][0]["plan"]["schedule_seed"],
        )
    changed = SampledRunState.model_validate(data)
    with pytest.raises(ValueError, match=r"sampled result|sampling snapshot"):
        inspection_storage._validate_result_state(result, changed)


@pytest.mark.parametrize("harness", ["synthetic", "codex", "copilot"])
def test_detached_sampled_snapshot_loads_without_live_state_or_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    case, result = _sampled(tmp_path, harness)
    before = {p: p.read_bytes() for root in (case, result) for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)
    loaded = load_retained_result(case, result)
    assert loaded.sampled is not None
    assert loaded.deterministic is None
    assert loaded.execution_metadata is not None
    assert loaded.execution_metadata.reconstruction_method == f"{harness}-offline-fixture-v1"
    assert loaded.retained_ids == tuple(n.id for n in loaded.evidence.context.nodes)
    assert any("observation database" in line for line in loaded.validation_limits)
    assert {p: p.read_bytes() for p in before} == before
    assert not (case / ".runs").exists()
    assert not (tmp_path / "missing-observations.sqlite").exists()


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_recorded_candidate_refusal_is_inspectable_without_reconstruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    case, result = _sampled(tmp_path, harness, with_trial=True)
    for name in ("result.json", "sampling/sampling-state.json"):
        path = result / name
        document = json.loads(path.read_text())
        checkpoint = document["checkpoint"]
        recorded = checkpoint["trials"][0]
        trial = SampledInvalidCandidateTrial(
            trial_key=recorded["trial_key"],
            base_removals=(),
            requested_removals=tuple(recorded["requested_removals"]),
            effective_removals=(),
            phase="chunk",
            classification="invalid",
        )
        checkpoint["trials"] = [trial.model_dump(mode="json")]
        if "blocks" in document:
            document["blocks"] = []
        _write(path, document)
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)

    loaded = load_retained_result(case, result)

    assert loaded.sampled is not None
    assert loaded.sampled.checkpoint.trials == (trial,)
    assert loaded.retained_ids == tuple(node.id for node in loaded.evidence.context.nodes)
    assert not (tmp_path / "missing-observations.sqlite").exists()


@pytest.mark.parametrize(
    "fault",
    ["missing", "null", "method", "policy", "limits", "content-digest", "private-field"],
)
def test_sampled_inspection_rejects_missing_or_altered_execution_metadata(
    tmp_path: Path, fault: str
) -> None:
    case, result = _sampled(tmp_path)
    path = result / "cli-session.json"
    session = json.loads(path.read_text())
    metadata = session["execution_metadata"]
    if fault == "missing":
        del session["execution_metadata"]
    elif fault == "null":
        session["execution_metadata"] = None
    elif fault == "method":
        metadata["reconstruction_method"] = "another-valid-method-v1"
    elif fault == "policy":
        metadata["declared_policy"]["provider_transport"] = "forbidden"
    elif fault == "limits":
        metadata["resource_limits"]["max_wall_time_seconds"] += 1
    elif fault == "content-digest":
        metadata["plan_content_digest"] = "f" * 64
    else:
        metadata["prompt"] = "PRIVATE_UNTRUSTED_METADATA"
    _write(path, session)
    with pytest.raises(ResultSnapshotError) as error:
        load_retained_result(case, result)
    assert str(error.value) == "cannot inspect a valid reduction snapshot for this case"


def test_zero_block_snapshot_rejects_rebound_session_and_outer_state(tmp_path: Path) -> None:
    case, result = _sampled(tmp_path)
    session_path = result / "cli-session.json"
    session = json.loads(session_path.read_text())
    session["execution_metadata"]["reconstruction_method"] = "unrelated-valid-method-v1"
    changed = ExecutionPlanMetadata.model_validate(session["execution_metadata"])
    session["original_identity"]["execution_plan_digest"] = changed.digest
    _write(session_path, session)
    state_path = result / "sampling/sampling-state.json"
    state = json.loads(state_path.read_text())
    assert not state["blocks"]
    state["original_identity"]["execution_plan_digest"] = changed.digest
    _write(state_path, state)
    with pytest.raises(ResultSnapshotError, match="cannot inspect a valid reduction snapshot"):
        load_retained_result(case, result)


def test_deterministic_snapshot_uses_case_bound_trials(tmp_path: Path) -> None:
    case, _ = _case(tmp_path, "synthetic")
    outcome = CliRunner().invoke(
        app,
        [
            "shrink",
            str(case),
            "--observation-store",
            str(tmp_path / "store.sqlite"),
            "--format",
            "json",
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    result = Path(json.loads(outcome.stdout)["result_path"])
    shutil.rmtree(case / ".runs")
    loaded = load_retained_result(case, result)
    assert loaded.deterministic is not None
    assert loaded.sampled is None
    assert len(loaded.retained_ids) == 5


@pytest.mark.parametrize(
    "change",
    [
        "schema",
        "summary-array",
        "sampling-extra",
        "session-store",
        "kind",
        "summary-count",
        "retained",
        "extra",
        "session-extra",
        "session-time",
        "target",
        "case-digest",
        "candidate-digest",
        "duplicate",
    ],
)
def test_sampled_refuses_mismatched_or_unknown_artifacts_without_content_errors(
    tmp_path: Path, change: str
) -> None:
    case, result = _sampled(tmp_path)
    if change == "schema":
        path = result / "summary.json"
        value = json.loads(path.read_text())
        value["schema_version"] = 2
        _write(path, value)
    elif change == "summary-array":
        _write(result / "summary.json", [])
    elif change == "sampling-extra":
        _write(result / "sampling/extra.json", {})
    elif change == "session-store":
        path = result / "cli-session.json"
        value = json.loads(path.read_text())
        value["observation_store"] = str(tmp_path / "another.sqlite")
        _write(path, value)
    elif change in {"kind", "summary-count"}:
        p = result / "summary.json"
        v = json.loads(p.read_text())
        v["kind" if change == "kind" else "retained_context_count"] = "PRIVATE_UNTRUSTED"
        _write(p, v)
    elif change == "retained":
        (result / "retained-context.jsonl").write_text("")
    elif change == "extra":
        _write(result / "PRIVATE_UNTRUSTED.json", {})
    elif change == "session-extra":
        p = result / "cli-session.json"
        v = json.loads(p.read_text())
        v["PRIVATE_UNTRUSTED"] = "value"
        _write(p, v)
    elif change == "session-time":
        p = result / "cli-session.json"
        v = json.loads(p.read_text())
        v["started_at"] = {"PRIVATE_UNTRUSTED": "value"}
        _write(p, v)
    elif change == "target":
        p = result / "experiment.toml"
        experiment = SampledExperimentDefinition.from_toml(p.read_text())
        target = experiment.target.model_copy(update={"command_equals": "PRIVATE_UNTRUSTED"})
        p.write_text(experiment.model_copy(update={"target": target}).to_toml())
    elif change in {"case-digest", "candidate-digest"}:
        p = result / "result.json"
        v = json.loads(p.read_text())
        v["checkpoint"]["original_identity"]["case_digest"] = (
            "f" * 64
            if change == "case-digest"
            else v["checkpoint"]["original_identity"]["case_digest"]
        )
        if change == "candidate-digest":
            v["checkpoint"]["original_candidate_digest"] = "f" * 64
        _write(p, v)
    else:
        (result / "summary.json").write_text('{"kind":"sampled","kind":"sampled"}')
    with pytest.raises(ResultSnapshotError) as error:
        load_retained_result(case, result)
    assert "PRIVATE_UNTRUSTED" not in str(error.value)


@pytest.mark.parametrize(
    ("filename", "field"),
    [("result.json", "kind"), ("sampling/sampling-state.json", "run_id")],
)
def test_sampled_refuses_conflicting_duplicate_fields_without_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    field: str,
) -> None:
    case, result = _sampled(tmp_path)
    path = result / filename
    original = path.read_text()
    tampered = '{"' + field + '": "PRIVATE_DUPLICATE_VALUE",' + original.lstrip()[1:]
    path.write_text(tampered)
    # Pydantic accepts the final valid value. The shared JSON reader must reject
    # the ambiguous document before current-format model validation starts.
    model = SampledReductionEvidence if filename == "result.json" else SampledRunState
    model.model_validate_json(tampered)
    before = {p: p.read_bytes() for root in (case, result) for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)
    with pytest.raises(ResultSnapshotError) as error:
        load_retained_result(case, result)
    assert str(error.value) == "cannot inspect a valid reduction snapshot for this case"
    assert "PRIVATE_DUPLICATE_VALUE" not in str(error.value)
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "mode", "directory-link"])
def test_sampled_refuses_unsafe_snapshot_paths_without_modifying_targets(
    tmp_path: Path, unsafe: str
) -> None:
    case, result = _sampled(tmp_path)
    path = result / "result.json"
    original = path.read_bytes()
    if unsafe == "symlink":
        alias = tmp_path / "other.json"
        path.rename(alias)
        path.symlink_to(alias)
    elif unsafe == "hardlink":
        os.link(path, tmp_path / "other.json")
    elif unsafe == "mode":
        path.chmod(0o644)
    else:
        alias = tmp_path / "sampling-other"
        (result / "sampling").rename(alias)
        (result / "sampling").symlink_to(alias, target_is_directory=True)
    with pytest.raises(ResultSnapshotError):
        load_retained_result(case, result)
    assert path.read_bytes() == original


def test_sampled_trial_binds_requested_removal_to_effective_graph_closure(tmp_path: Path) -> None:
    case, result = _sampled(tmp_path, with_trial=True)
    assert load_retained_result(case, result).sampled is not None
    evidence = CaseWorkspace.open(case).load()
    original = json.loads((result / "result.json").read_text())
    effective = original["checkpoint"]["trials"][0]["effective_removals"]
    extra = next(node.id for node in evidence.context.nodes if node.id not in effective)
    for name in ("result.json", "sampling/sampling-state.json"):
        p = result / name
        v = json.loads(p.read_text())
        checkpoint = v["checkpoint"]
        checkpoint["trials"][0]["effective_removals"] = sorted([*effective, extra])
        _write(p, v)
    # The two persisted contracts remain mutually consistent. Only comparison with the
    # immutable case graph detects the falsely claimed effective removal.
    SampledReductionEvidence.model_validate_json((result / "result.json").read_text())
    SampledRunState.model_validate_json((result / "sampling/sampling-state.json").read_text())
    with pytest.raises(ResultSnapshotError):
        load_retained_result(case, result)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("started_at", 1791331200),
        ("started_at", "1791331200"),
        ("started_at", "20261018"),
        ("started_at", "2026-10-07"),
        ("started_at", "2026-10-07T00:00:00z"),
        ("started_at", "2026-10-07 00:00:00Z"),
        ("started_at", "2026-10-07T00:00:00"),
        ("started_at", "0001-01-01T00:00:00+23:59"),
        ("started_at", "9999-12-31T23:59:59-23:59"),
        ("original_workspace", "relative"),
        ("observation_store", "/private/../store"),
        ("run_directory", "/private/foreign-run"),
    ],
)
def test_detached_inspection_uses_shared_metadata_validation(
    tmp_path: Path, field: str, value: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, result = _sampled(tmp_path)
    path = result / "cli-session.json"
    metadata = json.loads(path.read_text())
    metadata[field] = value
    _write(path, metadata)
    before = {p: p.read_bytes() for root in (case, result) for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)
    with pytest.raises(ResultSnapshotError) as error:
        load_retained_result(case, result)
    assert str(error.value) == "cannot inspect a valid reduction snapshot for this case"
    assert {p: p.read_bytes() for p in before} == before


def test_detached_inspection_compares_recorded_paths_as_paths(tmp_path: Path) -> None:
    case, result = _sampled(tmp_path)
    path = result / "cli-session.json"
    metadata = json.loads(path.read_text())
    metadata["source_case"] += "/."
    metadata["observation_store"] = metadata["observation_store"].replace("/missing-", "//missing-")
    _write(path, metadata)
    assert load_retained_result(case, result).sampled is not None


def test_complete_retained_projection_preserves_typed_incomplete_and_pending_facts(
    tmp_path: Path,
) -> None:
    case, result = _sampled(tmp_path, with_trial=True)
    state_path = result / "sampling/sampling-state.json"
    state = SampledRunState.model_validate_json(state_path.read_text())
    plan = state.blocks[-1].plan
    pending = SamplingDispatchReservation(
        block_id=plan.block_id,
        block_digest=plan.digest,
        schedule_position=0,
        arm=plan.schedule[0],
        attempt=1,
        attempt_id="attempt-" + "f" * 32,
        attempt_digest="e" * 64,
        reserved_at=plan.frozen_at,
        provider_calls=plan.provider_calls_per_attempt,
        runner_seconds=1,
    )
    changed = SampledRunState.model_validate({**state.model_dump(), "pending": pending})
    _write(state_path, changed.model_dump(mode="json"))
    loaded = load_retained_result(case, result)
    assert loaded.sampled is not None
    assert loaded.kind == "sampled"
    assert loaded.selection.removed_context_ids == loaded.sampled.checkpoint.removed_context_ids
    assert loaded.selection.mutation == loaded.sampled.checkpoint.selected_mutation
    assert loaded.confirmation_result == "not-run"
    assert not loaded.confirmation_complete
    assert not loaded.confirmation_eligible
    assert not loaded.search_complete
    assert loaded.unresolved_dispatch
    assert loaded.sampled_state == changed
    assert loaded.sampled_state is not None
    assert loaded.sampled_state.pending == pending


def test_deterministic_projection_does_not_invent_sampled_eligibility(
    deterministic_saved: tuple[CaseEvidence, ResultSnapshot],
) -> None:
    evidence, snapshot = deterministic_saved
    case = Path(snapshot.summary.source_case)
    loaded = load_retained_result(case, snapshot.root)
    assert loaded.kind == "reduction"
    assert loaded.selection.removed_context_ids == snapshot.checkpoint.removed_context_ids
    assert loaded.selection.mutation.is_empty
    assert loaded.confirmation_result == snapshot.summary.confirmation_result
    assert loaded.reported_status == snapshot.summary.status
    assert loaded.reported_stop_reason is None
    assert loaded.confirmation_complete
    assert loaded.confirmation_eligible is None
    assert loaded.search_complete == snapshot.checkpoint.final_sweep_complete
    assert loaded.sampled_state is None
    assert not loaded.unresolved_dispatch
    assert loaded.evidence.digest == evidence.digest


@pytest.mark.parametrize(
    ("status", "reason", "reported_status", "reported_reason"),
    [
        ("refused", "freshness-expired", "refused", "freshness-expired"),
        ("incomplete", "section-criterion-not-met", "incomplete", "section-criterion-not-met"),
        ("confirmed", None, "confirmed", None),
        ("PRIVATE_STATUS_123", "PRIVATE_DIAGNOSTIC_456", "unknown", "unknown"),
        ("unknown-status", "unknown-reason", "unknown", "unknown"),
        (["PRIVATE_STATUS_123"], {"reason": "PRIVATE_DIAGNOSTIC_456"}, "unknown", "unknown"),
    ],
)
def test_partial_snapshot_preserves_only_known_reported_disposition_without_admission_claims(
    tmp_path: Path,
    status: object,
    reason: object,
    reported_status: str,
    reported_reason: str | None,
) -> None:
    case, result = _sampled(tmp_path)
    path = result / "summary.json"
    summary = json.loads(path.read_text())
    summary.update(status=status, stop_reason=reason)
    _write(path, summary)
    digest = sha256(path.read_bytes()).hexdigest()
    loaded = load_retained_result(case, result)
    assert loaded.reported_status == reported_status
    assert loaded.reported_stop_reason == reported_reason
    assert dict(loaded.snapshot_file_digests)["summary.json"] == digest
    assert loaded.sampled_state is not None
    assert loaded.sampled_state.selection is None
    assert loaded.confirmation_result == "not-run"
    assert not loaded.confirmation_complete
    assert not loaded.confirmation_eligible
    assert not loaded.search_complete
    assert not loaded.unresolved_dispatch
    assert any("not verified admission facts" in item for item in loaded.validation_limits)


def test_published_paragraph_selection_retains_its_mutation_when_all_record_ids_survive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, result = _sampled(tmp_path, "codex", fine=True)
    before = {
        path: path.read_bytes()
        for root in (case, result)
        for path in root.rglob("*")
        if path.is_file()
    }
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)
    loaded = load_retained_result(case, result)
    selection = loaded.selection
    assert loaded.sampled is not None
    assert not selection.removed_context_ids
    assert loaded.retained_ids == tuple(node.id for node in loaded.evidence.context.nodes)
    assert not selection.mutation.is_empty
    assert selection.mutation == loaded.sampled.checkpoint.selected_mutation
    (edit,) = selection.mutation.edits
    assert isinstance(edit, TextSectionRemoval)
    catalog = loaded.evidence.validate_text_sections(edit)
    original = next(
        site.original_text
        for site in loaded.evidence.editable_text()
        if (site.context_id, site.content_index) == (edit.context_id, edit.content_index)
    )
    assert original
    assert remove_text_sections(original, catalog, edit) == ""
    assert loaded.confirmation_result == "not-run"
    assert not loaded.confirmation_complete
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("kind", ["reduction", "sampled"])
def test_snapshot_freezes_once_read_file_bytes_and_binds_their_exact_digests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    deterministic_saved: tuple[CaseEvidence, ResultSnapshot],
    kind: str,
) -> None:
    if kind == "sampled":
        nested = tmp_path / "sampled"
        nested.mkdir()
        case, result = _sampled(nested)
    else:
        _, snapshot = deterministic_saved
        case, result = Path(snapshot.summary.source_case), snapshot.root
    expected = {
        str(path.relative_to(result)): sha256(path.read_bytes()).hexdigest()
        for path in result.rglob("*")
        if path.is_file()
    }
    reads: Counter[str] = Counter()
    read = inspection_storage.read_safe_text

    def counted(path: Path, **kwargs: Any) -> str:
        if path.is_relative_to(result):
            reads[str(path.relative_to(result))] += 1
        return read(path, **kwargs)

    monkeypatch.setattr(inspection_storage, "read_safe_text", counted)
    loaded = load_retained_result(case, result)
    assert dict(loaded.snapshot_file_digests) == expected
    assert dict(reads) == dict.fromkeys(expected, 1)


@pytest.mark.parametrize("change", ["rewrite", "replace", "add"])
def test_snapshot_change_after_capture_refuses_publication_of_old_validated_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    case, result = _sampled(tmp_path)
    validate = inspection_storage._validate_summary

    def changed(*args: Any, **kwargs: Any) -> None:
        validate(*args, **kwargs)
        path = result / "summary.json"
        if change == "rewrite":
            path.write_text(path.read_text() + "\n")
        elif change == "replace":
            replacement = tmp_path / "replacement.json"
            replacement.write_bytes(path.read_bytes())
            replacement.chmod(0o600)
            replacement.replace(path)
        else:
            _write(result / "unexpected.json", {})

    monkeypatch.setattr(inspection_storage, "_validate_summary", changed)
    with pytest.raises(ResultSnapshotError, match="cannot inspect"):
        load_retained_result(case, result)


@pytest.mark.skipif(os.name != "posix", reason="double POSIX anchors require POSIX paths")
@pytest.mark.parametrize("double_input_root", [False, True])
@pytest.mark.parametrize("double_recorded_root", [False, True])
@pytest.mark.parametrize("kind", ["reduction", "sampled"])
def test_valid_result_contents_in_a_live_run_directory_are_not_a_published_input(
    tmp_path: Path,
    deterministic_saved: tuple[CaseEvidence, ResultSnapshot],
    monkeypatch: pytest.MonkeyPatch,
    double_input_root: bool,
    double_recorded_root: bool,
    kind: str,
) -> None:
    if kind == "sampled":
        fixture = tmp_path / "sampled"
        fixture.mkdir(mode=0o700)
        case, result = _sampled(fixture)
        run_id = "run-1"
        if double_recorded_root:
            session = json.loads((result / "cli-session.json").read_text())
            session["source_case"] = "/" + session["source_case"]
            session["run_directory"] = "/" + session["run_directory"]
            state = json.loads((result / "sampling/sampling-state.json").read_text())
            state["source_case"] = "/" + state["source_case"]
            _write(result / "cli-session.json", session)
            _write(result / "sampling/sampling-state.json", state)
    else:
        _, snapshot = deterministic_saved
        case, result = Path(snapshot.summary.source_case), snapshot.root
        run_id = snapshot.summary.run_id
        if double_recorded_root:
            summary = json.loads((result / "summary.json").read_text())
            summary["source_case"] = "/" + summary["source_case"]
            _write(result / "summary.json", summary)
    runs = case / ".runs"
    runs.mkdir(mode=0o700, exist_ok=True)
    live = runs / run_id
    if live.exists():
        shutil.rmtree(live)
    result.rename(live)
    if double_input_root:
        live = Path("/" + str(live))
    monkeypatch.setattr(Path, "resolve", _forbid_runtime)
    with pytest.raises(ResultSnapshotError, match="cannot inspect"):
        load_retained_result(case, live)


def test_deterministic_live_guard_normalizes_recorded_parent_segments(
    deterministic_saved: tuple[CaseEvidence, ResultSnapshot], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, snapshot = deterministic_saved
    case = Path(snapshot.summary.source_case)
    summary = json.loads((snapshot.root / "summary.json").read_text())
    summary["source_case"] = str(case / "absent" / "..")
    _write(snapshot.root / "summary.json", summary)
    live = case / ".runs" / snapshot.summary.run_id
    if live.exists():
        shutil.rmtree(live)
    snapshot.root.rename(live)
    monkeypatch.setattr(Path, "resolve", _forbid_runtime)
    with pytest.raises(ResultSnapshotError, match="cannot inspect"):
        load_retained_result(case, live)


@pytest.mark.parametrize("harness", ["synthetic", "codex", "copilot"])
def test_loaded_evidence_inspection_reuses_the_instance_and_path_loader_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    case, result = _sampled(tmp_path, harness)
    expected = load_retained_result(case, result)
    evidence = CaseWorkspace.open(case).load()
    monkeypatch.setattr(CaseWorkspace, "load", _forbid_runtime)
    monkeypatch.setattr(subprocess, "Popen", _forbid_runtime)
    monkeypatch.setattr(sqlite3, "connect", _forbid_runtime)
    actual = inspect_retained_result(evidence, result)
    assert actual.evidence is evidence
    assert actual.evidence.digest == expected.evidence.digest
    assert actual.sampled == expected.sampled
    assert actual.sampled_state == expected.sampled_state
    assert actual.selection == expected.selection
    assert actual.execution_metadata == expected.execution_metadata
    assert actual.snapshot_file_digests == expected.snapshot_file_digests


def test_loaded_evidence_inspection_refuses_another_source_without_content_errors(
    tmp_path: Path,
) -> None:
    case, result = _sampled(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    wrong_case, wrong_evidence = _case(other, "codex")
    for load in (
        lambda: inspect_retained_result(wrong_evidence, result),
        lambda: load_retained_result(wrong_case, result),
    ):
        with pytest.raises(ResultSnapshotError) as error:
            load()
        assert str(error.value) == "cannot inspect a valid reduction snapshot for this case"
        assert str(case) not in str(error.value)


def test_published_sampled_snapshot_under_unrelated_runs_ancestor_is_inspectable(
    tmp_path: Path,
) -> None:
    case, result = _sampled(tmp_path)
    archive = tmp_path / ".runs" / "unrelated-archive"
    archive.mkdir(parents=True, mode=0o700)
    destination = archive / "published"
    result.rename(destination)
    assert load_retained_result(case, destination).sampled is not None


def test_published_deterministic_snapshot_under_unrelated_runs_ancestor_is_inspectable(
    tmp_path: Path, deterministic_saved: tuple[CaseEvidence, ResultSnapshot]
) -> None:
    evidence, snapshot = deterministic_saved
    archive = tmp_path / ".runs" / "unrelated-archive"
    archive.mkdir(parents=True, mode=0o700)
    destination = archive / "published"
    snapshot.root.rename(destination)
    assert inspect_retained_result(evidence, destination).deterministic is not None


@pytest.mark.parametrize("with_trial", [False, True])
@pytest.mark.parametrize("call_cap", [1, 2, 3])
def test_sampled_call_bounds_must_fit_execution_limits(
    tmp_path: Path, with_trial: bool, call_cap: int
) -> None:
    case, result = _sampled(tmp_path, with_trial=with_trial, call_limit=2)
    state_path = result / "sampling/sampling-state.json"
    state = json.loads(state_path.read_text())
    state["provider_calls_per_attempt"] = call_cap
    for progress in state["blocks"]:
        progress["plan"]["provider_calls_per_attempt"] = call_cap
    saved = json.loads((result / "result.json").read_text())
    for trial in saved["checkpoint"]["trials"]:
        trial["comparison"]["evidence"]["plan"]["provider_calls_per_attempt"] = call_cap
    # The checkpoint and progress must continue to record the same frozen plans.
    state["checkpoint"] = saved["checkpoint"]
    _write(state_path, state)
    _write(result / "result.json", saved)
    if call_cap > 2:
        with pytest.raises(ResultSnapshotError, match="cannot inspect"):
            load_retained_result(case, result)
    else:
        assert load_retained_result(case, result).sampled_state is not None
