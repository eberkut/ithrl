from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import ithrl.runner.codex.runner as codex_module
import ithrl.runner.copilot.runner as copilot_module
from ithrl.runner.codex import CodexRunner
from ithrl.runner.codex.materialize import (
    CodexMaterialization,
    CodexMaterializationError,
    CodexMaterializationErrorCode,
    CodexTurnInput,
)
from ithrl.runner.contracts import (
    CandidateInvalidError,
    CandidateMaterialization,
    PreparedAttempt,
    prepare_candidate,
)
from ithrl.runner.copilot import CopilotRunner
from ithrl.runner.copilot.materialize import (
    CopilotMaterialization,
    CopilotMaterializationError,
    CopilotMaterializationErrorCode,
)
from native_support.codex import _case as codex_case
from native_support.copilot import _case as copilot_case
from unit.runner.codex.test_codex_runner import _attempt as codex_attempt
from unit.runner.codex.test_codex_runner import _runner as codex_runner
from unit.runner.copilot.test_runner import _attempt as copilot_attempt
from unit.runner.copilot.test_runner import _runner as copilot_runner


def _setup(tmp_path: Path, harness: str) -> tuple[CodexRunner | CopilotRunner, PreparedAttempt]:
    if harness == "codex":
        workspace, evidence = codex_case(tmp_path, context_sensitive=True)
        runner = codex_runner(tmp_path, workspace)
        return runner, codex_attempt(evidence, runner)
    source, workspace, evidence = copilot_case(tmp_path, "final-response", context_sensitive=True)
    runner = copilot_runner(tmp_path, source, workspace, target="final-response")[0]
    return runner, copilot_attempt(evidence, runner)


def _removed(attempt: PreparedAttempt) -> PreparedAttempt:
    site = next(
        site
        for site in attempt.evidence.editable_text()
        if site.original_text == "Irrelevant removable context."
    )
    return replace(
        attempt,
        candidate=prepare_candidate(attempt.evidence, attempt.execution_plan, (site.context_id,)),
        phase="search",
        arm="candidate",
    )


@pytest.mark.parametrize("harness", ["codex", "copilot"])
def test_native_materialization_identity_is_pure_and_tracks_effective_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    runner, attempt = _setup(tmp_path, harness)
    removed = _removed(attempt)
    files_before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    def forbidden(*args: object, **kwargs: object) -> Any:
        pytest.fail("materialization identity must not validate or start native execution")

    module = codex_module if harness == "codex" else copilot_module
    monkeypatch.setattr(runner, "_validate_attempt", forbidden)
    monkeypatch.setattr(module, "run_isolated_process", forbidden)
    monkeypatch.setattr(module, f"prepare_{harness}_process", forbidden)
    assert isinstance(runner, CandidateMaterialization)
    original_digest = runner.candidate_materialization_digest(attempt)
    assert len(original_digest) == 64
    other_attempt = replace(attempt, attempt_id=f"attempt-{'0' * 32}")
    assert runner.candidate_materialization_digest(other_attempt) == original_digest
    assert runner.candidate_materialization_digest(removed) != original_digest
    assert runner.candidate_materialization_digest(attempt) == original_digest
    assert runner.validate_candidate(removed) is None
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == (
        files_before
    )
    assert not (tmp_path / "attempts").exists()
    assert list((tmp_path / "output").iterdir()) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "other-model"),
        ("provider", "other-provider"),
        ("effort", "high"),
        ("personality", "friendly"),
        ("base_instructions", "Different base instructions."),
        ("developer_instructions", "Different developer instructions."),
        ("history", ({"role": "user", "content": "Different history."},)),
        ("turn_input", CodexTurnInput(items=({"type": "text", "text": "Different input."},))),
    ],
)
def test_codex_identity_includes_every_materialized_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    runner, attempt = _setup(tmp_path, "codex")
    materialized = codex_module.materialize_codex_attempt(attempt)
    original = runner.candidate_materialization_digest(attempt)
    changed = replace(materialized, **{field: value})
    assert changed != materialized

    def materialize(_attempt: PreparedAttempt) -> CodexMaterialization:
        return changed

    monkeypatch.setattr(runner, "_materialize_candidate", materialize)
    assert runner.candidate_materialization_digest(attempt) != original


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("native_session", b"different exact native bytes\n"),
        ("session_id", "other-session"),
        ("system_message", "Different system instructions."),
        ("system_message", ""),
    ],
)
def test_copilot_identity_includes_every_materialized_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    runner, attempt = _setup(tmp_path, "copilot")
    materialized = copilot_module.materialize_copilot_attempt(attempt)
    original = runner.candidate_materialization_digest(attempt)
    changed = replace(materialized, **{field: value})
    assert changed != materialized

    def materialize(_attempt: PreparedAttempt) -> CopilotMaterialization:
        return changed

    monkeypatch.setattr(runner, "_materialize_candidate", materialize)
    assert runner.candidate_materialization_digest(attempt) != original


@pytest.mark.parametrize("harness", ["codex", "copilot"])
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("code", [code.value for code in CodexMaterializationErrorCode])
def test_materialization_identity_preserves_admission_refusal_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    changed: bool,
    code: str,
) -> None:
    runner, attempt = _setup(tmp_path, harness)
    if changed:
        attempt = _removed(attempt)
    error = (
        CodexMaterializationError(CodexMaterializationErrorCode(code), "reconstruction refused")
        if harness == "codex"
        else CopilotMaterializationError(
            CopilotMaterializationErrorCode(code), "reconstruction refused"
        )
    )

    def refuse(_attempt: PreparedAttempt) -> Any:
        raise error

    module = codex_module if harness == "codex" else copilot_module
    monkeypatch.setattr(module, f"materialize_{harness}_attempt", refuse)
    expected = (
        CandidateInvalidError
        if changed and code in {"missing-trigger", "unsupported-context"}
        else type(error)
    )
    for operation in (runner.validate_candidate, runner.candidate_materialization_digest):
        with pytest.raises(expected):
            operation(attempt)
