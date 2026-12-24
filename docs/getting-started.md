---
description: Reduce a synthetic coding-agent request and inspect which messages remain, without a model account or agent installation.
---

# Install ithrl and reduce a request

Which messages can you remove while the runner still requests `exec_command`?
The example contains seven messages labeled `A` through `G`. The local runner requests the tool
only when it sees both `A` and `C`. The test checks the tool name, regardless of its arguments.

The example needs no saved session, agent installation or model account. After installation,
the experiment runs offline and executes no returned commands.

## 1. Install the CLI

Use Python 3.12 or later and [uv](https://docs.astral.sh/uv/). The commands below use a POSIX
shell. The `all` extra includes the statistical dependencies for the other guides.

```bash
uv tool install 'ithrl[all]'
ithrl --version
```

You can also use `pipx install 'ithrl[all]'` or run `python -m pip install 'ithrl[all]'` in a
virtual environment. The site follows `main`. If an option is missing, check the installed
command's `--help` and the guides under `docs/` at the
[matching release tag](https://github.com/eberkut/ithrl/tags).

## 2. Create a case

Start in a directory where you can create a new `ithrl-demo` directory. If you have already
run the README example, [inspect its result](#4-inspect-the-retained-context) or start in a
different directory. Extraction refuses to overwrite a case.

```bash
mkdir -m 700 ithrl-demo
ithrl extract --example --output ithrl-demo/case
```

A **case** records the source evidence, the selected decision and the behavior to check.
Here the decision is a tool request. The case contains ten context items. Seven are messages,
and the other three describe the model, available tools and storage setting.

## 3. Find a smaller context

```bash
ithrl shrink ithrl-demo/case --observation-store ithrl-demo/observations.sqlite
```

The runner first checks that the original request produces the expected behavior. The search
then tries removing groups of items. Each attempt produces an observation in the SQLite store.
Finally, ithrl checks the selected request again.

Look for these lines in the report:

```text
Reduced and confirmed
  context items   10 -> 5
  original test   target observed
  search          1-minimal; all valid single removals tested
  confirmation    target preserved
  observations    15
```

The search removed five items. The last line counts observations, including the original test
and confirmation. In this example none required a provider request.

## 4. Inspect the retained context

Replace `RESULT` with the directory printed on the `result` line of the report. Use the full
path ending in `result-…`, distinct from the `run state` directory. Here `--show-text` displays
the synthetic messages. Omit it when inspecting private evidence unless you need the contents.

```bash
ithrl inspect retained ithrl-demo/case --result RESULT --show-text
```

Under **Retained units**, find the two entries with `kind: message`. Their contents are `A`
and `C`. The three request fields account for the rest of the five retained items. The original
case still contains all seven messages.

The search tested every eligible single removal from the final context. None preserved the
tool request. This is what **1-minimal** means. In a different experiment, removing several
items together could still work.

## From the example to a saved session

A model can give different answers to the same input. For a native reduction, choose a
**predicate**, a rule for deciding whether each response matches. For example, a test for
the word `Databricks` counts both “Use Databricks” and “Avoid Databricks”. It measures a topic
mention. To test a recommendation, you need a rule that distinguishes those answers.

A sampled reduction compares the match rate on the smaller context with the rate on the
original. It uses fresh observations for confirmation so the evidence that led to the choice
of context does not also decide whether it passes.

- [Read a paragraph-removal investigation](research/ordinary-session-investigation.md) to see
  how a topic predicate works on a saved session.
- [Inspect a saved session offline](inspection.md#inspect-recorded-compaction) to see whether
  an agent repeated a lookup after compaction.
- [Preview a comparison](comparison.md#use-a-saved-session) to see how to test the effect of
  removing one message from a saved session without making model requests.
- [Select a decision and check prerequisites](native-runs.md) before planning a native experiment.
  Native execution sends reconstructed context to a provider and consumes quota.
- [Compare two contexts locally](comparison.md#try-without-a-provider) to test what happens
  when you restore both letters to a request that lacks them.
