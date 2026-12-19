"""Offline comparison authoring, private publication and draft/profile verification."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import tomllib
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ithrl.case import CaseError, CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import (
    atomic_write,
    file_identity,
    file_signature,
    lstat_regular_file,
    prepare_target_path,
    read_safe_bytes,
    reject_symlink_components,
    rename_noreplace,
    validate_existing_root,
)
from ithrl.case.filesystem import sync_directory as _sync_directory
from ithrl.cli.comparison_session import ComparisonProfile
from ithrl.cli.output import (
    ExitCode,
    OutputFormat,
    command_boundary,
    console,
    fail,
    print_plain,
    shell_command,
)
from ithrl.cli.paths import reserved_native_paths
from ithrl.cli.preparation import PreparationDestinationError, preparation_destination
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.comparison.preparation import (
    ComparisonPreparationSettings,
    PreparedAblation,
    prepare_ablation,
)
from ithrl.comparison.results import validate_comparison_source
from ithrl.context import content_digest
from ithrl.experiment import (
    MAX_SAMPLING_FRESHNESS_SECONDS,
    AnyExperimentDefinition,
    SampledExperimentDefinition,
    parse_experiment_toml,
)
from ithrl.mutation import ContextSelection, TextMutation
from ithrl.path_safety import validate_directory_chain
from ithrl.preparation import NativePreparationReceipt, PreparationError
from ithrl.results.inspection import inspect_retained_result
from ithrl.results.validation import loads_json
from ithrl.text_sections import TextSectionRemoval
from ithrl.tool_output_text import ToolOutputTextSpanRemoval

MAX_PREPARATION_BYTES = 1024 * 1024
type _Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


# Typer renders min/max as inclusive in both --help and the generated reference.
def validate_alpha(value: float | None) -> float | None:
    if value is not None and not 0 < value < 1:
        raise typer.BadParameter("Must be strictly between 0 and 1.")
    return value


def validate_probability_change(value: float | None) -> float | None:
    if value is not None and not 0 <= value < 1:
        raise typer.BadParameter("Must be at least 0 and less than 1.")
    return value


class Baseline(StrEnum):
    ORIGINAL = "original"
    RETAINED = "retained"


class Objective(StrEnum):
    DEGRADATION = "degradation"
    REPAIR = "repair"


class ComparisonPreparationReport(BaseModel):
    """Private draft identities; this report grants no runtime or execution authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Literal[1] = 1
    kind: Literal["comparison-preparation"] = "comparison-preparation"
    status: Literal["structurally-prepared; native-admission-unchecked"] = (
        "structurally-prepared; native-admission-unchecked"
    )
    case_path: Path = Field(repr=False)
    original_workspace: Path = Field(repr=False)
    case_digest: _Digest
    input_experiment_digest: _Digest
    projected_experiment_digest: _Digest
    execution_plan_digest: _Digest
    capability_digest: _Digest
    configuration_digest: _Digest
    binding_digest: _Digest
    max_provider_calls_per_attempt: Annotated[int, Field(ge=0)]
    input_file_digests: dict[str, _Digest]
    generated_file_digests: dict[str, _Digest]
    provenance: dict[str, Any] = Field(repr=False)

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_schema_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("preparation schema must be integer 1")
        return value

    @model_validator(mode="after")
    def validate_paths_and_files(self) -> ComparisonPreparationReport:
        for path in (self.case_path, self.original_workspace):
            if not path.is_absolute() or ".." in path.parts or "\x00" in str(path):
                raise ValueError("preparation paths must be absolute without traversal")
        if set(self.generated_file_digests) != {"comparison.toml", "experiment.toml"}:
            raise ValueError("preparation must bind both generated configurations")
        if len(self.input_file_digests) > 64:
            raise ValueError("preparation input digest count exceeds its limit")
        return self


def _private_bytes(path: Path) -> bytes:
    validate_directory_chain(path.absolute().parent)
    metadata = lstat_regular_file(path, label="preparation input")
    if metadata.st_nlink != 1:
        raise PreparationError("preparation-input-unsafe")
    data = read_safe_bytes(path, max_bytes=MAX_PREPARATION_BYTES, label="preparation input")
    finished = lstat_regular_file(path, label="preparation input")
    if finished.st_nlink != 1 or file_signature(finished) != file_signature(metadata):
        raise PreparationError("preparation-input-unsafe")
    return data


def load_preparation_report(path: Path) -> ComparisonPreparationReport:
    """Read a bounded private draft and its exact generated file identities."""

    try:
        validate_existing_root(path.absolute().parent)
        report = ComparisonPreparationReport.model_validate_json(
            _checked_json(_private_bytes(path))
        )
        for name, digest in report.generated_file_digests.items():
            if hashlib.sha256(_private_bytes(path.parent / name)).hexdigest() != digest:
                raise PreparationError("preparation-generated-file-mismatch")
        return report
    except PreparationError:
        raise
    except (OSError, ValueError):
        raise PreparationError("preparation-report-invalid") from None


def validate_preparation_inputs(
    report: ComparisonPreparationReport,
    case_path: Path,
    configuration: ComparisonConfiguration,
    experiment: AnyExperimentDefinition,
    original_workspace: Path | None,
    max_provider_calls_per_attempt: int | None,
) -> None:
    """Refuse drift before current capability detection can start a harness."""

    if isinstance(experiment, SampledExperimentDefinition) and experiment.grading is not None:
        raise PreparationError("graded-comparison-preparation-unsupported")
    if (
        case_path.absolute() != report.case_path
        or original_workspace is None
        or original_workspace.absolute() != report.original_workspace
        or configuration.digest != report.configuration_digest
        or experiment.digest
        not in {report.input_experiment_digest, report.projected_experiment_digest}
        or max_provider_calls_per_attempt not in (None, report.max_provider_calls_per_attempt)
    ):
        raise PreparationError("preparation-input-mismatch")


def _checked_json(source: str | bytes) -> str:
    """Validate exact captured JSON before typed parsing can normalize its structure."""

    text = source.decode("utf-8") if isinstance(source, bytes) else source
    loads_json(text, label="private preparation input")
    return text


def validate_preparation_profile(
    path: Path,
    profile: ComparisonProfile,
    evidence: CaseEvidence,
    *,
    expected_report: ComparisonPreparationReport | None = None,
) -> None:
    """Bind a current profile to the exact private draft without running anything."""

    report = load_preparation_report(path)
    if expected_report is not None and report != expected_report:
        raise PreparationError("preparation-report-changed")
    validate_preparation_inputs(
        report,
        profile.case_path,
        profile.configuration,
        profile.experiment,
        profile.original_workspace,
        profile.execution_plan.resource_limits.max_provider_calls,
    )
    if (
        report.case_digest != evidence.digest
        or profile.execution_plan.case_digest != evidence.digest
        or profile.experiment.digest != report.projected_experiment_digest
        or profile.execution_plan.digest != report.execution_plan_digest
        or profile.execution_plan.capability.digest != report.capability_digest
        or profile.binding.digest != report.binding_digest
    ):
        raise PreparationError("preparation-profile-mismatch")
    try:
        validate_comparison_source(
            profile.binding, profile.execution_plan.inspection_metadata, evidence
        )
    except ValueError:
        raise PreparationError("preparation-profile-mismatch") from None


def _verified_workspace(path: Path, recorded: Path | None) -> Path:
    absolute = path.absolute()
    if ".." in absolute.parts or "\x00" in str(absolute):
        raise PreparationError("preparation-workspace-invalid")
    validate_directory_chain(absolute)
    reject_symlink_components(absolute)
    if not stat.S_ISDIR(absolute.lstat().st_mode) or absolute.resolve(strict=True) != absolute:
        raise PreparationError("preparation-workspace-invalid")
    if recorded is not None and recorded != absolute:
        raise PreparationError("preparation-workspace-mismatch")
    return absolute


def _contains_junction(path: Path) -> bool:
    return any(component.is_junction() for component in (path, *path.parents))


def _check_output(path: Path, *, protected: tuple[Path, ...], workspace: Path) -> Path:
    absolute = path.absolute()
    if _contains_junction(absolute):
        raise PreparationError("preparation-output-junction")
    if any(_contains_junction(item.absolute()) for item in protected):
        raise PreparationError("preparation-protected-junction")
    try:
        destination = preparation_destination(absolute, protected=protected)
    except PreparationDestinationError as error:
        raise PreparationError(error.code) from None
    # Windows short names can alias a protected tree without a junction or symlink.
    # Resolve both spellings using metadata only, including a missing output remainder.
    resolved_destination = destination.resolve(strict=False)
    resolved_protected = tuple(item.absolute().resolve(strict=False) for item in protected)
    try:
        preparation_destination(resolved_destination, protected=resolved_protected)
    except PreparationDestinationError as error:
        raise PreparationError(error.code) from None
    validate_directory_chain(destination.parent)
    workspace_identity = file_identity(workspace.lstat())
    # Metadata-only ancestry checks also refuse a directory alias of the supplied root.
    for ancestor in (destination.parent, *destination.parent.parents):
        if ancestor.exists() and file_identity(ancestor.lstat()) == workspace_identity:
            raise PreparationError("preparation-output-overlap")
    return destination


def _publish_directory_noreplace(staging: Path, destination: Path) -> None:
    """Atomically publish a complete directory while refusing every existing leaf."""

    try:
        rename_noreplace(staging, destination)
    except NotImplementedError:
        raise PreparationError("preparation-atomic-publication-unsupported") from None
    except FileExistsError:
        raise PreparationError("preparation-output-exists") from None


def _publish_bundle(
    destination: Path,
    files: dict[str, str],
    *,
    protected: tuple[Path, ...],
    workspace: Path,
) -> None:
    if os.name != "posix" or sys.platform != "linux":
        raise PreparationError("preparation-atomic-publication-unsupported")
    if any(len(value.encode("utf-8")) > MAX_PREPARATION_BYTES for value in files.values()):
        raise PreparationError("preparation-output-too-large")
    _check_output(destination, protected=protected, workspace=workspace)
    prepare_target_path(destination)
    parent_identity = file_identity(destination.parent.lstat())
    _check_output(destination, protected=protected, workspace=workspace)
    if file_identity(destination.parent.lstat()) != parent_identity:
        raise PreparationError("preparation-parent-changed")
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        staging.chmod(0o700)
        for name, content in files.items():
            atomic_write(staging / name, content)
        _sync_directory(staging)
        _check_output(destination, protected=protected, workspace=workspace)
        if file_identity(destination.parent.lstat()) != parent_identity:
            raise PreparationError("preparation-parent-changed")
        _publish_directory_noreplace(staging, destination)
        try:
            _sync_directory(destination.parent)
        except OSError:
            raise PreparationError("preparation-published-durability-unconfirmed") from None
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(f"{json.dumps(key)} = {_toml_value(item)}" for key, item in value.items())
            + " }"
        )
    raise PreparationError("preparation-serialization-invalid")


def _configuration_toml(configuration: ComparisonConfiguration) -> str:
    lines: list[str] = []

    def append_table(value: dict[str, Any], path: tuple[str, ...] = ()) -> None:
        if path:
            lines.extend(("", "[" + ".".join(json.dumps(part) for part in path) + "]"))
        for key, item in value.items():
            if not isinstance(item, dict):
                lines.append(f"{json.dumps(key)} = {_toml_value(item)}")
        for key, item in value.items():
            if isinstance(item, dict):
                append_table(item, (*path, key))

    append_table(configuration.model_dump(mode="json", exclude_none=True))
    source = "\n".join(lines) + "\n"
    if ComparisonConfiguration.from_toml(source) != configuration:
        raise PreparationError("preparation-serialization-invalid")
    return source


def _removal(
    evidence: CaseEvidence, records: list[str], sections: list[str], span: str | None
) -> ContextSelection:
    if sections and span is not None:
        raise PreparationError("preparation-removal-conflict")
    edits: list[TextSectionRemoval | ToolOutputTextSpanRemoval] = []
    if sections:
        grouped: dict[tuple[str, int], list[str]] = {}
        for selector in sections:
            context_id, index, section_id = selector.rsplit(":", 2)
            grouped.setdefault((context_id, int(index)), []).append(section_id)
        if len(grouped) != 1:
            raise PreparationError("preparation-multiple-text-fields")
        catalogs = {
            (item.context_id, item.content_index): item for item in evidence.text_sections()
        }
        for key, ids in grouped.items():
            catalog = catalogs.get(key)
            if catalog is None or len(ids) != len(set(ids)):
                raise PreparationError("preparation-section-invalid")
            edits.append(catalog.removal(tuple(ids)))
    if span is not None:
        field_id, start, end = span.rsplit(":", 2)
        edits.append(evidence.tool_output_text_removal(field_id, start=int(start), end=int(end)))
    if not records and not edits:
        raise PreparationError("preparation-removal-required")
    return ContextSelection(
        removed_context_ids=tuple(records), mutation=TextMutation(edits=tuple(edits))
    )


def _settings(
    source: str | None,
    *,
    timeout: int,
    values: dict[str, int | float | str | None],
) -> ComparisonPreparationSettings:
    raw: dict[str, Any] = {}
    if source is not None:
        try:
            raw = _validate_settings(
                tomllib.loads(source), "invalid-comparison-preparation-settings"
            ).model_dump(mode="json")
        except tomllib.TOMLDecodeError:
            raise PreparationError("invalid-comparison-preparation-settings") from None
    for name in ("objective", "minimum_effect", "seed", "freshness_seconds"):
        if values[name] is not None:
            raw[name] = values[name]
    for phase, name in (
        ("calibration", "calibration_samples"),
        ("confirmation", "confirmation_samples"),
    ):
        if values[name] is not None:
            target = {"required_valid": values[name], "max_attempts": values[name]}
            raw.setdefault(phase, {}).update(reference=target, candidate=target)
    for name in ("positive_minimum_matches", "negative_maximum_matches"):
        if values[name] is not None:
            raw.setdefault("calibration", {})[name] = values[name]
    if values["alpha"] is not None:
        raw.setdefault("confirmation", {})["alpha"] = values["alpha"]
    limits = raw.setdefault("limits", {})
    if "attempt_timeout_seconds" in limits and limits["attempt_timeout_seconds"] != timeout:
        raise PreparationError("preparation-attempt-timeout-mismatch")
    limits["attempt_timeout_seconds"] = timeout
    for name in ("max_provider_calls", "max_wall_time_seconds"):
        if values[name] is not None:
            limits[name] = values[name]
    return _validate_settings(raw, "preparation-settings-required-or-invalid")


# Only these developer-owned option names can enter a settings diagnostic. Pydantic
# locations may contain caller-authored keys, so never render them directly.
_SETTING_OPTIONS: dict[str, str | None] = {
    "objective": "--objective",
    "calibration.reference.required_valid": "--calibration-samples",
    "calibration.reference.max_attempts": "--calibration-samples",
    "calibration.candidate.required_valid": "--calibration-samples",
    "calibration.candidate.max_attempts": "--calibration-samples",
    "calibration.positive_minimum_matches": "--positive-minimum-matches",
    "calibration.negative_maximum_matches": "--negative-maximum-matches",
    "confirmation.reference.required_valid": "--confirmation-samples",
    "confirmation.reference.max_attempts": "--confirmation-samples",
    "confirmation.candidate.required_valid": "--confirmation-samples",
    "confirmation.candidate.max_attempts": "--confirmation-samples",
    "confirmation.alpha": "--alpha",
    "minimum_effect": "--minimum-effect",
    "seed": "--seed",
    "freshness_seconds": "--freshness",
    "limits.max_provider_calls": "--max-provider-calls",
    "limits.max_wall_time_seconds": "--max-wall-time",
    "limits.attempt_timeout_seconds": None,
}


class _SettingsRefusal(PreparationError):
    """Allowlisted missing identifiers, without validation messages or input values."""

    def __init__(self, code: str, missing_settings: tuple[str, ...]) -> None:
        super().__init__(code)
        self.missing_settings = missing_settings


def _validate_settings(raw: dict[str, Any], code: str) -> ComparisonPreparationSettings:
    try:
        return ComparisonPreparationSettings.model_validate_json(json.dumps(raw))
    except ValidationError as error:
        missing: set[str] = set()
        for issue in error.errors(include_input=False, include_context=False, include_url=False):
            if issue["type"] == "missing":
                location = ".".join(str(part) for part in issue["loc"])
                for name, option in _SETTING_OPTIONS.items():
                    if name == location or name.startswith(location + "."):
                        if code == "invalid-comparison-preparation-settings":
                            missing.add(name)
                        elif option is not None:
                            missing.add(option)
        raise _SettingsRefusal(code, tuple(sorted(missing))) from None
    except (TypeError, ValueError):
        raise PreparationError(code) from None


def _refusal_guidance(error: PreparationError) -> str:
    if isinstance(error, _SettingsRefusal) and error.missing_settings:
        if error.code == "invalid-comparison-preparation-settings":
            return (
                "Missing fields in --settings: "
                + ", ".join(error.missing_settings)
                + ". Complete the settings file before option overrides are applied, or omit --settings and supply all required statistical options."
            )
        return (
            "Missing settings: "
            + ", ".join(error.missing_settings)
            + ". Supply these options or their corresponding fields in --settings."
        )
    guidance = {
        "preparation-settings-required-or-invalid": "Check the statistical values supplied by explicit options or --settings; all sample counts, gates, alpha, effect, seed, freshness and budgets must be valid.",
        "invalid-comparison-preparation-settings": "Supply --settings with valid comparison-preparation TOML, including complete statistical settings and limits.",
        "recorded-experiment-mismatch": "Use --profile with an existing comparison profile, or supply --experiment with the exact saved resolved experiment that matches --preflight.",
        "preparation-oracle-mismatch": "Use --profile with an existing comparison profile, or supply --experiment with the exact saved resolved experiment that matches --preflight.",
        "retained-preservation-unproven": "Use a compatible retained result with complete eligible confirmation of preservation, or explicitly pass --proposal to prepare an unconfirmed baseline.",
        "retained-provider-call-bound-mismatch": "Use a retained result with internally consistent execution metadata and provider-call limits; proposal mode cannot accept inconsistent saved evidence.",
        "preparation-execution-input-conflict": "Supply exactly one of --profile or --preflight; use --experiment only with --preflight.",
        "preparation-retained-input-required": "For --baseline retained, supply exactly one of --result or --selection.",
        "preparation-baseline-conflict": "Use --baseline retained for --result, --selection or --proposal; omit them for --baseline original.",
        "preparation-removal-required": (
            "For --remove, use record IDs from CASE/context.jsonl. "
            "For --section, use ithrl inspect sections CASE. "
            "For --span, use ithrl inspect tool CASE to select a field and text range."
        ),
        "preparation-output-exists": "Choose a new absent --output directory; existing outputs are never replaced.",
        "preparation-output-overlap": "Choose an absent --output outside the case, original workspace, source inputs and native state.",
        "preparation-workspace-mismatch": "Supply --original-workspace with the independently verified workspace recorded by the source profile or receipt.",
        "preparation-attempt-timeout-mismatch": "Set limits.attempt_timeout_seconds in --settings to the recorded attempt timeout; preparation cannot change the execution profile.",
        "provider-call-budget": "Increase --max-provider-calls to cover all calibration and fresh confirmation attempts.",
        "wall-time-budget": "Increase --max-wall-time to cover all calibration and fresh confirmation attempts, with allowance for local overhead.",
        "sampling-freshness-too-small": "Increase --freshness to admit each complete calibration and confirmation block at the recorded attempt timeout and configured pacing.",
    }
    return guidance.get(
        error.code,
        "Check recorded evidence, original removal selectors, explicit settings and private paths; inspect the source inputs privately.",
    )


def _bundle(
    draft: PreparedAblation,
    *,
    case_path: Path,
    original_workspace: Path,
    input_digests: dict[str, str],
) -> tuple[dict[str, str], ComparisonPreparationReport]:
    experiment_toml = draft.experiment.to_toml()
    try:
        restored_experiment = parse_experiment_toml(experiment_toml)
    except ValueError:
        raise PreparationError("preparation-serialization-invalid") from None
    if restored_experiment != draft.experiment:
        raise PreparationError("preparation-serialization-invalid")
    files = {
        "comparison.toml": _configuration_toml(draft.configuration),
        "experiment.toml": experiment_toml,
    }
    report = ComparisonPreparationReport(
        case_path=case_path,
        original_workspace=original_workspace,
        case_digest=draft.execution_plan.case_digest,
        input_experiment_digest=draft.experiment.digest,
        projected_experiment_digest=draft.projected_experiment.digest,
        execution_plan_digest=draft.execution_plan.digest,
        capability_digest=draft.execution_plan.capability.digest,
        configuration_digest=draft.configuration.digest,
        binding_digest=draft.binding.digest,
        max_provider_calls_per_attempt=draft.execution_plan.resource_limits.max_provider_calls,
        input_file_digests=input_digests,
        generated_file_digests={
            name: hashlib.sha256(content.encode("utf-8")).hexdigest()
            for name, content in files.items()
        },
        provenance=draft.report,
    )
    files["ablation.json"] = report.model_dump_json(indent=2) + "\n"
    return files, report


@command_boundary("prepare")
def prepare_compare(
    case: Annotated[Path, typer.Argument(help="Immutable source case directory.")],
    output: Annotated[
        Path, typer.Option("--output", help="New private comparison bundle directory.")
    ],
    original_workspace: Annotated[
        Path,
        typer.Option(
            "--original-workspace", help="Independently verified protected workspace root."
        ),
    ],
    baseline: Annotated[Baseline, typer.Option("--baseline", help="Reference context to ablate.")],
    objective: Annotated[
        Objective | None,
        typer.Option(
            "--objective",
            help="Prespecified direction; defaults to degradation unless settings supply it.",
        ),
    ] = None,
    preflight: Annotated[
        Path | None, typer.Option("--preflight", help="Recorded native preparation receipt.")
    ] = None,
    profile: Annotated[
        Path | None,
        typer.Option(
            "--profile", help="Existing private comparison profile supplying execution facts."
        ),
    ] = None,
    experiment: Annotated[
        Path | None,
        typer.Option(
            "--experiment",
            help="Exact resolved experiment for the receipt. Omit only if the case default matches.",
        ),
    ] = None,
    result: Annotated[
        Path | None,
        typer.Option("--result", help="Published reduction directory for a retained baseline."),
    ] = None,
    selection: Annotated[
        Path | None,
        typer.Option(
            "--selection", help="Private explicit ContextSelection JSON; always a proposal."
        ),
    ] = None,
    proposal: Annotated[
        bool,
        typer.Option(
            "--proposal",
            help="Accept an unconfirmed or incompatible saved selection without preservation claims.",
        ),
    ] = False,
    remove: Annotated[
        list[str] | None,
        typer.Option("--remove", help="Original context ID to remove; repeat for more IDs."),
    ] = None,
    section: Annotated[
        list[str] | None,
        typer.Option(
            "--section",
            help="Original CONTEXT:INDEX:SECTION_ID to remove; repeat within one field.",
        ),
    ] = None,
    span: Annotated[
        str | None, typer.Option("--span", help="One original tool text FIELD_ID:START:END span.")
    ] = None,
    settings: Annotated[
        Path | None,
        typer.Option(
            "--settings",
            help="Optional reusable comparison preparation TOML; explicit options override it.",
        ),
    ] = None,
    calibration_samples: Annotated[
        int | None,
        typer.Option(
            "--calibration-samples",
            min=1,
            help="Valid calibration samples per arm, without replacement slots.",
        ),
    ] = None,
    confirmation_samples: Annotated[
        int | None,
        typer.Option(
            "--confirmation-samples",
            min=1,
            help="Fresh confirmation samples per arm, without replacement slots.",
        ),
    ] = None,
    positive_minimum_matches: Annotated[
        int | None,
        typer.Option(
            "--positive-minimum-matches",
            min=1,
            help="Minimum calibration matches: reference for degradation, candidate for repair.",
        ),
    ] = None,
    negative_maximum_matches: Annotated[
        int | None,
        typer.Option(
            "--negative-maximum-matches",
            min=0,
            help="Maximum calibration matches: candidate for degradation, reference for repair.",
        ),
    ] = None,
    alpha: Annotated[
        float | None,
        typer.Option(
            "--alpha",
            callback=validate_alpha,
            help="Error rate for the comparison. Must be strictly between 0 and 1.",
        ),
    ] = None,
    minimum_effect: Annotated[
        float | None,
        typer.Option(
            "--minimum-effect",
            callback=validate_probability_change,
            help="Required change in match probability (0 ≤ minimum effect < 1).",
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
            help="Freshness window in seconds per sampling block.",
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
            "--max-wall-time", min=1, help="Wall-time limit in seconds for the comparison."
        ),
    ] = None,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Human-readable or JSON output.")
    ] = OutputFormat.HUMAN,
) -> None:
    """Plan a removal from an original or retained context without starting a harness.

    Choose the baseline and removal. Supply a comparison profile or a preflight
    receipt. Set statistics and budgets directly or through --settings.
    The four arms allow at most 1,000 scheduled attempts in total.
    Native execution requires current preflight checks and separate approval.
    """

    try:
        if (preflight is None) == (profile is None) or (
            profile is not None and experiment is not None
        ):
            raise PreparationError("preparation-execution-input-conflict")
        if baseline is Baseline.ORIGINAL and (
            result is not None or selection is not None or proposal
        ):
            raise PreparationError("preparation-baseline-conflict")
        if baseline is Baseline.RETAINED and ((result is None) == (selection is None)):
            raise PreparationError("preparation-retained-input-required")
        workspace = CaseWorkspace.open(case.absolute())
        evidence = workspace.load()
        inputs: dict[str, tuple[Path, tuple[int, int, int, int, int], str]] = {}

        def read_input(name: str, path: Path) -> str:
            signature = file_signature(path.lstat())
            data = _private_bytes(path)
            if file_signature(path.lstat()) != signature:
                raise PreparationError("preparation-input-changed")
            inputs[name] = (path, signature, hashlib.sha256(data).hexdigest())
            return data.decode("utf-8")

        if profile is not None:
            # Capture the same bounded private bytes used for model validation.
            source_profile = ComparisonProfile.model_validate_json(
                _checked_json(read_input("profile", profile))
            )
            if source_profile.case_path != workspace.root.absolute():
                raise PreparationError("preparation-profile-case-mismatch")
            validate_comparison_source(
                source_profile.binding, source_profile.execution_plan.inspection_metadata, evidence
            )
            exact_experiment, source_plan = source_profile.experiment, source_profile.execution_plan
            recorded_workspace = source_profile.original_workspace
        else:
            if preflight is None:
                raise PreparationError("preparation-execution-input-required")
            receipt = NativePreparationReceipt.from_json(read_input("preflight", preflight))
            exact_experiment = parse_experiment_toml(
                read_input("experiment", experiment)
                if experiment is not None
                else evidence.default_experiment
            )
            if (
                content_digest(exact_experiment.oracle.model_dump(mode="json"))
                != receipt.oracle_digest
            ):
                raise PreparationError("preparation-oracle-mismatch")
            source_plan = receipt.source_plan
            recorded_workspace = Path(receipt.original_workspace)
        protected_workspace = _verified_workspace(original_workspace, recorded_workspace)
        policy = _settings(
            read_input("settings", settings) if settings is not None else None,
            timeout=source_plan.resource_limits.max_wall_time_seconds,
            values={
                "objective": objective.value if objective is not None else None,
                "calibration_samples": calibration_samples,
                "confirmation_samples": confirmation_samples,
                "positive_minimum_matches": positive_minimum_matches,
                "negative_maximum_matches": negative_maximum_matches,
                "alpha": alpha,
                "minimum_effect": minimum_effect,
                "seed": seed,
                "freshness_seconds": freshness,
                "max_provider_calls": max_provider_calls,
                "max_wall_time_seconds": max_wall_time,
            },
        )
        retained = inspect_retained_result(evidence, result) if result is not None else None
        explicit = (
            ContextSelection.model_validate_json(_checked_json(read_input("selection", selection)))
            if selection is not None
            else None
        )
        removal = _removal(evidence, remove or [], section or [], span)
        draft = prepare_ablation(
            evidence,
            exact_experiment,
            source_plan,
            policy,
            removal=removal,
            baseline=explicit,
            retained_result=retained,
            mode="proposal" if proposal or explicit is not None else "recorded-preserving",
        )
        input_digests = {name: value[2] for name, value in inputs.items()}
        if retained is not None:
            input_digests.update(
                {"result/" + name: digest for name, digest in retained.snapshot_file_digests}
            )
        files, report = _bundle(
            draft,
            case_path=workspace.root.absolute(),
            original_workspace=protected_workspace,
            input_digests=input_digests,
        )
        protected = (
            workspace.root,
            protected_workspace,
            *(value[0] for value in inputs.values()),
            *((result,) if result is not None else ()),
            *reserved_native_paths(),
        )
        destination = _check_output(output, protected=protected, workspace=protected_workspace)
        for path, signature, _ in inputs.values():
            if file_signature(path.lstat()) != signature:
                raise PreparationError("preparation-input-changed")
        _publish_bundle(destination, files, protected=protected, workspace=protected_workspace)
    except PreparationError as error:
        message = (
            "The complete comparison bundle was published, but its directory durability is unconfirmed. Inspect the existing --output privately and preserve it; do not retry at the same path."
            if error.code == "preparation-published-durability-unconfirmed"
            else f"Comparison preparation refused ({error.code}). {_refusal_guidance(error)}"
        )
        fail(
            message,
            ExitCode.USAGE,
            output_format,
            "prepare",
            error.code,
        )
    except ImportError:
        fail(
            "Comparison preparation requires ithrl[compare].",
            ExitCode.USAGE,
            output_format,
            "prepare",
            "comparison-extra-required",
        )
    except (CaseError, OSError, ValueError):
        fail(
            "Cannot prepare the comparison. Check private input formats, source bindings, removal selectors and an absent output outside protected state.",
            ExitCode.USAGE,
            output_format,
            "prepare",
            "comparison-preparation-invalid",
        )
    arguments = [
        "ithrl",
        "compare",
        str(workspace.root.absolute()),
        "--config",
        str(destination / "comparison.toml"),
        "--experiment",
        str(destination / "experiment.toml"),
        "--original-workspace",
        str(protected_workspace),
        "--preparation",
        str(destination / "ablation.json"),
    ]
    if source_plan.capability.runner_type == "fake":
        arguments.append("--dry-run")
    else:
        arguments += [
            "--max-provider-calls-per-attempt",
            str(report.max_provider_calls_per_attempt),
            "--detect-capabilities",
            "--profile",
            str(destination / "profile.json"),
        ]
    command, shell = shell_command(tuple(arguments))
    baseline_mode = draft.report["baseline_mode"]
    baseline_status = {
        "full-original": "original-context",
        "recorded-preserving": "recorded-preservation",
        "proposal": "unconfirmed-proposal",
    }[baseline_mode]
    common_omissions = set(draft.configuration.reference.removed_context_ids)
    requested_records = len(removal.removed_context_ids)
    effective_records = len(
        set(draft.configuration.candidate.removed_context_ids) - common_omissions
    )
    text_edits = len(removal.mutation.edits)
    summary = {
        "schema_version": 1,
        "kind": "comparison-preparation",
        "command": "prepare",
        "status": report.status,
        "output_path": str(destination),
        "case_digest": report.case_digest,
        "configuration_digest": report.configuration_digest,
        "binding_digest": report.binding_digest,
        "baseline_mode": baseline_mode,
        "baseline_status": baseline_status,
        "requested_whole_record_removal_count": requested_records,
        "effective_additional_whole_record_removal_count": effective_records,
        "common_whole_record_omission_count": len(common_omissions),
        "requested_text_edit_count": text_edits,
        "budget": asdict(draft.budget),
        "sample_credit": 0,
        "execution_authorized": False,
        "current_native_admission": "unchecked",
        "provider_calls": 0,
        "actions_executed": 0,
        "next_action": "Inspect the private bundle and verify the exact current profile before separately approved execution.",
        "next_command": command,
        "next_command_shell": shell,
    }
    if output_format is OutputFormat.JSON:
        typer.echo(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    else:
        print_plain(console, "Private comparison bundle prepared")
        print_plain(console, f"  output: {destination}")
        print_plain(console, f"  baseline: {baseline_mode} ({baseline_status})")
        print_plain(
            console,
            f"  additional whole-record removals: {requested_records} requested, {effective_records} effective after dependency closure",
        )
        print_plain(console, f"  common whole-record omissions: {len(common_omissions)}")
        print_plain(console, f"  requested text edits: {text_edits}")
        print_plain(
            console,
            f"  prospective budget: {draft.budget.planned_attempts} attempts, {draft.budget.planned_provider_calls} provider calls, {draft.budget.planned_wall_time_seconds} seconds including pacing; local overhead is additional",
        )
        print_plain(console, "  historical sample credit: 0; execution authorized: false")
        print_plain(console, "  current native admission: unchecked")
        print_plain(console, summary["next_action"])
        if command.isprintable():
            print_plain(console, f"  Command ({shell}): {command}", soft_wrap=True)
        else:
            print_plain(
                console,
                f"  next_command (JSON string; decode before running in {shell}): {json.dumps(command, ensure_ascii=True)}",
                soft_wrap=True,
            )
        print_plain(console, "No harness probes, provider calls or actions were executed.")
