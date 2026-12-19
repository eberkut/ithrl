"""Public command-line interface."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass
from importlib.metadata import version as distribution_version
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

import typer
from platformdirs import user_data_path

from ithrl.adapters import AdapterError, AdapterErrorCode
from ithrl.case import (
    CaseError,
    CaseEvidence,
    CaseExistsError,
    CaseFormatError,
    CaseWorkspace,
    UnsafeCasePathError,
)
from ithrl.case.filesystem import read_safe_text
from ithrl.cli.ablation import app as ablation_app
from ithrl.cli.ablation import prepare_ablation as prepare_ablation_command
from ithrl.cli.alternatives import app as alternatives_app
from ithrl.cli.alternatives import prepare_alternatives as prepare_alternatives_command
from ithrl.cli.compare import compare as compare_command
from ithrl.cli.comparison_preparation import prepare_compare as prepare_compare_command
from ithrl.cli.cost import cost as cost_command
from ithrl.cli.extract import ExtractionSelectionError, create_case_report
from ithrl.cli.fuzz import fuzz as fuzz_command
from ithrl.cli.inspect import app as inspect_app
from ithrl.cli.interactions import app as interaction_app
from ithrl.cli.interactions import prepare_interaction as prepare_interaction_command
from ithrl.cli.output import (
    CommandOutput,
    ExitCode,
    JsonAwareGroup,
    OutputFormat,
    command_boundary,
    error_console,
    fail,
    fail_sampled,
    print_plain,
    render,
    shell_command,
)
from ithrl.cli.paths import private_data_root, reserved_native_paths
from ithrl.cli.preparation import preparation_app
from ithrl.cli.shrink import prepare_shrink, save_outcome, validate_phase_observations
from ithrl.execution.contracts import MAX_PROVIDER_CALLS_PER_ATTEMPT, MAX_WALL_TIME_SECONDS
from ithrl.experiment import (
    MAX_CALIBRATION_ATTEMPTS,
    ExperimentFormatError,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.observations import ObservationStore, ObservationStoreError
from ithrl.reduce import (
    MAX_CANDIDATE_RUNS,
    DeterministicReducer,
    ReductionCheckpoint,
    ResumeMismatchError,
)
from ithrl.results import ResultSnapshot, ResultSnapshotError
from ithrl.run_state import RunStateBusyError, RunStateError, RunStateFile
from ithrl.synthetic import SyntheticTraceError
from ithrl.workflow import (
    OraclePrerequisiteError,
    PreflightRefusedError,
    PreparedExperiment,
    run_phases,
)

if TYPE_CHECKING:
    from ithrl.cli.native import NativeSelection
    from ithrl.sampled_run_metadata import SampledRunMetadata

app = typer.Typer(
    cls=JsonAwareGroup,
    add_completion=True,
    help="Test how agent context affects a model decision.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)


app.command(short_help="Find text that lowers the match rate when appended.")(fuzz_command)
app.command(short_help="Test the effect of a context change.")(compare_command)
app.command(short_help="Estimate costs from token counts.")(cost_command)
preparation_app.command("compare", short_help="Plan a removal from a chosen baseline.")(
    prepare_compare_command
)
preparation_app.command("alternatives", short_help="Plan a search for alternative contexts.")(
    prepare_alternatives_command
)
preparation_app.command("interaction", short_help="Plan a four-context interaction test.")(
    prepare_interaction_command
)
preparation_app.command("ablate", short_help="Plan all eligible single removals.")(
    prepare_ablation_command
)
app.add_typer(alternatives_app, name="alternatives")
app.add_typer(interaction_app, name="interaction")
app.add_typer(ablation_app, name="ablate")
app.add_typer(inspect_app, name="inspect")
app.add_typer(preparation_app, name="prepare")


def _version_option(value: bool) -> None:
    """Print the version before command validation."""

    if value:
        typer.echo(f"ithrl {distribution_version('ithrl')}")
        raise typer.Exit()


@app.callback()
def main(
    _version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_option,
            is_eager=True,
            help="Show the installed version and exit.",
        ),
    ] = False,
) -> None:
    """Test how agent context affects a model decision."""


@dataclass(frozen=True, slots=True)
class _ObservationSession:
    store: ObservationStore
    path: Path
    continuation_path: Path | None


@app.command(
    short_help="Create a case from a saved decision.",
    epilog=(
        "Saved session: ithrl extract path/to/session.jsonl\n"
        "Synthetic trace: ithrl extract trace.json --inference inference-001"
    ),
)
@command_boundary("extract")
def extract(
    source: Annotated[
        Path | None,
        typer.Argument(
            exists=True,
            readable=True,
            metavar="SOURCE",
            help="Saved native session or supported synthetic trace. Omit to discover sessions.",
        ),
    ] = None,
    example: Annotated[
        bool,
        typer.Option(
            "--example", help="Use the bundled deterministic example; no harness or provider calls."
        ),
    ] = False,
    inference: Annotated[
        str | None,
        typer.Option("--inference", help="Synthetic trace inference ID."),
    ] = None,
    harness: Annotated[
        str | None,
        typer.Option("--harness", metavar="codex|copilot", help="Native session harness."),
    ] = None,
    session: Annotated[
        str | None,
        typer.Option("--session", help="Native session ID."),
    ] = None,
    decision: Annotated[
        str | None,
        typer.Option("--decision", help="Completed decision ID."),
    ] = None,
    target: Annotated[
        str | None,
        typer.Option("--target", help="Target ID or unique target type."),
    ] = None,
    text_contains: Annotated[
        str | None,
        typer.Option("--text-contains", help="Literal text required in a native final response."),
    ] = None,
    text_contains_any: Annotated[
        list[str] | None,
        typer.Option(
            "--text-contains-any",
            help="Alternative literal text for a native final response. Repeat for each alternative.",
        ),
    ] = None,
    command_contains: Annotated[
        str | None,
        typer.Option("--command-contains", help="Literal text required in a native shell command."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Path for the new case. Existing paths are not overwritten.",
        ),
    ] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format."),
    ] = OutputFormat.HUMAN,
) -> None:
    """Create a case from a saved session or supported synthetic trace.

    Omit SOURCE to browse saved sessions in a terminal. Without a terminal, supply
    the IDs listed by the command. Extraction copies source evidence into a new
    private case and makes no network requests.
    """

    try:
        report = create_case_report(
            source=source,
            example=example,
            inference=inference,
            harness=harness,
            session_id=session,
            decision_id=decision,
            target=target,
            text_contains=text_contains,
            text_contains_any=tuple(text_contains_any) if text_contains_any is not None else None,
            command_contains=command_contains,
            output=output,
            output_format=output_format,
        )
    except ExtractionSelectionError as error:
        fail(str(error), ExitCode.USAGE, output_format, "extract", error.code)
    except AdapterError as error:
        exit_code = (
            ExitCode.UNSUPPORTED
            if error.code
            in {
                AdapterErrorCode.NO_SESSIONS,
                AdapterErrorCode.UNSUPPORTED_FORMAT,
                AdapterErrorCode.UNSUPPORTED_VERSION,
            }
            else ExitCode.USAGE
        )
        fail(str(error), exit_code, output_format, "extract", error.code.value)
    except CaseExistsError as error:
        fail(str(error), ExitCode.USAGE, output_format, "extract", "case-exists")
    except UnsafeCasePathError as error:
        fail(str(error), ExitCode.USAGE, output_format, "extract", "unsafe-case-path")
    except CaseFormatError as error:
        fail(str(error), ExitCode.USAGE, output_format, "extract", "invalid-case")
    except (CaseError, SyntheticTraceError) as error:
        fail(
            str(error),
            ExitCode.USAGE,
            output_format,
            "extract",
            "invalid-extraction",
        )
    render(report, output_format)


@app.command(
    short_help="Reduce context while preserving a behavior.",
    epilog=("Example: ithrl shrink .ithrl/case\nResume:  ithrl shrink RESULT_DIRECTORY --resume"),
)
@command_boundary("shrink")
def shrink(
    source: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=False,
            readable=True,
            metavar="CASE_OR_RESULT",
            help="Case directory. With --resume, use a result or active run directory.",
        ),
    ],
    max_candidates: Annotated[
        int | None,
        typer.Option(
            "--max-candidates",
            min=1,
            max=MAX_CANDIDATE_RUNS,
            help=(
                "Maximum candidate tests across the active run and any resumed runs. "
                "Default: 100 for a new search; sampled resume preserves the saved limit. "
                "Deterministic resume defaults to 100 or twice the saved count, whichever "
                f"is larger, capped at {MAX_CANDIDATE_RUNS:,}."
            ),
        ),
    ] = None,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="Resume a saved search."),
    ] = False,
    calibrate_only: Annotated[
        bool,
        typer.Option(
            "--calibrate-only",
            help="Test and save the original context without searching for a smaller one.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Check the case and execution plan without running the experiment.",
        ),
    ] = False,
    acknowledge_model_execution: Annotated[
        bool,
        typer.Option(
            "--acknowledge-model-execution",
            help="Allow the selected native runner to send case context to its provider.",
        ),
    ] = False,
    original_workspace: Annotated[
        Path | None,
        typer.Option(
            "--original-workspace",
            metavar="DIRECTORY",
            help="Original workspace to protect during native execution.",
        ),
    ] = None,
    required_valid: Annotated[
        int | None,
        typer.Option(
            "--required-valid",
            min=1,
            max=MAX_CALIBRATION_ATTEMPTS,
            help="Number of valid baseline samples required for native calibration.",
        ),
    ] = None,
    minimum_matches: Annotated[
        int | None,
        typer.Option(
            "--minimum-matches",
            min=1,
            max=MAX_CALIBRATION_ATTEMPTS,
            help="Required matching baseline samples. Set with both other sample limits.",
        ),
    ] = None,
    max_attempts: Annotated[
        int | None,
        typer.Option(
            "--max-attempts",
            min=1,
            max=MAX_CALIBRATION_ATTEMPTS,
            help="Total calibration attempt limit, including operational failures.",
        ),
    ] = None,
    max_provider_calls: Annotated[
        int | None,
        typer.Option(
            "--max-provider-calls",
            min=1,
            help="Maximum total provider calls allowed for the native run.",
        ),
    ] = None,
    max_provider_calls_per_attempt: Annotated[
        int | None,
        typer.Option(
            "--max-provider-calls-per-attempt",
            min=1,
            max=MAX_PROVIDER_CALLS_PER_ATTEMPT,
            help=(
                "Hard provider-call limit per native attempt. Codex default: 16; "
                "Copilot requires 1. Resume preserves the saved limit. "
                "This budget does not guarantee turn completion."
            ),
        ),
    ] = None,
    max_wall_time: Annotated[
        int | None,
        typer.Option(
            "--max-wall-time",
            min=1,
            help="Total elapsed-time limit in seconds for a sampled run, including calibration.",
        ),
    ] = None,
    inter_attempt_delay: Annotated[
        int | None,
        typer.Option(
            "--inter-attempt-delay",
            min=0,
            max=86_400,
            metavar="SECONDS",
            help=(
                "Pause between attempts during sampled reduction. Default: 0; "
                "resume preserves the saved delay. Counts toward the overall wall-time limit."
            ),
        ),
    ] = None,
    experiment: Annotated[
        Path | None,
        typer.Option(
            "--experiment",
            exists=True,
            dir_okay=False,
            readable=True,
            metavar="TOML",
            help=(
                "Private sampled experiment TOML, including search and fresh confirmation "
                "samples (0600 on POSIX)."
            ),
        ),
    ] = None,
    attempt_timeout: Annotated[
        int | None,
        typer.Option(
            "--attempt-timeout",
            min=1,
            max=MAX_WALL_TIME_SECONDS,
            help="Per-attempt wall-time deadline in seconds. Native default: 300.",
        ),
    ] = None,
    max_input_tokens: Annotated[
        int | None,
        typer.Option(
            "--max-input-tokens",
            min=1,
            help="Hard per-attempt input-token cap; refused unless the runner can enforce it.",
        ),
    ] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format."),
    ] = OutputFormat.HUMAN,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", help="Show detailed sampled limits, assumptions and accounting."),
    ] = False,
    observation_store: Annotated[
        Path | None,
        typer.Option(
            "--observation-store",
            help="SQLite observation store. Default: platform user data directory.",
        ),
    ] = None,
    save_preflight: Annotated[
        Path | None,
        typer.Option(
            "--save-preflight",
            help="Export a private native preparation receipt; requires --dry-run and a new case run.",
        ),
    ] = None,
) -> None:
    """Search for a smaller context that preserves the selected behavior.

    In sampled runs, search selects a candidate. Only fresh confirmation
    against the original can establish preservation.

    Use --dry-run to inspect the plan. Native cases require explicit sampling
    settings, the original workspace and --acknowledge-model-execution. A native
    dry-run can start local harness probes but makes no provider requests.
    """

    active_state = RunStateFile.open(source)
    active_lock_held = resume and active_state.path.is_file()
    lock = active_state.acquire_lock() if active_lock_held else nullcontext()
    try:
        with lock:
            _shrink(
                source=source,
                max_candidates=max_candidates,
                resume=resume,
                calibrate_only=calibrate_only,
                dry_run=dry_run,
                output_format=output_format,
                observation_store=observation_store,
                active_lock_held=active_lock_held,
                acknowledge_model_execution=acknowledge_model_execution,
                original_workspace=original_workspace,
                required_valid=required_valid,
                minimum_matches=minimum_matches,
                max_attempts=max_attempts,
                max_provider_calls=max_provider_calls,
                max_provider_calls_per_attempt=max_provider_calls_per_attempt,
                attempt_timeout=attempt_timeout,
                max_input_tokens=max_input_tokens,
                max_wall_time=max_wall_time,
                inter_attempt_delay=inter_attempt_delay,
                experiment_path=experiment,
                verbose=verbose,
                save_preflight=save_preflight,
            )
    except RunStateBusyError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "run-in-use")
    except RunStateError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "invalid-input")


def _shrink(
    *,
    source: Path,
    max_candidates: int | None,
    resume: bool,
    calibrate_only: bool,
    dry_run: bool,
    output_format: OutputFormat,
    observation_store: Path | None,
    active_lock_held: bool,
    acknowledge_model_execution: bool = False,
    original_workspace: Path | None = None,
    required_valid: int | None = None,
    minimum_matches: int | None = None,
    max_attempts: int | None = None,
    max_provider_calls: int | None = None,
    max_provider_calls_per_attempt: int | None = None,
    attempt_timeout: int | None = None,
    max_input_tokens: int | None = None,
    max_wall_time: int | None = None,
    inter_attempt_delay: int | None = None,
    experiment_path: Path | None = None,
    verbose: bool = False,
    save_preflight: Path | None = None,
) -> None:
    from ithrl.cli.native import NativeSelectionError, native_selection
    from ithrl.cli.preparation import preparation_destination
    from ithrl.cli.sampled import handle_sampled_shrink
    from ithrl.cli.sampled_reduction import (
        SampledCommandLimits,
        handle_sampled_reduction,
        resume_sampled_shrink,
    )

    if save_preflight is not None:
        if not dry_run or resume:
            fail(
                "--save-preflight requires --dry-run on a new native case.",
                ExitCode.USAGE,
                output_format,
                "shrink",
                "invalid-options",
            )
        try:
            protected = (
                (source,)
                + ((original_workspace,) if original_workspace is not None else ())
                + reserved_native_paths(observation_store)
            )
            preparation_destination(save_preflight, protected=protected)
        except (CaseError, OSError, ValueError):
            fail(
                "Preflight receipt needs a new private path outside the case and original workspace.",
                ExitCode.USAGE,
                output_format,
                "shrink",
                "preflight-output-invalid",
            )
    if resume and (calibrate_only or dry_run):
        fail(
            "--resume cannot be combined with --calibrate-only or --dry-run",
            ExitCode.USAGE,
            output_format,
            "shrink",
            "invalid-options",
        )
    # Sampled resume restores frozen experiment and attempt limits; it must not
    # fall through to fresh case preparation and create a second run.
    if resume and (source / "cli-session.json").exists():
        if any(
            value is not None
            for value in (
                experiment_path,
                required_valid,
                minimum_matches,
                max_attempts,
                attempt_timeout,
                max_input_tokens,
            )
        ):
            fail_sampled(
                error_code="sampled-resume-mismatch",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                provider_call_accounting="not-started",
            )

        def select_saved(
            workspace: CaseWorkspace,
            evidence: CaseEvidence,
            session: SampledRunMetadata,
        ) -> NativeSelection:
            if (
                max_provider_calls_per_attempt is not None
                and max_provider_calls_per_attempt != session.resource_limits.max_provider_calls
            ):
                raise ValueError("saved per-attempt provider call limit cannot change")
            return native_selection(
                workspace,
                evidence,
                original_workspace=session.original_workspace,
                experiment=session.experiment,
                max_provider_calls_per_attempt=session.resource_limits.max_provider_calls,
                attempt_timeout_seconds=session.resource_limits.max_wall_time_seconds,
                max_input_tokens=session.resource_limits.max_input_tokens,
            )

        resume_sampled_shrink(
            source,
            select=select_saved,
            acknowledge_model_execution=acknowledge_model_execution,
            limits=SampledCommandLimits(
                max_provider_calls, max_wall_time, max_candidates, inter_attempt_delay
            ),
            original_workspace=original_workspace,
            observation_store=observation_store,
            output_format=output_format,
            verbose=verbose,
        )
        return
    native_attempted = False
    selected_experiment: SampledExperimentDefinition | None = None
    if experiment_path is not None:
        try:
            parsed = parse_experiment_toml(
                read_safe_text(
                    experiment_path,
                    max_bytes=1024 * 1024,
                    label="sampled experiment",
                )
            )
            if not isinstance(parsed, SampledExperimentDefinition):
                raise ValueError("sampled experiment required")
            selected_experiment = parsed
        except (CaseError, ExperimentFormatError, ValueError, OSError):
            fail_sampled(
                error_code="invalid-sampled-input",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                provider_call_accounting="not-started",
            )
    calibration: SampledCalibrationPhase | None = None
    counts = (required_valid, minimum_matches, max_attempts)
    if any(count is not None for count in counts):
        if required_valid is None or minimum_matches is None or max_attempts is None:
            fail_sampled(
                error_code="calibration-settings-required",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                harness_started=False,
                provider_call_accounting="not-started",
            )
        try:
            calibration = SampledCalibrationPhase(
                required_valid=required_valid,
                minimum_matches=minimum_matches,
                max_attempts=max_attempts,
            )
        except ValueError:
            fail_sampled(
                error_code="calibration-settings-invalid",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                harness_started=False,
                provider_call_accounting="not-started",
            )

    def select_native(workspace: CaseWorkspace, evidence: CaseEvidence) -> NativeSelection:
        nonlocal native_attempted
        native_attempted = True
        if resume:
            raise NativeSelectionError(
                "sampled-resume-mismatch", "resume requires a saved sampled session"
            )
        persisted = selected_experiment or parse_experiment_toml(evidence.default_experiment)
        if not (dry_run or calibrate_only) and (
            not isinstance(persisted, SampledExperimentDefinition) or persisted.reduction is None
        ):
            raise NativeSelectionError(
                "sampled-reduction-plan-required", "explicit reduction samples are required"
            )
        if dry_run and calibrate_only:
            raise NativeSelectionError("invalid-options", "choose dry-run or calibration-only")
        return native_selection(
            workspace,
            evidence,
            original_workspace=original_workspace,
            experiment=selected_experiment,
            calibration=calibration,
            max_provider_calls=max_provider_calls,
            max_provider_calls_per_attempt=max_provider_calls_per_attempt,
            attempt_timeout_seconds=attempt_timeout,
            max_input_tokens=max_input_tokens,
        )

    try:
        (
            workspace,
            evidence,
            prepared,
            previous,
            checkpoint,
            run_state,
            candidate_limit,
        ) = prepare_shrink(
            source=source,
            resume=resume,
            max_candidates=max_candidates,
            native_selection_factory=select_native,
        )
    except NativeSelectionError as error:
        fail_sampled(
            error_code=error.code,
            code=ExitCode.UNSUPPORTED,
            output_format=output_format,
            status="refused",
            harness_started=error.harness_started,
            provider_call_accounting="not-started",
            probe_stage=error.probe_stage,
            probe_exit_code=error.probe_exit_code,
            probe_reason=error.probe_reason,
            diagnostic_path=str(error.diagnostic_path)
            if error.diagnostic_path is not None
            else None,
        )
    except (
        CaseError,
        ExperimentFormatError,
        ResultSnapshotError,
        ResumeMismatchError,
        RunStateError,
    ) as error:
        if native_attempted:
            fail_sampled(
                error_code="invalid-sampled-input",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                harness_started=True,
                provider_call_accounting="not-started",
            )
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "invalid-input")
    except (OraclePrerequisiteError, PreflightRefusedError) as error:
        if native_attempted:
            issue_code = (
                error.report.issues[0].code
                if isinstance(error, PreflightRefusedError) and error.report.issues
                else "oracle-prerequisite"
            )
            fail_sampled(
                error_code=issue_code,
                code=ExitCode.UNSUPPORTED,
                output_format=output_format,
                status="refused",
                harness_started=True,
                provider_call_accounting="not-started",
            )
        fail(str(error), ExitCode.UNSUPPORTED, output_format, "shrink", "unsupported")
    except KeyboardInterrupt:
        if native_attempted:
            fail_sampled(
                error_code="native-selection-interrupted",
                code=ExitCode.CANCELLED,
                output_format=output_format,
                status="interrupted",
                harness_started=None,
                provider_call_accounting="not-started",
            )
        raise
    except Exception:
        if native_attempted:
            fail_sampled(
                error_code="native-selection-internal",
                code=ExitCode.INTERNAL,
                output_format=output_format,
                status="refused",
                harness_started=None,
                provider_call_accounting="not-started",
            )
        raise

    if isinstance(prepared.experiment, SampledExperimentDefinition):
        if prepared.experiment.reduction is not None and not calibrate_only:
            handle_sampled_reduction(
                workspace=workspace,
                evidence=evidence,
                prepared=prepared,
                dry_run=dry_run,
                acknowledge_model_execution=acknowledge_model_execution,
                original_workspace=original_workspace,
                observation_store=observation_store,
                limits=SampledCommandLimits(
                    max_provider_calls, max_wall_time, max_candidates, inter_attempt_delay
                ),
                experiment_path=experiment_path,
                output_format=output_format,
                verbose=verbose,
                save_preflight=save_preflight,
            )
            return
        if max_candidates is not None:
            fail_sampled(
                error_code="sampled-search-unavailable",
                code=ExitCode.USAGE,
                output_format=output_format,
                status="refused",
                harness_started=True,
                provider_call_accounting="not-started",
            )
        handle_sampled_shrink(
            workspace=workspace,
            evidence=evidence,
            prepared=prepared,
            dry_run=dry_run,
            calibrate_only=calibrate_only,
            acknowledge_model_execution=acknowledge_model_execution,
            original_workspace=original_workspace,
            observation_store=observation_store,
            output_format=output_format,
            max_wall_time_seconds=max_wall_time,
            inter_attempt_delay_seconds=inter_attempt_delay or 0,
            experiment_path=experiment_path,
            save_preflight=save_preflight,
        )
        return

    if (
        acknowledge_model_execution
        or original_workspace is not None
        or calibration is not None
        or max_provider_calls is not None
        or max_provider_calls_per_attempt is not None
        or attempt_timeout is not None
        or max_input_tokens is not None
        or max_wall_time is not None
        or inter_attempt_delay is not None
        or experiment_path is not None
        or verbose
        or save_preflight is not None
    ):
        fail(
            "native calibration options require a native case",
            ExitCode.USAGE,
            output_format,
            "shrink",
            "invalid-options",
        )

    if dry_run:
        _render_dry_run(
            workspace=workspace,
            evidence=evidence,
            prepared=prepared,
            candidate_limit=candidate_limit,
            observation_store=observation_store,
            output_format=output_format,
        )
        return

    try:
        observations = _open_observation_session(
            requested_path=observation_store,
            run_state=run_state,
            previous=previous,
            prepared=prepared,
            output_format=output_format,
        )
    except CaseError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "unsafe-data-path")

    initial_checkpoint = checkpoint or ReductionCheckpoint(
        case_digest=prepared.identity.case_digest,
        experiment_digest=prepared.identity.experiment_digest,
        runner_fingerprint=prepared.identity.runner_fingerprint,
        execution_plan_digest=prepared.identity.execution_plan_digest,
        target_digest=prepared.identity.target_digest,
        removed_context_ids=(),
        trials=(),
        candidate_runs_used=0,
    )

    def persist_checkpoint(saved: ReductionCheckpoint) -> None:
        if run_state is None:
            raise RuntimeError("run state is unavailable")
        run_state.save_checkpoint(saved)
        if saved.final_sweep_complete:
            print_plain(
                error_console,
                f"Search complete: {saved.candidate_runs_used} candidates tested",
            )
        elif saved.candidate_runs_used == 1 or saved.candidate_runs_used % 10 == 0:
            print_plain(
                error_console,
                f"Search progress: {saved.candidate_runs_used} candidates tested",
            )

    reducer = DeterministicReducer(
        runner=prepared.runner,
        target=prepared.experiment.target,
        execution_plan=prepared.execution_plan,
        safety_policy=prepared.safety_policy,
        resource_limits=prepared.resource_limits,
        identity=prepared.identity,
        observation_store=observations.store,
        max_candidate_runs=candidate_limit,
        resume=checkpoint,
        on_checkpoint=persist_checkpoint,
    )
    try:
        asyncio.run(reducer.validate_resume(evidence))
    except ResumeMismatchError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "resume-mismatch")
    except ObservationStoreError as error:
        fail(
            str(error),
            ExitCode.INTERNAL,
            output_format,
            "shrink",
            "observation-store-error",
        )

    if run_state is None:
        run_state = RunStateFile.create(
            case_root=workspace.root,
            run_id=f"run-{uuid4().hex}",
            observation_store=observations.path,
            checkpoint=initial_checkpoint,
        )
    run_lock = nullcontext() if active_lock_held else run_state.acquire_lock()
    with run_lock:
        _finish_shrink(
            workspace=workspace,
            evidence=evidence,
            prepared=prepared,
            previous=previous,
            reducer=reducer,
            run_state=run_state,
            store=observations.store,
            calibrate_only=calibrate_only,
            candidate_limit=candidate_limit,
            continuation_store_path=observations.continuation_path,
            output_format=output_format,
        )


def _render_dry_run(
    *,
    workspace: CaseWorkspace,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    candidate_limit: int,
    observation_store: Path | None,
    output_format: OutputFormat,
) -> None:
    next_arguments = [
        "ithrl",
        "shrink",
        str(workspace.root.absolute()),
        "--max-candidates",
        str(candidate_limit),
    ]
    if observation_store is not None:
        next_arguments.extend(("--observation-store", str(observation_store.absolute())))
    next_command, next_command_shell = shell_command(tuple(next_arguments))
    render(
        CommandOutput(
            command="shrink",
            status="ready",
            case_path=str(workspace.root.absolute()),
            case_digest=evidence.digest,
            original_context_count=len(evidence.context.nodes),
            retained_context_count=len(evidence.context.nodes),
            max_candidate_runs=candidate_limit,
            execution_plan_digest=prepared.execution_plan.digest,
            runner_type=prepared.execution_plan.capability.runner_type,
            runner_version=prepared.execution_plan.capability.runner_version,
            target_type=prepared.execution_plan.target_type,
            protected_context_ids=prepared.experiment.oracle.protected_context_ids,
            next_action="Run the experiment when ready.",
            next_command=next_command,
            next_command_shell=next_command_shell,
        ),
        output_format,
    )


def _open_observation_session(
    *,
    requested_path: Path | None,
    run_state: RunStateFile | None,
    previous: ResultSnapshot | None,
    prepared: PreparedExperiment,
    output_format: OutputFormat,
) -> _ObservationSession:
    default_path = (user_data_path("ithrl", ensure_exists=False) / "observations.sqlite").absolute()
    requested_path = requested_path.absolute() if requested_path is not None else None
    if run_state is not None:
        path = Path(run_state.load().observation_store)
        if requested_path is not None and requested_path != path:
            fail(
                "--observation-store does not match the store saved by the active run",
                ExitCode.USAGE,
                output_format,
                "shrink",
                "resume-mismatch",
            )
    elif requested_path is not None:
        path = requested_path
    else:
        path = private_data_root() / "observations.sqlite"

    store = ObservationStore(path)
    try:
        store.initialize()
        if previous is not None:
            validate_phase_observations(previous, prepared, store)
    except ResumeMismatchError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "resume-mismatch")
    except ObservationStoreError as error:
        fail(
            str(error),
            ExitCode.INTERNAL,
            output_format,
            "shrink",
            "observation-store-error",
        )
    return _ObservationSession(
        store=store,
        path=path,
        continuation_path=None if path == default_path else path,
    )


def _finish_shrink(
    *,
    workspace: CaseWorkspace,
    evidence: CaseEvidence,
    prepared: PreparedExperiment,
    previous: ResultSnapshot | None,
    reducer: DeterministicReducer,
    run_state: RunStateFile,
    store: ObservationStore,
    calibrate_only: bool,
    candidate_limit: int,
    continuation_store_path: Path | None,
    output_format: OutputFormat,
) -> None:
    print_plain(error_console, f"Run state: {run_state.path.parent}", soft_wrap=True)
    try:
        phases = run_phases(
            evidence=evidence,
            prepared=prepared,
            store=store,
            reducer=reducer,
            calibrate_only=calibrate_only,
            progress=lambda message: print_plain(error_console, message),
        )
    except ResumeMismatchError as error:
        fail(str(error), ExitCode.USAGE, output_format, "shrink", "resume-mismatch")
    except ObservationStoreError as error:
        fail(
            str(error),
            ExitCode.INTERNAL,
            output_format,
            "shrink",
            "observation-store-error",
        )

    recorded_observations = tuple(
        observation
        for observation in store.list_for_experiment(prepared.experiment.digest)
        if observation.identity == prepared.identity
    )
    outcome = save_outcome(
        workspace=workspace,
        evidence=evidence,
        prepared=prepared,
        reducer=reducer,
        previous=previous,
        phases=phases,
        calibrate_only=calibrate_only,
        max_candidates=candidate_limit,
        observation_store_path=continuation_store_path,
        observations=recorded_observations,
        run_state=run_state,
    )
    if phases.operational_error is not None:
        print_plain(error_console, phases.operational_error)
    render(outcome.report, output_format)
    if outcome.exit_code is not ExitCode.SUCCESS:
        raise typer.Exit(outcome.exit_code)


if __name__ == "__main__":
    app()
