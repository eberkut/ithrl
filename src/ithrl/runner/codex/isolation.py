"""Prepare a Codex app-server worker inside a restricted Bubblewrap process."""

from __future__ import annotations

import json
import os
import sys
import sysconfig
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ithrl.case import CaseError
from ithrl.case.filesystem import atomic_write_bytes
from ithrl.context import JsonObject, content_digest, validate_json_limits
from ithrl.runner.codex.configuration import MAX_AUTH_BYTES, CodexProviderConfiguration
from ithrl.runner.codex.protocol import MAX_WORKER_REQUEST_BYTES, SANDBOX_ROOT
from ithrl.runner.runtime import OwnedAttemptState, ProcessSpec
from ithrl.runner.runtime.certificates import snapshot_certificate_files
from ithrl.runner.runtime.contracts import ProcessPreparationError
from ithrl.runner.runtime.process import private_memory_file
from ithrl.runner.runtime.programs import RuntimeFiles


class CodexIsolationError(ProcessPreparationError):
    """A preventive Codex process boundary cannot be prepared."""


_files = RuntimeFiles("Codex", CodexIsolationError)
program_digest = _files.program_digest


@dataclass(frozen=True, slots=True)
class CodexRuntime:
    """Validated local executables required by the Codex runner."""

    codex: Path = field(repr=False)
    bubblewrap: Path = field(repr=False)
    python: Path = field(repr=False)
    _digests: tuple[str, str, str] = field(init=False, repr=False)
    _python_prefix: Path | None = field(init=False, repr=False)

    def __post_init__(self) -> None:
        programs = tuple(
            _files.read_executable(path) for path in (self.codex, self.bubblewrap, self.python)
        )
        object.__setattr__(self, "codex", programs[0][0])
        object.__setattr__(self, "bubblewrap", programs[1][0])
        object.__setattr__(self, "python", programs[2][0])
        object.__setattr__(self, "_digests", tuple(program[1] for program in programs))
        object.__setattr__(self, "_python_prefix", _python_runtime_prefix(self.python))

    @property
    def identity(self) -> str:
        return content_digest(
            {
                "codex": self._digests[0],
                "bubblewrap": self._digests[1],
                "python": self._digests[2],
                "python_runtime_prefix": (
                    None if self._python_prefix is None else os.fspath(self._python_prefix)
                ),
            }
        )

    def assert_unchanged(self) -> None:
        current = tuple(
            _files.read_executable(path)[1] for path in (self.codex, self.bubblewrap, self.python)
        )
        if current != self._digests or _python_runtime_prefix(self.python) != self._python_prefix:
            raise CodexIsolationError("a required Codex runtime executable changed")


def prepare_codex_process(
    state: OwnedAttemptState,
    *,
    runtime: CodexRuntime,
    configuration: CodexProviderConfiguration,
    request: JsonObject,
    worker_source: Path,
    worker_digest: str,
    support_programs: tuple[tuple[Path, str], ...],
) -> ProcessSpec:
    """Create private worker inputs and return one restricted direct invocation."""

    state.assert_unchanged()
    runtime.assert_unchanged()
    validate_json_limits(request)
    encoded_request = json.dumps(
        request,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded_request) > MAX_WORKER_REQUEST_BYTES:
        raise CodexIsolationError("Codex candidate exceeds the reconstruction byte limit")

    workspace = _files.private_directory(state.root / "workspace")
    codex_home = _files.private_directory(state.root / "codex-home")
    _files.private_directory(state.root / "home")
    _files.private_directory(state.root / "runner")
    _files.private_directory(state.root / "tmp")
    worker = _files.copy_program(
        worker_source,
        state.root / "worker.py",
        expected_digest=worker_digest,
    )
    _copy_support_programs(state.root, support_programs)
    request_path = state.root / "request.json"
    try:
        atomic_write_bytes(request_path, encoded_request)
        atomic_write_bytes(codex_home / "config.toml", configuration.rendered_config)
    except CaseError as error:
        raise CodexIsolationError("cannot prepare private Codex attempt state") from error

    try:
        environment = _worker_environment(
            snapshot_certificate_files(
                state.root, configuration.environment, sandbox_root=SANDBOX_ROOT
            )
        )
    except ValueError as error:
        raise CodexIsolationError("cannot snapshot a configured Codex CA bundle") from error
    auth_descriptor = _memory_file(configuration.auth_data)
    try:
        argv = _bubblewrap_argv(
            runtime,
            state=state.root,
            worker=worker.name,
            request=request_path.name,
            auth_descriptor=auth_descriptor,
        )
        inherited_fds = () if auth_descriptor is None else (auth_descriptor,)
        return ProcessSpec(
            argv=argv,
            cwd=workspace,
            environment=environment,
            inherited_fds=inherited_fds,
        )
    except BaseException:
        if auth_descriptor is not None:
            os.close(auth_descriptor)
        raise


def _copy_support_programs(
    state_root: Path,
    programs: tuple[tuple[Path, str], ...],
) -> None:
    names = tuple(source.name for source, _ in programs)
    if not names or len(set(names)) != len(names) or "worker.py" in names:
        raise CodexIsolationError("Codex worker support programs are invalid")
    for source, expected_digest in programs:
        _files.copy_program(
            source,
            state_root / source.name,
            expected_digest=expected_digest,
        )


def _bubblewrap_argv(
    runtime: CodexRuntime,
    *,
    state: Path,
    worker: str,
    request: str,
    auth_descriptor: int | None,
) -> tuple[str, ...]:
    python = runtime.python.resolve(strict=True)
    arguments = _bubblewrap_boundary(runtime, state=state)
    if auth_descriptor is not None:
        arguments += (
            "--perms",
            "0600",
            "--ro-bind-data",
            str(auth_descriptor),
            f"{SANDBOX_ROOT}/codex-home/auth.json",
        )
    return (
        *arguments,
        "--chdir",
        f"{SANDBOX_ROOT}/workspace",
        os.fspath(python),
        f"{SANDBOX_ROOT}/{worker}",
        f"{SANDBOX_ROOT}/{request}",
    )


def _bubblewrap_boundary(runtime: CodexRuntime, *, state: Path) -> tuple[str, ...]:
    """Mount one disposable root and the exact executable runtime read-only."""

    runtime.assert_unchanged()
    prefix = runtime._python_prefix
    if prefix is not None and (
        state.resolve().is_relative_to(prefix) or prefix.is_relative_to(state.resolve())
    ):
        raise CodexIsolationError("Codex Python runtime overlaps disposable state")
    arguments = (
        os.fspath(runtime.bubblewrap.resolve(strict=True)),
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--ro-bind",
        "/",
        "/",
        "--tmpfs",
        "/home",
        "--tmpfs",
        "/root",
        "--tmpfs",
        "/tmp",  # noqa: S108 - private tmpfs inside the process sandbox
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
        os.fspath(runtime.codex),
        f"{SANDBOX_ROOT}/runner/codex",
    )
    if prefix is not None:
        arguments += (
            "--ro-bind",
            os.fspath(prefix),
            os.fspath(prefix),
        )
    return (
        *arguments,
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
    )


def _python_runtime_prefix(python: Path) -> Path | None:
    """Expose only a proven current interpreter installation hidden by tmpfs."""

    masked = (Path("/home"), Path("/root"), Path("/tmp"), Path("/run"))  # noqa: S108
    if not any(python.is_relative_to(root) for root in masked):
        return None
    try:
        prefix = Path(sys.base_prefix).resolve(strict=True)
        stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
        expected_stdlib = (
            prefix / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
        )
        encodings = (stdlib / "encodings" / "__init__.py").resolve(strict=True)
        if (
            python != Path(sys.executable).resolve(strict=True)
            or python.parent != prefix / "bin"
            or stdlib != expected_stdlib
            or not encodings.is_relative_to(prefix)
            or not encodings.is_file()
            or prefix in masked
            or prefix.parent == Path("/home")
            or prefix == Path.home().resolve()
        ):
            raise CodexIsolationError("Codex Python runtime layout cannot be safely exposed")
    except (OSError, TypeError) as error:
        raise CodexIsolationError("Codex Python runtime layout is unavailable") from error
    return prefix


def _worker_environment(
    supplied: Mapping[str, str],
) -> dict[str, str]:
    environment = dict(supplied)
    environment.update(
        {
            "TMPDIR": f"{SANDBOX_ROOT}/tmp",  # noqa: S108 - measured scratch
            "HOME": f"{SANDBOX_ROOT}/home",
            "CODEX_HOME": f"{SANDBOX_ROOT}/codex-home",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return environment


def _memory_file(content: bytes | None) -> int | None:
    if content is None:
        return None
    return private_memory_file(
        content, max_bytes=MAX_AUTH_BYTES, harness="Codex", error_type=CodexIsolationError
    )
