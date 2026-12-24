---
description: Search for up to two smaller contexts that preserve a behavior using the bundled example and fresh confirmation.
---

# Discover alternative contexts

`ithrl alternatives` searches for up to two smaller contexts that preserve a fixed behavior.
When two are selected, each retains a context item the other removes, and their reconstructed
inputs differ. They may still convey the same information. Other contexts could also preserve
the behavior.

For a known change, use [context comparison](comparison.md). To test every eligible removal
from one candidate, use [single-removal ablation](ablation.md).

The bundled example finds one smaller context. It lets you check which instructions survived
before testing whether the context preserves the behavior.

Use `ithrl[alternatives]` or `ithrl[all]` on Linux with a filesystem that supports atomic
no-replace renames for plans and results. The example makes no provider requests.

[Native use on ordinary Codex and Copilot sessions](research/explanation-qualification.md)
has not been validated. Native runs require separate authorization and
`--acknowledge-model-execution`. The runner must keep returned actions visible and deny execution.

## Prepare a local plan

[Create or reuse the example profile](comparison.md#export-the-example-profile) in
`ithrl-compare-demo/`.

Prepare a private plan. The example reserves up to
[143 attempts](#configure-the-investigation-and-budget) to search for alternatives and test them
against the original. It allows a decrease of up to 20 percentage points in the match probability.

```bash
ithrl prepare alternatives ithrl-compare-demo/case \
  --profile ithrl-compare-demo/source-profile.json \
  --output ithrl-compare-demo/alternatives-plan \
  --margin 0.2 --alpha 0.05 --original-samples 20 --candidate-samples 20 \
  --seed 1 --freshness 3600 --max-provider-calls 0 --max-wall-time 1000 \
  --format json
```

Preparation writes `alternatives-plan/profile.json`. The report shows how many removal groups
are available, which edit applies to candidates and the limits on attempts, calls and time.
The reference is always the full original context. The status
`structurally-prepared; native-admission-unchecked` means ithrl wrote the plan without starting
a harness, checking credentials or collecting observations. Native execution would still require
separate checks and authorization.

Inspect the plan without creating a run or opening the observation database:

```bash
ithrl alternatives discover ithrl-compare-demo/alternatives-plan --dry-run --format json
```

Check the attempt limit and zero provider-call allowance. The sample counts and time limit suit
the deterministic example. A larger budget alone cannot guarantee a useful result.

## Discover, review and confirm

Discovery selects the contexts. Confirmation tests exactly those selections. If a candidate
fails, the workflow cannot substitute another one.

Use a new [private observation store](recovery.md#budget-a-staged-run) for this run.

### 1. Discover and calibrate candidates

```bash
ithrl alternatives discover ithrl-compare-demo/alternatives-plan \
  --observation-store ithrl-compare-demo/alternatives-observations.sqlite --format json
```

The command calibrates the original, tries removing whole records and selects up to two contexts.
It calibrates each selection against fresh observations of the original. The report supplies
`run_id`. Successful discovery reaches `phase: review`. If the phase is `stopped`, inspect the
refusal. Only [interrupted runs](#resume-an-interrupted-run) can continue discovery.

### 2. Review the selected contexts

Replace `RUN_ID` with the `run_id` reported by `ithrl alternatives discover`.

```bash
ithrl inspect alternatives ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Review the calibration results, declared budgets and actual, additional possible and pending
provider calls. The fake example has zero provider calls.

The report counts retained and removed records without identifying them. For each member,
[check the private selection](#check-a-private-selection) against the original task. Discovery
can remove earlier instructions even when the candidate still matches the target.

### 3. Confirm the selected contexts

At `phase: review`, proceed only if every selection preserves the task and you accept the
calibration evidence.

```bash
ithrl alternatives confirm ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Each comparison uses fresh observations of its candidate and the original.
The comparisons run in the selected order and share one confirmation deadline. At
`phase: complete`, check `confirmed` for each member.

The bundled example confirms **one** smaller context with zero provider calls. You need two
confirmed members to claim a pair of preserving alternatives.

### 4. Inspect the results

```bash
ithrl inspect alternatives ithrl-compare-demo/case/.runs/RUN_ID --member 1 --format json
ithrl inspect alternatives ithrl-compare-demo/case/results/RUN_ID.json --format json
```

Use `--member 2` only if discovery selected two contexts. Inspection reads the published
snapshot without a source case, harness or observation database.

The command checks the saved discovery evidence. It does not rebuild the removal groups from
the source case. Keep the original build and case for [continuation](#resume-an-interrupted-run).

## Check a private selection

At review or after confirmation, export the selected member's removals and paragraph edits from
the private snapshot. Replace `RUN_ID` with the alternatives run ID. This example uses the Python
interpreter from `uv tool install`. For another installation, use the Python executable from the
environment containing your CLI.

```bash
"$(uv tool dir)/ithrl/bin/python" -I - \
  ithrl-compare-demo/case/results/RUN_ID.json ithrl-compare-demo/member-1.json <<'PY'
import os
import sys
from pathlib import Path

from ithrl.alternatives.results import load_alternatives_result

os.umask(0o077)
result = load_alternatives_result(Path(sys.argv[1]))
candidate = result.state.members[0].candidate
selection = candidate.model_dump_json(include={"removed_context_ids", "mutation"})
with Path(sys.argv[2]).open("x", encoding="utf-8") as output:
    output.write(selection)
PY
```

For a second selected member, use `members[1]` and a new filename such as `member-2.json`.

Match `removed_context_ids` to the `id` values in `CASE/context.jsonl`. For any paragraph
removal in `mutation.edits`, match the field and section IDs to
[`ithrl inspect sections CASE --format json`](selections.md#select-records-and-text).
Follow the source references privately to check whether the removed material changes the task.

## Use a selected alternative for ablation

To test whether a selected context can lose another group, use the
[exported selection](#check-a-private-selection) with `--selection`. Keep the complete
`mutation` to preserve paragraph edits. `prepare ablate --result` accepts a reduction directory.

Follow the [ablation walkthrough](ablation.md#prepare-a-local-plan) with the same case and
`source-profile.json`. Skip its example selection and pass
`--selection ithrl-compare-demo/member-1.json`. Use a new plan directory and observation store.
Ablation treats the selection as unconfirmed and collects fresh observations.

Member 1 in the bundled example keeps `A`, `B`, `C` and the fixed input `G`. It has **three**
neighbors. With the walkthrough's settings, the run takes 104 attempts and returns
`unresolved` (exit code 4). Removing `B` leaves both target inputs, so the test cannot
establish that every remaining group was necessary.

## Configure the investigation and budget

Use `--profile` with a saved comparison profile. If you use a
[preflight receipt](comparison.md#choose-the-execution-input), supply both `--preflight` and
the exact resolved `--experiment` file, even when it matches the case default.

Set the statistics and limits explicitly. To reuse the walkthrough settings, save the following
TOML in a private file with mode `0600` and pass `--settings SETTINGS`.

```toml
margin = 0.2
alpha = 0.05
original_samples = 20
candidate_samples = 20
seed = 1
freshness_seconds = 3600
max_proposals = 32
screens_per_branch = 4

[limits]
max_provider_calls = 0
max_wall_time_seconds = 1000
inter_attempt_delay_seconds = 0
```

Explicit options override the corresponding TOML values. The attempt timeout comes from the
saved execution plan.

Preparation builds a list of eligible removal groups in source order. If several records would
remove the same group, only the first represents it in the search. A group is excluded if removing
it would touch protected or immutable records, the fixed input, the latest native user message or a
frozen paragraph edit. In Codex, the latest user-role message can follow the original question.
Check that a selected context still asks the intended question. In Copilot, an assistant message and
all its tool calls and results form one group, so a result that triggers the next turn keeps its
entire group fixed.

If no group remains, check whether you can omit the background selection or choose a case with
more removable context. Many overlapping groups can also exhaust the dependency traversal limit
because preparation visits shared records for each group. In that case, use a smaller case.
Both checks run before any model request.

Discovery examines at most 32 proposals, including invalid and duplicate ones. If the runner cannot
reconstruct a proposal, it counts toward this limit without a model request. Each of the two search
branches can run up to four screens with three observations per arm. To lower either ceiling, set
`max_proposals` or `screens_per_branch` in TOML. The search can miss smaller contexts that preserve
the behavior. Testing minimality requires [ablation](ablation.md).

Let `s` be the screen limit per branch, `O` the original confirmation count and `C` the candidate
confirmation count. The conservative attempt ceiling covers initial calibration, both search
branches and, for each of two possible members, calibration and fresh confirmation.

```text
3 + 12*s + 2*(6 + O + C)
```

The example reserves **143 attempts** with `s = 4` and `O = C = 20`. The
[shared limits](recovery.md#budget-a-staged-run) cover review time, pacing and the confirmation
window for both members. Preparation also reserves space for each proposal and its effective
removals, including proposals rejected before sampling. If the evidence would exceed the
snapshot limits, lower `max_proposals` to narrow discovery while keeping the confirmation
sample counts unchanged.

### Freeze an optional paragraph background

`--selection SELECTION` accepts a private `ContextSelection` containing one source-bound
paragraph-removal edit and no whole-record removals. Obtain eligible fields and section IDs with
`ithrl inspect sections CASE`; the [selection guide](selections.md#select-records-and-text)
describes the descriptor. The edit stays fixed on every discovered and selected candidate.
Discovery cannot remove its edited record. The reference always remains the full, unedited
original, so preservation concerns the combined paragraph and whole-record intervention.

Saved reduced contexts, arbitrary text appends, tool output span edits and repair grading are
outside this workflow. You must test preservation with fresh observations for each selection.

## Interpret preservation

Calibration requires at least two matches among three valid observations in each applicable arm.
Discovery starts with three observations of the original. Once discovery selects the contexts,
each gets three fresh observations of the original and three of the candidate. Only fresh
confirmation observations enter the final confidence bounds.

For member `j`, preservation concerns `p(candidate_j) - p(original_j) >= -margin`. The method uses
one-sided exact Clopper–Pearson bounds with tail error `alpha / (2 * 2)` for each candidate lower
and original upper bound. A member confirms when their difference is at least `-margin`.
The maximum family size stays two even when one member is selected; unused error allocation is
not reassigned.

Within each arm, the method assumes independent, stationary valid Bernoulli attempts.
Confirmation must be independent of discovery. The error allocation controls the risk of
falsely confirming preservation for any selected member, even when the two results are
correlated. Operational errors can leave the run incomplete. They never count as nonmatches.
Observations from a known mismatched model do not count toward the sample.

Check [each member's result](results.md#inspect-alternative-contexts) after confirmation.
One confirmed member gives you one reproducer. Two give you structural alternatives.
The evidence cannot establish semantic diversity, historical cause, minimality or preservation
after combining their removals.

The
[design and sensitivity study](research/alternatives-and-interactions.md#preservation-sensitivity)
explains the cost and power limits. Choose the margin and sample counts before exploration; do not
relax them after seeing confirmation.

## Resume an interrupted run

[Check the phase and saved files](recovery.md#continue-a-staged-run) before resuming.

```bash
ithrl alternatives resume ithrl-compare-demo/case/.runs/RUN_ID --format json
```

After selection, `resume` continues calibration or confirmation with the same contexts and sample
counts. Discovery cannot restart. The run directory contains
`alternatives-state.json` and the state of each comparison.
