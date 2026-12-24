---
description: Specify a comparison predicate, select records, edit an earlier message or remove a text span from a captured tool result.
---

# Select records and edit text for comparison

Use this guide to specify the exact change between two contexts from one case. If the change is a
removal from the original or a saved reduction,
[prepare the removal](comparison.md#prepare-a-declared-removal) to let ithrl compute dependencies
and preserve existing edits.

For a custom pair, start with a private copy of the
[comparison configuration](comparison.md#try-without-a-provider). Replace the example's
`[reference]` and `[candidate]` tables with your own selections. Both use the same target.
You can [choose a different predicate](#use-a-different-predicate) for the comparison,
[remove records, edit paragraphs or append text](#select-records-and-text), or
[delete a span of tool output](#select-tool-output-text).

Replace `CASE` with the case directory. Keep source files unchanged. Save
configuration files with mode `0600` in a private directory outside the case and original
workspace. These inspection commands make no model requests.

## Use a different predicate

Use the case default if the original predicate still measures the behavior you want.
For example, to test whether a proposed repair introduces a missing recommendation, you can
instead check for a phrase that was absent from the saved response. The predicate must stay
in the original target category. Check that the phrase distinguishes the responses you
care about [before collecting samples](native-runs.md#choose-a-behavior).

Copy the case's default experiment, replacing `PRIVATE` with your private directory (mode
`0700`):

```bash
install -m 600 CASE/experiments/default.toml PRIVATE/experiment.toml
```

For a literal final-response check without task grading, replace the copy's entire `[target]`
table with:

```toml
[target]
type = "final-response"
text_contains = "EXPECTED_PHRASE"
```

Replace `EXPECTED_PHRASE` with the nonempty, case-sensitive text that defines the behavior you want
to measure. Use only one of `text_equals`, `text_contains` or `text_contains_any`; the last accepts
an array of literal alternatives. For shell targets, keep the copied tool identity and action count
and use either `command_equals` or `command_contains`. Keep the target category and all other
tables unchanged, including oracle protections, runner settings and any sampling or grading
configuration. A task grader requires its unconstrained final-response target.

Pass the copy with `--experiment PRIVATE/experiment.toml` during
[capability detection](comparison.md#detect-inspect-and-execute). Once the profile is saved, omit
`--experiment`: the profile contains the frozen experiment. Keep the source case unchanged; a
different predicate requires a new profile and run.

## Select records and text

For whole-record removals, use the `id` values in the case's private `context.jsonl`, which
records dependencies and protected units. A session ID cannot identify a context item.
Removing a record also removes records that depend on it. For example, to compare the
original with a context missing one record, replace `CONTEXT_ID` with its ID:

```toml
[reference]
removed_context_ids = []

[candidate]
removed_context_ids = ["CONTEXT_ID"]
```

For a previous reduction, `retained-context.jsonl` identifies its surviving units, and
`ithrl inspect retained CASE --result RESULT --format json` relates the retained partition to the
original graph. For a further removal, prefer
[preparation](comparison.md#prepare-a-declared-removal) to preserve the complete saved selection.
When manually authoring a pair, copy the chosen removals and any existing mutation into
`[reference]` and `[candidate]`; restoring a record means omitting its ID from that selection's
removals. Keep the source case unchanged.

List eligible text fields and their source-bound selectors without a model call:

```bash
ithrl inspect sections CASE --format json
```

For paragraph removal, copy `context_id`, `content_index`, `original_text_digest` and
`policy_digest` from one `fields` entry, then choose its `sections[].id` values in source order.
Replace the uppercase placeholders and the sample `content_index` with the reported values:

```toml
[[candidate.mutation.edits]]
operation = "remove-text-sections"
context_id = "CONTEXT_ID"
content_index = 0
original_text_digest = "ORIGINAL_TEXT_DIGEST"
policy_digest = "POLICY_DIGEST"
section_ids = ["SECTION_ID"]
```

To append literal text instead, use this edit shape with an eligible prior-user field's selectors:

```toml
[[candidate.mutation.edits]]
operation = "append-text"
context_id = "CONTEXT_ID"
content_index = 0
original_text_digest = "ORIGINAL_TEXT_DIGEST"
text = "Additional context."
```

Use the field's reported `content_index`, which need not be zero. Each context permits at most one
text-field edit. Appends require an otherwise unchanged context; section removals may accompany
record removals when the edited field survives. Native admission checks support for the selected
target and edit before sampling.

## Select tool output text

Tool output text discovery and edit authoring are provider-free. Check
[supported inputs](https://github.com/eberkut/ithrl#supported-inputs) and the
[tool output investigations](research/tool-output-interventions.md) for qualified final-response
profiles.

List eligible prior tool output fields:

```bash
ithrl inspect tool CASE --format json
```

Select a reported `field_id`. Use the bounded
[tool output text display](inspection.md#inspect-tool-output) to examine it privately.

Ranges are nonempty and half-open, in original Unicode codepoints. For example, a string containing
`é`, one LF and `X` has three codepoints and four UTF-8 bytes. The range `[0, 1)` removes `é`;
`[1, 2)` removes the LF. An escaped display such as `é\nX` has different positions from the source.
Select text from the original field, not its escaped display or UTF-8 byte positions.

Save the exact substring in a private UTF-8 file without changing escapes, line endings or trailing
characters. The Python helper locates a unique occurrence and reports original codepoint offsets.
Replace `CASE`, `FIELD_ID` and `SNIPPET` with the case path, field ID and snippet file.

The command uses the interpreter from
[uv's tool directory](https://docs.astral.sh/uv/reference/storage/#tools). If you installed ithrl
another way, replace `"$(uv tool dir)/ithrl/bin/python"` with the Python executable from the
environment that contains your CLI.

```bash
"$(uv tool dir)/ithrl/bin/python" -I - CASE FIELD_ID SNIPPET <<'PY'
import sys
from pathlib import Path

from ithrl.case import CaseWorkspace

evidence = CaseWorkspace.open(Path(sys.argv[1])).load()
_, site = evidence.tool_output_text_field(sys.argv[2])
snippet = Path(sys.argv[3]).read_bytes().decode("utf-8")
start = site.original_text.find(snippet)
if not snippet or start < 0 or site.original_text.find(snippet, start + 1) >= 0:
    raise SystemExit("The snippet must occur exactly once in the original field.")
print(f"START={start}\nEND={start + len(snippet)}")
PY
```

The helper prints only offsets. Reading bytes preserves line endings; an added newline or different
escaping will not match. For manual inspection, use `context_id` to find the node in
`context.jsonl`, then `source`, `selector.line` and `field_path` to locate its native snapshot,
JSONL line and JSON pointer.

Use the reported integer `START` and `END` values to generate the edit:

```bash
ithrl inspect tool CASE --field FIELD_ID --start START --end END --format json
```

Copy `mutation.edits[0]` from the report into `[[candidate.mutation.edits]]`. Replace every
uppercase placeholder and both offsets with the reported values, including the full field ID and
digests. The example offsets delete the field's first codepoint:

```toml
[reference]
removed_context_ids = []

[candidate]
removed_context_ids = []

[[candidate.mutation.edits]]
operation = "remove-tool-output-text-span"
context_id = "CONTEXT_ID"
field_id = "FIELD_ID"
original_text_digest = "ORIGINAL_TEXT_DIGEST"
start = 0
end = 1
removed_text_digest = "REMOVED_TEXT_DIGEST"
```

Only the candidate may contain a span deletion; keep the reference unmutated. Both contexts must
retain the same records after dependency closure, including the edited field and its dependencies.
The edit preserves the result envelope, triggering input and other fields. Removing the complete
field produces an empty string; native reconstruction may omit an empty content block. Common
record omissions condition the comparison on the retained context. Shrink and fuzz do not accept
this operation.

## Run the comparison

[Choose the direction and samples](comparison.md#choose-direction-and-samples), then
[prepare native execution](comparison.md#prepare-native-execution) with the edited
configuration. Replace the example's call budget and timeout before detection. Check that
the reconstructed contexts contain only the intended changes before allowing model requests.
