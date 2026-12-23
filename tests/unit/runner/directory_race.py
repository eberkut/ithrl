"""Inject a single symlink replacement between inspection and descriptor-relative open."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def swap_directory_on_open(monkeypatch: pytest.MonkeyPatch, nested: Path, external: Path) -> None:
    open_path = os.open

    def swap_before_open(
        path: os.PathLike[str] | str, flags: int, *, dir_fd: int | None = None
    ) -> int:
        if path == nested.name and dir_fd is not None:
            monkeypatch.setattr(os, "open", open_path)
            nested.rmdir()
            nested.symlink_to(external, target_is_directory=True)
        return open_path(path, flags, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap_before_open)
