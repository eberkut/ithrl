---
description: Check provider calls, time limits and pending attempts before resuming an interrupted ithrl experiment.
---

# Budgets and recovery

After an interruption, keep the run directory and observation store at their original paths.
Check the last report for the stop reason, remaining budget and next action before sending
more requests. A new invocation from the case starts a separate experiment.

| Workflow | How to continue |
| --- | --- |
| [Sampled reduction](#resume-a-sampled-reduction) | Use the reported continuation command with the saved run or result directory. |
| [Fuzzing](#resume-a-fuzzing-campaign) | Check the saved campaign with `--resume --dry-run` before continuing. |
| [Comparison](comparison.md#results-and-resume) | Resume from the original run directory with the original limits. |
| [Alternatives, interaction or ablation](#continue-a-staged-run) | Inspect the phase to decide whether to resume, review or stop. |

Review the provider, destination, model, [safety controls](native-runs.md#native-prerequisites)
and remaining limits before continuing any native experiment. Authorize provider requests
only within those limits. Use `--acknowledge-model-execution` for non-interactive native runs.
In a terminal, `shrink` can also prompt for confirmation.

## Budgets and resume

The report distinguishes three kinds of provider calls:

| Calls | How they affect the budget |
| --- | --- |
| Actual | The runner knows these requests started. A completed attempt costs its known calls. |
| Additional possible | The runner cannot rule out these requests. A failed attempt where provider work started retains the full per-attempt allowance. |
| Pending | An attempt was reserved before dispatch. It stays charged until ithrl can reconcile the reservation with an observation. |

On resume, ithrl checks for recorded observations before starting another sampling block.
It never repeats an unresolved dispatch or completed confirmation. Follow the continuation
command in the report if one is available. Otherwise, check `next_action` and preserve the
evidence. Only sampled reduction allows increases to supported administrative limits. Fuzzing
and comparison keep their original limits.

The per-attempt cap (`max_provider_calls_per_attempt`) is part of the
[saved plan](reduction.md#3-generate-and-inspect-the-complete-plan-and-budget).
A single turn can require multiple requests even with retries disabled. If the run stops with
`provider-call-limit`, inspect the recorded usage. The error counts as a budget stop and
provides no evidence of behavioral loss. There is no automatic retry or continuation command.
Changing the per-attempt cap requires a new run.

For sampled `shrink`, `--inter-attempt-delay SECONDS` defaults to zero, persists across resume and
consumes the overall wall-time allowance. Fuzzing and comparison set this delay in their
configuration. A run also stops when its evidence becomes stale or its safety
requirements cannot be verified. Retain the failed evidence.

### Check token usage

One valid observation can include several physical requests. Sum the tokens from all contributing
requests and include every valid observation when comparing averages. If any observation in one
arm has unknown input usage, the mean for that arm is unavailable. Averaging only known
observations changes the sample. Cached input tokens are already included in the total.

Copilot permits one inference request per attempt and blocks continuation after denial. Token
reporting depends on the available native evidence. Zero known tokens alongside attempts with
missing usage does not mean zero token use. See [token cost estimates](costs.md) for how
partial usage affects pricing.

### Check calibration after an interruption

An interrupt during the last calibration sample stops `shrink` and `fuzz` before search. Both
commands check the observation store for samples recorded before the interruption. Neither
offers to resume if the baseline is `not-measurable` or `inconclusive`, or if calibration
exhausted its attempts before collecting enough valid samples.

## Resume a sampled reduction

Use `ithrl shrink` with `--resume` and the saved run or result directory. Reusing only the
observation database starts a new run and budget. Follow the reported command to retain the original
case, workspace, observation store and statistical plan.

On resume, `shrink` reconciles any recorded observation for a pending dispatch. It can classify
a complete search block after its freshness window closes if every observation was recorded
within that window and the run still has time. Further attempts must meet their own freshness
and budget requirements.

## Resume a fuzzing campaign

Replace `RUN_OR_RESULT` with the saved run or result directory. Check the campaign without
starting a harness:

```bash
ithrl fuzz RUN_OR_RESULT --resume --dry-run
```

The preview checks the calibration sequence and whether the remaining block fits its freshness
window and budget, including pauses and any confirmation reserve. It preserves verified terminal
outcomes. If SQLite needs recovery, the run and observation store disagree on calibration samples,
or a [candidate refusal](fuzzing.md#resume-an-interrupted-campaign) needs verification by the native
runner, the preview stops without changing the saved evidence.

| Report | Next action |
| --- | --- |
| `reconciliation-required` | SQLite recorded an attempt before the run file was updated. The reservation stays charged. Resume to attach the observation without repeating the attempt. |
| `unresolved-dispatch` | The observation is missing. Resume is blocked. Preserve the evidence. |
| `clock-precedes-progress` | Check the system clock. Wait until it reaches the timestamp of the last observation and any configured pause has elapsed. Resume only if the unfinished block still fits the original freshness window and budget. |
| `result-publication-failed` (exit 70) | The report retains known usage and the run path. Resolve the storage problem, then resume from `run_state_path` to save a new receipt. |

For the local example, remove `--dry-run` to continue. For a native campaign, use the following
command only after reviewing the preview and authorizing the remaining requests:

```bash
ithrl fuzz RUN_OR_RESULT --resume --acknowledge-model-execution
```

The run keeps its configuration, source, profile, store, limits and accounting. It rechecks
native identity and retains the final selection, completed observations and confirmation.

## Budget a staged run

For alternatives, interaction and ablation, set limits for the entire run. Include every cell
in an interaction. For alternatives and ablation, budget for fresh observations of the original
in each comparison.

| Limit | What counts |
| --- | --- |
| Provider calls | Each attempt reserves the per-attempt limit from the saved profile or receipt. |
| Wall-time limit | Allow for all attempts, cleanup, pauses and time spent reviewing calibration. |
| Confirmation window | All confirmation observations must finish within one window of at most 24 hours, starting when confirmation opens. |

`--inter-attempt-delay` sets the pause in seconds between attempts across the run. It defaults
to zero. Include pauses during confirmation in both time limits. Neither limit resets on resume.

Use a new private observation store outside the case, plan directory and protected workspace.
Keep it at the same path throughout the run.

## Continue a staged run

For alternatives, interaction and ablation, inspect the run's `phase` and charges first.
Keep the entire `CASE/.runs/RUN_ID` directory and the original private observation store at
their recorded paths. Keep any SQLite rollback journal with the database.

| Phase | Next action |
| --- | --- |
| Interrupted during initial calibration, discovery, calibration or confirmation | Use the workflow's `resume` command with the run directory. |
| `review` | Check calibration and the selected contexts. Only `confirm` starts fresh confirmation. |
| `stopped` | Inspect the reason and preserve the evidence. The run is closed. |
| `complete` | Read the conclusion. Completion alone does not mean the test passed. |

Resuming preserves the [original limits](#budget-a-staged-run) and never repeats an unresolved
dispatch or completed confirmation. Active native continuation requires separate authorization
and `--acknowledge-model-execution`.

Keep profiles and snapshots private. They can contain source paths, execution settings, edit
details and observations. Share only reviewed summaries. If state is missing or continuation
fails, follow the [recovery guidance](troubleshooting.md#alternatives-interaction-and-ablation-runs)
before starting another run.
