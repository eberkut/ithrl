# Compare two contexts

Use `ithrl compare` when you already know which two contexts to test. Choose a behavior and
measure whether the change improves or degrades it. Install `ithrl[compare]` or `ithrl[all]`.

| What do you want to test? | Start here |
| --- | --- |
| A removal from the original or a smaller context | [Prepare a declared removal](#prepare-a-declared-removal) |
| Two specific selections, a paragraph edit or appended text | [Specify the investigation](#specify-the-investigation) |
| Part of a tool result | [Select tool output text](#select-tool-output-text) |
| A comparison you already configured | [Run a native comparison](#prepare-native-execution) or [inspect a saved result](#results-and-resume) |

If you still need to find a smaller context, use [reduction](reduction.md). To look for up to two
structurally distinct contexts, try [alternative discovery](alternatives.md) without a provider.

Both contexts keep the same triggering input, target, grader, model, reconstruction, policy and
attempt limits. A second historical capture can suggest an intervention, but both arms execute from
the selected case. See [bundle comparisons](research/comparative-debugging.md) and
[tool output investigations](research/tool-output-interventions.md) for qualified profiles and
costs.

## Try without a provider

Create the bundled deterministic case:

```bash
mkdir -m 700 ithrl-compare-demo
ithrl extract --example --output ithrl-compare-demo/case
```

The fake runner matches only when both earlier user inputs `A` and `C` remain. Restoring either
alone leaves the target unmatched. Their source-bound IDs are `ctx-4c4e9663bfd5daae` and
`ctx-8a6964db1606f4e7`.
Save this configuration as `ithrl-compare-demo/comparison.toml` with mode `0600`:

```toml
schema_version = 1
kind = "comparison"
objective = "repair"
minimum_effect = 0.1
seed = 1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400

[reference]
removed_context_ids = ["ctx-4c4e9663bfd5daae", "ctx-8a6964db1606f4e7"]

[candidate]
removed_context_ids = []

[calibration]
positive_minimum_matches = 2
negative_maximum_matches = 0

[calibration.reference]
required_valid = 2
max_attempts = 2

[calibration.candidate]
required_valid = 2
max_attempts = 2

[confirmation]
alpha = 0.05

[confirmation.reference]
required_valid = 20
max_attempts = 20

[confirmation.candidate]
required_valid = 20
max_attempts = 20

[limits]
max_provider_calls = 0
max_wall_time_seconds = 10000
attempt_timeout_seconds = 1
```

### Run the example comparison

If you only need a profile for another workflow, skip to
[Export the example profile](#export-the-example-profile).

Inspect the pair and resource limits:

```bash
ithrl compare ithrl-compare-demo/case --config ithrl-compare-demo/comparison.toml \
  --observation-store ithrl-compare-demo/observations.sqlite --dry-run
```

The report describes both contexts and the complete calibration and confirmation budget without
collecting observations. Then run with the same configuration and store:

```bash
ithrl compare ithrl-compare-demo/case --config ithrl-compare-demo/comparison.toml \
  --observation-store ithrl-compare-demo/observations.sqlite
```

Expect `confirmed-improvement`: restoring `A` and `C` raises the match rate from
zero to one, with a directional lower bound greater than `0.1`. It collects four calibration and
40 fresh confirmation observations, makes zero provider requests and executes no returned action.
These sample counts demonstrate a large deterministic effect; they are not a general sample-size
recommendation.

Both contexts may be reduced. To try this, remove the irrelevant `B` input
(`ctx-c30510481bc8c960`) from both selections and start a new run. For your own investigation, use
IDs from its case.

### Export the example profile

Alternatives, interaction and ablation use the same example profile. If you already exported
it, reuse the case, empty workspace and `source-profile.json` in `ithrl-compare-demo/`.

Otherwise, [create the case and save the configuration](#try-without-a-provider). Skip the
comparison run. Create an empty protected workspace and export the fake runner profile.

```bash
mkdir -m 700 ithrl-compare-demo/original
ithrl compare ithrl-compare-demo/case --config ithrl-compare-demo/comparison.toml \
  --original-workspace ithrl-compare-demo/original --detect-capabilities \
  --profile ithrl-compare-demo/source-profile.json
```

Keep the case, workspace and private `source-profile.json` together. The profile supplies the
resolved experiment and execution plan. The following workflows each define their own contexts
and collect their own observations.

| To answer this question | Continue with |
| --- | --- |
| What changes if I remove a specific record? | [Prepare a declared removal](#prepare-a-declared-removal) |
| Which smaller contexts preserve the behavior? | [Discover alternatives](alternatives.md#prepare-a-local-plan) |
| Does the effect of one component depend on the other? | [Test an interaction](interactions.md#prepare-a-local-plan) |
| Does every eligible single removal break preservation? | [Test single-removal ablations](ablation.md#prepare-a-local-plan) |

## Prepare a declared removal

`ithrl prepare compare` creates a private plan for a removal you have already chosen. It leaves
earlier runs unchanged. Publishing the bundle requires Linux with
`renameat2(RENAME_NOREPLACE)` support in libc, the kernel and the destination filesystem.

Choose the [baseline](#choose-the-baseline-and-removal) that matches your question.

| Baseline | Question |
| --- | --- |
| Original | What changes if I remove this evidence and its dependents from the full context? |
| Retained | What changes if I make the same removal from a context that already has omissions or edits? |

By default, the comparison tests whether removal decreases the match probability. Set
`--objective repair` to test for an increase. An explicit objective overrides the settings file.

### Choose the execution input

Use a saved comparison profile when available. It contains the resolved experiment and execution
plan. Preparation imports no observations, starts no harness and checks no credentials. It rejects
grading before any runtime probe.

| Input | What to supply |
| --- | --- |
| Comparison profile | `--profile PROFILE` alone |
| Native preflight receipt | `--preflight RECEIPT --experiment EXPERIMENT` with the exact resolved experiment. Only `prepare compare` can omit the experiment file when the case default matches exactly. |

`shrink --dry-run --save-preflight` exports the receipt alone. Native resolution can fill in
runner fields such as the capability digest. If you lack an exact experiment match,
[detect a comparison profile](#1-detect-capabilities) in the intended environment. Detection can
inspect authentication and start bounded local harness probes without provider requests.

You can prepare a bundle elsewhere. Native detection must still reproduce the recorded
capabilities. If the environment has changed, see [native handoff](#verify-the-native-handoff).

### Prepare the example removal

For the bundled example, [export the fake profile](#export-the-example-profile) if you have
not already done so. Prepare removal of `A` from the full original:

```bash
ithrl prepare compare ithrl-compare-demo/case --baseline original \
  --profile ithrl-compare-demo/source-profile.json \
  --original-workspace ithrl-compare-demo/original --remove ctx-4c4e9663bfd5daae \
  --output ithrl-compare-demo/ablation --calibration-samples 2 \
  --positive-minimum-matches 2 --negative-maximum-matches 0 \
  --confirmation-samples 20 --alpha 0.05 --minimum-effect 0.1 \
  --seed 1 --freshness 86400 --max-provider-calls 0 --max-wall-time 10000
```

This creates a new mode-`0700` directory with mode-`0600` files:

- `comparison.toml`: the exact baseline, candidate and prospective comparison settings.
- `experiment.toml`: the recorded input experiment, with its target, oracle and runner choices.
- `ablation.json`: private provenance, requested and effective removals, historical status,
  identities, budgets and unresolved native-readiness gates.

### Check the prepared bundle

On success, the status is `structurally-prepared; native-admission-unchecked`. Check three things
before proceeding.

1. **Baseline.** The summary distinguishes the original context, recorded preservation and an
   unconfirmed proposal. Earlier observations supply no samples for the new comparison.
2. **Removal.** Compare the requested records with the additional records removed after
   dependency closure. Check common omissions and text edits separately. The private report
   contains the exact selections. The summary omits source text.
3. **Budget.** Check the planned attempts, provider calls and time against the recorded
   per-attempt limits. The JSON `budget` includes the confirmation reserve. Time includes pacing.
   Allow extra time for local overhead.

Preparation collects no observations, executes no actions and grants no execution approval. Review
the printed command (`next_command` with `--format json`). For the bundled example, it runs
`compare --dry-run`. For a native case, it starts
[capability detection](#verify-the-native-handoff). If a path contains terminal control characters,
decode the JSON string before using the command. Terminal-safe escapes are not literal path
characters.

In the local example, removing `A` prevents a match. Running the prepared comparison with the
fake runner can confirm degradation with zero provider calls. The two calibration and twenty
confirmation samples per arm illustrate this deterministic effect. Choose counts for your own
target and expected variability before collection.

If the final directory sync fails, `preparation-published-durability-unconfirmed` means the
complete bundle exists but might not survive a crash. Inspect it privately and preserve it.
Preparation refuses to overwrite an existing destination.

### Choose the baseline and removal

For your own case, replace the example selectors and limits. Independently verify the canonical
`--original-workspace` root and choose a new output directory outside it, the case and all
input paths. A recorded path alone cannot establish that separation. Preparation checks metadata
without reading workspace contents or opening an observation database. It rejects symlinks and
junctions in output ancestors.

Choose one set of baseline arguments.

| Baseline arguments | Meaning |
| --- | --- |
| `--baseline original` | Full original context. No retained result is needed. |
| `--baseline retained --result RESULT` | Validated published reduction with complete eligible recorded preservation and a compatible behavior profile. Incomplete search alone does not invalidate complete confirmation. |
| `--baseline retained --result RESULT --proposal` | Explicitly accept a reconstructable saved proposal while retaining its recorded loss, incomplete evidence or profile mismatch. |
| `--baseline retained --selection SELECTION` | Private `ContextSelection` JSON supplied directly; always a proposal, with no historical preservation claim or required paid reduction. |

`RESULT` must be a published reduction snapshot in the current format. The files must be complete
even if the experiment stopped early. A live `.runs` directory, raw retained JSONL, calibration-only
snapshot, fuzz or comparison result is not a saved reduction input. Malformed, foreign, unsafe or
source-inconsistent evidence is rejected in every mode. A deterministic fake-runner result cannot
establish native preservation. Historical observations provide no new calibration or confirmation
credit.

`SELECTION` contains `removed_context_ids` and, when present, its complete source-bound `mutation`.
For example, the synthetic demo's explicit baseline can omit only `B`:

```json
{"removed_context_ids": ["ctx-c30510481bc8c960"]}
```

Save it with mode `0600`, use a new output directory, and select `A` as the additional removal.
For a saved reduction, prefer `--result` so preparation validates the complete recorded selection,
including previous paragraph edits; copying retained IDs alone can silently restore removed text.

Repeat `--remove ID` for whole-record removals. Preparation expands atomic and dependency groups
and reports the complete effective change. A prior paragraph edit survives an additional record
removal only when its edited node remains retained. To remove paragraphs, use
`--section CONTEXT:INDEX:SECTION_ID`, with selectors from `ithrl inspect sections`; repeat within
the same original field. Further paragraph removal unions original section IDs, preserving the
old edit. To remove one tool output text span, use `--span FIELD_ID:START:END`, with the
[original codepoint positions](#select-tool-output-text). Both record partitions must stay identical
and the reference must have no mutation. Preparation refuses existing append/span baselines,
multiple edited fields, removal of an edited node, protected changes, absent units and no-ops.

Statistical settings may instead come from optional `--settings FILE`; explicit statistical options
override that file. The file must contain complete valid settings before overrides apply; options do
not fill missing TOML fields. It uses `kind = "comparison-preparation"`, the comparison's
statistical fields and `[limits]`, without `[reference]`, `[candidate]`, model, provider or
reasoning overrides. The attempt timeout must match the saved profile or receipt. Direct
sample-count options allocate no replacement slots. Choose all counts, gates, direction, error
allocation, effect threshold, eligibility, seed, freshness and budgets before collecting
observations. Shared preparation settings are independent of the source harness; native
qualification profiles do not supply defaults.

### Verify the native handoff

Run the detection command printed by preparation. It uses the generated configuration and
recorded per-attempt request cap. Keep `--preparation BUNDLE/ablation.json` during detection,
dry run and initial execution. Replace `BUNDLE` with the prepared directory.

`ithrl` checks the detected experiment, plan, selections, workspace, policy and limits against
the draft. Changed inputs require a new bundle. The CLI rejects a recorded input-token limit
because it cannot enforce that limit during comparison.

Proxy and certificate settings, native tools and Copilot SDK installation paths can change the
capability identity. If the environment changed, [detect a fresh profile](#1-detect-capabilities)
using the original unpinned experiment. Use the case default only if it preserves the intended
target, oracle and native choices. Prepare a new bundle from the fresh profile. Keep the old
files unchanged. Reusing the pinned experiment from the old bundle repeats the mismatch.

After detection, use the reported `next_command` to [review the plan](#2-review-the-plan).
The dry run prints the next command for initial execution. Both commands keep `--preparation`
and use the saved profile without `--experiment`. Check the
[supported inputs](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs)
and authorize the exact profile before execution. If readiness or reconstruction checks fail,
the behavior remains untested.

A confirmed degradation applies to the complete removal from the chosen baseline. It cannot
identify which individual record was necessary or establish a unique historical cause. Failed
calibration and inconclusive confirmation leave the effect unresolved. An effect confirmed only
against retained context does not establish that the full-original effect differs. See the
[ablation design](research/ablation-design.md) for the two baseline questions and their
interpretation.

## Specify the investigation

Choose the target and intervention before collecting observations. Use `--experiment FILE` to
supply the target, oracle and optional cooperative grader, or omit it to use the case default.
A saved profile contains the frozen experiment and cannot be combined with `--experiment`.
For a native case, the predicate must keep the captured target category (`final-response` or
`shell-action`), but need not match the historical response. It defines the prospective behavior
tested in both arms; the captured decision remains unchanged and supplies no sample credit.
The comparison configuration sets sample counts, direction, freshness and resource limits.

Each selection lists `removed_context_ids` and an optional source-bound `mutation`. Removing a
record also removes records that depend on it. An empty selection means the full original.
Prior-user edits use the same
[text contracts](architecture.md#source-bound-text-sections) as reduction and fuzzing; comparison
also implements the [tool output text span contract](architecture.md#source-bound-tool-output-text).
Unsupported edits and removal of the triggering input are refused before sampling.

### Use a different predicate

Copy the case's default experiment before changing the predicate. In the command below, `CASE` is
the extracted case and `PRIVATE` is an existing directory with mode `0700`, outside the case and
original workspace:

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
[capability detection](#detect-inspect-and-execute). Once the profile is saved, omit `--experiment`:
the profile contains the frozen experiment. Keep the source case unchanged; a different predicate
requires a new profile and run.

### Select records and text

Use the `id` values in the case's private `context.jsonl` edit graph for whole-record removals.
It records dependencies and protected units; native session IDs are not context selectors.
For a previous reduction, `retained-context.jsonl` identifies its surviving units, and
`ithrl inspect retained CASE --result RESULT --format json` relates the retained partition to the
original graph. For a further removal, prefer [preparation](#prepare-a-declared-removal) to preserve
the complete saved selection. When manually authoring a pair, copy the chosen removals and any
existing mutation into `[reference]` and `[candidate]`; restoring a record means omitting its ID
from that selection's removals. Keep the source case unchanged.

List eligible text fields and their source-bound selectors without a model call:

```bash
ithrl inspect sections CASE --format json
```

For paragraph removal, copy `context_id`, `content_index`, `original_text_digest` and
`policy_digest` from one `fields` entry, then choose its `sections[].id` values in source order.
Replace the uppercase placeholders below with those values:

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

### Select tool output text

Tool output text discovery and edit authoring are provider-free. Check
[supported inputs](https://github.com/eberkut/ithrl#supported-inputs) and the
[tool output investigations](research/tool-output-interventions.md) for qualified final-response
profiles.

List eligible prior tool output fields:

```bash
ithrl inspect tool CASE --format json
```

Select a reported `field_id`. Use the bounded
[tool output text display](results.md#inspect-tool-output) to examine it privately.

Ranges are nonempty and half-open, in original Unicode codepoints. For example, a string containing
`é`, one LF and `X` has three codepoints and four UTF-8 bytes. The range `[0, 1)` removes `é`;
`[1, 2)` removes the LF. An escaped display such as `é\nX` has different positions from the source.
Select text from the original field, not its escaped display or UTF-8 byte positions.

Save the exact substring in a private UTF-8 file without changing escapes, line endings or trailing
characters. The helper below locates a unique occurrence and reports original codepoint offsets.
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

Use the reported integer `START` and `END` values:

```bash
ithrl inspect tool CASE --field FIELD_ID --start START --end END --format json
```

Copy `mutation.edits[0]` from the report into the candidate configuration below. Replace every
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

### Choose direction and samples

Set `objective` according to the question:

| Objective | Positive calibration arm | Negative calibration arm | Directional effect |
| --- | --- | --- | --- |
| `repair` | Candidate | Reference | `p(candidate match) − p(reference match)` |
| `degradation` | Reference | Candidate | `p(reference match) − p(candidate match)` |

The positive arm must reach `positive_minimum_matches`; the negative arm must have no more than
`negative_maximum_matches`. `prepare compare` exposes those same gates as
`--positive-minimum-matches` and `--negative-maximum-matches`. For example,
`--objective repair --positive-minimum-matches 2 --negative-maximum-matches 0` requires at least two
candidate matches and no reference matches. Both arms require complete eligible calibration
samples. Failure ends the run with `calibration-failed`; successful calibration permits fresh
confirmation. Calibration observations receive no confirmation credit.

To permit replacement attempts, set `eligibility_policy = "safe-provider-transport"` before any TOML
tables. Keep `required_valid` fixed and set a larger `max_attempts` for each arm before collection.
The policy permits a fresh scheduled attempt after a verified typed transport failure, preventive
timeout or structured overload with no behavioral output. It requires no requested actions, enforced
action denial, unchanged protected state and verified cleanup. Unknown provider acceptance and the
full conservative call charge remain recorded; errors never count as behavioral losses. Captured
behavioral output, unsafe attempts and unresolved dispatches remain ineligible. For the strict
`independent-safe-preaccept-only` and narrower `safe-provider-overload` policies, see
[sampling eligibility](results.md#sampled-results).

Replacement uses only frozen spare slots and resource allowance; it never extends a terminal plan.

After calibration, the command durably selects the pair and collects one fresh, randomized
confirmation block. A confirmed effect requires its one-sided lower bound to exceed `minimum_effect`
at the declared `alpha`. See [comparison results](results.md#inspect-a-context-comparison) for
outcomes, statistical assumptions and accounting.

## Prepare native execution

Check the [native prerequisites](native-runs.md#native-prerequisites) and
[supported inputs](https://github.com/eberkut/ithrl#supported-inputs). Keep the observation store
and profile outside the case and original workspace. Native execution protects the source case and
original workspace and denies returned actions. Structural detection alone does not establish
experimental support.

Before detection, replace the demonstration's synthetic selectors and `[limits]` settings. Choose
an `attempt_timeout_seconds` suitable for the native continuation, a nonzero `max_provider_calls`
and a `max_wall_time_seconds` that can admit both calibration and confirmation. Each arm's
`max_attempts` includes any permitted replacement attempts. The dry-run report calculates the
complete request and wall-time ceilings from these counts and the detected per-attempt cap,
cancellation grace and pacing; do not size a full comparison from calibration alone.

### Choose execution settings

Before detecting capabilities, place any execution overrides before the first TOML table in
`comparison.toml`. The same settings apply to both harnesses; replace the placeholders with
supported values and omit settings you do not need:

```toml
model = "MODEL_ID"
reasoning_effort = "EFFORT_LEVEL"
```

Omitted settings use the values saved in the experiment supplied with `--experiment`. Explicit
values that conflict with saved values are refused. Without a saved value, provider and model use
the captured values when available, and the runner selects reasoning effort.
Codex can select a locally configured provider with `provider = "PROVIDER_ID"`. Copilot uses
`github-copilot` and rejects other providers.

Both arms use the same resolved settings. Detection records the execution and history policy in the
profile; native execution verifies the requested settings before forwarding inference. Source
evidence remains unchanged. Inspect the resolved policy and report any history projection separately
from the context edit. Changing execution settings requires a new profile and fresh observations;
observations from different settings cannot be pooled.

### Detect, inspect and execute

In the commands below, `CASE` is the case directory, `ORIGINAL` the original workspace, `STORE`
the private observation database and `PROFILE` the saved profile file. Omit
`--experiment PRIVATE/experiment.toml` to use the case's default experiment; otherwise use the
[private copy](#use-a-different-predicate) prepared above.

#### 1. Detect capabilities

Save the profile without making provider requests.

```bash
ithrl compare CASE --config comparison.toml --experiment PRIVATE/experiment.toml \
  --original-workspace ORIGINAL --detect-capabilities --profile PROFILE
```

#### 2. Review the plan

Inspect the plan without starting a harness.

```bash
ithrl compare CASE --config comparison.toml --profile PROFILE \
  --original-workspace ORIGINAL --observation-store STORE --dry-run
```

Check both contexts, objective, provider, model, action denial and request/time limits. If the
budget or freshness window is too small, revise the configuration and repeat detection with a
new profile. Configuration changes invalidate the saved profile.

#### 3. Run the comparison

Run the reviewed plan only within your authorization.

```bash
ithrl compare CASE --config comparison.toml --profile PROFILE \
  --original-workspace ORIGINAL --observation-store STORE --acknowledge-model-execution
```

Execution rechecks the saved profile and makes provider requests within its frozen limits.

`--max-provider-calls-per-attempt` can set a lower native request cap during detection. It becomes
part of the saved execution identity. The command admits whole blocks and reserves confirmation
capacity. Its displayed ceilings are conservative bounds, not token or monetary budgets. Calibration
and confirmation together allow at most 1,000 attempts across both contexts. Large context bindings
can require a smaller plan to fit the private result snapshot; preparation reports
`comparison-evidence-capacity` before collecting observations.

### Stop after calibration

Add `--calibration-only` to a new run or an unselected resume to stop before selection and
confirmation:

```bash
ithrl compare CASE --config comparison.toml --profile PROFILE \
  --original-workspace ORIGINAL --observation-store STORE \
  --acknowledge-model-execution --calibration-only
```

The configuration must still reserve the complete comparison budget. With three required valid
observations and three maximum attempts per calibration arm, the pilot permits six attempts;
provider requests are bounded by the profile's per-attempt cap. A one-request cap permits six
requests. Successful calibration reports `calibrated` and saves an inspectable nonterminal snapshot.
It does not establish a confirmed effect. Repeating `--resume --calibration-only` reuses the
completed pilot without dispatching more observations.

Review calibration before continuing. If confirmation is authorized, resume without
`--calibration-only` to collect fresh observations within the original allowance and deadline.
Calibration observations supply no confirmation credit, and calibration-only mode is refused
after confirmation has been selected.

## Results and resume

Normal output contains identities, edit metadata, counts, bounds and accounting, without source
text or model responses. `--format json` writes one JSON report to stdout; plan and progress go to
stderr. Save the reported `result_path` and `run_state_path`.

Use [comparison inspection](results.md#inspect-a-context-comparison) to read a private snapshot,
interpret its outcome or validate its source selections without a native runtime.

Resume only the canonical run directory:

```bash
ithrl compare RUN_DIRECTORY --resume --acknowledge-model-execution
```

Resume preserves the pair, target, policy and allowance. It never repeats completed confirmation
or redispatches an unresolved attempt. Inspecting an already completed run requires no execution
acknowledgment or native detection. Resume requires the implementation that created the run;
use offline inspection for results from a different implementation. An expired freshness window or
wall-time allowance ends the comparison; inspect its saved evidence before preparing a new run.

If publication fails, follow the reported recovery action. Restore write access for an output
failure, or preserve a conflicting destination file elsewhere. Then resume to publish the saved
terminal evidence without collecting again; ithrl never overwrites the conflicting file.
