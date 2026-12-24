---
description: Use four contexts to test whether the effect of removing one component depends on another.
---

# Test a declared context interaction

Use `ithrl interaction` to test whether the effect of one context component depends on the
presence of another. Choose both components in advance. The test compares match probabilities
across four contexts from one immutable case. It cannot identify a historical cause.

For a single declared change, use [context comparison](comparison.md).

In the bundled example, two earlier inputs must both be present for the target to match.
You will test each input separately and both together, using 92 local attempts.

Use `ithrl[interaction]` or `ithrl[all]` on Linux with a filesystem that supports atomic
no-replace renames for plans and results. The example makes no provider requests.

[Native use on ordinary Codex and Copilot sessions](research/explanation-qualification.md)
has not been validated. Native runs require separate authorization and
`--acknowledge-model-execution`. The runner must keep returned actions visible and deny execution.

## Declare the four contexts

Choose two complete groups of records `A` and `B` and a common background `G`. Fix both
components, the direction and the threshold before calibration. Choosing them after seeing
the final results invalidates the confirmation claim.

Read each cell label from left to right. The first digit represents A and the second represents B.
A value of `1` means the component is present.

| Cell | Retained context |
| --- | --- |
| `11` | `G + A + B` |
| `10` | `G + A` |
| `01` | `G + B` |
| `00` | `G` |

For your own case, use record `id` values from its private `CASE/context.jsonl`. Inspect
`depends_on` to identify prerequisites and their dependants; removing a prerequisite also removes
its dependants. Records with `mutable: false` or `protected: true` cannot become components.

Repeat `--component-a ID` or `--component-b ID` for each record in that component. A declaration
must name the complete group it varies, including required atomic-group members and dependants.
Preparation refuses overlapping groups and dependency closure that changes any undeclared record.
For example, if removing either component also removes a third record, four distinct contexts still
do not establish the declared two-component design. Do not silently include that record or
reinterpret the result as an interaction between different removal operations.

Keep the source, triggering input, target, model, execution settings, policy and attempt limits the
same in all four contexts. Optional common omissions and one supported paragraph-removal edit stay
fixed in every cell. Each edited record must survive all four contexts. Protected, frozen or fixed
input cannot become a component. Before execution, the runner must reconstruct four distinct inputs.
Preparation alone cannot verify what the native harness will receive.

## Prepare a local plan

[Create or reuse the example profile](comparison.md#export-the-example-profile) in
`ithrl-compare-demo/`.

The bundled runner matches only when inputs `A` and `C` both remain. Use input `A` as
`--component-a` and input `C` as `--component-b`. The target should match in cell `11` only.

```bash
ithrl prepare interaction ithrl-compare-demo/case \
  --profile ithrl-compare-demo/source-profile.json \
  --component-a ctx-4c4e9663bfd5daae --component-b ctx-8a6964db1606f4e7 \
  --output ithrl-compare-demo/interaction-plan \
  --direction positive --threshold 0.1 --alpha 0.05 --samples 20 \
  --seed 1 --freshness 86400 --max-provider-calls 0 --max-wall-time 10000 \
  --format json
```

Preparation writes `interaction-plan/profile.json` in a new private directory. Its report shows
component sizes, identities and record counts for all four cells, statistical settings and the
limits on attempts, calls and time. The status `structurally-prepared; native-admission-unchecked`
means ithrl wrote the plan without starting a harness, checking credentials, opening an observation
store or collecting observations. It has not checked whether a native runner would accept the plan.

Check the four contexts and limits without creating a run.

```bash
ithrl interaction calibrate ithrl-compare-demo/interaction-plan --dry-run --format json
```

Expect a limit of 92 attempts and zero provider calls. The sample counts and time limit suit this
large deterministic effect. See [power and cost](#configure-the-investigation-and-budget) before
choosing settings for a different effect.

## Calibrate, review and confirm

Use a new [private observation store](recovery.md#budget-a-staged-run) for this run.

### 1. Calibrate the four cells

```bash
ithrl interaction calibrate ithrl-compare-demo/interaction-plan \
  --observation-store ithrl-compare-demo/interaction-observations.sqlite --format json
```

Calibration needs three eligible observations per cell. A cell can have zero matches,
and the rates can appear in any order. Successful calibration stops at `phase: review`
and reports `run_id`. Calibration contributes no final samples.

### 2. Review the four cells

Replace `RUN_ID` with the `run_id` reported by `ithrl interaction calibrate`.

```bash
ithrl inspect interaction ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Review all four cell identities, retained and removed counts, calibration outcomes, frozen
direction and threshold, budgets and conservative charges. In this example only `11` matches;
the other three cells each have three valid nonmatches. To change the components, predicate,
statistical settings or sample counts, prepare a new plan.

### 3. Confirm the interaction

At `phase: review`, proceed only if you accept the calibration evidence.

```bash
ithrl interaction confirm ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Before collecting confirmation samples, ithrl saves the sampling plan for all four contexts.
The example collects 20 fresh observations per cell and reuses no earlier observations.
Expect `estimate: 1.0`, `confirmed: true`, zero provider calls and no executed actions.
Check the bound as well as the estimate.

### 4. Inspect the results

```bash
ithrl inspect interaction ithrl-compare-demo/case/.runs/RUN_ID --cell 10 --format json
ithrl inspect interaction ithrl-compare-demo/case/results/RUN_ID.json --format json
```

Use `--cell` to focus on one context. The verdict still covers all four cells. Each view shows
the common omission count and background edit type without exposing source text or context IDs.

`ithrl inspect interaction` reads the saved snapshot alone. The digest status is `recorded`
for exact requests and `recorded-unverified` for native inputs. The command does not reopen
the source case or reconstruct inputs to verify either digest.

## Configure the investigation and budget

Use `--profile` with a saved comparison profile. If you use a
[preflight receipt](comparison.md#choose-the-execution-input), supply both `--preflight` and
the exact resolved `--experiment` file, even when it matches the case default.

Set the statistics and limits explicitly. To reuse the walkthrough settings, save the following
TOML in a private file with mode `0600` and pass `--settings SETTINGS`.

```toml
component_a_context_ids = ["ctx-4c4e9663bfd5daae"]
component_b_context_ids = ["ctx-8a6964db1606f4e7"]
direction = "positive"
threshold = 0.1
alpha = 0.05
samples = 20
seed = 1
freshness_seconds = 86400

[limits]
max_provider_calls = 0
max_wall_time_seconds = 10000
inter_attempt_delay_seconds = 0
```

Explicit options override the corresponding TOML values. `samples` sets the same confirmation
count for every cell. The attempt timeout comes from the saved execution plan.

With `n` confirmation observations per cell, reserve `12 + 4*n` attempts. The example uses
12 for calibration and 80 for confirmation, for a total of 92. The
[shared limits](recovery.md#budget-a-staged-run) cover review time, pacing and the confirmation
window for all four cells.

Preparation checks that the sample count can establish the threshold in the best case.
It also checks the call and time limits, freshness window and space required in the result
snapshot. A feasible test can still have low power. The
[sensitivity study](research/alternatives-and-interactions.md#interaction-sensitivity) shows how
power depends on all four rates: a small declared threshold does not make moderate interactions
easy to confirm. Choose settings before calibration and retain unsuccessful outcomes.

### Preserve a common background

`--selection SELECTION` accepts a mode-`0600` private JSON `ContextSelection`, with top-level
`removed_context_ids` and optional `mutation.edits`. It can declare common whole-record omissions
and at most one supported source-bound paragraph-removal edit. Common dependency closure cannot
overlap either component, and the edited record must remain in every cell.

For the local example, save this omission-only selection as
`ithrl-compare-demo/background.json` with mode `0600`:

```json
{"removed_context_ids": ["ctx-c30510481bc8c960"]}
```

Add `--selection ithrl-compare-demo/background.json` when preparing a new plan, using a new
`--output` directory. Every cell will omit the irrelevant `B` input; the declared components still
vary the original `A` and `C` inputs.

For paragraph removal, obtain eligible fields and section IDs with
`ithrl inspect sections CASE --format json`. Add one edit to the JSON `mutation.edits` array with
`operation` set to `remove-text-sections`. Copy the field's exact `context_id`, `content_index`,
`original_text_digest` and `policy_digest`; set `section_ids` to the chosen `sections[].id` values
in source order. These selectors bind the edit to immutable source text; preserve them exactly.

A selection specifies which records to use. It supplies no observations or evidence of preservation.
Only whole-record groups can vary across cells. This workflow excludes paragraph search, text
appends, arbitrary spans, tool output edits, automatic component search and repair grading.

## Interpret the interaction bound

Let `p11`, `p10`, `p01` and `p00` be the target's match probabilities in the four fixed contexts.
The reported estimate concerns `J = p11 - p10 - p01 + p00`, a departure from additivity on the
probability scale. Freeze one direction and threshold `theta` before calibration. Let `Lij` and
`Uij` be the lower and upper one-sided exact Clopper–Pearson endpoints for cell `ij`, each with
tail error `alpha/4`:

- Positive: confirm only when `L11 + L00 - U10 - U01 > theta`.
- Negative: confirm only when `L10 + L01 - U11 - U00 > theta`.

The estimate always reports `J`. Compare `directional_lower_bound` with the threshold.
For a positive claim it bounds `J`. For a negative claim it bounds `-J`.

Splitting alpha across the four cells controls the risk of falsely confirming the declared
direction. This assumes independent, stationary valid Bernoulli attempts within each cell.
Confirmation observations must also be independent of the data used to choose the components.
A short collection window and a fixed sampling order cannot guarantee those conditions.

The report shows an estimate and bound only after all four cells have complete, saved,
eligible confirmation observations. If `confirmed` is `null`, the result is unavailable.
If it is `false`, the bound did not establish the declared effect. Both outcomes leave the
opposite direction and the possibility of no interaction open.

Operational errors count against the budget and stay out of the match rates. The run reserves
no replacements. An observation from a known mismatched model cannot count toward the sample.

A significant combined effect with nonsignificant individual effects cannot establish an
interaction. Even a confirmed interaction cannot identify a historical cause, individual
necessity, a minimal context or a logical AND/OR mechanism. Consider all four match rates
when deciding what to keep. The
[research study](research/alternatives-and-interactions.md#probability-scale-estimand)
explains the method with counterexamples.

## Resume an interrupted run

[Check the phase and saved files](recovery.md#continue-a-staged-run) before resuming.

```bash
ithrl interaction resume ithrl-compare-demo/case/.runs/RUN_ID --format json
```

The components, background, direction and threshold stay fixed. If the implementation changes
how observations are normalized or the target is evaluated, use the build that created the run.
