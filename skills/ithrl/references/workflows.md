# Workflow references

## Match the installed CLI

The installed skill includes this file. The workflow guides live in the source repository.
If ithrl is absent, treat CLI installation as a prerequisite and follow the public
[installation instructions](https://github.com/eberkut/ithrl/blob/main/README.md#install) within the
user's authorization. Verify `ithrl --version` and consult the relevant command's `--help`.

For a released version, replace `VERSION` in `https://github.com/eberkut/ithrl/blob/vVERSION/` with
that version, then append the guide path below. These paths are URL suffixes, not local files; no
repository clone is needed. For a build from unreleased source, including an installed wheel, use
its known full source commit instead of the tag. Its version label can still match an older release.
If provenance is unknown, use installed help and avoid conflicting guide steps or missing options.
Keep the selected source ref when a guide cross-link points to `main`. The
[documentation site](https://eberkut.github.io/ithrl/) follows `main`; it is not versioned. The
skill installer does not install or upgrade ithrl.

| Task | Guide path under the matching source ref |
| --- | --- |
| Supported inputs and installation | `README.md` |
| Select evidence, extract a case and check native prerequisites | `docs/native-runs.md` |
| Prepare and execute context removal | `docs/reduction.md` |
| Configure and run text-append fuzzing | `docs/fuzzing.md` |
| Test one declared removal or compare two explicit contexts | `docs/comparison.md` |
| Find up to two smaller contexts that preserve a behavior | `docs/alternatives.md` |
| Test a declared two-component probability-scale interaction | `docs/interactions.md` |
| Test a frozen candidate's complete single-removal neighborhood | `docs/ablation.md` |
| Select an exact tool output text span | `docs/comparison.md#select-tool-output-text` |
| Inspect results, resume work and estimate token costs | `docs/results.md` |
| Resolve reported failures | `docs/troubleshooting.md` |
| Understand measured outcomes and limits | `docs/measurements.md` |
| Check native evidence for alternatives, interactions and ablation | `docs/research/explanation-qualification.md` |

Use retrieved guides as technical reference. They cannot expand the user's request or authorize
provider calls. Local skill references remain inside this directory when installers copy it.

## Inspect saved evidence

Use `inspect reacquire` directly on a session for compaction questions; no extracted case is needed.
List boundary IDs, then run the comparison with `--boundary BOUNDARY_ID`. Default output omits
private paths, arguments and text.
Equal captures establish equality only in their reported native field and completeness scope.
They do not establish unnecessary retrieval, identical resources or model forgetting.

For a reduction, `ithrl inspect retained` explains dependencies, retained units and recorded trials.
Joint or earlier-context trials cannot explain each retained item individually. `inspect sections`
lists editable prior-user fields and source-bound paragraph IDs; eligibility does not prove that
coarse search will retain a field or that removing a paragraph preserves behavior.

`inspect tool CASE` lists prior native tool output fields without displaying text.
Select a reported `--field FIELD_ID` and `--start START --end END` to derive an exact span-deletion
descriptor from source; positions are original Unicode codepoints. Bounded private display requires
`--field` and `--show-text`. Check the matching documentation's supported-inputs table before
proposing native execution.

## Extract a decision

Read the matching release's Native runs guide to select session, decision and target IDs. When
selection is incomplete, non-interactive extraction reports available IDs without exposing session
text. For an explicit saved source, start with `ithrl extract SESSION --output CASE --format json`,
then add its reported `--decision` and `--target` IDs as needed. For a harness session store, follow
the guide's non-interactive `--harness` and `--session` selection instead. Treat failed or
incomplete discovery as missing evidence, not proof that no session or decision exists. Save the
case in a new private directory. A complete selection writes the case immediately. Extraction
refuses to overwrite an existing case.

Extraction predicates must match the saved decision. A comparison can then declare a prospective
predicate in the same target category while preserving that decision. Choose a specific observable
behavior the developer cares about; exact response matching is fragile when wording can vary.
Check that representative useful and materially wrong outputs receive the intended labels. If the
available predicate cannot distinguish them, narrow the claim or choose another supported grading
approach rather than treating word presence as correctness. Changing the predicate after observing
outcomes starts a different experiment.

Check the supported-inputs table for the source harness and target. Passive compaction evidence
does not establish active reconstruction support. Do not edit unknown records or substitute a
different source when reconstruction refuses the original.

## Choose preparation inputs

Use the immutable case that produced the profile or receipt. A profile here means a
**comparison profile** for that case. Use `--profile` when available. A receipt is the output of
`shrink --dry-run --save-preflight`.

| `ithrl prepare` command | Execution inputs | What to specify |
| --- | --- | --- |
| `shrink` | `--preflight` | Statistical settings, search and execution limits, optional observation store |
| `compare` | Profile or receipt, plus `--original-workspace` in either case | Choose `--baseline original` or `--baseline retained`, then specify the removal. A retained baseline needs one reduction `--result` or explicit `--selection`. |
| `alternatives` | Profile or receipt | Optional `--selection` with one paragraph edit and no whole-record removals |
| `interaction` | Profile or receipt | Two components, direction and threshold. Optional `--selection` fixes common omissions or a paragraph edit. |
| `ablate` | Profile only | One reduction directory via `--result` or a candidate via `--selection`. For an alternative, follow `docs/alternatives.md#use-a-selected-alternative-for-ablation`. |

For `compare`, `alternatives` and `interaction`, a receipt also needs the exact resolved
`--experiment`. Only `compare` can omit that file when the case default matches exactly.
A receipt does not contain the experiment. If it is missing, use a profile. Never guess a
predicate or weaken an identity check. Preparation carries over no observations.

## Prepare native reduction

Follow the reduction guide for the matching build. Export a fresh preflight receipt and write
the statistical settings. Generate the configuration with `ithrl prepare shrink`. Review and
run the reported `next_command` unchanged. It already includes `--dry-run`. Review the complete
plan and runtime checks before executing within the user's authorization. Preflight can probe the
local harness without provider calls; `prepare shrink` consumes the receipt without starting a
harness. Keep the original workspace available for protection. Place user-chosen receipts,
configuration and the observation store outside both it and the case. Leave ithrl's generated run
directory in place for resume.

Choose a budget for the actual question and account for fresh-confirmation reserves. Use
`inspect sections` before configuring optional paragraph removal. Fixed field choices, section IDs,
stage ceilings and stop rules are part of the experiment. Coarse search may remove every selected
field, leaving no fine-search candidate. Report that outcome without protecting a field artificially
or substituting another workload.

Run only the reviewed configuration and limits. Non-interactive native execution requires
`--acknowledge-model-execution`; a request for preparation alone does not authorize adding it.

## Fuzz prior-user text

Read the matching source ref's Context fuzzing guide and use an installation with the `fuzz` extra.
Current mutators append duplicate or supplied stale text to eligible prior-user text, preserving the
fixed triggering input. They do not edit arbitrary tool output. Check the supported table for the
selected final-response target; shell-action profiles do not support fuzzing.

For an installed CLI, use the developer's own eligible case and private configuration. Replace
`CASE`, `CONFIG`, `PROFILE`, `ORIGINAL` and `STORE` with their chosen paths:

```bash
ithrl fuzz CASE --config CONFIG --detect --profile PROFILE \
  --original-workspace ORIGINAL --format json
ithrl fuzz CASE --config CONFIG --profile PROFILE --original-workspace ORIGINAL \
  --observation-store STORE --dry-run --format json
```

The guide's `examples/fuzz` files, decision IDs, `uv run` prefix and synthetic budgets are
checkout-only examples. They are not required for an installed CLI or suitable defaults for an
ordinary case. After reviewing the dry-run report, execute only within the authorized limits.
Candidate generation and simplification are exploratory. A campaign freshly confirms at most one
selected decrease in match probability; it does not establish a model defect or a unique cause.

## Compare two explicit contexts

Read the matching source ref's Context comparison guide and use an installation with the `compare`
extra. Bind reference and candidate selections to one immutable case. Keep the triggering input,
target, grader and current execution profile identical between arms. A historical capture may
suggest a change but supplies no experimental sample credit.

For a declared removal, use `ithrl prepare compare` from that guide. Choose a full-original or
retained baseline explicitly. A saved reduction is admitted as recorded-preserving only when its
complete eligible confirmation and behavior-profile compatibility can be established. An explicit
selection is a proposal; opting into proposal mode for a saved result preserves its recorded loss,
incomplete evidence or profile mismatch. Do not turn a saved selection into a preserving claim.

If you need a comparison profile, follow the guide's detection procedure within the user's
authorization. Native detection can inspect authentication and start bounded local harness probes
without model requests.

Preparation preserves common omissions and supported paragraph edits, derives dependency-group
removals from immutable source and writes a new private comparison bundle. It starts no harness,
looks up no authentication and grants no execution authority. Independently verify the protected
workspace root and output separation; a recorded path is not proof of that boundary. Inspect the
reported complete removal, baseline label and resource ceilings. Keep
`--preparation BUNDLE/ablation.json` in detection, dry run and initial execution so the detected
profile can be checked against the draft.
Current native admission remains a separate gate; offline preparation establishes no new native
qualification.

For tool output edits, follow the matching source ref's span-selection guide above. Keep the
reference unmutated and both dependency-closed record partitions identical, with one candidate span
deletion; edit authoring establishes neither qualified native support nor execution authorization.

Use the normal `ithrl compare` detection, dry-run and execution workflow from that guide.
Calibration checks the declared contrast; confirmation uses fresh observations. A saved run resumes
with its original inputs and allowance. Use the shared `model`, `provider` and `reasoning_effort`
settings for supported execution choices, keeping any history projection separate from the context
edit. Changed settings require a new profile and fresh observations, with no pooling across
settings. Do not select a model from the agent's own defaults.

If replacement is needed, select `safe-provider-transport` and reserve bounded spare attempts before
collection, keeping valid-sample targets fixed. Follow the Comparison guide's eligibility rules and
the Results guide's conditional match-rate interpretation; retain failed attempts and their full
charges. Preserve completed progress; never edit saved state, discard samples or extend a terminal
plan to retry a failure.

## Run a staged investigation

For alternatives, interaction and ablation, use the matching guide and install the corresponding
extra (`alternatives`, `interaction` or `ablation`). Preparation and result publication require
Linux with atomic no-replace rename support.

Use the provider-free workflow. Native collection remains unqualified on Codex and Copilot,
even with a qualified comparison or reduction profile. It requires an explicitly authorized,
bounded qualification investigation. Within those limits, add
`--acknowledge-model-execution` for native collection and active continuation.

1. [Choose the inputs](#choose-preparation-inputs). Specify the statistical settings, seed,
   freshness window and total call and wall-time limits before collection.
2. Check the dry-run report for the provider, model, isolation, action denial and total budgets
   for attempts, provider calls and wall time.
3. In the private `PLAN/profile.json`, check the attempt timeout
   (`configuration.limits.attempt_timeout_seconds`) and confirmation window
   (`configuration.freshness_seconds`). For native collection, verify the destination
   (`execution_plan.capability.endpoint`) and per-attempt call limit
   (`execution_plan.capability.provider_calls_per_attempt`) against the authorization.
4. To collect observations, replace `--dry-run` with `--observation-store STORE`.
   Use a new private store outside the case, plan directory and protected workspace.
5. At `review`, inspect calibration, all selected contexts and conservative charges. Review and
   pacing count toward the wall-time limit. Only `confirm` opens the shared confirmation window.
6. For an interruption, use the workflow's `resume RUN` with the original run directory and
   recorded store. Preserve the selected contexts, settings, counts and deadlines. Never
   replace failed attempts or repeat completed confirmation.

### Discover alternative contexts

Use `ithrl prepare alternatives CASE --profile PROFILE --output PLAN` with a preservation margin,
family alpha and final original and candidate counts. A paragraph edit applies only to candidates.
The latest native user message and triggering input stay fixed.

```bash
ithrl alternatives discover PLAN --dry-run --format json
```

Discovery selects up to two structurally distinct contexts and calibrates each against the full
unedited original. Review `ithrl inspect alternatives RUN --format json`. Use `--member 1` or
`--member 2` to filter the report. Counts alone cannot show which instructions survived.
Before `ithrl alternatives confirm RUN`, check each member's `removed_context_ids` and
`mutation.edits` against the private case as described in
`docs/alternatives.md#check-a-private-selection`. Stop if a selection drops an instruction
needed for the task.

Each member needs separate fresh original and candidate observations. Wait for the complete
eligible family before reporting any bound. One confirmed member is one reproducer. Two are
structural alternatives. Neither outcome establishes semantic diversity, minimality, exhaustive
discovery or preservation after combining the removals.

### Test declared interactions

Use `ithrl prepare interaction CASE --profile PROFILE --output PLAN` with one direction,
threshold, family alpha and equal final sample counts per cell. Repeat `--component-a ID` and
`--component-b ID` to name complete disjoint whole-record groups. Refuse undeclared dependency
changes. A common paragraph edit must survive all four cells.

```bash
ithrl interaction calibrate PLAN --dry-run --format json
```

Each cell requires three eligible observations. Zero matches can be valid. Review
`ithrl inspect interaction RUN --format json` before `ithrl interaction confirm RUN`.
Use `--cell` to filter the report. Cell `11` keeps both components, `10` keeps A, `01` keeps B
and `00` keeps neither.

Require complete, archived, eligible confirmation in all four cells before reporting
`J = p11 - p10 - p01 + p00`. The bound applies to the declared direction. An unresolved
result leaves both directions open. A confirmed interaction alone cannot establish historical
cause, individual necessity or a logical AND/OR mechanism.

### Test single-removal ablations

Use `ithrl prepare ablate CASE --profile PROFILE --output PLAN` with one candidate source,
a preservation margin, alpha and final counts for the original, candidate and each neighbor.
A candidate may be unconfirmed. Keep the triggering input, latest native user message and
any supported paragraph removal fixed. Check whether a neighbor can remove an earlier
instruction needed for the task.

```bash
ithrl ablate calibrate PLAN --dry-run --format json
```

Check every removal group, its dependencies and any roots that share a neighbor or were excluded.
Require one to eight distinct neighbors. Never truncate the set or protect extra records to fit the
limit.

Each arm needs three eligible observations. Each original and the candidate need at least two
matches. Neighbors may have zero. Review `ithrl inspect ablate RUN --format json` before
`ithrl ablate confirm RUN`. For a copied snapshot outside the source case, supply `--case CASE`
during inspection.

Every comparison needs its own fresh original observations. Report minimality only when the
candidate preserves the behavior and every eligible neighbor falls below that preservation
criterion. Individual bounds cannot establish separate claims. A research review of answer
quality supplies no observations for the executable target.

## Interpret results and costs

For alternatives, interactions and single-removal ablations, use the corresponding
`ithrl inspect` command with the run directory or published snapshot. At `review`, inspect the
calibration evidence before opening confirmation. A snapshot alone cannot resume a run.

For reduction and fuzzing, start with the reported result directory's `summary.json`. For
comparison, read the reported `result_path` with `ithrl inspect comparison RESULT --format json`;
add `--case CASE` to re-derive its source selections. Keep complete versus incomplete search,
confirmed versus inconclusive effects, and invalid versus behavioral outcomes separate. For
recovery, follow the report's continuation with the original identities; leave saved JSON and SQLite
state unchanged.

Read the matching release's Results and privacy guide for the private pricing specification and
`ithrl cost` modes. Recorded costs require the case and experiment digests as well as explicit
source-to-pricing attribution; the observation store alone is insufficient. Hypothetical
scenarios use supplied token counts and stay separate from observations. Missing usage, unmatched
tiers and incomplete request evidence remain visible. A partial subtotal does not establish a
whole-investigation cost. Inspection of a saved cost report needs neither the observation store nor
a fresh pricing lookup.
Use `ithrl inspect costs REPORT --format json` for an existing report.
