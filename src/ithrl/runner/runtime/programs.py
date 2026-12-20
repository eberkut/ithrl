"""Prepare private worker files and verify installed runtime programs."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from ithrl.case import CaseError
from ithrl.case.filesystem import atomic_write_bytes

_MAX_WORKER_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class RuntimeFiles:
    """Apply the same filesystem checks with each harness's own failure type."""

    harness: str
    error_type: type[RuntimeError]

    def private_directory(self, path: Path) -> Path:
        try:
            path.mkdir(mode=0o700)
            metadata = path.lstat()
        except OSError as error:
            raise self.error_type(f"cannot prepare private {self.harness} attempt state") from error
        if not stat.S_ISDIR(metadata.st_mode):
            raise self.error_type(f"{self.harness} attempt state contains an unsafe directory")
        return path

    def program_digest(self, source: Path) -> str:
        return hashlib.sha256(self._read_worker_program(source)).hexdigest()

    def copy_program(self, source: Path, destination: Path, *, expected_digest: str) -> Path:
        content = self._read_worker_program(source)
        if hashlib.sha256(content).hexdigest() != expected_digest:
            raise self.error_type(f"the {self.harness} worker source changed")
        try:
            atomic_write_bytes(destination, content)
            destination.chmod(0o500)
        except (CaseError, OSError) as error:
            raise self.error_type(f"cannot prepare the private {self.harness} worker") from error
        return destination

    def read_executable(self, path: Path) -> tuple[Path, str]:
        if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
            raise ValueError(f"{self.harness} runtime paths must be absolute")
        try:
            target = path.resolve(strict=True)
            metadata = target.stat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o111 == 0:
                raise OSError
            digest = self._executable_digest(target, metadata)
            if file_state(target.stat()) != file_state(metadata):
                raise self.error_type(f"a required {self.harness} runtime executable changed")
        except OSError as error:
            raise self.error_type(
                f"a required {self.harness} runtime executable is unavailable"
            ) from error
        return target, digest

    def _executable_digest(self, target: Path, metadata: os.stat_result) -> str:
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            if file_state(os.fstat(stream.fileno())) != file_state(metadata):
                raise self.error_type(f"a required {self.harness} runtime executable changed")
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
            finished = os.fstat(stream.fileno())
        if file_state(finished) != file_state(metadata):
            raise self.error_type(f"a required {self.harness} runtime executable changed")
        return digest.hexdigest()

    def _read_worker_program(self, source: Path) -> bytes:
        harness, error_type = self.harness, self.error_type
        try:
            resolved = source.resolve(strict=True)
            metadata = resolved.stat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_WORKER_BYTES:
                raise error_type(f"the {harness} worker source is invalid")
            with resolved.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if file_state(opened) != file_state(metadata):
                    raise error_type(f"the {harness} worker source changed while opening")
                content = stream.read(_MAX_WORKER_BYTES + 1)
                finished = os.fstat(stream.fileno())
            if (
                len(content) != metadata.st_size
                or file_state(finished) != file_state(metadata)
                or file_state(resolved.stat()) != file_state(metadata)
            ):
                raise error_type(f"the {harness} worker source changed while it was read")
        except OSError as error:
            raise error_type(f"cannot read the private {harness} worker") from error
        return content


def file_state(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    """Identity and mutable metadata checked around an installation-file read."""

    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )
