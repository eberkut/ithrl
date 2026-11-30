"""Provider-free ablation authoring and installed-console preparation workloads.

Inputs, runner history and wheel installation are built outside timing. Pure calls
fresh-load their case and optional result. Installed-console calls also include process
startup, profile parsing, strict checks, serialization and durable private publication.
Filesystem pages may be warm; Python evidence caches are fresh. Synthetic accounting
models a history format, never real provider calls or native qualification.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
import tracemalloc
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, override

import pytest

from ithrl.calibration import run_owned_calibration
from ithrl.case import CaseEvidence, CaseWorkspace
from ithrl.comparison.preparation import (
    ComparisonPreparationSettings,
    PreparedAblation,
    prepare_ablation,
)
from ithrl.context import JsonObject
from ithrl.execution import CapabilityProfile, ResourceLimits, SafetyPolicy
from ithrl.experiment import (
    NativeRunnerConfig,
    SampledCalibrationPhase,
    SampledConfirmationPhase,
    SampledExperimentDefinition,
    SampledReductionPlan,
    SampledSearchPhase,
    SamplingArmTarget,
    parse_experiment_toml,
)
from ithrl.mutation import ContextSelection
from ithrl.observations import ObservationStore, SamplingBudgetAllowance
from ithrl.results import validate_sampled_result
from ithrl.results.inspection import RetainedResult, load_retained_result
from ithrl.run_state import SampledRunStateFile, SamplingBudgetApproval
from ithrl.runner import (
    FakeRunner,
    PreparedAttempt,
    RunAccounting,
    RunnerRegistry,
    RunResult,
    prepare_candidate,
)
from ithrl.sampled_run_metadata import SampledRunMetadata
from ithrl.synthetic import extract_inference
from ithrl.workflow import PreparedExperiment, prepare_experiment, run_sampled_phases

pytestmark = pytest.mark.benchmark


class _SampledFixtureRunner(FakeRunner):
    """Exercise sampled owners without a process, connection or provider request."""

    @property
    @override
    def capability_profile(self) -> CapabilityProfile:
        return super().capability_profile.model_copy(
            update={
                "runner_type": "codex",
                "deterministic": False,
                "provider_transport": "required",
                "provider_calls_per_attempt": 1,
                "provider": "fake",
                "endpoint": "local",
            }
        )

    @override
    async def run(
        self, attempt: PreparedAttempt, *, runtime_deadline: float | None = None
    ) -> RunResult:
        result = await super().run(attempt, runtime_deadline=runtime_deadline)
        return result.model_copy(
            update={
                "endpoint": "local",
                "accounting": RunAccounting(
                    provider_calls_started=1,
                    provider_calls_completed=1,
                    provider_connections_started=1,
                    elapsed_milliseconds=1,
                    actions_requested=len(result.tool_calls),
                    actions_denied=len(result.tool_calls),
                ),
            }
        )


def _sampled_snapshot(root: Path, workspace: CaseWorkspace) -> tuple[Path, int, int]:
    # CLI imports happen only after the outer temporary-store guard is active.
    from ithrl.cli.sampled_session import save_cli_result, save_cli_session

    evidence = workspace.load()
    default = parse_experiment_toml(evidence.default_experiment)
    runner = _SampledFixtureRunner(
        required_markers=frozenset({"REQUIRED-A", "FIXED-TRIGGER"}), tool_name="observe"
    )
    search = SamplingArmTarget(required_valid=3, max_attempts=3)
    confirmation = SamplingArmTarget(required_valid=32, max_attempts=32)
    reduction = SampledReductionPlan(
        search=SampledSearchPhase(original=search, candidate=search),
        confirmation=SampledConfirmationPhase(
            original=confirmation, candidate=confirmation, one_sided_confidence=0.95
        ),
        margin=0.2,
        freshness_seconds=10_000,
    )
    experiment = SampledExperimentDefinition(
        target=default.target,
        oracle=default.oracle,
        runner=NativeRunnerConfig(
            type="codex", required_capability_digest=runner.capability_profile.digest
        ),
        calibration=SampledCalibrationPhase(required_valid=1, minimum_matches=1, max_attempts=1),
        reduction=reduction,
    )
    prepared = prepare_experiment(
        evidence,
        experiment=experiment,
        registry=RunnerRegistry({"codex": lambda _config, _evidence: runner}),
        safety_policy=SafetyPolicy(
            provider_transport="allowed", allowed_provider="fake", allowed_endpoint="local"
        ),
        resource_limits=ResourceLimits(max_provider_calls=1, max_wall_time_seconds=1),
    )
    store = ObservationStore(root / "sampled.sqlite")
    store.initialize()
    now = datetime.now(UTC)
    state_file = SampledRunStateFile.create(
        case_root=workspace.root,
        run_id="sampled-performance",
        store=store,
        started_at=now,
        original_identity=prepared.identity,
        original_candidate_digest=prepare_candidate(evidence, prepared.execution_plan).digest,
        provider_calls_per_attempt=1,
        approval=SamplingBudgetApproval(
            approval_id="initial",
            approved_at=now,
            allowance=SamplingBudgetAllowance(
                run_id="sampled-performance",
                max_provider_calls=10_000,
                max_wall_time_seconds=10_000,
                max_candidate_comparisons=32,
                confirmation_provider_calls=64,
                confirmation_runner_seconds=64,
            ),
        ),
    )
    original = root / "original"
    original.mkdir(mode=0o700)
    session = SampledRunMetadata(
        run_id="sampled-performance",
        run_directory=state_file.path.parent,
        source_case=workspace.root,
        original_workspace=original,
        observation_store=store.path,
        experiment=experiment,
        execution_metadata=prepared.execution_plan.inspection_metadata,
        original_identity=prepared.identity,
        started_at=now,
    )
    save_cli_session(state_file.path.parent, session)
    with state_file.acquire_lock(store):
        calibrated = run_owned_calibration(
            evidence=evidence,
            prepared=prepared,
            store=store,
            state_file=state_file,
            first_comparison_attempts=6,
            confirmation_attempts=64,
            on_progress=lambda _valid, _dispatched: None,
        )
        assert not isinstance(calibrated, str), calibrated
    result = asyncio.run(
        run_sampled_phases(evidence=evidence, prepared=prepared, store=store, state_file=state_file)
    ).result
    asyncio.run(
        validate_sampled_result(
            result=result, evidence=evidence, prepared=prepared, store=store, state_file=state_file
        )
    )
    with state_file.acquire_lock(store):
        state = state_file.load(store)
        removed = result.checkpoint.removed_context_ids
        summary = {
            "schema_version": 1,
            "kind": "sampled",
            "command": "shrink",
            "plan_digest": prepared.execution_plan.digest,
            "target": experiment.target.type,
            "original_context_count": len(evidence.context.nodes),
            "retained_context_count": len(evidence.context.nodes) - len(removed),
            "removed_context_count": len(removed),
            "search_result": result.search_result,
            "confirmation_result": result.confirmation_result,
            "margin": reduction.margin,
            "one_sided_confidence": reduction.confirmation.one_sided_confidence,
        }
        destination = save_cli_result(workspace, evidence, state, store, result, session, summary)
    return destination, len(state.blocks), sum(len(block.observations) for block in state.blocks)


@dataclass(frozen=True)
class _Workload:
    shape: str
    workspace: CaseWorkspace
    snapshot: Path
    prepared: PreparedExperiment
    settings: ComparisonPreparationSettings
    removal: ContextSelection
    metrics: dict[str, int]

    def run(self, retained: bool) -> tuple[CaseEvidence, RetainedResult | None, PreparedAblation]:
        saved = load_retained_result(self.workspace.root, self.snapshot) if retained else None
        evidence = saved.evidence if saved is not None else self.workspace.load()
        draft = prepare_ablation(
            evidence,
            parse_experiment_toml(evidence.default_experiment),
            self.prepared.execution_plan,
            self.settings,
            removal=self.removal,
            retained_result=saved,
            mode="proposal",
        )
        return evidence, saved, draft


def _workload(root: Path, shape: str) -> _Workload:
    from typer.testing import CliRunner

    from ithrl.cli import app

    count, payload_bytes = {
        "small": (32, 64),
        "graph": (10_000, 0),
        "payload": (32, 480 * 1024),
        "history": (32, 64),
    }[shape]
    trace: JsonObject = {
        "schema_version": 1,
        "trace_schema": "ithrl.synthetic.v1",
        "inferences": [
            {
                "inference_call_id": "performance",
                "captured_at": "2026-11-28T00:00:00+00:00",
                "provider": "fake",
                "endpoint": "local",
                "request": {
                    "model": "fake-deterministic-v1",
                    "input": [
                        {"role": "user", "content": "REQUIRED-A"},
                        *(
                            {"role": "user", "content": f"padding-{i}:" + "x" * payload_bytes}
                            for i in range(count - 2)
                        ),
                        {"role": "user", "content": "FIXED-TRIGGER"},
                    ],
                    "tools": [{"type": "function", "name": "observe", "parameters": {}}],
                },
                "response": {
                    "model_returned": "fake-deterministic-v1",
                    "tool_calls": [{"name": "observe", "arguments": {}}],
                },
                "fake_behavior": {
                    "tool_name": "observe",
                    "required_markers": ["REQUIRED-A", "FIXED-TRIGGER"],
                },
            }
        ],
    }
    source = root / "trace.json"
    source.write_text(json.dumps(trace))
    source.chmod(0o600)
    workspace = extract_inference(source, inference_call_id="performance", case_path=root / "case")
    result = CliRunner().invoke(
        app,
        [
            "shrink",
            str(workspace.root),
            "--observation-store",
            str(root / "observations.sqlite"),
            "--max-candidates",
            "4",
            "--format",
            "json",
        ],
        env={"XDG_DATA_HOME": str(root / "data")},
    )
    assert result.exit_code in (0, 6), result.output
    snapshot = Path(json.loads(result.stdout)["result_path"])
    metrics = {"trace_bytes": source.stat().st_size, "blocks": 0, "observations": 0}
    if shape == "history":
        snapshot, metrics["blocks"], metrics["observations"] = _sampled_snapshot(root, workspace)
    evidence = workspace.load()
    removal = next(node.id for node in evidence.context.nodes if node.path == "/input/0")
    settings = ComparisonPreparationSettings.model_validate(
        {
            "calibration": {
                "reference": {"required_valid": 1, "max_attempts": 1},
                "candidate": {"required_valid": 1, "max_attempts": 1},
                "positive_minimum_matches": 1,
                "negative_maximum_matches": 0,
            },
            "confirmation": {
                "reference": {"required_valid": 7, "max_attempts": 7},
                "candidate": {"required_valid": 7, "max_attempts": 7},
                "alpha": 0.05,
            },
            "minimum_effect": 0.1,
            "seed": 1,
            "freshness_seconds": 10_000,
            "limits": {
                "max_provider_calls": 0,
                "max_wall_time_seconds": 10_000,
                "attempt_timeout_seconds": 30,
            },
        }
    )
    metrics.update(
        nodes=len(evidence.context.nodes),
        case_bytes=sum(path.stat().st_size for path in workspace.root.iterdir() if path.is_file()),
        snapshot_bytes=sum(path.stat().st_size for path in snapshot.rglob("*") if path.is_file()),
    )
    return _Workload(
        shape,
        workspace,
        snapshot,
        prepare_experiment(evidence, resource_limits=ResourceLimits(max_wall_time_seconds=30)),
        settings,
        ContextSelection(removed_context_ids=(removal,)),
        metrics,
    )


def _digests(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture(scope="module", params=["small", "graph", "payload", "history"])
def workload(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory):
    if request.config.getoption("benchmark_skip") and not request.config.getoption(
        "benchmark_only"
    ):
        pytest.skip("explicit benchmark selection required")
    # Refuse escaped store paths before any constructor can inspect their metadata.
    root = tmp_path_factory.mktemp("comparison-preparation").absolute()
    original_init = ObservationStore.__init__

    def guarded_init(self: ObservationStore, path: Path) -> None:
        candidate = Path(path).absolute()
        if ".." in candidate.parts or not candidate.is_relative_to(root):
            raise AssertionError("benchmark observation store escaped its temporary root")
        original_init(self, candidate)

    with pytest.MonkeyPatch.context() as isolation:
        isolation.setenv("XDG_DATA_HOME", str(root / "data"))
        isolation.setattr(ObservationStore, "__init__", guarded_init)
        yield _workload(root, request.param)


@pytest.mark.parametrize("retained", [False, True], ids=["original", "retained"])
def test_saved_result_ablation(
    benchmark: Any, monkeypatch: pytest.MonkeyPatch, workload: _Workload, retained: bool
) -> None:
    root = workload.workspace.root.parent
    shape = workload.shape
    before = _digests(root)
    evidence, saved, draft = workload.run(retained)
    assert draft.report["baseline_mode"] == ("proposal" if retained else "full-original")
    assert draft.report["sample_credit"] == 0
    assert draft.report["execution_authorized"] is False
    expected = set(saved.selection.removed_context_ids) if saved is not None else set()
    assert draft.report["common_omissions"] == [
        node.id for node in evidence.context.nodes if node.id in expected
    ]
    if saved is not None:
        assert draft.configuration.reference.mutation == saved.selection.mutation
    assert draft.report["effective_additional_removals"] == list(
        workload.removal.removed_context_ids
    )
    reference = evidence.materialize(
        draft.binding.reference.removed_context_ids, mutation=draft.binding.reference.mutation
    )
    candidate = evidence.materialize(
        draft.binding.candidate.removed_context_ids, mutation=draft.binding.candidate.mutation
    )
    reference_input = reference["input"]
    candidate_input = candidate["input"]
    assert isinstance(reference_input, list)
    assert isinstance(candidate_input, list)
    expected_candidate: JsonObject = {
        **reference,
        "input": [
            item for item in reference_input if item != {"role": "user", "content": "REQUIRED-A"}
        ],
    }
    assert candidate == expected_candidate
    assert {"role": "user", "content": "REQUIRED-A"} in reference_input
    assert {"role": "user", "content": "REQUIRED-A"} not in candidate_input
    assert (
        reference_input[-1] == candidate_input[-1] == {"role": "user", "content": "FIXED-TRIGGER"}
    )
    if shape == "history" and saved is not None:
        assert draft.report["historical"]["behavior_profile_compatible"] is False
        assert draft.report["historical"]["new_sample_credit"] == 0
        assert saved.confirmation_result == "confirmed-preserving"
        assert saved.confirmation_complete
        assert saved.confirmation_eligible
        assert workload.metrics["blocks"] >= 20
        assert workload.metrics["observations"] >= 200

    # Verify admission byte bounds separately; serialization/publication are not timed.
    from ithrl.cli.compare import prepare_comparison_profile
    from ithrl.cli.comparison_preparation import _bundle

    profile, _ = prepare_comparison_profile(
        workload.workspace,
        draft.configuration,
        None,
        detect=False,
        experiment=draft.experiment,
    )
    files, _ = _bundle(
        draft, case_path=workload.workspace.root, original_workspace=root, input_digests={}
    )
    profile_bytes = len(profile.model_dump_json(indent=2).encode())
    assert profile_bytes < 1024 * 1024
    assert all(len(content.encode()) < 1024 * 1024 for content in files.values())
    benchmark.extra_info.update(
        workload.metrics,
        profile_bytes=profile_bytes,
        maximum_bundle_file_bytes=max(len(content.encode()) for content in files.values()),
    )

    def forbid_store(self: ObservationStore, path: Path) -> None:
        raise AssertionError("offline preparation opened an observation store")

    monkeypatch.setattr(ObservationStore, "__init__", forbid_store)
    # Retain all newly loaded owners and the prepared output through memory reading.
    gc.collect()
    tracemalloc.start()
    try:
        owners = workload.run(retained)
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    benchmark.extra_info.update(retained_bytes=current, peak_bytes=peak)
    assert owners[2].binding.digest == draft.binding.digest
    del owners
    result = benchmark.pedantic(
        workload.run, args=(retained,), rounds=7, iterations=1, warmup_rounds=1
    )
    assert result[2].binding.digest == draft.binding.digest
    assert _digests(root) == before


@dataclass(frozen=True)
class _InstalledConsole:
    executable: Path
    runtime: Path
    environment: dict[str, str]
    wheel_sha256: str


@pytest.fixture(scope="module")
def installed_console(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> _InstalledConsole:
    if request.config.getoption("benchmark_skip") and not request.config.getoption(
        "benchmark_only"
    ):
        pytest.skip("explicit benchmark selection required")
    if sys.platform != "linux":
        pytest.skip("publication requires Linux no-replace rename")
    root = tmp_path_factory.mktemp("preparation-installed-console")
    project = Path(__file__).parents[2]

    tool_environment = {
        name: os.environ[name]
        for name in (
            "COMSPEC",
            "LANG",
            "LC_ALL",
            "PATH",
            "PATHEXT",
            "SYSTEMROOT",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "UV_CACHE_DIR",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE",
        )
        if name in os.environ
    }

    def run(
        stage: str,
        *arguments: str,
        cwd: Path = root,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(  # noqa: S603 - controlled offline build/install commands.
                arguments,
                cwd=cwd,
                env=tool_environment if env is None else env,
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired):
            pytest.fail(
                f"installed-console setup failed at {stage}: process unavailable", pytrace=False
            )
        if result.returncode != 0:
            pytest.fail(
                f"installed-console setup failed at {stage}: exit {result.returncode}",
                pytrace=False,
            )
        return result

    # Select the real executable rather than a mise shim, so temporary HOME does
    # not depend on a workstation's tool-manager configuration.
    uv = next(
        (
            executable
            for entry in tool_environment.get("PATH", "").split(os.pathsep)
            if (executable := shutil.which("uv", path=entry)) is not None
            and Path(executable).resolve().stem != "mise"
        ),
        None,
    )
    if uv is None:
        pytest.fail("installed-console setup requires uv", pytrace=False)
    # Locate the existing cache before replacing HOME; provider and GitHub auth stay excluded.
    cache = run("cache discovery", uv, "cache", "dir").stdout.strip()
    setup_environment = {
        name: value
        for name, value in tool_environment.items()
        if name
        not in {
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        }
    }
    setup_environment.update(
        HOME=str(root / "setup-home"),
        USERPROFILE=str(root / "setup-home"),
        LOCALAPPDATA=str(root / "setup-data"),
        XDG_DATA_HOME=str(root / "setup-data"),
        XDG_CONFIG_HOME=str(root / "setup-config"),
        XDG_CACHE_HOME=str(root / "setup-cache"),
        UV_CACHE_DIR=cache,
        TMPDIR=str(root),
        TMP=str(root),
        TEMP=str(root),
        NO_COLOR="1",
    )
    tool_environment = setup_environment

    # Use the project's pinned builder and locked runtime/compare dependencies. No
    # dependency resolution or installation is part of an individual operation.
    distributions = root / "dist"
    run(
        "wheel build",
        uv,
        "build",
        "--offline",
        "--wheel",
        "--no-sources",
        "--out-dir",
        str(distributions),
        cwd=project,
    )
    (wheel,) = distributions.glob("*.whl")
    environment_root = root / "environment"
    run(
        "locked dependency installation",
        uv,
        "sync",
        "--offline",
        "--locked",
        "--all-extras",
        "--no-dev",
        "--no-install-project",
        "--python",
        sys.executable,
        cwd=project,
        env=setup_environment | {"UV_PROJECT_ENVIRONMENT": str(environment_root)},
    )
    scripts = environment_root / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    run(
        "wheel installation",
        uv,
        "pip",
        "install",
        "--offline",
        "--python",
        str(python),
        "--no-deps",
        str(wheel),
    )
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700)
    # Match the installed distribution workflow's allowlist, with PATH restricted
    # further to the venv: neither harness executables nor authentication are inherited.
    environment = {
        name: os.environ[name]
        for name in ("COMSPEC", "LANG", "LC_ALL", "PATHEXT", "SYSTEMROOT", "WINDIR")
        if name in os.environ
    }
    environment.update(
        PATH=str(scripts),
        HOME=str(runtime / "home"),
        XDG_DATA_HOME=str(runtime / "data"),
        WIN_PD_OVERRIDE_LOCAL_APPDATA=str(runtime / "data"),
        WIN_PD_OVERRIDE_APPDATA=str(runtime / "data"),
        TMPDIR=str(runtime),
        TMP=str(runtime),
        TEMP=str(runtime),
        NO_COLOR="1",
    )
    return _InstalledConsole(
        scripts / ("ithrl.exe" if os.name == "nt" else "ithrl"),
        runtime,
        environment,
        hashlib.sha256(wheel.read_bytes()).hexdigest(),
    )


@pytest.mark.parametrize("retained", [False, True], ids=["original", "retained"])
def test_installed_console_preparation(
    benchmark: Any,
    workload: _Workload,
    installed_console: _InstalledConsole,
    tmp_path: Path,
    retained: bool,
) -> None:
    from ithrl.cli.compare import prepare_comparison_profile
    from ithrl.cli.comparison_preparation import MAX_PREPARATION_BYTES

    original = tmp_path / "protected-original"
    original.mkdir(mode=0o700)
    _, saved, expected = workload.run(retained)
    profile, _ = prepare_comparison_profile(
        workload.workspace,
        expected.configuration,
        original,
        detect=False,
        experiment=expected.experiment,
    )
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    profile_path.chmod(0o600)
    profile_bytes = profile_path.stat().st_size
    assert profile_bytes <= MAX_PREPARATION_BYTES
    if workload.shape == "graph" and retained:
        assert profile_bytes >= MAX_PREPARATION_BYTES * 0.9
    before = _digests(workload.workspace.root.parent)
    inputs_before = _digests(tmp_path)
    runtime_before = _digests(installed_console.runtime)
    output_parent = tmp_path / "outputs"
    output_parent.mkdir(mode=0o700)
    common = (
        str(installed_console.executable),
        "prepare",
        "compare",
        str(workload.workspace.root),
        "--profile",
        str(profile_path),
        "--original-workspace",
        str(original),
        "--baseline",
        "retained" if retained else "original",
        "--remove",
        workload.removal.removed_context_ids[0],
        "--calibration-samples",
        "1",
        "--confirmation-samples",
        "7",
        "--positive-minimum-matches",
        "1",
        "--negative-maximum-matches",
        "0",
        "--alpha",
        "0.05",
        "--minimum-effect",
        "0.1",
        "--seed",
        "1",
        "--freshness",
        "10000",
        "--max-provider-calls",
        "0",
        "--max-wall-time",
        "10000",
        "--format",
        "json",
    )
    if retained:
        common += ("--result", str(workload.snapshot), "--proposal")
    profile_loops = (benchmark.cprofile_loops or 1) if benchmark.cprofile else 0
    # cProfile reuses setup arguments across its loops. Allocate every path before
    # timing, then consume one per invocation, including warmup and profile calls.
    available = iter([output_parent / f"bundle-{index}" for index in range(8 + profile_loops)])
    destinations: list[Path] = []

    def invoke() -> subprocess.CompletedProcess[str]:
        destination = next(available)
        destinations.append(destination)
        return subprocess.run(  # noqa: S603 - controlled installed console and sanitized fixtures.
            (*common, "--output", str(destination)),
            cwd=installed_console.runtime,
            env=installed_console.environment,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )

    benchmark.extra_info.update(
        workload.metrics,
        wheel_sha256=installed_console.wheel_sha256,
        profile_bytes=profile_bytes,
        scope="installed console startup through durable bundle publication",
    )
    # The subprocess wrapper and stdout capture are included in the command cost.
    result = benchmark.pedantic(invoke, rounds=7, iterations=1, warmup_rounds=1)
    summary = json.loads(result.stdout)
    assert summary["provider_calls"] == summary["actions_executed"] == 0
    assert summary["status"] == "structurally-prepared; native-admission-unchecked"
    for destination in destinations:
        assert {path.name for path in destination.iterdir()} == {
            "comparison.toml",
            "experiment.toml",
            "ablation.json",
        }
        configuration = tomllib.loads((destination / "comparison.toml").read_text())
        assert configuration["reference"]["removed_context_ids"] == list(
            expected.binding.reference.removed_context_ids
        )
        assert configuration["candidate"]["removed_context_ids"] == list(
            expected.binding.candidate.removed_context_ids
        )
        report = json.loads((destination / "ablation.json").read_text())
        assert report["provenance"]["sample_credit"] == 0
        assert report["provenance"]["execution_authorized"] is False
        assert report["provenance"]["baseline_mode"] == ("proposal" if saved else "full-original")
        if os.name == "posix":
            assert destination.stat().st_mode & 0o777 == 0o700
            assert all(path.stat().st_mode & 0o777 == 0o600 for path in destination.iterdir())
    assert _digests(workload.workspace.root.parent) == before
    assert {
        path: digest
        for path, digest in _digests(tmp_path).items()
        if Path(path).parts[0] != "outputs"
    } == inputs_before
    assert _digests(installed_console.runtime) == runtime_before
