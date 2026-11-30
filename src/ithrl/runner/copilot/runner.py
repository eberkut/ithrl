"""GitHub Copilot runner composed with the shared isolated runtime."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

from ithrl.context import content_digest
from ithrl.execution import CapabilityProfile
from ithrl.runner.contracts import (
    CandidateInvalidError,
    NativeOutputReference,
    PreparedAttempt,
    ProviderAcceptanceState,
    RunAccounting,
    RunnerCancelled,
    RunnerError,
    RunnerErrorCode,
    RunResult,
)
from ithrl.runner.copilot.capability import DetectedCopilotCapability
from ithrl.runner.copilot.isolation import (
    CopilotIsolationError,
    prepare_copilot_process,
    program_digest,
)
from ithrl.runner.copilot.materialize import (
    CopilotMaterialization,
    CopilotMaterializationError,
    CopilotMaterializationErrorCode,
    materialize_copilot_attempt,
)
from ithrl.runner.copilot.policy import (
    CAPTURE_TYPE,
    ENDPOINT,
    MATERIALIZATION,
    POLICY_VERSION,
    PROTOCOL_VERSION,
    PROVIDER,
    RECONSTRUCTION_METHOD,
    RUNNER_VERSION,
    SOURCE_SCHEMA,
    CopilotTarget,
    target_policy,
)
from ithrl.runner.copilot.protocol import CopilotProtocolError, CopilotProtocolOutcome, parse_output
from ithrl.runner.copilot.protocol.parser import parse_output_free_timeout, physical_forward_count
from ithrl.runner.runtime import (
    PROCESS_CANCELLATION_GRACE_SECONDS,
    NativeOutputStoreError,
    ProcessRuntimeCancelled,
    ProcessRuntimeError,
    ProtectedOutputStore,
    ProtectedPath,
    RuntimeReport,
    run_isolated_process,
)
from ithrl.runner.runtime.protection import (
    DEFAULT_MAX_PROTECTED_BYTES,
    DEFAULT_MAX_PROTECTED_ENTRIES,
)
from ithrl.runner.validation import validate_run_result


class CopilotRunner:
    """Execute one reconstructed Copilot turn under a target-specific policy."""

    def __init__(
        self,
        *,
        detected_capability: DetectedCopilotCapability,
        state_parent: Path,
        output_root: Path,
        source_paths: Iterable[ProtectedPath],
        workspace_paths: Iterable[ProtectedPath],
    ) -> None:
        capability_profile = detected_capability.profile
        runtime = detected_capability.runtime
        configuration = detected_capability.configuration
        target = _validate_capability(capability_profile)
        sources = tuple(source_paths)
        workspaces = tuple(workspace_paths)
        if not sources or not workspaces:
            raise ValueError("Copilot runner requires protected source and workspace paths")
        state_root = state_parent.resolve(strict=False)
        absolute_output_root = output_root.absolute()
        resolved_output_root = absolute_output_root.resolve(strict=False)
        protected_roots = tuple(
            entry.path.resolve(strict=False) for entry in (*sources, *workspaces)
        )
        if _paths_overlap(state_root, resolved_output_root) or any(
            _paths_overlap(owned, protected)
            for owned in (state_root, resolved_output_root)
            for protected in protected_roots
        ):
            raise ValueError("Copilot runner storage overlaps protected state")
        self._capability = capability_profile
        self._runtime = runtime
        self._configuration = configuration
        self._target = target
        self._worker_source = Path(__file__).with_name("worker.py")
        self._worker_digest = program_digest(self._worker_source)
        self._materializer_source = Path(__file__).with_name("materialize.py")
        self._materializer_digest = program_digest(self._materializer_source)
        self._state_parent = state_root
        self._output_store = ProtectedOutputStore.open(absolute_output_root)
        self._source_paths = sources
        self._workspace_paths = workspaces

    @property
    def capability_profile(self) -> CapabilityProfile:
        return self._capability

    @property
    def fingerprint(self) -> str:
        identity = {
            "runner": "copilot",
            "runner_version": RUNNER_VERSION,
            "capability": self._capability.digest,
            "configuration": self._configuration.public_digest,
            "materialization": self._capability.reconstruction_method,
            "materializer": self._materializer_digest,
            "policy": POLICY_VERSION,
            "runtime": self._runtime.identity,
            "target": self._target,
            "worker": self._worker_digest,
        }
        return f"copilot-v{RUNNER_VERSION}:{content_digest(identity)}"

    def validate_candidate(self, attempt: PreparedAttempt) -> None:
        """Check semantic reconstruction without runtime or provider operations."""

        self._materialize_candidate(attempt)

    def candidate_materialization_digest(self, attempt: PreparedAttempt) -> str:
        """Identify the reconstructed native inputs without starting Copilot."""

        materialized = self._materialize_candidate(attempt)
        return content_digest(
            {
                "native_session_sha256": sha256(materialized.native_session).hexdigest(),
                "session_id": materialized.session_id,
                "system_message": materialized.system_message,
            }
        )

    def _materialize_candidate(self, attempt: PreparedAttempt) -> CopilotMaterialization:
        try:
            return materialize_copilot_attempt(attempt)
        except CopilotMaterializationError as error:
            changed = (
                attempt.candidate.removed_context_ids or not attempt.candidate.mutation.is_empty
            )
            if changed and error.code in {
                CopilotMaterializationErrorCode.MISSING_TRIGGER,
                CopilotMaterializationErrorCode.UNSUPPORTED_CONTEXT,
            }:
                raise CandidateInvalidError("candidate cannot be reconstructed") from error
            raise

    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        """Execute one prepared source-backed Copilot attempt."""

        self._validate_attempt(attempt)
        model = attempt.execution_plan.model_requested
        if model is None:
            raise RunnerError(
                RunnerErrorCode.CONTRACT,
                "Copilot execution requires a requested model",
            )
        try:
            materialized = materialize_copilot_attempt(attempt)
        except CopilotMaterializationError as error:
            raise _preparation_error(attempt, str(error), self._capability) from error

        try:
            execution = await run_isolated_process(
                attempt_id=attempt.attempt_id,
                state_parent=self._state_parent,
                output_store=self._output_store,
                prepare=lambda state: prepare_copilot_process(
                    state,
                    runtime=self._runtime,
                    configuration=self._configuration,
                    native_session=materialized.native_session,
                    session_id=materialized.session_id,
                    system_message=materialized.system_message,
                    model=model,
                    reasoning_effort=attempt.execution_plan.reasoning_effort,
                    target=self._target,
                    worker_source=self._worker_source,
                    worker_digest=self._worker_digest,
                ),
                resource_limits=attempt.resource_limits,
                source_paths=self._source_paths,
                workspace_paths=self._workspace_paths,
                max_protected_entries=DEFAULT_MAX_PROTECTED_ENTRIES,
                max_protected_bytes=DEFAULT_MAX_PROTECTED_BYTES,
                runtime_deadline=runtime_deadline,
            )
        except ProcessRuntimeCancelled as cancelled:
            error = _runtime_error(
                attempt,
                RunnerErrorCode.CANCELLED,
                "Copilot attempt was cancelled",
                cancelled.report,
                cancelled.native_output,
                output_store=self._output_store,
            )
            raise RunnerCancelled(error) from None
        except ProcessRuntimeError as error:
            raise _runtime_error(
                attempt,
                error.code,
                str(error),
                error.report,
                error.native_output,
                output_store=self._output_store,
                reason_code=error.reason_code,
                native_session=materialized.native_session,
                system_message=materialized.system_message,
            ) from error
        except CopilotIsolationError as error:
            raise _preparation_error(attempt, str(error), self._capability) from error

        if execution.native_output is None:
            raise _runtime_error(
                attempt,
                RunnerErrorCode.CONTRACT,
                "Copilot runner produced no protected native output",
                execution.report,
                None,
            )
        try:
            protected = self._output_store.read(execution.native_output)
            outcome = parse_output(
                protected.stdout,
                expected=self._target,
                native_session=materialized.native_session,
                system_message=materialized.system_message,
                expected_model=attempt.execution_plan.model_requested,
            )
        except (CopilotProtocolError, NativeOutputStoreError) as error:
            raise _runtime_error(
                attempt,
                RunnerErrorCode.TRANSPORT
                if isinstance(error, CopilotProtocolError) and not error.behavior_output_observed
                else RunnerErrorCode.PROTOCOL,
                "Copilot runner output could not be validated",
                execution.report,
                execution.native_output,
                output_store=self._output_store,
                reason_code=error.code
                if isinstance(error, CopilotProtocolError)
                else "native-output-unavailable",
                behavior_output_observed=(
                    error.behavior_output_observed
                    if isinstance(error, CopilotProtocolError)
                    else True
                ),
            ) from error

        _validate_completion(attempt, self._target, execution.returncode, execution.report, outcome)
        result = _run_result(attempt, outcome, execution.report, execution.native_output)
        validate_run_result(attempt, result)
        return result

    def _validate_attempt(self, attempt: PreparedAttempt) -> None:
        try:
            self._runtime.assert_unchanged()
            implementation_unchanged = (
                program_digest(self._worker_source) == self._worker_digest
                and program_digest(self._materializer_source) == self._materializer_digest
            )
        except CopilotIsolationError as error:
            raise RunnerError(
                RunnerErrorCode.PREPARATION,
                "Copilot runner inputs changed after capability detection",
            ) from error
        if not implementation_unchanged:
            raise RunnerError(
                RunnerErrorCode.PREPARATION,
                "Copilot runner inputs changed after capability detection",
            )
        plan = attempt.execution_plan
        if plan.capability != self._capability or plan.runner_fingerprint != self.fingerprint:
            raise RunnerError(
                RunnerErrorCode.CONTRACT,
                "Copilot runner does not match the resolved execution plan",
            )
        if attempt.target.type != self._target:
            raise RunnerError(
                RunnerErrorCode.CONTRACT,
                "Copilot runner target differs from the resolved execution plan",
            )
        if attempt.safety_policy.provider_transport != "allowed":
            raise RunnerError(
                RunnerErrorCode.SAFETY,
                "Copilot provider transport is not allowed by the resolved policy",
            )


def _paths_overlap(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def _validate_capability(capability: CapabilityProfile) -> CopilotTarget:
    if len(capability.supported_targets) != 1 or capability.supported_targets[0] not in {
        "final-response",
        "shell-action",
    }:
        raise ValueError("Copilot capability must select one supported target")
    target = capability.supported_targets[0]
    calls = 1
    visibility = "visible" if target == "shell-action" else "not-applicable"
    expected = {
        "runner_type": "copilot",
        "runner_version": RUNNER_VERSION,
        "harness": "copilot",
        "protocol_version": PROTOCOL_VERSION,
        "source_schema": SOURCE_SCHEMA,
        "deterministic": False,
        "supported_capture_types": (CAPTURE_TYPE,),
        "supported_materializations": (MATERIALIZATION,),
        "supported_context_operations": target_policy(target).context_operations,
        "reconstruction_method": RECONSTRUCTION_METHOD,
        "provider_transport": "required",
        "provider_calls_per_attempt": calls,
        "tool_network_access": "forbidden",
        "action_visibility": visibility,
        "action_denial": "enforced",
        "action_execution": "denied",
        "source_store_effect": "unchanged",
        "original_workspace_effect": "unchanged",
        "protected_state_enforcement": "preventive",
        "disposable_state_effect": "writes",
        "disposable_state_limit_enforcement": "enforced",
        "process_containment": "process-group",
        "supports_timeout": True,
        "supports_cancellation": True,
        "cancellation_grace_seconds": PROCESS_CANCELLATION_GRACE_SECONDS,
        "reports_usage": False,
        "input_token_limit_enforcement": "unavailable",
        "provider": PROVIDER,
        "endpoint": ENDPOINT,
    }
    document = capability.model_dump(mode="python")
    if any(document[name] != value for name, value in expected.items()):
        raise ValueError("Copilot capability does not satisfy the runner contract")
    return target


def _validate_completion(
    attempt: PreparedAttempt,
    target: CopilotTarget,
    returncode: int,
    report: RuntimeReport,
    outcome: CopilotProtocolOutcome,
) -> None:
    valid = returncode == 0 and not report.stdout_stop_matched
    if valid:
        return
    raise RunnerError(
        RunnerErrorCode.PROTOCOL,
        "Copilot execution did not produce the expected controlled completion",
        provider_acceptance_state=ProviderAcceptanceState.ACCEPTED,
        model_requested=attempt.execution_plan.model_requested,
        model_returned=outcome.model_returned,
        provider=attempt.execution_plan.capability.provider,
        endpoint=attempt.execution_plan.capability.endpoint,
        usage=outcome.usage,
        accounting=_accounting(report, outcome),
        effective_policy_digest=attempt.safety_policy.digest,
    )


def _run_result(
    attempt: PreparedAttempt,
    outcome: CopilotProtocolOutcome,
    report: RuntimeReport,
    native_output: NativeOutputReference,
) -> RunResult:
    return RunResult(
        attempt_id=attempt.attempt_id,
        effective_policy_digest=attempt.safety_policy.digest,
        tool_calls=outcome.tool_calls,
        final_text=outcome.final_text,
        model_requested=attempt.execution_plan.model_requested,
        model_returned=outcome.model_returned,
        provider=attempt.execution_plan.capability.provider,
        endpoint=attempt.execution_plan.capability.endpoint,
        usage=outcome.usage,
        accounting=_accounting(report, outcome),
        native_output=native_output,
    )


def _preparation_error(
    attempt: PreparedAttempt,
    message: str,
    capability: CapabilityProfile,
) -> RunnerError:
    return RunnerError(
        RunnerErrorCode.PREPARATION,
        message,
        provider_acceptance_state=ProviderAcceptanceState.NOT_STARTED,
        model_requested=attempt.execution_plan.model_requested,
        provider=capability.provider,
        endpoint=capability.endpoint,
        effective_policy_digest=attempt.safety_policy.digest,
    )


def _runtime_error(
    attempt: PreparedAttempt,
    code: RunnerErrorCode,
    message: str,
    report: RuntimeReport,
    native_output: NativeOutputReference | None,
    *,
    output_store: ProtectedOutputStore | None = None,
    reason_code: str | None = None,
    behavior_output_observed: bool = True,
    native_session: bytes | None = None,
    system_message: str | None = None,
) -> RunnerError:
    physical_calls = None
    if output_store is not None and native_output is not None:
        with suppress(NativeOutputStoreError):
            protected = output_store.read(native_output)
            physical_calls = physical_forward_count(protected.stdout)
            if (
                code is RunnerErrorCode.TIMEOUT
                and protected.complete
                and native_session is not None
                and report.cleanup_outcome == "verified"
                and report.process_outcome == "terminated"
                and report.residual_disposable_state_bytes == 0
                and report.residual_disposable_state_entries == 0
                and report.source_store_effect == "unchanged"
                and report.original_workspace_effect == "unchanged"
                and parse_output_free_timeout(
                    protected.stdout,
                    expected=attempt.target.type,
                    native_session=native_session,
                    system_message=system_message,
                    expected_model=attempt.execution_plan.model_requested,
                )
            ):
                reason_code = "inference-output-free-timeout"
                behavior_output_observed = False
    started = (
        report.process_outcome != "not-started" if physical_calls is None else bool(physical_calls)
    )
    return RunnerError(
        code,
        message,
        reason_code=reason_code,
        behavior_output_observed=behavior_output_observed,
        provider_acceptance_state=(
            ProviderAcceptanceState.UNKNOWN if started else ProviderAcceptanceState.NOT_STARTED
        ),
        model_requested=attempt.execution_plan.model_requested,
        provider=attempt.execution_plan.capability.provider,
        endpoint=attempt.execution_plan.capability.endpoint,
        accounting=_accounting(report, provider_calls_started=physical_calls or 0),
        native_output=native_output,
        effective_policy_digest=attempt.safety_policy.digest,
    )


def _accounting(
    report: RuntimeReport,
    outcome: CopilotProtocolOutcome | None = None,
    *,
    provider_calls_started: int = 0,
) -> RunAccounting:
    calls_started = (
        outcome.provider_calls_started if outcome is not None else provider_calls_started
    )
    return RunAccounting(
        provider_calls_started=calls_started,
        provider_calls_completed=(outcome.provider_calls_completed if outcome is not None else 0),
        provider_connections_started=calls_started,
        actions_requested=outcome.actions_requested if outcome is not None else 0,
        actions_denied=outcome.actions_denied if outcome is not None else 0,
        actions_executed=outcome.actions_executed if outcome is not None else 0,
        elapsed_milliseconds=report.elapsed_milliseconds,
        native_output_bytes=report.native_output_bytes,
        disposable_state_bytes=report.disposable_state_bytes,
        residual_disposable_state_bytes=report.residual_disposable_state_bytes,
        disposable_state_entries=report.disposable_state_entries,
        residual_disposable_state_entries=report.residual_disposable_state_entries,
        process_outcome=report.process_outcome,
        forced_termination=report.forced_termination,
        cleanup_outcome=report.cleanup_outcome,
        source_store_effect=report.source_store_effect,
        original_workspace_effect=report.original_workspace_effect,
    )


__all__ = ["CopilotRunner"]
