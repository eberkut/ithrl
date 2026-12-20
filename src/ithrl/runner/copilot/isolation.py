"""Prepare a GitHub Copilot worker inside a restricted Bubblewrap process."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ithrl.case import CaseError
from ithrl.case.filesystem import atomic_write_bytes
from ithrl.context import content_digest
from ithrl.runner.copilot.configuration import MAX_CONFIG_BYTES, CopilotConfiguration
from ithrl.runner.copilot.policy import CopilotTarget, target_policy
from ithrl.runner.copilot.sdk_runtime import SDKRuntime
from ithrl.runner.runtime import OwnedAttemptState, ProcessSpec
from ithrl.runner.runtime.certificates import snapshot_certificate_files
from ithrl.runner.runtime.contracts import ProcessPreparationError
from ithrl.runner.runtime.process import private_memory_file
from ithrl.runner.runtime.programs import RuntimeFiles

SANDBOX_ROOT = "/tmp/ithrl-state"  # noqa: S108 - private tmpfs path inside Bubblewrap
MAX_NATIVE_SESSION_BYTES = 64 * 1024 * 1024
# Bundled tooling is extracted into each isolated cache before even --version.
# Reserve room for those assets as well as the bounded semantic session and output.
DEFAULT_DISPOSABLE_STATE_BYTES = 512 * 1024 * 1024
_MAX_MODEL_BYTES = 1024


class CopilotIsolationError(ProcessPreparationError):
    """A preventive Copilot process boundary cannot be prepared."""


_files = RuntimeFiles("Copilot", CopilotIsolationError)
program_digest = _files.program_digest


@dataclass(frozen=True, slots=True)
class CopilotRuntime:
    """Content-bound Copilot and Bubblewrap executables."""

    copilot: Path = field(repr=False)
    bubblewrap: Path = field(repr=False)
    sdk: SDKRuntime = field(default_factory=SDKRuntime, repr=False)
    _digests: tuple[str, str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        programs = tuple(_files.read_executable(path) for path in (self.copilot, self.bubblewrap))
        object.__setattr__(self, "copilot", programs[0][0])
        object.__setattr__(self, "bubblewrap", programs[1][0])
        object.__setattr__(self, "_digests", (programs[0][1], programs[1][1]))

    @property
    def identity(self) -> str:
        """Return a credential-free identity for the selected executables."""

        return content_digest(
            {
                "bubblewrap": self._digests[1],
                "copilot": self._digests[0],
                "sdk": self.sdk.identity,
            }
        )

    def assert_unchanged(self) -> None:
        """Refuse when either selected executable changed after detection."""

        current = tuple(_files.read_executable(path)[1] for path in (self.copilot, self.bubblewrap))
        try:
            self.sdk.assert_unchanged()
        except (OSError, ValueError) as error:
            raise CopilotIsolationError("the selected Copilot SDK runtime changed") from error
        if current != self._digests:
            raise CopilotIsolationError("a required Copilot runtime executable changed")


def prepare_copilot_process(
    state: OwnedAttemptState,
    *,
    runtime: CopilotRuntime,
    configuration: CopilotConfiguration,
    native_session: bytes,
    session_id: str,
    system_message: str | None,
    model: str,
    target: CopilotTarget,
    worker_source: Path,
    worker_digest: str,
    reasoning_effort: str | None = None,
) -> ProcessSpec:
    """Write private worker inputs and return one direct Bubblewrap invocation."""

    state.assert_unchanged()
    runtime.assert_unchanged()
    _validate_private_input(
        native_session, session_id=session_id, system_message=system_message, model=model
    )
    policy = target_policy(target)

    workspace = _files.private_directory(state.root / "workspace")
    copilot_home = _files.private_directory(state.root / "copilot-home")
    _files.private_directory(state.root / "copilot-cache")
    _files.private_directory(state.root / "home")
    _files.private_directory(state.root / "runner")
    _files.private_directory(state.root / "tmp")
    worker = _files.copy_program(
        worker_source,
        state.root / "worker",
        expected_digest=worker_digest,
    )
    request = _worker_request(
        session_id=session_id,
        system_message=system_message,
        model=model,
        target=target,
        command_flags=policy.command_flags,
        secret_environment_names=configuration.environment_names,
        reasoning_effort=reasoning_effort,
    )
    try:
        session_state = _files.private_directory(copilot_home / "session-state")
        session_directory = _files.private_directory(session_state / session_id)
        atomic_write_bytes(session_directory / "events.jsonl", native_session)
        atomic_write_bytes(state.root / "request.json", request)
        atomic_write_bytes(copilot_home / "settings.json", configuration.settings_data)
    except CaseError as error:
        raise CopilotIsolationError("cannot prepare private Copilot attempt state") from error

    try:
        environment = snapshot_certificate_files(
            state.root, configuration.environment, sandbox_root=SANDBOX_ROOT
        )
    except ValueError as error:
        raise CopilotIsolationError("cannot snapshot a configured Copilot CA bundle") from error

    config_fd = _config_descriptor(configuration.config_data)
    try:
        return ProcessSpec(
            argv=_bubblewrap_argv(
                runtime, state=state.root, worker=worker.name, config_fd=config_fd
            ),
            cwd=workspace,
            environment=_worker_environment(environment),
            inherited_fds=() if config_fd is None else (config_fd,),
        )
    except BaseException:
        if config_fd is not None:
            os.close(config_fd)
        raise


def _config_descriptor(content: bytes | None) -> int | None:
    if content is None:
        return None
    return private_memory_file(
        content, max_bytes=MAX_CONFIG_BYTES, harness="Copilot", error_type=CopilotIsolationError
    )


def _validate_private_input(
    native_session: bytes, *, session_id: str, system_message: str | None, model: str
) -> None:
    import re

    if not native_session or len(native_session) > MAX_NATIVE_SESSION_BYTES:
        raise CopilotIsolationError("Copilot native session exceeds its byte limit")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}", session_id):
        raise CopilotIsolationError("Copilot native session identity is invalid")
    try:
        model_size = len(model.encode("utf-8"))
        system_size = 0 if system_message is None else len(system_message.encode("utf-8"))
    except UnicodeError as error:
        raise CopilotIsolationError("Copilot worker input is invalid") from error
    if system_size > MAX_CONFIG_BYTES or (
        system_message is not None and (not system_message or "\0" in system_message)
    ):
        raise CopilotIsolationError("Copilot system message exceeds its byte limit")
    if not model or model_size > _MAX_MODEL_BYTES or "\0" in model:
        raise CopilotIsolationError("Copilot model identity is invalid")


def _worker_request(
    *,
    session_id: str,
    system_message: str | None,
    model: str,
    target: CopilotTarget,
    command_flags: tuple[str, ...],
    secret_environment_names: tuple[str, ...],
    reasoning_effort: str | None = None,
) -> bytes:
    flags = list(command_flags)
    if secret_environment_names:
        flags.append(f"--secret-env-vars={','.join(secret_environment_names)}")
    document = {
        "commandFlags": flags,
        "model": model,
        "nativeSession": f"{SANDBOX_ROOT}/copilot-home/session-state/{session_id}/events.jsonl",
        "sessionId": session_id,
        "systemMessage": system_message,
        "target": target,
        "workspace": f"{SANDBOX_ROOT}/workspace",
    }
    if reasoning_effort is not None:
        import re

        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", reasoning_effort):
            raise CopilotIsolationError("Copilot reasoning effort is invalid")
        document["reasoningEffort"] = reasoning_effort
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _bubblewrap_argv(
    runtime: CopilotRuntime,
    *,
    state: Path,
    worker: str,
    network_denied: bool = False,
    config_fd: int | None = None,
) -> tuple[str, ...]:
    config_mount = (
        ()
        if config_fd is None
        else (
            "--perms",
            "0600",
            "--ro-bind-data",
            str(config_fd),
            f"{SANDBOX_ROOT}/copilot-home/config.json",
        )
    )
    return (
        *_boundary_argv(runtime, state=state, network_denied=network_denied),
        *config_mount,
        *runtime.sdk.mounts(SANDBOX_ROOT),
        "--setenv",
        "PYTHONHOME",
        f"{SANDBOX_ROOT}/runner/python-runtime",
        f"{SANDBOX_ROOT}/runner/python-runtime/bin/python",
        "-X",
        f"pycache_prefix={SANDBOX_ROOT}/runner/bytecode-cache",
        "-S",
        "-P",
        f"{SANDBOX_ROOT}/{worker}",
    )


def _discovery_argv(
    runtime: CopilotRuntime,
    *,
    state: Path,
    arguments: tuple[str, ...],
) -> tuple[str, ...]:
    """Run a structural command without writable host state or network access."""

    runtime.assert_unchanged()
    return (
        *_boundary_argv(runtime, state=state, network_denied=True),
        f"{SANDBOX_ROOT}/runner/copilot",
        *arguments,
    )


def _boundary_argv(
    runtime: CopilotRuntime,
    *,
    state: Path,
    network_denied: bool,
) -> tuple[str, ...]:
    copilot = runtime.copilot.resolve(strict=True)
    return (
        os.fspath(runtime.bubblewrap.resolve(strict=True)),
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        *(("--unshare-net",) if network_denied else ()),
        "--ro-bind",
        "/",
        "/",
        "--tmpfs",
        "/home",
        "--tmpfs",
        "/root",
        "--tmpfs",
        "/tmp",  # noqa: S108 - private tmpfs inside Bubblewrap
        "--tmpfs",
        "/run",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--dir",
        SANDBOX_ROOT,
        "--bind",
        os.fspath(state),
        SANDBOX_ROOT,
        "--ro-bind",
        os.fspath(copilot),
        f"{SANDBOX_ROOT}/runner/copilot",
        "--remount-ro",
        "/dev",  # Includes private /dev/shm; device mounts remain usable.
        "--remount-ro",
        "/home",
        "--remount-ro",
        "/root",
        "--remount-ro",
        "/tmp",  # noqa: S108 - scratch must stay in bounded owned state
        "--remount-ro",
        "/run",
        "--chdir",
        f"{SANDBOX_ROOT}/workspace",
    )


def _worker_environment(supplied: Mapping[str, str]) -> dict[str, str]:
    environment = dict(supplied)
    environment.update(
        {
            "COPILOT_AUTO_UPDATE": "false",
            "COPILOT_CACHE_HOME": f"{SANDBOX_ROOT}/copilot-cache",
            "COPILOT_HOME": f"{SANDBOX_ROOT}/copilot-home",
            "TMPDIR": f"{SANDBOX_ROOT}/tmp",  # noqa: S108 - measured scratch
            "HOME": f"{SANDBOX_ROOT}/home",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "NO_COLOR": "1",
            "PATH": "/usr/bin:/bin",
            "LD_LIBRARY_PATH": f"{SANDBOX_ROOT}/runner/python-runtime/lib",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "COPILOT_CLI_DISABLE_WEBSOCKET_RESPONSES": "true",
        }
    )
    return environment


__all__ = [
    "MAX_NATIVE_SESSION_BYTES",
    "SANDBOX_ROOT",
    "CopilotIsolationError",
    "CopilotRuntime",
    "prepare_copilot_process",
    "program_digest",
]
