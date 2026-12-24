---
description: Test whether a context preserves a behavior and every eligible single removal breaks preservation in the local example.
---

# Test single-removal ablations

Use `ithrl ablate` to test whether a smaller context preserves a behavior and whether removing
any one more eligible group breaks that preservation. Each comparison uses the full original
as its reference. To test just one removal you already have in mind, use
[`ithrl prepare compare`](comparison.md#prepare-a-declared-removal).

The bundled example tests a candidate with two removable groups. Removing either group
prevents a match. Calibration and confirmation take 78 local attempts.

Use `ithrl[ablation]` or `ithrl[all]` on Linux with a filesystem that supports atomic
no-replace renames for plans and results. The example makes no provider requests.

[Native use on ordinary Codex and Copilot sessions](research/explanation-qualification.md)
has not been validated. Native runs require separate authorization and
`--acknowledge-model-execution`. The runner must keep returned actions visible and deny execution.

## Choose the candidate and removal domain

If you still need to find a candidate, start with [alternative discovery](alternatives.md)
or [context reduction](reduction.md).

Supply a comparison profile for the same case through `--profile`. Choose one candidate source:

- Use `--selection SELECTION` for a private `ContextSelection` JSON file, including a
  [selection saved from an alternatives run](alternatives.md#use-a-selected-alternative-for-ablation).
  Ablation treats it as unconfirmed.
- Use `--result RESULT` for a saved deterministic or sampled reduction directory. The report
  records earlier preservation and target or profile compatibility. Earlier observations do
  not count toward this run.

Preparation reconstructs the candidate from source, then considers each retained record in
order. A **root** is the record proposed for removal. Its **neighbor** is the context left after
removing that record and everything that depends on it.

- In Copilot, removing a tool start or result also removes the assistant message that requested
  the call and every call and result from that message.
- Preparation excludes a root if the removal would affect protected or immutable material,
  a fixed input or a record with a frozen edit. Native candidates and neighbors must keep the
  triggering input and latest user message unchanged.
- Identical removal sets need only one reconstruction. Different removals that produce the same
  input share a neighbor slot. The plan records each root's slot or reason for exclusion.

Preparation requires **one to eight distinct neighbors**. Each must reconstruct successfully
and differ from the candidate. Dropping neighbors to fit the limit would change the claim.

Check that the candidate still contains the question you want to test. For example, if a Codex
rollout includes a later user-role message before a tool result, the later message and the
triggering result stay fixed. The earlier question may still be removable.

You can keep one supported paragraph removal fixed across the candidate and its neighbors.
The investigation varies whole records only. It excludes appends, tool output spans, multiple
edits and patch grading.

A successful result establishes minimality within this removal domain. It cannot tell you
which record within a group mattered or whether a smaller context exists elsewhere.

## Prepare a local plan

Review the candidate, eligible removals, statistical settings and resource limits before
calibration. Changing any of these inputs requires a new plan.

[Create or reuse the example profile](comparison.md#export-the-example-profile) in
`ithrl-compare-demo/`.

The fake target matches when both earlier inputs `A` and `C` remain. Save the following selection
as `ithrl-compare-demo/ablation-selection.json` with mode `0600`. It removes the irrelevant
`B`, `D`, `E` and `F` inputs while retaining `A`, `C` and the fixed final input `G`:

```json
{
  "removed_context_ids": [
    "ctx-c30510481bc8c960",
    "ctx-76d69b46bab969a7",
    "ctx-076cb68d5f357787",
    "ctx-ed9a61ef937e6559"
  ]
}
```

Prepare one comparison against the original for the candidate and one for each neighbor.

```bash
ithrl prepare ablate ithrl-compare-demo/case \
  --profile ithrl-compare-demo/source-profile.json \
  --selection ithrl-compare-demo/ablation-selection.json \
  --output ithrl-compare-demo/ablation-plan \
  --margin 0.35 --alpha 0.05 \
  --original-samples 10 --candidate-samples 10 --neighbor-samples 10 \
  --seed 1 --freshness 3600 --max-provider-calls 0 --max-wall-time 1000 \
  --format json
```

This selection has two effective neighbors. One removes `A` and the other removes `C`.
The fixed input `G` stays in both.

Preparation writes `ablation-plan/profile.json` in a new private directory and shows the candidate,
neighbor count, statistical settings and upper limits for the entire run. The status
`structurally-prepared; native-admission-unchecked` means ithrl wrote the plan without starting
a harness, checking credentials, opening an observation store or collecting observations. It has
not checked whether a native runner would accept the plan.

Check the candidate, neighbors and limits without creating a run.

```bash
ithrl ablate calibrate ithrl-compare-demo/ablation-plan --dry-run --format json
```

Expect a limit of 78 attempts and zero provider calls. The margin, sample counts and time limit
suit this deterministic example. See [power and cost](#configure-the-investigation-and-budget)
before choosing settings for another investigation.

## Calibrate, review and confirm

Use a new [private observation store](recovery.md#budget-a-staged-run) for this run.

### 1. Calibrate the candidate and its neighbors

```bash
ithrl ablate calibrate ithrl-compare-demo/ablation-plan \
  --observation-store ithrl-compare-demo/ablation-observations.sqlite --format json
```

Every arm needs three eligible observations. Each original arm and the selected candidate
need at least two matches. A neighbor may have zero matches. Successful calibration stops
at `phase: review` and reports `run_id`. Calibration contributes no final samples.

### 2. Review the removal domain

Replace `RUN_ID` with the `run_id` reported by `ithrl ablate calibrate`.

```bash
ithrl inspect ablate ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Review the candidate and neighbor identities, every root mapping and exclusion, calibration
counts, preservation margin, alpha, final sample targets and conservative charges. In this
example the original and selected candidate always match, while both neighbors have three
eligible nonmatches. If a removal changes the task, stop before confirmation.

### 3. Confirm the complete neighborhood

At `phase: review`, proceed only if you accept the calibration evidence.

```bash
ithrl ablate confirm ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Each comparison uses fresh observations of the original. With the two neighbors in this example,
ithrl collects 18 calibration and 60 confirmation observations. All 78 attempts run locally
with zero provider calls and no executed actions. Expect `status: minimality-confirmed` and
`confirmed: true`.

### 4. Inspect the results

```bash
ithrl inspect ablate ithrl-compare-demo/case/results/RUN_ID.json --format json
```

Inspection runs offline without a harness or observation database. The report uses root digests
and fixed neighbor slots instead of private context IDs. Raw IDs, execution settings, source
paths and observations remain in the private profile and snapshot.

Canonical run and result paths use their containing source case to validate the complete
removal domain. When inspecting a copied snapshot elsewhere, supply that case explicitly:

```bash
ithrl inspect ablate COPIED_RESULT.json --case CASE --format json
```

Keep the build that produced the snapshot. Inspection rebuilds the neighborhood from the
source case. If an upgrade changes which records must stay fixed or which tool calls form
a group, the new build can reject an intact snapshot. Use the original build to verify it.

## Configure the investigation and budget

Set the statistics and limits explicitly. To reuse the walkthrough settings, save the following
TOML in a private file with mode `0600` and pass `--settings SETTINGS`. Explicit options override
the corresponding TOML values. The attempt timeout comes from the saved execution plan.

```toml
margin = 0.35
alpha = 0.05
original_samples = 10
candidate_samples = 10
neighbor_samples = 10
seed = 1
freshness_seconds = 3600

[limits]
max_provider_calls = 0
max_wall_time_seconds = 1000
inter_attempt_delay_seconds = 0
```

With `k` distinct neighbors, the run needs one comparison for the candidate and one for each
neighbor. Reserve six calibration attempts per comparison, then add the confirmation samples.

```text
calibration  = 6 * (k + 1)
confirmation = original_samples + candidate_samples + k * (original_samples + neighbor_samples)
```

Preparation checks the [shared limits](recovery.md#budget-a-staged-run) and the space available for
the result snapshot. It also checks whether any combination of match counts could establish
minimality. For preservation, the best case is a 100% match rate for the candidate and 0% for
the original. For each neighbor, the best case is 0% for the neighbor and 100% for its separate
original sample.

Confirmation uses the observed counts. Even if preparation succeeds, a 100% match rate for both
the candidate and the original can leave preservation unresolved. Check the
[power and cost estimates](research/single-removal-minimality.md#complete-phase-costs-and-ordinary-usefulness)
before choosing a native budget.

## Interpret the minimality claim

Compare candidate `C` with a fresh sample from the full original `O0`. Compare each neighbor `Nj`
with a separate fresh sample from the original `Oj`. Let `L` and `U` be one-sided exact
Clopper–Pearson endpoints, each with tail error `alpha/2`. The complete claim passes only when:

- Candidate preservation: `L(C) - U(O0) >= -margin`.
- Every neighbor's non-preservation: `U(Nj) - L(Oj) < -margin`.

Equality at the margin counts as preservation. Every neighbor must fall strictly below it.
Requiring all comparisons to pass controls the risk of falsely claiming minimality at the
declared alpha. This intersection–union test gives one conclusion for the whole neighborhood.
The individual bounds explain that conclusion. They do not form a simultaneous confidence
region or establish separate findings.

The method assumes independent, stationary valid Bernoulli attempts under the fixed target
and profile. Fresh observations of the original and a short confirmation window cannot
guarantee stationarity.

The report shows bounds only after every comparison finishes within its deadline and all
required observations are saved and pass validation. Until then, `confirmed` is `null`.
If the evidence is complete but any inequality fails, the result is `unresolved` with
`confirmed: false`. This alone cannot establish that a neighbor preserves the behavior or
that the candidate is nonminimal.

Operational errors count against the budget and stay out of the match rates. The run reserves
no replacement attempts.

The conclusion applies to the target you chose. A context that preserves a phrase can still lose
essential advice. The [semantic ablation study](measurements.md#retained-context-semantic-ablation)
used a separate research assessment of saved answers. That assessment is unavailable as a CLI target
and supplies no observations for this test.

## Resume an interrupted run

[Check the phase and saved files](recovery.md#continue-a-staged-run) before resuming.

```bash
ithrl ablate resume ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Keep the complete removal domain. Never drop a failed neighbor, substitute a candidate or
append samples to obtain a passing result. Keep the original build and source case so
[offline inspection](results.md#inspect-single-removal-ablations) can verify the neighborhood.
