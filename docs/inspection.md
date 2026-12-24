---
description: Inspect repeated operations around compaction, captured tool output and retained context without sending model requests.
---

# Inspect saved evidence

Choose what you want to check. These commands run offline and leave the source unchanged.
They need no harness, credentials or original workspace. Start with metadata. Only use
`--show-text` in a private terminal, since captured text can include code and credentials.

| Question | Required input |
| --- | --- |
| [Which operations did the agent repeat after compaction?](#inspect-recorded-compaction) | A saved Codex or Copilot session |
| [Which paragraphs can I remove?](#inspect-editable-paragraphs) | An extracted case |
| [Which tool output can I select for comparison?](#inspect-tool-output) | An extracted case |
| [What survived a reduction, and which removals did ithrl try?](#inspect-retained-context) | An extracted case and its saved reduction result |

To read an experimental outcome, see [Results and privacy](results.md).

## Inspect recorded compaction

`inspect reacquire` compares recorded operations and captured results around compaction in one saved
Codex or Copilot JSONL file. You need no extracted case or completed decision. The
[worked investigation](research/passive-compaction-investigation.md) describes qualified profiles
and ordinary examples.

Replace `SESSION` with the path to the saved session. List its recognized successful compactions:

```bash
ithrl inspect reacquire SESSION --format json
```

Choose one boundary from the report. Replace `BOUNDARY_ID` with its ID to compare the
operations on either side:

```bash
ithrl inspect reacquire SESSION --boundary BOUNDARY_ID --format json
```

### Read the comparison

The report compares intervals immediately before and after compaction. A call and its completion
must share an interval; failed or unresolved compactions limit those intervals. Copied history
is not new execution. Failed, incomplete, straddling or explicitly truncated captures cannot support
positive comparisons. Codex exec headers supply missing exit status: nonzero exits fail and
unrecognized headers remain unresolved.

The first eligible post-compaction occurrence of an exact recorded operation is paired with its
nearest eligible predecessor. Later occurrences are counted without asserting equal results.
Without an exact predecessor, an equal capture in the same native field can identify a *different*
recorded operation; the difference stays explicit.

Equality uses the exact captured values: Copilot `content` and `detailedContent` are compared
separately; Codex preserves native call kind, namespace and argument strings. Matching does not
strip whitespace, timestamps or transport metadata.

| Report evidence | What it establishes |
| --- | --- |
| `exact-recorded-operation` | Recorded tool identity, arguments and captured workspace identity match. Underlying resource identity remains unproven. |
| `different-recorded-operation` | A captured field matches under different recorded operations. |
| `equal` / `different` | Complete, nonempty captured fields compare exactly within the stated scope. |
| `unavailable` | The field is missing, empty or explicitly incomplete; no positive result comparison is supported. |
| `resource_state = "unknown"` | No historical resource snapshot was read or inferred. |

Source SHA-256, record digests and one-based lines locate evidence. Boundary IDs include line and
record digest; reuse them only with unchanged sources. Generic Codex code/shell operations stay
unclassified: identical commands do not establish a file read. Copilot accepts missing turn IDs
when unique request/start/completion identities suffice, but rejects contradictions. Experimental
extraction keeps stricter turn validation.

### Limits and private detail

Default output excludes paths, tool names, arguments and captured text. To include bounded private
detail, add `--show-text --max-text-bytes 4096`. The total escaped display allowance cannot exceed
65,536 bytes; truncation is explicit.

`--max-groups` defaults to 100, up to 1,000 boundaries or matching groups. Coverage counts omitted
boundaries/matches, ineligible or out-of-interval operations and unknown records in the bounded
snapshot. Input limits are 64 MiB, 8 MiB per record, 250,000 records and 1,000,000 JSON items;
exceeding any limit refuses the source instead of partially scanning it.

Reported sizes measure the canonical UTF-8 JSON used for digests. They do not measure native text
length or token usage. A complete capture may still contain only part of the underlying resource.
The report cannot establish savings, avoidable work or whether compaction caused the repetition.
It does not reconstruct the session, normalize values, infer approximate matches or compare
across resumes, forks, handoffs or harnesses.

## Inspect editable paragraphs

Replace `CASE` with the [extracted case directory](native-runs.md#select-a-saved-decision).
List the paragraph boundaries in earlier user messages without displaying their text:

```bash
ithrl inspect sections CASE --format json
```

Each eligible field lists section IDs in source order. Use them to
[configure paragraph removal](reduction.md#optional-section-removal-settings) or
[select a specific edit for comparison](selections.md#select-records-and-text).
An eligible paragraph can still affect the answer. Only an experiment tests that effect.

## Inspect tool output

Replace `CASE` with the [extracted case directory](native-runs.md#select-a-saved-decision).
List tool output fields and their identifiers without displaying the captured text:

```bash
ithrl inspect tool CASE --format json
```

Codex fields are paired `function_call_output` or `custom_tool_call_output` records: either a
string `payload.output`, or each `text` string in an output array containing only `input_text`
blocks. Copilot fields are string `data.result.content` values in prior `tool.execution_complete`
events. Copilot `detailedContent`, structured values and mixed Codex output arrays are excluded.

Each field reports its source-bound identity, source node, native field path, original-text digest,
codepoint count and UTF-8 byte size. The selected decision's input remains fixed.

| Report field | Interpretation |
| --- | --- |
| `fields` | Eligible prior tool output text fields within the 1 MiB policy. |
| `unavailable_fields` | Fields exceeding that policy. |
| `metadata_limit` | Maximum combined listing size: 4,096 entries. |
| `omitted_field_count` | Additional entries omitted from the listing; omission does not imply ineligibility. |

To inspect one field privately, replace `FIELD_ID` with a reported identity:

```bash
ithrl inspect tool CASE --field FIELD_ID --show-text --max-text-bytes 4096
```

Display is escaped and bounded in UTF-8 bytes. `text_truncated` reports incomplete display;
displayed escape characters are not source offsets. Supplying `--start START --end END` creates a
source-bound deletion descriptor; with `--show-text`, the displayed field is the retained text after
that deletion. Follow the [tool output selection procedure](selections.md#select-tool-output-text)
to locate ranges in the original Unicode string and configure a supported comparison. Listing a
field does not tell you whether it reached a model or affected the response.

## Inspect retained context

Replace `CASE` with the original case directory and `RESULT` with the result directory
printed by `ithrl shrink`. Choose human-readable output or JSON:

```bash
ithrl inspect retained CASE --result RESULT
ithrl inspect retained CASE --result RESULT --format json
```

Both deterministic and sampled reductions can be inspected without the live run directory
or observation database.

### Interpret retained units and trials

The report lists units, editability, dependencies and removal trials. Each trial identifies the
requested and effective removals, candidate, outcome and search parent: the context from which the
removal was proposed. The search parent can change; sampled trials always use the full immutable
original as their statistical baseline.

| Evidence | Interpretation |
| --- | --- |
| Protected or frozen unit | The edit graph prevents its removal; this is a structural constraint. |
| Final-parent single-removal trial | Evidence about that complete removal from the final context, under the recorded procedure. |
| Joint or historical trial | An outcome for several removals or an earlier context; it cannot explain each retained item individually. |
| Invalid, incomplete, ineligible or untested work | No supported behavioral conclusion for that removal. |

Eligible retained prior-user fields include `text_section_fields`:

- `available-untested`: a source-bound paragraph catalog describes possible edits, without recorded
  section-removal trials.
- `exploratory-tested` or `selected`: fine trials were recorded, or that field's edit was selected.
- `unavailable`: no partial catalog is supplied. `section-policy-limit` means the field exceeds the
  paragraph policy; `inspection-section-limit` means it exceeds the report's metadata allowance.

See the [section contract](architecture.md#source-bound-text-sections) for boundaries and limits.
Section-aware results record fine trials and selected section IDs. Whole-record outcomes and fine
screens do not establish the necessity of individual paragraphs. Fresh confirmation applies only
to the selected candidate against the full original.

Deterministic reports include `failed_candidate_observation_count` for recorded candidate-run
failures. The checkpoint lacks their removal-set details, so failures cannot be attributed to
individual units or treated as behavioral losses. This count is unavailable for sampled results.

In a sampled search, a rejected candidate may still preserve the behavior. Only fresh confirmation
can establish preservation for the selected candidate. Read
[search coverage and confirmation](results.md#sampled-results) separately. Target type, confirmation
counts, margin and interval appear when saved; missing fields are `null` in JSON and unavailable in
human output.

### Interpret plan and policy evidence

Saved results bind the following plan metadata to `execution_plan_digest`.
`plan_metadata_scope = "immutable-original"` identifies the original plan; candidate-arm plans
can differ. Sampled snapshots retain this metadata without the full private execution plan.

| Field | Interpretation |
| --- | --- |
| `execution_plan_digest` | Identity committing to the full private plan and its disclosed metadata. |
| `capture_type` | Evidence classification used by the plan. |
| `candidate_materialization` | How the runner constructs a candidate. |
| `reconstruction_method` | The capability profile's reconstruction method. |
| `safety_policy_digest` | Identity of the declared safety policy, including its private provider destination. |
| `declared_policy` | Provider-transport permission, forbidden tool network access, denied action execution and unchanged-source/workspace declarations. Private provider destinations are excluded. |
| `resource_limits` | Per-attempt limits bound by the plan. |

Plan metadata describes declarations. Recorded attempt evidence has a separate coverage report,
`recorded_policy_evidence`:

| Field | Interpretation |
| --- | --- |
| `observations_with_digest` / `observations_without_digest` | Embedded observations with or without an `effective_policy_digest`. |
| `referenced_observations_unavailable` | Referenced observations whose attempt evidence is absent from the snapshot. |
| `effective_policy_digests` | Up to 16 sorted, unique recorded digests across both arms. |
| `omitted_digest_count` | Additional unique digests omitted from that list. |

Sampled coarse, fine, active-block and confirmation observations supply embedded evidence.
Calibration and deterministic snapshots retain observation references instead; inspection does not
retrieve them from the external store.

A digest identifies recorded attempt evidence without revealing policy content. Live validation
requires each completed attempt's digest to match its own plan's safety policy; a mismatch is a
safety error and may remain in failed attempt evidence. Offline inspection validates saved
identities, without independently verifying enforcement or reproducing historical execution.

Loading a saved sampled result requires its identity-bound execution metadata. Incompatible
snapshots are refused; missing metadata is not reconstructed from current settings. See the
[format policy](architecture.md#developer-map) before regenerating incompatible artifacts.

Byte counts have two scopes:

- Context counts measure canonical UTF-8 JSON. `canonical_json_scope` identifies original source
  records before section edits; those counts do not subtract text removals.
- `original_utf8_bytes` and section `utf8_bytes` measure original text. `start` and `end` are
  half-open Unicode code-point offsets.

To estimate costs, use [recorded token counts](costs.md#price-recorded-observations). Byte counts
alone cannot establish savings.

### Display private content

Keep text-enabled output private. To display retained content, set a total byte allowance
or replace `NODE_ID` with a retained unit ID from the metadata report:

```bash
ithrl inspect retained CASE --result RESULT --show-text --max-text-bytes 4096
ithrl inspect retained CASE --result RESULT --show-text --text-node NODE_ID
```

The report displays serialized request values or native source records.
For a section-edited node, only the selected field's exact retained text appears; `text_scope` and
`text_content_index` identify that scope. Other blocks are omitted. Markup and terminal controls
are escaped; the total allowance applies after escaping, cannot exceed 65,536 bytes and reports
truncation explicitly.

Use `--text-node` with a retained unit ID to spend the allowance only on that unit. Metadata and
trial evidence for all units remain in the report. Default output contains metadata only.
