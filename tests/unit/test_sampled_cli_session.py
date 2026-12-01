"""Private sampled CLI metadata and immutable publication boundaries."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import ithrl.cli.sampled_session as sessions
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli.sampled_session import (
    SampledCliSessionError,
    load_cli_run_state,
    load_cli_session,
    save_cli_result,
    save_cli_session,
)
from ithrl.context import content_digest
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
)
from ithrl.observations import (
    Observation,
    ObservationArm,
    ObservationIdentity,
    ObservationOutcome,
    ObservationRole,
    ObservationStore,
    SamplingAttempt,
    SamplingBlockEvidence,
    SamplingBlockPlan,
    SamplingBudgetAllowance,
    sampling_schedule,
)
from ithrl.reduce import SampledConfirmation, SampledReductionCheckpoint
from ithrl.results import SampledReductionEvidence, load_sampling_snapshot
from ithrl.run_state import (
    SampledFinalSelection,
    SampledRunState,
    SampledRunStateFile,
    SamplingBudgetApproval,
)
from ithrl.runner import AttemptEvidence, ProviderAcceptanceState, RunAccounting
from ithrl.sampled_run_metadata import SampledRunMetadata
from ithrl.synthetic import extract_inference

_TIME = datetime(2026, 10, 7, tzinfo=UTC)
_TRACE = Path(__file__).parents[1] / "fixtures/synthetic-trace.json"


@dataclass
class Bundle:
    workspace: CaseWorkspace
    evidence: CaseEvidence
    state: SampledRunState
    store: ObservationStore
    result: SampledReductionEvidence
    session: SampledRunMetadata


@pytest.fixture
def bundle(tmp_path: Path) -> Bundle:
    original = extract_inference(
        _TRACE, inference_call_id="synthetic-ac-001", case_path=tmp_path / "source"
    ).load()
    deterministic = ExperimentDefinition.from_toml(original.default_experiment)
    arm = SamplingArmTarget(required_valid=2, max_attempts=3)
    reduction = SampledReductionPlan(
        search=SampledSearchPhase(original=arm, candidate=arm),
        confirmation=SampledConfirmationPhase(
            original=arm, candidate=arm, one_sided_confidence=0.95
        ),
        margin=0.2,
        freshness_seconds=60,
    )
    experiment = SampledExperimentDefinition(
        target=deterministic.target,
        oracle=deterministic.oracle,
        runner=NativeRunnerConfig(type="codex", required_capability_digest="a" * 64),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=2),
        reduction=reduction,
    )
    workspace = CaseWorkspace.create(
        tmp_path / "case",
        manifest=original.manifest,
        request=original.request,
        nodes=original.context.nodes,
        default_experiment=experiment.to_toml(),
        decision=original.decision,
    )
    evidence = workspace.load()
    metadata = ExecutionPlanMetadata(
        plan_content_digest="b" * 64,
        capability_digest="a" * 64,
        safety_policy_digest="c" * 64,
        capture_type="provider-request",
        candidate_materialization="exact-request",
        reconstruction_method="offline-fixture-v1",
        declared_policy=SafetyPolicyDeclarations(provider_transport="allowed"),
        resource_limits=ResourceLimits(max_provider_calls=1),
    )
    identity = ObservationIdentity(
        case_digest=evidence.digest,
        experiment_digest=experiment.digest,
        runner_fingerprint="credential-free-fixture",
        execution_plan_digest=metadata.digest,
        target_digest="c" * 64,
        algorithm_digest="d" * 64,
    )
    store = ObservationStore(tmp_path / "observations.sqlite")
    store.initialize()
    allowance = SamplingBudgetAllowance(
        run_id="run-1",
        max_provider_calls=50,
        max_wall_time_seconds=500,
        max_candidate_comparisons=5,
        confirmation_provider_calls=6,
        confirmation_runner_seconds=60,
    )
    state_file = SampledRunStateFile.create(
        case_root=workspace.root,
        run_id="run-1",
        store=store,
        started_at=_TIME,
        original_identity=identity,
        original_candidate_digest="e" * 64,
        provider_calls_per_attempt=1,
        approval=SamplingBudgetApproval(
            approval_id="approval-1", approved_at=_TIME, allowance=allowance
        ),
    )
    checkpoint = SampledReductionCheckpoint(
        reduction=reduction,
        original_identity=identity,
        original_candidate_digest="e" * 64,
        best_candidate_digest="e" * 64,
        removed_context_ids=(),
    )
    with state_file.acquire_lock(store):
        state = state_file.save_checkpoint(store, checkpoint)
    original_workspace = tmp_path / "original"
    original_workspace.mkdir(mode=0o700)
    session = SampledRunMetadata(
        run_id="run-1",
        run_directory=state_file.path.parent,
        source_case=workspace.root.absolute(),
        original_workspace=original_workspace.absolute(),
        observation_store=store.path.absolute(),
        experiment=experiment,
        execution_metadata=metadata,
        original_identity=identity,
        started_at=_TIME,
    )
    result = SampledReductionEvidence(
        checkpoint=checkpoint,
        search_result="search-incomplete",
        selected_candidate_digest="e" * 64,
        selected_at=_TIME,
    )
    save_cli_session(state_file.path.parent, session)
    return Bundle(workspace, evidence, state, store, result, session)


def _publish(bundle: Bundle) -> Path:
    return save_cli_result(
        bundle.workspace,
        bundle.evidence,
        bundle.state,
        bundle.store,
        bundle.result,
        bundle.session,
        {"status": "incomplete", "result_path": None},
    )


def test_live_metadata_roundtrip_is_immutable_and_private(bundle: Bundle) -> None:
    assert load_cli_session(bundle.session.run_directory) == bundle.session
    assert load_cli_run_state(bundle.session.run_directory) == bundle.state
    path = bundle.session.run_directory / "cli-session.json"
    original = path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(SampledCliSessionError):
        save_cli_session(bundle.session.run_directory, bundle.session)
    assert path.read_bytes() == original
    with pytest.raises(ValidationError):
        bundle.session.__setattr__("run_id", "changed")


@pytest.mark.parametrize(
    "change",
    [
        "relative",
        "traversal",
        "foreign-run",
        "calibration-only",
        "identity",
        "naive-time",
        "numeric-time",
        "extra",
    ],
)
def test_session_contract_rejects_unbound_inputs(bundle: Bundle, change: str) -> None:
    values = bundle.session.model_dump()
    match change:
        case "relative":
            values["original_workspace"] = Path("relative")
        case "traversal":
            values["observation_store"] = bundle.session.source_case / ".." / "store"
        case "foreign-run":
            values["run_directory"] = bundle.session.source_case / ".runs" / "another"
        case "calibration-only":
            values["experiment"] = bundle.session.experiment.model_copy(update={"reduction": None})
        case "identity":
            values["original_identity"] = bundle.session.original_identity.model_copy(
                update={"experiment_digest": "wrong"}
            )
        case "naive-time":
            values["started_at"] = _TIME.replace(tzinfo=None)
        case "numeric-time":
            values["started_at"] = _TIME.timestamp()
        case "extra":
            values["credential"] = "never-accepted"
    with pytest.raises(ValidationError):
        SampledRunMetadata.model_validate(values)


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "mode", "oversized", "duplicate"])
def test_session_read_refuses_unsafe_files_without_modifying_target(
    bundle: Bundle, unsafe: str, tmp_path: Path
) -> None:
    path = bundle.session.run_directory / "cli-session.json"
    original = path.read_bytes()
    alias = tmp_path / "alias.json"
    if unsafe in {"symlink", "hardlink"}:
        path.rename(alias)
        if unsafe == "symlink":
            path.symlink_to(alias)
        else:
            os.link(alias, path)
    elif unsafe == "mode":
        path.chmod(0o644)
    elif unsafe == "oversized":
        path.write_bytes(b" " * (sessions._MAX_SESSION_BYTES + 1))
    else:
        path.write_text('{"run_id":"run-1","run_id":"run-1"}', encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(SampledCliSessionError):
        load_cli_session(bundle.session.run_directory)
    assert path.read_bytes() == before
    if unsafe in {"symlink", "hardlink"}:
        assert alias.read_bytes() == original


def test_result_roundtrip_preserves_source_and_complete_private_snapshot(bundle: Bundle) -> None:
    protected = {
        name: (bundle.workspace.root / name).read_bytes()
        for name in (
            "case.toml",
            "context.jsonl",
            "request.json",
            "experiments/default.toml",
        )
    }
    destination = _publish(bundle)
    assert load_cli_session(destination) == bundle.session
    assert load_sampling_snapshot(destination / "sampling", bundle.store) == bundle.state
    assert json.loads((destination / "summary.json").read_text())["result_path"] == str(destination)
    retained = (destination / "retained-context.jsonl").read_text().splitlines()
    assert retained == [node.model_dump_json() for node in bundle.evidence.context.nodes]
    assert destination.stat().st_mode & 0o777 == 0o700
    assert all(
        path.stat().st_mode & 0o777 == 0o600 for path in destination.iterdir() if path.is_file()
    )
    assert protected == {name: (bundle.workspace.root / name).read_bytes() for name in protected}


def test_readonly_live_state_does_not_open_or_create_sqlite(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_self: ObservationStore) -> None:
        raise AssertionError("read-only metadata must not initialize SQLite")

    monkeypatch.setattr(ObservationStore, "initialize", refuse)
    assert load_cli_run_state(bundle.session.run_directory) == bundle.state


def test_result_pointer_cannot_substitute_for_live_state(bundle: Bundle) -> None:
    destination = _publish(bundle)
    with pytest.raises(SampledCliSessionError):
        load_cli_run_state(destination)


def test_historical_result_points_to_current_live_authority(bundle: Bundle) -> None:
    destination = _publish(bundle)
    state_file = SampledRunStateFile.open(bundle.session.run_directory)
    allowance = bundle.state.allowance.model_copy(update={"max_provider_calls": 51})
    with state_file.acquire_lock(bundle.store):
        current = state_file.extend_budget(
            bundle.store,
            SamplingBudgetApproval(
                approval_id="approval-2", approved_at=_TIME, allowance=allowance
            ),
        )
    assert load_cli_session(destination) == bundle.session
    assert load_cli_run_state(bundle.session.run_directory) == current
    assert load_sampling_snapshot(destination / "sampling", bundle.store) == bundle.state
    with pytest.raises(SampledCliSessionError):
        _publish(bundle)
    assert len(tuple(destination.parent.iterdir())) == 1


@pytest.mark.parametrize(
    "change", [None, "selection-time", "missing-confirmation", "plan", "not-selected", "references"]
)
def test_result_binds_durable_selection_and_unstarted_confirmation(
    bundle: Bundle, change: str | None
) -> None:
    checkpoint = bundle.result.checkpoint
    holdout = content_digest({"run_id": bundle.state.run_id, "role": "confirmation"})
    seed = int(holdout[:16], 16)
    plan = SamplingBlockPlan(
        block_id=f"confirmation-{holdout}",
        role="confirmation",
        procedure=checkpoint.reduction,
        original_identity=bundle.session.original_identity,
        candidate_identity=bundle.session.original_identity,
        original_candidate_digest=checkpoint.original_candidate_digest,
        candidate_digest=checkpoint.best_candidate_digest,
        frozen_at=_TIME + timedelta(seconds=2),
        schedule_seed=seed,
        schedule=sampling_schedule(3, 3, seed),
        provider_calls_per_attempt=1,
    )
    selection = SampledFinalSelection(
        checkpoint_digest=content_digest(checkpoint.model_dump(mode="json")),
        selected_at=_TIME + timedelta(seconds=1),
        plan=plan,
    )
    state_file = SampledRunStateFile.open(bundle.session.run_directory)
    if change != "not-selected":
        with state_file.acquire_lock(bundle.store):
            bundle.state = state_file.select_candidate(bundle.store, selection)
    confirmation = SampledConfirmation.from_evidence(SamplingBlockEvidence(plan=plan, attempts=()))
    bundle.result = bundle.result.model_copy(
        update={"selected_at": selection.selected_at, "confirmation": confirmation}
    )
    if change == "not-selected":
        SampledReductionEvidence.model_validate_json(bundle.result.model_dump_json())
        with pytest.raises(SampledCliSessionError) as refused:
            _publish(bundle)
        assert str(refused.value.__cause__) == "result confirmation requires durable selection"
        assert not (bundle.workspace.root / "results").exists()
        assert load_cli_run_state(bundle.session.run_directory) == bundle.state
        return
    destination = _publish(bundle)
    assert load_cli_session(destination) == bundle.session
    if change is None:
        return
    if change == "selection-time":
        changed = bundle.result.model_copy(
            update={"selected_at": selection.selected_at + timedelta(milliseconds=500)}
        )
    elif change == "missing-confirmation":
        changed = bundle.result.model_copy(update={"confirmation": None})
    elif change == "references":
        arm = plan.schedule[0]
        observed = SamplingAttempt(
            schedule_position=0,
            observation=Observation(
                **plan.original_identity.model_dump(),
                observation_id="unreferenced-confirmation",
                candidate_digest=plan.candidate_digest,
                role=ObservationRole.CONFIRMATION,
                arm=ObservationArm(arm),
                attempt=1,
                recorded_at=plan.frozen_at + timedelta(microseconds=1),
                outcome=ObservationOutcome.MATCH,
                attempt_evidence=AttemptEvidence(
                    attempt_id="attempt-" + "f" * 32,
                    attempt_digest="f" * 64,
                    termination_reason="completed",
                    provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
                    effective_policy_digest="c" * 64,
                    accounting=RunAccounting(),
                ),
            ),
        )
        changed = bundle.result.model_copy(
            update={
                "confirmation": SampledConfirmation.from_evidence(
                    SamplingBlockEvidence(plan=plan, attempts=(observed,))
                )
            }
        )
    else:
        changed_plan = plan.model_copy(update={"frozen_at": plan.frozen_at + timedelta(seconds=1)})
        changed = bundle.result.model_copy(
            update={
                "confirmation": SampledConfirmation.from_evidence(
                    SamplingBlockEvidence(plan=changed_plan, attempts=())
                )
            }
        )
    (destination / "result.json").write_text(changed.model_dump_json(), encoding="utf-8")
    with pytest.raises(SampledCliSessionError):
        load_cli_session(destination)
    bundle.result = changed
    with pytest.raises(SampledCliSessionError):
        _publish(bundle)


@pytest.mark.parametrize("change", ["execution-metadata", "original-workspace"])
def test_result_rejects_changed_pointer_and_unrelated_location(
    bundle: Bundle, tmp_path: Path, change: str
) -> None:
    destination = _publish(bundle)
    pointer = destination / "cli-session.json"
    if change == "execution-metadata":
        changed = bundle.session.model_copy(
            update={
                "execution_metadata": bundle.session.execution_metadata.model_copy(
                    update={"resource_limits": ResourceLimits(max_provider_calls=2)}
                )
            }
        )
    else:
        changed = bundle.session.model_copy(
            update={"original_workspace": tmp_path / "different-original"}
        )
        SampledRunMetadata.model_validate_json(changed.model_dump_json())
    pointer.write_text(changed.model_dump_json(), encoding="utf-8")
    with pytest.raises(SampledCliSessionError) as refused:
        load_cli_session(destination)
    if change == "original-workspace":
        assert str(refused.value.__cause__) == "result session differs from its live run"
    pointer.write_text(bundle.session.model_dump_json(), encoding="utf-8")
    destination.rename(tmp_path / "unrelated")
    with pytest.raises(SampledCliSessionError):
        load_cli_session(tmp_path / "unrelated")


def test_result_publication_refuses_existing_destination(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    destination = _publish(bundle)
    original = (destination / "result.json").read_bytes()
    with pytest.raises(SampledCliSessionError):
        _publish(bundle)
    assert (destination / "result.json").read_bytes() == original
    assert not tuple(destination.parent.glob(".sampled-*"))


def test_failed_snapshot_publication_cleans_only_owned_staging(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_kwargs: object) -> Path:
        raise ValueError("injected safe snapshot refusal")

    monkeypatch.setattr(sessions, "write_sampling_snapshot", refuse)
    with pytest.raises(SampledCliSessionError):
        _publish(bundle)
    assert not tuple((bundle.workspace.root / "results").iterdir())
    assert load_cli_session(bundle.session.run_directory) == bundle.session


def test_snapshot_publisher_side_files_stay_outside_result(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    publisher = sessions.write_sampling_snapshot

    def publish(*, destination: Path, state: SampledRunState, store: ObservationStore) -> Path:
        path = publisher(destination=destination, state=state, store=store)
        (path.parent / "private-publication-marker").write_text("owned staging only")
        return path

    monkeypatch.setattr(sessions, "write_sampling_snapshot", publish)
    destination = _publish(bundle)
    assert load_cli_session(destination) == bundle.session
    assert not (destination / "private-publication-marker").exists()
    assert not tuple(destination.parent.glob(".sampled-*"))


def test_publication_rejects_mismatched_state_without_creating_results(bundle: Bundle) -> None:
    bundle.state = bundle.state.model_copy(update={"run_id": "different"})
    with pytest.raises(SampledCliSessionError):
        _publish(bundle)
    assert not (bundle.workspace.root / "results").exists()


@pytest.mark.parametrize("mismatch", ["source-case", "store", "evidence", "calibration"])
def test_publication_refuses_valid_but_unassociated_inputs_without_creating_results(
    bundle: Bundle, tmp_path: Path, mismatch: str
) -> None:
    if mismatch == "source-case":
        bundle.session = bundle.session.model_copy(update={"source_case": tmp_path / "other-case"})
        expected = "publication session does not match the source case"
    else:
        expected = "publication evidence does not match the exact run"
        if mismatch == "store":
            bundle.store = ObservationStore(tmp_path / "other.sqlite")
        elif mismatch == "calibration":
            bundle.result = SampledReductionEvidence.model_validate_json(
                bundle.result.model_copy(
                    update={"calibration_observation_ids": ("foreign",)}
                ).model_dump_json()
            )
        else:
            bundle.evidence = CaseEvidence(
                manifest=bundle.evidence.manifest.model_copy(update={"adapter_version": "other"}),
                request=bundle.evidence.request,
                context=bundle.evidence.context,
                default_experiment=bundle.evidence.default_experiment,
            )
    with pytest.raises(SampledCliSessionError) as caught:
        _publish(bundle)
    assert str(caught.value.__cause__) == expected
    assert not (bundle.workspace.root / "results").exists()


def test_private_session_read_refuses_a_link_acquired_after_reading(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = bundle.session.run_directory / "cli-session.json"
    before = path.read_bytes()
    read = sessions.read_safe_text
    alias = tmp_path / "late-link"

    def linked_after_read(source: Path, *, max_bytes: int, label: str) -> str:
        assert source == path
        text = read(source, max_bytes=max_bytes, label=label)
        os.link(path, alias)
        return text

    monkeypatch.setattr(sessions, "read_safe_text", linked_after_read)
    with pytest.raises(SampledCliSessionError, match="acquired an unsafe link"):
        sessions._read_private(path, max_bytes=len(before))
    assert path.read_bytes() == alias.read_bytes() == before


def test_directory_sync_is_a_noop_on_non_posix_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Replace this module's OS interface, leaving pathlib's platform unchanged.
    monkeypatch.setattr(sessions, "os", SimpleNamespace(name="nt"))
    sessions._sync_directory(tmp_path)


def test_session_save_refuses_another_run_directory(bundle: Bundle, tmp_path: Path) -> None:
    foreign = tmp_path / "foreign-run"
    foreign.mkdir(mode=0o700)
    with pytest.raises(SampledCliSessionError) as refused:
        save_cli_session(foreign, bundle.session)
    assert str(refused.value.__cause__) == "session destination does not match the live run"
    assert not tuple(foreign.iterdir())
    assert load_cli_session(bundle.session.run_directory) == bundle.session


def test_session_byte_limit_preserves_existing_live_metadata(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = bundle.session.run_directory / "cli-session.json"
    before = path.read_bytes()
    monkeypatch.setattr(sessions, "_MAX_SESSION_BYTES", len(before) - 1)
    with pytest.raises(SampledCliSessionError) as refused:
        save_cli_session(bundle.session.run_directory, bundle.session)
    assert str(refused.value.__cause__) == "sampled CLI session exceeds its byte limit"
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["experiment", "checkpoint"])
def test_result_read_rejects_valid_but_unassociated_evidence(bundle: Bundle, change: str) -> None:
    destination = _publish(bundle)
    if change == "experiment":
        changed_experiment = bundle.session.experiment.model_copy(
            update={
                "calibration": SampledCalibrationPhase(
                    required_valid=2, minimum_matches=1, max_attempts=2
                )
            }
        )
        path = destination / "experiment.toml"
        path.write_text(changed_experiment.to_toml(), encoding="utf-8")
        expected = "result identities differ from its session"
    else:
        checkpoint = bundle.result.checkpoint.model_copy(
            update={
                "reduction": bundle.result.checkpoint.reduction.model_copy(
                    update={"freshness_seconds": 61}
                )
            }
        )
        changed_result = bundle.result.model_copy(update={"checkpoint": checkpoint})
        # This is valid result evidence, so rejection must come from its saved association.
        SampledReductionEvidence.model_validate_json(changed_result.model_dump_json())
        path = destination / "result.json"
        path.write_text(changed_result.model_dump_json(), encoding="utf-8")
        expected = "result differs from its sampling snapshot"
    before = path.read_bytes()
    with pytest.raises(SampledCliSessionError) as refused:
        load_cli_session(destination)
    assert str(refused.value.__cause__) == expected
    assert path.read_bytes() == before
    assert load_cli_run_state(bundle.session.run_directory) == bundle.state


def test_result_size_limit_refuses_before_publication_and_allows_recovery(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_path = bundle.session.run_directory / "sampled-state.json"
    before = live_path.read_bytes()
    limit = len(before) + 1024
    with monkeypatch.context() as patched:
        patched.setattr(sessions, "_MAX_RESULT_BYTES", limit)
        with pytest.raises(SampledCliSessionError) as refused:
            save_cli_result(
                bundle.workspace,
                bundle.evidence,
                bundle.state,
                bundle.store,
                bundle.result,
                bundle.session,
                {"status": "x" * limit},
            )
        assert str(refused.value.__cause__) == "sampled CLI result exceeds its file limit"
    assert not (bundle.workspace.root / "results").exists()
    assert live_path.read_bytes() == before
    destination = _publish(bundle)
    assert load_cli_session(destination) == bundle.session


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "extra", "sampling-extra"])
def test_result_read_refuses_unsafe_or_unexpected_entries(
    bundle: Bundle, unsafe: str, tmp_path: Path
) -> None:
    destination = _publish(bundle)
    path = destination / "result.json"
    original = path.read_bytes()
    if unsafe in {"symlink", "hardlink"}:
        alias = tmp_path / "result-alias.json"
        path.rename(alias)
        if unsafe == "symlink":
            path.symlink_to(alias)
        else:
            os.link(alias, path)
    else:
        parent = destination if unsafe == "extra" else destination / "sampling"
        (parent / "unexpected").write_text("never interpreted", encoding="utf-8")
    with pytest.raises(SampledCliSessionError):
        load_cli_session(destination)
    assert path.read_bytes() == original


def test_active_session_refuses_different_bound_state(bundle: Bundle) -> None:
    path = bundle.session.run_directory / "sampled-state.json"
    changed = json.loads(path.read_text())
    changed["started_at"] = "2026-10-07T00:00:01Z"
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(SampledCliSessionError):
        load_cli_session(bundle.session.run_directory)
    with pytest.raises(SampledCliSessionError):
        load_cli_run_state(bundle.session.run_directory)


@pytest.mark.parametrize("change", ["materialization", "profile", "selection-time"])
def test_result_rejects_snapshot_with_different_execution_association(
    bundle: Bundle, change: str
) -> None:
    destination = _publish(bundle)
    state_path = destination / "sampling" / "sampling-state.json"
    if change == "selection-time":
        path = destination / "result.json"
        changed = bundle.result.model_copy(update={"selected_at": _TIME - timedelta(seconds=1)})
        path.write_text(changed.model_dump_json(), encoding="utf-8")
    else:
        changed = json.loads(state_path.read_text())
        key = (
            "original_candidate_digest"
            if change == "materialization"
            else "provider_calls_per_attempt"
        )
        changed[key] = "f" * 64 if change == "materialization" else 2
        state_path.write_text(json.dumps(changed), encoding="utf-8")
    before = {path: path.read_bytes() for path in (state_path, destination / "result.json")}
    with pytest.raises(SampledCliSessionError):
        load_cli_session(destination)
    assert before == {path: path.read_bytes() for path in before}


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "mode", "oversized", "duplicate"])
def test_live_state_loader_refuses_unsafe_files(
    bundle: Bundle, unsafe: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = bundle.session.run_directory / "sampled-state.json"
    if unsafe in {"symlink", "hardlink"}:
        alias = tmp_path / "state-alias.json"
        path.rename(alias)
        if unsafe == "symlink":
            path.symlink_to(alias)
        else:
            os.link(alias, path)
    elif unsafe == "mode":
        path.chmod(0o644)
    elif unsafe == "oversized":
        monkeypatch.setattr(sessions, "_MAX_RESULT_BYTES", path.stat().st_size - 1)
    else:
        path.write_text('{"run_id":"run-1","run_id":"run-1"}', encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(SampledCliSessionError):
        load_cli_run_state(bundle.session.run_directory)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "started_at",
    [
        1791331200,
        1791331200.0,
        "1791331200",
        "20261018",
        "2026-10-07",
        "2026-10-07T00:00:00z",
        "2026-10-07 00:00:00Z",
    ],
)
def test_run_metadata_requires_rfc3339_datetime_string(bundle: Bundle, started_at: object) -> None:
    values = bundle.session.model_dump(mode="json")
    values["started_at"] = started_at
    with pytest.raises(ValidationError):
        SampledRunMetadata.model_validate_json(json.dumps(values))
    (bundle.session.run_directory / "cli-session.json").write_text(json.dumps(values))
    with pytest.raises(SampledCliSessionError) as error:
        load_cli_session(bundle.session.run_directory)
    assert str(error.value) == "cannot load private sampled CLI session"


def test_run_metadata_associates_normalized_paths_without_access(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("metadata association must not access recorded paths")

    values = bundle.session.model_dump(mode="json")
    values["source_case"] += "/."
    state = bundle.state.model_copy(
        update={
            "source_case": str(bundle.session.source_case) + "/.",
            "observation_store": str(bundle.session.observation_store.parent)
            + "//"
            + bundle.session.observation_store.name,
        }
    )
    monkeypatch.setattr(Path, "stat", refuse)
    monkeypatch.setattr(Path, "lstat", refuse)
    monkeypatch.setattr(Path, "resolve", refuse)
    metadata = SampledRunMetadata.model_validate_json(json.dumps(values))
    assert metadata.matches_state(state)


@pytest.mark.parametrize(
    ("started_at", "expected"),
    [
        ("2026-10-07T00:00:00Z", _TIME),
        ("2026-10-07T02:00:00+02:00", _TIME),
        ("2026-10-06T22:00:00-02:00", _TIME),
        ("2026-10-07T00:00:00.123456Z", _TIME.replace(microsecond=123456)),
    ],
)
def test_run_metadata_normalizes_supported_rfc3339_timestamps(
    bundle: Bundle, started_at: str, expected: datetime
) -> None:
    values = bundle.session.model_dump(mode="json")
    values["started_at"] = started_at
    metadata = SampledRunMetadata.model_validate_json(json.dumps(values))
    assert metadata.started_at == expected
    assert metadata.started_at.tzinfo is UTC


@pytest.mark.parametrize("started_at", ["0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59"])
def test_run_metadata_rejects_timestamps_outside_utc_range(bundle: Bundle, started_at: str) -> None:
    values = bundle.session.model_dump(mode="json")
    values["started_at"] = started_at
    with pytest.raises(ValidationError) as error:
        SampledRunMetadata.model_validate_json(json.dumps(values))
    assert error.value.errors(include_input=False, include_context=False)[0]["msg"] == (
        "Value error, session start must be within the supported UTC range"
    )
    python_values = bundle.session.model_dump()
    python_values["started_at"] = datetime.fromisoformat(started_at)
    with pytest.raises(ValidationError):
        SampledRunMetadata.model_validate(python_values)
    path = bundle.session.run_directory / "cli-session.json"
    path.write_text(json.dumps(values))
    before = path.read_bytes()
    with pytest.raises(SampledCliSessionError) as live_error:
        load_cli_session(bundle.session.run_directory)
    assert str(live_error.value) == "cannot load private sampled CLI session"
    assert path.read_bytes() == before
