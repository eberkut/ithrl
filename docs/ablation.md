# Test single-removal ablations

`ithrl ablate` tests one frozen candidate and its complete eligible single-removal neighborhood. A
successful result confirms one conjunction: the candidate preserves a fixed behavior relative to the
full immutable original, and every eligible neighbor falls below that preservation criterion.

Install `ithrl[ablation]` or `ithrl[all]`. The workflow has provider-free validation only.
Native Codex and Copilot ablation investigations remain unqualified; existing reduction,
comparison or research-side semantic results do not qualify this workflow. Preparing and publishing
results requires Linux with atomic no-replace rename support.

## Choose the candidate and removal domain

Supply a recorded comparison profile for the same case through `--profile`, and exactly one
candidate source: `--selection SELECTION` for private `ContextSelection` JSON, or `--result RESULT`
for a saved deterministic or sampled reduction directory. Preparation re-derives the selection's
removals and supported frozen edit from source. A selection may be unconfirmed; recorded
preservation and target/profile compatibility remain historical facts, with no execution authority
or new sample credit.

Preparation examines the retained source in order and derives the complete eligible neighborhood:

- Each retained mutable, unprotected whole-record node is a removal root. Removing a prerequisite
  also removes its dependants, so one root may remove several records.
- A closure reaching protected or immutable material, the fixed decision input, or a frozen
  paragraph-removal edit is excluded and reported. The candidate itself must retain the fixed input
  without editing it.
- Roots producing the same reconstructed input share one neighbor slot. Every root-to-neighbor
  alias remains recorded; a matching removal set alone is not sufficient for deduplication.
- The plan requires one to eight distinct effective neighbors. Empty neighborhoods, unchanged
  neighbors, unsupported reconstruction and larger families refuse preparation; no subset is
  silently substituted.

One existing supported paragraph-removal edit may remain fixed in the candidate and every neighbor.
It is background, not a paragraph-removal neighborhood. Appends, tool output spans and multiple
edits are outside this initial workflow.

The initial profile uses a frozen behavioral predicate and refuses patch-graded experiments. Choose
the target before collecting evidence; the saved reduction's target cannot become a semantic grader
through preparation.

The claim concerns this declared domain. It establishes neither a globally smallest context nor
individual necessity of records removed together by dependency closure. Protected and excluded
material stays outside the tested domain.

## Prepare a local plan

This walkthrough uses the bundled fake runner. Prepare a case, a private comparison configuration
and an empty protected workspace to export the execution profile; no comparison collection is
needed.

1. Create a new private directory and extract the example case:

    ```bash
    mkdir -m 700 ithrl-compare-demo
    ithrl extract --example --output ithrl-compare-demo/case
    ```

2. Save the TOML block from the
   [provider-free comparison configuration](comparison.md#try-without-a-provider) as
   `ithrl-compare-demo/comparison.toml` with mode `0600`. This configuration supplies the fake
   runner's execution facts; its comparison selections and sample counts do not configure ablation.

3. Create the empty protected workspace and export the profile:

    ```bash
    mkdir -m 700 ithrl-compare-demo/original
    ithrl compare ithrl-compare-demo/case --config ithrl-compare-demo/comparison.toml \
      --original-workspace ithrl-compare-demo/original --detect-capabilities \
      --profile ithrl-compare-demo/source-profile.json
    ```

    The private `source-profile.json` supplies execution facts, not observations.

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

1. Calibrate every frozen original/context pair:

    ```bash
    ithrl ablate calibrate ithrl-compare-demo/ablation-plan \
      --observation-store ithrl-compare-demo/ablation-observations.sqlite --format json
    ```

    Use a fresh private store outside the case, plan directory and protected workspace. Every arm
    requires three eligible observations. Each original arm and the selected candidate require at
    least two matches. A neighbor may have zero matches. Successful calibration stops at
    `phase: review` and reports `run_id`; it contributes no final samples.

2. Replace `RUN_ID` below with that identifier and inspect the whole family:

    ```bash
    ithrl inspect ablate ithrl-compare-demo/case/.runs/RUN_ID --format json
    ```

    Review the candidate and neighbor identities, every root mapping and exclusion, calibration
    counts, preservation margin, alpha, final sample targets and conservative charges. In this
    example the original and selected candidate always match, while both neighbors have three
    eligible nonmatches. Review changes no candidate, target, neighborhood or setting.

3. Open fresh confirmation explicitly:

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

Native calibration, confirmation and active resume require `--acknowledge-model-execution` within
separately approved limits. A saved profile or preparation command grants no execution authority.
Returned actions remain observations and must be denied. Native usefulness, delivery and action
denial remain subject to the
[integrated qualification gate](https://github.com/eberkut/ithrl/issues/103).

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
