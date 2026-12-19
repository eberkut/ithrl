# Agent skill

The `ithrl` skill guides an agent through session inspection, experiments and result interpretation
using the public guides and CLI. The agent invoking it need not be Codex or Copilot.

Give the agent the debugging question and any known saved session, case or result path. It starts
with metadata, selects the relevant decision and chooses inspection or a controlled intervention.
For an experiment it checks that the target measures the question, freezes the context change and
statistical settings, and shows the provider, protection policy and complete budget. Its conclusion
states what the evidence establishes, the costs and limits, and the next supported action.

If the CLI is absent, follow the
[installation instructions](https://github.com/eberkut/ithrl/blob/main/README.md#install) first.
Choose one of the routes below for the skill; neither installer installs or upgrades the ithrl CLI.

## From a Python project environment

Use [Library Skills](https://library-skills.io/use/) when ithrl is installed in the current
project's Python environment. Run from the project root. Discovery uses the project environment,
even though `uvx` runs Library Skills itself in isolation:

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

The default destination is the project's `.agents/skills/ithrl`. This route has no user-wide
installation option. Library Skills does not automatically discover an isolated `uv tool`
environment; use the repository route for that installation.

## From the repository

Use [Vercel Skills](https://github.com/vercel-labs/skills) with Node.js 22.20 or later. Replace
`REF` with the tag matching the installed release, or the full source commit for a build from
unreleased source. A development build's version label may still name an older release.
List the available skill before installation:

```bash
npx skills add eberkut/ithrl@REF --list
npx skills add eberkut/ithrl@REF --skill ithrl --copy
```

Select the agent destinations in the installer. Project scope is the default; add `--global` for
user scope. Review the destination before installing: Vercel can replace an existing same-name
skill directory. A pinned tag or commit selects skill content; it does not verify CLI compatibility.

## Verify and update

Both examples copy the same skill and its references. Ask the agent to investigate a specific
decision in a saved session, inspect an existing result or prepare a controlled context
intervention. Installing or activating it grants no provider-call approval. Native execution still
requires review of the provider, safety policy and call/time limits described in
[native runs](native-runs.md).

Use one installer per destination. Run `uvx library-skills list --all --json` to check
installation status for the Python project route.

Before an update, identify the existing copy and preserve any local changes.
Library Skills refuses to replace a real directory; remove only a known,
replaceable installed copy before running it again. Vercel can replace that directory during
installation.

Update ithrl and its skill together. Check `ithrl --version`, known source revision and command
help; the documentation site follows `main`, while the skill explains how to find guides at the
matching release tag. An unavailable command is a version mismatch to resolve before following that
workflow.

## Maintained source

[`skills/ithrl`](https://github.com/eberkut/ithrl/tree/main/skills/ithrl) is the single editable
source. Python wheels include it at `ithrl/.agents/skills/ithrl`; source distributions retain
`skills/ithrl` so rebuilt wheels carry the same files. Repository installers read the canonical
directory directly. Contributor guidance remains in `CONTRIBUTING.md` and `AGENTS.md`.
