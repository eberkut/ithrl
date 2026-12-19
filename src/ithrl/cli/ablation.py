"""Offline ablation plans and explicit single-removal minimality confirmation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Never, cast

import typer
from pydantic import ValidationError

from ithrl.ablation.contracts import (
    AblationConfiguration,
    AblationError,
    AblationProfile,
    SelectionStatus,
)
from ithrl.ablation.preparation import (
    bind_ablation_profile,
    load_ablation_profile,
    recorded_ablation_cost,
    validate_ablation_profile,
)
from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import reject_symlink_components
from ithrl.cli.comparison_output import safe_display_identifier
from ithrl.cli.comparison_preparation import (
    _publish_bundle,
    _verified_workspace,
    validate_alpha,
    validate_probability_change,
)
from ithrl.cli.comparison_session import ComparisonProfile
from ithrl.cli.family_runtime import (
    family_store_path,
    prepare_family_runtime,
    validated_family_store,
)
from ithrl.cli.output import (
    ExitCode,
    JsonAwareGroup,
    OutputFormat,
    command_boundary,
    fail,
)
from ithrl.cli.output import (
    render_family_report as _render,
)
from ithrl.cli.paths import reserved_native_paths
from ithrl.comparison.preparation import _compatible_retained
from ithrl.comparison.results import validate_comparison_source
from ithrl.execution.contracts import MAX_WALL_TIME_SECONDS
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    MAX_SAMPLING_FRESHNESS_SECONDS,
    NativeRunnerConfig,
)
from ithrl.families.storage import read_private_input as read_family_input
from ithrl.mutation import ContextSelection
from ithrl.observations import ObservationStoreRecoveryRequiredError
from ithrl.preparation import PreparationError
from ithrl.results.inspection import inspect_retained_result
from ithrl.results.validation import loads_json

if TYPE_CHECKING:
    from ithrl.ablation.results import AblationEvidence
    from ithrl.ablation.storage import AblationStateFile
    from ithrl.case import CaseEvidence
    from ithrl.observations import ObservationStore
    from ithrl.workflow import PreparedExperiment

app = typer.Typer(
    short_help="Test every eligible single removal.",
    cls=JsonAwareGroup,
    help=(
        "Calibrate the candidate and all neighbors, review the results, then test minimality.\n\n"
        "Use the provider-free workflow. Native execution remains unqualified on Codex and Copilot."
    ),
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

_RUN_ID = re.compile(r"ablation-[0-9a-f]{32}\Z")


def read_private_input(path: Path) -> str:
    return read_family_input(path, error=AblationError, prefix="ablation")


def checked_json(source: str) -> str:
    loads_json(source, label="ablation input")
    return source


def _draft_report(profile: AblationProfile) -> dict[str, Any]:
    from ithrl.ablation.results import ablation_root_report

    configuration = profile.configuration
    budget = recorded_ablation_cost(profile)
    return {
        "schema_version": 1,
        "kind": "ablation-preparation",
        "status": "structurally-prepared; native-admission-unchecked",
        "profile_digest": profile.digest,
        "case_digest": profile.original.case_digest,
        "candidate_digest": profile.selected_candidate.digest,
        "candidate_retained_count": len(profile.selected_candidate.retained_context_ids),
        "candidate_removed_count": len(profile.selected_candidate.removed_context_ids),
        "baseline": "full-original",
        "candidate_preservation": "unconfirmed-current-family",
        "selection_status": profile.selection_status,
        "selected_from_result": profile.selected_from_result,
        "selection_profile_compatible": profile.selection_profile_compatible,
        "declared_roots": len(profile.roots),
        "roots": ablation_root_report(profile),
        "distinct_neighbors": len(profile.neighbors),
        "runner": safe_display_identifier(profile.execution_plan.capability.runner_type),
        "provider": safe_display_identifier(profile.execution_plan.capability.provider),
        "model": safe_display_identifier(profile.execution_plan.model_requested),
        "reasoning_effort": safe_display_identifier(profile.execution_plan.reasoning_effort),
        "capability_source": "recorded",
        "isolation": {
            "protected_state_enforcement": profile.execution_plan.capability.protected_state_enforcement,
            "process_containment": profile.execution_plan.capability.process_containment,
            "tool_network_access": profile.execution_plan.capability.tool_network_access,
        },
        "actions": {
            "visibility": profile.execution_plan.capability.action_visibility,
            "denial": profile.execution_plan.capability.action_denial,
            "execution": profile.execution_plan.capability.action_execution,
        },
        "claim": "complete-neighborhood-conjunction",
        "margin": configuration.margin,
        "alpha": configuration.alpha,
        "endpoint_tail_error": configuration.alpha / 2,
        "maximum_attempts": budget.maximum_attempts,
        "maximum_provider_calls": budget.maximum_provider_calls,
        "maximum_runner_seconds": budget.maximum_runner_seconds,
        "maximum_pacing_seconds": budget.maximum_pacing_seconds,
        "approved_provider_call_ceiling": configuration.limits.max_provider_calls,
        "approved_wall_time_seconds": configuration.limits.max_wall_time_seconds,
        "calibration_samples_per_arm": 3,
        "confirmation_samples": {
            "original": configuration.original_samples,
            "candidate": configuration.candidate_samples,
            "neighbor": configuration.neighbor_samples,
        },
        "provider_calls": 0,
        "actions_executed": 0,
        "prior_confirmation_sample_credit": 0,
        "next_action": "Calibrate every frozen pair, inspect the whole family, then explicitly confirm.",
    }


def _refuse(
    command: Literal["prepare", "ablate", "inspect"],
    output_format: OutputFormat,
    error: BaseException,
) -> None:
    code = error.code if isinstance(error, AblationError) else "ablation-input-invalid"
    message = "Ablation workflow refused; verify private inputs and explicit settings."
    if code == "ablation-selection-required":
        message = "Supply exactly one --selection JSON or --result saved reduction."
    elif code == "ablation-inspection-case-required":
        message = "Supply --case CASE to validate a copied snapshot's complete removal domain."
    elif code == "ablation-unbound-store-recovery-unsupported":
        message = (
            "This workflow cannot recover a store without a bound run. Preserve the database "
            "and journal; use a new private store for calibration. See the Ablation guide."
        )
    if isinstance(error, ValidationError):
        flags: dict[tuple[int | str, ...], str] = {
            ("margin",): "--margin",
            ("alpha",): "--alpha",
            ("original_samples",): "--original-samples",
            ("candidate_samples",): "--candidate-samples",
            ("neighbor_samples",): "--neighbor-samples",
            ("seed",): "--seed",
            ("freshness_seconds",): "--freshness",
            ("limits", "max_provider_calls"): "--max-provider-calls",
            ("limits", "max_wall_time_seconds"): "--max-wall-time",
        }
        missing = [
            flags[item["loc"]]
            for item in error.errors()
            if item["type"] == "missing" and item["loc"] in flags
        ]
        if missing:
            code = "ablation-settings-required"
            message = "Supply explicit settings: " + ", ".join(missing) + "."
    if command == "ablate":
        _render(
            {
                "schema_version": 1,
                "kind": "ablation-error",
                "status": "refused",
                "error_code": code,
                "message": message,
                "exit_code": int(ExitCode.USAGE),
            },
            output_format,
        )
        raise typer.Exit(ExitCode.USAGE)
    fail(message, ExitCode.USAGE, output_format, command, code)


@command_boundary("prepare")
def prepare_ablation(
    case: Annotated[Path, typer.Argument(help="Immutable source case directory.")],
    profile: Annotated[
        Path,
        typer.Option("--profile", help="Saved comparison profile for this case."),
    ],
    output: Annotated[
        Path, typer.Option("--output", help="New private directory for the fixed plan.")
    ],
    selection: Annotated[
        Path | None,
        typer.Option(
            "--selection", help="Private saved context selection; preservation is unconfirmed."
        ),
    ] = None,
    result: Annotated[
        Path | None,
        typer.Option(
            "--result", help="Saved deterministic or sampled reduction supplying a selection."
        ),
    ] = None,
    settings: Annotated[
        Path | None,
        typer.Option(
            "--settings", help="Optional reusable ablation TOML; explicit options override it."
        ),
    ] = None,
    margin: Annotated[
        float | None,
        typer.Option(
            "--margin",
            callback=validate_probability_change,
            help="Allowed loss in match probability relative to the original (0 ≤ margin < 1).",
        ),
    ] = None,
    alpha: Annotated[
        float | None,
        typer.Option(
            "--alpha",
            callback=validate_alpha,
            help="Error rate for the minimality claim. Must be strictly between 0 and 1.",
        ),
    ] = None,
    original_samples: Annotated[
        int | None,
        typer.Option(
            "--original-samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Fresh original observations in every final pair.",
        ),
    ] = None,
    candidate_samples: Annotated[
        int | None,
        typer.Option(
            "--candidate-samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Final observations of the frozen candidate.",
        ),
    ] = None,
    neighbor_samples: Annotated[
        int | None,
        typer.Option(
            "--neighbor-samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Final observations of each distinct neighbor.",
        ),
    ] = None,
    seed: Annotated[
        int | None,
        typer.Option(
            "--seed", min=0, max=2**64 - 1, help="Unsigned 64-bit seed for sampling schedules."
        ),
    ] = None,
    freshness: Annotated[
        int | None,
        typer.Option(
            "--freshness",
            min=1,
            max=MAX_SAMPLING_FRESHNESS_SECONDS,
            help="Shared confirmation window in seconds.",
        ),
    ] = None,
    max_provider_calls: Annotated[
        int | None,
        typer.Option(
            "--max-provider-calls", min=0, help="Total provider call limit, including confirmation."
        ),
    ] = None,
    max_wall_time: Annotated[
        int | None,
        typer.Option(
            "--max-wall-time",
            min=1,
            help="Wall-time limit in seconds, including review.",
        ),
    ] = None,
    inter_attempt_delay: Annotated[
        int | None,
        typer.Option(
            "--inter-attempt-delay",
            min=0,
            max=MAX_WALL_TIME_SECONDS,
            help="Seconds between attempts across the run. Default is zero.",
        ),
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Plan every eligible single removal without starting a harness.

    Supply a comparison profile and either a reduction directory (--result)
    or a saved selection (--selection). Set statistics and budgets for the whole run.
    Previous results cannot authorize execution or supply confirmation samples.
    """
    try:
        if (selection is None) == (result is None):
            raise AblationError("ablation-selection-required")
        workspace = CaseWorkspace.open(case.absolute())
        evidence = workspace.load()
        inputs: dict[Path, str] = {}

        def capture(path: Path) -> str:
            source = read_private_input(path)
            inputs[path] = hashlib.sha256(source.encode()).hexdigest()
            return source

        source = ComparisonProfile.model_validate_json(checked_json(capture(profile)))
        if source.case_path != workspace.root.absolute():
            raise AblationError("ablation-profile-case-mismatch")
        validate_comparison_source(
            source.binding, source.execution_plan.inspection_metadata, evidence
        )
        original_workspace = source.original_workspace
        if original_workspace is not None:
            original_workspace = _verified_workspace(original_workspace, original_workspace)
        retained = inspect_retained_result(evidence, result) if result is not None else None
        if retained is not None:
            chosen = retained.selection
            selection_status = cast(SelectionStatus, retained.confirmation_result)
            compatible = _compatible_retained(
                evidence, retained, source.experiment, source.execution_plan
            )
        else:
            chosen = ContextSelection.model_validate_json(
                checked_json(capture(cast(Path, selection)))
            )
            selection_status = "unconfirmed"
            compatible = None
        values = tomllib.loads(capture(settings)) if settings is not None else {}
        limits = dict(values.pop("limits", {}))
        if (
            limits.get(
                "attempt_timeout_seconds",
                source.execution_plan.resource_limits.max_wall_time_seconds,
            )
            != source.execution_plan.resource_limits.max_wall_time_seconds
        ):
            raise AblationError("ablation-recorded-timeout-mismatch")
        limits["attempt_timeout_seconds"] = (
            source.execution_plan.resource_limits.max_wall_time_seconds
        )
        for name, value in {
            "max_provider_calls": max_provider_calls,
            "max_wall_time_seconds": max_wall_time,
            "inter_attempt_delay_seconds": inter_attempt_delay,
        }.items():
            if value is not None:
                limits[name] = value
        values["limits"] = limits
        for name, value in {
            "margin": margin,
            "alpha": alpha,
            "original_samples": original_samples,
            "candidate_samples": candidate_samples,
            "neighbor_samples": neighbor_samples,
            "seed": seed,
            "freshness_seconds": freshness,
        }.items():
            if value is not None:
                values[name] = value
        configuration = AblationConfiguration.model_validate_json(json.dumps(values))
        prepared_profile = bind_ablation_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=original_workspace,
            experiment=source.experiment,
            execution_plan=source.execution_plan,
            configuration=configuration,
            selection=chosen,
            selection_status=selection_status,
            selection_profile_compatible=compatible,
        )
        for path, digest in inputs.items():
            if hashlib.sha256(read_private_input(path).encode()).hexdigest() != digest:
                raise AblationError("ablation-input-changed")
        if retained is not None and result is not None:
            current = inspect_retained_result(evidence, result)
            if current.snapshot_file_digests != retained.snapshot_file_digests:
                raise AblationError("ablation-input-changed")
        if workspace.load().digest != evidence.digest:
            raise AblationError("ablation-source-changed")
        protected = (
            (workspace.root, *inputs, *reserved_native_paths())
            + (() if result is None else (result.absolute(),))
            + (() if original_workspace is None else (original_workspace,))
        )
        _publish_bundle(
            output.absolute(),
            {"profile.json": prepared_profile.model_dump_json(indent=2) + "\n"},
            protected=protected,
            workspace=original_workspace or workspace.root,
        )
        _render(_draft_report(prepared_profile), output_format)
    except PreparationError as error:
        if error.code != "preparation-published-durability-unconfirmed":
            _refuse("prepare", output_format, error)
        fail(
            "The complete ablation plan was published, but its directory durability is unconfirmed. Inspect the existing --output privately and preserve it; do not retry at the same path.",
            ExitCode.USAGE,
            output_format,
            "prepare",
            error.code,
        )
    except ImportError:
        fail(
            "Ablation preparation requires ithrl[ablation].",
            ExitCode.USAGE,
            output_format,
            "prepare",
            "ablation-extra-required",
        )
    except (OSError, TypeError, ValueError) as error:
        _refuse("prepare", output_format, error)


def _prepare_runtime(
    profile: AblationProfile, *, acknowledged: bool
) -> tuple[CaseEvidence, PreparedExperiment]:
    return prepare_family_runtime(
        profile,
        acknowledged=acknowledged,
        validate_profile=validate_ablation_profile,
        error=AblationError,
        prefix="ablation",
    )


def _store_path(
    profile: AblationProfile, requested: Path | None, *, protected: tuple[Path, ...] = ()
) -> Path:
    return family_store_path(
        profile, requested, protected=protected, error=AblationError, prefix="ablation"
    )


def _validated_store(path: Path, *, require_existing: bool) -> ObservationStore:
    return validated_family_store(
        path, require_existing=require_existing, error=AblationError, prefix="ablation"
    )


def _result_exit_code(report: dict[str, Any]) -> ExitCode:
    refusal = report.get("refusal")
    if refusal == "user-interrupt":
        return ExitCode.CANCELLED
    if refusal in {
        "freshness-expired",
        "wall-time-budget",
        "provider-call-budget",
        "attempt-limit",
    }:
        return ExitCode.BUDGET
    if refusal is not None:
        return ExitCode.PROVIDER
    if report.get("phase") == "complete" and report.get("confirmed") is not True:
        return ExitCode.INCONCLUSIVE
    return ExitCode.SUCCESS


def _finish(
    report: dict[str, Any],
    output_format: OutputFormat,
    *,
    exit_code: ExitCode | None = None,
    error_code: str | None = None,
) -> None:
    code = _result_exit_code(report) if exit_code is None else exit_code
    if error_code is None and code is not ExitCode.SUCCESS:
        error_code = report.get("refusal")
    if error_code is not None:
        report.update({"error_code": error_code, "exit_code": int(code)})
    _render(report, output_format)
    if code is not ExitCode.SUCCESS:
        raise typer.Exit(code)


def _recovery_refusal(
    state_file: AblationStateFile,
    output_format: OutputFormat,
    *,
    error_code: str = "ablation-recovery-required",
    exit_code: ExitCode = ExitCode.USAGE,
) -> Never:
    run_id = state_file.path.parent.name
    _render(
        {
            "schema_version": 1,
            "kind": "ablation-error",
            "status": "stopped",
            "error_code": error_code,
            "provider_call_accounting": "unknown",
            "message": "Cannot resolve durable evidence; inspect the private run before further execution.",
            "exit_code": int(exit_code),
            **({"run_id": run_id} if _RUN_ID.fullmatch(run_id) is not None else {}),
        },
        output_format,
    )
    raise typer.Exit(exit_code)


def _finish_result(
    result: AblationEvidence,
    state_file: AblationStateFile,
    output_format: OutputFormat,
    *,
    validate_source: bool = False,
    exit_code: ExitCode = ExitCode.SUCCESS,
    error_code: str | None = None,
) -> None:
    """Interpret saved evidence without losing its charges when interpretation fails."""
    from ithrl.ablation.results import ablation_report

    try:
        if validate_source:
            result.validate_for_case(CaseWorkspace.open(result.state.profile.case_path).load())
        report = ablation_report(result)
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        if error_code is None:
            exit_code = (
                ExitCode.CANCELLED
                if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError))
                else ExitCode.INTERNAL
            )
            error_code = "ablation-report-unavailable"
        try:
            from ithrl.families.results import family_usage

            report = {
                "schema_version": 1,
                "kind": "ablation-error",
                "run_id": result.state.run_id,
                "phase": result.state.phase,
                "provider_call_accounting": "durable",
                "usage": family_usage(result.runs, result.blocks, now=result.recorded_at),
                "pending_dispatches": sum(run.pending is not None for run in result.runs),
                "message": "Execution evidence was saved; result interpretation is unavailable. Inspect the private run before further execution.",
            }
        except Exception:
            _recovery_refusal(state_file, output_format, exit_code=exit_code)
    _finish(
        report,
        output_format,
        exit_code=exit_code if error_code is not None else None,
        error_code=error_code,
    )


def _execute(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: AblationStateFile,
    store: ObservationStore,
    action: Literal["calibrate", "confirm", "resume"],
    output_format: OutputFormat,
) -> None:
    """Recover durable accounting if execution stops after reservation or dispatch."""
    from ithrl.ablation.engine import run_ablation, snapshot_ablation

    exit_code = ExitCode.SUCCESS
    error_code = None
    try:
        result = asyncio.run(
            run_ablation(
                evidence=evidence,
                prepared=prepared,
                state_file=state_file,
                store=store,
                action=action,
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        interrupted = isinstance(error, (KeyboardInterrupt, asyncio.CancelledError))
        exit_code = (
            ExitCode.CANCELLED
            if interrupted
            else ExitCode.USAGE
            if isinstance(error, AblationError)
            else ExitCode.INTERNAL
        )
        error_code = (
            "ablation-interrupted"
            if interrupted
            else error.code
            if isinstance(error, AblationError)
            else "ablation-execution-stopped"
        )
        try:
            result = snapshot_ablation(state_file, store)
        except Exception:
            _recovery_refusal(state_file, output_format, exit_code=exit_code)
    _finish_result(result, state_file, output_format, exit_code=exit_code, error_code=error_code)


@app.command(short_help="Check the candidate and every neighbor.")
@command_boundary("ablate")
def calibrate(
    plan: Annotated[Path, typer.Argument(help="Private plan directory from prepare ablate.")],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Validate recorded facts and show the budget without detection or creating a run.",
        ),
    ] = False,
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Approve this command's bounded native model execution.",
        ),
    ] = False,
    observation_store: Annotated[
        Path | None,
        typer.Option("--observation-store", help="Private SQLite store outside protected inputs."),
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Calibrate the candidate and each neighbor against the original, then stop for review.

    Each arm requires three eligible observations. Every original and the selected
    candidate require at least two matches; neighbors may have zero. Calibration
    observations do not count toward confirmation.
    """
    try:
        profile = load_ablation_profile(plan)
        plan_directory = plan if plan.is_dir() else plan.parent
        store_path = _store_path(profile, observation_store, protected=(plan_directory.absolute(),))
        if dry_run:
            evidence = CaseWorkspace.open(profile.case_path).load()
            validate_ablation_profile(evidence, profile)
            _render(_draft_report(profile), output_format)
            return
        store = _validated_store(store_path, require_existing=False)
        evidence, prepared = _prepare_runtime(profile, acknowledged=acknowledge_model_execution)
        from ithrl.ablation.engine import (
            create_ablation_run,
            prepare_ablation,
        )

        prepare_ablation(evidence, prepared, profile)
        if os.path.lexists(store_path):
            store.validate_existing()
        else:
            store.initialize(require_new=True)
        state_file = create_ablation_run(
            case_path=profile.case_path,
            evidence=evidence,
            prepared=prepared,
            profile=profile,
            store=store,
        )
        _execute(
            evidence=evidence,
            prepared=prepared,
            state_file=state_file,
            store=store,
            action="calibrate",
            output_format=output_format,
        )
    except typer.Exit:
        raise
    except ObservationStoreRecoveryRequiredError:
        _refuse(
            "ablate",
            output_format,
            AblationError("ablation-unbound-store-recovery-unsupported"),
        )
    except ImportError:
        fail(
            "Ablation calibration requires ithrl[ablation].",
            ExitCode.USAGE,
            output_format,
            "ablate",
            "ablation-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("ablate", output_format, error)


def _continue(
    run: Path, action: Literal["confirm", "resume"], acknowledged: bool, output_format: OutputFormat
) -> None:
    from ithrl.ablation.contracts import AblationState, validate_ablation_action
    from ithrl.ablation.storage import AblationStateFile
    from ithrl.observations import (
        ObservationStore,
        ObservationStoreError,
    )

    state_file = AblationStateFile.open(run)
    try:
        state = AblationState.model_validate_json(checked_json(read_private_input(state_file.path)))
    except ValidationError as error:
        if any(
            item["type"] == "missing" and item["loc"] == ("observation_store_identity",)
            for item in error.errors()
        ):
            _recovery_refusal(
                state_file, output_format, error_code="ablation-observation-store-unbound"
            )
        raise
    if state_file.path.parent != state.profile.case_path / ".runs" / state.run_id:
        raise AblationError("ablation-canonical-run-required")
    safe_store = _store_path(state.profile, state.observation_store)
    if safe_store != state.observation_store:
        raise AblationError("ablation-observation-store-mismatch")
    store = ObservationStore(safe_store)
    with state_file.acquire_lock():
        try:
            state = state_file.load_for_recovery(store)
        except AblationError as error:
            _recovery_refusal(
                state_file,
                output_format,
                error_code="ablation-observation-store-unbound"
                if error.code
                in {
                    "ablation-observation-store-replaced",
                    "ablation-observation-store-unavailable",
                }
                else error.code,
            )
        validate_ablation_action(state, action)
        report_only = state.phase in {"complete", "stopped"} or (
            action == "resume" and state.phase == "review"
        )
        try:
            store = _validated_store(safe_store, require_existing=True)
        except ObservationStoreRecoveryRequiredError:
            if report_only:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="ablation-review-store-recovery-required"
                    if state.phase == "review"
                    else "ablation-recovery-required",
                )
            if isinstance(state.profile.experiment.runner, NativeRunnerConfig) and not acknowledged:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="ablation-execution-acknowledgment-required",
                )
            try:
                store.recover_existing(expected_identity=state.observation_store_identity)
            except ObservationStoreError:
                _recovery_refusal(
                    state_file, output_format, error_code="ablation-store-recovery-unsupported"
                )
        # Only the canonical parent and bound inode authorize rollback recovery.
        # Progress and orphan-row validation always follow it, before native setup.
        state = state_file.load(store)
        if not report_only:
            evidence, prepared = _prepare_runtime(state.profile, acknowledged=acknowledged)
    if report_only:
        from ithrl.ablation.engine import snapshot_ablation

        try:
            result = snapshot_ablation(state_file, store)
        except Exception:
            _recovery_refusal(state_file, output_format)
        _finish_result(result, state_file, output_format, validate_source=True)
        return
    _execute(
        evidence=evidence,
        prepared=prepared,
        state_file=state_file,
        store=store,
        action=action,
        output_format=output_format,
    )


@app.command(short_help="Start confirmation after review.")
@command_boundary("ablate")
def confirm(
    run: Annotated[Path, typer.Argument(help="Canonical ablation run directory.")],
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Allow native confirmation within the reviewed limits.",
        ),
    ] = False,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Start fresh confirmation for the candidate and every neighbor after review."""
    try:
        _continue(run, "confirm", acknowledge_model_execution, output_format)
    except typer.Exit:
        raise
    except ImportError:
        fail(
            "Ablation confirmation requires ithrl[ablation].",
            ExitCode.USAGE,
            output_format,
            "ablate",
            "ablation-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("ablate", output_format, error)


@app.command(short_help="Continue an approved phase.")
@command_boundary("ablate")
def resume(
    run: Annotated[Path, typer.Argument(help="Canonical ablation run directory.")],
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Approve continuation within the already authorized phase.",
        ),
    ] = False,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Continue the interrupted phase. At review, only confirm can start fresh collection."""
    try:
        _continue(run, "resume", acknowledge_model_execution, output_format)
    except typer.Exit:
        raise
    except ImportError:
        fail(
            "Ablation continuation requires ithrl[ablation].",
            ExitCode.USAGE,
            output_format,
            "ablate",
            "ablation-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("ablate", output_format, error)


@command_boundary("inspect")
def inspect_ablation(
    run: Annotated[
        Path, typer.Argument(help="Canonical run directory or saved ablation result JSON.")
    ],
    case: Annotated[
        Path | None,
        typer.Option(
            "--case", help="Source case for a copied snapshot outside its case directory."
        ),
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Validate the removal domain against source without a harness or observation database.

    Inspection uses the case containing the run or result. For a copy outside
    that case, specify the original case with --case.
    """
    try:
        from ithrl.ablation.results import ablation_report, load_ablation_result

        run = run.absolute()
        reject_symlink_components(run)
        path = run
        directory = run.is_dir()
        if directory:
            if run.parent.name != ".runs" or _RUN_ID.fullmatch(run.name) is None:
                raise AblationError("ablation-canonical-run-required")
            path = run.parent.parent / "results" / f"{run.name}.json"
            source_case = case.absolute() if case is not None else run.parent.parent
        elif case is not None:
            source_case = case.absolute()
        elif run.parent.name == "results" and _RUN_ID.fullmatch(run.stem) is not None:
            source_case = run.parent.parent
        else:
            raise AblationError("ablation-inspection-case-required")
        saved = load_ablation_result(path)
        if (
            not directory
            and run.parent in {source_case / "results", saved.state.profile.case_path / "results"}
            and _RUN_ID.fullmatch(run.stem)
            and run.stem != saved.state.run_id
        ):
            raise AblationError("ablation-canonical-run-required")
        if directory and run != saved.state.profile.case_path / ".runs" / saved.state.run_id:
            raise AblationError("ablation-canonical-run-required")
        evidence = CaseWorkspace.open(source_case).load()
        saved.validate_for_case(evidence)
        _render(ablation_report(saved), output_format)
    except ImportError:
        fail(
            "Ablation inspection requires ithrl[ablation].",
            ExitCode.USAGE,
            output_format,
            "inspect",
            "ablation-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("inspect", output_format, error)
