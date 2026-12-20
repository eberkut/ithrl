"""Offline plans and explicit discovery, review and confirmation commands."""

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

from ithrl.alternatives.contracts import (
    AlternativesConfiguration,
    AlternativesError,
    AlternativesProfile,
)
from ithrl.alternatives.preparation import (
    bind_alternatives_profile,
    checked_json,
    load_alternatives_profile,
    read_private_input,
    recorded_alternatives_cost,
    validate_alternatives_profile,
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
from ithrl.comparison.results import validate_comparison_source
from ithrl.context import content_digest
from ithrl.execution.contracts import MAX_WALL_TIME_SECONDS
from ithrl.experiment import (
    MAX_SAMPLING_ATTEMPTS,
    MAX_SAMPLING_FRESHNESS_SECONDS,
    NativeRunnerConfig,
    parse_experiment_toml,
)
from ithrl.mutation import ContextSelection
from ithrl.observations import ObservationStoreRecoveryRequiredError
from ithrl.preparation import NativePreparationReceipt, PreparationError

if TYPE_CHECKING:
    from ithrl.alternatives.storage import AlternativesStateFile
    from ithrl.case import CaseEvidence
    from ithrl.observations import ObservationStore
    from ithrl.workflow import PreparedExperiment

app = typer.Typer(
    short_help="Find smaller contexts that preserve a behavior.",
    cls=JsonAwareGroup,
    help=(
        "Discover up to two smaller contexts, review calibration, then test preservation.\n\n"
        "Use the provider-free workflow. Native execution remains unqualified on Codex and Copilot."
    ),
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

_RUN_ID = re.compile(r"alternatives-[0-9a-f]{32}\Z")


def _draft_report(profile: AlternativesProfile) -> dict[str, Any]:
    configuration = profile.configuration
    budget = recorded_alternatives_cost(profile)
    return {
        "schema_version": 1,
        "kind": "alternatives-preparation",
        "status": "structurally-prepared; native-admission-unchecked",
        "profile_digest": profile.digest,
        "case_digest": profile.original.case_digest,
        "catalog_count": len(profile.catalog),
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
        "reference": "full-original-unedited",
        "candidate_background": "paragraph-removal" if configuration.background.edits else "none",
        "maximum_attempts": budget.maximum_attempts,
        "maximum_provider_calls": budget.maximum_provider_calls,
        "maximum_runner_seconds": budget.maximum_runner_seconds,
        "maximum_pacing_seconds": budget.maximum_pacing_seconds,
        "approved_provider_call_ceiling": configuration.limits.max_provider_calls,
        "approved_wall_time_seconds": configuration.limits.max_wall_time_seconds,
        "confirmation_samples_per_member": {
            "original": configuration.original_samples,
            "candidate": configuration.candidate_samples,
        },
        "provider_calls": 0,
        "actions_executed": 0,
        "next_action": "Discover, inspect the frozen calibration, then explicitly confirm.",
    }


def _refuse(
    command: Literal["prepare", "alternatives", "inspect"],
    output_format: OutputFormat,
    error: BaseException,
) -> None:
    code = (
        error.code
        if isinstance(error, (AlternativesError, PreparationError))
        else "alternatives-input-invalid"
    )
    message = {
        "alternatives-catalog-work-limit": (
            "The removal groups exceed the dependency traversal limit. "
            "Prepare a smaller case with fewer overlapping dependencies."
        ),
        "alternatives-no-editable-context": (
            "No removal group leaves all required records and edits intact. "
            "Choose a case with removable context or omit the background selection."
        ),
        "alternatives-fixed-input-change": (
            "The background selection edits a fixed input. "
            "Keep the latest native user message and the triggering input unchanged."
        ),
        "alternatives-unbound-store-recovery-unsupported": (
            "This workflow cannot recover a store without a bound run. Preserve the database "
            "and journal; use a new private store for discovery. See the Alternatives guide's "
            "recovery procedure."
        ),
    }.get(code, "Alternative workflow refused; verify private inputs and explicit settings.")
    if isinstance(error, ValidationError):
        flags: dict[tuple[int | str, ...], str] = {
            ("margin",): "--margin",
            ("alpha",): "--alpha",
            ("original_samples",): "--original-samples",
            ("candidate_samples",): "--candidate-samples",
            ("seed",): "--seed",
            ("freshness_seconds",): "--freshness",
            ("limits", "max_provider_calls"): "--max-provider-calls",
            ("limits", "max_wall_time_seconds"): "--max-wall-time",
        }
        missing = [
            flags[error["loc"]]
            for error in error.errors()
            if error["type"] == "missing" and error["loc"] in flags
        ]
        if missing:
            code = "alternatives-settings-required"
            message = "Supply explicit settings: " + ", ".join(missing) + "."
    if command == "alternatives":
        _render(
            {
                "schema_version": 1,
                "kind": "alternatives-error",
                "status": "refused",
                "error_code": code,
                "message": message,
                "exit_code": int(ExitCode.USAGE),
            },
            output_format,
        )
        raise typer.Exit(ExitCode.USAGE)
    fail(
        message,
        ExitCode.USAGE,
        output_format,
        command,
        code,
    )


@command_boundary("prepare")
def prepare_alternatives(
    case: Annotated[Path, typer.Argument(help="Immutable source case directory.")],
    output: Annotated[
        Path, typer.Option("--output", help="New private directory for the fixed plan.")
    ],
    profile: Annotated[
        Path | None,
        typer.Option("--profile", help="Saved comparison profile for this case."),
    ] = None,
    preflight: Annotated[
        Path | None,
        typer.Option(
            "--preflight", help="Recorded native receipt; requires its exact saved experiment."
        ),
    ] = None,
    experiment: Annotated[
        Path | None,
        typer.Option("--experiment", help="Exact resolved experiment associated with --preflight."),
    ] = None,
    selection: Annotated[
        Path | None,
        typer.Option(
            "--selection",
            help="Optional selection with one paragraph edit applied only to candidates.",
        ),
    ] = None,
    settings: Annotated[
        Path | None,
        typer.Option(
            "--settings", help="Optional reusable alternatives TOML; explicit options override it."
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
            help="Error rate for up to two members. Must be strictly between 0 and 1.",
        ),
    ] = None,
    original_samples: Annotated[
        int | None,
        typer.Option(
            "--original-samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Fresh original confirmation samples for each member.",
        ),
    ] = None,
    candidate_samples: Annotated[
        int | None,
        typer.Option(
            "--candidate-samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Fresh candidate confirmation samples for each member.",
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
    """Prepare bounded alternative discovery without detecting or starting a harness.

    Supply a saved comparison profile, or a receipt and its exact saved experiment.
    Set statistics and budgets for the whole run. The reference stays unedited.
    Any paragraph removal stays fixed on every candidate.
    """
    try:
        if (
            (profile is None) == (preflight is None)
            or (profile is not None and experiment is not None)
            or (preflight is not None and experiment is None)
        ):
            raise AlternativesError("alternatives-execution-input-conflict")
        workspace = CaseWorkspace.open(case.absolute())
        evidence = workspace.load()
        inputs: dict[Path, str] = {}

        def capture(path: Path) -> str:
            source = read_private_input(path)
            inputs[path] = hashlib.sha256(source.encode()).hexdigest()
            return source

        if profile is not None:
            source = ComparisonProfile.model_validate_json(checked_json(capture(profile)))
            if source.case_path != workspace.root.absolute():
                raise AlternativesError("alternatives-profile-case-mismatch")
            validate_comparison_source(
                source.binding, source.execution_plan.inspection_metadata, evidence
            )
            exact_experiment, plan = source.experiment, source.execution_plan
            original_workspace = source.original_workspace
        else:
            receipt = NativePreparationReceipt.from_json(capture(cast(Path, preflight)))
            exact_experiment = parse_experiment_toml(capture(cast(Path, experiment)))
            if (
                content_digest(exact_experiment.oracle.model_dump(mode="json"))
                != receipt.oracle_digest
            ):
                raise AlternativesError("alternatives-oracle-mismatch")
            plan = receipt.source_plan
            original_workspace = Path(receipt.original_workspace)
        if original_workspace is not None:
            original_workspace = _verified_workspace(original_workspace, original_workspace)
        values = tomllib.loads(capture(settings)) if settings is not None else {}
        limits = dict(values.pop("limits", {}))
        if (
            limits.get("attempt_timeout_seconds", plan.resource_limits.max_wall_time_seconds)
            != plan.resource_limits.max_wall_time_seconds
        ):
            raise AlternativesError("alternatives-recorded-timeout-mismatch")
        limits["attempt_timeout_seconds"] = plan.resource_limits.max_wall_time_seconds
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
            "seed": seed,
            "freshness_seconds": freshness,
        }.items():
            if value is not None:
                values[name] = value
        if "background" in values:
            raise AlternativesError("alternatives-background-selection-required")
        if selection is not None:
            background = ContextSelection.model_validate_json(checked_json(capture(selection)))
            if background.removed_context_ids:
                raise AlternativesError("alternatives-whole-record-seed-unsupported")
            values["background"] = background.mutation.model_dump(mode="json")
        configuration = AlternativesConfiguration.model_validate_json(json.dumps(values))
        prepared_profile = bind_alternatives_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=original_workspace,
            experiment=exact_experiment,
            execution_plan=plan,
            configuration=configuration,
        )
        for path, digest in inputs.items():
            if hashlib.sha256(read_private_input(path).encode()).hexdigest() != digest:
                raise AlternativesError("alternatives-input-changed")
        if workspace.load().digest != evidence.digest:
            raise AlternativesError("alternatives-source-changed")
        protected = (workspace.root, *inputs, *reserved_native_paths()) + (
            () if original_workspace is None else (original_workspace,)
        )
        _publish_bundle(
            output.absolute(),
            {"profile.json": prepared_profile.model_dump_json(indent=2) + "\n"},
            protected=protected,
            workspace=original_workspace or workspace.root,
        )
        _render(_draft_report(prepared_profile), output_format)
    except (OSError, TypeError, ValueError) as error:
        _refuse("prepare", output_format, error)


def _prepare_runtime(
    profile: AlternativesProfile, *, acknowledged: bool
) -> tuple[CaseEvidence, PreparedExperiment]:
    return prepare_family_runtime(
        profile,
        acknowledged=acknowledged,
        validate_profile=validate_alternatives_profile,
        error=AlternativesError,
        prefix="alternatives",
    )


def _store_path(
    profile: AlternativesProfile, requested: Path | None, *, protected: tuple[Path, ...] = ()
) -> Path:
    return family_store_path(
        profile, requested, protected=protected, error=AlternativesError, prefix="alternatives"
    )


def _validated_store(path: Path, *, require_existing: bool) -> ObservationStore:
    return validated_family_store(
        path, require_existing=require_existing, error=AlternativesError, prefix="alternatives"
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
    if refusal in {"alternatives-calibration-failed", "alternatives-no-selection"}:
        return ExitCode.INCONCLUSIVE
    if refusal is not None:
        return ExitCode.PROVIDER
    if report.get("phase") == "complete" and not all(
        member["confirmed"] is True for member in report["members"]
    ):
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
    state_file: AlternativesStateFile,
    output_format: OutputFormat,
    *,
    error_code: str = "alternatives-recovery-required",
    exit_code: ExitCode = ExitCode.USAGE,
) -> Never:
    run_id = state_file.path.parent.name
    _render(
        {
            "schema_version": 1,
            "kind": "alternatives-error",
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


def _execute(
    *,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    state_file: AlternativesStateFile,
    store: ObservationStore,
    action: Literal["discover", "confirm", "resume"],
    output_format: OutputFormat,
) -> None:
    """Recover durable accounting if execution stops after reservation or dispatch."""
    from ithrl.alternatives.engine import run_alternatives, snapshot_alternatives
    from ithrl.alternatives.results import alternatives_report

    exit_code = ExitCode.SUCCESS
    error_code = None
    try:
        result = asyncio.run(
            run_alternatives(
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
            if isinstance(error, AlternativesError)
            else ExitCode.INTERNAL
        )
        error_code = (
            "alternatives-interrupted"
            if interrupted
            else error.code
            if isinstance(error, AlternativesError)
            else "alternatives-execution-stopped"
        )
        try:
            result = snapshot_alternatives(state_file, store)
        except Exception:
            _recovery_refusal(state_file, output_format, exit_code=exit_code)
    try:
        report = alternatives_report(result)
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        if error_code is None:
            exit_code = (
                ExitCode.CANCELLED
                if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError))
                else ExitCode.INTERNAL
            )
            error_code = "alternatives-report-unavailable"
        try:
            from ithrl.families.results import family_usage

            report = {
                "schema_version": 1,
                "kind": "alternatives-error",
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


@app.command(short_help="Find candidates and stop for review.")
@command_boundary("alternatives")
def discover(
    plan: Annotated[Path, typer.Argument(help="Private plan directory from prepare alternatives.")],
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
    """Select up to two smaller contexts and calibrate each before review."""
    try:
        profile = load_alternatives_profile(plan)
        plan_directory = plan if plan.is_dir() else plan.parent
        store_path = _store_path(profile, observation_store, protected=(plan_directory.absolute(),))
        if dry_run:
            evidence = CaseWorkspace.open(profile.case_path).load()
            validate_alternatives_profile(evidence, profile)
            _render(_draft_report(profile), output_format)
            return
        from ithrl.alternatives.engine import (
            create_alternatives_run,
            prepare_alternatives,
        )

        store = _validated_store(store_path, require_existing=False)
        evidence, prepared = _prepare_runtime(profile, acknowledged=acknowledge_model_execution)
        prepare_alternatives(evidence, prepared, profile)
        if os.path.lexists(store_path):
            store.validate_existing()
        else:
            store.initialize(require_new=True)
        state_file = create_alternatives_run(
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
            action="discover",
            output_format=output_format,
        )
    except typer.Exit:
        raise
    except ObservationStoreRecoveryRequiredError:
        _refuse(
            "alternatives",
            output_format,
            AlternativesError("alternatives-unbound-store-recovery-unsupported"),
        )
    except ImportError:
        fail(
            "Alternative discovery requires ithrl[alternatives].",
            ExitCode.USAGE,
            output_format,
            "alternatives",
            "alternatives-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("alternatives", output_format, error)


def _continue(
    run: Path, action: Literal["confirm", "resume"], acknowledged: bool, output_format: OutputFormat
) -> None:
    from ithrl.alternatives.contracts import AlternativesState, validate_alternatives_action
    from ithrl.alternatives.storage import AlternativesStateFile
    from ithrl.observations import (
        ObservationStore,
        ObservationStoreError,
    )

    state_file = AlternativesStateFile.open(run)
    try:
        state = AlternativesState.model_validate_json(
            checked_json(read_private_input(state_file.path))
        )
    except ValidationError as error:
        if any(
            item["type"] == "missing" and item["loc"] == ("observation_store_identity",)
            for item in error.errors()
        ):
            _recovery_refusal(
                state_file, output_format, error_code="alternatives-observation-store-unbound"
            )
        raise
    if state_file.path.parent != state.profile.case_path / ".runs" / state.run_id:
        raise AlternativesError("alternatives-canonical-run-required")
    safe_store = _store_path(state.profile, state.observation_store)
    if safe_store != state.observation_store:
        raise AlternativesError("alternatives-observation-store-mismatch")
    try:
        store = _validated_store(safe_store, require_existing=True)
    except ObservationStoreRecoveryRequiredError:
        store = ObservationStore(safe_store)
        with state_file.acquire_lock():
            try:
                state = state_file.load_for_recovery(store)
            except AlternativesError as error:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="alternatives-observation-store-unbound"
                    if error.code
                    in {
                        "alternative-observation-store-replaced",
                        "alternative-observation-store-unavailable",
                    }
                    else error.code,
                )
            validate_alternatives_action(state, action)
            if state.phase in {"complete", "stopped"}:
                _recovery_refusal(state_file, output_format)
            if isinstance(state.profile.experiment.runner, NativeRunnerConfig) and not acknowledged:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="alternatives-execution-acknowledgment-required",
                )
            try:
                store.recover_existing(expected_identity=state.observation_store_identity)
                state = state_file.load(store)
            except (ObservationStoreError, AlternativesError):
                _recovery_refusal(
                    state_file, output_format, error_code="alternatives-store-recovery-unsupported"
                )
    else:
        with state_file.acquire_lock():
            state = state_file.load(store)
            validate_alternatives_action(state, action)
    if state.phase in {"complete", "stopped"}:
        from ithrl.alternatives.engine import snapshot_alternatives
        from ithrl.alternatives.results import alternatives_report

        result = snapshot_alternatives(state_file, store)
        result.validate_for_case(CaseWorkspace.open(state.profile.case_path).load())
        _finish(alternatives_report(result), output_format)
        return
    evidence, prepared = _prepare_runtime(state.profile, acknowledged=acknowledged)
    _execute(
        evidence=evidence,
        prepared=prepared,
        state_file=state_file,
        store=store,
        action=action,
        output_format=output_format,
    )


@app.command(short_help="Start confirmation after review.")
@command_boundary("alternatives")
def confirm(
    run: Annotated[Path, typer.Argument(help="Canonical alternatives run directory.")],
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Allow native confirmation within the reviewed limits.",
        ),
    ] = False,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Start fresh confirmation for the selected contexts after review."""
    try:
        _continue(run, "confirm", acknowledge_model_execution, output_format)
    except typer.Exit:
        raise
    except ImportError:
        fail(
            "Alternative confirmation requires ithrl[alternatives].",
            ExitCode.USAGE,
            output_format,
            "alternatives",
            "alternatives-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("alternatives", output_format, error)


@app.command(short_help="Continue an approved phase.")
@command_boundary("alternatives")
def resume(
    run: Annotated[Path, typer.Argument(help="Canonical alternatives run directory.")],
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
            "Alternative continuation requires ithrl[alternatives].",
            ExitCode.USAGE,
            output_format,
            "alternatives",
            "alternatives-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("alternatives", output_format, error)


@command_boundary("inspect")
def inspect_alternatives(
    run: Annotated[
        Path, typer.Argument(help="Canonical run directory or saved alternative result JSON.")
    ],
    member: Annotated[
        int | None, typer.Option("--member", min=1, max=2, help="Show frozen member 1 or 2.")
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Inspect published alternative evidence without a harness or observation database."""
    try:
        from ithrl.alternatives.results import alternatives_report, load_alternatives_result

        run = run.absolute()
        reject_symlink_components(run)
        path = run
        directory = run.is_dir()
        if directory:
            if run.parent.name != ".runs" or _RUN_ID.fullmatch(run.name) is None:
                raise AlternativesError("alternatives-canonical-run-required")
            path = run.parent.parent / "results" / f"{run.name}.json"
        saved = load_alternatives_result(path)
        if directory and run != saved.state.profile.case_path / ".runs" / saved.state.run_id:
            raise AlternativesError("alternatives-canonical-run-required")
        _render(alternatives_report(saved, member=member), output_format)
    except ImportError:
        fail(
            "Alternative inspection requires ithrl[alternatives].",
            ExitCode.USAGE,
            output_format,
            "inspect",
            "alternatives-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("inspect", output_format, error)
