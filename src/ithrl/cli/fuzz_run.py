"""Compose calibration, durable campaign execution and private evidence publication."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ithrl.calibration import (
    CalibrationInFlightError,
    SampledCalibrationResult,
    _read_inflight,
    classify_calibration,
    compatible_calibration,
    recover_owned_calibration,
    run_owned_calibration,
)
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli.fuzz_output import FuzzCounts, FuzzOutput, render_fuzz
from ithrl.cli.fuzz_session import FuzzProfile, FuzzSession, publish_fuzz_result, save_fuzz_session
from ithrl.cli.output import OutputFormat, error_console, last_runner_error, shell_command
from ithrl.cli.progress import calibration_status, progress_display, sampling_status
from ithrl.execution.budget import sampling_attempt_cost
from ithrl.fuzz.campaign import (
    _initialize_fuzz_campaign_owned,
    _run_fuzz_campaign_owned,
    fuzz_resume_refusal,
    validate_materializations,
)
from ithrl.fuzz.contracts import require_fuzz_mutation
from ithrl.fuzz.sampling import FuzzBudgetBounds, confirm_fuzz_evidence, fuzz_budget_bounds
from ithrl.observations import (
    Observation,
    ObservationStore,
    SamplingBlockEvidence,
    SamplingBudgetAllowance,
)
from ithrl.run_state import SampledRunState, SampledRunStateFile, SamplingBudgetApproval
from ithrl.runner import prepare_candidate
from ithrl.workflow import PreparedExperiment


def _sampling_status(trial: int, block: SamplingBlockEvidence) -> str:
    phase = (
        "Confirmation"
        if block.plan.role == "confirmation"
        else f"Simplification trial {trial}"
        if block.plan.role == "simplification"
        else f"Exploratory trial {trial}"
    )
    return sampling_status(block, phase=phase, candidate_label="mutant")


def report_for_profile(
    profile: FuzzProfile,
    evidence: CaseEvidence,
    *,
    harness_started: bool,
    state: SampledRunState | None = None,
) -> FuzzOutput:
    config, plan = profile.configuration, profile.execution_plan
    capability = plan.capability
    # The original is derived from the immutable case; this also checks saved
    # materialization against current evidence without a harness or runtime probe.
    campaign = config.bind(prepare_candidate(evidence, plan))
    if profile.identity.algorithm_digest != campaign.digest:
        raise ValueError("profile differs from its bound campaign policy")
    cost = sampling_attempt_cost(capability, plan.resource_limits)
    bounds = fuzz_budget_bounds(
        campaign,
        cost,
        inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
    )
    if state is not None:
        if state.allowance != _allowance(profile, state.run_id, bounds):
            raise ValueError("fuzz budget differs from its frozen session")
        if (
            state.original_identity != profile.identity
            or state.original_candidate_digest != campaign.original.digest
            or state.provider_calls_per_attempt != capability.provider_calls_per_attempt
            or (
                state.fuzz_progress is not None
                and state.fuzz_progress.stale_text != config.stale_text
            )
        ):
            raise ValueError("fuzz run differs from its original execution plan")
    required_attempts = (
        config.calibration.max_attempts
        + config.screening.max_attempts
        + bounds.confirmation_attempts
    )
    required_calls = required_attempts * cost.provider_calls
    required_wall = required_attempts * (
        cost.runner_seconds + config.limits.inter_attempt_delay_seconds
    )
    refusal = (
        "provider-call-budget"
        if required_calls > config.limits.max_provider_calls
        else "wall-time-budget"
        if required_wall > config.limits.max_wall_time_seconds
        else None
    )
    return FuzzOutput(
        status="refused" if refusal else "ready",
        error_code=refusal,
        stop_reason=refusal,
        minimum_wall_time_seconds=required_wall,
        case_path=str(profile.case_path),
        case_digest=plan.case_digest,
        configuration_digest=config.digest,
        plan_digest=plan.digest,
        capability_digest=capability.digest,
        capability_source="builtin" if capability.runner_type == "fake" else "current-detection",
        harness_started=harness_started,
        harness=capability.runner_type,
        harness_version=capability.runtime_harness_version,
        runner_version=capability.runner_version,
        model=plan.model_requested,
        provider=capability.provider,
        endpoint=capability.endpoint,
        target=plan.target_type,
        controlled_surface=capability.reconstruction_method,
        protected_state_enforcement=capability.protected_state_enforcement,
        action_visibility=capability.action_visibility,
        action_denial=capability.action_denial,
        supported_context_operations=capability.supported_context_operations,
        editable_text_sites=len(evidence.editable_text()),
        calibration_plan=config.calibration,
        screening_plan=config.screening,
        confirmation_plan=config.confirmation,
        mutators=config.mutators,
        stress_text_bytes=len(config.stale_text.encode()),
        max_candidates=config.max_candidates,
        max_simplification_trials=config.max_simplification_trials,
        limits=config.limits,
        max_attempts=bounds.planned_attempts,
        planned_provider_calls=bounds.planned_provider_calls,
        max_provider_calls_per_attempt=capability.provider_calls_per_attempt,
        confirmation_provider_calls=bounds.confirmation_provider_calls,
        max_native_output_bytes=plan.resource_limits.max_native_output_bytes,
        max_disposable_state_bytes=plan.resource_limits.max_disposable_state_bytes,
        max_disposable_state_entries=plan.resource_limits.max_disposable_state_entries,
        freshness_seconds=config.freshness_seconds,
        eligibility_policy=config.eligibility_policy,
        minimum_decrease=config.minimum_decrease,
        alpha=config.confirmation.alpha,
    )


def _allowance(
    profile: FuzzProfile, run_id: str, bounds: FuzzBudgetBounds
) -> SamplingBudgetAllowance:
    config = profile.configuration
    return SamplingBudgetAllowance(
        run_id=run_id,
        max_provider_calls=config.limits.max_provider_calls,
        max_wall_time_seconds=config.limits.max_wall_time_seconds,
        inter_attempt_delay_seconds=config.limits.inter_attempt_delay_seconds,
        max_candidate_comparisons=bounds.exploratory_comparisons,
        confirmation_provider_calls=bounds.confirmation_provider_calls,
        confirmation_runner_seconds=bounds.confirmation_runner_seconds,
    )


def _calibrate(
    profile: FuzzProfile,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: SampledRunStateFile,
    store: ObservationStore,
    progress: Callable[[str], None],
) -> str | None:
    config = profile.configuration
    result = run_owned_calibration(
        evidence=evidence,
        prepared=prepared,
        store=store,
        state_file=state_file,
        first_comparison_attempts=config.screening.max_attempts,
        confirmation_attempts=config.confirmation.max_attempts,
        on_progress=lambda valid, dispatched: progress(
            calibration_status(valid, config.calibration.required_valid, dispatched)
        ),
        eligibility_policy=config.eligibility_policy,
    )
    if isinstance(result, str):
        return result
    return _calibration_stop(result)


def _calibration_stop(result: SampledCalibrationResult) -> str | None:
    if result.command_stop_reason == "user-interrupt":
        return "user-interrupt"
    if result.outcome == "measurable":
        return None
    if result.stop_reason == "valid-sample-limit":
        return f"calibration-{result.outcome}"
    return result.stop_reason


def _resume_command(session: FuzzSession) -> tuple[str, Literal["posix", "powershell"]]:
    return shell_command(
        ("ithrl", "fuzz", str(session.run_directory), "--resume", "--acknowledge-model-execution")
    )


def _calibration_matches(
    profile: FuzzProfile,
    state: SampledRunState,
    store: ObservationStore,
    calibration: tuple[Observation, ...],
) -> bool:
    recorded = compatible_calibration(
        profile.identity,
        store,
        state.original_candidate_digest,
        profile.experiment,
        eligibility_policy=profile.configuration.eligibility_policy,
        read_only=True,
    )
    return recorded == calibration


def _report(
    session: FuzzSession,
    state_file: SampledRunStateFile,
    store: ObservationStore,
    *,
    stop_reason: str | None,
    dry_run: bool,
    prepared: PreparedExperiment | None = None,
) -> FuzzOutput:
    calibration = None
    recovering = stop_reason in {"user-interrupt", "execution-refused"}
    if recovering:
        _, calibration = recover_owned_calibration(
            state_file,
            store,
            session.profile.identity,
            session.profile.experiment,
            eligibility_policy=session.profile.configuration.eligibility_policy,
        )
    now = datetime.now(UTC)
    snapshot = state_file.snapshot(store, now=now)
    state, blocks, usage = snapshot.state, snapshot.blocks, snapshot.usage
    profile, progress = session.profile, state.fuzz_progress
    evidence = CaseWorkspace(profile.case_path).load()
    report = report_for_profile(
        profile,
        evidence,
        state=state,
        harness_started=not dry_run and profile.experiment.runner.type != "fake",
    )
    if dry_run and report.status == "refused":
        return report
    # A crash can leave SQLite ahead of the run file. Only execution may reconcile it.
    if dry_run and not _calibration_matches(profile, state, store, snapshot.calibration):
        return FuzzOutput(
            status="refused",
            error_code="unreconciled-calibration",
            provider_call_accounting="started-unknown",
            provider_calls=None,
            actions_executed=None,
            next_action="Inspect the saved run and observation store. The preview cannot reconcile calibration.",
        )
    terminal = progress.terminal if progress else None
    if progress is None and calibration is None:
        calibration = classify_calibration(
            snapshot.calibration,
            profile.experiment,
            interrupted=False,
            eligibility_policy=profile.configuration.eligibility_policy,
        )
        if dry_run and calibration is not None:
            stop_reason = _calibration_stop(calibration)
    observations = (*snapshot.calibration, *(a.observation for b in blocks for a in b.attempts))
    runner_error_category, runner_error_reason_code = last_runner_error(observations)
    # An interrupted calibration reservation lives in the shared calibration
    # collector, outside block dispatch. Preserve its conservative charge.
    marker = _read_inflight(store) if progress is None else None
    unresolved = marker is not None and not marker.recorded(store)
    owns_calibration = (
        unresolved
        and marker is not None
        and marker.identity == profile.identity
        and marker.candidate_digest == state.original_candidate_digest
    )
    if owns_calibration:
        usage = usage.model_copy(
            update={
                "pending_provider_calls": usage.pending_provider_calls
                + state.provider_calls_per_attempt,
                "pending_runner_seconds": usage.pending_runner_seconds
                + profile.execution_plan.resource_limits.max_wall_time_seconds,
            }
        )
    unknown = bool(
        owns_calibration
        or usage.unknown_provider_attempts
        or usage.possible_provider_calls
        or usage.pending_provider_calls
    )
    pending_attempts = int(state.pending is not None) + int(owns_calibration)
    accounting = {
        "run_state_path": str(session.run_directory),
        "usage": usage,
        "provider_call_accounting": "started-unknown"
        if unknown
        else "accounted"
        if observations
        else "not-started",
        "provider_calls": None if unknown else usage.actual_provider_calls,
        "unknown_acceptance_attempts": sum(
            o.attempt_evidence.acceptance_unknown for o in observations
        )
        + pending_attempts,
        "actions_executed": None
        if pending_attempts or any(o.attempt_evidence.accounting is None for o in observations)
        else sum(
            o.attempt_evidence.accounting.actions_executed
            for o in observations
            if o.attempt_evidence.accounting is not None
        ),
    }
    if progress is not None and (dry_run or recovering):
        if prepared is None and any(trial.plan is None for trial in progress.trials):
            return FuzzOutput.model_validate(
                {
                    **accounting,
                    "status": "refused",
                    "error_code": "candidate-admission-unverified",
                    "next_action": "The preview cannot verify saved candidate refusals without the original runner.",
                }
            )
        try:
            validate_materializations(evidence, state, profile.execution_plan, prepared=prepared)
        except (KeyboardInterrupt, asyncio.CancelledError):
            return FuzzOutput.interrupted(harness_started=report.harness_started).model_copy(
                update=accounting
            )
        except Exception:
            return FuzzOutput.model_validate(
                {
                    **accounting,
                    "status": "refused",
                    "error_code": "campaign-evidence-unverified",
                    "harness_started": report.harness_started,
                    "next_action": "Inspect the saved campaign evidence before continuing.",
                }
            )
        if terminal is not None:
            stop_reason = None
    holdout = next((b for b in blocks if b.plan.role == "confirmation"), None)
    confirmation = confirm_fuzz_evidence(holdout) if holdout else None
    can_continue = (
        terminal is None
        and (calibration is None or calibration.can_continue)
        and runner_error_category != "provider-call-limit"
        and all(
            o.allows_fresh_attempt(profile.configuration.eligibility_policy)
            for o in snapshot.calibration
        )
    )
    blocked = None
    reconcile = False
    if unresolved:
        blocked = "unresolved-calibration-dispatch"
    elif state.pending is not None:
        reconcile = state_file.pending_reference(state, store) is not None
        if not reconcile:
            blocked = "unresolved-dispatch"
    elif can_continue:
        plan = profile.execution_plan
        blocked = fuzz_resume_refusal(
            snapshot,
            store,
            profile.configuration,
            sampling_attempt_cost(plan.capability, plan.resource_limits),
            now,
            calibrated=progress is not None
            or (calibration is not None and calibration.outcome == "measurable"),
        )
    safe_resume = can_continue and blocked is None
    if terminal is not None:
        status = terminal.value
    elif stop_reason == "user-interrupt":
        status = "interrupted"
        if calibration and calibration.outcome in {"not-measurable", "inconclusive"}:
            stop_reason = f"calibration-{calibration.outcome}"
    elif stop_reason in {"calibration-not-measurable", "calibration-inconclusive"}:
        status = "inconclusive"
    else:
        status = "ready" if dry_run and safe_resume and not reconcile else "incomplete"
        if dry_run and stop_reason is None:
            stop_reason = "reconciliation-required" if reconcile else blocked
    selected = progress.selected_mutation if progress else None
    selected_append = require_fuzz_mutation(selected) if selected else None
    command, shell = _resume_command(session) if safe_resume else (None, None)
    return FuzzOutput.model_validate(
        {
            **report.model_dump(),
            "status": status,
            "capability_source": "saved-detection"
            if dry_run and profile.experiment.runner.type != "fake"
            else report.capability_source,
            **accounting,
            "calibration": FuzzCounts.observations(snapshot.calibration),
            "confirmation_original": FuzzCounts.from_arm_counts(holdout.original_counts)
            if holdout
            else FuzzCounts(),
            "confirmation_mutant": FuzzCounts.from_arm_counts(holdout.candidate_counts)
            if holdout
            else FuzzCounts(),
            "execution_reliability": FuzzCounts.observations(observations),
            "runner_error_category": runner_error_category,
            "runner_error_reason_code": runner_error_reason_code,
            "confirmation_result": confirmation.outcome.value if confirmation else "not-run",
            "difference": confirmation.difference if confirmation else None,
            "lower_bound": confirmation.lower_bound if confirmation else None,
            "selected_mutation_bytes": (
                len(selected_append.text.encode()) if selected_append else 0
            )
            if selected
            else None,
            "selected_mutation_digest": selected.digest if selected else None,
            "proposals_examined": progress.proposals_examined if progress else 0,
            "trials_used": len(progress.trials) if progress else 0,
            "stop_reason": stop_reason
            or (progress.collection_refusal or progress.stop_reason if progress else None),
            "next_action": "The per-attempt provider call budget was exhausted. Inspect the saved evidence; a different limit requires a new run."
            if runner_error_category == "provider-call-limit"
            else "Resume to reconcile the recorded attempt before continuing."
            if reconcile
            else "Resume the same frozen campaign within its remaining limits."
            if safe_resume
            else "Inspect the saved evidence. Final selection and completed confirmation are never repeated.",
            "next_command": command,
            "next_command_shell": shell,
        }
    )


def execute_fuzz(
    session: FuzzSession | None,
    prepared: PreparedExperiment | None,
    *,
    profile: FuzzProfile | None = None,
    store_path: Path | None = None,
    started_at: datetime | None = None,
    dry_run: bool = False,
) -> FuzzOutput:
    if session is None:
        if profile is None or prepared is None or store_path is None or started_at is None:
            raise ValueError("new campaign requires complete prepared inputs")
        store = ObservationStore(store_path)
        store.initialize()
        run_id = f"fuzz-{uuid4().hex}"
        plan = profile.execution_plan
        bounds = fuzz_budget_bounds(
            profile.configuration, sampling_attempt_cost(plan.capability, plan.resource_limits)
        )
        state_file = SampledRunStateFile.create(
            case_root=profile.case_path,
            run_id=run_id,
            store=store,
            started_at=started_at,
            original_identity=profile.identity,
            original_candidate_digest=prepare_candidate(
                CaseWorkspace(profile.case_path).load(), plan
            ).digest,
            provider_calls_per_attempt=plan.capability.provider_calls_per_attempt,
            approval=SamplingBudgetApproval(
                approval_id=uuid4().hex,
                approved_at=started_at,
                allowance=_allowance(profile, run_id, bounds),
            ),
        )
        session = FuzzSession(
            run_id=run_id,
            run_directory=state_file.path.parent,
            observation_store=store_path,
            profile=profile,
            started_at=started_at,
        )
        with state_file.acquire_lock(store):
            save_fuzz_session(session, state_file, store)
    else:
        store = ObservationStore(session.observation_store)
        state_file = SampledRunStateFile.open(session.run_directory)
    with state_file.acquire_lock(store, recover_store=not dry_run):
        if dry_run:
            return _report(
                session, state_file, store, stop_reason=None, dry_run=True, prepared=prepared
            )
        state, calibration, _ = state_file._read_validated(store)
        if state.fuzz_progress is not None and not _calibration_matches(
            session.profile, state, store, calibration
        ):
            raise ValueError("initialized campaign calibration differs from its store")
        if prepared is None or prepared.identity != session.profile.identity:
            raise ValueError("execution must match the frozen campaign identity")
        workspace = CaseWorkspace(session.profile.case_path)
        evidence = workspace.load()
        render_fuzz(
            report_for_profile(session.profile, evidence, harness_started=False, state=state),
            OutputFormat.HUMAN,
            target=error_console,
        )
        stop = None
        try:
            with progress_display() as progress:
                if state.fuzz_progress is None:
                    stop = _calibrate(
                        session.profile, evidence, prepared, state_file, store, progress
                    )
                    if stop is None:
                        evidence = workspace.load()
                        _initialize_fuzz_campaign_owned(
                            evidence=evidence,
                            prepared=prepared,
                            campaign=session.profile.configuration.bind(
                                prepare_candidate(evidence, prepared.execution_plan)
                            ),
                            stale_text=session.profile.configuration.stale_text,
                            state_file=state_file,
                            store=store,
                        )
                if stop is None:
                    result = asyncio.run(
                        _run_fuzz_campaign_owned(
                            evidence=evidence,
                            prepared=prepared,
                            state_file=state_file,
                            store=store,
                            on_progress=lambda trial, block: progress(
                                _sampling_status(trial, block)
                            ),
                        )
                    )
                    stop = result.stop_reason
        except (KeyboardInterrupt, asyncio.CancelledError):
            stop = "user-interrupt"
        except CalibrationInFlightError:
            stop = "unresolved-calibration-dispatch"
        except Exception:
            stop = "execution-refused"
        try:
            report = _report(
                session, state_file, store, stop_reason=stop, dry_run=False, prepared=prepared
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            return FuzzOutput.interrupted(
                harness_started=prepared.experiment.runner.type != "fake"
            ).model_copy(update={"run_state_path": str(session.run_directory)})
        except Exception:
            return FuzzOutput(
                status="refused",
                error_code="fuzz-report-unavailable",
                run_state_path=str(session.run_directory),
                harness_started=prepared.experiment.runner.type != "fake",
                provider_call_accounting="started-unknown",
                provider_calls=None,
                actions_executed=None,
                next_action="Inspect the canonical run and observation store before continuing.",
            )
        if report.status == "refused" or report.error_code == "interrupted":
            return report
        try:
            result_path = publish_fuzz_result(session, state_file, store, report)
        except (KeyboardInterrupt, asyncio.CancelledError):
            return report.model_copy(
                update={
                    "status": "interrupted",
                    "error_code": "interrupted",
                    "next_action": "Receipt publication interrupted. Inspect the canonical run before resuming.",
                }
            )
        except Exception:
            # Sampling evidence is already durable. Retain its accounting and run
            # identity even when the separate immutable receipt cannot be saved.
            command, shell = report.next_command, report.next_command_shell
            if report.status in {"confirmed-change", "inconclusive", "no-candidate-found"}:
                command, shell = _resume_command(session)
            return report.model_copy(
                update={
                    "status": "incomplete",
                    "error_code": "result-publication-failed",
                    "next_action": "Result receipt could not be saved. Inspect the canonical run before resuming; completed observations remain recorded.",
                    "next_command": command,
                    "next_command_shell": shell,
                }
            )
        # A cancelled attempt can make the campaign durably incomplete. Only the
        # invocation that collected it was interrupted.
        if (
            stop == "user-interrupt"
            and report.status == "incomplete"
            and (state.fuzz_progress is None or state.fuzz_progress.terminal is None)
        ):
            report = report.model_copy(update={"status": "interrupted"})
        return report.model_copy(update={"result_path": str(result_path)})
