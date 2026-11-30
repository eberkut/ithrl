"""Runtime and storage setup shared by explicitly staged family workflows."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.cli.paths import observation_storage_paths
from ithrl.execution import ResolvedExecutionPlan
from ithrl.experiment import NativeRunnerConfig, SampledExperimentDefinition
from ithrl.families.contracts import FamilyLimits
from ithrl.observations import ObservationStore
from ithrl.path_safety import validate_directory_chain
from ithrl.workflow import PreparedExperiment


class FamilyConfiguration(Protocol):
    @property
    def limits(self) -> FamilyLimits: ...


class FamilyRuntimeProfile(Protocol):
    @property
    def case_path(self) -> Path: ...

    @property
    def original_workspace(self) -> Path | None: ...

    @property
    def experiment(self) -> SampledExperimentDefinition: ...

    @property
    def execution_plan(self) -> ResolvedExecutionPlan: ...

    @property
    def configuration(self) -> FamilyConfiguration: ...


def prepare_family_runtime[Profile: FamilyRuntimeProfile](
    profile: Profile,
    *,
    acknowledged: bool,
    validate_profile: Callable[[CaseEvidence, Profile], None],
    error: type[ValueError],
    prefix: str,
) -> tuple[CaseEvidence, PreparedExperiment]:
    """Rebind source facts and require acknowledgment before native detection."""
    from ithrl.cli.native import native_selection
    from ithrl.workflow import prepare_experiment

    workspace = CaseWorkspace.open(profile.case_path)
    evidence = workspace.load()
    validate_profile(evidence, profile)
    if isinstance(profile.experiment.runner, NativeRunnerConfig):
        if not acknowledged:
            raise error(prefix + "-execution-acknowledgment-required")
        selected = native_selection(
            workspace,
            evidence,
            original_workspace=profile.original_workspace,
            experiment=profile.experiment,
            max_provider_calls_per_attempt=profile.execution_plan.resource_limits.max_provider_calls,
            attempt_timeout_seconds=profile.configuration.limits.attempt_timeout_seconds,
            max_input_tokens=profile.execution_plan.resource_limits.max_input_tokens,
        )
        if selected.experiment != profile.experiment:
            raise error(prefix + "-current-profile-mismatch")
        prepared = prepare_experiment(
            evidence,
            experiment=profile.experiment,
            require_observed_match=False,
            registry=selected.registry,
            safety_policy=selected.safety_policy,
            resource_limits=selected.resource_limits,
        )
    else:
        prepared = prepare_experiment(
            evidence,
            experiment=profile.experiment,
            require_observed_match=False,
            safety_policy=profile.execution_plan.safety_policy,
            resource_limits=profile.execution_plan.resource_limits,
        )
    if prepared.execution_plan != profile.execution_plan:
        raise error(prefix + "-current-profile-mismatch")
    return evidence, prepared


def family_store_path(
    profile: FamilyRuntimeProfile,
    requested: Path | None,
    *,
    protected: tuple[Path, ...] = (),
    error: type[ValueError],
    prefix: str,
) -> Path:
    """Validate SQLite and its lifecycle siblings before opening any database."""
    from ithrl.cli.sampled import _observation_store_path

    path = _observation_store_path(
        CaseWorkspace.open(profile.case_path),
        profile.original_workspace or profile.case_path,
        requested,
        require_original_workspace=False,
    )
    validate_directory_chain(path.parent)
    for entry in observation_storage_paths(path):
        if any(
            entry == root.absolute()
            or root.absolute() in entry.parents
            or entry in root.absolute().parents
            for root in protected
        ):
            raise error(prefix + "-observation-store-overlap")
    return path


def validated_family_store(
    path: Path, *, require_existing: bool, error: type[ValueError], prefix: str
) -> ObservationStore:
    """Refuse missing continuation stores; inspect existing inputs without writes."""
    existing = os.path.lexists(path)
    if not existing and require_existing:
        raise error(prefix + "-observation-store-missing")
    store = ObservationStore(path)
    if existing:
        store.validate_existing()
    return store
