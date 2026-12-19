# Workflow references

## Match the installed CLI

The installed skill carries this reference file, not a copy of the repository's `docs` directory.
If ithrl is absent, treat CLI installation as a prerequisite and follow the public
[installation instructions](https://github.com/eberkut/ithrl/blob/main/README.md#install) within the
user's authorization. Verify `ithrl --version` and consult the relevant command's `--help`.

For a released version, replace
`VERSION` in `https://github.com/eberkut/ithrl/blob/vVERSION/` with that version, then append the
guide path below. These paths are URL suffixes, not local files; no repository clone is needed.
For a build from unreleased source, including an installed wheel, use its known full source commit
instead of the tag. Its version label can still match an older release. If provenance is unknown,
use installed help and avoid conflicting guide steps or missing options. Keep the selected source
ref when a guide cross-link points to `main`. The
[documentation site](https://eberkut.github.io/ithrl/) follows `main`; it is not versioned.
The skill installer does not install or upgrade ithrl.

| Task | Guide path under the matching source ref |
| --- | --- |
| Supported inputs and installation | `README.md` |
| Select evidence, extract a case and check native prerequisites | `docs/native-runs.md` |
| Prepare and execute context removal | `docs/reduction.md` |
| Configure and run text-append fuzzing | `docs/fuzzing.md` |
| Prepare an ablation or compare two explicit contexts | `docs/comparison.md` |
| Discover and confirm a bounded family of preserving contexts | `docs/alternatives.md` |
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

For a reduction, `inspect retained` explains dependencies, retained units and recorded trials.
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
case in a new private directory; extraction refuses overwrite.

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

## Prepare native reduction

Read the matching release's Native reduction guide in order: export a fresh preflight receipt, write
statistical settings, generate the configuration with `ithrl prepare shrink`, then run its
`next_command` with `--dry-run`. Inspect the resulting complete plan and runtime checks before
executing an acknowledged continuation within the user's authorization. Preflight can probe the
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

Prefer an existing comparison profile for execution facts: it embeds the exact resolved experiment
and imports no observations. If one is unavailable, follow the guide's normal profile-detection
procedure within the user's authorization; native detection may inspect authentication and start
bounded local harness probes without model requests. Use a receipt only with its already-saved
exact resolved experiment. A fresh `shrink --dry-run --save-preflight` exports the receipt, not that
experiment; the case default or original input file may differ after native resolution. If the
exact experiment is unavailable, use the profile route rather than reconstructing missing target
settings or weakening identity checks.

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

## Discover alternative contexts

Read the matching source ref's Alternative contexts guide and install the `alternatives` extra.
Native alternatives remain unqualified. Prepare and inspect within the user's scope; native
collection requires an explicitly authorized bounded qualification investigation. Existing qualified
reduction or comparison profiles do not qualify this workflow. Preparation and result publication
require Linux with atomic no-replace rename support.

Prepare with `ithrl prepare alternatives CASE --profile PROFILE --output PLAN`, supplying the
guide's explicit margin, family alpha, original/candidate sample counts, seed, freshness and
complete-family call/time ceilings. A receipt requires its already-saved exact resolved
experiment. Preparation imports execution facts, not prior selections or sample credit. Optional
`--selection` accepts only a frozen paragraph edit; the reference remains the full unedited
original. Check that the selected contexts still contain the task. The latest user message
and trigger stay fixed, but earlier instructions can be removable. Keep the plan private.

Inspect `ithrl alternatives discover PLAN --dry-run --format json` before execution. Successful
`discover PLAN --observation-store STORE` uses a private store outside the case, plan directory and
protected workspace, such as a private sibling of the plan. It freezes up to two structurally
incomparable contexts, calibrates them and stops at
`review`. Inspect the canonical run with `ithrl inspect alternatives RUN --format json`, review
calibration and conservative charges, then invoke `ithrl alternatives confirm RUN` only within
existing authorization. Each member requires its own fresh original and candidate observations;
there is no baseline sharing or partial-family promotion. `resume RUN` continues an interrupted
phase and does not open confirmation at review. Keep selected contexts, sampling counts, margin,
alpha, budgets and source identities unchanged.

Use `inspect alternatives RUN --member 1` or `--member 2` for a fixed selected slot. A complete
unconfirmed bound is unresolved, not demonstrated loss. One confirmed member is one reproducer;
two confirmed members are structural alternatives. Neither establishes semantic diversity,
minimality, exhaustive discovery or preservation of their combined removals.

## Test declared interactions

Read the matching source ref's Declared interactions guide and install the `interaction` extra.
Native interactions remain unqualified. Prepare and inspect within the user's scope; native
collection requires an explicitly authorized bounded qualification investigation. Existing reduction
or comparison qualification does not qualify this workflow. Preparation and result publication
require Linux with atomic no-replace rename support.

Use `ithrl prepare interaction CASE --profile PROFILE --output PLAN`, with repeated
`--component-a ID` and `--component-b ID` options naming complete disjoint whole-record groups.
Coordinates indicate retained components: `11` keeps both, `10` keeps A, `01` keeps B and `00`
keeps neither. Refuse undeclared dependency changes even if the four contexts differ. Optional
`--selection` supplies common omissions and a frozen supported paragraph removal; its edited node
must survive all cells. Profiles supply execution facts, not historical samples or preservation.

Freeze one direction, threshold, family alpha, equal per-cell final sample count, seed, freshness
and complete call/time ceilings before calibration. Review
`ithrl interaction calibrate PLAN --dry-run --format json`, then run calibration only within
authorization, with a private observation store outside protected inputs. Three eligible
observations per cell are required; zero matches can be valid. Inspect all cells with
`ithrl inspect interaction RUN --format json` at `review`. Only `ithrl interaction confirm RUN`
opens final collection. `resume RUN` preserves the phase and never opens that gate at review.

Final cells share one confirmation clock; review time and global pacing consume the family budget.
Do not renew a deadline, change the declared groups or replace failed attempts. Require complete,
archived, eligible final observations in all four cells before reporting an interaction bound.
`--cell 11`, `10`, `01` or `00` filters inspection only. The reported estimate is always
`J=p11-p10-p01+p00`; the lower bound concerns the frozen direction of J. An unresolved result
establishes neither no interaction nor its opposite, and a confirmed contrast alone does not
identify a historical cause, individual necessity or a logical AND/OR mechanism.

## Test single-removal ablations

Read the matching source ref's Ablation guide and install the `ablation` extra. Native ablations
remain unqualified. Prepare and inspect within the user's scope; native collection requires an
explicitly authorized bounded qualification investigation. Preparing and publishing results requires
Linux with atomic no-replace rename support.

1. Prepare with `ithrl prepare ablate CASE --profile PROFILE --output PLAN`, supplying exactly one
   candidate source: `--selection SELECTION` or `--result RESULT`. Supply explicit margin, family
   alpha, original/candidate/neighbor final counts, seed, freshness and complete call/time ceilings;
   preparation freezes them. A source-bound unconfirmed selection is admissible. Earlier
   preservation and profile compatibility are provenance, not new sample credit; the recorded
   comparison profile supplies execution facts. Keep the triggering input and latest native user
   message unchanged. Check whether the task depends on an earlier message that a neighbor
   could remove. At most one paragraph removal can stay fixed. The target is the frozen executable
   behavior; research-side semantic judgments supply neither a production target nor fresh
   minimality samples.
2. Check the prepared neighborhood and dry run before calibration. Preparation derives every
   eligible whole-record removal and its dependency closure, deduplicates reconstructed inputs and
   retains all root aliases and exclusions. Require one to eight distinct neighbors; do not
   truncate a larger domain or protect extra records to obtain a smaller test. Inspect the frozen
   settings and conservative budget with `ithrl ablate calibrate PLAN --dry-run --format json`.
3. Run `ithrl ablate calibrate PLAN --observation-store STORE --format json` only within existing
   authorization. Use a private store outside the case, plan directory and protected workspace.
   Native collection requires `--acknowledge-model-execution` and the separately approved
   qualification limits. Every arm needs three eligible observations; every original and the
   selected candidate need at least two matches, while neighbors may have zero. Successful
   calibration stops at `review` without final sample credit.
4. Inspect the complete family with `ithrl inspect ablate RUN --format json`. Review the candidate,
   neighbors, all aliases and exclusions, calibration counts and conservative charges before
   confirmation. A copied snapshot outside its source case requires `--case CASE` to validate the
   complete removal domain.
5. Open fresh confirmation with `ithrl ablate confirm RUN --format json` only within authorization;
   native execution requires the acknowledgement flag. Every pair gets separate fresh original
   observations under one elapsed clock and one whole-family confirmation deadline. Do not change
   the candidate, drop a failed neighbor, replace attempts or renew clocks. Continue interruptions
   with `ithrl ablate resume RUN --format json`; active native continuation requires the
   acknowledgement flag. Resume preserves the phase and never opens confirmation at review or
   repeats completed confirmation.

Report the minimality conjunction only after the complete archived eligible family passes candidate
preservation and every neighbor's strict non-preservation. Partial, ineligible or late families
release no bounds or gates; marginal diagnostics cannot become independently confirmed findings.
Use the main skill's result contract and the matched guide to interpret unresolved outcomes and
the claim's limits. Keep raw IDs, source content and private snapshots out of shared summaries.

## Interpret results and costs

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
