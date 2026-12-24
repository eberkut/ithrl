<!-- rumdl-disable MD033 -->
<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eberkut/ithrl/main/docs/branding/ithrl-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eberkut/ithrl/main/docs/branding/ithrl-logo-light.svg">
    <img src="https://raw.githubusercontent.com/eberkut/ithrl/main/docs/branding/ithrl-logo.png" alt="ithrl" width="320" height="158">
  </picture>
</h1>
<!-- rumdl-enable MD033 -->

[![PyPI](https://img.shields.io/pypi/v/ithrl.svg)](https://pypi.org/project/ithrl/)
[![CI](https://github.com/eberkut/ithrl/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eberkut/ithrl/actions/workflows/ci.yml)

`ithrl` tests how changing the context affects a response or tool request in a saved Codex
or GitHub Copilot session. For example, you can remove the first error from a CI log and
measure how often the agent still identifies the original failure.

You can also inspect a session offline to see what the agent looked up before and after compaction.
The bundled example runs locally. Native experiments send reconstructed context to a model provider
and can consume substantial quota.

[Documentation](https://eberkut.github.io/ithrl/) · [Try it](#try-it) ·
[Supported inputs](#supported-inputs)

## Install

Use Python 3.12 or later and [uv](https://docs.astral.sh/uv/):

```bash
uv tool install 'ithrl[all]'
```

The `all` extra installs the statistical dependencies for every workflow. You can also use
`pipx install 'ithrl[all]'` or, in an existing virtual environment,
`python -m pip install 'ithrl[all]'`. For a smaller installation, install `ithrl` alone or choose
the extra for your workflow: `fuzz`, `compare`, `alternatives`, `interaction` or `ablation`.

The test suite covers Python 3.12–3.14. Linux is required for native execution, publishing a
prepared comparison bundle and running the alternatives, interaction and ablation workflows.

The [documentation site](https://eberkut.github.io/ithrl/) follows `main`. Check
`ithrl --version` and `ithrl --help` for the installed release. Before 1.0, APIs and saved formats
can change. Keep the source session and the build that produced each case and result.

## Try it

The bundled example contains seven messages. A deterministic runner requests a tool only when
messages `A` and `C` are present. Run the search without an account, agent installation or
model access:

```bash
mkdir -m 700 ithrl-demo &&
  ithrl extract --example --output ithrl-demo/case &&
  ithrl shrink ithrl-demo/case --observation-store ithrl-demo/observations.sqlite
```

The search removes five messages while preserving the tool request. The report includes:

```text
Reduced and confirmed
  context items   10 -> 5
  original test   target observed
  search          1-minimal; all valid single removals tested
  confirmation    target preserved
  observations    15
  No network requests or provider calls. No actions executed.
```

The five remaining items are the two messages and three request fields. Follow the
[walkthrough](https://eberkut.github.io/ithrl/getting-started/#4-inspect-the-retained-context)
to inspect the result and interpret `1-minimal`. To repeat the example, use a new directory.
Extraction refuses to overwrite a case.

## Use with a coding agent

The `ithrl` agent skill guides your coding agent through inspecting saved sessions, preparing
experiments and interpreting results. You can use a different agent from the one that
recorded the session.

Install it through [Library Skills](https://library-skills.io/) when ithrl is installed in your
Python project environment, or through [Vercel Skills](https://github.com/vercel-labs/skills) from
the repository. The [installation guide](https://eberkut.github.io/ithrl/agent-skill/) explains
how to match the skill to your installed CLI.

Give the agent the debugging question and saved session path. For example:

> Use the ithrl skill to prepare a context-removal experiment for this session. Show me the
> experiment plan and provider-call budget before execution.

## Commands

Choose a workflow for your debugging question:

| Task | Command | Guide |
| --- | --- | --- |
| Create a case from a saved decision | `ithrl extract` | [Select a decision](https://eberkut.github.io/ithrl/native-runs/#select-a-saved-decision) |
| Find a smaller context that preserves the behavior | `ithrl shrink` with a plan from `ithrl prepare shrink` for native runs | [Context reduction](https://eberkut.github.io/ithrl/reduction/) |
| Find appended text that lowers the target's match rate | `ithrl fuzz` | [Context fuzzing](https://eberkut.github.io/ithrl/fuzzing/) |
| Test a declared removal from original or retained context | `ithrl prepare compare`, then `ithrl compare` | [Prepare a comparison](https://eberkut.github.io/ithrl/comparison/#prepare-a-declared-removal) |
| Test a selected context change | `ithrl compare` | [Context comparison](https://eberkut.github.io/ithrl/comparison/) |
| Look for up to two distinct contexts that preserve the target | `ithrl prepare alternatives`, then `ithrl alternatives` | [Alternative contexts](https://eberkut.github.io/ithrl/alternatives/) |
| Test an interaction between two declared context components | `ithrl prepare interaction`, then `ithrl interaction` | [Declared interactions](https://eberkut.github.io/ithrl/interactions/) |
| Test whether removing any one more group breaks preservation | `ithrl prepare ablate`, then `ithrl ablate` | [Single-removal ablation](https://eberkut.github.io/ithrl/ablation/) |
| Inspect saved context, compaction or results without model calls | `ithrl inspect` | [Inspect saved evidence](https://eberkut.github.io/ithrl/inspection/) |
| Estimate costs from recorded or hypothetical token usage | `ithrl cost` | [Token-cost estimates](https://eberkut.github.io/ithrl/costs/) |

Inspection covers retained context and removal trials (`inspect retained`), editable paragraph
boundaries (`inspect sections`), captured tool output (`inspect tool`) and recorded operations
across compaction (`inspect reacquire`). Default inspection output omits captured text but may
include local paths. Review output before sharing it.

To extract a case, replace `path/to/session.jsonl` with a saved session file. The case contains a
copy of the session, which can include credentials and source code. Choose a private directory
outside the original workspace and ithrl's data directory. Keep the printed case path for
subsequent commands.

```bash
case_dir=$(mktemp -d "$HOME/ithrl-XXXXXXXX") &&
  ithrl extract path/to/session.jsonl --output "$case_dir/case"
```

Extraction makes no provider calls. For a final response, the default test matches the full answer.
To test for a phrase, add `--target final-response --text-contains 'uv sync'` during extraction or
[change the predicate](https://eberkut.github.io/ithrl/selections/#use-a-different-predicate) for an
existing case. The
[comparison walkthrough](https://eberkut.github.io/ithrl/comparison/#use-a-saved-session) shows how
to preview the removal of an earlier instruction.

Native experiments require Linux, usable Bubblewrap, an installed harness and model access.
Review the provider, safety controls and request/time limits in
the [native-run guide](https://eberkut.github.io/ithrl/native-runs/) before execution.
The runner records returned tool requests and denies execution.

## Supported inputs

The bundled example uses a synthetic tool request and a deterministic local runner. It supports
reduction, fuzzing, comparison, alternatives, interactions and single-removal ablation without
a model account. Passive compaction inspection requires a saved session.

For saved sessions, extraction and passive inspection work offline. Native runners are
experimental. Support is limited to the tested profiles below.

| Workflow | Codex CLI rollouts | GitHub Copilot CLI session events |
| --- | --- | --- |
| Extract a decision | Final response | Final response or shell request |
| Inspect compaction | Compare recorded operations and results exactly | Compare recorded operations and results exactly |
| Reduce context | Final response, including paragraph removal | Final response, including paragraph removal, or denied `bash` request |
| Fuzz prior user text | Append text for a final-response target | Append text for a final-response target |
| Compare context bundles | Final response | Final response or denied `bash` request |
| Delete a tool output text span for comparison | Final response | Final response |
| Discover alternatives, test interactions or run single-removal ablation | Native use not validated | Native use not validated |

For **one declared removal**, use
[`ithrl prepare compare`](https://eberkut.github.io/ithrl/comparison/#prepare-a-declared-removal).
The comparison profile determines which native inputs you can use. Testing **every eligible
single removal** with `ithrl ablate` is a different experiment. The
[qualification study](https://eberkut.github.io/ithrl/research/explanation-qualification/)
explains why controlled runs did not establish ordinary native use for the three provider-free
workflows.

The [native fuzzing campaigns](https://eberkut.github.io/ithrl/measurements/#native-context-fuzzing)
used synthetic sessions with a deliberately large effect. The
[saved-session experiments](https://eberkut.github.io/ithrl/measurements/#saved-session-experiments)
show what reduction and comparison established on real workloads.

Check [compatibility](https://eberkut.github.io/ithrl/native-runs/#compatibility-and-measurements)
before collecting observations. [Measurements](https://eberkut.github.io/ithrl/measurements/)
records tested versions, costs and unsuccessful runs.

## Documentation

The [documentation site](https://eberkut.github.io/ithrl/) includes a
[comparison walkthrough](https://eberkut.github.io/ithrl/comparison/#use-a-saved-session),
[CLI reference](https://eberkut.github.io/ithrl/cli/) and
[troubleshooting](https://eberkut.github.io/ithrl/troubleshooting/).
For development, see [Contributing](https://github.com/eberkut/ithrl/blob/main/CONTRIBUTING.md) and
[architecture](https://eberkut.github.io/ithrl/architecture/).
See the [roadmap](https://github.com/eberkut/ithrl/blob/main/ROADMAP.md) for future direction.

For help, bugs or proposals, see [Support](https://github.com/eberkut/ithrl/blob/main/SUPPORT.md).
Report vulnerabilities through
[private reporting](https://github.com/eberkut/ithrl/security/advisories/new).

## Name

Pronounce `ithrl` as **Ithuriel**, the angel whose spear reveals Satan in disguise in Milton's
[*Paradise Lost*](https://rpo.library.utoronto.ca/content/paradise-lost-book-iv-1674).

## License

Licensed under the [Apache License 2.0](https://github.com/eberkut/ithrl/blob/main/LICENSE).
