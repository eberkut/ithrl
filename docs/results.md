---
description: Interpret confirmation, search coverage and uncertainty across ithrl experiments. Check which saved files contain private data.
---

# Results and privacy

Start with the saved report for your workflow. Check which context was tested, whether
confirmation finished and how much work the run completed. Inspection makes no provider calls.
Review [what the files contain](#data-and-privacy) before sharing any output.

<!-- Preserve bookmarks to sections moved into separate guides. -->
<!-- rumdl-disable MD033 -->

- Inspect <span id="inspect-recorded-compaction"></span> <span id="read-the-comparison"></span>
    <span id="limits-and-private-detail"></span>[recorded compaction](inspection.md#inspect-recorded-compaction),
    <span id="inspect-tool-output"></span>[tool output](inspection.md#inspect-tool-output) or
    <span id="inspect-retained-context"></span>
    <span id="interpret-retained-units-and-trials"></span>
    <span id="interpret-plan-and-policy-evidence"></span>
    <span id="display-private-content"></span>[retained context](inspection.md#inspect-retained-context).
- Check
    <span id="budgets-and-resume"></span>[budgets and resume rules](recovery.md#budgets-and-resume),
    <span id="budget-a-staged-run"></span>[budget a staged run](recovery.md#budget-a-staged-run) or
    <span id="continue-a-staged-run"></span>[continue a staged run](recovery.md#continue-a-staged-run).
- Estimate costs from <span id="estimate-token-costs"></span>
    <span id="price-recorded-observations"></span>[recorded observations](costs.md#price-recorded-observations)
    or
    <span id="estimate-a-hypothetical-scenario"></span>[hypothetical counts](costs.md#estimate-a-hypothetical-scenario).
    Check <span id="read-coverage-and-rates"></span> <span id="check-token-counts"></span>
    <span id="check-pricing-assumptions"></span>[coverage and rates](costs.md#read-coverage-and-rates)
    or <span id="use-custom-rates"></span>[supply custom rates](costs.md#use-custom-rates).

<!-- rumdl-enable MD033 -->

## Saved files

| Workflow | Where to start | What to check |
| --- | --- | --- |
| [Reduction](reduction.md) | `summary.json` in the printed result directory | [Deterministic](#deterministic-results) or [sampled](#sampled-results) confirmation and [retained context](inspection.md#inspect-retained-context) |
| [Fuzzing](fuzzing.md) | `summary.json` in the printed result directory | [Selected change and fresh confirmation](#fuzz-results) |
| [Comparison](comparison.md) | The reported `result_path` | [Both contexts, direction and effect bound](#inspect-a-context-comparison) |
| [Alternatives](alternatives.md) | `ithrl inspect alternatives RUN` | [Selected members and preservation bounds](#inspect-alternative-contexts) |
| [Interaction](interactions.md) | `ithrl inspect interaction RUN` | [All four cells and the directional bound](#inspect-a-declared-interaction) |
| [Ablation](ablation.md) | `ithrl inspect ablate RUN` | [The candidate and complete removal domain](#inspect-single-removal-ablations) |

For the last three workflows, `RUN` can be the canonical `CASE/.runs/RUN_ID` directory or the
private `CASE/results/RUN_ID.json` snapshot. Only the
[run directory](recovery.md#continue-a-staged-run) supports continuation.

Which files appear in a reduction result depends on the runner and the phases completed. Fuzzing and
comparison use different formats.

| File | Contents |
| --- | --- |
| `summary.json` | Outcome, phase results, context counts, usage and continuation |
| `retained-context.jsonl` | Retained edit-graph nodes in source order, including source references; sampled section edits are recorded separately in `result.json` |
| `request.json` | Original or reduced request when exact-request materialization is available |
| `checkpoint.json` | Deterministic search checkpoint |
| `result.json` | Sampled candidate selection, search checkpoint and confirmation evidence |
| `cli-session.json` | Frozen sampled session inputs, private paths and identity-bound original-plan metadata |
| `sampling/sampling-state.json` | Sampled run state and observation references |

Other files record the experiment, execution plan and provenance. Native reconstruction may have
no `request.json`; inspect retained nodes with their source case and recorded reconstruction method.
Preserve JSON and SQLite state unchanged for validation and resume.

## Deterministic results

The [bundled example](getting-started.md) uses the
deterministic local runner. A `search-1-minimal` result means every valid single-group removal from
the final context was tested and none preserved the behavior under the recorded runner, settings and
budget. Removing several groups together might still preserve the behavior. Other solutions may
exist, and the result does not explain what caused the original decision. Use `--dry-run` to
validate a plan, `--calibrate-only` to test only the original context and `--format json` for one
stdout object with progress on stderr; the [CLI reference](cli.md#ithrl-shrink) lists their
arguments.

## Sampled results

A sampled reduction tests whether the selected context preserves the behavior within the margin you
chose. With a margin of 20 percentage points, the match probability can fall from 90% to 70% and
still satisfy that definition of preservation. The observed rates alone cannot establish
preservation. Confirmation accounts for sampling uncertainty.

For confirmation, compare the bounds on the difference in match probability (candidate minus
original) with the threshold. In this example the threshold is −20 percentage points.

| Result | Interpretation |
| --- | --- |
| `confirmed-preserving` | The lower confidence bound meets or exceeds the threshold. |
| `loses` | Even the upper bound falls below that threshold. |
| `inconclusive` | Complete confirmation leaves both possibilities open. |
| `incomplete`, `refused` or `not-run` | There is no confirmation verdict. Inspect the stop reason before attempting [recovery](recovery.md). |
| `search-incomplete` with `confirmed-preserving` | The selected context passed confirmation, but the search stopped early. Further reductions may be possible. |

Check the actual removals and usage. The original context itself can pass confirmation if the
search selected no smaller context.

Search screens candidates against observations of the original. Once ithrl selects a candidate,
confirmation compares it with the full original using fresh observations for both. Even if
a comparison limit stops search, confirmation can proceed when the run stops safely and enough
budget remains. Report both outcomes. Confirmation applies only to the selected candidate.
It cannot establish minimality, causality or a confidence guarantee across the whole search.

Match rates exclude operational errors. Inference assumes independent valid observations and
stationarity within comparisons. Check reliability separately from the behavioral result.

### Paragraph removal

Section-search results separate structural reduction from behavior:

| Evidence | Interpretation |
| --- | --- |
| Coarse candidate and stop reason, coarse/fine comparison counts, fine coverage | Work completed before final selection. |
| Selected one-field mutation and `additional_removed_utf8_bytes` | Editable text removed from the frozen coarse candidate, excluding whole-record deletions and envelope changes. |
| `additional_reduction_result` | `criterion-met`, `below-threshold`, `no-retained-fields` or `not-assessed`, independently of the behavioral verdict. |

With `require_criterion_for_confirmation` enabled, an unmet byte criterion stops the run before
selection and confirmation. Without that gate, confirmation can pass below the criterion; the
workload's additional-reduction requirement still fails. Debugging value also requires separate
interpretation.

Both search stages can be incomplete at final selection. `search-reduced` requires complete coarse
and fine coverage when fine search is configured; `coarse_final_sweep_complete` describes only the
whole-record sweep. The fresh holdout cannot reopen either stage or select a different edit.

### Failed attempts

By default, replacing a preparation, startup or transport failure requires evidence that no
provider work started, state protection and cleanup checks passed, and a trusted verifier
established independence from the potential behavioral outcome. Under this policy
(`independent-safe-preaccept-only`), an error label or digest alone cannot establish independence.
Without both safety and independence evidence, the block is ineligible. The failure never
counts as a behavioral nonmatch.

With `safe-provider-overload`, a verified structured overload can qualify for a fresh attempt.
The runner must verify that there was no output, action execution was denied, protected state
remained unchanged and cleanup succeeded. The report retains failed observations, unknown
acceptance and the full conservative call charge. Inference applies to valid attempts under
prespecified validity rules and assumes independent, stationary attempts.

## Fuzz results

Fuzzing selects at most one text append for confirmation. It tests whether that change lowers the
match rate for the original target. Confirmation uses fresh, fixed samples. It combines exact
Clopper–Pearson bounds for the two arms using a union bound. The resulting lower bound on the
decrease must exceed the declared threshold. The summary reports the threshold, alpha, counts and
match rates for the original and the mutated context. Inference concerns valid observations under
independent, stationary attempts. The test cannot establish causality, global minimality or overall
execution reliability.

| Outcome | Meaning |
| --- | --- |
| `confirmed-change` | Fresh confirmation establishes a decrease greater than the configured threshold. |
| `no-candidate-found` | The bounded exploration selected no mutation for confirmation. |
| `inconclusive` | Calibration did not establish a measurable target, or complete eligible confirmation did not establish the declared decrease. |
| `incomplete` | Required work or eligible evidence was unavailable. |

Use the stop reason to distinguish calibration failure from inconclusive confirmation.
Confirmation remains `not-run` when calibration stops the campaign. Errors remain separate from
valid match/nonmatch counts.

Private fuzz results contain `summary.json`, `fuzz-session.json` and `sampling/sampling-state.json`,
including exact mutation payloads and configuration. The database stays at its frozen external
path. Normal output shows mutation type, byte count and digest without payload text. Fixed input
means what ithrl supplies; the harness may add context. Keep results and the database private.

For an interruption or a failure to save the result, follow the
[fuzzing recovery procedure](recovery.md#resume-a-fuzzing-campaign).

## Inspect a context comparison

Replace `RESULT` with the reported `result_path`. To verify both contexts against the source,
also replace `CASE` with the case directory. Neither command needs a harness, profile, original
workspace or observation store.

```bash
ithrl inspect comparison RESULT --format json
ithrl inspect comparison RESULT --case CASE --format json
```

Both forms validate the snapshot's identities, phase chronology and observation references. Adding
`--case` re-derives its source partitions and text edits, with `source_validation` set to
`verified`; otherwise that field is `not-requested`. The snapshot and case remain private. Default
output contains edit metadata and accounting without session text or model responses.

### Interpret the effect

The comparison uses two contexts from one source. For repair, subtract the reference match
rate from the candidate match rate. For degradation, subtract the candidate rate from the
reference rate.

| Outcome | Meaning |
| --- | --- |
| `confirmed-improvement` or `confirmed-degradation` | The lower bound in the chosen direction exceeds the declared minimum effect. |
| `inconclusive` | Complete confirmation did not meet that criterion. |
| `calibration-failed` | The run stopped before confirmation. |
| `incomplete` | Required eligible evidence was missing. |

Only fresh observations count toward confirmation. The report lists calibration separately.
Operational errors never count as behavioral nonmatches. Usage includes unsuccessful work,
with separate counts for [actual, possible and pending calls](recovery.md#budgets-and-resume).
Inference assumes independent, stationary valid outcomes under the eligibility policy chosen
in advance. The result applies to the complete change. It cannot establish that a component
was necessary, that the context was minimal, that two components interacted or that the change
explains the historical decision. See the [comparison guide](comparison.md) for configuration,
limits and continuation.

### Verify the recorded inputs

For a tool output text edit, `candidate_context.tool_output_text_edit` preserves its source-bound
selector and range. With `--case`, `candidate_context.tool_output_text_field` also reports original,
removed and retained codepoint and UTF-8 byte counts. To display the retained field privately:

```bash
ithrl inspect comparison RESULT --case CASE --show-text --max-text-bytes 4096
```

The preview reconstructs the retained text from the verified source and edit. It uses the same
escaped byte allowance as [tool output inspection](inspection.md#inspect-tool-output).
It cannot show exactly what the provider received. Both contexts may already omit some duplicate
records. The remaining records and the harness's framing still affect the comparison, and
the deleted information may appear elsewhere.

The report includes both context digests, removed IDs, text-edit metadata, sampling counts and
execution declarations. Recorded requested model and provider appear when their known values agree;
absent, conflicting or unsafe identifiers are omitted. Neither source validation nor the recorded
identities verify the current native environment. `harness_started` describes the current
invocation; offline inspection and completed-run resume do not start a harness.

### Interpret replacement attempts

With `safe-provider-transport`, eligible output-free transport failures, preventive timeouts and
structured overloads may consume frozen spare attempts while completed samples remain intact.
Replacement requires complete native-output capture, no requested actions, unchanged protected
state, enforced action denial and verified cleanup. Unknown acceptance retains the full conservative
call charge. The match rate estimates `P(match | valid)`; it does not include operational failures
as nonmatches. Read invalid counts and remaining spare capacity alongside the valid-sample target.
Strict and overload-only policies retain their own rules.

Safety and cleanup checks do not prove that failures are independent of behavior. A timeout can
select on response latency, which may relate to the answer. The conditional match rate therefore
does not establish the unconditional match probability or execution reliability.

## Inspect alternative contexts

Use `ithrl inspect alternatives RUN --format json` for a canonical alternative run directory,
or pass its private `CASE/results/RUN_ID.json` snapshot. `--member 1` and `--member 2` select fixed
members for display. Inspection reads the snapshot alone, without the case, observation
database or harness. The [alternative contexts guide](alternatives.md) uses the bundled example.
Native use has not been validated for ordinary sessions.

At `review`, check the calibration results and charges. The report shows counts, so
[check each private selection](alternatives.md#check-a-private-selection) against the original
task. Each selected context must pass calibration and finish fresh confirmation with eligible,
archived observations before the report shows any preservation bounds.

| Member `status` | `confirmed` | Interpretation |
| --- | --- | --- |
| `confirmed` | `true` | The member met the preservation criterion. |
| `unresolved` | `false` | The bound did not establish preservation. |
| `partial` | `null` | The member has recorded sampling blocks, but the complete set of comparisons cannot yet support a conclusion. |
| `unresolved` | `null` | The member has no recorded sampling blocks. |

A failed test does not establish a behavioral loss. Even two confirmed members provide no
evidence that combining their removals would preserve the behavior. To test further removals
from one member, [save its selection](alternatives.md#use-a-selected-alternative-for-ablation).

## Inspect a declared interaction

Use `ithrl inspect interaction RUN --format json` to see all four contexts. Inspection reads
the snapshot alone and does not verify its digests against the source case. Add `--cell 10` to
inspect the context that retains A without B. The two digits indicate whether A and B remain,
in that order. Filtering the report leaves the full interaction test unchanged.

Check all four match rates. When confirmation is complete and eligible, the estimate is
`J = p11 - p10 - p01 + p00`. For a negative claim, `directional_lower_bound` bounds `-J`.
For a positive claim, it bounds `J`. Compare that bound with the
[declared threshold](interactions.md#interpret-the-interaction-bound).

If any cell lacks complete eligible confirmation, `confirmed: null` withholds the estimate and
bound. A complete result with `confirmed: false` leaves the declared effect unresolved.
It cannot establish that the components act independently.

## Inspect single-removal ablations

Use `ithrl inspect ablate RUN --format json` for the canonical run directory or its private
`CASE/results/RUN_ID.json` snapshot. Inspection validates the removal domain against the containing
source case without a harness or observation database. For a copied snapshot elsewhere, supply
`--case CASE`. The [ablation guide](ablation.md) uses the bundled example.
Native use has not been validated for ordinary sessions.

The report includes the frozen candidate, every effective neighbor, root digests and aliases,
exclusions, calibration and final counts, historical selection status and conservative charges.
`selection_profile_compatible` describes the earlier result's compatibility with the current
profile; it does not supply fresh preservation evidence. Raw context IDs and source content stay
in the private profile and snapshot.

`minimality-confirmed` means the candidate preserves the behavior relative to the full original
and every eligible neighbor falls below that same preservation criterion. Each comparison uses
fresh original observations.

- `confirmed: null` withholds the bounds when evidence is incomplete, ineligible or late.
- `confirmed: false` leaves minimality unresolved. It does not tell you whether another removal
    preserves the behavior.

The individual bounds help explain the outcome. They provide no separate confirmation for each
removal and do not form a simultaneous confidence region.

The [research method](research/single-removal-minimality.md#fresh-confirmation-and-error-control)
defines the conjunctive error statement and its assumptions.

## Data and privacy

Cases can contain prompts, source code, command output, paths and credentials. Keep cases, traces,
observation stores and native output private. Never commit them or attach them to a public issue
without reviewing and sanitizing their contents.

Native traces can summarize ignored model telemetry with a byte count and digest. Behavioral
output, actions and usage evidence remain exact; a telemetry summary does not supply missing usage.

By default, observations are stored in the platform's standard user-data directory. Use
`--observation-store PATH` for a dedicated SQLite store inside a private directory. On POSIX
systems, ithrl refuses case files and directories with unexpected permissions.

Source evidence is snapshotted before native execution. The original session and workspace remain
protected; disposable candidate state is separate. Returned actions are observed and denied under
the current profiles.

Content digests detect inconsistent changes. Another process running as the same user can still
replace local files; ithrl assumes that has not happened. On POSIX, it checks ownership and write
permissions for source and case paths. A shared sticky parent is allowed only above a private
user-owned directory. On platforms without ownership checks, custom paths must stay inside the
active user profile.

## Research basis

The [feasibility study](research/feasibility.md#research-basis) explains the original research
motivations and source papers. [Reduction design](research/reduction-design.md),
[context fuzzing](research/context-fuzzing.md) and
[comparative debugging](research/comparative-debugging.md) describe the statistical methods,
measured usefulness and limits behind the result claims.
