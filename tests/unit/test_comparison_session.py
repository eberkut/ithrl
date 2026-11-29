"""Comparison profile publication preserves existing directory permissions."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from ithrl.case.contracts import UnsafeCasePathError
from ithrl.cli.compare import prepare_comparison_profile
from ithrl.cli.comparison_session import (
    ComparisonProfile,
    ComparisonSession,
    ComparisonSessionError,
    load_comparison_profile,
    load_comparison_session,
    save_comparison_profile,
)
from ithrl.comparison.contracts import ComparisonConfiguration
from ithrl.experiment import parse_experiment_toml
from ithrl.synthetic import extract_inference


@pytest.fixture
def profile(tmp_path: Path) -> ComparisonProfile:
    workspace = extract_inference(
        Path(__file__).parents[1] / "fixtures/synthetic-trace.json",
        inference_call_id="synthetic-ac-001",
        case_path=tmp_path / "case",
    )
    evidence = workspace.load()
    configuration = ComparisonConfiguration.from_toml(
        f'''objective = "degradation"
minimum_effect = 0.1
seed = 1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400
[reference]
[candidate]
removed_context_ids = ["{evidence.context.nodes[0].id}"]
[calibration]
positive_minimum_matches = 1
negative_maximum_matches = 0
[calibration.reference]
required_valid = 1
max_attempts = 1
[calibration.candidate]
required_valid = 1
max_attempts = 1
[confirmation]
alpha = 0.05
[confirmation.reference]
required_valid = 7
max_attempts = 7
[confirmation.candidate]
required_valid = 7
max_attempts = 7
[limits]
max_provider_calls = 0
max_wall_time_seconds = 100
attempt_timeout_seconds = 1
'''
    )
    result, _ = prepare_comparison_profile(
        workspace,
        configuration,
        None,
        detect=False,
        experiment=parse_experiment_toml(evidence.default_experiment),
    )
    return result


@pytest.mark.parametrize(
    ("field", "path"),
    [("case_path", "relative/case"), ("original_workspace", "/private/../workspace")],
)
def test_profile_requires_canonical_absolute_paths(
    profile: ComparisonProfile, field: str, path: str
) -> None:
    raw = profile.model_dump(mode="json")
    raw[field] = path
    with pytest.raises(ValueError, match="absolute without traversal"):
        ComparisonProfile.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize("field", ["provider", "model", "reasoning_effort", "identity"])
def test_profile_refuses_settings_and_identity_drift(
    profile: ComparisonProfile, field: str
) -> None:
    raw = profile.model_dump(mode="json")
    if field == "identity":
        raw["identity"]["algorithm_digest"] = "a" * 64
    else:
        raw["configuration"][field] = "changed"
    with pytest.raises(ValueError, match=r"differs|identities differ"):
        ComparisonProfile.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize(
    "drift", ["run-directory", "relative-store", "traversal-store", "naive-time"]
)
def test_session_requires_canonical_paths_and_aware_time(
    profile: ComparisonProfile, tmp_path: Path, drift: str
) -> None:
    run_id = "compare-" + "a" * 32
    raw = {
        "run_id": run_id,
        "run_directory": str(profile.case_path / ".runs" / run_id),
        "observation_store": str(tmp_path / "observations.sqlite"),
        "profile": profile.model_dump(mode="json"),
        "started_at": datetime.now(UTC).isoformat(),
    }
    if drift == "run-directory":
        raw["run_directory"] = str(tmp_path / "other-run")
    elif drift == "relative-store":
        raw["observation_store"] = "observations.sqlite"
    elif drift == "traversal-store":
        raw["observation_store"] = str(tmp_path / "nested/../observations.sqlite")
    else:
        raw["started_at"] = "2026-11-28T00:00:00"
    with pytest.raises(
        ValueError, match=r"canonical case|absolute without traversal|aware start time"
    ):
        ComparisonSession.model_validate_json(json.dumps(raw))


def test_existing_profile_save_preserves_exact_bytes_and_refuses_different_inputs(
    profile: ComparisonProfile, tmp_path: Path
) -> None:
    path = tmp_path / "profile.json"
    save_comparison_profile(path, profile)
    original = profile.model_dump_json(indent=4) + "\n\n"
    path.write_text(original)
    save_comparison_profile(path, profile)
    assert path.read_text() == original
    changed = profile.model_copy(update={"original_workspace": tmp_path / "other-workspace"})
    with pytest.raises(ComparisonSessionError, match="already binds different inputs"):
        save_comparison_profile(path, changed)
    assert path.read_text() == original


@pytest.mark.parametrize("unsafe", ["hardlink", "permissions"])
@pytest.mark.skipif(os.name != "posix", reason="POSIX private metadata permissions")
def test_profile_loading_refuses_nonprivate_or_shared_metadata(
    profile: ComparisonProfile, tmp_path: Path, unsafe: str
) -> None:
    path = tmp_path / "profile.json"
    save_comparison_profile(path, profile)
    before = path.read_bytes()
    if unsafe == "hardlink":
        os.link(path, tmp_path / "linked-profile.json")
    else:
        path.chmod(0o644)
    with pytest.raises(ComparisonSessionError, match="cannot load private"):
        load_comparison_profile(path)
    assert path.read_bytes() == before


def test_copied_session_refuses_its_noncanonical_run_directory(
    profile: ComparisonProfile, tmp_path: Path
) -> None:
    run_id = "compare-" + "a" * 32
    session = ComparisonSession(
        run_id=run_id,
        run_directory=profile.case_path / ".runs" / run_id,
        observation_store=tmp_path / "observations.sqlite",
        profile=profile,
        started_at=datetime.now(UTC),
    )
    copied = tmp_path / "copied-run"
    copied.mkdir(mode=0o700)
    path = copied / "comparison-session.json"
    path.write_text(session.model_dump_json())
    path.chmod(0o600)
    before = path.read_bytes()
    with pytest.raises(ComparisonSessionError, match="cannot load canonical") as error:
        load_comparison_session(copied)
    assert error.value.__cause__ is not None
    assert "canonical comparison run" in str(error.value.__cause__)
    assert path.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory permissions")
@pytest.mark.parametrize("existing_destination", [False, True])
def test_profile_refuses_nonprivate_parent_without_changing_it(
    tmp_path: Path, existing_destination: bool
) -> None:
    parent = tmp_path / "shared-project"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    path = parent / "profile.json"
    if existing_destination:
        path.write_bytes(b"existing profile")
        path.chmod(0o600)
    profile = Mock(spec=ComparisonProfile)

    with pytest.raises(UnsafeCasePathError, match="mode 0700"):
        save_comparison_profile(path, cast(ComparisonProfile, profile))

    assert stat.S_IMODE(parent.stat().st_mode) == 0o755
    if existing_destination:
        assert path.read_bytes() == b"existing profile"
    else:
        assert not path.exists()
    profile.model_dump_json.assert_not_called()


def test_profile_creates_missing_private_parents(tmp_path: Path) -> None:
    parent = tmp_path / "private" / "profiles"
    path = parent / "profile.json"
    profile = Mock(spec=ComparisonProfile)
    profile.model_dump_json.return_value = "{}"

    save_comparison_profile(path, cast(ComparisonProfile, profile))

    assert path.read_bytes() == b"{}\n"
    if os.name == "posix":
        assert stat.S_IMODE(parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(parent.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
