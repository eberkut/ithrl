from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).parents[2]
RUNTIME_MODULES = frozenset(
    {
        PurePosixPath("ithrl/__init__.py"),
        PurePosixPath("ithrl/__main__.py"),
        PurePosixPath("ithrl/adapters/__init__.py"),
        PurePosixPath("ithrl/adapters/_jsonl.py"),
        PurePosixPath("ithrl/adapters/codex/__init__.py"),
        PurePosixPath("ithrl/adapters/codex/context.py"),
        PurePosixPath("ithrl/adapters/codex/decisions.py"),
        PurePosixPath("ithrl/adapters/codex/discovery.py"),
        PurePosixPath("ithrl/adapters/codex/parser.py"),
        PurePosixPath("ithrl/adapters/codex/reacquisition.py"),
        PurePosixPath("ithrl/adapters/contracts.py"),
        PurePosixPath("ithrl/adapters/copilot/__init__.py"),
        PurePosixPath("ithrl/adapters/copilot/context.py"),
        PurePosixPath("ithrl/adapters/copilot/decisions.py"),
        PurePosixPath("ithrl/adapters/copilot/discovery.py"),
        PurePosixPath("ithrl/adapters/copilot/parser.py"),
        PurePosixPath("ithrl/adapters/copilot/reacquisition.py"),
        PurePosixPath("ithrl/adapters/errors.py"),
        PurePosixPath("ithrl/adapters/discovery.py"),
        PurePosixPath("ithrl/adapters/registry.py"),
        PurePosixPath("ithrl/adapters/reacquisition.py"),
        PurePosixPath("ithrl/alternatives/__init__.py"),
        PurePosixPath("ithrl/alternatives/authority.py"),
        PurePosixPath("ithrl/alternatives/contracts.py"),
        PurePosixPath("ithrl/alternatives/engine.py"),
        PurePosixPath("ithrl/alternatives/inference.py"),
        PurePosixPath("ithrl/alternatives/preparation.py"),
        PurePosixPath("ithrl/alternatives/results.py"),
        PurePosixPath("ithrl/alternatives/search.py"),
        PurePosixPath("ithrl/alternatives/storage.py"),
        PurePosixPath("ithrl/behavior.py"),
        PurePosixPath("ithrl/calibration.py"),
        PurePosixPath("ithrl/case/__init__.py"),
        PurePosixPath("ithrl/case/contracts.py"),
        PurePosixPath("ithrl/case/evidence.py"),
        PurePosixPath("ithrl/case/filesystem.py"),
        PurePosixPath("ithrl/case/source.py"),
        PurePosixPath("ithrl/case/source_context.py"),
        PurePosixPath("ithrl/case/source_storage.py"),
        PurePosixPath("ithrl/case/storage.py"),
        PurePosixPath("ithrl/cli/__init__.py"),
        PurePosixPath("ithrl/cli/alternatives.py"),
        PurePosixPath("ithrl/cli/compare.py"),
        PurePosixPath("ithrl/cli/comparison_output.py"),
        PurePosixPath("ithrl/cli/comparison_preparation.py"),
        PurePosixPath("ithrl/cli/comparison_session.py"),
        PurePosixPath("ithrl/cli/fuzz.py"),
        PurePosixPath("ithrl/cli/fuzz_run.py"),
        PurePosixPath("ithrl/cli/fuzz_output.py"),
        PurePosixPath("ithrl/cli/fuzz_session.py"),
        PurePosixPath("ithrl/cli/extract.py"),
        PurePosixPath("ithrl/cli/family_runtime.py"),
        PurePosixPath("ithrl/cli/inspect.py"),
        PurePosixPath("ithrl/cli/interactions.py"),
        PurePosixPath("ithrl/cli/ablation.py"),
        PurePosixPath("ithrl/cli/cost.py"),
        PurePosixPath("ithrl/cli/native.py"),
        PurePosixPath("ithrl/cli/output.py"),
        PurePosixPath("ithrl/cli/progress.py"),
        PurePosixPath("ithrl/cli/paths.py"),
        PurePosixPath("ithrl/cli/preparation.py"),
        PurePosixPath("ithrl/cli/sampled.py"),
        PurePosixPath("ithrl/cli/sampled_output.py"),
        PurePosixPath("ithrl/cli/sampled_reduction.py"),
        PurePosixPath("ithrl/cli/sampled_session.py"),
        PurePosixPath("ithrl/cli/shrink.py"),
        PurePosixPath("ithrl/context.py"),
        PurePosixPath("ithrl/comparison/__init__.py"),
        PurePosixPath("ithrl/comparison/contracts.py"),
        PurePosixPath("ithrl/comparison/engine.py"),
        PurePosixPath("ithrl/comparison/preparation.py"),
        PurePosixPath("ithrl/comparison/results.py"),
        PurePosixPath("ithrl/costs.py"),
        PurePosixPath("ithrl/cost_reporting.py"),
        PurePosixPath("ithrl/decisions.py"),
        PurePosixPath("ithrl/execution/__init__.py"),
        PurePosixPath("ithrl/execution/budget.py"),
        PurePosixPath("ithrl/execution/contracts.py"),
        PurePosixPath("ithrl/execution/implementation.py"),
        PurePosixPath("ithrl/execution/preflight.py"),
        PurePosixPath("ithrl/experiment.py"),
        PurePosixPath("ithrl/families/__init__.py"),
        PurePosixPath("ithrl/families/authority.py"),
        PurePosixPath("ithrl/families/collection.py"),
        PurePosixPath("ithrl/families/contracts.py"),
        PurePosixPath("ithrl/families/results.py"),
        PurePosixPath("ithrl/families/storage.py"),
        PurePosixPath("ithrl/extraction.py"),
        PurePosixPath("ithrl/grading/__init__.py"),
        PurePosixPath("ithrl/grading/bundle.py"),
        PurePosixPath("ithrl/grading/contracts.py"),
        PurePosixPath("ithrl/grading/driver.py"),
        PurePosixPath("ithrl/grading/patch_driver.py"),
        PurePosixPath("ithrl/grading/runtime.py"),
        PurePosixPath("ithrl/fuzz/__init__.py"),
        PurePosixPath("ithrl/fuzz/contracts.py"),
        PurePosixPath("ithrl/fuzz/configuration.py"),
        PurePosixPath("ithrl/fuzz/campaign.py"),
        PurePosixPath("ithrl/fuzz/progress.py"),
        PurePosixPath("ithrl/fuzz/deterministic.py"),
        PurePosixPath("ithrl/fuzz/generation.py"),
        PurePosixPath("ithrl/fuzz/sampling.py"),
        PurePosixPath("ithrl/fuzz/simplify.py"),
        PurePosixPath("ithrl/fuzz/statistics.py"),
        PurePosixPath("ithrl/measurement.py"),
        PurePosixPath("ithrl/inspection.py"),
        PurePosixPath("ithrl/interactions/__init__.py"),
        PurePosixPath("ithrl/interactions/authority.py"),
        PurePosixPath("ithrl/interactions/contracts.py"),
        PurePosixPath("ithrl/interactions/engine.py"),
        PurePosixPath("ithrl/interactions/inference.py"),
        PurePosixPath("ithrl/interactions/preparation.py"),
        PurePosixPath("ithrl/interactions/results.py"),
        PurePosixPath("ithrl/interactions/storage.py"),
        PurePosixPath("ithrl/ablation/__init__.py"),
        PurePosixPath("ithrl/ablation/authority.py"),
        PurePosixPath("ithrl/ablation/contracts.py"),
        PurePosixPath("ithrl/ablation/engine.py"),
        PurePosixPath("ithrl/ablation/inference.py"),
        PurePosixPath("ithrl/ablation/preparation.py"),
        PurePosixPath("ithrl/ablation/results.py"),
        PurePosixPath("ithrl/ablation/storage.py"),
        PurePosixPath("ithrl/native_materialization.py"),
        PurePosixPath("ithrl/mutation.py"),
        PurePosixPath("ithrl/observations.py"),
        PurePosixPath("ithrl/path_safety.py"),
        PurePosixPath("ithrl/preparation.py"),
        PurePosixPath("ithrl/reacquisition.py"),
        PurePosixPath("ithrl/reduce/__init__.py"),
        PurePosixPath("ithrl/reduce/contracts.py"),
        PurePosixPath("ithrl/reduce/engine.py"),
        PurePosixPath("ithrl/reduce/search.py"),
        PurePosixPath("ithrl/results/__init__.py"),
        PurePosixPath("ithrl/results/models.py"),
        PurePosixPath("ithrl/results/inspection.py"),
        PurePosixPath("ithrl/results/storage.py"),
        PurePosixPath("ithrl/results/summary.py"),
        PurePosixPath("ithrl/results/validation.py"),
        PurePosixPath("ithrl/run_state.py"),
        PurePosixPath("ithrl/sampled_run_metadata.py"),
        PurePosixPath("ithrl/sampling.py"),
        PurePosixPath("ithrl/text_sections.py"),
        PurePosixPath("ithrl/tool_output_text.py"),
        PurePosixPath("ithrl/runner/__init__.py"),
        PurePosixPath("ithrl/runner/contracts.py"),
        PurePosixPath("ithrl/runner/model_identity.py"),
        PurePosixPath("ithrl/runner/codex/__init__.py"),
        PurePosixPath("ithrl/runner/codex/capability.py"),
        PurePosixPath("ithrl/runner/codex/configuration.py"),
        PurePosixPath("ithrl/runner/codex/isolation.py"),
        PurePosixPath("ithrl/runner/codex/materialize.py"),
        PurePosixPath("ithrl/runner/codex/policy.py"),
        PurePosixPath("ithrl/runner/codex/protocol.py"),
        PurePosixPath("ithrl/runner/codex/protocol_contracts.py"),
        PurePosixPath("ithrl/runner/codex/relay.py"),
        PurePosixPath("ithrl/runner/codex/runner.py"),
        PurePosixPath("ithrl/runner/codex/runtime_configuration.py"),
        PurePosixPath("ithrl/runner/codex/schema.py"),
        PurePosixPath("ithrl/runner/codex/transcript.py"),
        PurePosixPath("ithrl/runner/codex/worker.py"),
        PurePosixPath("ithrl/runner/copilot/__init__.py"),
        PurePosixPath("ithrl/runner/copilot/capability.py"),
        PurePosixPath("ithrl/runner/copilot/configuration.py"),
        PurePosixPath("ithrl/runner/copilot/isolation.py"),
        PurePosixPath("ithrl/runner/copilot/materialize.py"),
        PurePosixPath("ithrl/runner/copilot/policy.py"),
        PurePosixPath("ithrl/runner/copilot/protocol/__init__.py"),
        PurePosixPath("ithrl/runner/copilot/protocol/contracts.py"),
        PurePosixPath("ithrl/runner/copilot/protocol/decoding.py"),
        PurePosixPath("ithrl/runner/copilot/protocol/parser.py"),
        PurePosixPath("ithrl/runner/copilot/protocol/state.py"),
        PurePosixPath("ithrl/runner/copilot/runner.py"),
        PurePosixPath("ithrl/runner/copilot/sdk_runtime.py"),
        PurePosixPath("ithrl/runner/copilot/worker.py"),
        PurePosixPath("ithrl/runner/evidence.py"),
        PurePosixPath("ithrl/runner/fake.py"),
        PurePosixPath("ithrl/runner/registry.py"),
        PurePosixPath("ithrl/runner/runtime/__init__.py"),
        PurePosixPath("ithrl/runner/runtime/certificates.py"),
        PurePosixPath("ithrl/runner/runtime/contracts.py"),
        PurePosixPath("ithrl/runner/runtime/output.py"),
        PurePosixPath("ithrl/runner/runtime/probes.py"),
        PurePosixPath("ithrl/runner/runtime/process.py"),
        PurePosixPath("ithrl/runner/runtime/programs.py"),
        PurePosixPath("ithrl/runner/runtime/protection.py"),
        PurePosixPath("ithrl/runner/runtime/state.py"),
        PurePosixPath("ithrl/runner/validation.py"),
        PurePosixPath("ithrl/synthetic.py"),
        PurePosixPath("ithrl/statistics.py"),
        PurePosixPath("ithrl/timestamps.py"),
        PurePosixPath("ithrl/workflow.py"),
    }
)

SKILL_FILES = ("SKILL.md", "references/workflows.md")
RUNTIME_ASSETS = frozenset({PurePosixPath("ithrl/examples/synthetic-trace.json")})
SKILL_ASSETS = frozenset(PurePosixPath("ithrl/.agents/skills/ithrl", name) for name in SKILL_FILES)
PUBLIC_EXAMPLES = frozenset(
    PurePosixPath("examples/fuzz", name)
    for name in ("codex.jsonl", "copilot.jsonl", "campaign.toml")
)
PUBLIC_DOCS = frozenset(
    PurePosixPath("docs", name)
    for name in (
        "index.md",
        "getting-started.md",
        "agent-skill.md",
        "inspection.md",
        "native-runs.md",
        "reduction.md",
        "fuzzing.md",
        "comparison.md",
        "selections.md",
        "alternatives.md",
        "interactions.md",
        "ablation.md",
        "results.md",
        "recovery.md",
        "costs.md",
        "cli.md",
        "troubleshooting.md",
        "measurements.md",
        "architecture.md",
        "third-party-notices.txt",
    )
) | frozenset(
    PurePosixPath("docs", directory, path.name)
    for directory in ("decisions", "research")
    for path in (PROJECT_ROOT / "docs" / directory).glob("*.md")
)
PUBLIC_DOCS |= frozenset(
    PurePosixPath("docs/branding", name)
    for name in (
        "branding.css",
        "ithrl-icon.svg",
        "ithrl-favicon.svg",
        "ithrl-logo.png",
        "ithrl-social.png",
        "ithrl-logo-light.svg",
        "ithrl-logo-dark.svg",
    )
)


@pytest.fixture(scope="module")
def distributions(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    configured_output = os.environ.get("ITHRL_DIST_DIR")
    if configured_output is None:
        output = tmp_path_factory.mktemp("distributions")
        _build(output, "--sdist", "--wheel", cwd=PROJECT_ROOT)
    else:
        output = Path(configured_output).resolve()
    return _one_distribution(output, "*.whl"), _one_distribution(output, "*.tar.gz")


def _build(output: Path, *args: str, cwd: Path) -> None:
    constraints = _run("uv", "export", "--locked", "--only-group", "build", cwd=PROJECT_ROOT)
    _run(
        "uv",
        "build",
        *args,
        "--no-sources",
        "--build-constraints",
        "-",
        "--require-build-hashes",
        "--out-dir",
        str(output),
        cwd=cwd,
        stdin=constraints.stdout,
    )


def test_wheel_contains_only_runtime_package_and_metadata(
    distributions: tuple[Path, Path],
) -> None:
    wheel, _ = distributions
    with zipfile.ZipFile(wheel) as archive:
        members = tuple(PurePosixPath(name) for name in archive.namelist())

    packaged_modules = {member for member in members if member.suffix == ".py"}
    roots = {member.parts[0] for member in members}

    assert packaged_modules == RUNTIME_MODULES
    assert {member for member in members if member.parts[0] == "ithrl"} == (
        RUNTIME_MODULES | RUNTIME_ASSETS | SKILL_ASSETS
    )
    assert "ithrl" in roots
    assert len(roots) == 2
    assert any(root.endswith(".dist-info") for root in roots)
    assert any(member.name == "entry_points.txt" for member in members)
    assert any(member.name == "LICENSE" for member in members)
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert _wheel_version(wheel) == project["project"]["version"]
    with zipfile.ZipFile(wheel) as archive:
        metadata_path = next(
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        )
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
        for name in SKILL_FILES:
            assert (
                archive.read(f"ithrl/.agents/skills/ithrl/{name}")
                == (PROJECT_ROOT / "skills/ithrl" / name).read_bytes()
            )
    assert metadata["Summary"] == project["project"]["description"]
    assert metadata["Requires-Python"] == ">=3.12"
    assert metadata["License-Expression"] == "Apache-2.0"
    assert metadata["Description-Content-Type"] == "text/markdown"
    assert metadata["Author"] == "Vincent Morel"
    assert metadata["Author-email"] is None
    assert set(metadata.get_all("Classifier", [])) == set(project["project"]["classifiers"])
    assert set(metadata.get_all("Project-URL", [])) == {
        f"{label}, {url}" for label, url in project["project"]["urls"].items()
    }
    _assert_no_private_or_checkout_content(members)


def test_sdist_contains_all_inputs_needed_to_rebuild_the_wheel(
    distributions: tuple[Path, Path],
) -> None:
    _, sdist = distributions
    with tarfile.open(sdist) as archive:
        members = tuple(PurePosixPath(member.name) for member in archive.getmembers())
        for name in SKILL_FILES:
            source = archive.extractfile(f"{members[0].parts[0]}/skills/ithrl/{name}")
            assert source is not None
            with source:
                assert source.read() == (PROJECT_ROOT / "skills/ithrl" / name).read_bytes()

    relative_members = tuple(PurePosixPath(*member.parts[1:]) for member in members)
    expected_files = {PurePosixPath("src", module) for module in RUNTIME_MODULES}

    assert {
        PurePosixPath("LICENSE"),
        PurePosixPath("CHANGELOG.md"),
        PurePosixPath("README.md"),
        PurePosixPath("ROADMAP.md"),
        PurePosixPath("CONTRIBUTING.md"),
        PurePosixPath("pyproject.toml"),
    } <= set(relative_members)
    assert {member for member in relative_members if member.parts[0] == "docs"} == PUBLIC_DOCS
    assert {
        member for member in relative_members if member.parts[0] == "examples"
    } == PUBLIC_EXAMPLES
    assert {member for member in relative_members if member.parts[0] == "skills"} == {
        PurePosixPath("skills/ithrl", name) for name in SKILL_FILES
    }
    packaged_sources = {
        member
        for member in relative_members
        if member.parts[:2] == ("src", "ithrl") and member.suffix == ".py"
    }
    assert packaged_sources == expected_files
    assert {member for member in relative_members if member.parts[:2] == ("src", "ithrl")} == (
        expected_files | {PurePosixPath("src", asset) for asset in RUNTIME_ASSETS}
    )
    assert {member.parts[0] for member in relative_members if member.parts} <= {
        ".gitignore",
        "LICENSE",
        "CHANGELOG.md",
        "PKG-INFO",
        "README.md",
        "ROADMAP.md",
        "CONTRIBUTING.md",
        "pyproject.toml",
        "src",
        "docs",
        "examples",
        "skills",
    }
    _assert_no_private_or_checkout_content(relative_members)


@pytest.mark.parametrize("origin", ["wheel", "sdist"])
def test_clean_install_completes_credential_free_workflow(
    distributions: tuple[Path, Path], tmp_path: Path, origin: str
) -> None:
    wheel, sdist = distributions
    expected_version = _wheel_version(wheel)
    if origin == "sdist":
        wheel = _rebuild_wheel(sdist, tmp_path)
        assert _wheel_version(wheel) == expected_version
    _assert_installed_workflow(wheel, tmp_path, expected_version)


def _rebuild_wheel(sdist: Path, tmp_path: Path) -> Path:
    source_parent = tmp_path / "source"
    source_parent.mkdir()
    with tarfile.open(sdist) as archive:
        archive.extractall(source_parent, filter="data")
    extracted_roots = tuple(source_parent.iterdir())
    assert len(extracted_roots) == 1
    source_root = extracted_roots[0]

    rebuilt = tmp_path / "rebuilt"
    _build(rebuilt, "--wheel", str(source_root), cwd=tmp_path)
    return _one_distribution(rebuilt, "*.whl")


def _installed_environment(runtime: Path) -> dict[str, str]:
    child_environment = {
        name: os.environ[name]
        for name in (
            "COMSPEC",
            "LANG",
            "LC_ALL",
            "PATH",
            "PATHEXT",
            "SYSTEMROOT",
            "TEMP",
            "TERM",
            "TMP",
            "TMPDIR",
            "WINDIR",
        )
        if name in os.environ
    }
    child_environment["NO_COLOR"] = "1"
    child_environment["XDG_DATA_HOME"] = str(runtime / "data")
    child_environment["WIN_PD_OVERRIDE_LOCAL_APPDATA"] = str(runtime / "data")
    child_environment["WIN_PD_OVERRIDE_APPDATA"] = str(runtime / "data")
    child_environment["HOME"] = str(runtime / "home")
    return child_environment


def _assert_installed_workflow(wheel: Path, tmp_path: Path, expected_version: str) -> None:
    environment = tmp_path / "environment"
    _run("uv", "venv", "--python", sys.executable, str(environment), cwd=tmp_path)
    executable = environment / ("Scripts/ithrl.exe" if os.name == "nt" else "bin/ithrl")
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    _run("uv", "pip", "install", "--python", str(python), str(wheel), cwd=tmp_path)

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    case = runtime / "case"
    child_environment = _installed_environment(runtime)
    _run(
        str(python),
        "-I",
        "-c",
        "import sys\nfrom pathlib import Path\nfrom platformdirs import user_data_path\n"
        "assert user_data_path('ithrl').is_relative_to(Path(sys.argv[1]))\n",
        str(runtime / "data"),
        cwd=runtime,
        env=child_environment,
    )

    help_result = _run(str(executable), "--help", cwd=runtime, env=child_environment)
    assert "Test how agent context affects a model decision" in help_result.stdout
    version_result = _run(str(executable), "--version", cwd=runtime, env=child_environment)
    assert version_result.stdout == f"ithrl {expected_version}\n"
    for arguments, option, choices in (
        (("inspect", "interaction", "result.json"), "--cell", ("11", "10", "01", "00")),
        (("prepare", "interaction", "case"), "--direction", ("positive", "negative")),
    ):
        private = "PRIVATE-REJECTED-CHOICE"
        invalid = _run(
            str(executable),
            *arguments,
            option,
            private,
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
            expected_exits=(2,),
        )
        report = json.loads(invalid.stdout)
        assert report["error_code"] == "invalid-command-line"
        assert option in report["message"]
        assert all(choice in report["message"] for choice in choices)
        assert private not in invalid.stdout + invalid.stderr
    skill_result = _run(
        str(python),
        "-I",
        "-c",
        "import json\nfrom importlib.resources import files\n"
        "skill = files('ithrl').joinpath('.agents/skills/ithrl')\n"
        "print(json.dumps({name: skill.joinpath(name).read_bytes().hex() for name in "
        f"{SKILL_FILES!r}}}))\n",
        cwd=runtime,
        env=child_environment,
    )
    assert json.loads(skill_result.stdout) == {
        name: (PROJECT_ROOT / "skills/ithrl" / name).read_bytes().hex() for name in SKILL_FILES
    }
    extract_help = _run(str(executable), "extract", "--help", cwd=runtime, env=child_environment)
    assert "--example" in extract_help.stdout
    completion = _run(
        str(executable),
        cwd=runtime,
        env=child_environment | {"_ITHRL_COMPLETE": "source_zsh"},
    )
    assert "#compdef ithrl" in completion.stdout
    extract_result = _run(
        str(executable),
        "extract",
        "--example",
        "--output",
        str(case),
        cwd=runtime,
        env=child_environment,
    )
    assert "No network requests or provider calls" in extract_result.stdout
    repeated = _run(
        str(executable),
        "extract",
        "--example",
        "--output",
        str(case),
        "--format",
        "json",
        cwd=runtime,
        env=child_environment,
        expected_exits=(2,),
    )
    assert json.loads(repeated.stdout)["error_code"] == "case-exists"
    dry_run = _run(
        str(executable),
        "shrink",
        str(case),
        "--dry-run",
        "--format",
        "json",
        cwd=runtime,
        env=child_environment,
    )
    assert json.loads(dry_run.stdout)["status"] == "ready"
    shrink_result = _run(
        str(executable),
        "shrink",
        str(case),
        cwd=runtime,
        env=child_environment,
    )
    assert "1-minimal; all valid single removals tested" in shrink_result.stdout
    assert "No network requests or provider calls" in shrink_result.stdout
    (summary_path,) = (case / "results").glob("*/summary.json")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["confirmation_result"] == "confirmed-preserving"
    assert summary["provider_calls"] == summary["actions_executed"] == 0
    request = json.loads((summary_path.parent / "request.json").read_text(encoding="utf-8"))
    assert [item["content"] for item in request["input"]] == ["A", "C"]
    inspected = _run(
        str(executable),
        "inspect",
        "retained",
        str(case),
        "--result",
        str(summary_path.parent),
        "--format",
        "json",
        cwd=runtime,
        env=child_environment,
    )
    report = json.loads(inspected.stdout)
    assert report["command"] == "inspect"
    assert report["confirmation"]["status"] == "confirmed-preserving"
    assert report["candidate_digest"] == summary["candidate_digest"]
    assert all("text" not in node for node in report["nodes"])
    _assert_installed_costs(python, runtime, child_environment, summary)
    _assert_installed_sampled_inspection(python, case, runtime, child_environment)
    _assert_installed_preparation(executable, runtime, child_environment)
    _assert_installed_resume(executable, runtime, child_environment)
    _run(
        str(python),
        "-c",
        "from importlib.util import find_spec\n"
        "assert find_spec('scipy') is None\n"
        "from ithrl.fuzz.statistics import require_fuzz_numerics\n"
        "try:\n"
        "    require_fuzz_numerics()\n"
        "except ImportError as error:\n"
        "    assert 'ithrl[fuzz]' in str(error)\n"
        "else:\n"
        "    raise AssertionError('missing optional numerical dependency was accepted')\n",
        cwd=runtime,
        env=child_environment,
    )


def _assert_installed_costs(
    python: Path, runtime: Path, environment: dict[str, str], summary: dict[str, str]
) -> None:
    pricing = runtime / "pricing.json"
    pricing.write_text(
        json.dumps(
            {
                "provider": "openai",
                "model": "gpt-6.1-sol",
                "as_of": "2026-11-19T00:00:00Z",
                "context": {"service_tier": "default"},
                "recorded_source": {
                    "provider": "fixture",
                    "model": "fixture",
                    "endpoint": "https://example.invalid/inference",
                },
            }
        )
    )
    pricing.chmod(0o600)
    deny = (
        "import socket, subprocess\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('cost reporting attempted network or process execution')\n"
        "socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = forbidden\n"
        "subprocess.Popen = forbidden\n"
        "from ithrl.cli import app\n"
        "app()\n"
    )
    recorded = runtime / "recorded-costs.json"
    created = _run(
        str(python),
        "-I",
        "-c",
        deny,
        "cost",
        str(runtime / "data/ithrl/observations.sqlite"),
        "--case-digest",
        summary["case_digest"],
        "--experiment-digest",
        summary["experiment_digest"],
        "--pricing",
        str(pricing),
        "--output",
        str(recorded),
        "--format",
        "json",
        cwd=runtime,
        env=environment,
    )
    report = json.loads(created.stdout)
    assert report["mode"] == "recorded-usage"
    assert report["summary"]["subtotal_usd"] == "0"
    assert report["summary"]["known_zero_provider_observations"] > 0
    usage = runtime / "usage.json"
    usage.write_text(
        json.dumps(
            {
                "input_tokens": 1000,
                "output_tokens": 100,
                "cached_input_tokens": 200,
                "cache_write_tokens": 0,
            }
        )
    )
    usage.chmod(0o600)
    scenario = runtime / "scenario-costs.json"
    hypothetical = _run(
        str(python),
        "-I",
        "-c",
        deny,
        "cost",
        "--scenario",
        str(usage),
        "--pricing",
        str(pricing),
        "--output",
        str(scenario),
        "--format",
        "json",
        cwd=runtime,
        env=environment,
    )
    assert json.loads(hypothetical.stdout)["mode"] == "hypothetical"
    assert json.loads(hypothetical.stdout)["summary"]["subtotal_usd"] == "0.00262"
    pricing.unlink()
    inspect = deny.replace(
        "app()\n",
        "from ithrl.costs import PriceBook\n"
        "from ithrl.observations import ObservationStore\n"
        "PriceBook.__init__ = ObservationStore.__init__ = forbidden\napp()\n",
    )
    saved = _run(
        str(python),
        "-I",
        "-c",
        inspect,
        "inspect",
        "costs",
        str(recorded),
        "--format",
        "json",
        cwd=runtime,
        env=environment,
    )
    assert json.loads(saved.stdout) == report


def _assert_installed_sampled_inspection(
    python: Path, case: Path, runtime: Path, environment: dict[str, str]
) -> None:
    """Inspect a saved sampled result after its external state has been removed."""
    from ithrl.case import CaseWorkspace
    from ithrl.cli.sampled_session import save_cli_result, save_cli_session
    from ithrl.experiment import (
        ExperimentDefinition,
        FakeRunnerConfig,
        SampledCalibrationPhase,
        SampledConfirmationPhase,
        SampledExperimentDefinition,
        SampledReductionPlan,
        SampledSearchPhase,
        SamplingArmTarget,
    )
    from ithrl.observations import ObservationStore, SamplingBudgetAllowance
    from ithrl.reduce import SampledReductionCheckpoint
    from ithrl.results import SampledReductionEvidence
    from ithrl.run_state import SampledRunStateFile, SamplingBudgetApproval
    from ithrl.runner import prepare_candidate
    from ithrl.sampled_run_metadata import SampledRunMetadata
    from ithrl.workflow import prepare_experiment

    workspace = CaseWorkspace.open(case)
    evidence = workspace.load()
    default = ExperimentDefinition.from_toml(evidence.default_experiment)
    assert isinstance(default.runner, FakeRunnerConfig)
    arm = SamplingArmTarget(required_valid=1, max_attempts=1)
    reduction = SampledReductionPlan(
        search=SampledSearchPhase(original=arm, candidate=arm),
        confirmation=SampledConfirmationPhase(
            original=arm, candidate=arm, one_sided_confidence=0.95
        ),
        margin=0.2,
        freshness_seconds=60,
    )
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=default.runner,
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
        reduction=reduction,
    )
    prepared = prepare_experiment(evidence, experiment=experiment)
    candidate = prepare_candidate(evidence, prepared.execution_plan)
    now = datetime(2026, 10, 7, tzinfo=UTC)
    store = ObservationStore(runtime / "sampled-observations.sqlite")
    store.initialize()
    state_file = SampledRunStateFile.create(
        case_root=case,
        run_id="installed-sampled",
        store=store,
        started_at=now,
        original_identity=prepared.identity,
        original_candidate_digest=candidate.digest,
        provider_calls_per_attempt=0,
        approval=SamplingBudgetApproval(
            approval_id="offline-fixture",
            approved_at=now,
            allowance=SamplingBudgetAllowance(
                run_id="installed-sampled",
                max_provider_calls=0,
                max_wall_time_seconds=300,
                max_candidate_comparisons=1,
                confirmation_provider_calls=0,
                confirmation_runner_seconds=60,
            ),
        ),
    )
    checkpoint = SampledReductionCheckpoint(
        reduction=reduction,
        original_identity=prepared.identity,
        original_candidate_digest=candidate.digest,
        best_candidate_digest=candidate.digest,
        removed_context_ids=(),
    )
    with state_file.acquire_lock(store):
        state = state_file.save_checkpoint(store, checkpoint)
    session = SampledRunMetadata(
        run_id=state.run_id,
        run_directory=state_file.path.parent,
        source_case=case,
        original_workspace=runtime / "unavailable-original-workspace",
        observation_store=store.path,
        experiment=experiment,
        execution_metadata=prepared.execution_plan.inspection_metadata,
        original_identity=prepared.identity,
        started_at=now,
    )
    save_cli_session(state_file.path.parent, session)
    result = SampledReductionEvidence(
        checkpoint=checkpoint,
        search_result="search-incomplete",
        selected_candidate_digest=candidate.digest,
        selected_at=now,
    )
    destination = save_cli_result(
        workspace,
        evidence,
        state,
        store,
        result,
        session,
        {
            "schema_version": 1,
            "kind": "sampled",
            "command": "shrink",
            "plan_digest": prepared.execution_plan.digest,
            "target": experiment.target.type,
            "original_context_count": len(evidence.context.nodes),
            "retained_context_count": len(evidence.context.nodes),
            "removed_context_count": 0,
            "search_result": result.search_result,
            "confirmation_result": result.confirmation_result,
            "margin": reduction.margin,
            "one_sided_confidence": reduction.confirmation.one_sided_confidence,
        },
    )
    shutil.rmtree(case / ".runs")
    store.path.unlink()
    before = {path: path.read_bytes() for path in case.rglob("*") if path.is_file()}
    inspected = _run(
        str(python),
        "-I",
        "-c",
        "import socket, subprocess\n"
        "from ithrl.cli import app\n"
        "from ithrl.observations import ObservationStore\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('inspection attempted execution or database access')\n"
        "socket.socket = subprocess.Popen = ObservationStore.__init__ = forbidden\n"
        "app()\n",
        "inspect",
        "retained",
        str(case),
        "--result",
        str(destination),
        "--format",
        "json",
        cwd=runtime,
        env=environment,
    )
    report = json.loads(inspected.stdout)
    assert report["mode"] == "sampled"
    assert report["candidate_digest"] == candidate.digest
    assert report["execution_plan_digest"] == prepared.execution_plan.digest
    assert (
        report["reconstruction_method"] == prepared.runner.capability_profile.reconstruction_method
    )
    assert report["capture_type"] == "provider-request"
    assert report["candidate_materialization"] == "exact-request"
    assert report["declared_policy"] == session.execution_metadata.declared_policy.model_dump()
    assert report["resource_limits"] == session.resource_limits.model_dump()
    assert report["recorded_policy_evidence"]["observations_with_digest"] == 0
    assert report["recorded_policy_evidence"]["observations_without_digest"] == 0
    assert report["recorded_policy_evidence"]["referenced_observations_unavailable"] == 0
    assert report["recorded_policy_evidence"]["effective_policy_digests"] == []
    assert report["confirmation"]["status"] == "not-run"
    assert report["provider_calls"] == report["actions_executed"] == 0
    assert all("text" not in node for node in report["nodes"])
    assert evidence.manifest.endpoint is not None
    assert evidence.manifest.endpoint not in inspected.stdout
    assert not session.original_workspace.exists()
    assert not store.path.exists()
    assert not session.run_directory.exists()
    assert {path: path.read_bytes() for path in case.rglob("*") if path.is_file()} == before


def _assert_installed_preparation(
    executable: Path, runtime: Path, child_environment: dict[str, str]
) -> None:
    """Exercise installed offline commands with recorded sanitized native facts."""

    from ithrl.case.filesystem import atomic_write_bytes
    from ithrl.cli.native import native_resource_limits
    from ithrl.execution import SafetyPolicy, resolve_execution_plan
    from ithrl.experiment import (
        NativeRunnerConfig,
        SampledCalibrationPhase,
        SampledExperimentDefinition,
        parse_experiment_toml,
    )
    from ithrl.preparation import NativePreparationReceipt
    from native_support import codex, copilot

    for harness in ("codex", "copilot"):
        parent = runtime / f"prepare-{harness}"
        parent.mkdir(mode=0o700)
        if harness == "codex":
            case, evidence = codex._case(parent, context_sensitive=True)
        else:
            _, case, evidence = copilot._case(parent, "final-response", context_sensitive=True)
        source = parent / "passive-source.jsonl"
        atomic_write_bytes(source, evidence.source_artifacts[0].content)
        passive = _run(
            str(executable),
            "inspect",
            "reacquire",
            str(source),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        )
        passive_report = json.loads(passive.stdout)
        assert passive_report["harness"] == harness
        assert passive_report["boundaries"] == []
        assert passive_report["provider_calls"] == passive_report["actions_executed"] == 0
        capability = copilot._capability("final-response")
        if harness == "codex":
            capability = capability.model_copy(
                update={
                    "runner_type": "codex",
                    "harness": "codex",
                    "source_schema": "codex-rollout-jsonl",
                    "reconstruction_method": "codex-app-server-inject-checkpoint-v1",
                    "provider_calls_per_attempt": 4,
                }
            )
        default = parse_experiment_toml(evidence.default_experiment)
        experiment = SampledExperimentDefinition(
            target=default.target,
            oracle=default.oracle,
            runner=NativeRunnerConfig(type=harness, required_capability_digest=capability.digest),
            calibration=SampledCalibrationPhase(
                required_valid=3, minimum_matches=3, max_attempts=3
            ),
        )
        plan = resolve_execution_plan(
            capability,
            experiment,
            evidence=evidence,
            runner_fingerprint="packaging-fixture",
            safety_policy=SafetyPolicy(
                provider_transport="allowed",
                allowed_provider=capability.provider,
                allowed_endpoint=capability.endpoint,
            ),
            resource_limits=native_resource_limits(
                harness,
                max_provider_calls=capability.provider_calls_per_attempt,
                attempt_timeout_seconds=120,
            ),
        )
        assert plan.ready
        assert plan.plan is not None
        # This directory deliberately does not exist: preparation must not inspect it.
        original = parent / "unavailable-original"
        receipt = parent / "preflight.json"
        atomic_write_bytes(
            receipt,
            NativePreparationReceipt.create(plan.plan, experiment, original)
            .model_dump_json()
            .encode(),
        )
        inspected = _run(
            str(executable),
            "inspect",
            "sections",
            str(case.root),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        )
        catalog = next(
            field for field in json.loads(inspected.stdout)["fields"] if len(field["sections"]) >= 2
        )
        settings = parent / "settings.toml"
        policy = (
            'schema_version = 1\nkind = "reduction-preparation"\n'
            "[calibration]\nrequired_valid = 3\nminimum_matches = 3\nmax_attempts = 3\n"
            "[reduction]\nmargin = 0.2\nfreshness_seconds = 7200\n"
            'eligibility_policy = "independent-safe-preaccept-only"\n'
            "[reduction.search.original]\nrequired_valid = 1\nmax_attempts = 1\n"
            "[reduction.search.candidate]\nrequired_valid = 1\nmax_attempts = 1\n"
            "[reduction.confirmation]\none_sided_confidence = 0.95\n"
            "[reduction.confirmation.original]\nrequired_valid = 11\nmax_attempts = 11\n"
            "[reduction.confirmation.candidate]\nrequired_valid = 11\nmax_attempts = 11\n"
            "[sections]\nmax_coarse_comparisons = 1\nmax_fine_comparisons = 1\n"
            "minimum_removed_utf8_bytes = 1\nrequire_criterion_for_confirmation = true\n"
            "stop_when_no_retained_fields = true\n[[sections.fields]]\n"
            f"context_id = {json.dumps(catalog['context_id'])}\n"
            f"content_index = {catalog['content_index']}\n"
            f"section_ids = [{json.dumps(catalog['sections'][0]['id'])}]\n"
        )
        atomic_write_bytes(settings, policy.encode())
        output = parent / "reduction.toml"
        arguments = (
            str(executable),
            "prepare",
            "shrink",
            str(case.root),
            "--preflight",
            str(receipt),
            "--settings",
            str(settings),
            "--output",
            str(output),
            "--max-candidates",
            "2",
            "--max-provider-calls",
            "1000",
            "--max-wall-time",
            "7200",
            "--format",
            "json",
        )
        prepared = _run(*arguments, cwd=runtime, env=child_environment)
        report = json.loads(prepared.stdout)
        generated = parse_experiment_toml(output.read_text())
        assert report["status"] == "prepared"
        assert report["experiment_digest"] == generated.digest
        assert generated.target == default.target
        assert generated.oracle == default.oracle
        assert "--dry-run" in shlex.split(report["next_command"])
        assert "--acknowledge-model-execution" not in shlex.split(report["next_command"])
        assert not original.exists()
        assert not (parent / "observations.sqlite").exists()
        repeated = _run(*arguments, cwd=runtime, env=child_environment, expected_exits=(2,))
        assert json.loads(repeated.stdout)["error_code"] == "preparation-invalid"


@pytest.mark.parametrize("extra", ["fuzz", "all"])
def test_installed_fuzz_feature_provides_exact_numerics(
    distributions: tuple[Path, Path], tmp_path: Path, extra: str
) -> None:
    wheel, _ = distributions
    environment = tmp_path / "fuzz-environment"
    _run("uv", "venv", "--python", sys.executable, str(environment), cwd=tmp_path)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    _run("uv", "pip", "install", "--python", str(python), f"{wheel}[{extra}]", cwd=tmp_path)
    _run(
        str(python),
        "-I",
        "-c",
        "from ithrl.fuzz.statistics import confirm_change\n"
        "from ithrl.fuzz.contracts import FuzzOutcome\n"
        "from ithrl.statistics import BinomialSample\n"
        "result = confirm_change(BinomialSample(20,20), BinomialSample(0,20), "
        "required_original=20, required_mutant=20, alpha=.05, minimum_decrease=.1)\n"
        "assert result.outcome is FuzzOutcome.CONFIRMED_CHANGE\n",
        cwd=tmp_path,
    )


@pytest.mark.parametrize("origin", ["wheel", "sdist"])
@pytest.mark.parametrize("extra", ["compare", "all"])
def test_installed_comparison_collects_confirms_and_inspects(
    distributions: tuple[Path, Path], tmp_path: Path, origin: str, extra: str
) -> None:
    wheel, sdist = distributions
    if origin == "sdist":
        wheel = _rebuild_wheel(sdist, tmp_path)
    environment = tmp_path / "comparison-environment"
    _run("uv", "venv", "--python", sys.executable, str(environment), cwd=tmp_path)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    executable = environment / ("Scripts/ithrl.exe" if os.name == "nt" else "bin/ithrl")
    _run("uv", "pip", "install", "--python", str(python), f"{wheel}[{extra}]", cwd=tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    case = runtime / "case"
    child_environment = _installed_environment(runtime)
    _run(
        str(executable),
        "extract",
        "--example",
        "--output",
        str(case),
        cwd=runtime,
        env=child_environment,
    )
    config = runtime / "comparison.toml"
    config.write_text(
        """schema_version = 1
kind = "comparison"
objective = "repair"
minimum_effect = 0.1
seed = 1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400
[reference]
removed_context_ids = ["ctx-4c4e9663bfd5daae", "ctx-8a6964db1606f4e7"]
[candidate]
removed_context_ids = []
[calibration]
positive_minimum_matches = 2
negative_maximum_matches = 0
[calibration.reference]
required_valid = 2
max_attempts = 2
[calibration.candidate]
required_valid = 2
max_attempts = 2
[confirmation]
alpha = 0.05
[confirmation.reference]
required_valid = 20
max_attempts = 20
[confirmation.candidate]
required_valid = 20
max_attempts = 20
[limits]
max_provider_calls = 0
max_wall_time_seconds = 10000
attempt_timeout_seconds = 1
"""
    )
    config.chmod(0o600)
    arguments = (
        str(executable),
        "compare",
        str(case),
        "--config",
        str(config),
        "--observation-store",
        str(runtime / "observations.sqlite"),
        "--format",
        "json",
    )
    _assert_installed_ablation_preparation(
        python, executable, runtime, child_environment, case, config
    )
    dry = json.loads(_run(*arguments, "--dry-run", cwd=runtime, env=child_environment).stdout)
    assert dry["status"] == "ready"
    assert dry["planned_attempts"] == 44
    pilot = json.loads(
        _run(*arguments, "--calibration-only", cwd=runtime, env=child_environment).stdout
    )
    assert pilot["status"] == "calibrated"
    repeated = json.loads(
        _run(
            str(executable),
            "compare",
            pilot["run_state_path"],
            "--resume",
            "--calibration-only",
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert repeated["status"] == "calibrated"
    assert {k: v for k, v in repeated["usage"].items() if k != "wall_time_seconds"} == {
        k: v for k, v in pilot["usage"].items() if k != "wall_time_seconds"
    }
    assert repeated["usage"]["wall_time_seconds"] >= pilot["usage"]["wall_time_seconds"]
    collected = json.loads(
        _run(
            str(executable),
            "compare",
            pilot["run_state_path"],
            "--resume",
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert collected["status"] == "confirmed-improvement"
    assert collected["difference"] == 1
    assert collected["lower_bound"] > 0.1
    resumed = json.loads(
        _run(
            str(executable),
            "compare",
            collected["run_state_path"],
            "--resume",
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert resumed["status"] == collected["status"]
    assert resumed["usage"] == collected["usage"]
    assert resumed["result_path"] == collected["result_path"]
    for path in runtime.glob("observations.sqlite*"):
        path.unlink()
    inspected = json.loads(
        _run(
            str(executable),
            "inspect",
            "comparison",
            collected["result_path"],
            "--case",
            str(case),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert inspected["source_validation"] == "verified"
    assert inspected["status"] == collected["status"]
    assert inspected["usage"] == collected["usage"]
    _assert_installed_tool_output_text(python, executable, runtime, child_environment)


@dataclass(frozen=True)
class _InstalledFamily:
    python: Path
    executable: Path
    runtime: Path
    environment: dict[str, str]
    case: Path
    original: Path
    profile: Path
    sources: dict[Path, bytes]
    profile_bytes: bytes


def _installed_family_fixture(
    distributions: tuple[Path, Path], tmp_path: Path, *, origin: str, extra: str, workflow: str
) -> _InstalledFamily:
    """Install one artifact and acquire recorded fake execution facts without collecting."""

    wheel, sdist = distributions
    expected_version = _wheel_version(wheel)
    if origin == "sdist":
        wheel = _rebuild_wheel(sdist, tmp_path)
        assert _wheel_version(wheel) == expected_version
    environment = tmp_path / (workflow + "-environment")
    _run("uv", "venv", "--python", sys.executable, str(environment), cwd=tmp_path)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    executable = environment / ("Scripts/ithrl.exe" if os.name == "nt" else "bin/ithrl")
    _run("uv", "pip", "install", "--python", str(python), f"{wheel}[{extra}]", cwd=tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    child_environment = _installed_environment(runtime)
    identity = _run(
        str(python),
        "-I",
        "-c",
        "import json, sys, ithrl\n"
        "from importlib.metadata import version\n"
        "from pathlib import Path\n"
        "package = Path(ithrl.__file__).resolve()\n"
        "assert package.is_relative_to(Path(sys.argv[1]).resolve())\n"
        "assert not package.is_relative_to(Path(sys.argv[2]).resolve())\n"
        "assert all(not Path(p).resolve().is_relative_to(Path(sys.argv[2]).resolve()) "
        "for p in sys.path if p)\n"
        "print(json.dumps({'version': version('ithrl')}))\n",
        str(environment),
        str(PROJECT_ROOT),
        cwd=runtime,
        env=child_environment,
    )
    assert json.loads(identity.stdout)["version"] == expected_version
    assert _run(str(executable), "--version", cwd=runtime, env=child_environment).stdout == (
        f"ithrl {expected_version}\n"
    )
    case = runtime / "case"
    _run(
        str(executable),
        "extract",
        "--example",
        "--output",
        str(case),
        cwd=runtime,
        env=child_environment,
    )
    original = runtime / "protected-original"
    original.mkdir(mode=0o700)
    source_configuration = runtime / "comparison.toml"
    # Installed-artifact smoke checks behavior, not budget timing. Use the same
    # generous clock headroom as the installed comparison workflow.
    source_configuration.write_text(
        """schema_version = 1
kind = "comparison"
objective = "repair"
minimum_effect = 0.1
seed = 1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400
[reference]
removed_context_ids = ["ctx-4c4e9663bfd5daae", "ctx-8a6964db1606f4e7"]
[candidate]
removed_context_ids = []
[calibration]
positive_minimum_matches = 2
negative_maximum_matches = 0
[calibration.reference]
required_valid = 2
max_attempts = 2
[calibration.candidate]
required_valid = 2
max_attempts = 2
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
max_wall_time_seconds = 10000
attempt_timeout_seconds = 1
"""
    )
    source_configuration.chmod(0o600)
    profile = runtime / "source-profile.json"
    detected = json.loads(
        _run(
            str(executable),
            "compare",
            str(case),
            "--config",
            str(source_configuration),
            "--original-workspace",
            str(original),
            "--detect-capabilities",
            "--profile",
            str(profile),
            "--observation-store",
            str(runtime / "unused-acquisition.sqlite"),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert detected["status"] == "detected"
    assert detected["harness_started"] is False
    assert not tuple(runtime.glob("unused-acquisition.sqlite*"))
    sources = {path: path.read_bytes() for path in case.rglob("*") if path.is_file()}
    profile_bytes = profile.read_bytes()
    return _InstalledFamily(
        python,
        executable,
        runtime,
        child_environment,
        case,
        original,
        profile,
        sources,
        profile_bytes,
    )


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(("origin", "extra"), [("wheel", "alternatives"), ("sdist", "all")])
def test_installed_alternatives_discovers_reviews_confirms_and_inspects(
    distributions: tuple[Path, Path], tmp_path: Path, origin: str, extra: str
) -> None:
    """Exercise both artifact paths and numerical extras with two complete fake runs."""

    installed = _installed_family_fixture(
        distributions, tmp_path, origin=origin, extra=extra, workflow="alternatives"
    )
    python, executable, runtime = installed.python, installed.executable, installed.runtime
    child_environment = installed.environment
    case, original, profile = installed.case, installed.original, installed.profile
    sources, profile_bytes = installed.sources, installed.profile_bytes
    plan = runtime / "alternatives-plan"
    prepared = json.loads(
        _run(
            str(executable),
            "prepare",
            "alternatives",
            str(case),
            "--profile",
            str(profile),
            "--output",
            str(plan),
            "--margin",
            "0.5",
            "--alpha",
            "0.05",
            "--original-samples",
            "7",
            "--candidate-samples",
            "7",
            "--seed",
            "1",
            "--freshness",
            "86400",
            "--max-provider-calls",
            "0",
            "--max-wall-time",
            "10000",
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert prepared["reference"] == "full-original-unedited"
    assert prepared["provider_calls"] == prepared["actions_executed"] == 0
    assert prepared["maximum_attempts"] == 91
    store = runtime / "alternatives-observations.sqlite"
    discover = (str(executable), "alternatives", "discover", str(plan))
    dry = json.loads(
        _run(
            *discover,
            "--dry-run",
            "--observation-store",
            str(store),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert dry == prepared
    assert not tuple(runtime.glob("alternatives-observations.sqlite*"))
    assert not (case / ".runs").exists()
    refused = json.loads(
        _run(
            *discover,
            "--observation-store",
            str(original / "forbidden.sqlite"),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
            expected_exits=(2,),
        ).stdout
    )
    assert refused["status"] == "refused"
    assert not tuple(original.iterdir())
    assert not (case / ".runs").exists()
    review = json.loads(
        _run(
            *discover,
            "--observation-store",
            str(store),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert review["phase"] == "review"
    assert 1 <= review["selected_members"] <= 2
    assert all(member["confirmed"] is None for member in review["members"])
    run = case / ".runs" / review["run_id"]
    snapshot = case / "results" / f"{review['run_id']}.json"
    inspected = json.loads(
        _run(
            str(executable),
            "inspect",
            "alternatives",
            str(run),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert inspected == review
    review_observations = _observation_count(store)
    resumed = json.loads(
        _run(
            str(executable),
            "alternatives",
            "resume",
            str(run),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert resumed["phase"] == "review"
    assert resumed["usage"] == review["usage"]
    assert _observation_count(store) == review_observations
    complete = json.loads(
        _run(
            str(executable),
            "alternatives",
            "confirm",
            str(run),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert complete["phase"] == "complete"
    assert complete["selected_members"] == review["selected_members"]
    for member in complete["members"]:
        assert member["confirmed"] is True
        assert member["difference"] == 0
        assert member["lower_bound"] >= -0.5
        assert member["removed_context_count"] > 0
    assert all(value == 0 for value in complete["usage"].values())
    saved = snapshot.read_bytes()
    complete_observations = _observation_count(store)
    assert complete_observations > review_observations
    terminal = json.loads(
        _run(
            str(executable),
            "alternatives",
            "resume",
            str(run),
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert terminal == complete
    assert snapshot.read_bytes() == saved
    assert _observation_count(store) == complete_observations
    for database in runtime.glob("alternatives-observations.sqlite*"):
        database.unlink()
    offline = json.loads(
        _run(
            str(executable),
            "inspect",
            "alternatives",
            str(snapshot),
            "--member",
            "1",
            "--format",
            "json",
            cwd=runtime,
            env=child_environment,
        ).stdout
    )
    assert offline["members"] == complete["members"][:1]
    assert offline["usage"] == complete["usage"]
    validated = _run(
        str(python),
        "-I",
        "-c",
        "import sqlite3, sys\n"
        "from pathlib import Path\n"
        "from ithrl.alternatives.results import load_alternatives_result\n"
        "from ithrl.case import CaseWorkspace\n"
        "from ithrl.observations import ObservationStore\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('offline inspection opened an observation database')\n"
        "sqlite3.connect = ObservationStore.__init__ = forbidden\n"
        "result = load_alternatives_result(Path(sys.argv[1]))\n"
        "result.validate_for_case(CaseWorkspace(Path(sys.argv[2])).load())\n",
        str(snapshot),
        str(case),
        cwd=runtime,
        env=child_environment,
    )
    assert validated.stdout == ""
    assert not tuple(runtime.glob("alternatives-observations.sqlite*"))
    assert profile.read_bytes() == profile_bytes
    assert all(path.read_bytes() == content for path, content in sources.items())
    assert not tuple(original.iterdir())
    assert (plan / "profile.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(("origin", "extra"), [("wheel", "interaction"), ("sdist", "all")])
def test_installed_interaction_calibrates_reviews_confirms_and_inspects(
    distributions: tuple[Path, Path], tmp_path: Path, origin: str, extra: str
) -> None:
    """Both installed artifacts collect one complete declared four-cell fake family."""

    installed = _installed_family_fixture(
        distributions, tmp_path, origin=origin, extra=extra, workflow="interaction"
    )
    case, runtime = installed.case, installed.runtime
    plan, store = runtime / "interaction-plan", runtime / "interaction-observations.sqlite"

    def command(*arguments: str, expected_exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
        result = _run(
            str(installed.executable),
            *arguments,
            "--format",
            "json",
            cwd=runtime,
            env=installed.environment,
            expected_exits=expected_exits,
        )
        for private_content in ("required_markers", "exec_command", "Return a command decision"):
            assert private_content not in result.stdout
            assert private_content not in result.stderr
        return json.loads(result.stdout)

    prepared = command(
        "prepare",
        "interaction",
        str(case),
        "--profile",
        str(installed.profile),
        "--output",
        str(plan),
        "--component-a",
        "ctx-4c4e9663bfd5daae",  # A at /input/0.
        "--component-b",
        "ctx-8a6964db1606f4e7",  # C at /input/2.
        "--direction",
        "positive",
        "--threshold",
        "0.1",
        "--alpha",
        "0.05",
        "--samples",
        "20",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
    )
    assert prepared["coordinates"] == "retained-components-a-b"
    assert prepared["component_sizes"] == {"a": 1, "b": 1}
    assert prepared["maximum_attempts"] == 92
    assert prepared["provider_calls"] == prepared["actions_executed"] == 0
    assert len({cell["candidate_digest"] for cell in prepared["cells"]}) == 4
    dry = command(
        "interaction", "calibrate", str(plan), "--dry-run", "--observation-store", str(store)
    )
    assert dry == prepared
    assert not tuple(runtime.glob("interaction-observations.sqlite*"))
    assert not (case / ".runs").exists()
    refused = command(
        "interaction",
        "calibrate",
        str(plan),
        "--observation-store",
        str(installed.original / "forbidden.sqlite"),
        expected_exits=(2,),
    )
    assert refused["status"] == "refused"
    assert not tuple(installed.original.iterdir())
    assert not (case / ".runs").exists()
    review = command("interaction", "calibrate", str(plan), "--observation-store", str(store))
    assert review["phase"] == "review"
    assert review["confirmed"] is review["estimate"] is None
    assert [cell["cell"] for cell in review["cells"]] == ["11", "10", "01", "00"]
    assert [cell["counts"]["calibration"]["valid"] for cell in review["cells"]] == [3] * 4
    assert [cell["counts"]["calibration"]["matches"] for cell in review["cells"]] == [3, 0, 0, 0]
    assert all("confirmation" not in cell["counts"] for cell in review["cells"])
    assert _observation_count(store) == 12
    run = case / ".runs" / review["run_id"]
    snapshot = case / "results" / (review["run_id"] + ".json")
    assert command("inspect", "interaction", str(run)) == review
    resumed = command("interaction", "resume", str(run))
    assert resumed["phase"] == "review"
    assert resumed["cells"] == review["cells"]
    assert resumed["confirmed"] is None
    assert _observation_count(store) == 12
    complete = command("interaction", "confirm", str(run))
    assert complete["phase"] == "complete"
    assert complete["confirmed"] is True
    assert complete["estimate"] == 1
    assert complete["directional_lower_bound"] > complete["threshold"] == 0.1
    assert complete["tail_error"] == complete["alpha"] / 4
    assert [cell["counts"]["confirmation"]["valid"] for cell in complete["cells"]] == [20] * 4
    assert [cell["counts"]["confirmation"]["matches"] for cell in complete["cells"]] == [
        20,
        0,
        0,
        0,
    ]
    assert [cell["candidate_digest"] for cell in complete["cells"]] == [
        cell["candidate_digest"] for cell in prepared["cells"]
    ]
    assert len({cell["materialization_digest"] for cell in complete["cells"]}) == 4
    assert all(
        complete["usage"][name] == 0
        for name in (
            "actual_provider_calls",
            "charged_provider_calls",
            "possible_provider_calls",
            "pending_provider_calls",
            "unknown_provider_attempts",
            "known_tokens",
            "unknown_token_attempts",
        )
    )
    assert complete["pending_dispatches"] == 0
    assert _observation_count(store) == 92
    saved = snapshot.read_bytes()
    assert command("interaction", "resume", str(run)) == complete
    assert _observation_count(store) == 92
    assert snapshot.read_bytes() == saved
    for database in runtime.glob("interaction-observations.sqlite*"):
        database.unlink()
    offline = command("inspect", "interaction", str(snapshot), "--cell", "00")
    assert offline["cells"] == complete["cells"][-1:]
    assert offline["confirmed"] is True
    assert offline["estimate"] == complete["estimate"]
    validated = _run(
        str(installed.python),
        "-I",
        "-c",
        "import sqlite3, sys\n"
        "from pathlib import Path\n"
        "from ithrl.interactions.results import load_interaction_result\n"
        "from ithrl.case import CaseWorkspace\n"
        "from ithrl.observations import ObservationStore\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('offline inspection opened an observation database')\n"
        "sqlite3.connect = ObservationStore.__init__ = forbidden\n"
        "result = load_interaction_result(Path(sys.argv[1]), CaseWorkspace(Path(sys.argv[2])).load())\n"
        "assert result.confirmation().confirmed\n"
        "assert tuple(child.procedure.cell_pair for child in result.state.members) == "
        "(('11', '10'), ('01', '00'))\n",
        str(snapshot),
        str(case),
        cwd=runtime,
        env=installed.environment,
    )
    assert validated.stdout == ""
    assert not tuple(runtime.glob("interaction-observations.sqlite*"))
    assert installed.profile.read_bytes() == installed.profile_bytes
    assert all(path.read_bytes() == content for path, content in installed.sources.items())
    assert not tuple(installed.original.iterdir())
    assert (plan / "profile.json").stat().st_mode & 0o777 == 0o600
    assert snapshot.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform != "linux", reason="atomic no-replace publication requires Linux")
@pytest.mark.parametrize(("origin", "extra"), [("wheel", "ablation"), ("sdist", "all")])
def test_installed_ablation_calibrates_reviews_confirms_and_inspects(
    distributions: tuple[Path, Path], tmp_path: Path, origin: str, extra: str
) -> None:
    """Both installed artifacts complete one frozen two-neighbor fake conjunction."""

    installed = _installed_family_fixture(
        distributions, tmp_path, origin=origin, extra=extra, workflow="ablation"
    )
    case, runtime = installed.case, installed.runtime
    plan, store = runtime / "ablation-plan", runtime / "ablation-observations.sqlite"
    selection = runtime / "selection.json"
    _run(
        str(installed.python),
        "-I",
        "-c",
        "import sys\n"
        "from pathlib import Path\n"
        "from ithrl.case import CaseWorkspace\n"
        "from ithrl.case.filesystem import atomic_write\n"
        "from ithrl.mutation import ContextSelection\n"
        "evidence = CaseWorkspace.open(Path(sys.argv[1])).load()\n"
        "nodes = {node.path: node.id for node in evidence.context.nodes}\n"
        "selection = ContextSelection(removed_context_ids=tuple(nodes[f'/input/{i}'] for i in (1,3,4,5)))\n"
        "atomic_write(Path(sys.argv[2]), selection.model_dump_json())\n",
        str(case),
        str(selection),
        cwd=runtime,
        env=installed.environment,
    )

    def command(*arguments: str, expected_exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
        result = _run(
            str(installed.executable),
            *arguments,
            "--format",
            "json",
            cwd=runtime,
            env=installed.environment,
            expected_exits=expected_exits,
        )
        for private_content in ("required_markers", "exec_command", "Return a command decision"):
            assert private_content not in result.stdout
            assert private_content not in result.stderr
        return json.loads(result.stdout)

    prepared = command(
        "prepare",
        "ablate",
        str(case),
        "--profile",
        str(installed.profile),
        "--selection",
        str(selection),
        "--output",
        str(plan),
        "--margin",
        "0.35",
        "--alpha",
        "0.05",
        "--original-samples",
        "10",
        "--candidate-samples",
        "10",
        "--neighbor-samples",
        "10",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
    )
    assert prepared["distinct_neighbors"] == 2
    assert prepared["maximum_attempts"] == 78
    assert prepared["candidate_preservation"] == "unconfirmed-current-family"
    assert prepared["provider_calls"] == prepared["actions_executed"] == 0
    assert (
        command("ablate", "calibrate", str(plan), "--dry-run", "--observation-store", str(store))
        == prepared
    )
    assert not tuple(runtime.glob("ablation-observations.sqlite*"))
    assert not (case / ".runs").exists()
    refused = command(
        "ablate",
        "calibrate",
        str(plan),
        "--observation-store",
        str(installed.original / "forbidden.sqlite"),
        expected_exits=(2,),
    )
    assert refused["status"] == "refused"
    assert not tuple(installed.original.iterdir())
    assert not (case / ".runs").exists()
    review = command("ablate", "calibrate", str(plan), "--observation-store", str(store))
    assert review["phase"] == "review"
    assert review["confirmed"] is None
    assert [member["slot"] for member in review["members"]] == [
        "preservation",
        "neighbor-1",
        "neighbor-2",
    ]
    assert [
        member["counts"]["calibration"]["tested"]["matches"] for member in review["members"]
    ] == [3, 0, 0]
    assert all(member["marginal_bound"] is None for member in review["members"])
    assert _observation_count(store) == 18
    run = case / ".runs" / review["run_id"]
    snapshot = case / "results" / (review["run_id"] + ".json")
    assert command("inspect", "ablate", str(run)) == review
    assert command("ablate", "resume", str(run))["phase"] == "review"
    assert _observation_count(store) == 18
    complete = command("ablate", "confirm", str(run))
    assert complete["phase"] == "complete"
    assert complete["status"] == "minimality-confirmed"
    assert complete["confirmed"] is True
    assert complete["neighbor_count"] == 2
    assert all(member["numerical_gate"] for member in complete["members"])
    assert all(
        member["counts"]["confirmation"]["original"]["valid"] == 10
        for member in complete["members"]
    )
    assert all(
        member["counts"]["confirmation"]["tested"]["valid"] == 10 for member in complete["members"]
    )
    assert all(
        complete["usage"][name] == 0
        for name in (
            "actual_provider_calls",
            "charged_provider_calls",
            "possible_provider_calls",
            "pending_provider_calls",
            "unknown_provider_attempts",
            "known_tokens",
            "unknown_token_attempts",
        )
    )
    assert complete["pending_dispatches"] == 0
    assert _observation_count(store) == 78
    saved = snapshot.read_bytes()
    assert command("ablate", "resume", str(run)) == complete
    assert command("ablate", "confirm", str(run)) == complete
    assert _observation_count(store) == 78
    assert snapshot.read_bytes() == saved
    for path in runtime.glob("ablation-observations.sqlite*"):
        path.unlink()
    assert command("inspect", "ablate", str(snapshot)) == complete
    validated = _run(
        str(installed.python),
        "-I",
        "-c",
        "import sqlite3,sys\n"
        "from pathlib import Path\n"
        "from ithrl.case import CaseWorkspace\n"
        "from ithrl.ablation.results import load_ablation_result\n"
        "from ithrl.observations import ObservationStore\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('offline ablation inspection opened a database')\n"
        "sqlite3.connect = ObservationStore.__init__ = forbidden\n"
        "result = load_ablation_result(Path(sys.argv[1]), CaseWorkspace.open(Path(sys.argv[2])).load())\n"
        "assert result.confirmation().confirmed\n",
        str(snapshot),
        str(case),
        cwd=runtime,
        env=installed.environment,
    )
    assert validated.returncode == 0
    assert all(path.read_bytes() == original for path, original in installed.sources.items())
    assert installed.profile.read_bytes() == installed.profile_bytes
    assert not tuple(installed.original.iterdir())
    assert not tuple(runtime.glob("ablation-observations.sqlite*"))


def _observation_count(store: Path) -> int:
    """Detect extra fake attempts even though their provider-call charge is zero."""

    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as database:
        return int(database.execute("SELECT COUNT(*) FROM observations").fetchone()[0])


def _assert_installed_ablation_preparation(
    python: Path,
    executable: Path,
    runtime: Path,
    environment: dict[str, str],
    case: Path,
    source_configuration: Path,
) -> None:
    """Prepare exact ablations and use the existing collector from installed code."""

    original = runtime / "protected-original"
    original.mkdir(mode=0o700)
    profile = runtime / "preparation-input-profile.json"
    selection = runtime / "retained-selection.json"
    acquisition_store = runtime / "preparation-acquisition.sqlite"
    detected = json.loads(
        _run(
            str(executable),
            "compare",
            str(case),
            "--config",
            str(source_configuration),
            "--original-workspace",
            str(original),
            "--detect-capabilities",
            "--profile",
            str(profile),
            "--observation-store",
            str(acquisition_store),
            "--format",
            "json",
            cwd=runtime,
            env=environment,
        ).stdout
    )
    assert detected["status"] == "detected"
    assert detected["harness_started"] is False
    assert profile.is_file()
    assert not tuple(runtime.glob("preparation-acquisition.sqlite*"))
    generated = _run(
        str(python),
        "-I",
        "-c",
        "import json, sys\n"
        "from pathlib import Path\n"
        "from ithrl.case import CaseWorkspace\n"
        "from ithrl.case.filesystem import atomic_write\n"
        "from ithrl.mutation import ContextSelection\n"
        "workspace = CaseWorkspace(Path(sys.argv[1]))\n"
        "evidence = workspace.load()\n"
        "nodes = {node.path: node.id for node in evidence.context.nodes}\n"
        "atomic_write(Path(sys.argv[2]), "
        "ContextSelection(removed_context_ids=(nodes['/input/1'],)).model_dump_json())\n"
        "print(json.dumps({'remove': nodes['/input/0'], 'prior': nodes['/input/1'], "
        "'protected': nodes['/input/6']}))\n",
        str(case),
        str(selection),
        cwd=runtime,
        env=environment,
    )
    ids = json.loads(generated.stdout)
    source_files = {path: path.read_bytes() for path in case.rglob("*") if path.is_file()}
    profile_bytes = profile.read_bytes()
    common = (
        str(executable),
        "prepare",
        "compare",
        str(case),
        "--profile",
        str(profile),
        "--original-workspace",
        str(original),
        "--calibration-samples",
        "2",
        "--confirmation-samples",
        "20",
        "--positive-minimum-matches",
        "2",
        "--negative-maximum-matches",
        "0",
        "--alpha",
        "0.05",
        "--minimum-effect",
        "0.1",
        "--seed",
        "1",
        "--freshness",
        "86400",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
        "--format",
        "json",
    )
    prepared_commands: dict[str, list[str]] = {}
    for baseline in ("original", "retained"):
        bundle = runtime / f"{baseline}-ablation"
        arguments = (
            *common,
            "--baseline",
            baseline,
            "--remove",
            ids["remove"],
            "--output",
            str(bundle),
        )
        if baseline == "retained":
            arguments += ("--selection", str(selection))
        prepared = json.loads(_run(*arguments, cwd=runtime, env=environment).stdout)
        assert prepared["provider_calls"] == prepared["actions_executed"] == 0
        next_command = shlex.split(prepared["next_command"])
        assert next_command[0] == "ithrl"
        assert "--preparation" in next_command
        assert "--dry-run" in next_command
        assert "--acknowledge-model-execution" not in next_command
        prepared_commands[baseline] = next_command
        assert {path.name for path in bundle.iterdir()} == {
            "comparison.toml",
            "experiment.toml",
            "ablation.json",
        }
        configuration = tomllib.loads((bundle / "comparison.toml").read_text())
        prior = {ids["prior"]} if baseline == "retained" else set()
        assert set(configuration["reference"]["removed_context_ids"]) == prior
        assert set(configuration["candidate"]["removed_context_ids"]) == prior | {ids["remove"]}
        assert configuration["objective"] == "degradation"
        if os.name == "posix":
            assert bundle.stat().st_mode & 0o777 == 0o700
            assert all(path.stat().st_mode & 0o777 == 0o600 for path in bundle.iterdir())
        before = {path.name: path.read_bytes() for path in bundle.iterdir()}
        _run(*arguments, cwd=runtime, env=environment, expected_exits=(2,))
        assert {path.name: path.read_bytes() for path in bundle.iterdir()} == before
    assert profile.read_bytes() == profile_bytes
    assert {path: path.read_bytes() for path in case.rglob("*") if path.is_file()} == source_files
    assert not (case / ".runs").exists()
    for identifier in ("ctx-foreign", ids["protected"]):
        output = runtime / f"refused-{identifier}"
        _run(
            *common,
            "--baseline",
            "original",
            "--remove",
            identifier,
            "--output",
            str(output),
            cwd=runtime,
            env=environment,
            expected_exits=(2,),
        )
        assert not output.exists()

    for next_command in prepared_commands.values():
        dry = json.loads(
            _run(
                str(executable),
                *next_command[1:],
                "--format",
                "json",
                cwd=runtime,
                env=environment,
            ).stdout
        )
        assert dry["status"] == "ready"
        assert dry["planned_attempts"] == 44
    arguments = (
        str(executable),
        *(argument for argument in prepared_commands["original"][1:] if argument != "--dry-run"),
        "--observation-store",
        str(runtime / "ablation-observations.sqlite"),
        "--format",
        "json",
    )
    pilot = json.loads(_run(*arguments, "--calibration-only", cwd=runtime, env=environment).stdout)
    assert pilot["status"] == "calibrated"
    resume = (
        str(executable),
        "compare",
        pilot["run_state_path"],
        "--resume",
        "--format",
        "json",
    )
    complete = json.loads(_run(*resume, cwd=runtime, env=environment).stdout)
    assert complete["status"] == "confirmed-degradation"
    assert complete["difference"] == 1
    assert complete["lower_bound"] > 0.1
    repeated = json.loads(_run(*resume, cwd=runtime, env=environment).stdout)
    assert repeated["usage"] == complete["usage"]
    assert repeated["result_path"] == complete["result_path"]
    for database in runtime.glob("ablation-observations.sqlite*"):
        database.unlink()
    inspected = json.loads(
        _run(
            str(executable),
            "inspect",
            "comparison",
            complete["result_path"],
            "--case",
            str(case),
            "--format",
            "json",
            cwd=runtime,
            env=environment,
        ).stdout
    )
    assert inspected["source_validation"] == "verified"
    assert inspected["status"] == complete["status"]
    assert inspected["usage"] == complete["usage"]


def _assert_installed_tool_output_text(
    python: Path, executable: Path, runtime: Path, environment: dict[str, str]
) -> None:
    """Author native spans and revalidate saved source bindings using installed code."""

    for harness in ("codex", "copilot"):
        parent = runtime / f"tool-output-text-{harness}"
        parent.mkdir(mode=0o700)
        generated = _run(
            str(python),
            "-I",
            "-c",
            "import json, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from native_support.comparison import _TOOL_OUTPUT_TEXT, _tool_output_text_fixture\n"
            "from ithrl.comparison.results import write_comparison_result\n"
            "parent = Path(sys.argv[2])\n"
            "fixture = _tool_output_text_fixture(parent, harness=sys.argv[3])\n"
            "write_comparison_result(parent / 'comparison.json', fixture.run())\n"
            "print(json.dumps({'start': _TOOL_OUTPUT_TEXT.index('DELETE-ME'), "
            "'mutation': fixture.admission.binding.candidate.mutation.model_dump(mode='json')}))\n",
            str(PROJECT_ROOT / "tests"),
            str(parent),
            harness,
            cwd=runtime,
            env=environment,
        )
        expected = json.loads(generated.stdout)
        case = parent / "case"
        arguments = (str(executable), "inspect", "tool", str(case), "--format", "json")
        listed = _run(*arguments, cwd=runtime, env=environment)
        fields = json.loads(listed.stdout)["fields"]
        assert len(fields) == 1
        assert "DELETE-ME" not in listed.stdout
        start = expected["start"]
        authored = _run(
            *arguments,
            "--field",
            fields[0]["field_id"],
            "--start",
            str(start),
            "--end",
            str(start + len("DELETE-ME")),
            cwd=runtime,
            env=environment,
        )
        assert json.loads(authored.stdout)["mutation"] == expected["mutation"]
        for database in parent.glob("observations.sqlite*"):
            database.unlink()
        inspected = _run(
            str(executable),
            "inspect",
            "comparison",
            str(parent / "comparison.json"),
            "--case",
            str(case),
            "--show-text",
            "--format",
            "json",
            cwd=runtime,
            env=environment,
        )
        report = json.loads(inspected.stdout)
        assert report["source_validation"] == "verified"
        field = report["candidate_context"]["tool_output_text_field"]
        assert field["removed_codepoints"] == len("DELETE-ME")
        assert "DELETE-ME" not in field["text"]
        assert "Retain diagnostics." in field["text"]


def _assert_installed_resume(executable: Path, runtime: Path, environment: dict[str, str]) -> None:
    case = runtime / "resume-case"
    _run(
        str(executable), "extract", "--example", "--output", str(case), cwd=runtime, env=environment
    )
    stopped = _run(
        str(executable),
        "shrink",
        str(case),
        "--max-candidates",
        "1",
        "--format",
        "json",
        cwd=runtime,
        env=environment,
        expected_exits=(6,),
    )
    report = json.loads(stopped.stdout)
    assert report["status"] == "stopped"
    for _ in range(7):
        assert report["next_command_shell"] == "posix"
        command = shlex.split(report["next_command"])
        assert command[0] == "ithrl"
        resumed = _run(
            str(executable),
            *command[1:],
            "--format",
            "json",
            cwd=runtime,
            env=environment,
            expected_exits=(0, 6),
        )
        report = json.loads(resumed.stdout)
        if report["status"] == "reduced":
            break
        assert report["status"] == "stopped"
    assert report["status"] == "reduced"
    assert report["confirmation_result"] == "confirmed-preserving"


def _wheel_version(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as archive:
        metadata_paths = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        assert len(metadata_paths) == 1
        metadata = BytesParser().parsebytes(archive.read(metadata_paths[0]))
    assert metadata["Name"] == "ithrl"
    version = metadata["Version"]
    assert isinstance(version, str)
    assert version
    return version


def _assert_no_private_or_checkout_content(members: tuple[PurePosixPath, ...]) -> None:
    prohibited_parts = {
        ".git",
        ".github",
        ".ithrl",
        ".local",
        "__pycache__",
        "fixtures",
        "tests",
    }
    prohibited_names = {
        ".coverage",
        ".env",
    }
    prohibited_suffixes = {".ithrl", ".pyc", ".sqlite", ".trace"}

    for member in members:
        assert prohibited_parts.isdisjoint(member.parts), member
        assert member.name not in prohibited_names, member
        assert not member.name.startswith(".env"), member
        assert not member.name.endswith((".sqlite-shm", ".sqlite-wal")), member
        assert member.suffix not in prohibited_suffixes, member


def _one_distribution(directory: Path, pattern: str) -> Path:
    matches = tuple(directory.glob(pattern))
    assert len(matches) == 1, f"expected one {pattern} in {directory}, found {matches}"
    return matches[0]


def _run(
    *command: str,
    cwd: Path,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
    expected_exits: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603 - every argument is controlled by this test module.
        command,
        cwd=cwd,
        input=stdin,
        env=env,
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode not in expected_exits:
        pytest.fail(
            f"command failed with exit code {result.returncode}: {command!r}\n"
            f"{result.stdout}\n{result.stderr}",
            pytrace=False,
        )
    return result
