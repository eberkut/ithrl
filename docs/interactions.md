# Test a declared context interaction

`ithrl interaction` tests whether two declared context components interact on the probability scale
for a fixed behavior. It compares four contexts from one immutable case and reports a prespecified
directional bound. It does not search for components or identify a historical cause.

Install `ithrl[interaction]` or `ithrl[all]`. The workflow has provider-free validation only.
Native Codex and Copilot interaction investigations remain unqualified; their existing reduction
and comparison qualification does not qualify this workflow. Preparing and publishing results
requires Linux with atomic no-replace rename support.

## Declare the four contexts

Choose complete whole-record groups `A` and `B`, plus a common background `G`. Coordinates indicate
which components remain:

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

Every cell keeps the same target, triggering input, source evidence, execution projection, policy,
model and attempt limits. Optional common omissions and one supported paragraph-removal edit stay
fixed in every cell. Each edited record must survive all four contexts. Protected, frozen or fixed
input cannot become a component. Runtime admission also requires four distinct reconstructed inputs;
structural preparation alone does not establish native delivery.

## Prepare a local plan

Create the case and private `comparison.toml` from the
[provider-free comparison setup](comparison.md#try-without-a-provider), then follow its
[fake profile export](comparison.md#prepare-a-declared-removal). Skip comparison collection and
ablation preparation; this walkthrough needs only `ithrl-compare-demo/case`, the empty protected
`ithrl-compare-demo/original` directory and private `ithrl-compare-demo/source-profile.json`.
The profile supplies execution facts, not observations or context selections.

The bundled fake runner matches when both earlier inputs `A` and `C` remain. Declare those records
as components A and B:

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
component sizes, four cell identities and counts, statistical settings and conservative whole-family
costs. Preparation starts no harness, looks up no authentication, opens no observation store and
collects no observations. Its status is `structurally-prepared; native-admission-unchecked`.

Check the saved facts and limits without creating a run:

```bash
ithrl interaction calibrate ithrl-compare-demo/interaction-plan --dry-run --format json
```

These settings demonstrate a large deterministic contrast. They are not sample-size, timeout or
provider-budget defaults for ordinary investigations.

## Calibrate, review and confirm

1. Calibrate all four frozen cells:

    ```bash
    ithrl interaction calibrate ithrl-compare-demo/interaction-plan \
      --observation-store ithrl-compare-demo/interaction-observations.sqlite --format json
    ```

    Use a fresh private store outside the case, plan directory and protected workspace. Successful
    calibration collects three eligible observations per cell and stops at `phase: review`.
    Zero target matches can pass: calibration requires safe, eligible measurements, with no rate
    ordering. It contributes no final samples. The report supplies `run_id`.

2. Replace `RUN_ID` below with that identifier and inspect the saved evidence:

    ```bash
    ithrl inspect interaction ithrl-compare-demo/case/.runs/RUN_ID --format json
    ```

    Review all four cell identities, retained and removed counts, calibration outcomes, frozen
    direction and threshold, budgets and conservative charges. In this example only `11` matches;
    the other three cells each have three valid nonmatches. Review does not change the declared
    components, predicate, statistical settings or sample targets.

3. Open fresh confirmation explicitly:

    ```bash
    ithrl interaction confirm ithrl-compare-demo/case/.runs/RUN_ID --format json
    ```

    All final plans commit before the first final dispatch. Each cell receives exactly twenty
    fresh eligible observations; no calibration or historical observation is reused. The fake
    example completes with `estimate: 1.0`, `confirmed: true`, zero provider calls and no executed
    actions. Inspect the bound as well as the estimate.

4. Inspect one cell or the complete private snapshot:

    ```bash
    ithrl inspect interaction ithrl-compare-demo/case/.runs/RUN_ID --cell 10 --format json
    ithrl inspect interaction ithrl-compare-demo/case/results/RUN_ID.json --format json
    ```

    Cell views use fixed labels `11`, `10`, `01` and `00`. Inspection reads the published snapshot
    without a harness or observation database. Filtering a view does not change the family verdict.
    The report keeps the common-omission count and background edit type in every cell view, without
    exposing source text or context IDs. Native materialization digests are marked
    `recorded-unverified`: offline source validation checks the declared selections but does not
    reconstruct the native inputs. Case-assisted validation can re-derive exact-request digests.

Native calibration, confirmation and active resume require `--acknowledge-model-execution` within
separately approved limits. A saved profile or a preparation command grants no execution authority.
Returned actions are observed and denied. Native usefulness and actual four-cell delivery require
the integrated
[qualification gate](https://github.com/eberkut/ithrl/issues/103).

## Configure the investigation and budget

Prefer a private comparison profile through `--profile`. Alternatively, pass
`--preflight RECEIPT --experiment EXPERIMENT` only when the exact resolved experiment associated
with the receipt was already saved. The
[receipt requirements](comparison.md#prepare-a-declared-removal) also apply here. Neither source
supplies historical sample credit.

Statistics and resource ceilings have no implicit values. Pass explicit options as above, or use
`--settings SETTINGS` with a mode-`0600` private TOML file:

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

Explicit options override corresponding TOML values. `samples` is the same fixed final target in
each cell. The attempt timeout comes from the recorded execution plan and cannot change through
these settings. `--inter-attempt-delay` defaults to zero and applies globally across all cells;
future pauses count toward time admission and freshness.

With `n` final observations per cell, the complete plan reserves `12 + 4*n` attempts: twelve for
calibration and `n` for each of four final cells. Forty per cell therefore reserves 172 attempts.
Provider calls use the recorded per-attempt ceiling; runner time includes the cleanup allowance. The
wall budget covers the whole family, including time spent waiting for calibration review. All final
observations share one confirmation opening time and freshness deadline, at most 24 hours.
Resume never renews the wall allowance or freshness window.

Preparation refuses mathematically unattainable sample/threshold settings, insufficient call or
time ceilings, insufficient whole-family freshness and excessive private-evidence capacity.
Attainability does not establish useful power. The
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

The selection is a structural input, not a confirmed preserving reproducer. It supplies no samples.
Component variation supports whole-record groups only; paragraph search, text appends, arbitrary
spans, tool output span edits, automatic component search and repair grading are outside this
workflow.

## Interpret the interaction bound

Let `p11`, `p10`, `p01` and `p00` be the target's match probabilities in the four fixed contexts.
The reported estimate concerns `J = p11 - p10 - p01 + p00`, a departure from additivity on the
probability scale. Freeze one direction and threshold `theta` before calibration. Let `Lij` and
`Uij` be the lower and upper one-sided exact Clopper–Pearson endpoints for cell `ij`, each with
tail error `alpha/4`:

- Positive: confirm only when `L11 + L00 - U10 - U01 > theta`.
- Negative: confirm only when `L10 + L01 - U11 - U00 > theta`.

The reported `directional_lower_bound` bounds `J` for a positive claim and `-J` for a negative
claim; `estimate` always reports `J`. The family allocation controls a false declared directional
claim under independent, stationary valid Bernoulli attempts within each cell. Freshness and fixed
collection order do not establish those assumptions. Final observations must also be independent of
data used to choose the components. Do not choose the sign or threshold from final outcomes.

Every cell must have complete, archived, eligible confirmation before any interaction estimate,
bound or verdict is released. `confirmed: null` means that family inference is unavailable.
`confirmed: false` with a bound means the declared direction was not established; neither result
establishes no interaction or the opposite direction. Operational errors stay outside behavioral
denominators and retain their conservative charges. There are no spare attempts or automatic
failure replacements. Known reported-model mismatches receive no sample credit.

A significant bundle effect with nonsignificant singleton effects is not an interaction test. Even a
confirmed `J` does not identify a historical cause, individual necessity, a minimal context or a
logical AND/OR mechanism. Use all four cell rates and the original debugging question when
interpreting a retention decision. The
[accepted method](research/alternatives-and-interactions.md#probability-scale-estimand) contains
independent counterexamples and the statistical rationale.

## Resume and keep evidence private

Continue an interrupted phase through its canonical run directory:

```bash
ithrl interaction resume ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Resume preserves the frozen components, background, settings, store and clocks. At `review`, it
leaves confirmation unopened; only `confirm` opens that gate. An unresolved dispatch blocks new
work instead of being redispatched. Completed confirmation is never repeated. Changed source,
execution or implementation identities require a new experiment, with the old evidence and
charges retained. The implementation identity includes measurement normalization and target
evaluation, so continuation cannot combine observations scored by different implementations.

If execution evidence is saved but result interpretation fails, the command returns the run ID
and durable charges when they can be resolved. Otherwise accounting is explicitly unknown. Inspect
the private run before attempting further execution; a reporting failure does not establish that
no provider request occurred.

Keep the same private database file and any
[interrupted SQLite rollback journal](https://sqlite.org/lockingv3.html#hot_journals).
Active continuation verifies the recorded database identity and private layout before recovery; it
cannot initialize an empty database or supply missing observation evidence. Native continuation
still requires acknowledgment. Completed and stopped runs, preparation, dry run and inspection
perform no database recovery.

A hot store without a bound interaction run cannot be recovered by this workflow. Preserve the
database and journal; do not delete the journal or edit saved identities. Start calibration with
a new private store outside protected inputs. This is a new experiment and imports no sample credit
or combined error guarantee from the interrupted run.

Keep the complete canonical run directory and recorded store for continuation.
`CASE/results/RUN_ID.json` is the private snapshot for offline inspection; it does not replace
the run state or store. Profiles and snapshots contain source paths, execution settings and edit
descriptors. Keep them private and share reviewed summaries rather than raw evidence.
