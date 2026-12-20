"""Read saved reductions without live state, runtime detection or observation-store access."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import lstat_regular_file, read_safe_text, validate_existing_root
from ithrl.context import ContextGraphError, content_digest
from ithrl.execution import ExecutionPlanMetadata
from ithrl.experiment import ExperimentDefinition, SampledExperimentDefinition
from ithrl.extraction import validate_experiment_target, validate_extracted_case
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.observations import ObservationIdentity
from ithrl.reduce import ResumeMismatchError, SampledInvalidCandidateTrial
from ithrl.results.models import (
    ResultSnapshot,
    ResultSnapshotError,
    ResultSummary,
    SampledReductionEvidence,
)
from ithrl.results.validation import loads_json, validate_contents, validate_result_case
from ithrl.run_state import SampledRunState
from ithrl.runner import Candidate
from ithrl.sampled_run_metadata import SampledRunMetadata
from ithrl.text_sections import TextSectionRemoval

_MAX_FILE_BYTES = 64 * 1024 * 1024
_MAX_SESSION_BYTES = 1024 * 1024
_SAMPLED_FILES = frozenset(
    {"summary.json", "result.json", "experiment.toml", "retained-context.jsonl", "cli-session.json"}
)
_DETERMINISTIC_FILES = frozenset(
    {
        "summary.json",
        "retained-context.jsonl",
        "experiment.toml",
        "provenance.json",
        "execution-plan.json",
        "checkpoint.json",
    }
)
# Sampled summary presentation is not a durable admission contract. Preserve only
# repository-owned codes; arbitrary diagnostics may contain private source or credentials.
_REPORTED_STATUSES = frozenset(
    {
        "calibrated",
        "reduced",
        "stopped",
        "interrupted",
        "confirmation-failed",
        "not-observed",
        "failed",
        "ready",
        "running",
        "confirmed",
        "inconclusive",
        "incomplete",
        "refused",
    }
)
_REPORTED_STOP_REASONS = frozenset(
    {
        "attempt-limit",
        "candidate-limit",
        "clock-precedes-progress",
        "confirmation-already-started",
        "confirmation-call-reserve",
        "confirmation-time-reserve",
        "execution-refused",
        "freshness-budget",
        "freshness-expired",
        "ineligible-prior-block",
        "no-retained-fields",
        "provider-call-budget",
        "safety-refusal",
        "section-criterion-not-met",
        "token-estimate-unavailable",
        "trial-limit",
        "unfinished-prior-block",
        "unresolved-dispatch",
        "unsafe-prior-attempt",
        "unsafe-retry",
        "user-interrupt",
        "valid-sample-limit",
        "wall-time-budget",
        "wall-time-exhausted",
    }
)
_OFFLINE_LIMITS = (
    "Inspection checks saved evidence and identities without opening the observation database.",
    "Saved observations and historical execution are not independently reverified.",
    "Saved summary status and stop reason are reported metadata, not verified admission facts.",
)


@dataclass(frozen=True, slots=True, repr=False)
class RetainedResult:
    """Validated in-memory input for a content-safe inspection report."""

    evidence: CaseEvidence
    experiment: ExperimentDefinition | SampledExperimentDefinition
    retained_ids: tuple[str, ...]
    execution_metadata: ExecutionPlanMetadata
    deterministic: ResultSnapshot | None = None
    sampled: SampledReductionEvidence | None = None
    validation_limits: tuple[str, ...] = _OFFLINE_LIMITS
    sampled_state: SampledRunState | None = None
    snapshot_file_digests: tuple[tuple[str, str], ...] = ()
    # These sanitized labels are reported-unverified even when the code is recognized.
    reported_status: str = "unknown"
    reported_stop_reason: str | None = None

    @property
    def selection(self) -> ContextSelection:
        """The complete source-bound selection, including recorded paragraph edits."""

        if self.sampled is not None:
            checkpoint = self.sampled.checkpoint
            return ContextSelection(
                removed_context_ids=checkpoint.removed_context_ids,
                mutation=checkpoint.selected_mutation,
            )
        if self.deterministic is not None:
            return ContextSelection(
                removed_context_ids=self.deterministic.checkpoint.removed_context_ids
            )
        raise ValueError("retained result has no validated selection")

    @property
    def kind(self) -> Literal["reduction", "sampled"]:
        return "sampled" if self.sampled is not None else "reduction"

    @property
    def confirmation_result(self) -> str:
        """Recorded disposition, without asserting compatibility with a new profile."""

        if self.sampled is not None:
            return self.sampled.confirmation_result
        if self.deterministic is not None:
            return self.deterministic.summary.confirmation_result
        raise ValueError("retained result has no validated confirmation facts")

    @property
    def search_complete(self) -> bool:
        if self.sampled is not None:
            return self.sampled.checkpoint.search_complete
        return bool(self.deterministic and self.deterministic.checkpoint.final_sweep_complete)

    @property
    def confirmation_complete(self) -> bool:
        if self.sampled is not None:
            confirmation = self.sampled.confirmation
            return confirmation is not None and confirmation.evidence.complete
        return self.confirmation_result != "not-run"

    @property
    def confirmation_eligible(self) -> bool | None:
        """Sampled eligibility; deterministic evidence has no sampled eligibility claim."""

        if self.sampled is None:
            return None
        confirmation = self.sampled.confirmation
        return confirmation is not None and confirmation.evidence.eligible

    @property
    def unresolved_dispatch(self) -> bool:
        return self.sampled_state is not None and self.sampled_state.pending is not None


def load_retained_result(case_path: Path, result_path: Path) -> RetainedResult:
    """Load and bind a current result snapshot without following recorded external paths.

    No live run, original workspace, native installation or SQLite store is required.
    Result and case validation errors intentionally omit their untrusted input values.
    """

    try:
        evidence = CaseWorkspace.open(case_path.absolute()).load()
    except (OSError, UnicodeError, ValueError, TypeError):
        raise ResultSnapshotError(
            "cannot inspect a valid reduction snapshot for this case"
        ) from None
    return inspect_retained_result(evidence, result_path)


def inspect_retained_result(evidence: CaseEvidence, result_path: Path) -> RetainedResult:
    """Bind a published snapshot to already loaded immutable case evidence.

    Reuse the supplied evidence instance without rereading its case workspace. Source
    and snapshot validation retain the path loader's content-safe error contract.
    """

    try:
        validate_extracted_case(evidence)
        root = validate_existing_root(result_path.absolute())
        captured = _capture_snapshot(root)
        summary = captured.object("summary.json")
        if summary.get("kind") == "reduction":
            snapshot = _load_deterministic(root, captured)
            live = Path(snapshot.summary.source_case) / ".runs" / snapshot.summary.run_id
            if _normalized_recorded_path(root) == _normalized_recorded_path(live):
                raise ValueError("live run directories are not published results")
            validate_result_case(snapshot, evidence)
            if evidence.decision is not None:
                validate_experiment_target(evidence.decision, snapshot.experiment.target)
            _validate_deterministic_trials(snapshot, evidence)
            loaded = RetainedResult(
                evidence=evidence,
                experiment=snapshot.experiment,
                retained_ids=snapshot.summary.retained_context_ids,
                execution_metadata=snapshot.execution_plan.inspection_metadata,
                deterministic=snapshot,
            )
        else:
            loaded = _load_sampled(captured, evidence, summary)
        captured.verify_unchanged()
        reason = summary.get("stop_reason")
        return replace(
            loaded,
            snapshot_file_digests=captured.file_digests,
            reported_status=_reported_code(summary.get("status"), _REPORTED_STATUSES),
            reported_stop_reason=None
            if reason is None
            else _reported_code(reason, _REPORTED_STOP_REASONS),
        )
    except (OSError, UnicodeError, ValueError, TypeError):
        raise ResultSnapshotError(
            "cannot inspect a valid reduction snapshot for this case"
        ) from None


def _reported_code(value: Any, allowed: frozenset[str]) -> str:
    return value if isinstance(value, str) and value in allowed else "unknown"


def _normalized_recorded_path(path: Path) -> Path:
    """Compare lexical paths without resolving or accessing recorded locations."""

    normalized = Path(os.path.normpath(path.absolute()))
    if os.name == "posix" and normalized.anchor == "//":
        return Path("/", *normalized.parts[1:])
    return normalized


def _read_private(path: Path, *, max_bytes: int = _MAX_FILE_BYTES) -> str:
    metadata = lstat_regular_file(path, label="inspection input")
    if metadata.st_nlink != 1 or (os.name == "posix" and stat.S_IMODE(metadata.st_mode) != 0o600):
        raise ValueError("inspection input must be private and single-link")
    raw = read_safe_text(path, max_bytes=max_bytes, label="inspection input")
    if _fingerprint(lstat_regular_file(path, label="inspection input")) != _fingerprint(metadata):
        raise ValueError("inspection input changed during its read")
    return raw


def _fingerprint(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _entry_names(root: Path) -> frozenset[str]:
    names: set[str] = set()
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index == 8:
                raise ValueError("snapshot has too many entries")
            names.add(entry.name)
    return frozenset(names)


@dataclass(frozen=True, slots=True, repr=False)
class _CapturedSnapshot:
    root: Path
    texts: dict[str, str]
    metadata: dict[str, tuple[int, ...]]
    directories: dict[str, tuple[tuple[int, ...], frozenset[str]]]

    def object(self, name: str) -> dict[str, Any]:
        value = loads_json(self.texts[name], label="inspection input")
        if not isinstance(value, dict):
            raise ValueError("inspection input requires an object")
        return value

    @property
    def file_digests(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (name, sha256(raw.encode("utf-8")).hexdigest())
            for name, raw in sorted(self.texts.items())
        )

    def verify_unchanged(self) -> None:
        for name, (metadata, names) in self.directories.items():
            path = validate_existing_root(self.root / name)
            if _fingerprint(path.lstat()) != metadata or _entry_names(path) != names:
                raise ValueError("snapshot directory changed during inspection")
        for name, metadata in self.metadata.items():
            if (
                _fingerprint(lstat_regular_file(self.root / name, label="inspection input"))
                != metadata
            ):
                raise ValueError("snapshot file changed during inspection")


def _capture_snapshot(root: Path) -> _CapturedSnapshot:
    """Freeze each bounded file once and reject changes through the end of validation."""

    directories = {".": (_fingerprint(root.lstat()), _entry_names(root))}
    summary_path = root / "summary.json"
    metadata = {"summary.json": _fingerprint(lstat_regular_file(summary_path, label="summary"))}
    texts = {"summary.json": _read_private(summary_path)}
    captured = _CapturedSnapshot(root, texts, metadata, directories)
    summary = captured.object("summary.json")
    if type(summary.get("schema_version")) is not int or summary["schema_version"] != 1:
        raise ValueError("unsupported summary schema")
    if summary.get("kind") == "sampled":
        expected = _SAMPLED_FILES | {"sampling"}
        sampling = validate_existing_root(root / "sampling")
        directories["sampling"] = (_fingerprint(sampling.lstat()), _entry_names(sampling))
        if directories["sampling"][1] != {"sampling-state.json"}:
            raise ValueError("sampling snapshot file set differs")
        files = _SAMPLED_FILES | {"sampling/sampling-state.json"}
    elif summary.get("kind") == "reduction":
        expected = _DETERMINISTIC_FILES | (
            {"request.json"}
            if summary.get("candidate_materialization") == "exact-request"
            else set()
        )
        files = expected
    else:
        raise ValueError("unsupported result kind")
    if directories["."][1] != expected:
        raise ValueError("result snapshot file set differs")
    for name in sorted(files - {"summary.json"}):
        path = root / name
        metadata[name] = _fingerprint(lstat_regular_file(path, label="inspection input"))
        maximum = _MAX_SESSION_BYTES if name == "cli-session.json" else _MAX_FILE_BYTES
        texts[name] = _read_private(path, max_bytes=maximum)
    captured.verify_unchanged()
    return captured


def _load_deterministic(root: Path, captured: _CapturedSnapshot) -> ResultSnapshot:
    summary = ResultSummary.model_validate_json(captured.texts["summary.json"])
    retained = captured.texts["retained-context.jsonl"]
    if retained and not retained.endswith("\n"):
        raise ValueError("retained context requires a final newline")
    return validate_contents(
        root=root,
        summary=summary,
        request=captured.object("request.json") if "request.json" in captured.texts else None,
        retained_context_lines=tuple(retained.splitlines()),
        experiment_source=captured.texts["experiment.toml"],
        provenance=captured.object("provenance.json"),
        execution_plan=captured.object("execution-plan.json"),
        checkpoint=captured.object("checkpoint.json"),
    )


def _candidate(
    evidence: CaseEvidence,
    identity: ObservationIdentity,
    removed: tuple[str, ...],
    mutation: TextMutation | None = None,
) -> Candidate:
    closure = evidence.context.dependency_closure(removed)
    if set(removed) != closure:
        raise ValueError("removals must be dependency-closed")
    mutation = (
        TextMutation() if mutation is None else TextMutation.model_validate(mutation.model_dump())
    )
    for edit in mutation.edits:
        if not isinstance(edit, TextSectionRemoval) or edit.context_id in closure:
            raise ValueError("saved section edit requires a retained original field")
        evidence.validate_text_sections(edit)
    if evidence.has_request and not mutation.is_empty:
        evidence.materialize(closure, mutation=mutation)
    return Candidate(
        case_digest=evidence.digest,
        execution_plan_digest=identity.execution_plan_digest,
        source_artifact_digests=tuple(a.sha256 for a in evidence.source_artifacts),
        retained_context_ids=tuple(n.id for n in evidence.context.nodes if n.id not in closure),
        removed_context_ids=tuple(n.id for n in evidence.context.nodes if n.id in closure),
        materialization="exact-request" if evidence.has_request else "source-backed",
        mutation=mutation,
    )


def _load_sampled(
    captured: _CapturedSnapshot, evidence: CaseEvidence, summary: dict[str, Any]
) -> RetainedResult:
    result_raw = captured.texts["result.json"]
    captured.object("result.json")
    result = SampledReductionEvidence.model_validate_json(result_raw)
    state_raw = captured.texts["sampling/sampling-state.json"]
    captured.object("sampling/sampling-state.json")
    state = SampledRunState.model_validate_json(state_raw)
    experiment = SampledExperimentDefinition.from_toml(captured.texts["experiment.toml"])
    if evidence.decision is not None:
        validate_experiment_target(evidence.decision, experiment.target)
    session_raw = captured.texts["cli-session.json"]
    captured.object("cli-session.json")
    session = SampledRunMetadata.model_validate_json(session_raw)
    if _normalized_recorded_path(captured.root) == _normalized_recorded_path(session.run_directory):
        raise ValueError("live run directories are not published results")
    if not session.matches_state(state) or session.experiment != experiment:
        raise ValueError("sampled session differs from saved state")
    blocks = result.checkpoint.blocks
    if result.confirmation is not None:
        blocks = (*blocks, result.confirmation.evidence)
    call_limit = session.resource_limits.max_provider_calls
    if state.provider_calls_per_attempt > call_limit or any(
        block.plan.provider_calls_per_attempt > call_limit for block in blocks
    ):
        raise ValueError("sampled call bounds exceed execution limits")
    _validate_result_state(result, state)
    identity = result.checkpoint.original_identity
    if (
        identity.case_digest != evidence.digest
        or identity.experiment_digest != experiment.digest
        or identity.target_digest != experiment.target.digest
        or experiment.reduction != result.checkpoint.reduction
        or (
            evidence.manifest.harness is not None
            and evidence.manifest.harness != experiment.runner.type
        )
    ):
        raise ValueError("sampled experiment does not belong to the case")
    if _candidate(evidence, identity, ()).digest != result.checkpoint.original_candidate_digest:
        raise ValueError("immutable original candidate does not match the case")
    _validate_sampled_trials(result, evidence, state.run_id)
    selected = _candidate(
        evidence,
        result.checkpoint.best_candidate_identity,
        result.checkpoint.removed_context_ids,
        result.checkpoint.selected_mutation,
    )
    if selected.digest != result.selected_candidate_digest:
        raise ValueError("selected candidate does not match the case")
    retained = captured.texts["retained-context.jsonl"]
    retained_ids = frozenset(selected.retained_context_ids)
    expected = "".join(
        n.model_dump_json() + "\n" for n in evidence.context.nodes if n.id in retained_ids
    )
    if retained != expected:
        raise ValueError("retained context does not match the case")
    _validate_summary(summary, result, evidence, experiment)
    return RetainedResult(
        evidence=evidence,
        experiment=experiment,
        retained_ids=selected.retained_context_ids,
        execution_metadata=session.execution_metadata,
        sampled=result,
        sampled_state=state,
    )


def _validate_result_state(result: SampledReductionEvidence, state: SampledRunState) -> None:
    if (
        state.original_identity != result.checkpoint.original_identity
        or state.checkpoint != result.checkpoint
        or state.original_candidate_digest != result.checkpoint.original_candidate_digest
        or state.calibration_observation_ids != result.calibration_observation_ids
        or len(result.calibration_attempt_ids) != len(result.calibration_observation_ids)
        or result.selected_at < state.started_at
        or state.fuzz_progress is not None
    ):
        raise ValueError("sampled result differs from saved state")
    if state.selection is None:
        if result.confirmation is not None:
            raise ValueError("confirmation lacks durable selection")
    elif (
        result.selected_at != state.selection.selected_at
        or result.confirmation is None
        or result.confirmation.evidence.plan != state.selection.plan
    ):
        raise ValueError("sampled result differs from frozen selection")
    blocks = result.checkpoint.blocks
    if result.confirmation is not None:
        blocks = (*blocks, result.confirmation.evidence)
    by_id = {b.plan.block_id: b for b in blocks}
    if set(by_id) != {b.plan.block_id for b in state.blocks}:
        raise ValueError("sampling snapshot has different blocks")
    for progress in state.blocks:
        block = by_id[progress.plan.block_id]
        if progress.plan != block.plan or len(progress.observations) != len(block.attempts):
            raise ValueError("sampling snapshot has different evidence")
        for reference, attempt in zip(progress.observations, block.attempts, strict=True):
            if not reference.matches_attempt(attempt):
                raise ValueError("saved evidence differs from durable references")


def _validate_sampled_trials(
    result: SampledReductionEvidence, evidence: CaseEvidence, run_id: str
) -> None:
    from ithrl.reduce.contracts import validate_section_checkpoint

    try:
        validate_section_checkpoint(evidence, result.checkpoint, run_id=run_id)
    except ResumeMismatchError:
        raise ValueError("section checkpoint differs from immutable source or search") from None
    for trial in result.checkpoint.fine_trials:
        if trial.comparison is None:
            continue
        plan = trial.comparison.evidence.plan
        seed = int(content_digest({"run_id": run_id, "trial_key": trial.trial_key})[:16], 16)
        if plan.block_id != "search-" + trial.trial_key or plan.schedule_seed != seed:
            raise ValueError("section trial does not bind its frozen search block")
    for trial in result.checkpoint.trials:
        _candidate(evidence, result.checkpoint.original_identity, trial.base_removals)
        if not set(trial.requested_removals) <= evidence.context.by_id.keys():
            raise ValueError("trial requests unknown context")
        if isinstance(trial, SampledInvalidCandidateTrial):
            # Runtime reconstruction refusals cannot be re-probed during inspection.
            continue
        effective = evidence.context.dependency_closure(
            (*trial.base_removals, *trial.requested_removals)
        )
        if effective != set(trial.effective_removals):
            raise ValueError("trial removal closure differs from captured graph")
        plan = trial.comparison.evidence.plan
        seed = int(content_digest({"run_id": run_id, "trial_key": trial.trial_key})[:16], 16)
        if plan.block_id != "search-" + trial.trial_key or plan.schedule_seed != seed:
            raise ValueError("trial does not bind its frozen search block")
        if (
            _candidate(evidence, plan.candidate_identity, trial.effective_removals).digest
            != plan.candidate_digest
        ):
            raise ValueError("trial candidate does not match captured context")
    checkpoint = result.checkpoint
    if checkpoint.final_sweep_complete:
        removed = frozenset(checkpoint.removed_context_ids)
        neighbors = tuple(
            (node.id,)
            for node in evidence.context.nodes
            if node.mutable and not node.protected and node.id not in removed
        )
        if checkpoint.expected_final_neighbors != neighbors:
            raise ValueError("final-sweep witness does not cover the captured context")


def _validate_deterministic_trials(snapshot: ResultSnapshot, evidence: CaseEvidence) -> None:
    identity = ObservationIdentity(
        case_digest=evidence.digest,
        experiment_digest=snapshot.experiment.digest,
        runner_fingerprint=snapshot.execution_plan.runner_fingerprint,
        execution_plan_digest=snapshot.execution_plan.digest,
        target_digest=snapshot.experiment.target.digest,
        algorithm_digest=snapshot.checkpoint.algorithm_digest,
    )
    base: tuple[str, ...] = ()
    for trial in snapshot.checkpoint.trials:
        if trial.base_removals != base or not trial.requested_removals:
            raise ValueError("trial parent does not follow search history")
        _candidate(evidence, identity, trial.base_removals)
        if not set(trial.requested_removals) <= evidence.context.by_id.keys():
            raise ValueError("trial requests unknown context")
        try:
            effective = evidence.context.dependency_closure(
                (*trial.base_removals, *trial.requested_removals)
            )
        except ContextGraphError:
            if trial.classification != "invalid":
                raise ValueError("trial claims unsafe removal") from None
            continue
        if trial.classification == "invalid":
            raise ValueError("deterministic invalid trial is not structurally invalid")
        if (
            effective != set(trial.effective_removals)
            or _candidate(evidence, identity, trial.effective_removals).digest
            != trial.candidate_digest
        ):
            raise ValueError("trial candidate differs from the case")
        if trial.accepts_removal:
            base = trial.effective_removals
    if base != snapshot.checkpoint.removed_context_ids:
        raise ValueError("final retained context differs from trial history")


def _validate_summary(
    summary: dict[str, Any],
    result: SampledReductionEvidence,
    evidence: CaseEvidence,
    experiment: SampledExperimentDefinition,
) -> None:
    removed = result.checkpoint.removed_context_ids
    expected: dict[str, object] = {
        "command": "shrink",
        "plan_digest": result.checkpoint.original_identity.execution_plan_digest,
        "target": experiment.target.type,
        "original_context_count": len(evidence.context.nodes),
        "retained_context_count": len(evidence.context.nodes) - len(removed),
        "removed_context_count": len(removed),
        "search_result": result.search_result,
        "confirmation_result": result.confirmation_result,
        "margin": result.checkpoint.reduction.margin,
        "one_sided_confidence": result.checkpoint.reduction.confirmation.one_sided_confidence,
    }
    checkpoint = result.checkpoint
    sections = checkpoint.reduction.section_search
    if sections is not None:
        coarse_blocks = {
            trial.comparison.evidence.plan.block_id
            for trial in checkpoint.trials
            if not isinstance(trial, SampledInvalidCandidateTrial)
        }
        fine_blocks = {
            trial.comparison.evidence.plan.block_id
            for trial in checkpoint.fine_trials
            if trial.comparison is not None
        }
        if checkpoint.active_block is not None:
            target = fine_blocks if checkpoint.coarse_stopped else coarse_blocks
            target.add(checkpoint.active_block.plan.block_id)
        expected.update(
            section_search_enabled=True,
            max_coarse_comparisons=sections.max_coarse_comparisons,
            max_fine_comparisons=sections.max_fine_comparisons,
            coarse_comparisons_used=len(coarse_blocks),
            fine_comparisons_used=len(fine_blocks),
            coarse_search_stopped=checkpoint.coarse_stopped,
            coarse_candidate_digest=checkpoint.coarse_candidate_digest,
            coarse_stop_reason=checkpoint.coarse_stop_reason,
            coarse_final_sweep_complete=checkpoint.final_sweep_complete,
            fine_search_complete=checkpoint.fine_complete,
            additional_removed_utf8_bytes=checkpoint.additional_removed_utf8_bytes,
            minimum_removed_utf8_bytes=sections.minimum_removed_utf8_bytes,
            additional_reduction_result=checkpoint.additional_reduction_result,
        )
    if any(
        summary.get(key) != value
        or (type(value) in (int, bool) and type(summary.get(key)) is not type(value))
        or (type(value) is float and type(summary.get(key)) not in (int, float))
        for key, value in expected.items()
    ):
        raise ValueError("sampled summary differs from recorded evidence")
