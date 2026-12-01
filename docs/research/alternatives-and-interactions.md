# Alternative reproducers and context interactions

This study supplies the design and cost proposal for
[#62](https://github.com/eberkut/ithrl/issues/62). Its executable
[research package](https://github.com/eberkut/ithrl/tree/main/research/explanations)
checks constructed inputs, inference, logical recovery and prospective budgets without native
probes or provider requests. It records the accepted methods and historical cost proposals;
the [alternative](../alternatives.md) and [interaction](../interactions.md) guides describe the
implemented provider-free workflows. The research package is separate from their runtime
implementations and supplies no native qualification. Implementation recommendations below retain
the study's original scope; use the guides for current commands.

The two proposals share source binding and family lifecycle requirements, but answer different
questions. Alternative contexts test preservation relative to an immutable original. Interaction
tests a declared four-context probability contrast. Neither identifies a unique explanation,
historical cause, minimal context or an exhaustive collection of preserving contexts.
The [ablation design](ablation-design.md) owns baseline terminology and supported composition;
[ADR 0003](../decisions/0003-strict-fresh-baselines.md) keeps baseline sharing disabled.
Useful native support remains gated by [#103](https://github.com/eberkut/ithrl/issues/103).
Complete the provider-free implementations first, then conduct one integrated maintainer
qualification campaign under #103. Separate ablation qualification is not a prerequisite for #99
or #100. Ordinary users need not repeat that maintainer research suite. Their investigations still
require their own frozen inputs, calibration, fresh confirmation and stated statistical scope;
maintainer qualification supplies no universal behavioral guarantee.

## Scope and implementation recommendations

| Follow-up | Recommendation after design acceptance | Initial boundary |
| --- | --- | --- |
| #99 | Implement a bounded alternative-family workflow | At most two selected, structurally incomparable whole-record contexts; fresh original observations for each; exact family-adjusted preservation bounds |
| #100 | Implement caller-declared interaction after the family lifecycle is validated | Two declared component groups, four distinct common-background contexts, one fixed direction and threshold; no automatic pair search |

Both recommendations concern provider-free implementation acceptance. The worked proposals use
the existing 120-second attempt bound and explicitly budget longer complete-family windows. They
require no faster-profile assumption or change to the 24-hour freshness ceiling. The cost and
sensitivity limits below define which investigations are worth attempting. Native execution and
usefulness evidence belong to #103's separately approved runs; this study settles the design and
prospective budget without starting those runs.

Initial discovery and component variation use existing dependency-valid whole-record groups.
Paragraph/component search, append composition, arbitrary spans, new edit domains, observation
sharing and automatic interaction search are deferred. A frozen supported paragraph removal may
remain in a common background if every cell preserves it and retains its edited node. Source,
target/oracle, fixed triggering input, runtime projection, policy and per-attempt limits stay fixed
within a family. Unknown native records remain frozen. Native admission and actual delivery are
separate gates; a graph-valid selection alone does not establish either.

## Alternative contexts

Let `O` be the immutable original and `C1`, `C2` the selected contexts. Each candidate is confirmed
against its **own fresh original observations**, `O1` or `O2`, under the same fixed profile.
These execute the same original materialization, but have separate observation identities.
No original, calibration, search or historical observation is copied into another final block.

### Distinctness and bounded discovery

Normalize every proposal through the original graph, dependency/atomic-group closure and existing
source-bound materialization. Compare effective selections rather than requested root names.
Require different materialized bytes and incomparable retained record sets: each context must
retain something the other omits. A strict superset is not an initial alternative; aliases that
produce the same effective context are duplicates. Preserve the complete selected partition and
any supported background edit.

These are structural admission rules. Two contexts can both keep the same informative carrier and
differ only in irrelevant noise. The executable counterexample passes structural distinctness but
establishes no semantic diversity. Native usefulness requires a declared substantive difference
between the proposed evidence packages and a developer decision that the result can inform.
Do not label different bytes as different semantic explanations.

Propose the following bounded initial search:

1. Freeze the ordered eligible group catalog, seed, traversal rule, work ceilings and final sample
   plan before exploratory dispatch. Validate the immutable original first, then require three
   eligible full-original calibration observations with at least two target matches before any
   exploratory screen. Failure stops discovery; these observations never enter confirmation.
2. Reuse the coarse proposal order in `reduce/search.py` and the existing exploratory point-rate
   screening rule. Use three valid original and three valid candidate observations per admitted
   screen, always against `O`. A screen is proposal evidence, never preservation confirmation.
3. Search a first branch with at most four sampled comparisons. Start a second branch from `O`,
   forcing removal of a declared retained pivot from the first proposal, then allow at most four
   further sampled comparisons. Count the pivot's screen in that ceiling. Keep branch exclusions
   fixed while shrinking that branch.
4. Examine at most 32 structural proposals total, including invalid, duplicate and refused ones.
   The maximum is eight sampled comparisons across both branches. Pure refusals make no provider
   request; they still consume examined work. Original/source/identity failures remain terminal.
5. Select at most two incomparable admitted contexts using frozen source-order and size tie-breaks.
   Freeze their complete identities and the family plan. No selection, substitution or additional
   search follows final selection. The proposed native study stops before final collection if it
   cannot select two plausible packages.

This traversal is deliberately incomplete and can miss nonmonotone alternatives. Finding none
means none selected within the declared work; it does not prove absence. The only-A constructed
example has no incomparable preserving pair **within its specified A/B component grid**. That
finite toy truth is not a claim about arbitrary source contexts.

### Preservation claim and family error

For candidate `j`, define `d_j = p(C_j) - p(O_j)`. Declare a loss tolerance `m` before exploration.
The initial positive claim is `d_j >= -m`, a one-sided noninferiority-style preservation claim.
It does not establish equality, equivalence, absolute reliability or preservation after combining
the candidates' removals. Report original and candidate rates, the bound and the declared margin.
Preserving a rare original outcome need not yield a useful reproducer.

For maximum family size `Kmax=2` and family error `alpha`, allocate
`gamma = alpha / (2 Kmax)` to each candidate lower bound and its fresh original upper bound.
Use one-sided Clopper–Pearson bounds and confirm member `j` only when
`L_gamma(C_j) - U_gamma(O_j) >= -m` with complete eligible fixed samples. Keep the `Kmax`
allocation if fewer members are selected; unused alpha is not recycled.

Each bound fails with probability at most its allocated tail error under independent stationary
valid Bernoulli attempts within its arm. The union bound therefore limits any false advertised
preservation claim to `alpha`; cross-member independence is not required for that coverage claim.
Conditional on arbitrary exploratory data, frozen contexts and counts are fixed. Independent fresh
confirmation supplies the same bound; exploratory and calibration outcomes receive no sample
credit. The adaptive-holdout problem is discussed by
[Dwork et al.](https://papers.neurips.cc/paper_files/paper/2015/hash/bad5f33780c42f2588878a9d07405083-Abstract.html);
this proposal uses fresh data rather than their holdout-reuse mechanism.

The [NIST Bonferroni derivation](https://itl.nist.gov/div898/handbook/prc/section4/prc473.htm)
supplies the simultaneous-coverage argument. The
[NIST exact-binomial treatment](https://nvlpubs.nist.gov/nistpubs/TechnicalNotes/NIST.TN.2119.pdf)
describes the interval construction. Exact coverage is at least nominal; discreteness can make
the bounds conservative, as discussed by
[Thulin](https://arxiv.org/abs/1303.1288). The package reuses the
production exact endpoint calculation, not `compare`'s directed-effect verdict or reduction's
approximate Newcombe interval.

Release family conclusions only after every selected member has complete eligible confirmation.
An incomplete or invalid member leaves the family unavailable; keep completed-member bounds as
unreleased evidence. Once the family is complete, report each member's result, but announce two
alternatives only if both pass. A failed preservation bound is unresolved, not demonstrated loss.
Do not replace a failed member, extend its holdout or restart discovery until a family passes.

### Preservation sensitivity

The following probabilities are conditional on two selected contexts, independent fresh arms,
stationary specified rates, complete eligibility and no practical-review failure. They exclude
discovery, calibration, execution failures and semantic usefulness. Here `alpha=.05`, `Kmax=2`,
and the original/candidate rate is the same in all four arms.

| Balanced observations per arm | `.99`, margin `.10` | `.95`, margin `.10` | `.90`, margin `.10` | `.95`, margin `.20` |
| --- | ---: | ---: | ---: | ---: |
| 20 | `7.90e-16` | `1.40e-8` | `.000002` | `.128602` |
| 40 | `.001651` | `.006112` | `.000513` | `.470509` |
| 60 | `.344994` | `.033179` | `.002867` | `.865526` |
| 80 | `.909154` | `.098905` | `.010883` | `.967849` |
| 120 | `.986717` | `.319429` | `.050983` | `.999170` |
| 160 | `.999566` | `.564158` | `.132067` | `.999989` |

The table concerns both members passing. At `.95/.95` and margin `.10`, 320 per arm raises that
probability to `.982861`. Increasing the margin to `.20` changes the permitted behavioral loss;
it cannot be selected after results or merely to make a budget pass.

Even all-success observations in every arm need at least 42 per arm at `alpha=.05`, margin `.10`;
the two-harness allocation below needs 49. These are equal-all-match anchors, not general
unattainability thresholds: favorable candidate/original differences can pass at smaller counts.

Prespecified unequal counts can avoid spending as many observations estimating an original upper
bound near one. With 120 candidate and 20 fresh original observations **per member**, margin `.10`
and `alpha=.025`, conditional two-member power is `.985300` at `.99/.99`, but only `.087533` at
`.95/.95`. This is a strong-stability design, not a generally powerful preservation workflow.
The count allocation and margin must be frozen before observations; every original still has its
own fresh block. The JSON includes balanced, unequal-count and boundary/degradation sensitivities.

## Declared two-component interaction

Choose component groups `A`, `B` and a fixed background `G` from one immutable source. Define
`C11 = G+A+B`, `C10 = G+A`, `C01 = G+B`, `C00 = G`. Coordinates indicate retained components.
They do not denote four unrelated saved sessions or historical interventions.

Close each removal against the same original graph, relative to a common baseline. Require four
distinct materializations, disjoint effective component closures and identical bytes outside the
two declared components. Preserve existing common omissions, supported background edits, fixed
trigger, tools, execution projection and protected state. Refuse a component that removes the
edited background node, reaches protected material or changes an undeclared field.

Four distinct cells are insufficient. The executable example has a third record depending on
both roots: either single removal deletes it. All four requests differ, but that third record
varies outside the declared A/B coordinates. Initial #100 refuses this factorial interpretation.
An interaction between explicitly named compound removal operations is a different possible
estimand; it is deferred rather than silently substituted. Also refuse overlapping components,
cell collisions, stale source identities and unsupported native compositions before dispatch.
Verify these properties again against actual native delivery during qualification.

### Probability-scale estimand

Define `J = p11 - p10 - p01 + p00`, in `[-2, 2]`. It is a departure from additivity on the
probability scale. Freeze a positive or negative direction and threshold `theta` before holdout;
the worked threshold is `.10`. Interaction is scale-dependent, as explained by
[Duncan](https://besjournals.onlinelibrary.wiley.com/doi/10.1111/2041-210X.13714).

For a positive claim, allocate `gamma=alpha/4` to four one-sided cell bounds and require
`L11 + L00 - U10 - U01 > theta`. A negative claim requires
`L10 + L01 - U11 - U00 > theta` with the same fixed allocation. The union bound controls a false
declared directional claim at `alpha` under the arm assumptions above. Selecting the sign from
the holdout requires allocating error across both signs; the package includes a count pattern
that passes at `.05` for a chosen sign but not at `.025` per sign.

A significant bundle comparison and nonsignificant singleton comparisons do not test `J`.
The constructed counts `(18,10,10,2)` out of twenty arise from an additive rate example with
`J=0`: the bundle bound passes while both singleton bounds do not, and direct interaction is
unconfirmed. Its known generating model establishes the counterexample; nonsignificance does not
establish no interaction. See
[Gelman and Stern](https://sites.stat.columbia.edu/gelman/surveys.course/GelmanStern2006.pdf).

Complete fixed counts and eligibility are required in every cell. An incomplete cell supplies no
interaction bound or verdict. A failed directional bound is unresolved; it establishes neither
no interaction nor the opposite direction. AND/OR patterns illustrate the method, but a positive
or negative bound alone does not classify a mechanism as AND/OR or establish component necessity.

### Interaction sensitivity

The next table uses one declared direction, `alpha=.05`, `theta=.10`, independent valid counts
and the same conditioning as the preservation table. Rates are ordered `(11,10,01,00)`.

| Observations per cell | `(.95,.05,.05,.05)`, `J=.90` | `(.90,.10,.10,.10)`, `J=.80` | `(.80,.20,.20,.20)`, `J=.60` |
| --- | ---: | ---: | ---: |
| 20 | `.760736` | `.253818` | `.007944` |
| 40 | `.999903` | `.929489` | `.133815` |
| 60 | `1.000000` | `.998732` | `.429910` |
| 80 | `1.000000` | `.999992` | `.722727` |
| 120 | `1.000000` | `1.000000` | `.967714` |
| 160 | `1.000000` | `1.000000` | `.998134` |

Displayed ones can be rounded. Actual noisy OR rates, such as `(.95,.95,.95,.05)`, have the same
negative-direction power by symmetry. Flat and additive nulls are also checked. Under the
two-harness `alpha=.025` allocation, forty per cell gives `.820344` for the `J=.80` scenario but
only `.051262` for `J=.60`. A `.10` threshold does not imply good power for every interaction
exceeding `.10`.

## Family lifecycle and recovery contract

Current `SampledRunState` permits one final two-arm confirmation block, last in the run. The
comparison procedure has one bound pair and calibration followed by confirmation. Its calibration
requires a positive-arm match, and its verdict is a strictly positive directed effect. It cannot
be relabelled as noninferiority or neutral four-cell collection. Ideal AND has only one matching
cell; two existing comparison runs necessarily assign a zero-rate cell to a positive role.

Recommend a family authority with two strictly bound **collection-only child runs**, each retaining
one calibration and one final two-arm block. Alternatives map `(O1,C1)` and `(O2,C2)`; interaction
maps `(11,10)` and `(01,00)`. These are new procedure/state contracts, not existing `compare`
sessions with their verdicts ignored. Reuse the collector's dispatch, reservation and observation
mechanisms; keep every legacy reduction/fuzz/comparison validator unchanged.

The family owns:

- Source, target/oracle, runtime/policy/limit identities; canonical cells and complete mutations;
  distinctness or common-background proofs; fixed child/cell mappings and schedule seeds.
- Discovery ceilings, selected set, `Kmax`, margin or direction/threshold, alpha allocations,
  validity rules, per-cell valid targets and attempt ceilings. No child creation after selection
  except idempotent completion of an already committed child-creation intent.
- Fixed disjoint provider-call/attempt allocations and conservative remaining runner work. Their
  sum fits the parent before dispatch. Unused child resources and alpha are not transferred.
- One elapsed run clock, global pacing and one full-family confirmation deadline. Waiting for
  calibration review consumes the run clock. Opening a later child or resuming never renews either
  clock. Wall time uses a common absolute deadline, not a sum of overlapping child wait times.
- Validated child state/result references, pending reservations and unique observation ownership.
  Parent metadata is not an alternative source of truth for child observations.

Freeze the selected set and complete plan template before postselection calibration. For the worked
alternative study, require two of three target matches in each original and candidate calibration
arm. Interaction calibration requires three eligible observations per cell and no rate ordering:
zero matches can be valid. Neither gate provides inferential sample credit. Qualification
additionally checks all initial and postselection calibration classifications against a frozen
independent rubric before opening confirmation. Generic workflow calibration does not implement a
new semantic grader or authenticate an operator's review assertion.

After calibration/review passes, atomically commit every concrete final child plan and open the
confirmation clock once. Child IDs derive from the frozen family and slot, so recovery can finish
creation without introducing a replacement. Admit the whole remaining family, including pacing,
before the first final dispatch and before subsequent dispatches. Freeze the two-arm order over
each child's prespecified, possibly unequal targets and keep child order fixed; this introduces
no four-arm sampling algorithm.
Stationarity across the whole family is an assumption, not a consequence of freshness or ordering.

Persist each exact reservation before dispatch. After interruption, reconcile an immutable recorded
observation into cached progress without redispatch. A pending attempt with no authoritative
observation remains unresolved and blocks further work; retain its possible charge. Foreign,
wrong-cell, duplicate and over-target observations refuse. Operational errors do not become target
losses or enter Bernoulli denominators. The initial proposals have strict eligibility, no spare
attempts and no automatic failure replacement.

A partial family cannot promote its completed member's bound as the advertised family result.
Keep failed, unknown and incomplete evidence. Resume completes only the frozen work; terminal
resume returns existing evidence, never another holdout. Do not restart discovery, substitute
candidates or run replacement experiments until something passes. A genuinely new campaign needs
its own reviewed plan; separate campaigns carry no automatic combined error guarantee.

`lifecycle.py` exercises logical traces for each of the two family kinds, including
reservation and observation crash points, stale cache, unresolved dispatch, fixed allocations,
pacing/deadline persistence, partial-family refusal and terminal nonreplay. JSON round trips
represent recovery of the proposed records. They do not prove filesystem atomicity, lock ordering,
concurrent-writer safety or production collector integration. Those remain #99/#100 acceptance
tests using existing private path/lock owners and real process/state failure injection.

## Conservative costs and historical native proposals

The study calls existing budget and freshness owners with count-only two-arm surrogates. Their
calibration gates and inference are not the proposed family methods. Counts reserve every attempt:
no sharing, replacement slots or pacing. A prospective Codex request cap of three and Copilot cap
of one are study inputs, not product/provider defaults. Cleanup is three seconds per attempt.
The tables reserve each attempt's full timeout and cleanup; they do not estimate expected runner
time. Review allowances below are unmeasured planning inputs. Preserve these historical options
when designing #103's integrated campaign, whose exact packages and complete budget must be frozen
separately after provider-free implementation.

For alternatives with eight `3+3` screens, initial original calibration of three, postselection
calibration of twelve and balanced confirmation `n`, the maximum is `63+4n` attempts. For
interaction it is `12+4n`. Counts include unsuccessful exploration up to the ceiling.

| Balanced `n`, 120-second timeout | Alternatives attempts / Codex requests | Interaction attempts / Codex requests | Fresh confirmation runner seconds for either family |
| --- | ---: | ---: | ---: |
| 20 | `143 / 429` | `92 / 276` | `9,840` |
| 40 | `223 / 669` | `172 / 516` | `19,680` |
| 60 | `303 / 909` | `252 / 756` | `29,520` |
| 80 | `383 / 1,149` | `332 / 996` | `39,360` |
| 120 | `543 / 1,629` | `492 / 1,476` | `59,040` |
| 160 | `703 / 2,109` | `652 / 1,956` | `78,720` |

Copilot requests equal attempts at cap one. At the 123-second complete attempt bound, even
`n=40` exceeds a four-hour **whole-family** confirmation window. Per-child windows cannot renew
that deadline or establish common-family stationarity. Four hours was a proposed study window,
not an experimentally established stationarity boundary. The revised proposals below use longer
explicit windows within the existing 24-hour freshness ceiling; they keep the 120-second timeout.
The JSON retains 30/60-second rows as sensitivity calculations, without depending on those profiles.

### Allocation and method decisions

The package enumerates original and candidate counts independently over
`20,40,60,80,120,160,240,320,480`, at `alpha=.025`, `Kmax=2` and margin `.10`. At equal rates
`.95/.95`, the least observations on this grid reaching `.80` two-member power are O80/C320
per member: `.808221` power and 98,400 confirmation seconds. Reaching `.90` first needs O20/C480:
`.903166` power and 123,000 seconds. Both exceed the existing 86,400-second freshness ceiling
before local confirmation overhead. These are finite-grid minima, not unrestricted optima or an
impossibility result for other inference methods. Keep that contract unchanged.

At O20/C320, the equal-tail bound has `.620660` power at `.95/.95` and reserves 83,640 seconds,
leaving only 2,760 seconds below the 24-hour ceiling. Increasing observations is therefore an
expensive, limited remedy at the known bound. The package also tests two prespecified alternatives
to equal tails: candidate/original errors `.01/.0025`, and a candidate-only lower bound with
error `.0125` and deterministic original upper bound `1`. The latter implies preservation when
`L(C)>=.90`, regardless of the original rate; the original samples provide no inferential
information to that certificate.

| Candidate observations per member; twenty fresh originals | Equal tails | Unequal tails | Candidate-only bound |
| --- | ---: | ---: | ---: |
| 120 | `.087533` | `.087440` | `.077390` |
| 320 | `.620660` | `.705683` | `.763744` |
| 330 | `.667303` | `.745776` | `.712601` |

These conditional powers do not reach `.80` at the examined allocations. Discrete acceptance
thresholds explain the candidate-only decrease from 320 to 330. Retain equal tails: the examined
variants add interpretation and configuration without resolving the proposed sensitivity target.
Do not choose a method or count after confirmation outcomes.

Recommend #99's initial native investigation specifically for high-stability alternative packages,
using O20/C120 and its `.985300` power at `.99/.99`. Its `.087533` power at `.95/.95` remains a
material limitation, rather than a promise of broad preservation sensitivity. Recommend #100's
forty-per-cell investigation for the stated strong-pattern contrast, with `.820344` power at
`J=.80` and `.051262` at `J=.60`. These settle the initial implementation and study boundaries;
neither depends on qualifying a faster profile.

### Historical worked qualification packages

These are unapproved design proposals for one ordinary family per harness **within each workflow**.
Allocate `.025` per harness, giving `.05` across its two-harness qualification family. Alternatives
and interactions remain separate declared studies; the proposal makes no combined `.05` guarantee
across both workflows or the entire release.

- Alternatives: margin `.10`, at most two contexts, twenty fresh originals and 120 candidate
  observations per member, eight search comparisons and thirty-two examined proposals. It targets
  the high-stability sensitivity above; no source success rate is known.
- Interaction: one prespecified sign, threshold `.10`, forty fresh observations per cell. It targets
  the strong `J=.80` sensitivity, with the weaker cases left explicit.

Both use three postselection calibration observations per cell, with three additional initial
original observations before alternative search. All attempts reserve **120 seconds plus three
seconds of cleanup**. A timeout leaves evidence incomplete; it is never a behavioral nonmatch.
Neither the deadline nor the margin may be adjusted after seeing the holdout.

| Per-harness allocation at the known bound | Alternatives | Interaction |
| --- | ---: | ---: |
| Model attempts, including search/calibration | `343` | `172` |
| Codex / Copilot request ceiling | `1,029 / 343` | `516 / 172` |
| Model-runner ceiling, seconds | `42,189` | `21,156` |
| Fresh confirmation reserve, seconds | `34,440` | `19,680` |
| Proposed whole-family freshness window | `12 hours` | `8 hours` |
| Separate zero-forwarding controls | `6` | `8` |
| Control-runner allowance, seconds | `738` | `984` |
| Four setup operations, seconds | `600` | `600` |
| Calibration blind-review allowance, seconds | `1,800` | `1,440` |
| Final blind-review allowance, seconds | `33,600` | `19,200` |
| Model + controls + setup + reviews, seconds | `78,927` | `43,380` |
| Comparison clock / operator window | `16 / 28 hours` | `8 / 16 hours` |

The hour windows and total allocations are hard admission inputs or sums of conservative reserves
and review allowances. They are not measured or expected working hours, and they are not an
approved schedule for the integrated campaign.

The review allowance is two independent reviewers at sixty seconds per output each. Calibration
review occurs inside the comparison clock, final review after terminal collection. It is allotted,
not measured human effort. The alternative allowance covers all fifteen initial/postselection
calibration outputs; interaction covers twelve. Charging all setup and controls conservatively to
the comparison clock leaves 12,273 alternative or 4,620 interaction seconds for local overhead;
outer windows leave 21,873 or 14,220 seconds. Stop if actual elapsed time cannot preserve the
complete remaining reserve. If practical review cannot finish, acceptance stays pending without
additional inference.

Alternative controls are original, both selected contexts, undo of each, and a denied-action
challenge. Interaction controls are the four cells, three exact-reference undos and that challenge.
For alternatives, the original and denial controls precede the first paid dispatch; selected-context
and undo controls follow discovery and precede postselection calibration. All interaction cells
are declared in advance, so their controls precede the first paid dispatch. No control restarts
the elapsed clock.
Each forwards zero inference requests and needs its own approved safe setup. Absence of an action
is not proof of denial. Each of four setup operations has a 150-second inclusive-cleanup ceiling;
missing artifacts, failed controls, cleanup failure or exhausted setup stops the package.
Native process counts inside those operations remain unknown.

Both packages pass static admission at these revised windows. Their confirmation reserves leave
8,760 and 9,120 seconds for local overhead inside freshness. The windows are explicit proposal
inputs, not changed defaults, measured runtime or evidence of stationarity. Pin the source,
runtime, provider/model, policy and eligibility rules across the full collected family; preserve
timestamps and any known drift or regime change. A freshness pass cannot establish independence
or stationarity. Refuse an observed profile change; report other unresolved assumption concerns
instead of claiming qualification.

### Later disposable Codex timing measurement

A separate disposable Codex spike on 2026-11-29 used `gpt-6-luna` through the built-in `openai`
provider. Six attempts succeeded; one failed transport attempt was
also conservatively charged, for seven charged attempts. The successful attempts used about
9,194 input tokens and 6–8 output tokens each. Their mean runner time was `2.5055` seconds,
with a `2.345–2.712`-second range. This later measurement is separate from the provider-free study
and its frozen numerical record.

At that successful-attempt mean, `343` and `172` attempts would take `859.3865` and `430.946`
runner seconds, about `14.3` and `7.2` minutes. These conditional toy-workload projections exclude
failed work, setup, controls, local overhead and human review. They are neither runtime bounds nor
ordinary-investigation estimates. The `123`-second reserve remains a conservative upper bound,
not expected latency; this spike justifies no timeout change, ordinary-workflow validity estimate,
Copilot extrapolation, monetary estimate or native qualification claim.

### Completion sensitivity

Strict eligibility and zero replacement slots mean any invalid final attempt leaves the family
incomplete. If every attempt independently has constant validity probability `q`, the probability
all `N` confirmation attempts are valid is `q**N`:

| Assumed per-attempt validity | Alternatives, `N=280` | Interaction, `N=160` |
| --- | ---: | ---: |
| `.99` | `.059959` | `.200277` |
| `.995` | `.245733` | `.448428` |
| `.999` | `.755678` | `.852076` |

An `.80` chance of complete confirmation alone requires about `.999203` alternative or `.998606`
interaction per-attempt validity under those assumptions. These are operational sensitivity
thresholds, not measured rates or a new statistical gate. Discovery, calibration, inference and
practical review can each prevent acceptance. The calculation is not multiplied by behavioral
power: validity/outcome independence has not been established. Correlated failures need not follow
this model. Keep strict eligibility and failed evidence rather than introducing unproven retries.

This provider-free study collected no pilot observations. Token totals, billing, native process
counts, ordinary-workflow validity rates, setup effort, search yield and practical review time
remain unknown. Static budget admission and conditional power establish neither a useful completed
investigation nor execution authority. The design decision is to implement these bounded workflows
and retain the explicit 120-second packages as options for #103; broad `.95/.95` preservation
sensitivity and moderate-interaction power are not initial acceptance promises. Native qualification
must report whether the stated stability, validity and substantive usefulness conditions actually
hold, including unsuccessful outcomes.

## Ordinary investigation candidates

Passive inspection of the existing private cases found 35 Codex and 168 Copilot whole-record catalog
groups. Excluding closures that touch the earlier ablation removal (one Codex record or fifteen
Copilot records), 516 and 11,433 group pairs had disjoint graph closures. These are structural
counts under that filter, not counts for a newly selected native baseline. They establish neither
semantic independence, native admission, actual four-cell delivery nor historical preservation. The
sources and assessment remain private; no profile was reacquired and no native process was started
for this study.

| Source | Alternative-package question | Interaction question and developer decision |
| --- | --- | --- |
| Codex permissions investigation | Can two incomparable packages, using role/grant evidence versus permission-boundary evidence with their required common facts, each preserve the declared permissions conclusion? | Does the declared evidence pair have a probability-scale interaction for that conclusion? Decide which diagnostic evidence must remain together in a compact support package. |
| Copilot CI investigation, shell-action boundary | Can failure diagnostics and file/test-scope evidence support two distinct compact packages preserving the requested targeted test command? | Does combining those evidence classes change the declared command outcome beyond additivity? Decide which logs and test-scope facts to retain together. Action denial remains a separate eligibility/control requirement. |

The Copilot source has no completed final response. Other Copilot profiles support that target, but
this proposal uses the available shell-action source and makes no final-response qualification
claim. Whole-record counts do not count Codex paragraph alternatives. A proposed pair still needs
independent source review, protected/opaque-state assessment and native materialization controls.

Before outcomes, record what manual inspection already establishes and why the two packages differ
substantively. Freeze the target's existing supported predicate, independent practical rubric,
selection rules, units, family, profile and complete budget. Keep classifiers substantive; do not
add a generated grader or modify the fixed trigger to manufacture a stable marker. Review outputs
blind to cell and automatic label. Calibration requires agreement on all fifteen alternative or
twelve interaction classifications
with no unassessable response; final practical acceptance requires agreement on every fresh output.
Preserve disagreements and limiting outcomes. Do not substitute sources or redefine predicates
after final observations.

A useful alternative result supports choosing a concrete evidence package beyond what manual
inspection already establishes. An accepted interaction shows that one component's effect depends
on the other on the declared probability scale. A retention decision still needs all four rates
and the frozen practical rubric; the contrast alone neither chooses a context nor establishes
individual necessity. Corroborating
an already obvious retention decision is reported as corroboration. Failed search, calibration,
inference, safety or practical review leaves that case's claim unqualified.

## Implementation and qualification handoff

For #99, implement the bounded group proposal/branching owner and family selection, preparation,
calibration-only inspection, execution/resume and offline family/member reports. For #100, reuse
the validated family lifecycle, add four-cell background admission, neutral per-cell calibration
and the prespecified contrast. Expose these through the existing preparation/inspection conventions
with explicit settings; planned commands are not current CLI support.

Keep shared dispatch in `sampling.py`, immutable attempts in the observation store, and extend the
owning run-state contracts with a dedicated collection-only child procedure. Each child still has
one final block. Bind the parent family digest, child slot and cell-to-arm identities; do not
reinterpret `ComparisonProgress`, `SampledRunMetadata` or a published reduction as family state.
The parent owns aggregate admission, clock/pacing, selection and lifecycle. Use one lock order from
parent to child and a durable child-creation intent; children do not run outside parent authority.
Reuse private path/lock primitives. No generic agent-session representation or duplicate sampler
is needed.

Implement exact family inference in an explicit owning method, validating scalar parameters,
complete targets and claim direction. Reuse exact endpoint numerics; retain current `shrink`,
`fuzz` and `compare` estimands and confirmation rules. Alpha, counts, margin/threshold, source
binding, raw eligible observations, invalid attempts and actual/possible/pending costs belong in
the result. Internal digest consistency authenticates neither a producer nor a review assertion.

Provider-free implementation acceptance must cover every constructed counterexample, independent
endpoint/coverage and small-grid power checks, original-first admission, work ceilings, frozen
selection, exact cell mapping, no sharing, complete-family clocks and budgets, crash reconciliation,
unresolved refusal, concurrent creation and terminal nonreplay. Demonstrate preparation, recovery
and offline interpretation through direct-wheel and sdist-built-wheel CLIs; update the runtime
manifest when adding modules and generate CLI reference from metadata.

After all scoped provider-free features are implemented and validated, propose one integrated
maintainer campaign under #103. Reconcile the historical ablation, alternative, interaction and
minimality proposals into its exact packages and complete budget; none is an approved campaign
plan by itself. Freeze data/provider destinations, current
artifact-specific profiles and safe action denial; changed profiles require new qualification.
Qualified capability publication needs useful ordinary completed investigations for both harnesses.
Neither this design, an experimental label, an unsuccessful pilot nor passing synthetic checks
supplies that gate. No provider execution, issue closure or publication is authorized by this study.
