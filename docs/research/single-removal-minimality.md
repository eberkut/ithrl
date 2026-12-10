# Statistically confirmed single-removal minimality

This design for [#63](https://github.com/eberkut/ithrl/issues/63) defines one
all-or-nothing conclusion: a frozen candidate preserves the target relative to the immutable
original, and every eligible single-removal neighbor fails that same preservation criterion.
It supplies the statistical and implementation contract for
[#101](https://github.com/eberkut/ithrl/issues/101). The
[ablation workflow](../ablation.md) implements preparation, collection and reporting over the
shared family machinery. Native Codex and Copilot ablation investigations remain unqualified;
existing reduction claims and defaults remain unchanged.

Read [the claim and removal domain](#claim-and-removal-domain) and
[error control](#fresh-confirmation-and-error-control) to interpret minimality,
[complete-phase costs](#complete-phase-costs-and-ordinary-usefulness) to evaluate a budget, and
[the implementation contract](#implementation-contract-for-101) to connect the method to the
workflow.

Independent numerical checks support error control and identify an attainable strong-contrast
allocation. They also show poor sensitivity for more variable candidates and neighbors close to the
preservation margin.
Those limiting results are part of the design, not qualification failures to discard.

A later ordinary Codex investigation confirmed a retained-context effect on a separately frozen,
research-side usefulness rubric. The
[native measurements](../measurements.md#retained-context-semantic-ablation) record the result,
failed predecessors, measured costs and review-timing amendment. That comparison does not establish
candidate preservation against the full original or complete-neighborhood minimality. The
provider-free numerical package and the native observations answer separate parts of the design
question.

## Claim and removal domain

Let `O` be the immutable original, `C` the durably selected candidate, and `N1…Nk` the complete
eligible neighborhood. Let `pX` be the probability that a valid observation of context `X` matches
the frozen behavioral target under one fixed execution profile. Freeze a tolerance `delta` and
the complete plan before collecting confirmation. The claim is:

```text
pC - pO >= -delta
and, for every eligible neighbor j, pNj - pO < -delta.
```

This is local minimality for the declared removal domain and preservation criterion. It is not
global optimality, historical causation, uniqueness, or necessity of protected material. A neighbor
that becomes worse than `C` can still preserve `O`: with `pO=.80`, `pC=1.00`, `pN=.85` and
`delta=.10`, the neighbor still preserves. Failure to confirm preservation also does not establish
non-preservation.

Classical Delta Debugging calls a test case 1-minimal when no single declared change can be removed
while retaining a `FAIL` result
([Zeller and Hildebrandt, 2002](https://www.st.cs.uni-saarland.de/publications/files/zeller-tse-2002.pdf),
Definition 10). This workflow uses “single-removal minimality” for a project-defined statistical,
margin-based analogue over the declared removal-root domain: the candidate meets the preservation
criterion and every eligible root's effective neighbor fails that criterion. A root can remove
multiple nodes through dependency closure, and stochastic outcomes require inference; this is not
element-wise 1-minimality for the original records.

Preparation enumerates every retained mutable, unprotected context node in source order as a
removal root and re-derives dependency closure relative to `C`; a single root can remove several
dependent nodes. It records every root, its actual removal set, and its mapping to an
effective delivered-input neighbor. No manually selected subset of otherwise eligible roots
establishes the complete-neighborhood claim.

- Exclude roots whose closure reaches protected or immutable material, the fixed decision input,
  or a frozen background edit. Disclose those exclusions as outside the tested domain.
- Preserve an existing supported paragraph removal exactly in every admitted neighbor. It is
  frozen background, not a new text-removal neighborhood. Match the current family contract:
  at most one `TextSectionRemoval`; appends, tool-output span edits and multiple edits are refused
  for this initial profile.
- Deduplicate delivered neighbors only through the existing pure materialization-identity owner,
  with identical source, target and execution bindings. Keep all root-to-neighbor aliases. A
  matching node-removal digest and a matching delivered-input digest are different facts.
- Refuse an empty eligible neighborhood. Refuse an unchanged delivered neighbor or unsupported
  reconstruction before collection; do not silently omit it and advertise minimality.
- Bound the initial profile to eight distinct effective neighbors. A larger complete neighborhood
  refuses this profile; it is not truncated. The cost study examines `k=1,2,4,8`.

The [synthetic examples](https://github.com/eberkut/ithrl/tree/main/research/minimality) exercise
jointly required and redundant carriers, dependency closure, protected and fixed material,
duplicate delivered inputs, exact frozen edits and the zero-neighbor case. Their symbolic target
checks establish interpretations and source composition, not statistical confirmation.

## Fresh confirmation and error control

Use a fresh two-arm comparison `(C,O0)` and separately collect a fresh pair `(Nj,Oj)` for every
neighbor. The tested and original arms are separately collected samples, not matched pairs. All
original arms materialize the same immutable `O`; none reuses observations. Earlier search,
calibration and selected-candidate confirmation can establish provenance but provide no
confirmation sample credit. Preserve the
[strict fresh-baseline policy](../decisions/0003-strict-fresh-baselines.md).

For each arm, compute one-sided
[Clopper–Pearson binomial bounds](https://doi.org/10.1093/biomet/26.4.404) with tail error
`alpha/2`:

| Component | Numerical gate |
| --- | --- |
| Candidate preservation | `L(C) - U(O0) >= -delta` |
| Every neighbor's non-preservation | `U(Nj) - L(Oj) < -delta` |

Reuse `statistics.exact_binomial_bound`; the workflow owns its inequalities and error policy.
Combining the two marginal bounds gives a conservative bound on the rate difference: the chance
that either arm bound misses its true rate is at most `alpha` by the union bound. Thus the displayed
difference bounds have coverage of at least `1 - alpha` under the per-arm binomial assumptions;
they are not Clopper–Pearson intervals for a difference. This coverage argument needs no
independence between the separately collected arms.
The weak preservation inequality matches existing alternative-preservation semantics. Neighbor
non-preservation is strict: a bound touching the threshold cannot establish loss. Tests compare
unrounded endpoints and adjacent floating-point values; rounding and numerical tolerances never
change a decision.

This is an
[intersection–union test (IUT)](https://projecteuclid.org/journals/statistical-science/volume-11/issue-4/Bioequivalence-Trials-Intersection-Union-Tests-and-Equivalence-Confidence-Sets/10.1214/ss/1032280304.full).
Conditional on the frozen exploratory history and before conditioning on confirmation completion or
publication, if the minimality conjunction is false, at least one component claim is false. Passing
the whole conjunction entails passing that false component's level-`alpha` test, so the probability
of a false confirmation is at most `alpha`. There is no division by `k+1` for this one conjunctive
claim, and the containment argument needs no independence between component tests. This is not a
level-`alpha` guarantee conditional on which runs complete or are published. The binomial endpoint
assumptions still apply within each arm.

The report contract makes that error statement useful and honest:

- Release `minimality-confirmed` only after every required final block is complete, eligible,
  archived, within the family clocks and passing its gate.
- Otherwise release `unresolved`, with the operational or numerical reason. Never translate this
  into “nonminimal” or “the neighbor preserves.”
- An unresolved complete family may show counts, marginal bounds and numerical gate diagnostics.
  Passing diagnostics are not standalone confirmed candidate or neighbor findings. Partial or
  ineligible collection releases no inferential bound or gate result.
- Even after success, the displayed endpoint bounds are marginal, not a simultaneous confidence
  region. The controlled claim is the conjunction. Repeated investigations or selecting which
  conclusions to publish require their own prospective campaign error policy.

The executable sensitivity instead allocates `alpha/[2(k+1)]` to each endpoint. That Bonferroni
policy supports simultaneous component bounds and separately warranted findings, at higher cost. It
is a comparison of prospective designs, not another initial runtime mode or a policy chosen after
seeing results. The
[FDA multiple-endpoint guidance, sections III.B–C](https://www.fda.gov/media/162416/download) also
explains why a requirement that every component succeed differs from multiple opportunities for
success. Its clinical operating policies are not project requirements.

Conditional on the frozen exploratory history, assume independent stationary valid Bernoulli
attempts within each arm under the frozen target, eligibility and execution rules. The power
calculation assumes the stronger condition that samples are independent across arms and
comparisons. Freshness limits elapsed collection but does not establish stationarity. Separate
`Oj` samples represent the same original-rate estimand only under these assumptions. Operational
errors never become nonmatches. The initial profile uses strict eligibility and no replacements; an
invalid required attempt leaves the family unresolved. A neighbor may correctly have zero matches:
calibration verifies delivery, action denial and valid grading, not behavioral preservation.

## Independent numerical evidence

The executable study evaluates 240 declared combinations of allocation, neighborhood size,
inference policy and rate scenario, and retains nondominated power/cost allocations. Power is a
finite sum over binomial counts, not a Monte Carlo estimate. With independent samples across arms
and comparisons, whole-family power is the candidate-gate probability multiplied by all
neighbor-gate probabilities. This additional independence assumption belongs to the power
calculation, not the IUT error proof or the difference-bound coverage argument.

Checks invert binomial tails independently of the production beta-quantile inversion, compare
vectorized probabilities with scalar finite sums, examine endpoint coverage on a finite parameter
grid, and exercise false candidate, boundary neighbor and preserving-neighbor cases. The maximum
endpoint residual is below `1e-11`; finite-sum disagreement is below `1e-12`. A finite checked grid
is not a proof over all rate parameters; the endpoint coverage and containment argument supply
the analytic guarantee.

Here `alpha=.025` is the proposed allocation for one complete harness family, `delta=.10`, each
original arm has 20 observations, `C` has 120, and each neighbor has 20. Two such harness families
would have a `.05` union-bound error ceiling; #103 must allocate its full campaign error before
collection, including the other workflows. These are explicit study settings, not provider or
product defaults.

| Distinct neighbors | Fresh confirmation observations | IUT power: `.99/.99/.20` | Simultaneous-policy power: same rates |
| --- | ---: | ---: | ---: |
| 1 | 180 | .966934 | .927990 |
| 2 | 220 | .941818 | .760489 |
| 4 | 300 | .893527 | .523500 |
| 8 | 460 | .804247 | .070407 |

Rates are `(pO,pC,pN)` with identical neighbor rates. For two neighbors, changing `pO,pC` to
`.95,.95` reduces IUT power to `.270636`. Keeping `.99,.99` but moving neighbors to `.85` gives
only `1.66e-11` power: the small allocation cannot detect near-margin losses reliably. A larger
`O80/C240/N40` allocation reaches `.852217` power at `.95/.95/.20` for two neighbors, but requires
560 final observations. These limitations preclude a general “minimality is cheap” promise.

## Complete-phase costs and ordinary usefulness

The two-neighbor formal validation proposal uses
`O20/C120/N20`, three calibration observations per arm, no replacements, zero pacing and a frozen
eight-hour final-family freshness window. Each comparison gets its own fresh original. Native
execution and qualification remain separately approved under
[#103](https://github.com/eberkut/ithrl/issues/103).

| Reserved item, two neighbors | Amount |
| --- | ---: |
| Calibration observations | 18 |
| Fresh final observations | 220 |
| Maximum provider-backed attempts | 238 |
| Provider-call ceiling at one / three calls per attempt | 238 / 714 |
| Zero-forwarding delivery/action-denial control invocations | 8 |
| Final runner reservation, 120-second timeout plus three-second cleanup | 27,060 seconds |
| All model runner reservations | 29,274 seconds |
| Setup allowance / control runner reservation | 600 / 984 seconds |
| Output-review allowance | 36 outputs × 60 seconds = 2,160 seconds |
| Independent question/conclusion review allowance | Two reviewers × ten minutes = 1,200 seconds |
| Run clock reservation, including calibration and question review | 32,538 seconds |
| Complete postselection-phase reservation, including final reviews | 34,218 seconds |

The final block is statically admissible within eight hours; propose a ten-hour run budget and a
twelve-hour operator window for the complete two-neighbor package, preserving headroom for local
work. Those are conservative ceilings, not expected working time or measured duration. Budget
arithmetic reuses `SamplingAttemptCost`, `sampling_remaining_seconds` and
`sampling_freshness_refusal`, including the full outstanding pause on resume. The study also shows
one-second pacing, one- and three-call caps, and eight-hour/contract-ceiling freshness refusals.
Four- and eight-neighbor versions of the small allocation fail the eight-hour reservation; do not
renew the clock at each child or silently enlarge the proposed native package. The prepared
Copilot candidate has two neighbors; the prepared Codex candidate has four and requires its own
complete formal budget, as described below.

The cost model reserves eight control invocations: delivery checks for `O`, `C` and both neighbors;
exact-original undo checks for `C` and each neighbor; and one effective action-denial challenge.
These are prospective #103 allowances. Current preparation checks pure reconstruction and undo
identities, local request caps, schemas and isolation policy. Current preparation has no native
delivery-only control that proves ingestion without a provider request, so these checks do not
establish native delivery or observed action denial. The first separately authorized pilot attempts
must verify native ingestion and denial for any observed actions under the pre-forward policy gates
in the [native-run guide](../native-runs.md). Absence of an action is not evidence of denial.
Reconstruct undos from immutable source instead of modifying the original. Four setup operations
each receive an inclusive 150-second ceiling; all setup/control work is charged to the same elapsed
clock.

The ablation workflow uses the existing frozen executable target contract. Review
all calibration outputs and up to the prespecified first three eligible final outputs of every arm.
Separately, two independent reviewers each receive five minutes for the question/predicate before
collection and five minutes for the conclusion after collection. This is a bounded usefulness check,
not an estimate of grader accuracy. Do not select only matching outputs for review. The later
[semantic assessment](#semantic-measurement-and-production-targets) is research-side analysis of
saved answers; it does not add a production semantic grader or change these review allowances.

Complete-family latency remains unmeasured for these ordinary minimality cases. Multiplying 220
final observations by hypothetical runner durations of `2.5/10/30` seconds gives `550/2,200/6,600`
seconds, before local work and review. These sensitivity calculations do not forecast completion.
The
[historical Codex timing spike](alternatives-and-interactions.md#later-disposable-codex-timing-measurement)
had six successful requests and one failed transport attempt charged conservatively. It used short
constructed outputs under one historical profile; it does not establish ordinary Codex/Copilot
latency or justify a shorter timeout. The later Codex comparison measured 18 min 30 s of native
collection and 42 min 25 s through closure for 30 attempts. Its contexts, semantic review and
12-observation confirmation arms differ from the proposed minimality family. Those observations
inform latency and preparation estimates but do not validate the family's power, timeout,
freshness or complete-workflow reservation. Monetary cost and total preparation effort remain
unknown; [recorded predecessor charges](../measurements.md#retained-context-semantic-ablation)
stay separate from the successful run.

Strict operational completion also matters. At hypothetical independent constant per-attempt
validity `.99`, all 220 final attempts are valid with probability about `.1096`; at `.999` it is
about `.8024`. This excludes calibration, controls, review and behavioral confirmation, and is not
multiplied into the stated power as an empirical success forecast. Real correlated failures can
violate the sensitivity model.

Two ordinary questions motivate the prepared candidates:

- **Codex grant investigation:** after selecting a compact context that retains the substantive
  grant explanation, can removal of any remaining eligible evidence group make that same
  original-relative target fail? Freeze the explanation requirements and target before outcomes;
  preserve grants, role scope and the requested decision input.
- **Copilot CI investigation:** after selecting a context that retains the correct targeted test
  command, does each remaining eligible diagnostic/test-scope removal make that same command
  criterion fail? Preserve the fixed request and verify that the returned shell action remains
  observable and denied.

### Historical ordinary preparation

Provider-free preparation constructed compact candidates from the ordinary Codex grant and
Copilot CI sources, preserving their source granularity without text edits or new protection flags.
The
[sanitized feasibility record](https://github.com/eberkut/ithrl/blob/main/research/minimality/ordinary-feasibility.json)
owns the preparation evidence and limits as of 2026-12-08. Each candidate retained six mutable
roots; enumerating every root gives the following complete source-bound domains:

| Preparation | Distinct neighbors | Excluded roots |
| --- | ---: | --- |
| Codex grant investigation | 4 | Two closures reach the fixed decision input |
| Copilot CI investigation | 2 | Three closures reach the fixed decision input; one closure is unsafe |

These preparation checks established pure source binding and reconstruction, with native ingestion,
observed action denial and behavioral preservation still unverified at that stage. The original
Codex predicate checked literal alternatives, with a separate source-bound usefulness review. The
Copilot predicate retained the saved exact command criterion. Both profiles selected `gpt-6-luna`:
Codex used the built-in
`openai` provider with ChatGPT authentication, and Copilot used the managed `github-copilot` route.
These are study settings for these preparation profiles, not product defaults.

All eight installed-CLI detections and saved-profile dry runs passed, and the configured owners
admitted every declared context. The Copilot metadata check exercised the production HTTP transport:
one `/meta` GET returned HTTP 200, then the SDK model-list RPC returned an empty list without
requesting `/models`. This establishes transport for that metadata request, not backend catalog
contents or model-specific availability. Catalog membership is not an execution prerequisite: the
runner requires the explicit model and verifies native model identity and policy before forwarding
inference. The subsequent pilot supplied the first execution evidence for these preparations.

The approved exploratory pilot had ceilings of 24 attempts, 38 provider calls and two hours. It
stopped after six eligible Codex observations and one ineligible Copilot attempt, using eight native
calls. The Codex literal calibration failed. Copilot refused a passive startup event, and its
subsequent native error reported the requested model unavailable. No neighbors or confirmation
were collected. These outcomes motivated the passive-event/error-reporting fixes and the revised
Codex measurement; they supply no preservation, minimality or qualification credit. The Copilot
model remains unqualified by these observations, with no alternate-model fallback tested.

Applying `O20/C120/N20` to those historical domains produces these separate formal reservations:

| Prepared family | Calibration / final observations | Attempt / provider-call ceiling | Final runner reservation | Complete-phase reservation |
| --- | ---: | ---: | ---: | ---: |
| Codex, four neighbors, two calls per attempt | 30 / 300 | 330 / 660 | 36,900 seconds | 47,466 seconds |
| Copilot, two neighbors, one call per attempt | 18 / 220 | 238 / 238 | 27,060 seconds | 34,218 seconds |

The Copilot family fits the proposed eight-hour final freshness window. The Codex family does not:
it needs a separately frozen complete budget and freshness window before formal collection. Do not
truncate its four-neighbor domain to fit the two-neighbor proposal. These are conservative
reservations using the existing budget owners, not expected duration or monetary estimates. The
later semantic comparison used a different retained reference and intervention; the four-neighbor
audit does not define its complete neighborhood.

The earlier
[ordinary-source inventory](https://github.com/eberkut/ithrl/blob/main/research/minimality/ordinary-inventory.json)
remains a historical audit of saved preparations on 2026-12-08 at revision `4c0f654`. It found
larger comparison domains, mismatched separate selection descriptors and incomplete evidence for the
alternative and interaction rehearsals. Those findings concern the artifacts examined then; the
compact candidates above were constructed separately. Private source artifacts are required to
reproduce either audit; the public numerical study reproduces neither. Report redundant candidates
and unresolved outcomes rather than replacing them after final collection.

### Semantic measurement and production targets

Literal source-key mention proved inadequate as the primary usefulness outcome: an answer can
mention a key while making a materially unsupported recommendation. The revised investigation kept
the archived question and checkpoint, restored twelve existing source records in six dependency
groups to a retained reference, and compared it with their exact removal. Both contexts shared
seventeen whole-record omissions, with no text edits, answer hints or external-source injection.
The reference was an unconfirmed proposal relative to the full original.

The native experiment used `FinalResponseTarget()` for completion health. A separate private
analysis bound each saved answer to a frozen semantic rubric and complete relevant captured source.
Two fresh blinded contexts, each requesting `gpt-6.2-sol`, judged each answer independently; a third
answer-local context adjudicated every label disagreement before arm aggregates were inspected.
The task interface did not independently expose returned grading-model identity. A material
failure required a false or unsupported conclusion and its consequence for the requested decision.
The rubric distinguished scoped source configuration from deployed active access, kept separate
allow and deny conditions intact, and treated key mention as secondary. Grading received no native
arm identity or other answers. Model selection belongs to this study, not product defaults.

The primary operational outcome assigned pass to one and fail or uncertain to zero for every
eligible answer. Missing, malformed or unresolved grading remained incomplete, never a zero.
Fresh confirmation used twelve observations per arm, `alpha=.05` and a strictly positive
reference-minus-candidate difference, with the existing exact-binomial endpoint owner. Its error
statement assumes independent stationary attempts under the fixed execution and grading procedure;
it does not establish grader accuracy. Calibration and all earlier observations received no fresh
confirmation credit. This standalone allocation supplies no combined guarantee with future #103
comparisons.

Confirmation used an authorized amended review procedure and does not meet the original
60-second rule. The coordinator had inspected no confirmation answer contents, labels or arm
aggregates before the amendment. No completed judgment or native attempt was repeated, and the
questions, contexts, rubric, sample sizes and inference stayed fixed. The
[measurement record](../measurements.md#review-timing-amendment) owns the revised limits, resume
conditions, exact timings and retained amendment evidence. Future studies must budget their grading
procedure before collection.

The [completed comparison](../measurements.md#retained-context-semantic-ablation) supports a useful
retained-context effect for that archived case and profile. Its native completion verdict remains
`inconclusive`, while its separate research-side verdict is `confirmed-semantic-degradation`.
The ablation workflow uses the existing executable targets; this research procedure is
not a shipped semantic-target interface. Native minimality qualification needs a frozen executable
target that measures its intended outcome, fresh full-original preservation and the complete
eligible neighbor family. This comparison supplies none of those future observations.

## Implementation contract for #101

The provider-free [ablation workflow](../ablation.md) implements this method with one parent over
collection-only children: `preservation` for `C`, then `neighbor-1` through `neighbor-8` for the
complete effective neighborhood. The
[architecture](../architecture.md#complete-single-removal-ablation) owns persistence, capacity
limits, admission and recovery; the guide owns preparation, commands and private evidence handling.
Existing shrink, fuzz, comparison, alternative and interaction policies remain separate.

Calibration requires three eligible observations in each arm, with at least two matches in every
original arm and in `C`. Neighbors have no match-count gate; zero matches are allowed. All
calibration must finish before whole-family review opens fresh confirmation. These prerequisites
are operational gates, not evidence for the final conjunction. The stated power is conditional on
passing calibration and complete eligible final collection.

The candidate may be an unconfirmed source-bound selection. Earlier preservation and profile
compatibility remain provenance, with no sample credit. The frozen executable target must measure
the intended question; preparation refuses patch grading and cannot turn a literal predicate into
a semantic grader. Statistical minimality never derives from `search_complete`.

Acceptance requires independent checks of endpoint inequalities and exact boundaries, complete
source-derived domains and aliases, frozen edits, partial and interrupted families, exact
accounting, completed-run non-replay, private publication and installed distributions. The
[source package](https://github.com/eberkut/ithrl/tree/main/research/minimality) reproduces the
numerical evidence; provider-free implementation checks establish neither native delivery nor
ordinary usefulness. Native support requires the separately approved integrated campaign in
[#103](https://github.com/eberkut/ithrl/issues/103). This design grants no provider authorization
or qualification credit to synthetic evidence.

## Reproduce and inspect

The [source package](https://github.com/eberkut/ithrl/tree/main/research/minimality) owns sanitized
examples, independent numerical checks, the power/cost frontier and its frozen reference. Follow
its README to recompute the report in the locked environment. The study starts no harness, probe
or provider request, and the source package remains checkout-only under the existing sdist policy.

Fresh confirmation is this project's no-reuse design choice.
[Dwork et al.](https://proceedings.neurips.cc/paper_files/paper/2015/file/bad5f33780c42f2588878a9d07405083-Paper.pdf)
discuss the risk of adaptively reusing a holdout; that work does not establish the independence,
stationarity or validity assumptions for model-call samples here. The contract prohibits reuse and
outcome-dependent retries. No new inferential baseline-sharing policy is introduced.
