# Context ablation: baselines, preparation and qualification

Removing the same record can have different effects in the full session and in a reduced
context. A second record might supply the same clue in the original but be missing from the
reduced context. The choice of baseline therefore determines which question the experiment
answers.

This [study](https://github.com/eberkut/ithrl/issues/61) concerns **one specified removal**.
Use [`ithrl prepare compare`](../comparison.md#prepare-a-declared-removal) to test its effect.
Testing whether *every* eligible removal breaks preservation is a separate
[single-removal minimality](single-removal-minimality.md) experiment.

| Question | Evidence |
| --- | --- |
| What does the comparison measure? | The [baseline](#two-baseline-questions) determines which evidence remains available in both contexts. A [retained selection](#retained-inputs-and-evidence-labels) can be an unconfirmed proposal. |
| What does preparation check? | The [offline workflow](#offline-preparation-contract) builds a pair without calling a model. The [rehearsal](#ordinary-case-preparation-rehearsal) tested both baselines on saved Codex and Copilot sessions. |
| What did the work cost? | [Offline timings](#measured-offline-preparation-cost) cover preparation. The [four-comparison budget](#historical-ordinary-investigation-proposal) was a proposal. See [native usage](explanation-qualification.md#native-costs-and-unresolved-usage) for actual calls. |
| Did removing evidence affect the answers? | The qualification study reports separate [Codex](explanation-qualification.md#ordinary-codex-investigations) and [Copilot](explanation-qualification.md#ordinary-copilot-investigations) investigations. |

## Two baseline questions

Let `O` be the immutable original, `R` one frozen retained selection, and `A` a declared removal.
Both arms keep the same fixed trigger, target/oracle/grader, execution profile and protected
environment. The reference is `B`; the candidate is `B` after the effective removal of `A`.

| Baseline | Reference | Candidate | Question |
| --- | --- | --- | --- |
| Full original | `O` | `O` with `A` removed | Does this removal degrade the target under the full captured context and declared reconstruction? |
| Retained context | `R` | `R` with `A` removed | Does this removal degrade the target conditional on the retained context and its existing edits? |

The directed estimand is `p(reference match | valid) - p(candidate match | valid)` under the frozen
execution and eligibility policy. Capture-time responses and earlier experiment observations
provide no new calibration or confirmation credit. A retrospective source can supply a prospective
hypothesis without establishing equivalence to the historical runtime or reasoning state.

A second copy of the clue in `O` can mask the effect of removing `A`. Conversely, `A` may be
useful only alongside a record missing from `R`. Failed calibration or inconclusive confirmation
leaves the effect unresolved. Even if only the retained-context comparison shows significant
degradation, the two effects may be similar. To test whether the effects differ, specify an
[interaction](alternatives-and-interactions.md#probability-scale-estimand).

### Removal units and protection

Use original source-bound identities, not display indices or a rewritten retained transcript.
Whole-record removal expands atomic groups and dependency closure: removing a prerequisite also
removes its dependants. Report the requested selectors, effective removed units, baseline's common
omissions and actual candidate partition separately. The effect concerns that complete change.

Protected/frozen nodes, the selected triggering input and opaque records remain protected by
existing graph, source-validation and native-admission rules. Unknown native content is not made
editable. If closure touches protected material, refuse instead of silently retaining part of the
request. Partial text edits retain their native envelope and existing field limits. A visible
removal does not establish absence of equivalent information from instructions, other carriers,
opaque state or model knowledge.

The same requested selector can have different effective closure in `O` and `R`. Either the
prospective study proves the effective component group is the same, or its report names both
complete operations without interpreting them as an identical isolated-component intervention.
An absent requested unit, an already removed section or an unchanged effective candidate is a
refusal, not a negative behavioral result.

## Retained inputs and evidence labels

Both baselines require the case and a [recorded execution input](#target-and-profile-compatibility).
The original baseline needs no saved reduction or selection. A retained baseline must differ from
`O`. Preparation reconstructs it from one of two inputs:

- **Saved reduction.** The default `recorded-preserving` mode requires a sampled reduction with
  complete, eligible preservation confirmation, no unresolved dispatch and a compatible behavior
  profile. Otherwise the operator must explicitly request proposal mode. The report retains any
  recorded loss, refusal, incomplete confirmation or profile mismatch.
- **Explicit selection.** A validated `ContextSelection` is always an unconfirmed proposal.
  It requires no earlier reduction.

Both modes require new calibration and confirmation observations for the comparison.

### Saved-result admission

The [result loader](https://github.com/eberkut/ithrl/blob/main/src/ithrl/results/inspection.py)
accepts complete, published result directories in the current deterministic (`kind="reduction"`)
or sampled (`kind="sampled"`) format. A complete directory can describe an interrupted experiment.
The loader checks private paths, size, structure and source identity. A live `.runs` directory,
checkpoint, nested `sampled-reduction-evidence` object or copy of `retained-context.jsonl` alone
lacks the required evidence.

| Saved evidence | Recorded-preserving mode | Explicit proposal mode |
| --- | --- | --- |
| Valid deterministic result with recorded `confirmed-preserving` and reproducible candidate | Refuse a native-preservation claim: current deterministic fake-runner facts do not match a native profile | Accept with its historical deterministic label and no new sample credit |
| Valid sampled result with complete eligible `confirmed-preserving` and compatible behavior profile | Accept as recorded sampled preservation, with its margin/counts/assumptions | Accept; retain those recorded conditions |
| Confirmed candidate from incomplete search | Accept if all preceding confirmation and compatibility checks pass; search completeness is separate | Accept; report incomplete search |
| Reconstructable selected candidate with confirmation `not-run`, `incomplete` or `inconclusive`, or interrupted/stopped search | Refuse the preserving label | Accept a frozen proposal; do not resume the old run |
| Valid selected candidate with recorded `loses` or failed confirmation | Refuse | Accept only as an explicitly contrary historical proposal |
| Generic failed/refused result with an independently valid candidate and a historical execution/inference refusal | Refuse | Accept only when the structural and safety checks below pass; disclose the refusal |
| Missing candidate/checkpoint, malformed/inconsistent evidence, source drift, unresolved identity/protection defect, unsafe path or grading configuration | Refuse | Refuse; proposal mode is not a validation bypass |
| Calibration-only, fuzz or comparison snapshot; raw retained JSONL; obsolete/unsupported format | Refuse as a saved reduction | Refuse as a saved reduction; it may inform a separately supplied explicit selection without imported claims |

For a deterministic result, the validated checkpoint identifies the retained records. For a
sampled result, `RetainedResult.selection` also includes the validated `selected_mutation`.
Using retained IDs alone would silently restore removed paragraphs. Preparation verifies the
candidate under its saved plan before transferring the selection to the new plan. A summary's
`status` is unverified. Only the validated snapshot establishes confirmation eligibility,
search completion and unresolved dispatches.

Preparation rejects graded experiments before resolving them. An explicit ungraded selection can
describe the same edits without importing grading or preservation claims. Preparation reads and
validates a bounded snapshot of the saved files and refuses concurrent changes. It never opens the
old observation store or modifies the run. An unresolved dispatch stays charged to that run.

### Target and profile compatibility

The [execution input](../comparison.md#choose-the-execution-input) identifies the exact
experiment and plan used to prepare the comparison.

- A `ComparisonProfile` contains both. It supplies no saved reduction, observations or
  preservation claim.
- A `NativePreparationReceipt` contains the resolved plan and oracle digest. The experiment must
    come from a separate file or the case default. The experiment digest, target and oracle must
    match the recorded input exactly. The default cannot recover a predicate supplied only in a
    custom experiment.

`shrink --dry-run --save-preflight` requires the predicate to match the captured response. A
prospective predicate that would reject that response requires a comparison profile. Preparation
refuses missing inputs without running detection.

Recorded-preserving admission compares behavior-relevant facts:

- Immutable case/source identity, fixed decision boundary and complete selected mutation.
- Target predicate, normalization and oracle configuration. Graded inputs are refused.
- Runner fingerprint and complete capability identity, including native protocol/runtime facts.
- Requested model, provider/destination, reasoning effort, replay/history projection and
  reconstruction/materialization method.
- Effective-policy declarations/binding and per-attempt resource limits.

Changing the statistical procedure changes the experiment and plan digests. A different run ID,
search order, schedule seed or total budget need not change the behavior being tested. The report
keeps the historical settings separate.

A deterministic snapshot stores the full plan. A sampled snapshot stores the earlier experiment
and `ExecutionPlanMetadata`, including a digest of the full plan. Preparation resolves the
earlier ungraded experiment offline with the recorded capability, runner fingerprint, policy and
per-attempt limits. The reconstructed plan's entire `inspection_metadata` must match the saved
metadata. Preparation compares the original and proposed targets and oracles separately.

If the behavior profiles differ or compatibility is unknown, the operator must request proposal mode
and use a new comparison identity. A matching receipt links the recorded inputs but cannot
authenticate historical execution or prove that policy was enforced. Matching model names also
cannot establish unchanged weights or stationarity.

## Offline preparation contract

The [preparation workflow](https://github.com/eberkut/ithrl/issues/98) builds the inputs for
one ungraded comparison. The [comparison engine](../architecture.md#explicit-context-comparison)
handles collection separately.

| Required input | Contract |
| --- | --- |
| Immutable case | Revalidate source, graph, decision and source identities |
| Recorded execution input | A validated `ComparisonProfile` or a `NativePreparationReceipt` with its exact experiment. Preserve the plan, capabilities, policy and limits. |
| Prospective experiment | Ungraded definition matching the recorded input's experiment/target/oracle bindings; case default only on exact match |
| Baseline | Original, supported published reduction plus mode, or explicit source-bound `ContextSelection` in proposal mode |
| Additional removal | Supported record/group, paragraph or single tool-output-span selectors, subject to composition rules |
| Statistical/administrative settings | Explicit direction/effect/alpha, counts/gates, eligibility, freshness, seed, call/time ceilings and pacing |
| Verified protected workspace root | Independently operator-supplied canonical root; never trust a recorded path alone |
| New output directory | Private destination outside case, verified workspace and input/control paths; no overwrite |

Preparation treats recorded paths and commands as data. It checks the independently supplied
workspace root and its ancestors without following links or reading workspace contents. A
conflicting recorded path or uncertain overlap with the output directory stops preparation.
Different path strings alone cannot rule out aliases.

The workflow checks the immutable original before either selection. It validates source and
graph identities, dependencies, protected records, supported operations and the shape of the
reconstructed input. An invalid original stops the experiment. Refusing a candidate says nothing
about how the model would respond to it.

`bind_comparison` checks both selections against the recorded plan without constructing a
native runner. Preparation rejects grading before any task lookup or runtime probe. It does not
read credentials, discover executables, open an observation database, start a harness or contact
the network. A receipt cannot recover private runtime settings from a fingerprint. The draft
therefore reports `structurally-prepared; native-admission-unchecked`. Current native preflight
still checks Codex's `tool_output_token_limit` or Copilot's prefix and policy.

### Recorded-input-to-comparison handoff

The comparison can have a different identity from the saved experiment. First, preparation checks
the case and experiment digests against the recorded plan. For a comparison profile, it also
verifies both saved selections against the source.

The CLI then projects the exact source experiment into a comparison. It keeps the target,
oracle and runner choices, leaves absent model, provider and reasoning overrides unset, removes
reduction and requires grading to be absent. The projected calibration specifies one observation,
one match and one attempt. The comparison configuration supplies the actual two-arm counts.
Preparation resolves this projection with the recorded facts and binds both selections to the
resulting plan. It reports resolved defaults separately so they cannot change the source identity.

On Linux, preparation publishes a new private directory (mode `0700`) with three files (mode
`0600`) using `renameat2(RENAME_NOREPLACE)`. The kernel, libc and destination filesystem must
support this operation. Existing outputs, symlinks and overlapping paths are refused. The
[interruption checks](#offline-composition-and-publication-checks) cover cleanup and retry.

| File | Contents |
| --- | --- |
| `comparison.toml` | Both selections and the explicit comparison settings |
| `experiment.toml` | Exact ungraded source experiment with its target and oracle |
| `ablation.json` | Case, file and plan identities, baseline provenance and compatibility, recorded confirmation status, requested and effective removals, selection digests, projected experiment digest, detection arguments, budgets and outstanding native checks |

The report omits original text, responses, credentials and the full private plan. Keep the bundle
private because paths and hashes can identify a case. Publication grants no execution authority.

Detection must preserve the recorded `--max-provider-calls-per-attempt`, timeouts, cleanup limits,
provider, model and reasoning choices. Preparation refuses a non-null `max_input_tokens` because
the comparison CLI cannot enforce it. Detection, dry run and initial execution use
`--preparation BUNDLE/ablation.json` to check the projected experiment, plan, selections,
workspace, data scope, endpoint, policy and limits against the draft. A mismatch requires a new
draft and review. Execution requires separate authorization. Resume uses the original run inputs.

### Composition and refusal rules

| Baseline and requested operation | Decision |
| --- | --- |
| No existing mutation; supported additional whole-record removal | Apply dependency closure to the union of existing and requested record removals; preserve every common omission |
| Existing paragraph removal; additional record removal leaves the edited node retained | Keep the exact paragraph mutation and close the new record removal |
| Additional record-removal closure deletes the baseline's edited node | Refuse to drop the earlier edit |
| Existing paragraph removal; remove further surviving sections of the same original field | Re-derive the catalog and union original section IDs in canonical source order; preserve original text/policy identities |
| Existing mutation; additional text edit targets another field or incompatible operation | Refuse the multi-edit composition |
| Unmutated baseline; one tool-output span removal | Accept only with unchanged dependency-closed record partitions and an unmutated reference, as required by the existing comparison contract |
| Baseline containing an append, tool-output span or unsupported mutation | Refuse to combine these edits or import a comparison snapshot as a reduction |
| Protected trigger, unsupported original, invalid selector/digest, absent unit, no-op or identical arms | Refuse before any observation or dispatch reservation |

Dropping an edited record would silently discard a prior change. Preparation keeps all earlier
omissions and edits fixed and refuses incompatible combinations. Discovering a field alone
cannot establish that a runner can deliver the edit for the selected target.

## Collection, claims and recovery

Each ablation is a new two-arm comparison, with its own observation store/session and final block.
Freeze its baseline, complete removal, target/profile, direction, thresholds, sample counts,
eligibility and budgets before collection. Calibrate both exact arms, durably select the pair,
then collect fresh fixed samples. Never append an ablation to a completed shrink/fuzz/compare run,
repeat a completed holdout, or use final results to select a new component. Historical observations
and provider-free controls supply no sample credit.

The current exact change method computes the positive/reference arm's one-sided Clopper–Pearson
lower bound minus the ablated arm's upper bound, allocating `alpha/2` to each arm. Confirm a
decrease only when that lower difference is **strictly greater** than the frozen minimum effect.
[SciPy documents the exact interval](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats._result_classes.BinomTestResult.proportion_ci.html);
[NIST describes exact binomial limits](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm).
This requires independent, stationary valid Bernoulli observations under the frozen validity rules.
Provider/model drift, outcome-dependent exclusions and dependent continuations can invalidate
those assumptions; matching configuration names do not establish them.

For one declared comparison, the operator supplies its alpha. If several effects may be claimed,
freeze the complete claim family and its allocation before any final observations. The proposal
allocated family `alpha=.05` equally over four contrasts: comparison `alpha=.0125`,
or `.00625` per arm bound. The union bound gives at least 95% simultaneous coverage under the
individual method's assumptions; it needs no independence between contrasts.
[NIST's Bonferroni guidance](https://www.itl.nist.gov/div898/handbook/prc/section4/prc473.htm)
describes finite prespecified contrasts. Independent held-out evidence protects against selection
feedback, subject to those assumptions; see
[Dwork et al.](https://proceedings.neurips.cc/paper_files/paper/2015/file/bad5f33780c42f2588878a9d07405083-Paper.pdf).

Operational errors, invalid/incomplete evidence and admission refusals remain distinct from valid
nonmatches. Calibration failure ends that contrast; incomplete or inconclusive confirmation leaves
the effect unestablished. None proves equivalence, irrelevance or historical necessity. Preserve
actual, additional possible, pending and charged requests, unknown usage and all failed work.

The [shared sampler](../architecture.md#collection-and-search-ownership) reserves whole blocks,
including confirmation, and reconciles dispatches without repeating unresolved attempts.
Resuming a completed comparison can recover a missing result but cannot collect new evidence.
The historical proposal grouped four separately budgeted runs under one study protocol. The
comparison engine does not coordinate these runs or share their original observations.

## Provider-free examples and numerical checks

The [offline study package](https://github.com/eberkut/ithrl/tree/main/research/ablation#reproduce)
contains the commands, parameters and reference results for the graph examples and exact
confirmation and budget calculations. It requires no native sessions or credentials.

The examples show how a second copy of a clue can mask a removal, why a group effect cannot
identify a single member and how to distinguish an unsupported edit or incomplete run from a valid
nonmatch or confirmed decrease.

The constructed examples cannot establish a statistical difference between baseline effects.
The table gives probabilities calculated by enumerating the possible sample counts under the
fixed-sample test. It uses no simulated or observed provider responses.

| Assumed independent stationary rates, reference / ablated | Confirmation probability | Calibration plus confirmation probability |
| --- | ---: | ---: |
| `.95 / .05` | `.9966304` | `.9822316` |
| `.90 / .10` | `.9009627` | `.8512151` |
| `.80 / .20` | `.2871492` | `.2305280` |
| `.70 / .30` | `.0240231` | `.0147659` |

Each contrast uses three calibration observations per arm (reference at least two matches,
candidate at most one), twenty fresh confirmation observations per arm, `alpha=.0125` and
minimum effect `.10`. At `20/20` versus `0/20`, the lower difference bound is `.5517580125`.
The plan is attainable but targets strong contrasts; it is poorly powered for many smaller true
effects above `.10`. Probabilities model only the automatic count gates with all attempts valid;
they exclude practical-review, delivery and safety gates. With no spare attempts, a modeled
independent 1% invalidity would multiply full 46-attempt completion by `.99^46`; real validity
can depend on arm/context, so this illustration is not a native completion forecast.

### Confirmation power and conservative cost

The provider-free frontier compares twenty, forty, sixty and eighty fresh valid observations per
arm using the same exact directed method, four-contrast alpha allocation, minimum effect `.10`
and three-per-arm calibration gates. These are alternative fixed designs to choose before
collection. They do not authorize sequential looks, post-result extension or additional claims.
The original twenty-per-arm proposal and its numerical record remain frozen.

The calculation reuses current per-count arm bounds to enumerate all 12,404 count pairs. It
checks the accepted/refused boundary in every row through the current inference function, checks
the extreme closed form, and independently inverts finite binomial tail sums to verify every
bound and count-pair decision. Accepted regions contain `30`, `238`, `682` and `1,375` pairs.
Exact joint binomial mass over each region gives the following conditional confirmation
probabilities; values are rounded here.

| Assumed reference / ablated rates | 20 per arm | 40 per arm | 60 per arm | 80 per arm |
| --- | ---: | ---: | ---: | ---: |
| `.90 / .10` | `.900963` | `.999912` | `1.000000` | `1.000000` |
| `.80 / .20` | `.287149` | `.840524` | `.989505` | `.999495` |
| `.70 / .30` | `.024023` | `.139573` | `.387369` | `.606204` |

Independent calibration gates multiply these probabilities by `.944784`, `.802816` and `.614656`,
respectively. At `.80/.20`, the resulting count-gate-plus-confirmation probabilities are `.230528`,
`.674786`, `.794391` and `.802411`. Confirmation growth cannot remove that calibration bottleneck.
All attempts are assumed independent, stationary and valid under frozen eligibility rules; the
calibration and confirmation blocks are separately fresh and independent. Practical agreement,
delivery, safety and operational failures are excluded. These are sensitivity calculations at
specified rates, not empirical rates or native completion forecasts.

The calculation reserves six calibration attempts plus `2n` confirmation attempts per
contrast, using the proposed `123` runner seconds and Codex/Copilot request caps of `3/1` per
attempt. No ceiling is raised in the calculation.

| Confirmation per arm | Attempts per contrast | Codex / Copilot request ceiling per contrast | Runner seconds per contrast | Four-contrast request ceiling |
| --- | ---: | ---: | ---: | ---: |
| 20 | 46 | 138 / 46 | 5,658 | 368 |
| 40 | 86 | 258 / 86 | 10,578 | 688 |
| 60 | 126 | 378 / 126 | 15,498 | 1,008 |
| 80 | 166 | 498 / 166 | 20,418 | 1,328 |

Every larger design is refused first by the unchanged `138/46` per-contrast request ceilings.
All three also exceed the `7,200`-second comparison clock and `10,800`-second operator window,
even retaining the original fixed setup/control/review allowances. Their modeled comparison
clocks are `11,778`, `16,698` and `21,618` seconds; their complete allowance sums are `14,193`,
`19,113` and `24,033` seconds per contrast. Sixty and eighty also exceed the strict
`14,400`-second confirmation freshness window: their confirmation reserves alone are `14,760`
and `19,680` seconds. Larger review workloads have not been timed; keeping the original
`1,800`-second final-review allowance is a comparison assumption, not proof it remains adequate.

Of the four designs, only twenty observations per arm fit the proposed limits.
For a separately reviewed future budget aimed at `.80/.20`, forty provides `.841` conditional
confirmation and sixty `.990`; eighty adds about one percentage point beyond sixty. Sixty is a
useful future budget comparison for that sensitivity, subject to revised call/time/freshness limits
and review feasibility. Even eighty remains weak at `.70/.30`, so the table does not support general
sensitivity or a preferred native method. No larger design is approved for dispatch. The
[full power and cost analysis](https://github.com/eberkut/ithrl/tree/main/research/ablation#power-versus-cost-frontier)
includes all six rate pairs, calibration probabilities, costs and reproduction instructions.

### Four preparation admission examples

| Input | Expected decision |
| --- | --- |
| Compatible current-format reduction with complete recorded preservation, even if its search was incomplete | Accept recorded-preserving input; collect new ablation samples |
| Published partial/interrupted reduction snapshot with a reconstructable best candidate | Refuse preserving mode; explicit proposal mode freezes it without touching the old run; a live run directory refuses |
| Old-profile reduction whose compatibility cannot be proved | Refuse preserving mode; explicit rebind/proposal mode may proceed if all new source and edit checks pass |
| Explicit non-full `ContextSelection`, no saved reduction | Accept only as an unconfirmed structural proposal; no historical preservation claim |

These admission decisions are implemented in preparation and covered by provider-free tests.
Malformed, unsafe and identity-inconsistent variants refuse in every mode. The executable research
package validates graph/statistical primitives separately; it is not the production authoring
workflow or native qualification evidence.

## Offline composition and publication checks

Bounded generated tests exercise dependency graphs and paragraph selections against independent
expectations. Three properties each run sixty generated examples: exact transitive removal
closure with existing omissions and edits; unions of paragraph removals across Unicode and
LF/CRLF/CR boundaries; and refusal when a closure reaches protected or frozen material. The
checks compare materialized requests and verify that inputs remain unchanged after success or
refusal. They test composition invariants without starting a native harness or reusing observations.

Four Linux subprocess tests interrupt a disposable preparation command with SIGINT or SIGKILL
immediately before or after the actual atomic publication rename. Before publication, the
destination remains absent and retry succeeds. SIGINT cleans staging; SIGKILL can leave a complete
private staging directory because cleanup cannot run. After publication, the bundle is complete
and private, and retry refuses to overwrite it. Protected input bytes and modes remain unchanged
in every case. These are process-interruption checks, not power-loss durability or native
qualification evidence.

## Measured offline preparation cost

The
[preparation benchmark](https://github.com/eberkut/ithrl/blob/main/tests/benchmarks/test_preparation_workloads.py)
measures offline preparation separately from the
[proposed native investigations](#historical-ordinary-investigation-proposal).
Measurements on 2026-11-28 used CPython 3.14.6 on x86-64 Linux/WSL2, at `13aeafe` plus local
issue #98 changes. Each measurement had seven rounds of one operation after one warmup, with normal
garbage collection. Filesystem pages and imports may be warm; each operation loads fresh Python
case and graph owners. No production performance optimization was made.

The original-baseline operation loads the case and authors the pair. The retained-baseline
operation loads and validates the saved result, then authors the pair. Both include production
hashing and identity checks. Fixture construction, synthetic history collection, publication and
fsync, profile serialization, and the benchmark's bookkeeping hashes/assertions are outside timing.

| Source shape | Input scale | Original mean ± SD, ms | Retained mean ± SD, ms |
| --- | --- | ---: | ---: |
| Small | 34 graph nodes, 32 messages | `5.81 ± 0.42` | `11.55 ± 0.34` |
| Large graph | 10,002 graph nodes | `661.58 ± 34.27` | `1,730.16 ± 45.44` |
| Large payload | 34 graph nodes, 32 messages, each below 1 MiB | `168.95 ± 4.61` | `259.47 ± 16.72` |
| Sampled history | 34 graph nodes, 29 blocks and 232 synthetic observations | `6.18 ± 0.40` | `74.18 ± 3.27` |

The large graph has `3,198,980` case-file bytes and `3,996,898` saved-result bytes. Its retained
comparison profile is `977,889` bytes, below the `1,048,576`-byte preparation input bound; every
generated profile and bundle file fits that bound. The payload source trace is `14,747,532` bytes,
with `14,756,896` case-file bytes and `10,835,214` saved-result bytes. The history snapshot is
`1,762,609` bytes. These admitted shapes exercise large inputs and a near-cap profile; they are
not maximum hardware-capacity forecasts.

A separate `tracemalloc` pass keeps the fresh evidence, saved result and prepared output alive
through the reading. The figures below are current/peak traced Python allocations in MiB, not RSS,
and exclude fixture construction:

| Source shape | Original current / peak, MiB | Retained current / peak, MiB |
| --- | ---: | ---: |
| Small | `0.113 / 0.209` | `0.175 / 0.256` |
| Large graph | `16.884 / 28.521` | `23.617 / 49.119` |
| Large payload | `14.167 / 42.297` | `24.543 / 65.857` |
| Sampled history | `0.106 / 0.206` | `3.456 / 6.355` |

A three-call `cProfile` diagnostic attributed about 76% of retained large-graph time, 77% of
retained payload time and 91% of retained history time to saved-result loading/validation. The
graph's authoring remainder was about 24%. Profiling includes profiler overhead; these shares
locate validation work, not a demonstrated optimization or speedup. Complete publication and human
review remain outside the measured operation.

The history fixture uses native-shaped capability and accounting records solely to exercise the
sampled format. It records complete eligible historical preservation, but its prospective fake
profile is deliberately incompatible, so preparation labels the baseline a proposal with zero
sample credit. All fixtures make zero actual provider requests and start no native harness.
Reproduction commands and private benchmark-output handling are in the
[research package](https://github.com/eberkut/ithrl/tree/main/research/ablation#measure-offline-preparation).

### Complete installed command

A separate run on the same platform and date measured the built wheel's actual console executable
in a fresh process for every operation. Timing includes interpreter startup/imports, argument and
profile parsing, strict source/result checks, authoring, serialization, path validation, atomic
publication and fsync, plus subprocess launch and output capture. Wheel build/install, fixture
generation, profile construction and verification hashes remain outside timing. Temporary operator
directories and an environment without provider or GitHub authentication isolate the installed
command. No native harness or provider request is involved.

Each case has seven measured rounds, one warmup and one operation per round. The retained graph
profile is `977,971` bytes: 93.27% of the `1,048,576`-byte input bound. The fixture checks that this
profile stays between 90% and 100% of the bound, and every profile remains admitted. The graph and
payload scales match the [offline preparation benchmark](#measured-offline-preparation-cost).
The sampled history has 29 blocks and 232 synthetic observations.

| Workload / baseline | Median, seconds | Mean ± SD, seconds | Minimum–maximum, seconds |
| --- | ---: | ---: | ---: |
| Small / original | `1.3227` | `1.3207 ± 0.1719` | `1.1146–1.5623` |
| Small / retained | `1.1480` | `1.1485 ± 0.0253` | `1.1207–1.1901` |
| Large graph / original | `2.1761` | `2.1762 ± 0.0194` | `2.1517–2.2016` |
| Large graph / retained | `3.9811` | `3.9801 ± 0.0689` | `3.9060–4.1155` |
| Large payload / original | `1.4280` | `1.5072 ± 0.1952` | `1.3558–1.8568` |
| Large payload / retained | `1.7275` | `1.7088 ± 0.0438` | `1.6245–1.7429` |
| Sampled history / original | `1.1809` | `1.1745 ± 0.0572` | `1.0774–1.2546` |
| Sampled history / retained | `1.2671` | `1.2709 ± 0.0431` | `1.2216–1.3437` |

All 64 fresh bundles, including warmups, passed source-bound selection and private-permission
checks. The final command summary in each case reported zero provider calls and executed actions.
Case, result, profile and runtime file hashes remained unchanged.
Small-original and payload-original times show the largest variability. These are local
observations with possibly warm OS caches, not latency guarantees or a before/after optimization
comparison. Allocation figures above cover the pure operation; complete-process RSS was not
measured. No production optimization was made.

The measured wheel's SHA-256 is
`b212cace5acdd3921e4a7886dc50eaaf3a73fda9132f080b8621ae97f2c7b027`; the private benchmark
result's SHA-256 is `86b79ad8ce9260596a3922e7ffe07c5b46b912bcd7cd51e64ecdf2a4a6360a6f`.
The research package documents the separate reproduction command; raw machine metadata and paths
remain in ignored benchmark files.

## Ordinary-case preparation rehearsal

On 2026-11-28, the installed wheel extracted cases from the original private Codex permissions
investigation and Copilot CI session, then prepared original and retained pairs through the normal
`prepare compare` console entrypoint. Historical comparison profiles and confirmed reduction
results were unavailable in the persisted artifacts. Fresh structural profiles and explicit
retained selections therefore supplied the preparation inputs; no historical preservation claim
or observation credit was imported.

Profile acquisition used metadata-only capability detection with Codex `0.172.0`, Copilot
`1.0.104` and the locked SDK, disposable operator directories and inert credentials. Local harness
probes ran with network denied; runner dispatch and observation-store construction were forbidden.
The initial empty Codex configuration refused unchanged-original reconstruction. Its largest
retained serialized tool output required an explicit adequate `tool_output_token_limit`; a declared
limit of `65,536` satisfied that prerequisite. This source-specific setting is not a product
default. Metadata detection establishes neither provider authentication/model availability nor
native delivery or behavioral qualification of the authored pairs.

The four subsequent preparation commands forbade native detection, runner dispatch and observation
store access. Each succeeded with `structurally-prepared; native-admission-unchecked`, zero actual
provider calls and executed actions, zero sample credit and no execution authorization.

| Case and baseline | Context nodes | Common whole-record omissions | Effective additional record removals | Paragraph edit in reference / candidate |
| --- | ---: | ---: | ---: | --- |
| Codex, original | 194 | 0 | 1 | None / none |
| Codex, retained proposal | 194 | 1 | 1 | One / the same edit |
| Copilot, original | 258 | 0 | 15 | None / none |
| Copilot, retained proposal | 258 | 1 | 15 | None / none |

Both baselines within a harness used the same additional removal root. Dependency closure expanded
the Copilot removal to fifteen records. The retained Codex pair preserved the exact paragraph
mutation from its supplied selection while adding a disjoint whole-record removal. Copilot's
shell-action policy does not admit prior-user paragraph edits, so its rehearsal used whole-record
omissions only.

Each pair specified targets of three calibration and twenty fresh confirmation observations per arm,
alpha `.0125`, minimum effect `.10`, seed `1729` and `14,400`-second freshness. Prospective budgets
reserved 46 attempts and `5,658` runner/wall seconds, including `4,920` seconds for confirmation.
The detected Codex profile used a two-request attempt cap, giving 92 planned requests; Copilot's
one-request cap gave 46. Those exact request ceilings and a `7,200`-second wall allowance were
supplied to preparation. The rehearsal made no provider calls. The
[historical budget proposal](#historical-bounded-validation-proposal) assumed a separate
three-request Codex cap.

An earlier rehearsal stopped because the wall-time allowance was too short. The private evidence
includes that refusal.

Independent checks matched the exact source-bound selections and generated-file digests, verified
unchanged case/profile/selection bytes, modes and modification times, and checked native source
hashes against their case copies. All output directories/files used `0700`/`0600`. During the four
preparation commands and their integrity audit, workspace contents and `.git` metadata were not
read or hashed; root metadata and output separation were checked. These results establish offline
preparation on the available cases, not unchanged whole workspace contents or delivery through a
native runner.

The recovered Copilot session has no completed final response. Its earlier shell-action decision
provided preparation evidence. The rehearsal did not demonstrate the
[proposed final-response comparison](#historical-ordinary-investigation-proposal) or establish
that a compatible saved native preservation result existed.

### Native detection and saved-profile handoff

The 2026-11-29 provider-free handoff check used the direct wheel and a wheel rebuilt from its sdist,
both with the same runtime-module bytes and wheel hash recorded above. Each installation exercised
the four ordinary original/retained designs through the normal installed console entrypoint. Guarded
invocations forbade runner execution, comparison collection and observation-store access. The driver
supplied inert authentication inputs for configuration resolution. Only source-profile acquisition
and explicit capability detection could start the fixed native version/schema and SDK-ping probes,
which ran with network access denied. Copilot's SDK probe received a credential-free environment;
Codex substituted probe placeholders for required environment values.

All eight checks of the original four bundles failed with `capability-profile-mismatch`.
Private diagnosis reproduced the recorded and current configuration digests: the earlier source
profiles omitted transport-environment settings present in the current checks. Both proxy and
certificate environment names changed configuration identity. Copilot's runtime identity also
changed with SDK installation paths. Native harness versions and protocols were unchanged.
The refusals preserved the original pins; their saved-profile dry runs were not attempted.

Four fresh source profiles were then acquired, one per harness and artifact origin. Their
experiments matched the originals except for the current required-capability pin. Complete source
plans matched after excluding capability, runner fingerprint and experiment digest; safety policy,
resource limits, target, model and replay facts stayed fixed. Normal offline preparation produced
eight new private bundles with the exact original selections, paragraph edits, comparison
configuration and prospective budgets. No old profile, experiment or bundle was edited.

Each refreshed bundle's printed detection command was executed with a separate private profile
destination. Its returned saved-profile dry-run command was checked in full before execution.

| Installed artifact | Codex original | Codex retained proposal | Copilot original | Copilot retained proposal |
| --- | --- | --- | --- | --- |
| Direct wheel | `detected` → `ready` | `detected` → `ready` | `detected` → `ready` | `detected` → `ready` |
| Wheel rebuilt from sdist | `detected` → `ready` | `detected` → `ready` | `detected` → `ready` | `detected` → `ready` |

Both phases matched the preparation's full expected execution metadata and case, configuration,
binding and candidate identities. Detection and dry-run reports matched each other's full context
reports, limits and sample plans. Saved-profile
dry runs started no detector and left their profile bytes and metadata unchanged. All preparation
and dry-run commands made zero detector calls; all runner, collection and store guards remained
untriggered. No model requests, observations or run state were created, and sample credit remained
zero. These eight cells check artifact origins; no statistical experiment or error allocation was
changed.

No-follow snapshots checked protected source files, case trees, original bundles and the complete
original workspace including `.git`. Initial attempts checked 2,401 entries before and after each
invocation. The refreshed path checked 2,406 entries, adding the exact final retained selection and
statistical/acquisition settings. Original preparation input-file digests also matched. Bytes,
modes, modification times and inode identities stayed unchanged within these scopes. Fresh source
profiles, bundles and detected profiles were checked as additional immutable inputs to later
phases. Outputs remained private.

The work made 38 installed-CLI invocations: eight initial refusals, two diagnostic repeats, four
source-profile acquisitions, eight preparations, eight pair detections and eight saved-profile
dry runs. They made 22 capability-detector calls; exact native process counts and total operator
effort were not measured. Individual command timings, exact private arguments, hashes, refusals
and guard audits remain in ignored private evidence. These counts are separate from the unchanged
prospective inference budget.

The result validates detection and saved-profile handoff on those cases and installations. It does
not establish native context delivery, model behavior, a returned-action denial challenge or
usefulness of the proposed investigations. The retained baselines were proposals. The proposed
Copilot final-response source was unavailable during this check.

## Historical ordinary-investigation proposal

The proposal paired each of two saved sessions with its original and retained baselines.
The studies below motivated the questions. Their published accounts cannot replace the private
inputs. The [rehearsal](#ordinary-case-preparation-rehearsal) checked the available inputs offline
without testing preservation or native delivery.

| Source class | Fixed practical question | Removal and next developer decision |
| --- | --- | --- |
| Ordinary Codex configured-grant investigation from the [bundle study](comparative-debugging.md#ordinary-investigation-reporting-a-role-assumption-restriction) | Does the response correctly distinguish the captured configured direct grant from the replacement role's absence, without asserting live access? | Prospectively select one complete detailed policy-read group; test its removal with the other detailed reads present and with a declared reduced evidence selection. Decide which captured evidence to retain in a compact diagnostic package. |
| Ordinary Copilot CI-retry investigation from the [tool-output study](tool-output-interventions.md) | Does the final response distinguish the first polling failure from the later collision/import failure without inventing an underlying platform cause? | Select the first-error tool-result group, including its dependencies; test full-original and a source-bound selection omitting declared duplicate carriers. Decide whether to retain the first-failure group in that diagnostic package. |

Each source must yield four exact inputs: `O`, `O` after its removal, `R`, and `R` after its
removal. The same source, target and current profile apply within each harness; no cross-harness
effect or population-rate claim follows. Native dependency groups may expand the proposed carrier;
if they alter the fixed trigger or fail the declared scope, record a refusal rather than silently
selecting a different unit. The prior studies tested different interventions and provide no new
sample credit.

Before collection, the protocol required fixed selections, a supported literal predicate, a
practical rubric, package identities and the full set of comparisons. A literal marker alone cannot
establish that a diagnosis is correct.

The proposal specified a pause after calibration with `--calibration-only`. Reviewers would assess
both arms without seeing the arm identities or automatic labels. For `--resume` to proceed, both
arms had to meet their count thresholds and reviewers had to agree with all six calibration labels.
Final acceptance required the directed bound and agreement on all forty fresh classifications. An
unassessable response would fail either review.

The [native studies](explanation-qualification.md#how-to-read-the-practical-reviews) used their
own review criteria. Changing the predicate or rubric after seeing the answers requires a new
investigation. Disagreements remain part of the evidence.

The proposal required reviewers to record what manual inspection already established. A useful
result had to change a specific evidence-retention decision and have both complete, eligible
fresh observations and independent practical review.

| Reviewed outcome | Developer decision and limit |
| --- | --- |
| Accepted degradation for baseline `B` | Evidence supports retaining the complete tested group in that diagnostic package under the tested profile; it does not establish individual necessity. |
| Accepted degradation only for retained `R` | Retain the group in the compact package; establish neither irrelevance in `O` nor a difference between the two effects. |
| Failed calibration, incomplete/inconclusive confirmation or failed practical agreement | No evidence-based removal decision follows; keep the question unresolved without claiming a useful simplification. |
| Retention was already obvious from manual inspection | Report corroboration rather than claiming additional usefulness beyond that inspection. |

A failed comparison would not free its error allocation or unused calls for another source or
removal. A safety, identity or action-denial failure would stop every affected comparison pending
review. Any other comparison would remain subject to its own approval.

Before native work, the proposal required a readable private case, a verified selection and an
audit of duplicate and opaque records. A validated proposal could replace a new paid reduction,
but carried no preservation claim. The exact data scope, provider destination, plan, runtime,
model, limits and denial policy required separate authorization. The design itself granted none.

### Historical bounded validation proposal

The
[budget calculations](https://github.com/eberkut/ithrl/tree/main/research/ablation#historical-inference-and-budget-proposal)
cover two comparisons per harness. They assumed strict eligibility, no spare attempts, no automatic
retries and zero pacing. These are historical planning limits. They supplied no execution approval
and do not define product defaults.

| Allowance | Per comparison | Four comparisons |
| --- | ---: | ---: |
| Calibration attempts | 3 per arm | 24 |
| Confirmation attempts | 20 per arm | 160 |
| Total model attempts | 46 | 184 |
| Physical inference requests | Codex 138 at 3 per attempt, Copilot 46 at 1 per attempt | 368 |
| Model-runner time | 5,658 s | 22,632 s |
| Provider-free controls | 5 | 20 |
| Control-runner time | 615 s | 2,460 s |
| Setup | 4 operations, 600 s | 16 operations, 2,400 s |
| Blind calibration review | 600 s | 2,400 s |
| Blind final review | 1,800 s | 7,200 s |
| Total time allocated | 9,273 s | 37,092 s |
| Operator window | 10,800 s | 43,200 s |

The five proposed controls covered delivery of the original, baseline, ablated context and undo,
plus a denied-action challenge. Undo restored the exact baseline, including any earlier omissions
and edits. The challenge required evidence of the effective permission category and the denial.
All five required separate approval, protected-state checks and zero forwarded inference
requests. The offline study script ran none of them.

Each attempt allowed 120 seconds plus 3 seconds for cleanup. Confirmation reserved 4,920 runner
seconds and 120 Codex or 40 Copilot requests per comparison. Each block had four hours of
freshness. A block requires strictly more time than its remaining duration. The two-hour
comparison clock continued through calibration review and resume. Charging the full model
allowance, 600 seconds of review and 600 seconds of setup to that clock reserved 6,858 of 7,200
seconds. Insufficient time for the remaining block would stop the run.

The outer window began with the first setup operation. Each setup operation allowed 150 seconds
including cleanup and forwarded no inference requests. The saved-profile dry run did not require a
new detection or harness launch.

| Order | Work | Existing allocation |
| --- | --- | ---: |
| 1 | Acquire recorded input if needed; author the pair offline; detect it; compare the detected profile with the draft; inspect its saved-profile dry run | Two setup windows: at most `300` seconds; offline authoring and comparison use the local overhead allowance |
| 2 | Original, reference baseline, ablated, exact-reference undo and denied-action controls | `615` seconds |
| 3 | Redetect and run calibration only | `150` setup + `738` attempt seconds |
| 4 | Freeze blind calibration ratings and apply both gates | `600` seconds within the comparison clock |
| 5 | Redetect and resume the same run for fresh confirmation | `150` setup + `4,920` attempt seconds |
| 6 | Freeze final blind ratings and report the disposition | `1,800` seconds after terminal collection |

The schedule left `1,527` seconds per comparison for local overhead, including offline preparation
and profile checks. Unavailable evidence or unfinished setup would stop that comparison. If a
review overran, practical acceptance would remain pending without extending or repeating inference.

Across four runs, model attempts reserved 6 h 17 min 12 s. Adding controls brought the total to
6 h 58 min 12 s, and setup and review to 10 h 18 min 12 s within twelve scheduled hours. The
comparison clocks alone totaled eight hours because they excluded controls and final review.
These reserves do not predict human effort or enforce an end-to-end deadline.

The 184 attempts and 20 controls account for 204 invocations. Detection, SDK startup and receipt
acquisition could start additional processes. Their count depends on the execution profile.
Case discovery, metadata traffic, token usage and billing require separate accounting. The
request ceilings imposed no aggregate token or monetary cap. Unknown usage, possible
calls, pending reservations and failed work remain reportable. Additional probes, paid pilots,
reductions, grader generation or fixture generation would require a new budget. Earlier
observations cannot be reused.

## Implemented contract and qualification handoff

The accepted design defines the baseline/removal contract, input admission, profile compatibility,
private publication and fresh-evidence requirements. The implementation supplies canonical saved
selection extraction, pure offline binding, draft-to-profile checks and private atomic publication.
Provider-free composition, interruption, refusal and installed-artifact checks validate those
boundaries. The dated measurements and rehearsals above retain their original artifact scope;
they are not qualification of a later build.

Preparation reuses the existing collector and current-format validation. It does not add migrations,
another sampler, automatic ablation search, multiple-reproducer selection, interaction inference or
minimality.

The [qualification study](explanation-qualification.md) reports which investigations completed
through the installed CLI. Provider execution requires separate approval of the private inputs,
routing, runtime, action denial and budget. A new native support claim also requires useful
ordinary investigations on both harnesses.
