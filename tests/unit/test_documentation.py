from __future__ import annotations

import json
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tomllib
from html.parser import HTMLParser
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import override
from urllib.parse import unquote, urlsplit

import pytest
import yaml
from git import Actor, Repo
from pydantic import TypeAdapter, ValidationError
from typer import BadParameter
from typer.cli import app as typer_cli
from typer.core import TyperGroup
from typer.main import get_command
from typer.testing import CliRunner

from docs_support import guide_example
from ithrl.ablation.contracts import AblationConfiguration
from ithrl.alternatives.contracts import AlternativesConfiguration
from ithrl.cli import app
from ithrl.comparison.contracts import ComparisonConfiguration, ComparisonConfirmation
from ithrl.comparison.engine import comparison_budget_bounds, comparison_budget_refusal
from ithrl.execution.budget import SamplingAttemptCost
from ithrl.execution.contracts import MAX_PROVIDER_CALLS_PER_ATTEMPT
from ithrl.fuzz.configuration import FuzzConfiguration
from ithrl.interactions.contracts import InteractionConfiguration
from ithrl.mutation import ContextSelection
from ithrl.preparation import ReductionPreparationSettings
from ithrl.runner.runtime import PROCESS_CANCELLATION_GRACE_SECONDS

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SITE_PAGES = frozenset(
    {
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
    }
) | frozenset(
    path.relative_to(PROJECT_ROOT / "docs").as_posix()
    for directory in ("decisions", "research")
    for path in (PROJECT_ROOT / "docs" / directory).glob("*.md")
)
SITE_ASSETS = frozenset({"third-party-notices.txt"}) | frozenset(
    f"branding/{name}"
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


def test_agent_skill_has_discoverable_frontmatter() -> None:
    skill = PROJECT_ROOT / "skills/ithrl/SKILL.md"
    lines = skill.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    metadata = yaml.safe_load("\n".join(lines[1:end]))
    assert isinstance(metadata, dict)
    assert metadata["name"] == skill.parent.name
    description = metadata["description"]
    assert isinstance(description, str)
    assert description.strip()
    assert len(description) <= 1024


def test_documented_commands_use_declared_options() -> None:
    """Check literal CLI examples against Typer without executing shell or provider commands."""
    root = get_command(app)
    paths = [
        PROJECT_ROOT / "README.md",
        *(PROJECT_ROOT / "docs" / page for page in sorted(SITE_PAGES)),
        *sorted((PROJECT_ROOT / "skills/ithrl").rglob("*.md")),
    ]
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for block in re.findall(r"^```(?:bash|sh|shell)\n(.*?)^```", source, re.M | re.S):
            for line in block.replace("\\\n", " ").splitlines():
                if not (match := re.match(r"^\s*(?:uv run )?ithrl (.+)", line)):
                    continue
                args = shlex.split(match[1])
                command = root
                while isinstance(command, TyperGroup) and args and not args[0].startswith("-"):
                    name = args.pop(0)
                    assert name in command.commands, (path, line)
                    command = command.commands[name]
                options = {flag for param in command.params for flag in param.opts}
                for arg in args:
                    if arg.startswith("--") and arg != "--help":
                        assert arg.partition("=")[0] in options, (path, line, arg)


def test_walkthrough_inputs_match_their_contracts() -> None:
    ReductionPreparationSettings.from_toml(
        guide_example("reduction.md", "2. Configure the experiment")
    )
    FuzzConfiguration.from_toml(guide_example("fuzzing.md", "Try locally"))
    profile = ComparisonConfiguration.from_toml(
        guide_example("comparison.md", "Try without a provider")
    )
    ContextSelection.model_validate_json(
        guide_example("ablation.md", "Prepare a local plan", "json")
    )
    for page, model in (
        ("alternatives.md", AlternativesConfiguration),
        ("interactions.md", InteractionConfiguration),
        ("ablation.md", AblationConfiguration),
    ):
        settings = tomllib.loads(guide_example(page, "Configure the investigation and budget"))
        # Preparation inherits the timeout from the saved comparison profile.
        timeout = profile.limits.attempt_timeout_seconds
        settings["limits"].setdefault("attempt_timeout_seconds", timeout)
        assert settings["limits"]["attempt_timeout_seconds"] == timeout
        model.model_validate_json(json.dumps(settings))


def test_saved_session_walkthrough_budgets_the_declared_removal() -> None:
    example = guide_example("comparison.md", "3. Configure the comparison")
    config = ComparisonConfiguration.from_toml(example.replace("CONTEXT_ID", "ctx-example"))
    assert config.objective == "degradation"
    assert not config.reference.removed_context_ids
    assert config.candidate.removed_context_ids == ("ctx-example",)
    cost = SamplingAttemptCost(
        provider_calls=MAX_PROVIDER_CALLS_PER_ATTEMPT,
        runner_seconds=config.limits.attempt_timeout_seconds + PROCESS_CANCELLATION_GRACE_SECONDS,
    )
    assert comparison_budget_refusal(config, cost) is None
    bounds = comparison_budget_bounds(config, cost)
    assert bounds.planned_attempts == 44
    assert bounds.planned_provider_calls == config.limits.max_provider_calls == 704


def test_open_cli_ranges_match_the_configuration_models() -> None:
    """Typer cannot express open endpoints, so check the custom parsers against the models."""
    root = get_command(app)
    assert isinstance(root, TyperGroup)
    prepare = root.commands["prepare"]
    assert isinstance(prepare, TyperGroup)
    for workflow, model, field in (
        ("compare", ComparisonConfirmation, "alpha"),
        ("compare", ComparisonConfiguration, "minimum_effect"),
        ("alternatives", AlternativesConfiguration, "alpha"),
        ("alternatives", AlternativesConfiguration, "margin"),
        ("interaction", InteractionConfiguration, "alpha"),
        ("interaction", InteractionConfiguration, "threshold"),
        ("ablate", AblationConfiguration, "alpha"),
        ("ablate", AblationConfiguration, "margin"),
    ):
        command = prepare.commands[workflow]
        option = next(param for param in command.params if param.name == field)
        contract = TypeAdapter(model.model_fields[field].rebuild_annotation())
        with command.context_class(command) as context:
            for value in (-1.0, 0.0, 0.5, 1.0, 1.5, 2.0, float("nan"), float("inf")):
                try:
                    contract.validate_python(value)
                except ValidationError:
                    with pytest.raises(BadParameter):
                        option.process_value(context, str(value))
                else:
                    assert option.process_value(context, str(value)) == value


def test_cli_reference_is_current_without_external_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("documentation generation attempted an external operation")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(import_module("ithrl.cli.extract"), "discover_native_sessions", forbidden)
    result = CliRunner().invoke(
        typer_cli,
        ["ithrl.cli", "utils", "docs", "--name", "ithrl", "--title", "CLI reference"],
    )
    assert result.exit_code == 0, result.output
    assert (PROJECT_ROOT / "docs/cli.md").read_text(
        encoding="utf-8"
    ) == result.stdout.rstrip() + "\n"


@pytest.fixture
def site_sources(tmp_path: Path) -> Path:
    # The theme reads Git timestamps and warns in strict mode without a commit.
    actor = Actor("Documentation fixture", "docs@example.invalid")
    with Repo.init(tmp_path) as repo:
        repo.index.commit("Documentation fixture", author=actor, committer=actor, skip_hooks=True)
    shutil.copy(PROJECT_ROOT / "mkdocs.yml", tmp_path / "mkdocs.yml")
    (tmp_path / "scripts").mkdir()
    shutil.copy(PROJECT_ROOT / "scripts/docs_theme.py", tmp_path / "scripts/docs_theme.py")
    docs = tmp_path / "docs"
    docs.mkdir()
    shutil.copytree(PROJECT_ROOT / "docs/branding", docs / "branding")
    for page in SITE_PAGES | SITE_ASSETS:
        (docs / page).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PROJECT_ROOT / "docs" / page, docs / page)
    return tmp_path


def _build_site(source: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict"],
        cwd=source,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_site_build_publishes_only_allowlisted_sources(site_sources: Path) -> None:
    docs = site_sources / "docs"
    (docs / "private.md").write_text("# Excluded\nPRIVATE_SENTINEL", encoding="utf-8")
    (docs / "receipt.json").write_text('{"private": "PRIVATE_SENTINEL"}', encoding="utf-8")
    (docs / "nested").mkdir()
    (docs / "nested/private.md").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "css").mkdir()
    (docs / "css/private.css").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "branding/private.json").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "branding/private.css").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "branding/private.ttf").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "branding/private.svg").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (docs / "branding/private.png").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    (site_sources / "plan.md").write_text("PRIVATE_SENTINEL", encoding="utf-8")
    result = _build_site(site_sources)
    assert result.returncode == 0, result.stdout + result.stderr
    site = site_sources / ".local/site"
    published_ids: dict[str, set[str]] = {}
    for page in SITE_PAGES:
        relative = Path(page)
        target = site / (
            relative.with_suffix(".html")
            if relative.name == "index.md"
            else relative.with_suffix("") / "index.html"
        )
        assert target.is_file()
        assets = _PageAssets()
        html = target.read_text(encoding="utf-8")
        assets.feed(html)
        published_ids[target.parent.relative_to(site).as_posix()] = assets.ids
        assert assets.urls
        assert "ithrl" in assets.metadata["og:title"]
        assert assets.metadata["description"] == assets.metadata["og:description"]
        assert assets.metadata["description"].strip()
        if page == "index.md":
            # The stock mobile menu omits nested sections and external links.
            menu = html.partition('id="bottom-sidebar"')[2].partition("</dialog>")[0]
            assert 'href="research/"' in menu
            assert 'href="decisions/"' in menu
            assert 'href="https://github.com/eberkut/ithrl/blob/main/ROADMAP.md"' in menu
        if page == "cli.md":
            assert f"<title>{assets.metadata['og:title']}</title>" in html
            assert '<pre tabindex="0">' in html
        if page == "native-runs.md":
            # Preserve incoming links after moving the task procedures to separate guides.
            assert {
                "select-a-saved-decision",
                "prepare-native-reduction",
                "1-inspect-the-local-capabilities",
                "2-configure-the-experiment",
                "optional-section-removal-settings",
                "3-generate-and-inspect-the-complete-plan-and-budget",
                "4-run-the-experiment",
                "context-fuzzing",
                "run-the-synthetic-native-campaign",
                "compatibility-and-measurements",
            } <= assets.ids
        for url in assets.urls:
            parsed = urlsplit(url)
            assert not parsed.scheme, f"External asset: {url}"
            assert not parsed.netloc, f"External asset: {url}"
            asset = target.parent / unquote(parsed.path)
            assert asset.is_file(), f"Missing asset in {page}: {url}"
            assert asset.stat().st_size > 0
    # MkDocs cannot validate the absolute site links in the GitHub and PyPI README.
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    for link in re.findall(r"\]\(https://eberkut\.github\.io/ithrl/([^)]*)\)", readme):
        path, _, fragment = link.partition("#")
        page_ids = published_ids[Path(path).as_posix()]
        assert not fragment or fragment in page_ids, link
    notices = (site / "third-party-notices.txt").read_text(encoding="utf-8")
    assert f"mkdocs-shadcn {version('mkdocs-shadcn')}" in notices
    assert not (site / "receipt.json").exists()
    assert not list(site.rglob("*.md"))
    search = json.loads((site / "search/search_index.json").read_text(encoding="utf-8"))
    assert search["docs"]
    assert {path.name for path in (site / "fonts").iterdir()} == {
        "Geist.woff2",
        "GeistMono.woff2",
        "Inter.woff2",
        "Inter-Italic.woff2",
    }
    assert {path.name for path in (site / "css/pygments").iterdir()} == {
        "shadcn-light.css",
        "github-dark.css",
    }
    assert {path.name for path in (site / "js").iterdir()} == {
        "callbacks.js",
        "copy-button.js",
        "dark.js",
        "sidebar.js",
        "slider.js",
        "toc.js",
    }
    for name in SITE_ASSETS:
        assert (site / name).read_bytes() == (PROJECT_ROOT / "docs" / name).read_bytes()
    assert "fetchStargazers(" not in (site / "index.html").read_text(encoding="utf-8")
    assert "cdnjs.cloudflare.com" not in (site / "index.html").read_text(encoding="utf-8")
    assert not (site / "img/favicon.ico").exists()
    assert {
        path.relative_to(site).as_posix()
        for path in (site / "branding").rglob("*")
        if path.is_file()
    } == {name for name in SITE_ASSETS if name.startswith("branding/")}
    assert all(
        b"PRIVATE_SENTINEL" not in path.read_bytes() for path in site.rglob("*") if path.is_file()
    )


class _PageAssets(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.ids: set[str] = set()
        self.metadata: dict[str, str] = {}

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "meta" and (name := attributes.get("property") or attributes.get("name")):
            self.metadata[name] = attributes.get("content") or ""
        if identifier := attributes.get("id"):
            self.ids.add(identifier)
        if tag == "script" or tag == "img":
            url = attributes.get("src")
        elif tag == "link" and attributes.get("rel") in {"stylesheet", "shortcut icon", "icon"}:
            url = attributes.get("href")
        else:
            return
        if url:
            self.urls.append(url)


@pytest.mark.parametrize("link", ["missing.md", "results.md#missing-anchor"])
def test_strict_site_build_refuses_broken_links(site_sources: Path, link: str) -> None:
    index = site_sources / "docs/index.md"
    index.write_text(index.read_text(encoding="utf-8") + f"\n[Broken]({link})\n", encoding="utf-8")
    result = _build_site(site_sources)
    assert result.returncode != 0
    assert link in result.stderr


def test_issue_forms_require_sanitized_reports_and_offer_private_security() -> None:
    templates = PROJECT_ROOT / ".github/ISSUE_TEMPLATE"
    config = yaml.safe_load((templates / "config.yml").read_text(encoding="utf-8"))
    assert config["blank_issues_enabled"] is False
    assert any(
        link["url"] == "https://github.com/eberkut/ithrl/security/advisories/new"
        for link in config["contact_links"]
    )
    for name in ("bug.yml", "compatibility.yml", "proposal.yml"):
        form = yaml.safe_load((templates / name).read_text(encoding="utf-8"))
        assert form["name"]
        assert form["description"]
        fields = [item for item in form["body"] if item["type"] != "markdown"]
        ids = [item["id"] for item in fields]
        assert len(ids) == len(set(ids))
        assert any(
            field["type"] == "checkboxes"
            and any(option.get("required") for option in field["attributes"]["options"])
            for field in fields
        )
        # No labels/assignees that require unverified remote setup.
        assert not form.get("labels")
        assert not form.get("assignees")
        assert "credentials" in json.dumps(form).lower()


def test_pages_workflow_deploys_only_generated_site_from_trusted_main() -> None:
    workflow = yaml.safe_load(
        (PROJECT_ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
    )
    assert set(workflow["on"]) == {"push", "workflow_dispatch"}
    assert workflow["on"]["push"]["branches"] == ["main"]
    assert workflow["permissions"] == {}
    assert workflow["concurrency"]["cancel-in-progress"] is False
    build = workflow["jobs"]["build"]
    assert build["if"] == "github.repository == 'eberkut/ithrl' && github.ref == 'refs/heads/main'"
    assert build["permissions"] == {"contents": "read"}
    upload = next(
        step
        for step in build["steps"]
        if step.get("uses", "").startswith("actions/upload-pages-artifact@")
    )
    assert upload["with"] == {"path": ".local/site", "retention-days": 1}
    deploy = workflow["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert "if" not in deploy  # The default success gate must block failed/skipped builds.
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert deploy["environment"]["name"] == "github-pages"
    assert len(deploy["steps"]) == 1
    assert deploy["steps"][0]["uses"].startswith("actions/deploy-pages@")
