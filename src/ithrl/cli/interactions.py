"""Offline four-cell plans and explicit calibration, review and confirmation."""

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

from ithrl.case import CaseWorkspace
from ithrl.case.filesystem import reject_symlink_components
from ithrl.cli.comparison_output import safe_display_identifier
from ithrl.cli.comparison_preparation import _publish_bundle, _verified_workspace, validate_alpha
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
from ithrl.families.storage import read_private_input as read_family_input
from ithrl.interactions.contracts import (
    InteractionConfiguration,
    InteractionError,
    InteractionProfile,
)
from ithrl.interactions.preparation import (
    bind_interaction_profile,
    load_interaction_profile,
    recorded_interaction_cost,
    validate_interaction_profile,
)
from ithrl.mutation import ContextSelection
from ithrl.observations import ObservationStoreRecoveryRequiredError
from ithrl.preparation import NativePreparationReceipt, PreparationError
from ithrl.results.validation import loads_json

if TYPE_CHECKING:
    from ithrl.case import CaseEvidence
    from ithrl.interactions.storage import InteractionStateFile
    from ithrl.observations import ObservationStore
    from ithrl.workflow import PreparedExperiment

app = typer.Typer(
    short_help="Test how two context components interact.",
    cls=JsonAwareGroup,
    help=(
        "Calibrate four contexts, review the results, then test the declared interaction.\n\n"
        "Use the provider-free workflow. Native execution remains unqualified on Codex and Copilot."
    ),
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

_RUN_ID = re.compile(r"interaction-[0-9a-f]{32}\Z")


def read_private_input(path: Path) -> str:
    return read_family_input(path, error=InteractionError, prefix="interaction")


def checked_json(source: str) -> str:
    loads_json(source, label="interaction input")
    return source


def _draft_report(profile: InteractionProfile) -> dict[str, Any]:
    configuration = profile.configuration
    budget = recorded_interaction_cost(profile)
    return {
        "schema_version": 1,
        "kind": "interaction-preparation",
        "status": "structurally-prepared; native-admission-unchecked",
        "profile_digest": profile.digest,
        "case_digest": profile.original.case_digest,
        "component_sizes": {
            "a": len(configuration.component_a_context_ids),
            "b": len(configuration.component_b_context_ids),
        },
        "cells": [
            {
                "cell": cell.name,
                "candidate_digest": cell.candidate.digest,
                "retained_count": len(cell.candidate.retained_context_ids),
                "removed_count": len(cell.candidate.removed_context_ids),
            }
            for cell in profile.cells
        ],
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
        "coordinates": "retained-components-a-b",
        "common_omissions": len(configuration.common_removed_context_ids),
        "background_edit": "paragraph-removal" if configuration.background.edits else "none",
        "estimand": "p11-p10-p01+p00",
        "direction": configuration.direction,
        "threshold": configuration.threshold,
        "alpha": configuration.alpha,
        "tail_error_per_cell": configuration.alpha / 4,
        "maximum_attempts": budget.maximum_attempts,
        "maximum_provider_calls": budget.maximum_provider_calls,
        "maximum_runner_seconds": budget.maximum_runner_seconds,
        "maximum_pacing_seconds": budget.maximum_pacing_seconds,
        "approved_provider_call_ceiling": configuration.limits.max_provider_calls,
        "approved_wall_time_seconds": configuration.limits.max_wall_time_seconds,
        "calibration_samples_per_cell": 3,
        "confirmation_samples_per_cell": configuration.samples,
        "provider_calls": 0,
        "actions_executed": 0,
        "next_action": "Calibrate, inspect all four cells, then explicitly confirm.",
    }


def _refuse(
    command: Literal["prepare", "interaction", "inspect"],
    output_format: OutputFormat,
    error: BaseException,
) -> None:
    code = (
        error.code
        if isinstance(error, (InteractionError, PreparationError))
        else "interaction-input-invalid"
    )
    message = "Interaction workflow refused; verify private inputs and explicit settings."
    if code == "interaction-unbound-store-recovery-unsupported":
        message = (
            "This workflow cannot recover a store without a bound run. Preserve the database "
            "and journal; use a new private store for calibration. See the Interaction guide's "
            "recovery procedure."
        )
    if isinstance(error, ValidationError):
        flags: dict[tuple[int | str, ...], str] = {
            ("component_a_context_ids",): "--component-a",
            ("component_b_context_ids",): "--component-b",
            ("direction",): "--direction",
            ("threshold",): "--threshold",
            ("alpha",): "--alpha",
            ("samples",): "--samples",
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
            code = "interaction-settings-required"
            message = "Supply explicit settings: " + ", ".join(missing) + "."
    if command == "interaction":
        _render(
            {
                "schema_version": 1,
                "kind": "interaction-error",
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


def _validate_threshold(value: float | None) -> float | None:
    if value is not None and not 0 <= value < 2:
        raise typer.BadParameter("Must be at least 0 and less than 2.")
    return value


@command_boundary("prepare")
def prepare_interaction(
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
            help="Optional common omissions and frozen paragraph removal applied to every cell.",
        ),
    ] = None,
    settings: Annotated[
        Path | None,
        typer.Option(
            "--settings", help="Optional reusable interaction TOML; explicit options override it."
        ),
    ] = None,
    component_a: Annotated[
        list[str] | None,
        typer.Option(
            "--component-a", help="ID in the complete component A group; repeat for each record."
        ),
    ] = None,
    component_b: Annotated[
        list[str] | None,
        typer.Option(
            "--component-b", help="ID in the complete component B group; repeat for each record."
        ),
    ] = None,
    direction: Annotated[
        Literal["positive", "negative"] | None,
        typer.Option("--direction", help="Prespecified direction of the probability contrast J."),
    ] = None,
    threshold: Annotated[
        float | None,
        typer.Option(
            "--threshold",
            callback=_validate_threshold,
            help="The directional bound must exceed this threshold (0 ≤ threshold < 2).",
        ),
    ] = None,
    alpha: Annotated[
        float | None,
        typer.Option(
            "--alpha",
            callback=validate_alpha,
            help="Error rate strictly between 0 and 1. Each cell receives alpha/4.",
        ),
    ] = None,
    samples: Annotated[
        int | None,
        typer.Option(
            "--samples",
            min=1,
            max=MAX_SAMPLING_ATTEMPTS,
            help="Fixed fresh confirmation observations in each of the four cells.",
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
    """Prepare a declared interaction without detecting or starting a harness.

    Supply a saved comparison profile, or a receipt and its exact saved experiment.
    Set statistics and budgets for the whole run. Cell 11 keeps both components,
    10 keeps A, 01 keeps B and 00 keeps neither. A common selection applies to
    every cell and supplies no observations.
    """
    try:
        if (
            (profile is None) == (preflight is None)
            or (profile is not None and experiment is not None)
            or (preflight is not None and experiment is None)
        ):
            raise InteractionError("interaction-execution-input-conflict")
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
                raise InteractionError("interaction-profile-case-mismatch")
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
                raise InteractionError("interaction-oracle-mismatch")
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
            raise InteractionError("interaction-recorded-timeout-mismatch")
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
            "component_a_context_ids": component_a,
            "component_b_context_ids": component_b,
            "direction": direction,
            "threshold": threshold,
            "alpha": alpha,
            "samples": samples,
            "seed": seed,
            "freshness_seconds": freshness,
        }.items():
            if value is not None:
                values[name] = value
        if "background" in values or "common_removed_context_ids" in values:
            raise InteractionError("interaction-background-selection-required")
        if selection is not None:
            background = ContextSelection.model_validate_json(checked_json(capture(selection)))
            values["common_removed_context_ids"] = list(background.removed_context_ids)
            values["background"] = background.mutation.model_dump(mode="json")
        configuration = InteractionConfiguration.model_validate_json(json.dumps(values))
        prepared_profile = bind_interaction_profile(
            evidence,
            case_path=workspace.root,
            original_workspace=original_workspace,
            experiment=exact_experiment,
            execution_plan=plan,
            configuration=configuration,
        )
        for path, digest in inputs.items():
            if hashlib.sha256(read_private_input(path).encode()).hexdigest() != digest:
                raise InteractionError("interaction-input-changed")
        if workspace.load().digest != evidence.digest:
            raise InteractionError("interaction-source-changed")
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
    except ImportError:
        fail(
            "Interaction preparation requires ithrl[interaction].",
            ExitCode.USAGE,
            output_format,
            "prepare",
            "interaction-extra-required",
        )
    except (OSError, TypeError, ValueError) as error:
        _refuse("prepare", output_format, error)


def _prepare_runtime(
    profile: InteractionProfile, *, acknowledged: bool
) -> tuple[CaseEvidence, PreparedExperiment]:
    return prepare_family_runtime(
        profile,
        acknowledged=acknowledged,
        validate_profile=validate_interaction_profile,
        error=InteractionError,
        prefix="interaction",
    )


def _store_path(
    profile: InteractionProfile, requested: Path | None, *, protected: tuple[Path, ...] = ()
) -> Path:
    return family_store_path(
        profile, requested, protected=protected, error=InteractionError, prefix="interaction"
    )


def _validated_store(path: Path, *, require_existing: bool) -> ObservationStore:
    return validated_family_store(
        path, require_existing=require_existing, error=InteractionError, prefix="interaction"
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
    state_file: InteractionStateFile,
    output_format: OutputFormat,
    *,
    error_code: str = "interaction-recovery-required",
    exit_code: ExitCode = ExitCode.USAGE,
) -> Never:
    run_id = state_file.path.parent.name
    _render(
        {
            "schema_version": 1,
            "kind": "interaction-error",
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
    state_file: InteractionStateFile,
    store: ObservationStore,
    action: Literal["calibrate", "confirm", "resume"],
    output_format: OutputFormat,
) -> None:
    """Recover durable accounting if execution stops after reservation or dispatch."""
    from ithrl.interactions.engine import run_interaction, snapshot_interaction
    from ithrl.interactions.results import interaction_report

    exit_code = ExitCode.SUCCESS
    error_code = None
    try:
        result = asyncio.run(
            run_interaction(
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
            if isinstance(error, InteractionError)
            else ExitCode.INTERNAL
        )
        error_code = (
            "interaction-interrupted"
            if interrupted
            else error.code
            if isinstance(error, InteractionError)
            else "interaction-execution-stopped"
        )
        try:
            result = snapshot_interaction(state_file, store)
        except Exception:
            _recovery_refusal(state_file, output_format, exit_code=exit_code)
    try:
        report = interaction_report(result)
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        if error_code is None:
            exit_code = (
                ExitCode.CANCELLED
                if isinstance(error, (KeyboardInterrupt, asyncio.CancelledError))
                else ExitCode.INTERNAL
            )
            error_code = "interaction-report-unavailable"
        try:
            from ithrl.families.results import family_usage

            report = {
                "schema_version": 1,
                "kind": "interaction-error",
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


@app.command(short_help="Check all four contexts before review.")
@command_boundary("interaction")
def calibrate(
    plan: Annotated[Path, typer.Argument(help="Private plan directory from prepare interaction.")],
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
    """Calibrate all four frozen cells, then stop for inspection and review.

    Each cell requires three eligible observations. Zero target matches can pass;
    calibration imposes no rate ordering and contributes no confirmation samples.
    """
    try:
        profile = load_interaction_profile(plan)
        plan_directory = plan if plan.is_dir() else plan.parent
        store_path = _store_path(profile, observation_store, protected=(plan_directory.absolute(),))
        if dry_run:
            evidence = CaseWorkspace.open(profile.case_path).load()
            validate_interaction_profile(evidence, profile)
            _render(_draft_report(profile), output_format)
            return
        store = _validated_store(store_path, require_existing=False)
        evidence, prepared = _prepare_runtime(profile, acknowledged=acknowledge_model_execution)
        from ithrl.interactions.engine import (
            create_interaction_run,
            prepare_interaction,
        )

        prepare_interaction(evidence, prepared, profile)
        if os.path.lexists(store_path):
            store.validate_existing()
        else:
            store.initialize(require_new=True)
        state_file = create_interaction_run(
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
            "interaction",
            output_format,
            InteractionError("interaction-unbound-store-recovery-unsupported"),
        )
    except ImportError:
        fail(
            "Interaction calibration requires ithrl[interaction].",
            ExitCode.USAGE,
            output_format,
            "interaction",
            "interaction-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("interaction", output_format, error)


def _continue(
    run: Path, action: Literal["confirm", "resume"], acknowledged: bool, output_format: OutputFormat
) -> None:
    from ithrl.interactions.contracts import InteractionState, validate_interaction_action
    from ithrl.interactions.storage import InteractionStateFile
    from ithrl.observations import (
        ObservationStore,
        ObservationStoreError,
    )

    state_file = InteractionStateFile.open(run)
    try:
        state = InteractionState.model_validate_json(
            checked_json(read_private_input(state_file.path))
        )
    except ValidationError as error:
        if any(
            item["type"] == "missing" and item["loc"] == ("observation_store_identity",)
            for item in error.errors()
        ):
            _recovery_refusal(
                state_file, output_format, error_code="interaction-observation-store-unbound"
            )
        raise
    if state_file.path.parent != state.profile.case_path / ".runs" / state.run_id:
        raise InteractionError("interaction-canonical-run-required")
    safe_store = _store_path(state.profile, state.observation_store)
    if safe_store != state.observation_store:
        raise InteractionError("interaction-observation-store-mismatch")
    try:
        store = _validated_store(safe_store, require_existing=True)
    except ObservationStoreRecoveryRequiredError:
        store = ObservationStore(safe_store)
        with state_file.acquire_lock():
            try:
                state = state_file.load_for_recovery(store)
            except InteractionError as error:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="interaction-observation-store-unbound"
                    if error.code
                    in {
                        "interaction-observation-store-replaced",
                        "interaction-observation-store-unavailable",
                    }
                    else error.code,
                )
            validate_interaction_action(state, action)
            if state.phase in {"complete", "stopped"}:
                _recovery_refusal(state_file, output_format)
            if isinstance(state.profile.experiment.runner, NativeRunnerConfig) and not acknowledged:
                _recovery_refusal(
                    state_file,
                    output_format,
                    error_code="interaction-execution-acknowledgment-required",
                )
            try:
                store.recover_existing(expected_identity=state.observation_store_identity)
                state = state_file.load(store)
            except (ObservationStoreError, InteractionError):
                _recovery_refusal(
                    state_file, output_format, error_code="interaction-store-recovery-unsupported"
                )
    else:
        with state_file.acquire_lock():
            state = state_file.load(store)
            validate_interaction_action(state, action)
    if state.phase in {"complete", "stopped"}:
        from ithrl.interactions.engine import snapshot_interaction
        from ithrl.interactions.results import interaction_report

        result = snapshot_interaction(state_file, store)
        result.validate_for_case(CaseWorkspace.open(state.profile.case_path).load())
        _finish(interaction_report(result), output_format)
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
@command_boundary("interaction")
def confirm(
    run: Annotated[Path, typer.Argument(help="Canonical interaction run directory.")],
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Allow native confirmation within the reviewed limits.",
        ),
    ] = False,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Start fresh confirmation for all four contexts after review."""
    try:
        _continue(run, "confirm", acknowledge_model_execution, output_format)
    except typer.Exit:
        raise
    except ImportError:
        fail(
            "Interaction confirmation requires ithrl[interaction].",
            ExitCode.USAGE,
            output_format,
            "interaction",
            "interaction-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("interaction", output_format, error)


@app.command(short_help="Continue an approved phase.")
@command_boundary("interaction")
def resume(
    run: Annotated[Path, typer.Argument(help="Canonical interaction run directory.")],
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
            "Interaction continuation requires ithrl[interaction].",
            ExitCode.USAGE,
            output_format,
            "interaction",
            "interaction-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("interaction", output_format, error)


@command_boundary("inspect")
def inspect_interaction(
    run: Annotated[
        Path, typer.Argument(help="Canonical run directory or saved interaction result JSON.")
    ],
    cell: Annotated[
        Literal["11", "10", "01", "00"] | None,
        typer.Option("--cell", help="Show one frozen cell (11, 10, 01 or 00)."),
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--format")] = OutputFormat.HUMAN,
) -> None:
    """Inspect published interaction evidence without a harness or observation database."""
    try:
        from ithrl.interactions.results import interaction_report, load_interaction_result

        run = run.absolute()
        reject_symlink_components(run)
        path = run
        directory = run.is_dir()
        if directory:
            if run.parent.name != ".runs" or _RUN_ID.fullmatch(run.name) is None:
                raise InteractionError("interaction-canonical-run-required")
            path = run.parent.parent / "results" / f"{run.name}.json"
        saved = load_interaction_result(path)
        if directory and run != saved.state.profile.case_path / ".runs" / saved.state.run_id:
            raise InteractionError("interaction-canonical-run-required")
        _render(interaction_report(saved, cell=cell), output_format)
    except ImportError:
        fail(
            "Interaction inspection requires ithrl[interaction].",
            ExitCode.USAGE,
            output_format,
            "inspect",
            "interaction-extra-required",
        )
    except (OSError, ValueError, RuntimeError) as error:
        _refuse("inspect", output_format, error)
