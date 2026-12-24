"""Select one exact native runner and resolve its sampled experiment.

The local selection convention is the executable on PATH, the current Python
executable, and CODEX_HOME or COPILOT_HOME when set (otherwise ~/.codex or
~/.copilot). No missing provider identity or authentication source is inferred
from case content. Detection uses local structural probes only; provider requests
require separately acknowledged execution.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import mkdtemp
from typing import Literal

from platformdirs import user_data_path

from ithrl.case import CaseError, CaseEvidence, CaseWorkspace
from ithrl.case.filesystem import (
    atomic_write_bytes,
    prepare_private_directory,
    reject_symlink_components,
)
from ithrl.cli.output import error_console, print_plain
from ithrl.cli.paths import native_storage_paths, private_data_root
from ithrl.execution import (
    MAX_PROVIDER_CALLS_PER_ATTEMPT,
    PreflightIssue,
    ResourceLimits,
    SafetyPolicy,
    calibration_budget_bounds,
)
from ithrl.experiment import (
    AnyExperimentDefinition,
    CodexReplayConfig,
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledExperimentDefinition,
    UnavailableRunnerConfig,
    parse_experiment_toml,
)
from ithrl.runner import RunnerRegistry
from ithrl.runner.codex import (
    CodexRunner,
    CodexRuntime,
    detect_codex_capability,
    resolve_codex_configuration,
)
from ithrl.runner.codex.capability import CodexCapabilityError
from ithrl.runner.codex.configuration import CodexConfigurationError
from ithrl.runner.codex.isolation import CodexIsolationError
from ithrl.runner.contracts import Runner
from ithrl.runner.copilot import (
    CopilotRunner,
    CopilotRuntime,
    detect_copilot_capability,
    resolve_copilot_configuration,
)
from ithrl.runner.copilot.capability import CopilotCapabilityError
from ithrl.runner.copilot.configuration import CopilotConfigurationError
from ithrl.runner.copilot.isolation import (
    DEFAULT_DISPOSABLE_STATE_BYTES as COPILOT_DISPOSABLE_STATE_BYTES,
)
from ithrl.runner.copilot.isolation import CopilotIsolationError
from ithrl.runner.copilot.policy import PROVIDER as COPILOT_PROVIDER
from ithrl.runner.copilot.policy import CopilotTarget
from ithrl.runner.runtime import NativeOutputStoreError, ProtectedPath

_MAX_WALL_TIME_SECONDS = 300
_MAX_NATIVE_OUTPUT_BYTES = 8 * 1024 * 1024
_MAX_DISPOSABLE_STATE_BYTES = 64 * 1024 * 1024
_MAX_DISPOSABLE_STATE_ENTRIES = 10_000


def native_resource_limits(
    harness: str,
    *,
    max_provider_calls: int,
    attempt_timeout_seconds: int = _MAX_WALL_TIME_SECONDS,
    max_input_tokens: int | None = None,
) -> ResourceLimits:
    """Resolve native CLI bounds without detection, authentication or filesystem work."""

    if harness not in {"codex", "copilot"}:
        raise ValueError("unsupported native harness")
    return ResourceLimits(
        max_provider_calls=max_provider_calls,
        max_input_tokens=max_input_tokens,
        max_wall_time_seconds=attempt_timeout_seconds,
        max_native_output_bytes=_MAX_NATIVE_OUTPUT_BYTES,
        max_disposable_state_bytes=(
            COPILOT_DISPOSABLE_STATE_BYTES if harness == "copilot" else _MAX_DISPOSABLE_STATE_BYTES
        ),
        max_disposable_state_entries=_MAX_DISPOSABLE_STATE_ENTRIES,
    )


class NativeSelectionError(RuntimeError):
    """Content-safe refusal before a native runner attempt begins."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        harness_started: bool | None = False,
        probe_stage: str | None = None,
        probe_exit_code: int | None = None,
        probe_reason: str | None = None,
        diagnostic_path: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.harness_started = harness_started
        self.probe_stage = probe_stage
        self.probe_exit_code = probe_exit_code
        self.probe_reason = probe_reason
        self.diagnostic_path = diagnostic_path


@dataclass(frozen=True, slots=True)
class NativeSelection:
    """One exact registry entry and the bounds used to resolve its plan."""

    registry: RunnerRegistry
    safety_policy: SafetyPolicy
    resource_limits: ResourceLimits
    experiment: SampledExperimentDefinition = field(repr=False)


def native_selection(
    workspace: CaseWorkspace,
    evidence: CaseEvidence,
    *,
    original_workspace: Path | None,
    experiment: AnyExperimentDefinition | None = None,
    calibration: SampledCalibrationPhase | None = None,
    max_provider_calls: int | None = None,
    max_provider_calls_per_attempt: int | None = None,
    attempt_timeout_seconds: int | None = None,
    max_input_tokens: int | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    provider: str | None = None,
) -> NativeSelection:
    """Detect a native runner and bind it to the case, execution settings and limits.

    May start local harness probes and inspect authentication, but sends no model
    requests. Returns a registry restricted to the resolved runner configuration
    and case identity; a persisted capability digest must match current detection.
    """

    if max_provider_calls_per_attempt is not None and (
        type(max_provider_calls_per_attempt) is not int
        or not 1 <= max_provider_calls_per_attempt <= MAX_PROVIDER_CALLS_PER_ATTEMPT
    ):
        raise NativeSelectionError(
            "invalid-provider-call-limit",
            "per-attempt provider call limit must be between 1 and 16",
        )
    persisted = (
        experiment if experiment is not None else parse_experiment_toml(evidence.default_experiment)
    )
    if isinstance(persisted, SampledExperimentDefinition) and isinstance(
        persisted.runner, NativeRunnerConfig
    ):
        harness = persisted.runner.type
        required_digest = persisted.runner.required_capability_digest
        phase = calibration or persisted.calibration
    elif isinstance(persisted.runner, UnavailableRunnerConfig):
        harness = persisted.runner.harness
        required_digest = None
        if calibration is None:
            raise NativeSelectionError(
                "calibration-settings-required", "explicit calibration sample settings are required"
            )
        phase = calibration
    else:
        raise NativeSelectionError(
            "sampled-experiment-required", "native selection requires a sampled experiment"
        )
    if harness not in ("codex", "copilot"):
        raise NativeSelectionError("unsupported-harness", "native harness is unsupported")
    saved_provider = (
        persisted.runner.provider if isinstance(persisted.runner, NativeRunnerConfig) else None
    )
    if provider is not None and saved_provider is not None and provider != saved_provider:
        raise NativeSelectionError("provider-mismatch", "provider does not match the experiment")
    selected_provider = provider if provider is not None else saved_provider
    effective_provider = selected_provider or evidence.manifest.provider
    saved_model = (
        persisted.runner.model if isinstance(persisted.runner, NativeRunnerConfig) else None
    )
    if model is not None and saved_model is not None and model != saved_model:
        raise NativeSelectionError("model-mismatch", "model does not match the experiment")
    selected_model = model if model is not None else saved_model
    saved_effort = (
        persisted.runner.reasoning_effort
        if isinstance(persisted.runner, NativeRunnerConfig)
        else None
    )
    if (
        reasoning_effort is not None
        and saved_effort is not None
        and reasoning_effort != saved_effort
    ):
        raise NativeSelectionError(
            "reasoning-effort-mismatch", "reasoning effort does not match the experiment"
        )
    selected_effort = reasoning_effort if reasoning_effort is not None else saved_effort
    selected_replay = None
    if harness == "codex" and (
        (selected_model is not None and selected_model != evidence.manifest.model_requested)
        or effective_provider != evidence.manifest.provider
    ):
        if effective_provider is None:
            raise NativeSelectionError(
                "provider-unavailable", "captured Codex provider identity is unavailable"
            )
        effective_model = selected_model or evidence.manifest.model_requested
        if effective_model is None:
            raise NativeSelectionError("model-unavailable", "Codex model identity is unavailable")
        selected_replay = CodexReplayConfig(provider=effective_provider, model=effective_model)
    if harness == "copilot" and max_provider_calls_per_attempt not in (None, 1):
        raise NativeSelectionError(
            "unsupported-provider-call-limit",
            "Copilot requires a per-attempt provider call limit of 1",
        )
    native_type: Literal["codex", "copilot"] = "codex" if harness == "codex" else "copilot"
    if evidence.manifest.harness != harness:
        raise NativeSelectionError(
            "runner-evidence-mismatch", "native runner does not match the captured harness"
        )
    if not evidence.source_artifacts:
        raise NativeSelectionError(
            "source-evidence-unavailable", "native selection requires saved source evidence"
        )
    if harness == "copilot" and effective_provider not in (None, COPILOT_PROVIDER):
        raise NativeSelectionError("unsupported-provider", "Copilot requires its managed provider")

    protected_workspace = _original_workspace(original_workspace)
    sources = (ProtectedPath("case-evidence", workspace.root),)
    workspaces = (ProtectedPath("original-workspace", protected_workspace),)
    state_parent, output_root = _storage_paths(workspace, protected_workspace)

    if harness == "codex":
        runner = _codex_runner(
            required_digest,
            evidence,
            persisted.target.type,
            codex_replay=selected_replay,
            max_provider_calls_per_attempt=max_provider_calls_per_attempt,
            state_parent=state_parent,
            output_root=output_root,
            sources=sources,
            workspaces=workspaces,
        )
    else:
        runner = _copilot_runner(
            required_digest,
            persisted.target.type,
            state_parent=state_parent,
            output_root=output_root,
            sources=sources,
            workspaces=workspaces,
        )

    capability = runner.capability_profile
    config = NativeRunnerConfig(
        type=native_type,
        required_capability_digest=capability.digest,
        model=selected_model,
        reasoning_effort=selected_effort,
        provider=selected_provider,
    )
    if isinstance(persisted, SampledExperimentDefinition):
        resolved_experiment = persisted.model_copy(update={"runner": config, "calibration": phase})
    else:
        resolved_experiment = SampledExperimentDefinition(
            schema_version=1,
            target=persisted.target,
            oracle=persisted.oracle,
            runner=config,
            calibration=phase,
        )
    if capability.provider is None or capability.endpoint is None:
        raise NativeSelectionError(
            "provider-destination-unavailable",
            "native provider destination is unavailable",
            harness_started=True,
        )
    policy = SafetyPolicy(
        provider_transport="allowed",
        allowed_provider=capability.provider,
        allowed_endpoint=capability.endpoint,
    )
    limits = native_resource_limits(
        harness,
        max_provider_calls=capability.provider_calls_per_attempt,
        max_input_tokens=max_input_tokens,
        attempt_timeout_seconds=(
            attempt_timeout_seconds
            if attempt_timeout_seconds is not None
            else _MAX_WALL_TIME_SECONDS
        ),
    )
    if max_input_tokens is not None and capability.input_token_limit_enforcement != "pre-dispatch":
        raise NativeSelectionError(
            "input-token-limit-unenforceable",
            "runner cannot enforce the requested input token cap",
            harness_started=True,
        )
    bounds = calibration_budget_bounds(phase, capability, limits)
    if max_provider_calls is not None and bounds.provider_calls > max_provider_calls:
        raise NativeSelectionError(
            "provider-call-limit-too-small",
            "calibration exceeds the requested provider call cap",
            harness_started=True,
        )

    def exact_runner(selected: object, selected_evidence: CaseEvidence) -> Runner | PreflightIssue:
        if selected != config or selected_evidence.digest != evidence.digest:
            return PreflightIssue(
                code="runner-evidence-mismatch",
                message="native runner does not match the selected case and experiment",
            )
        return runner

    return NativeSelection(
        registry=RunnerRegistry({harness: exact_runner}),
        safety_policy=policy,
        resource_limits=limits,
        experiment=resolved_experiment,
    )


def _codex_runner(
    required_capability_digest: str | None,
    evidence: CaseEvidence,
    target_type: str,
    *,
    codex_replay: CodexReplayConfig | None = None,
    max_provider_calls_per_attempt: int | None = None,
    state_parent: Path,
    output_root: Path,
    sources: tuple[ProtectedPath, ...],
    workspaces: tuple[ProtectedPath, ...],
) -> CodexRunner:
    if target_type != "final-response":
        raise NativeSelectionError(
            "unsupported-target", "Codex runner does not support the selected target"
        )
    provider_id = codex_replay.provider if codex_replay is not None else evidence.manifest.provider
    if provider_id is None:
        raise NativeSelectionError(
            "provider-unavailable", "captured Codex provider identity is unavailable"
        )
    codex = _executable("codex")
    bubblewrap = _executable("bwrap")
    python = Path(sys.executable)
    if not sys.executable:
        raise NativeSelectionError("runtime-unavailable", "native Python runtime is unavailable")
    try:
        runtime = CodexRuntime(codex=codex, bubblewrap=bubblewrap, python=python)
        home = _harness_home("CODEX_HOME", ".codex")
        configuration = resolve_codex_configuration(
            provider_id=provider_id,
            config_file=_optional_file(home / "config.toml"),
            auth_file=_optional_file(home / "auth.json"),
            environment=os.environ,
        )
    except CodexConfigurationError as error:
        raise NativeSelectionError(
            f"codex-{error.code.value}", "local Codex configuration cannot be reproduced"
        ) from error
    except (CodexIsolationError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "runtime-unavailable", "local Codex runtime is unavailable"
        ) from error

    print_plain(error_console, f"Codex authentication source: {configuration.authentication}.")

    try:
        profile = detect_codex_capability(
            runtime,
            configuration,
            max_provider_calls_per_attempt=(
                MAX_PROVIDER_CALLS_PER_ATTEMPT
                if max_provider_calls_per_attempt is None
                else max_provider_calls_per_attempt
            ),
        )
    except CodexCapabilityError as error:
        raise NativeSelectionError(
            f"codex-{error.code.value}",
            "local Codex capability cannot be established",
            harness_started=None,
        ) from error
    except (CodexIsolationError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "codex-probe-failed",
            "local Codex capability cannot be established",
            harness_started=None,
        ) from error
    if required_capability_digest is not None and profile.digest != required_capability_digest:
        raise NativeSelectionError(
            "capability-profile-mismatch",
            "local capability does not match the experiment",
            harness_started=True,
        )
    try:
        return CodexRunner(
            capability_profile=profile,
            runtime=runtime,
            configuration=configuration,
            codex_replay=codex_replay,
            state_parent=state_parent,
            output_root=output_root,
            source_paths=sources,
            workspace_paths=workspaces,
        )
    except (CodexIsolationError, NativeOutputStoreError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "runner-unavailable", "Codex runner cannot be prepared", harness_started=True
        ) from error


def _copilot_runner(
    required_capability_digest: str | None,
    target: str,
    *,
    state_parent: Path,
    output_root: Path,
    sources: tuple[ProtectedPath, ...],
    workspaces: tuple[ProtectedPath, ...],
) -> CopilotRunner:
    if target not in ("final-response", "shell-action"):
        raise NativeSelectionError(
            "unsupported-target", "Copilot runner does not support the selected target"
        )
    copilot_target: CopilotTarget = "shell-action" if target == "shell-action" else "final-response"
    copilot = _executable("copilot")
    bubblewrap = _executable("bwrap")
    try:
        runtime = CopilotRuntime(copilot=copilot, bubblewrap=bubblewrap)
        home = _harness_home("COPILOT_HOME", ".copilot")
        configuration = resolve_copilot_configuration(
            environment=os.environ,
            config_file=_optional_file(home / "config.json"),
        )
    except CopilotConfigurationError as error:
        raise NativeSelectionError(
            f"copilot-{error.code.value}", "local Copilot configuration cannot be reproduced"
        ) from error
    except (CopilotIsolationError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "runtime-unavailable", "local Copilot runtime is unavailable"
        ) from error

    authentication_source = {
        "managed-config": "saved Copilot credentials",
        "copilot-github-token": "environment variable COPILOT_GITHUB_TOKEN",
        "gh-token": "environment variable GH_TOKEN",
        "github-token": "environment variable GITHUB_TOKEN",
    }[configuration.authentication]
    print_plain(error_console, f"Copilot authentication source: {authentication_source}.")

    try:
        detected = detect_copilot_capability(runtime, configuration, target=copilot_target)
    except CopilotCapabilityError as error:
        raise NativeSelectionError(
            f"copilot-{error.code.value}",
            "local Copilot capability cannot be established",
            harness_started=None,
            probe_stage=error.probe_stage,
            probe_exit_code=error.probe_exit_code,
            probe_reason=str(error),
            diagnostic_path=_copilot_probe_diagnostic(error, output_root),
        ) from error
    except (CopilotIsolationError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "copilot-probe-failed",
            "local Copilot capability cannot be established",
            harness_started=None,
        ) from error
    if (
        required_capability_digest is not None
        and detected.profile.digest != required_capability_digest
    ):
        raise NativeSelectionError(
            "capability-profile-mismatch",
            "local capability does not match the experiment",
            harness_started=True,
        )
    try:
        return CopilotRunner(
            detected_capability=detected,
            state_parent=state_parent,
            output_root=output_root,
            source_paths=sources,
            workspace_paths=workspaces,
        )
    except (CopilotIsolationError, NativeOutputStoreError, OSError, ValueError) as error:
        raise NativeSelectionError(
            "runner-unavailable", "Copilot runner cannot be prepared", harness_started=True
        ) from error


def _copilot_probe_diagnostic(error: CopilotCapabilityError, output_root: Path) -> Path | None:
    """Keep bounded native output private without changing the original refusal."""

    try:
        parent = prepare_private_directory(output_root / "probe-diagnostics")
        directory = Path(mkdtemp(prefix="copilot-", dir=parent))
        destination = directory / "probe.json"
        document = {
            "stage": error.probe_stage,
            "exit_code": error.probe_exit_code,
            "reason": str(error),
            "stdout": error.stdout.decode("utf-8", errors="replace"),
            "stderr": error.stderr.decode("utf-8", errors="replace"),
            "state_limit": error.state_limit_details,
            "state_files": error.state_files,
        }
        atomic_write_bytes(destination, json.dumps(document, ensure_ascii=True).encode())
        return destination
    except (CaseError, OSError, ValueError):
        # Diagnostic storage is best-effort, never a reason to retry a native probe.
        return None


def _original_workspace(path: Path | None) -> Path:
    if path is None:
        raise NativeSelectionError(
            "original-workspace-required", "native execution requires --original-workspace"
        )
    try:
        if ".." in path.parts:
            raise ValueError
        reject_symlink_components(path)
        original = path.resolve(strict=True)
        if not original.is_dir():
            raise ValueError
    except (OSError, ValueError) as error:
        raise NativeSelectionError(
            "original-workspace-unavailable", "original workspace is unavailable or unsafe"
        ) from error
    return original


def _storage_paths(workspace: CaseWorkspace, original_workspace: Path) -> tuple[Path, Path]:
    root = user_data_path("ithrl", ensure_exists=False).absolute().resolve(strict=False)
    case = workspace.root.resolve(strict=False)
    # The cases directory is a sibling of native-attempts and native-output.
    # Keep the entire data root outside the original workspace.
    case_conflict = _paths_overlap(root, case) and root / "cases" not in case.parents
    if case_conflict or _paths_overlap(root, original_workspace):
        raise NativeSelectionError(
            "storage-overlap", "private runner storage overlaps protected state"
        )
    try:
        storage = native_storage_paths()
        for path in storage:
            reject_symlink_components(path)
        private_data_root()
    except (OSError, ValueError) as error:
        raise NativeSelectionError(
            "storage-unavailable", "private runner storage is unavailable"
        ) from error
    return storage


def _paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _executable(name: str) -> Path:
    selected = shutil.which(name)
    if selected is None:
        raise NativeSelectionError(
            "runtime-unavailable", "native runtime executable is unavailable"
        )
    return Path(selected)


def _harness_home(environment_name: str, default_name: str) -> Path:
    selected = os.environ.get(environment_name)
    if selected is not None and (not selected or not Path(selected).is_absolute()):
        raise NativeSelectionError(
            "configuration-home-invalid", "local harness configuration home is invalid"
        )
    home = Path(selected) if selected is not None else Path.home() / default_name
    try:
        reject_symlink_components(home)
    except ValueError as error:
        raise NativeSelectionError(
            "configuration-home-invalid", "local harness configuration home is invalid"
        ) from error
    return home


def _optional_file(path: Path) -> Path | None:
    return path if os.path.lexists(path) else None


__all__ = ["NativeSelection", "NativeSelectionError", "native_selection"]
