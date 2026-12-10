"""Pure reconstruction composition from recorded execution facts, without native setup."""

from __future__ import annotations

from collections.abc import Callable

from ithrl.case import CaseEvidence
from ithrl.context import content_digest
from ithrl.execution import ResolvedExecutionPlan
from ithrl.experiment import AnyExperimentDefinition
from ithrl.runner.contracts import Candidate, PreparedAttempt, prepare_candidate


def _codex(attempt: PreparedAttempt) -> str:
    from ithrl.runner.codex.materialize import (
        codex_materialization_digest,
        materialize_codex_attempt,
        validate_codex_materialization_identity,
    )

    materialized = materialize_codex_attempt(attempt)
    validate_codex_materialization_identity(materialized, attempt)
    return codex_materialization_digest(materialized)


def _copilot(attempt: PreparedAttempt) -> str:
    from ithrl.runner.copilot.materialize import (
        copilot_materialization_digest,
        materialize_copilot_attempt,
    )

    return copilot_materialization_digest(materialize_copilot_attempt(attempt))


_MATERIALIZERS: dict[str, Callable[[PreparedAttempt], str]] = {"codex": _codex, "copilot": _copilot}


def recorded_candidate_materialization(
    evidence: CaseEvidence,
    experiment: AnyExperimentDefinition,
    execution_plan: ResolvedExecutionPlan,
    candidate: Candidate,
) -> str:
    """Identify source-bound input bytes without constructing a runner or reading auth.

    Runtime admission still verifies current configuration, native delivery and policy.
    Recorded profiles cannot establish current configuration-only output limits.
    """
    if candidate != prepare_candidate(
        evidence, execution_plan, candidate.removed_context_ids, mutation=candidate.mutation
    ):
        raise ValueError("recorded-materialization-candidate-mismatch")
    if (
        experiment.digest != execution_plan.experiment_digest
        or experiment.target.digest != execution_plan.target_digest
        or experiment.runner.type != execution_plan.capability.runner_type
    ):
        raise ValueError("recorded-materialization-execution-mismatch")
    attempt = PreparedAttempt(
        evidence=evidence,
        candidate=candidate,
        target=experiment.target,
        execution_plan=execution_plan,
        safety_policy=execution_plan.safety_policy,
        resource_limits=execution_plan.resource_limits,
        phase="discovery",
        arm="candidate",
    )
    if evidence.has_request:
        return content_digest(
            evidence.materialize(candidate.removed_context_ids, mutation=candidate.mutation)
        )
    materializer = _MATERIALIZERS.get(experiment.runner.type)
    if materializer is None:
        raise ValueError("recorded-materialization-unavailable")
    return materializer(attempt)
