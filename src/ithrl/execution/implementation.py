"""Source identity for workflows that resume a persisted experiment."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ithrl.context import content_digest

_SHARED_PACKAGES = ("adapters", "case", "execution", "grading", "reduce", "results", "runner")
_SHARED_MODULES = (
    "behavior",
    "calibration",
    "context",
    "decisions",
    "experiment",
    "extraction",
    "measurement",
    "mutation",
    "native_materialization",
    "observations",
    "path_safety",
    "preparation",
    "run_state",
    "sampling",
    "statistics",
    "text_sections",
    "timestamps",
    "tool_output_text",
    "workflow",
)


def implementation_digest(*workflows: Path) -> str:
    """Bind the workflow, shared collection and both native normalization paths."""

    def fail(error: OSError) -> None:
        raise error

    root = Path(__file__).parent.parent
    paths = [root / f"{name}.py" for name in _SHARED_MODULES]
    for package in (*workflows, *(root / name for name in _SHARED_PACKAGES)):
        for directory, subdirs, names in package.walk(on_error=fail):
            subdirs[:] = [name for name in subdirs if name != "__pycache__"]
            paths.extend(directory / name for name in names if name.endswith(".py"))
    return content_digest(
        {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths
        }
    )
