"""Isolate provider-free application data and require explicit opt-in for live native tests."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast

import pytest
from platformdirs import user_data_path

from ci_report import CIReport
from native_support.smoke import PROFILES, Profile, SmokeOptions


@pytest.fixture(autouse=True)
def isolated_application_data(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep provider-free defaults away from user state; live profiles own their data root."""

    if request.node.get_closest_marker("native_smoke") is not None:
        return
    data_home = tmp_path / "application-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    # Windows known-folder APIs ignore XDG and LOCALAPPDATA; platformdirs owns
    # these explicit overrides and checks them before consulting the host.
    monkeypatch.setenv("WIN_PD_OVERRIDE_LOCAL_APPDATA", str(data_home))
    monkeypatch.setenv("WIN_PD_OVERRIDE_APPDATA", str(data_home))
    assert user_data_path("ithrl").is_relative_to(data_home)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ci-test-report",
        action="store_true",
        help="Check CI worker completion and report timings",
    )
    group = parser.getgroup(
        "native smoke", "Separately approved, budget-limited native smoke tests"
    )
    group.addoption("--native-smoke", choices=("preflight", "run"), default=None)
    group.addoption("--native-profile", choices=PROFILES, default=None)
    group.addoption("--native-model", default=None)
    group.addoption("--native-provider", default=None)
    group.addoption("--native-smoke-root", default=None)
    group.addoption("--native-capability-digest", default=None)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    # xdist's watcher launches a fresh subprocess before pytest_configure and
    # clears its own flag there. One approval must never authorize a second run.
    if config.getoption("native_smoke") is not None and config.getoption("looponfail", False):
        raise pytest.UsageError("native smoke requires serial execution without --looponfail")


def pytest_configure(config: pytest.Config) -> None:
    worker = hasattr(config, "workerinput")
    distributed = config.getoption("dist", "no") != "no" and bool(config.getoption("tx", ()))
    if config.getoption("native_smoke") is not None:
        if distributed or worker:
            raise pytest.UsageError("native smoke requires serial execution")
        _options(config)
    if config.getoption("ci_test_report") and not worker:
        workers = config.getoption("numprocesses", None) if distributed else 0
        if distributed and not workers:
            raise pytest.UsageError("--ci-test-report requires a fixed worker count")
        covered = bool(config.getoption("cov_source", ())) and not config.getoption("no_cov", False)
        config.pluginmanager.register(CIReport(workers, covered=covered))


def _options(config: pytest.Config) -> SmokeOptions:
    try:
        options = SmokeOptions(
            mode=config.getoption("native_smoke"),
            profile=cast(Profile, config.getoption("native_profile")),
            model=config.getoption("native_model") or "",
            provider=config.getoption("native_provider") or "",
            root=Path(config.getoption("native_smoke_root") or "."),
            capability_digest=config.getoption("native_capability_digest"),
        )
        options.validate(ci=bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")))
    except (OSError, TypeError, ValueError) as error:
        raise pytest.UsageError(str(error)) from None
    return options


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    mode = config.getoption("native_smoke")
    profile = config.getoption("native_profile")
    for item in items:
        marker = item.get_closest_marker("native_smoke")
        if marker is not None and (mode is None or marker.args[0] != profile):
            item.add_marker(
                pytest.mark.skip(reason="explicit native smoke opt-in and exact profile required")
            )


@pytest.fixture
def native_smoke_options(request: pytest.FixtureRequest) -> SmokeOptions:
    # Defence in depth for a direct fixture request or changed collection policy.
    if request.config.getoption("native_smoke") is None:
        pytest.skip("explicit native smoke opt-in required")
    return _options(request.config)
