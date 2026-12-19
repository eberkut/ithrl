"""Provider-free binding of alternative discovery to recorded execution facts."""

from __future__ import annotations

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
from ithrl.case.filesystem import read_safe_bytes
from ithrl.context import MAX_JSON_ITEMS, UnsafeRemovalError, validate_json_limits
from ithrl.execution import ResolvedExecutionPlan, resolve_execution_plan
from ithrl.execution.budget import SamplingAttemptCost, sampling_attempt_cost
from ithrl.experiment import AnyExperimentDefinition, SampledExperimentDefinition
from ithrl.extraction import validate_experiment_target
from ithrl.families.storage import read_private_input as read_family_input
from ithrl.results.validation import loads_json
from ithrl.runner import prepare_candidate
from ithrl.workflow import OraclePrerequisiteError, validate_oracle_prerequisites

_MAX_CATALOG_WORK = 1_000_000
_OBSERVATION_BYTE_ALLOWANCE = 65536
_OBSERVATION_STRUCTURE_ALLOWANCE = 256


def discovery_catalog(
    evidence: CaseEvidence,
    configuration: AlternativesConfiguration,
    fixed: frozenset[str],
    owners: dict[str, str],
) -> tuple[str, ...]:
    """Keep the first eligible source root for each distinct whole-group removal."""
    edited = {edit.context_id for edit in configuration.background.edits}
    if edited & fixed:
        raise AlternativesError("alternatives-fixed-input-change")
    excluded = fixed | edited
    graph = evidence.context
    remaining = _MAX_CATALOG_WORK

    def charge(work: int) -> None:
        nonlocal remaining
        remaining -= work
        if remaining < 0:
            raise AlternativesError("alternatives-catalog-work-limit")

    catalog: list[str] = []
    seen: set[frozenset[str]] = set()
    for node in graph.nodes:
        if not node.mutable or node.protected or node.id in excluded:
            continue
        try:
            closure = graph.dependency_closure((node.id,), removal_owners=owners, charge=charge)
        except UnsafeRemovalError:
            continue
        if excluded.isdisjoint(closure) and closure not in seen:
            catalog.append(node.id)
            # The dependency DAG alone cannot have identical single-root closures.
            if owners:
                seen.add(closure)
    if not catalog:
        raise AlternativesError("alternatives-no-editable-context")
    return tuple(catalog)


@dataclass(frozen=True, slots=True)
class PreparedAlternatives:
    """Conservative prospective family cost computed solely from recorded facts."""

    cost: SamplingAttemptCost
    maximum_attempts: int
    maximum_provider_calls: int
    maximum_runner_seconds: int
    maximum_pacing_seconds: int = 0


def _validate_capacity(profile: AlternativesProfile) -> None:
    """Reserve discovery history even for proposals that never run a screen."""
    config = profile.configuration
    ids = profile.original.retained_context_ids
    # Base and requested IDs are disjoint. Effective removals can repeat both
    # and add records outside the catalog. An active proposal occupies one slot.
    # Discovery has one candidate; each member has a selection and a candidate.
    copies = 2 * config.max_proposals + 1 + 2 * config.k_max
    # IDs are restricted to ASCII identifiers. Allow for quotes, separators
    # and indentation at the deepest list in the published snapshot.
    partition_bytes = sum(len(node_id) + 16 for node_id in ids)
    attempts = config.maximum_attempts
    items = (
        4 * validate_json_limits(profile.model_dump(mode="json"))
        + copies * len(ids)
        + attempts * _OBSERVATION_STRUCTURE_ALLOWANCE
    )
    size = (
        4 * len(profile.model_dump_json(indent=2).encode())
        + copies * partition_bytes
        + attempts * _OBSERVATION_BYTE_ALLOWANCE
    )
    if items > MAX_JSON_ITEMS or size > MAX_ALTERNATIVES_BYTES:
        raise AlternativesError("alternatives-evidence-capacity")


def recorded_alternatives_cost(profile: AlternativesProfile) -> PreparedAlternatives:
    """Refuse impossible recorded caps without constructing or detecting a runner."""

    config = profile.configuration
    validate_preservation_parameters(alpha=config.alpha, margin=config.margin, k_max=config.k_max)
    cost = sampling_attempt_cost(
        profile.execution_plan.capability, profile.execution_plan.resource_limits
    )
    attempts = config.maximum_attempts
    _validate_capacity(profile)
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

    return read_family_input(
        path,
        max_bytes=MAX_ALTERNATIVES_BYTES,
        error=AlternativesError,
        prefix="alternatives",
        read_bytes=read_safe_bytes,
    )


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
        fixed, owners = evidence.removal_domain()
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
        catalog = discovery_catalog(evidence, configuration, fixed, owners)
        prepare_candidate(evidence, execution_plan, mutation=configuration.background)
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
