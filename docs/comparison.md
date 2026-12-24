---
description: Compare two contexts from the same saved decision. Choose a baseline and test whether a change raises or lowers the match rate.
---

# Compare two contexts

Use `ithrl compare` to test a specific change. For example, does the agent still mention
a particular command when an earlier instruction is missing? The **reference** is the
context you start from. The **candidate** is the context after your change. The comparison
measures the difference in how often each produces the behavior you chose.

Install `ithrl[compare]` or `ithrl[all]`.

| What do you want to test? | Start here |
| --- | --- |
| The bundled example, without model calls | [Run a local comparison](#try-without-a-provider) |
| One removal from your own session | [Use a saved session](#use-a-saved-session) |
| A removal from a saved reduction | [Prepare a declared removal](#prepare-a-declared-removal) |
| Two specific selections, a paragraph edit or appended text | [Specify the investigation](#specify-the-investigation) |
| Part of a tool result | [Select tool output text](selections.md#select-tool-output-text) |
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

The local runner matches only when both earlier user inputs `A` and `C` remain. Restoring either
alone leaves the target unmatched. Their IDs in this case are `ctx-4c4e9663bfd5daae` and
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

## Use a saved session

Suppose an earlier message tells the agent to run `uv sync`. Without that message, how often
does the answer still mention `uv sync`? The test counts any mention, including “avoid uv sync”.
To track a recommendation, [choose a more specific predicate](native-runs.md#choose-a-behavior).

The walkthrough ends at a dry run and makes no model requests. Check the
[native prerequisites](native-runs.md#native-prerequisites) before starting.
If you have a comparison profile or reduction preflight receipt, you can instead
[prepare a removal](#prepare-a-declared-removal).

### 1. Select the response

**From a session file**, find a final response that mentions `uv sync` and note its timestamp.
Replace `path/to/session.jsonl` with the Codex or Copilot session path and run the command in
a terminal. If prompted, enter the number beside the matching timestamp or decision ID.
The list omits response text.
`--text-contains` tests the selected response without filtering the list.
Create a private directory outside the original workspace and ithrl's data directory.
Use the printed case path for `CASE`.

```bash
case_dir=$(mktemp -d "$HOME/ithrl-XXXXXXXX") &&
  ithrl extract path/to/session.jsonl --output "$case_dir/case" \
    --target final-response --text-contains 'uv sync'
```

**With an existing case**, check `[target]` in `CASE/experiments/default.toml`.
If the test matches the entire answer, [copy the experiment and change the
predicate](selections.md#use-a-different-predicate) to `text_contains = "uv sync"`.
Keep the case unchanged.

### 2. Choose the message

List the earlier user messages with editable text. The list excludes the input that triggered
the decision, even when the case marks that input as mutable.

```bash
ithrl inspect sections CASE --format json
```

Check both `fields` and `unavailable_fields`. A text field that exceeds the size or paragraph
count limit appears in `unavailable_fields`. You can still remove the whole message.

Match the `context_id` from either list to a record's `id` in the private `CASE/context.jsonl`.
Use the matched record's `selector.line` to find the instruction in the saved session. Copy the
`context_id` for the whole message. A [section ID](selections.md#select-records-and-text)
identifies only a paragraph. Check the dry run for dependent records removed with the message.

### 3. Configure the comparison

Use the following paths throughout the preview. Keep all files private.

| Path | Purpose |
| --- | --- |
| `ORIGINAL` | Original workspace to protect during native execution. |
| `PRIVATE` | New directory with mode `0700` outside the case and original workspace. |
| `PRIVATE/experiment.toml` | Optional copy defining a different match predicate for an existing case. |
| `PRIVATE/comparison.toml` | Your selections, statistical test and execution limits. |
| `PRIVATE/profile.json` | Output of detection. Saves the resolved experiment and execution plan for the preview. |
| `PRIVATE/observations.sqlite` | Destination for observations if you later run the comparison. |

Save the configuration as `PRIVATE/comparison.toml` with mode `0600`. Replace `CONTEXT_ID`
with the message ID. For Copilot, set `max_provider_calls = 44` instead of `704`.

```toml
schema_version = 1
kind = "comparison"
objective = "degradation"
minimum_effect = 0.1
seed = 1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400

[reference]
removed_context_ids = []

[candidate]
removed_context_ids = ["CONTEXT_ID"]

[calibration]
positive_minimum_matches = 2
negative_maximum_matches = 0
reference = { required_valid = 2, max_attempts = 2 }
candidate = { required_valid = 2, max_attempts = 2 }

[confirmation]
alpha = 0.05
reference = { required_valid = 20, max_attempts = 20 }
candidate = { required_valid = 20, max_attempts = 20 }

[limits]
max_provider_calls = 704
max_wall_time_seconds = 7200
attempt_timeout_seconds = 120
```

**What the test can detect.** The example assumes a large drop in the match rate. Calibration
requires two matches with the message and none without it. Confirmation would use 20 fresh
observations per context to test for a drop greater than 10 percentage points.
[Choose sample counts and thresholds](#choose-direction-and-samples) before detection.

**What execution could use.** Two calibration attempts plus 20 confirmation attempts per
context give 44 attempts with no replacements. At the default caps, Codex could make up to
44 × 16 = 704 requests and Copilot up to 44. The two-hour limit applies to the whole run.
Request limits do not cap token usage or cost.

### 4. Detect capabilities

Detection probes the installed harness without asking the model
for a response. Use a new profile path. If you changed the predicate in a copy of the
experiment, add `--experiment PRIVATE/experiment.toml` to the detection command only.

```bash
ithrl compare CASE --config PRIVATE/comparison.toml --original-workspace ORIGINAL \
  --detect-capabilities --profile PRIVATE/profile.json --format json
```

### 5. Preview the comparison

After detection reports `detected`, use the saved profile to
check the plan without starting the harness.

```bash
ithrl compare CASE --config PRIVATE/comparison.toml --original-workspace ORIGINAL \
  --profile PRIVATE/profile.json --observation-store PRIVATE/observations.sqlite \
  --dry-run --format json
```

Check the preview against the intended experiment:

| Field | Expected value for the example |
| --- | --- |
| `status` and `effect_direction` | `ready` and `reference-minus-candidate` |
| `reference_context.removed_context_ids` | Empty. The reference keeps the original context. |
| `candidate_context.removed_context_ids` | The chosen message and any dependent records. If another clue disappears too, the test measures the combined removal. |
| `planned_attempts` and `planned_provider_calls` | 44 attempts and at most 704 Codex or 44 Copilot requests. |

**Stop at the preview.** Running the dry run's `next_command` sends real requests. A ready plan
says nothing yet about the effect of removing the message. For a refusal, see
[comparison troubleshooting](troubleshooting.md#comparison-setup-and-resume). Before any
execution, [review the provider, private endpoint and limits](#2-review-the-plan).

## Prepare a declared removal

`ithrl prepare compare` creates a private plan for a removal you have already chosen. It leaves
earlier runs unchanged. Saving the bundle requires Linux with
`renameat2(RENAME_NOREPLACE)` support in libc, the kernel and the destination filesystem.

Choose the [baseline](#choose-the-baseline-and-removal) that matches your question.

| Baseline | Question |
| --- | --- |
| Original | What changes if I remove this evidence and its dependents from the full context? |
| Retained | What changes if I make the same removal from a context that already has omissions or edits? |

By default, preparation sets up a test for a decrease in match probability. Set
`--objective repair` to test for an increase. An explicit objective overrides the settings file.

### Choose the execution input

Use a saved comparison profile when available. It contains the resolved experiment and execution
plan. Preparation imports no observations, starts no harness and checks no credentials. It rejects
grading before any runtime probe.

| Input | What to supply |
| --- | --- |
| Comparison profile | `--profile PROFILE` alone |
| Native preflight receipt | `--preflight RECEIPT --experiment EXPERIMENT` with the exact resolved experiment. Only `prepare compare` can omit the experiment file when the case default matches exactly. |

`shrink --dry-run --save-preflight` exports the receipt alone. Native resolution can fill in runner
fields such as the capability digest. If you lack an exact experiment match,
[configure a pair](#specify-the-investigation) and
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

Repeat `--remove ID` for whole-record removals. Preparation expands atomic and dependency groups and
reports the complete effective change. A prior paragraph edit survives an additional record removal
only when its edited node remains retained. To remove paragraphs, use
`--section CONTEXT:INDEX:SECTION_ID`, with selectors from `ithrl inspect sections`; repeat within
the same original field. Further paragraph removal unions original section IDs, preserving the old
edit. To remove one tool output text span, use `--span FIELD_ID:START:END`, with the
[original codepoint positions](selections.md#select-tool-output-text). Both record partitions must
stay identical and the reference must have no mutation. Preparation refuses existing append/span
baselines, multiple edited fields, removal of an edited node, protected changes, absent units and
no-ops.

You can set sample counts and limits on the command line, as in the
[local example](#prepare-the-example-removal). Direct sample-count options allocate no
replacement slots. To use `--settings FILE` instead, save a private copy of the
[example TOML](#try-without-a-provider) with mode `0600`.

1. Set `kind = "comparison-preparation"` and [choose the objective](#choose-direction-and-samples).
   The example sets `repair`. Use `degradation` to test for a decrease.
2. Remove the `[reference]` and `[candidate]` tables. Omit model, provider and reasoning overrides.
3. Choose calibration and confirmation counts, match thresholds, error rate and minimum effect.
   Set the eligibility policy, seed and freshness window before collecting observations.
4. Set `limits.attempt_timeout_seconds` to the timeout in the saved profile or receipt.
   Replace the local example's limits with [your native budget](#prepare-native-execution).

Explicit statistical options override file values. The file must be complete and valid
before any overrides apply.

### Prepare a removal from your case

For a whole-record removal from the original, replace `CASE`, `PROFILE` and `ORIGINAL` with the case
directory, saved comparison profile and protected workspace. Use the record's `CONTEXT_ID` from
`context.jsonl`, a private [settings file](#choose-the-baseline-and-removal) named `SETTINGS`, and a
new output directory `BUNDLE`. For a retained context, substitute the
[retained baseline arguments](#choose-the-baseline-and-removal).

```bash
ithrl prepare compare CASE --profile PROFILE --original-workspace ORIGINAL \
  --baseline original --remove CONTEXT_ID --settings SETTINGS --output BUNDLE
```

[Check the prepared bundle](#check-the-prepared-bundle) before running its detection command.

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
tested in both arms; the saved decision stays unchanged and does not count as an observation.
The comparison configuration sets sample counts, direction, freshness and resource limits.

Each selection lists `removed_context_ids` and an optional source-bound `mutation`. Removing a
record also removes records that depend on it. An empty selection means the full original.
Prior-user edits use the same
[text contracts](architecture.md#source-bound-text-sections) as reduction and fuzzing; comparison
also implements the [tool output text span contract](architecture.md#source-bound-tool-output-text).
Unsupported edits and removal of the triggering input are refused before sampling.

Start with the [example configuration](#try-without-a-provider) in a private directory.
Replace its two selection tables with the contexts you want to test. The
[selection guide](selections.md) covers three tasks:

<!-- Preserve bookmarks to sections moved into separate guides. -->
<!-- rumdl-disable MD033 -->

- <span id="use-a-different-predicate"></span>[Choose a different predicate](selections.md#use-a-different-predicate)
    if the saved response lacks the behavior you want to test.
- <span id="select-records-and-text"></span>[Select records and edit user text](selections.md#select-records-and-text)
    to remove a group, omit paragraphs or append an instruction.
- <span id="select-tool-output-text"></span>[Delete part of a tool result](selections.md#select-tool-output-text)
    using the exact positions in the original text.

<!-- rumdl-enable MD033 -->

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
confirmation with new observations.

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

After calibration, ithrl saves the selected pair and collects one fresh, randomized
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

The [saved-session example](#3-configure-the-comparison) shows how the same sample counts
translate into different request budgets for Codex and Copilot. Check the
[measured comparison workloads](research/comparative-debugging.md) before choosing sample counts.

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

For a bundle created with `prepare compare`, use the
[commands printed by preparation](#verify-the-native-handoff) to keep `--preparation`
throughout. The commands below are for a manually configured pair.

Replace `CASE` with the case directory, `ORIGINAL` with the original workspace, `STORE` with
a private observation database path and `PROFILE` with a new profile path. Replace `PRIVATE`
with your private directory (mode `0700`) containing `comparison.toml` (mode `0600`). To use a
[different predicate](selections.md#use-a-different-predicate), add
`--experiment PRIVATE/experiment.toml` during detection only.

#### 1. Detect capabilities

Save the profile without making provider requests.

```bash
ithrl compare CASE --config PRIVATE/comparison.toml \
  --original-workspace ORIGINAL --detect-capabilities --profile PROFILE
```

#### 2. Review the plan

Inspect the plan without starting a harness.

```bash
ithrl compare CASE --config PRIVATE/comparison.toml --profile PROFILE \
  --original-workspace ORIGINAL --observation-store STORE --dry-run
```

Check both contexts, the objective, provider, model, workspace protection, action denial
and request and time limits. If the budget or freshness window is too small, revise the
configuration and repeat detection with a new profile.

The dry run identifies the provider but omits the endpoint. Before authorizing either a
prepared or a manually configured comparison, open the private JSON file passed to
`--profile`. Check that `execution_plan.safety_policy.allowed_endpoint` matches the intended
destination. Keep the profile private. If the destination is unexpected, stop and check the
harness configuration before repeating detection.

#### 3. Run the comparison

This sends reconstructed context to the provider. Run the command only after approving the
reviewed plan and its limits.

```bash
ithrl compare CASE --config PRIVATE/comparison.toml --profile PROFILE \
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
ithrl compare CASE --config PRIVATE/comparison.toml --profile PROFILE \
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
