"""Provider-free binding of alternative discovery to recorded execution facts."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from ithrl.alternatives.contracts import (
    MAX_ALTERNATIVES_BYTES,
    AlternativesConfiguration,
    AlternativesError,
    AlternativesProfile,
)
from ithrl.alternatives.inference import validate_preservation_parameters
from ithrl.case import CaseEvidence
from ithrl.case.filesystem import (
    file_signature,
    lstat_regular_file,
    read_safe_text,
    reject_symlink_components,
)
from ithrl.execution import ResolvedExecutionPlan, resolve_execution_plan
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.experiment import AnyExperimentDefinition, SampledExperimentDefinition
from ithrl.extraction import validate_experiment_target, validate_extracted_case
from ithrl.results.validation import loads_json
from ithrl.runner import prepare_candidate
from ithrl.workflow import OraclePrerequisiteError, validate_oracle_prerequisites


@dataclass(frozen=True, slots=True)
class PreparedAlternatives:
    """Conservative prospective family cost computed solely from recorded facts."""

    cost: SamplingAttemptCost
    maximum_attempts: int
    maximum_provider_calls: int
    maximum_runner_seconds: int
    maximum_pacing_seconds: int = 0


def recorded_alternatives_cost(profile: AlternativesProfile) -> PreparedAlternatives:
    """Refuse impossible recorded caps without constructing or detecting a runner."""

    config = profile.configuration
    validate_preservation_parameters(alpha=config.alpha, margin=config.margin, k_max=config.k_max)
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    attempts = config.maximum_attempts
    if len(profile.model_dump_json().encode()) * 4 + attempts * 65536 > MAX_ALTERNATIVES_BYTES:
        raise AlternativesError("alternatives-evidence-capacity")
    calls = attempts * cost.provider_calls
    seconds = attempts * cost.runner_seconds
    pauses = max(0, attempts - 1) * config.limits.inter_attempt_delay_seconds
    if calls > config.limits.max_provider_calls:
        raise AlternativesError("alternatives-provider-budget-insufficient")
    if seconds + pauses > config.limits.max_wall_time_seconds:
        raise AlternativesError("alternatives-time-budget-insufficient")
    confirmation_attempts = config.k_max * (config.original_samples + config.candidate_samples)
    longest_block = max(6, confirmation_attempts)
    required_freshness = longest_block * (
        cost.runner_seconds + config.limits.inter_attempt_delay_seconds
    )
    if required_freshness >= config.freshness_seconds:
        raise AlternativesError("alternatives-confirmation-freshness-insufficient")
    return PreparedAlternatives(cost, attempts, calls, seconds, pauses)


def read_private_input(path: Path) -> str:
    """Capture one bounded, single-link private file without exposing its contents."""

    try:
        reject_symlink_components(path.absolute())
        before = lstat_regular_file(path, label="alternative input")
        if before.st_nlink != 1 or (os.name == "posix" and stat.S_IMODE(before.st_mode) != 0o600):
            raise AlternativesError("alternatives-input-unsafe")
        source = read_safe_text(path, max_bytes=MAX_ALTERNATIVES_BYTES, label="alternative input")
        after = lstat_regular_file(path, label="alternative input")
        if file_signature(before) != file_signature(after):
            raise AlternativesError("alternatives-input-changed")
        return source
    except AlternativesError:
        raise
    except (OSError, ValueError):
        raise AlternativesError("alternatives-input-invalid") from None


def checked_json(source: str) -> str:
    """Validate captured JSON before typed decoding can discard duplicate keys."""

    loads_json(source, label="alternative input")
    return source


def load_alternatives_profile(path: Path) -> AlternativesProfile:
    """Read a private draft; this grants neither admission nor execution authority."""

    try:
        source = path / "profile.json" if path.is_dir() else path
        return AlternativesProfile.model_validate_json(checked_json(read_private_input(source)))
    except (OSError, ValueError):
        raise AlternativesError("alternatives-profile-invalid") from None


def bind_alternatives_profile(
    evidence: CaseEvidence,
    *,
    case_path: Path,
    original_workspace: Path | None,
    experiment: AnyExperimentDefinition,
    execution_plan: ResolvedExecutionPlan,
    configuration: AlternativesConfiguration,
) -> AlternativesProfile:
    """Revalidate recorded facts and both structural baselines without a runner."""

    try:
        if not isinstance(experiment, SampledExperimentDefinition):
            raise AlternativesError("alternatives-sampled-profile-required")
        validate_preservation_parameters(
            alpha=configuration.alpha, margin=configuration.margin, k_max=configuration.k_max
        )
        if execution_plan.grading is not None or experiment.grading is not None:
            raise AlternativesError("alternatives-grading-unsupported")
        validate_extracted_case(evidence)
        if evidence.decision is not None:
            validate_experiment_target(
                evidence.decision, experiment.target, require_observed_match=False
            )
        validate_oracle_prerequisites(evidence, experiment)
        resolved = resolve_execution_plan(
            execution_plan.capability,
            experiment,
            evidence=evidence,
            runner_fingerprint=execution_plan.runner_fingerprint,
            safety_policy=execution_plan.safety_policy,
            resource_limits=execution_plan.resource_limits,
        )
        if not resolved.ready or resolved.plan != execution_plan:
            raise AlternativesError("alternatives-recorded-execution-mismatch")
        original = prepare_candidate(evidence, execution_plan)
        prepare_candidate(evidence, execution_plan, mutation=configuration.background)
        catalog = tuple(
            node.id for node in evidence.context.nodes if node.mutable and not node.protected
        )
        if not catalog:
            raise AlternativesError("alternatives-no-editable-context")
        profile = AlternativesProfile(
            case_path=case_path.absolute(),
            original_workspace=original_workspace,
            configuration=configuration,
            experiment=experiment,
            execution_plan=execution_plan,
            original=original,
            catalog=catalog,
        )
        recorded_alternatives_cost(profile)
        return profile
    except AlternativesError:
        raise
    except (TypeError, ValueError, OraclePrerequisiteError):
        raise AlternativesError("alternatives-preparation-contract-mismatch") from None


def validate_alternatives_profile(evidence: CaseEvidence, profile: AlternativesProfile) -> None:
    """Refuse changed source evidence, catalog, or baseline before current admission."""

    rebound = bind_alternatives_profile(
        evidence,
        case_path=profile.case_path,
        original_workspace=profile.original_workspace,
        experiment=profile.experiment,
        execution_plan=profile.execution_plan,
        configuration=profile.configuration,
    )
    if rebound != profile:
        raise AlternativesError("alternatives-profile-source-mismatch")
