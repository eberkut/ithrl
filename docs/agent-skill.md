---
description: Install the ithrl agent skill from a Python environment or a repository revision and match it to your CLI.
---

# Agent skill

Use the `ithrl` skill to ask a coding agent to inspect a session, prepare an experiment or
interpret a result. The agent can work with a session recorded by a different harness.

[Install the CLI](getting-started.md#1-install-the-cli) first.
The skill installers leave the CLI unchanged.

- In a **Python project environment**, [Library Skills](#from-a-python-project-environment)
  reads the skill bundled with the installed package.
- For an **isolated tool installation** such as `uv tool install`, use
  [Vercel Skills](#from-the-repository) with the matching repository tag or commit.
  This route also supports user-wide installation.

## From a Python project environment

From the project root, scan the Python environment with
[Library Skills](https://library-skills.io/use/). Discovery uses the project environment even
though `uvx` runs Library Skills itself in isolation.

```bash
uvx library-skills scan --all --json
```

The scan includes transitive dependencies. Check that the skill named `ithrl` comes from
package `ithrl` and verify the CLI version with `uv run ithrl --version`.

The following command creates a standalone copy. Omit `--copy` to use the default symlink,
which tracks the installed package. For Claude Code, add `--claude` to also create
`.claude/skills/ithrl`.

```bash
uvx library-skills install --skill ithrl --copy
```

Library Skills installs into `.agents/skills/ithrl` in the project by default. It cannot install
a skill for all projects or discover an isolated `uv tool` installation automatically.

## From the repository

Use [Vercel Skills](https://github.com/vercel-labs/skills) with Node.js 22.20 or later. Replace
`REF` with the tag matching the installed release, or the full source commit for a build from
unreleased source. A development build's version label may still name an older release.
Check the destination before installation. Vercel can replace an existing skill of the same
name. List the available skills first.

```bash
npx skills add eberkut/ithrl@REF --list
```

If the list includes `ithrl`, install it. Project scope is the default. Add `--global` for user
scope. Select the agent destinations in the installer.

```bash
npx skills add eberkut/ithrl@REF --skill ithrl --copy
```

Pinning the skill version does not verify CLI compatibility.

## Verify and update

Use one installer per destination. For a Python project, check installation status with
`uvx library-skills list --all --json`.

Give the agent a private path to a session, case or result and the question you want to answer.
For example, try this with a saved session that contains a compaction.

> Use the ithrl skill to check which tool calls the agent repeated after compaction.
> Show the counts and any gaps in the evidence. Keep tool arguments and output private.

The agent starts with metadata. For an experiment, review the behavior to track, the proposed
context change, sample counts and resource limits before execution. Installing the skill grants
no permission to send context to a provider. Check the provider and safety policy in the
[native run plan](native-runs.md) before authorizing any model requests.

Before an update, identify the existing copy and preserve any local changes.
Library Skills refuses to replace a real directory; remove only a known,
replaceable installed copy before running it again. Vercel can replace that directory during
installation.

Update ithrl and its skill together. If a command is missing, compare `ithrl --version` and
the command's `--help` with the guides at the matching release tag or source commit. This
site follows `main`.

<!-- rumdl-disable MD033 -->
<span id="maintained-source"></span>
<!-- rumdl-enable MD033 -->

For the editable source and packaging checks, see
[Maintaining the agent skill](https://github.com/eberkut/ithrl/blob/main/CONTRIBUTING.md#maintaining-the-agent-skill).
