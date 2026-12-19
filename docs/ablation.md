# Test single-removal ablations

Use `ithrl ablate` to test whether a smaller context preserves a behavior and whether removing
any one more eligible group breaks that preservation. Each comparison uses the full original
as its reference. To test just one removal you already have in mind, use
[`ithrl prepare compare`](comparison.md#prepare-a-declared-removal).

Install `ithrl[ablation]` or `ithrl[all]`. Preparation and result publication require Linux
with atomic no-replace rename support.

The walkthrough runs without a provider. Native single-removal ablation remains unqualified
on Codex and Copilot. The [qualification study](research/explanation-qualification.md)
reports controlled native runs and the limits of ordinary-session evidence.

## Choose the candidate and removal domain

Supply a comparison profile for the same case through `--profile`. Choose one candidate source:

- Use `--selection SELECTION` for a private `ContextSelection` JSON file. The selection can be
  unconfirmed.
- Use `--result RESULT` for a saved deterministic or sampled reduction directory. The report
  records earlier preservation and target or profile compatibility. Earlier observations give
  no credit toward this run.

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

Preparation requires one to eight distinct neighbors. It refuses an unchanged neighbor,
unsupported reconstruction or a family outside that range. Dropping neighbors to fit would
change the claim.

Check that the candidate still contains the question you want to test. For example, if a Codex
rollout includes a later user-role message before a tool result, the later message and the
triggering result stay fixed. The earlier question may still be removable.

You can keep one supported paragraph removal fixed across the candidate and its neighbors.
The investigation varies whole records only. It excludes appends, tool output spans, multiple
edits and patch grading.

A successful result establishes minimality within this removal domain. It cannot tell you
which record within a group mattered or whether a smaller context exists elsewhere.

## Prepare a local plan

Use the [bundled case and configuration](comparison.md#try-without-a-provider) to
[export the example profile](comparison.md#export-the-example-profile). Skip comparison
collection. If you already exported the profile, reuse the case, empty protected workspace
and `source-profile.json` in `ithrl-compare-demo/`.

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

Prepare the complete family:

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

The plan has two effective neighbors: remove `A` or remove `C`. The fixed input `G` is excluded.
Preparation writes `ablation-plan/profile.json` in a new private directory and shows the
candidate, neighbor count, statistical settings and conservative whole-family budget. It starts no
harness, looks up no authentication, opens no observation store and collects no observations. Its
status is `structurally-prepared; native-admission-unchecked`.

Check the recorded facts and limits without creating a run:

```bash
ithrl ablate calibrate ithrl-compare-demo/ablation-plan --dry-run --format json
```

These settings demonstrate a deterministic fixture with a large contrast. They are not sample-size,
margin, timeout or provider-budget defaults for ordinary investigations.

## Calibrate, review and confirm

Choose a fresh private observation store outside the case, plan directory and protected
workspace. Keep it at the same path for the rest of the run.

1. Calibrate every frozen original/context pair:

    ```bash
    ithrl ablate calibrate ithrl-compare-demo/ablation-plan \
      --observation-store ithrl-compare-demo/ablation-observations.sqlite --format json
    ```

    Every arm needs three eligible observations. Each original arm and the selected candidate
    need at least two matches. A neighbor may have zero matches. Successful calibration stops
    at `phase: review` and reports `run_id`. Calibration contributes no final samples.

2. Replace `RUN_ID` below with that identifier and inspect the whole family:

    ```bash
    ithrl inspect ablate ithrl-compare-demo/case/.runs/RUN_ID --format json
    ```

    Review the candidate and neighbor identities, every root mapping and exclusion, calibration
    counts, preservation margin, alpha, final sample targets and conservative charges. In this
    example the original and selected candidate always match, while both neighbors have three
    eligible nonmatches. Review changes no candidate, target, neighborhood or setting.

3. If the run is at `phase: review` and you accept the evidence, start fresh confirmation:

    ```bash
    ithrl ablate confirm ithrl-compare-demo/case/.runs/RUN_ID --format json
    ```

    Confirmation uses the complete frozen family; each comparison gets its own fresh original
    observations. The example uses 18 calibration and 60 confirmation
    observations, for 78 attempts with zero provider calls and no executed actions. It completes
    with `status: minimality-confirmed` and `confirmed: true`.

4. Inspect the published private snapshot:

    ```bash
    ithrl inspect ablate ithrl-compare-demo/case/results/RUN_ID.json --format json
    ```

    Inspection needs neither a harness nor the observation database. The report uses root digests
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

Native calibration, confirmation and active resume require `--acknowledge-model-execution` within
separately approved limits. A saved profile or preparation command grants no execution authority.
Returned actions remain observations and must be denied.

## Configure the investigation and budget

Statistical settings and resource ceilings have no implicit values. Use explicit options as above,
or put reusable values in a private mode-`0600` TOML file and pass `--settings SETTINGS`. Its
top-level keys are `margin`, `alpha`, `original_samples`, `candidate_samples`, `neighbor_samples`,
`seed` and `freshness_seconds`; the `[limits]` table contains `max_provider_calls`,
`max_wall_time_seconds` and optional `inter_attempt_delay_seconds`. Explicit options override TOML
values. The attempt timeout comes from the recorded execution plan. Pacing defaults to zero and
applies globally across children; future pauses count toward time admission and freshness.

For `k` distinct neighbors, the complete family reserves:

```text
6 * (k + 1) calibration attempts
+ original_samples + candidate_samples
+ k * (original_samples + neighbor_samples) final attempts
```

Provider calls use the recorded per-attempt ceiling; runner time includes the cleanup allowance.
The wall budget covers the whole family, including time waiting for calibration review. All final
observations share one confirmation opening time and freshness deadline. Preparation refuses
insufficient calls, elapsed time, freshness, evidence capacity or mathematically unattainable
sample/margin settings. Attainability is not a power guarantee; consult the
[design and cost study](research/single-removal-minimality.md#complete-phase-costs-and-ordinary-usefulness)
before choosing a native budget.

## Interpret the conjunction

The preservation child compares candidate `C` with fresh original `O0`. Every neighbor `Nj` is
compared with a separate fresh original `Oj`. Let `L` and `U` be one-sided exact Clopper–Pearson
endpoints, each with tail error `alpha/2`. The complete claim passes only when:

- Candidate preservation: `L(C) - U(O0) >= -margin`.
- Every neighbor's non-preservation: `U(Nj) - L(Oj) < -margin`.

The weak preservation inequality and strict neighbor inequality are intentional. The
intersection–union rule controls a false complete minimality claim at the declared alpha; displayed
component bounds are marginal diagnostics, not a simultaneous confidence region or standalone
confirmed findings. The method assumes independent stationary valid Bernoulli attempts under the
frozen target and profile. Fresh originals and elapsed-time limits do not establish stationarity.

Only a complete, archived, eligible family within its clocks can release bounds and gates.
`confirmed: null` means inference is unavailable. A complete family with any failed numerical gate
has `confirmed: false` and remains `unresolved`; it does not establish that a neighbor preserves or
that the candidate is nonminimal. Operational errors stay outside behavioral denominators and keep
their conservative charges. No replacement attempts are reserved.

The workflow evaluates its frozen executable target. The separate
[semantic ablation study](measurements.md#retained-context-semantic-ablation) judged saved answers
with a research-side procedure; it adds no production semantic target and supplies no minimality
samples. Match the target to the debugging question before collecting evidence.

## Resume and keep evidence private

Continue an interrupted phase through its canonical run directory:

```bash
ithrl ablate resume ithrl-compare-demo/case/.runs/RUN_ID --format json
```

Resume preserves the candidate, complete neighborhood, source, target, profile, budgets and clocks.
At `review`, resume reports existing evidence without native setup or store recovery; only
`confirm` opens final collection. An unresolved
dispatch blocks new work instead of being redispatched. Completed confirmation is never repeated.
Changed source, execution or implementation identities require a new experiment with the old
evidence and charges retained. Never prune a failed neighbor, substitute a candidate or append
samples to obtain a passing conjunction.

Keep the canonical run, recorded database and any interrupted SQLite rollback journal. Active
continuation validates the bound database before recovery; it cannot initialize an empty store or
supply missing observations. Completed and stopped runs, dry runs and inspection do not recover
the database. A hot store without a bound run cannot be recovered by this workflow: preserve its
database and journal, then use a new private store for a separately authorized new experiment.

If evidence is saved but interpretation fails, the command returns durable charges when they can
be resolved; otherwise accounting stays explicitly unknown. A reporting error is not proof that no
provider request occurred. The private snapshot supports offline inspection but cannot replace
canonical state or grant execution authority. Share reviewed summaries rather than raw evidence.
