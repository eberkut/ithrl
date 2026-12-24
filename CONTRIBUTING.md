# Contributing

Use [GitHub issues](https://github.com/eberkut/ithrl/issues) for questions, proposals and bug
reports. For bugs, include the ithrl version, platform, sanitized error code and reproduction
steps. Keep sessions, cases, proprietary source and credentials private.
[Report suspected vulnerabilities privately](https://github.com/eberkut/ithrl/security/advisories/new).

## First contribution

1. Agree on the change in an issue. Only collaborators can open pull requests. Ask the maintainer
   about access before starting work if you need it.
2. [Set up the locked environment](#development-setup) and check that `uv run ithrl --help` lists
   the commands.
3. [Make the change](#preparing-a-change), including tests for any new behavior and failure paths.
4. Run the [checks for your change](#focused-feedback). For documentation, start with the
   [documentation checks](#building-and-checking-documentation). These run without a model account.
5. [Open a pull request](#pull-request-review) linking the issue. Describe the change, what you
   verified and which checks you left to CI.

For specialized changes, see [workflows and dependencies](#workflow-and-dependency-checks),
[integration tests](#credential-free-integration-tests) and
[opt-in native smoke tests](#opt-in-native-smoke-tests).

## Development setup

Use [uv](https://docs.astral.sh/uv/) at the version required by `tool.uv.required-version` in
`pyproject.toml`, and Python 3.12, 3.13 or 3.14. CI reads the same uv requirement through
`setup-uv`'s `version-file` input. Python 3.14 is the primary development version. From the
repository root:

```bash
uv sync --locked --all-groups --all-extras
uv run ithrl --help
```

The [bundled example](README.md#try-it) also works from a checkout; prefix `ithrl` commands with
`uv run`. It does not depend on test fixtures.

## Checks

### Focused feedback

Start with the exact test IDs for the changed behavior and its refusal paths. For example, after
the locked sync, check store validation and rerun failures within that module.

```bash
uv run --locked pytest --no-cov -q tests/unit/test_observations_validation.py
uv run --locked pytest --no-cov -q --lf tests/unit/test_observations_validation.py
```

With no cached failures, `--lf` runs the selection. Prefer explicit IDs when sharing a checkout.
For wider feedback in a trusted checkout, run the short module list.

```bash
uv run --locked pytest --no-cov -q @tests/quick.txt
```

Pytest reads this file as command arguments before collection. Review new entries against a
one-minute warm local budget and update paths on rename. New cases in listed modules join
automatically. The list omits expensive workflows. Run the checks for each affected workflow even
when the quick tests pass. CI always uses its own discovery and the applicable merge gates.

| Change | Start with | Also check |
| --- | --- | --- |
| Validation or inference | Affected unit cases and refusals | Quick list for shared rules |
| Storage or recovery | Store validation and affected recovery case | Owning engine and restart workflow |
| Sampling or decisions | Budget and inference tests | Sampling collection and affected campaigns |
| CLI | Command and refusal cases | Associated workflow tests |
| Runtime or isolation | Process and harness capability tests | Mock-native workflows and applicable patch grading |
| Test infrastructure | Controller and native gate tests | Serial and parallel equivalence |
| Packaging | Archive or installed distribution cases | All three installed-package jobs |
| Documentation | [Documentation checks](#documentation) | Publication boundaries |
| Workflow | Release workflow tests and offline arbitre | Applicable jobs and required summaries |

After changing test infrastructure or upgrading pytest, xdist or pytest-cov, exercise worker
completion and native smoke safeguards without starting a native harness.

```bash
uv run --locked pytest --no-cov -q tests/unit/test_ci_report.py tests/integration/test_ci_workers.py tests/unit/test_native_smoke_gates.py
```

The worker tests run their own covered child suite. If `test_worker_completion` fails after an
upgrade, check how pytest-cov acknowledges saved worker data (`cov_worker_node_id` in 7.1).
Both the successful save and the missing acknowledgement must still be tested.

For a recovery change, start with the process-loss case, then check interaction recovery through the
CLI and engine.

```bash
uv run --locked pytest --no-cov -q tests/integration/test_interaction_recovery.py::test_process_loss_keeps_unresolved_dispatch_and_never_redispatches_it
uv run --locked pytest --no-cov -q tests/integration/test_interaction_engine.py tests/integration/test_interaction_recovery.py tests/integration/test_interactions_cli.py
```

Use separate checkouts for concurrent work. If sharing one, avoid concurrent edits to test inputs.
Give each person or agent and interpreter a distinct absolute `UV_PROJECT_ENVIRONMENT`, pytest
`-o cache_dir=...` and `COVERAGE_FILE`. For repeated focused runs after a large suite, a fresh
private temporary root avoids cleaning previous runs. Only pass a new disposable path to
`--basetemp` because pytest removes existing contents. Preserve failure evidence.

Report the commands run, results and any checks left to CI. Reuse CI results for the exact revision.

### Full validation

Run the same checks locally in serial mode for debugging.

```bash
uv lock --check
uv run ruff check .
uv run ruff format --check .
uv run rumdl fmt --check .
uv run rumdl check .
uv run ty check
uv run pytest --ignore=tests/packaging --durations=20
uv run radon cc src/ithrl --min B --show-complexity --total-average
uv run radon mi src/ithrl --min B --show
uv export --locked --only-group build |
  uv build --sdist --wheel --no-sources --build-constraints - --require-build-hashes
ITHRL_DIST_DIR=dist uv run pytest -o addopts= tests/packaging
```

Non-packaging tests and the synthetic example need no provider credentials or external network
access. Native-runner tests need Linux, Bubblewrap and OpenSSL; their HTTPS fixture runs locally.
Packaging checks may download build and runtime dependencies. Radon reports are review signals.

CI runs tests, dependency audits and installed-package checks on Python 3.12–3.14. It collects
branch coverage and enforces the configured threshold on Python 3.14. Python 3.12 and 3.13 run the
full suite with `--no-cov` to avoid slower branch tracing.

To reproduce CI scheduling, add `--ci-test-report -n 3 --dist=loadfile --max-worker-restart=0` to
`uv run pytest --ignore=tests/packaging --durations=20`. Scheduled Python 3.14 keeps the report and
runs serially to catch order dependencies. With the built distributions in `ITHRL_DIST_DIR`, the
installed tests use `--ci-test-report -n 2 --dist=load --maxschedchunk=1 --max-worker-restart=0`.
Keep these flags on the specific command. Live smoke modes require a single serial run without
`--looponfail`. The report sums setup, call and teardown time per module across workers. Use elapsed
job and step times to measure speedup.

CI builds one wheel/sdist pair. Every Python version tests that wheel and rebuilds and installs a
wheel from the sdist outside the checkout. Both builds require hashes from the locked `build`
group. Keep its Hatchling pin aligned with `build-system.requires`. Version output must match
artifact metadata. To test a local wheel as an isolated tool, pass its path to `uv tool install`
or `pipx install`.

For local matrix runs, set `UV_PYTHON` on every command. Use separate environments, test caches and
coverage files for parallel runs; otherwise run versions sequentially. Pass `--no-cov` directly to
pytest for compatibility runs without coverage.

Install the local hooks with `uv run pre-commit install`; run them on the whole repository with
`uv run pre-commit run --all-files`. Ruff and rumdl format files in place. CI checks formatting
without modifying files.

Pre-commit builds Betterleaks with Go on first use. The hook scans only the staged diff, even
with `--all-files`. The Workflows job scans all tracked files. Both scans redact findings and
disable online credential checks. Limit exceptions in `betterleaks.toml` to the specific file
paths and values that caused a false positive.

Markdown-only PRs skip Python linting, typing, unit tests and dependency audits. They still run
Markdown, documentation, strict site, workflow, dependency-review and package checks. Mixed changes,
unknown paths, configuration changes or 3,000 or more changed files require full validation;
classification includes deleted files and both sides of renames. Failed detection fails Workflows.
Main, scheduled, manual and release runs always validate fully. The required `Python tests` summary
accepts a skipped matrix only after successful Markdown-only classification; missing decisions,
failures and unexpected skips fail it.

The logo sources, usage rules and regeneration commands are in [branding](docs/branding/README.md).

### Typing

The ty and Ruff settings in [`pyproject.toml`](pyproject.toml) define the typing policy. Resolve
warnings as well as errors. Use a selective `# ty: ignore[rule]` where a test deliberately violates
a typed contract. For external typing defects, verify a minimal reproducer and check for an
upstream fix before adding a suppression; explain the mismatch beside the affected diagnostic.
Preserve precise types and runtime validation rather than widening interfaces to `Any`.

## Performance and maintainability

Test each invariant at the lowest layer that establishes it. Keep pure decisions and validation in
unit tests and serialized formats and protocols in contract tests. Use integration tests for real
storage, recovery and orchestration, even with fake providers. Exercise isolation and permissions
with real OS facilities. Keep installed artifacts, measured benchmarks and explicitly authorized
live qualification in their dedicated suites.

Measure the affected workflow before optimizing it. Keep sanitized input generation and setup
outside timings; record the revision, locked environment, input size, repeats and noise. Measure
allocations separately from elapsed time. Include index/cache construction and retained memory,
then repeat the same workload after the change. Provider latency and local implementation overhead
are separate measurements.

- Choose collections for their operations: a set for repeated membership, a dictionary for keyed
  lookup, and a sequence for authoritative order. For example, fuzz proposal membership can use a
  local set while seeded traversal retains the original sequence. Measure scaling near admitted
  limits as well as small inputs; Radon scores alone do not justify a refactor.
- Keep reusable derived facts with the owner of their immutable inputs. Define copy/invalidation
  behavior and memory bounds before adding a cache. A frozen model can still copy stale derived
  state. Do not expose mutable internal indexes or borrow mutable native records across owners.
- Bound both output and examined work. Count rejected and duplicate proposals where the work cap
  requires it. Avoid repeated whole-input scans when the required operation is a keyed lookup.
  Release large temporary buffers before processing the next item.
- Batch fresh persistence reads where their consistency contract permits it. Preserve schema,
  identity, chronology and corruption checks, locks, durable dispatch and accounting. Persisted
  files and external state need fresh validation; an in-memory cache is not their authority. Reuse
  validated facts within one synchronous operation; refresh after callbacks, waits or execution.
- Test configurable limits with small inputs at the exact boundary and one beyond; assert policy
  defaults separately when needed. Use sparse files for size-only filesystem checks. Share completed
  immutable fixture data, not mutable cases or stores. Retain real process, SQLite and distribution
  checks when they establish lifecycle, recovery or artifact behavior.
- Share an existing mechanism only when its ownership, errors and side effects fit. Require a
  concrete maintenance benefit from abstractions; keep different harness and statistical rules
  explicit. Compare behavior, failure paths and recovery as well as performance.
- Simplify test code as well as production code. Test observable behavior at the appropriate
  unit, integration or end-to-end boundary. Remove redundant or unreachable branches instead of
  adding tests solely to raise coverage.
- Use standard temporary-directory facilities for disposable validation and benchmark artifacts.
  Do not hard-code workstation paths or depend on a maintainer's scratch-directory layout.

### Benchmarks

The permanent [pytest-benchmark](https://pytest-benchmark.readthedocs.io/en/latest/) workloads
live in `tests/benchmarks/`. They use sanitized inputs and no native harness or provider.
Ordinary test runs skip them. From the repository root, save a baseline before changing code:

```bash
uv run pytest tests/benchmarks --benchmark-only --no-cov --benchmark-save=before
```

To debug a workload after the locked sync, replace `tests/benchmarks` with its pytest node ID.
This runs assertions without measurement repetitions. Setup can still be expensive. Use the full
benchmark command for measurements and repeated-publication checks.

```bash
uv run --locked pytest -o addopts= --strict-config --strict-markers --no-cov --benchmark-disable tests/benchmarks -rs
```

After the change, compare against the saved baseline. Replace `0001` with the run ID printed
by `--benchmark-save=before`.

```bash
uv run pytest tests/benchmarks --benchmark-only --no-cov --benchmark-compare=0001 --benchmark-save=after
```

The plugin keeps saved runs under the ignored `.benchmarks/` directory. Compare identical workloads
on the same interpreter and machine with low competing load. Check the distributions and memory
tradeoffs; do not infer a regression from a small noisy difference. Keep setup outside the measured
call and assert outcomes. Stateful workloads need equivalent starting state for every round.

CI runs the benchmarks on Python 3.14 in the existing Quality job. Non-PR runs retain the generated
JSON as `benchmarks-python-3.14` artifacts for 90 days. Download comparable runs and inspect them
with `uv run pytest-benchmark compare FIRST.json SECOND.json`. There is no elapsed-time failure
threshold; benchmark assertions still fail on incorrect behavior. Saved JSON contains machine and
commit metadata; raw profiles and private-workflow inputs do not belong in these artifacts.

## Workflow and dependency checks

For GitHub Actions or Dependabot changes, use the arbitre release pinned in
[CI](.github/workflows/ci.yml):

```bash
arbitre --no-online --strict-exit
```

CI uses its default correctness/security profile, with online lookups and automatic fixes disabled.

Audit the resolved runtime dependencies, optional extras and every dependency group, including
development, docs and audit tooling, from `uv.lock`. Run this in Bash with the locked environment
synchronized:

```bash
set -o pipefail
uv export --locked --all-groups --all-extras --no-emit-project --format requirements.txt |
  uv run --locked --group audit pip-audit --strict --disable-pip --require-hashes -r /dev/stdin
```

The audit sends locked package names and versions to PyPI's vulnerability service. It installs
nothing, resolves no alternatives and applies no fixes. It covers locked versions, not entire
dependency ranges. For dependency changes, run it on each supported Python version to evaluate
markers. Dependabot and Dependency Review cannot replace it: GitHub's dependency graph may omit
lockfile packages.

The PR dependency-review job rejects newly introduced known vulnerabilities at any severity across
runtime, development and unknown scopes. It uses a read-only token and does not check out or execute
PR code. If it reports incomplete dependency snapshots, wait for GitHub's graph update and rerun
the job. License checks are disabled.

CI runs weekly on Monday at 06:17 UTC to detect new advisories. Dependabot checks Python, Actions
and pre-commit dependencies weekly, groups minor/patch updates and leaves majors individually
reviewable. Ordinary updates have a seven-day cooldown; security updates have none. Updates are
never automatically merged.

## Documentation

Use `uv run rumdl fmt .` to format Markdown, then `uv run rumdl check .` to lint it. The same
version and `pyproject.toml` configuration apply to pre-commit and CI. Prose wraps at 100
characters; commands and tables retain their layout. MkDocs syntax is recognized within `docs/`. The
generated CLI reference has narrow exceptions for Typer's prompts, option alignment and wrapping;
its byte-for-byte generation check remains enforced. The generated changelog keeps each entry on
one source line, with a line-length exception.
These source-formatting rules do not apply to GitHub issue or PR bodies.

Keep a short installation example in the README and the complete walkthrough, task guides and
reference in `docs/`. Keep the two examples consistent. Support, security and conduct policies live
at the repository root. Keep private sessions, cases and credentials out of documentation and
generated output.
Keep release-specific feature lists and release-preparation status out of README; use the
changelog, releases and roadmap.

### Writing and review

Start with the reader's task. Use [Diátaxis](https://diataxis.fr/start-here/) to distinguish a
guided learning example, a task-specific how-to, reference facts and explanation. A README can
combine orientation and first use; do not split pages just to fill those categories.

- Put prerequisites before commands, conditions before dependent actions and the expected result
  after a step that needs verification. Use numbered steps for a sequence and tables for
  comparisons.
- State what the reader can do or conclude. Prefer concrete verbs and established terms; remove
  filler, promotional claims, rhetorical contrasts and sentences that repeat their heading.
  For example, replace “It is important to note that execution requires explicit acknowledgement”
  with “After reviewing the plan, pass `--acknowledge-model-execution` to allow provider calls.”
- Describe current behavior directly. Keep work-in-progress status and session chronology in issues.
- Give each topic one owner. Keep options in the generated CLI reference, procedures in user guides,
  measurements in `docs/measurements.md`, rationale in decisions and methods in research. Link to
  detail instead of repeating it. Keep essential safety conditions beside the affected action.
- Shorten without widening claims. Preserve tested profiles, statistical conditions, costs,
  uncertainty, failed outcomes and historical context. “The screen passed” does not mean
  “preservation is confirmed.” Check commands against the current CLI and qualify future work.
  Explain limits that affect the documented use or conclusion; keep broader research questions in
  their owning issues.
- Follow [W3C's writing guidance](https://www.w3.org/WAI/tips/writing/): use descriptive link text,
  ordered headings and useful image alternatives. Do not rely on color alone. Keep code blocks
  executable or identify placeholders before the command.
- Write docstrings for callers and comments for maintainers. State useful contracts, intent,
  constraints or workaround reasons; omit narration of the adjacent code. Keep comments accurate
  when the implementation changes.

Before review, check: can the intended reader find the task, run its steps and interpret the
result? Does each paragraph add information? Are terms, claims, links and generated content current?
Check the [documentation commands](#building-and-checking-documentation) below after edits.

For additional guidance, consult the
[Google developer documentation style guide](https://developers.google.com/style),
[Microsoft Writing Style Guide](https://learn.microsoft.com/en-us/style-guide/welcome/)
and
[Stack Overflow's code-comment guidance](https://stackoverflow.blog/2021/12/23/best-practices-for-writing-code-comments/).
Follow this project's conventions where they differ. Use judgment rather than word-count targets;
explanations and research need enough detail to support their conclusions.

### Documentation ownership

[ROADMAP.md](ROADMAP.md) describes future direction. GitHub issues own actionable scope,
dependencies, acceptance criteria and status; release milestones group scope and the public
[Project](https://github.com/users/eberkut/projects/1/views/4) provides views of those same issues.
Link implementation pull requests to their owning issues and record relevant validation before
closing them. Keep future plans separate from current support claims.

Use [architecture](docs/architecture.md) to locate current contracts,
[decision records](docs/decisions/index.md) for significant choices and alternatives, and
[research](docs/research/index.md) for methods, measurements and reproducibility. Amend the owning
document instead of maintaining a second plan. Use dated decision records for consequential
architectural choices, with context, alternatives and consequences. Routine repository tooling and
configuration changes do not need ADRs. Match the existing format and preserve accepted decisions;
record a superseding decision when the architecture changes.

Before evaluating a new study, declare its tested domain, criteria, seeds, budget and intended
claims. Report costs across complete workflows, including failed and incomplete work, and document
the alternatives and limitations needed to interpret the results.

### Maintaining the agent skill

Edit the [skill and its workflow reference](skills/ithrl/) together. Repository installers read
`skills/ithrl/` directly. The wheel includes the same files at `ithrl/.agents/skills/ithrl/`.
The source distribution retains `skills/ithrl/` so rebuilding the wheel preserves the skill.
The [packaging tests](tests/packaging/test_distribution.py) compare the files in both archives
and installed wheels with the editable source. Update the [installation guide](docs/agent-skill.md)
if discovery or installation changes.

### Building and checking documentation

The `docs` group pins MkDocs and the shadcn theme. Search runs in the browser; the site bundles
fonts and scripts. GitHub star-count requests and raw Markdown copying are disabled. When changing
the theme or extensions, review the asset allowlist in `scripts/docs_theme.py`, the
[third-party notices](docs/third-party-notices.txt) and the rendered site. To preview:

```bash
uv sync --locked --all-groups --all-extras
uv run --group docs mkdocs serve
```

`mkdocs.yml` admits public pages and Markdown files in the dedicated `docs/decisions/` and
`docs/research/` directories. These directories contain publication-ready material only. Add new
pages to navigation; a page within an admitted directory needs no per-file package/test entry.
When adding a public directory or asset type, update the site/sdist publication boundaries and
their tests together. Never set `docs_dir` to the repository root. Keep raw evidence and generated
research outputs outside the documentation sources.

After changing CLI options or help, regenerate the committed reference with Typer:

```bash
uv run typer ithrl.cli utils docs --name ithrl --title 'CLI reference' --output docs/cli.md
```

Generation reads command metadata without invoking the commands. Verify reference drift,
publication boundaries, issue forms, page links and anchors with:

```bash
uv run pytest -o addopts= tests/unit/test_documentation.py -q
uv run --group docs mkdocs build --strict
```

Build output stays in ignored `.local/site/`. Strict builds validate local documentation links;
they do not verify remote URL availability.

The [documentation workflow](.github/workflows/pages.yml) builds and deploys
`https://eberkut.github.io/ithrl/` on pushes to `main`, or when a maintainer runs it manually
from `main`. It checks the documentation before uploading only the generated site. Deployment
runs in a separate `github-pages` environment job without checking out or executing project code.
Pull requests receive read-only documentation checks through CI and cannot deploy.

Repository administrators must select **Settings → Pages → Source: GitHub Actions** and restrict
the `github-pages` environment to `main`. No custom domain, separate
site repository, `gh-pages` branch or personal access token is needed. After a successful
deployment, check the pages, navigation and static assets on the
[published site](https://eberkut.github.io/ithrl/).

## Credential-free integration tests

The sampled CLI tests exercise calibration, search, fresh confirmation, observations, result
publication and exact resume with a mock runner:

```bash
uv run pytest -o addopts= tests/integration/test_sampled_cli.py -q
```

Mock-native tests exercise the three current native target profiles through isolated mock harness
processes. They cover context-sensitive reduction, immutable inputs, action denial, cleanup,
accounting and budget refusal:

```bash
uv run pytest -o addopts= tests/integration/test_native_calibration.py -q
```

Fuzz CLI tests cover harness-free inspection, consent, bounded collection, unsuccessful outcomes,
interruption and exact resume without provider requests:

```bash
uv run pytest -o addopts= tests/integration/test_fuzz_cli.py -q
```

These tests establish local contracts. Native qualification is recorded in the
[measurements](docs/measurements.md).

## Opt-in native smoke tests

Profiles are `codex-final`, `copilot-final` and `copilot-shell`. They are skipped by default and
refuse opt-in when `CI` or `GITHUB_ACTIONS` is set. Live mode makes real model requests.

Use a private evidence parent outside the checkout and existing harness authentication. The
installed harness and Bubblewrap must pass isolation/capability checks. Never put credentials in
arguments or case content. Inspect the exact profile, model, provider and limits before execution.

Start with structural preflight, which runs bounded local probes with network denied and no model
turn. The host filesystem and harness executable are read-only; only private disposable state is
writable:

```bash
uv run pytest -o addopts= tests/live -m native_smoke -s \
  --native-smoke preflight --native-profile PROFILE \
  --native-model MODEL --native-provider PROVIDER \
  --native-smoke-root /absolute/private/evidence-parent
```

Inspect the printed plan and private `preflight.json`. To authorize provider execution, use its
exact capability digest. For Copilot, `PROVIDER` must be `github-copilot`:

```bash
uv run pytest -o addopts= tests/live -m native_smoke -s \
  --native-smoke run --native-profile PROFILE \
  --native-model MODEL --native-provider PROVIDER \
  --native-smoke-root /absolute/private/evidence-parent \
  --native-capability-digest APPROVED_DIGEST
```

Every invocation creates fresh private state, harmless session content and an empty original
workspace. Calibration requires two matching attempts and permits at most two, each bounded at 120
seconds plus cancellation grace. Codex allows up to 32 provider calls across the two attempts;
either Copilot profile allows up to two. In the shell profile, `pwd` is visible but denied.

Returned actions never execute. Hosted tools, MCP and tool-side network effects remain forbidden. An
input-token cap cannot be enforced. Private evidence records known counts and unknown acceptance
explicitly. Unsupported or unsuccessful profiles fail the test without skipping or retrying.

## Preparing a change

Keep changes focused and add tests for changed behavior and failure paths. Update the relevant
user guide when commands or results change. Use Conventional Commit subjects, such as
`fix(extract): reject conflicting selectors`.

Changes to native protocols, reconstruction, permissions or provider accounting need review of
the affected safety boundary. Mock tests establish local contracts; claims of native support also
need capability, isolation, calibration and live-use evidence for the target profile.

### Pull request review

Pull requests are squash-merged, with the PR title becoming the commit subject. Use a Conventional
Commit title, such as `fix(codex): handle overload responses` or
`docs: explain confirmation results`. The title check reruns on title edits and new pushes; it reads
metadata without checking out PR code. Make sure the required CI and CodeQL checks pass and resolve
review conversations before merging.

CodeRabbit reviews PRs when they are ready for review and posts feedback in a walkthrough and
inline comments. Read all review feedback, including collapsed nitpicks and follow-ups. Address
relevant findings or explain why a suggestion does not apply. The maintainer makes the final review
and merge decisions.

Keep PR descriptions focused on the change and its tradeoffs. Include validation details when they
help assess behavior beyond visible CI.

CodeRabbit's optional planning and code-generation features are configured in
[`.coderabbit.yaml`](.coderabbit.yaml). A paid CodeRabbit account is not required to contribute.

## Preparing a release

Maintainers need repository and package-publishing access. Before release, justify and document
any feature-parity exception between supported harnesses.

Python Semantic Release, pinned in the `release` dependency group, calculates versions from
Conventional Commits. `pyproject.toml` is the version source; installed CLI and Codex client
metadata read that distribution version. The tool generates `CHANGELOG.md` from the full release
history, omitting routine build, CI, documentation, style and test commits. Its
[template](.github/changelog/CHANGELOG.md.j2) keeps lists compact, with one entry per source line.
Change the template to adjust formatting; do not edit generated entries by hand.

Review and merge generated version/notes changes through a PR. CI tests the prepared version;
publication builds that committed version.

Use `main` with complete history and all existing release tags available. Preview the next version
without changing files, the index, commits, tags or remote state:

```bash
uv run --locked --group release semantic-release --noop version --print
```

`semantic-release version` writes **and stages** the version and changelog, even with
`--no-commit`. Obtain approval for those local staging changes before running it. For worktree-only
review, run it in a disposable checkout and transfer the reviewed file changes. To prepare:

```bash
uv run --locked --group release semantic-release version \
  --no-commit --no-tag --no-push --no-vcs-release --skip-build
uv lock --upgrade-package ithrl
```

The lock update remains unstaged. Review all generated changes, confirm version consistency and
public-safe release notes, then run the affected checks before proposing the signed commit.
Preparation creates no commit, tag or hosted release and uploads no package. Publication requires
separate approval of the source commit, version, artifacts and destinations.

### Publishing a prepared release

The manually dispatched [release workflow](.github/workflows/release.yml) uses the existing CI
workflow to check the exact source commit, build one release wheel/sdist pair and test installation
on Python 3.12–3.14. It uploads to TestPyPI, waits for production approval, then promotes those
same distribution bytes to PyPI and GitHub Releases. Ordinary pushes and pull requests do not
publish packages. No native harness or model request is part of release automation.

Before dispatch, the source must be reviewed and committed on `main`, with successful CI and
the applicable hosted security checks for that commit. Verify account recovery readiness, package
ownership and the following repository/index settings:

- PyPI and TestPyPI Trusted Publishers bind `eberkut/ithrl`, `release.yml` and their respective
  `pypi` / `testpypi` environments. Publishing uses OIDC, without a stored PyPI API token.
- Both environments admit only `main`, require the maintainer's approval, permit self-review and
  disallow administrative approval bypass. Environment declarations in YAML do not configure these
  protections; verify the actual settings before dispatch.
- Release-tag rules permit the maintainer's signed-tag creation and prevent unapproved tag
  replacement or deletion. The workflow never creates a tag.

The release workflow accepts dispatches only from the repository maintainer. Supply the full source
commit SHA and exact final `X.Y.Z` version. Replace the placeholders with the reviewed values:

```bash
gh workflow run release.yml --repo eberkut/ithrl --ref main \
  -f version=X.Y.Z -f source-sha=FULL_APPROVED_COMMIT_SHA
```

1. After source verification and validation pass, approve the `testpypi` deployment on the run's
   GitHub page. This authorizes the public TestPyPI upload.

2. Inspect the successful **Publish TestPyPI rehearsal** job. Its summary records
   the source, version, immutable artifact ID and checksum-manifest digest. The production job
   waits at the `pypi` environment. TestPyPI files, logs and artifacts are public.

3. Download that run's `release-distributions` artifact into a new review directory. For example:

   ```bash
   gh run download RUN_ID --repo eberkut/ithrl \
     --name release-distributions --dir /absolute/new/release-review
   ```

   Match `SHA256SUMS` to the digest in the run summary, then run `sha256sum --check SHA256SUMS`
   from the review directory. Inspect the release notes and confirm TestPyPI serves the same
   distribution hashes. Complete a clean TestPyPI installation/example rehearsal before approval;
   resolve dependencies only from the normal PyPI index, without mixing indexes.

4. After the rehearsal passes and tag creation is approved, create and verify the signed tag at
   the frozen source commit, then push only that tag through the permitted tag-rules path:

   ```bash
   git tag -s vX.Y.Z FULL_APPROVED_COMMIT_SHA -m 'Release vX.Y.Z'
   git verify-tag vX.Y.Z
   git push origin refs/tags/vX.Y.Z
   ```

5. Review and approve the `pypi` deployment on the run's GitHub page. The job verifies the existing
   annotated tag targets the frozen source, rechecks the files, and uploads to PyPI. The final job
   rechecks the tag/files and creates the GitHub Release with those distributions, notes and
   checksums. Signature verification belongs to the preceding maintainer tag check; the workflow
   checks the tag object and target commit.

6. Verify the published versions, hashes, attestations and installed example. A successful upload
   alone does not complete release acceptance.

Complete review within the 30-day artifact retention and GitHub workflow lifetime, including
approval waits. Start one release at a time: a new queued run may replace an older pending run,
though the active run is preserved. Do not rerun the workflow to promote a completed rehearsal or
cancel during upload.

After failure or partial publication, inspect the index and release before recovery. Preserve
the original files and hashes; uploading identical missing files requires explicit approval.
Never overwrite a published version with rebuilt files or suppress conflicts with `skip-existing`.
