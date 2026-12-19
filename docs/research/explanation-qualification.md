# Explanation workflow qualification

**Preserving an identifier did not reliably preserve useful advice.** All 49 answers from the
second [ordinary Codex alternative](#ordinary-codex-investigations) named the target repository.
One reviewer judged 35 of those answers inadequate for the decision. The other judged 34
inadequate.

The [December 2026 study](https://github.com/eberkut/ithrl/issues/103) tested alternative
discovery, declared interactions and single-removal ablation. All three detected the intended
effects on the [controlled task](#what-the-controlled-task-established). None produced a complete,
useful investigation through the installed CLI on ordinary sessions across both
[Codex](#ordinary-codex-investigations) and [Copilot](#ordinary-copilot-investigations).
Some runs stopped before confirmation finished. Others preserved the literal target while
losing essential advice.

Use the [provider-free workflows](#what-users-can-run-offline) for these three investigations. The
[supported comparison profiles](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs)
remain unchanged.

## Tested profiles

The studies used `gpt-6-luna` through OpenAI/ChatGPT Codex and managed GitHub Copilot. The main
controlled profiles used Codex CLI `0.177.4` and Copilot CLI `1.0.125` with SDK `2.0.9` on
Python `3.12.16`. Later ordinary Copilot repair and interaction studies used CLI `1.0.127`.

The initial qualification wheels came from
[`22ac33a`](https://github.com/eberkut/ithrl/commit/22ac33a96163645e979bd375456eb8a90a66537b).
Controlled Copilot runs used a local build with startup protocol fixes. Ordinary Codex
alternatives used a build with grouped removals, and the corrected ablation used one that
protected the task. The revised ordinary Copilot studies used a local instruction replay fix.
Each result applies to its recorded build and inputs. The [later smoke checks](#live-smoke-checks)
tested individual requests on an updated wheel.

## How to read the practical reviews

For literal targets, two review agents independently judged each answer against the evidence
available to the responding agent. The records do not establish the reviewers' model identities.
The controlled interaction packets withheld arm labels, literal outcomes and the other
reviewer's judgments. Reviewers could infer the arm from the evidence.
Final reviews retained disagreements and uncertainty. No practical label removed an eligible
answer from the literal analysis.

Calibration decisions depended on the study. Controlled Copilot comparison and interaction
required both reviewers to pass every calibration answer. The first controlled Codex interaction
stopped at that gate. Before fresh calibration, the revised study required both reviewers to
approve the measurement and the usefulness of the comparison, allowing individual answer
failures. The ordinary Codex interaction, alternatives and corrected ablation used that same
distinction.

## How to read the bounds

Each contrast uses one-sided Clopper–Pearson bounds on match probabilities. For a lower
bound on a difference, subtract the second rate's upper bound from the first rate's lower
bound. Reverse the endpoints for an upper bound.

- [Removal and repair](ablation-design.md) compare the context with the evidence against
  the context without it. Each endpoint receives `α/2`.
- [Interaction](alternatives-and-interactions.md) measures `J = p11 − p10 − p01 + p00`.
  Each cell receives `α/4`. The controlled studies required the lower bound on `−J` to exceed 0.10.
- [Alternatives](alternatives-and-interactions.md) compare each candidate with its own
  original. Each endpoint receives `α/4` for the two candidates. Preservation requires a
  lower bound of at least −0.20.
- [Single-removal minimality](single-removal-minimality.md) requires preservation and an
  upper bound below −0.20 for every eligible neighbor compared with its own original.
  Each comparison uses `α/2` per endpoint. The claim excludes protected records and the
  fixed question and establishes no global optimum.

Unless specified, each study used `α=.05` for its declared claim or family and assumed
independent, stationary attempts under its frozen procedure. There is no combined campaign
error guarantee.

An execution failure leaves the behavioral outcome unknown. The sensitivity calculations
below ask whether a bound would hold even if every missing outcome went against the claim.
They add no observations to the CLI result.

## What the controlled task established

An authored debugging task supplied a function definition (A), a failing test (B), both or
neither. The question stayed fixed. The target was literal function identification in the final
answer. Counts below use fresh confirmation only. Calibration and discovery supplied no
confirmation samples.

With the implementation, a useful diagnosis explained why a nonempty string enabled retries
even when it represented false. With only the test, reviewers expected the observed mismatch
and a clear distinction between observation and hypothesis. With neither source, asking for
evidence could pass. Unsupported claims of execution or verification counted against an answer.

Interaction counts follow the order both, A alone, B alone, neither. All four cells had
30 observations. Each alternative had a separate 3/3 original. Each minimality comparison
had a separate 20/20 original.

| Workflow | Harness | Fresh matches and bounds | Practical review |
| --- | --- | --- | --- |
| Full-original ablation | Copilot | Both 12/12, neither 0/12. Loss lower bound 0.3882 at `α=.025`. | Both reviewers passed all 24 answers. Acknowledging missing evidence could be useful. |
| Interaction | Codex | 30, 30, 30, 0. `J=−1.00`, lower bound on −J 0.5923. | 117 joint passes, one joint failure and two disagreements. |
| Interaction | Copilot | 30, 30, 27, 0. `J=−0.90`, lower bound on −J 0.4382. | 116 joint passes and four failures with B alone. |
| Alternatives | Codex | 60/60 and 59/60. Lower bounds −0.07043 and −0.10170. | 109 joint passes, ten joint failures and seven disagreements. |
| Alternatives | Copilot | 140/140 twice. Both lower bounds −0.03082. | Both reviewers passed all 286 answers. |
| Single-removal minimality | Both | On each harness A alone matched 60/60, its sole eligible whole-record neighbor 0/20. Preservation lower bound −0.05963, neighbor upper bound −0.66313. | Both reviewers passed all 120 core answers per harness. They flagged ancillary inaccuracies in 14 Codex and two Copilot answers. |

Completed controlled studies checked delivered inputs, model and policy, action denial,
unchanged protected state and cleanup. Direct wheels and wheels built from source distributions
reproduced the completed reports through offline inspection and terminal resume without new
inference. Reopening completed results does not establish recovery from failed dispatches.

## Ordinary Codex investigations

The earlier [semantic ablation](../measurements.md#retained-context-semantic-ablation) on
CLI `0.174.0` found 11/12 passes with retained evidence and 0/12 after removal, including two
uncertain answers in the denominator. The lower bound was 0.3506 under the amended review
procedure. The native completion result remained inconclusive. The separate research grader
assessed whether the answer supported a decision.

The later investigation asked whether the answer named a repository relevant to a recommendation.
Practical review assessed whether the recommendation followed from the supplied evidence.
Quoting or rejecting a repository name could satisfy the literal target. Claiming an inspection
or successful validation without evidence could fail practical review.

- **Retained-context ablation.** Matches fell from 11/12 to 0/12 after removal, with a lower
  bound 0.2673 at `α=.025`. Reviewers jointly passed ten reference answers and four removal
  answers, disagreeing on four removal answers.
- **Interaction.** A repository readback and earlier advice derived from it supplied overlapping
  evidence. The CLI stopped on a timeout after 21 valid confirmation answers. A private
  continuation collected only the 98 untouched slots. Both, readback alone, advice alone and
  neither matched 29/29, 29/29, 23/30 and 0/29 available answers. Timeout, transport and local
  request-limit failures left three unknown outcomes across 120 slots. The lowest bound on
  −J across all eight possible assignments was 0.1620, assuming stable rates across pauses,
  a timeout increase from 60 to 300 seconds and a request limit increase from two to three
  per attempt. The incomplete data give no single point estimate. Reviewers recorded 97 joint
  passes, 16 joint failures and four disagreements.
- **Alternatives.** An interrupted discovery left one unresolved dispatch. A separate screen
  stopped on an ineligible block. A third search selected two contexts, but CLI confirmation
  stopped early. Private collection filled the 54 untouched slots. Candidates matched 47/48
  available answers and 49/49, each against 3/3 originals. Counting the unknown slot adversely
  gave lower bounds −0.15573 and −0.08555. Both reviewers found most answers from the
  second candidate inadequate. The interaction and alternatives runs remain incomplete in the CLI.
- **Single-removal minimality.** The first calibration removed the only task-bearing message.
  The corrected family kept it fixed and used fresh observations. The candidate matched 42/42
  and both eligible neighbors 0/20 each, against separate 20/20 originals. The lower bound
  was −0.08408 and both upper bounds −0.66313. The complete literal conjunction passed.
  Of 142 answers, one reviewer rated 60 inadequate and 28 uncertain. The other rated 61
  inadequate and 30 uncertain.

## Ordinary Copilot investigations

The repair study asked whether restoring a diagnostic helped the agent explain a dependency
problem, propose a correction and verify it. Earlier comparisons stopped on cancellation,
HTTP 503, HTTP 400 and a practical calibration failure. Mentioning the dependency in diagnostic
advice could omit both the remedy and verification.

The revised comparison required both reviewers to interpret all six calibration answers,
endorse the measurement and its relevance, and agree on at least two complete restored answers.
A complete correction needed an evidence-backed diagnosis, a specific remedy, a credible
verification step and no material unsupported assertion. A useful request for missing information
could still be incomplete.

The comparison passed that gate. HTTP 400 stopped CLI confirmation at position four.
A separate identical-request diagnostic succeeded and received no sample credit. Private
collection covered 19 more positions. The restored arm mentioned the dependency in 10/11
answers and the control in 0/11. One rejected control and one untouched restoration remained
unknown. Assigning both adversely gave a lower bound of 0.1311 at `α=.05`. Reviewers
jointly found three complete useful corrections with evidence and zero without, with three
disagreements on restored-answer completeness. The sensitivity result leaves CLI confirmation
incomplete. Ordinary alternatives and single-removal minimality lack qualifying results.

A separate interaction calibration compared the diagnostic with a later search carrying the same
clue. Both, diagnostic alone, search alone and neither matched 3/3, 3/3, 0/3 and 0/3.
Calibration gave `J=0`. With the other rates unchanged, search alone would need at least 18/30
matches to pass the planned directional bound. Confirmation did not run.

## Live smoke checks

A later installed wheel ran the original and a reduced context from each ordinary case using
`gpt-6-luna` on Codex CLI `0.179.0` and Copilot CLI `1.0.127`. Both contexts on each harness
matched the literal target. The first Codex original attempt hit its one-request limit.
A fresh attempt with a three-request limit completed in one request. All five attempts left
the source and workspace unchanged, verified cleanup and executed no actions.

These runner checks exercised individual inputs. They supplied no calibration or confirmation
samples and included no practical review. Their five request starts and 236,252 reported
tokens are separate from the study subtotal below. Provider acceptance remained unknown for
the interrupted Codex attempt.

## What users can run offline

Start with the [bundled case](../comparison.md#try-without-a-provider) and
[export its profile](../comparison.md#export-the-example-profile). Both the direct wheel and
a wheel rebuilt from the source distribution completed comparison, alternative discovery,
interaction and single-removal ablation with the fake runner. Offline inspection reproduced
the results. The [agent skill](../agent-skill.md) describes how to choose a workflow.

Separately, the revised Copilot request verifier accepted five intercepted requests from the
ordinary interaction preflight, covering the original and all four cells. It checked the system
message, runtime guidance, task and retained tool requests and results against each saved input.
These checks made no inference requests.

The
[numerical checks](https://github.com/eberkut/ithrl/blob/main/tests/unit/test_explanation_qualification.py)
reproduce the bounds, sensitivity calculations and search-only threshold from aggregate counts.

## Native costs and unresolved usage

The rows include calibration, search, failed work and continuation once each. Actual requests
count starts, including requests whose acceptance remains unknown. Possible requests are
additional to actual starts. Pending reservations cover an unresolved dispatch. Conservative
charges sum all three categories.

| Study | Actual | Possible | Pending | Reported tokens |
| --- | ---: | ---: | ---: | ---: |
| [Earlier six studies](../measurements.md#execution-costs-and-unsuccessful-predecessors), including semantic confirmation | 72 | 0 | 0 | 4,858,933 |
| Four exploratory pilots across both harnesses | 16 | 0 | 0 | 762,584 |
| Ordinary Codex retained comparison | 37 | 0 | 0 | 1,245,698 |
| Controlled Copilot comparison | 30 | 0 | 0 | 106,689 |
| Controlled Copilot interaction | 132 | 0 | 0 | 470,710 |
| Controlled Copilot alternatives | 337 | 0 | 0 | 1,203,123 |
| Controlled Codex interaction including failed calibration | 144 | 0 | 0 | 1,139,743 |
| Controlled Codex alternatives including interrupted study | 244 | 1 | 0 | 1,924,937 |
| Controlled minimality, both harnesses | 264 | 0 | 0 | 1,510,662 |
| Ordinary Codex interaction including strict stop | 195 | 0 | 0 | 6,409,160 |
| Ordinary Codex alternatives, all three searches and continuation | 230 | 3 | 3 | 16,126,645 |
| Ordinary Codex minimality including invalid calibration | 240 | 0 | 0 | 12,884,489 |
| Ordinary Copilot earlier comparisons and first diagnostic | 27 | 0 | 0 | 207,570 |
| Ordinary Copilot revised repair including second diagnostic | 30 | 0 | 0 | 246,574 |
| Ordinary Copilot interaction calibration | 12 | 0 | 0 | 130,760 |
| **Recorded subtotal** | **2,010** | **4** | **3** | **49,228,277** |

The 2,017 conservative charges include three pending requests reserved for one interrupted
Codex discovery attempt. It must not be replayed. Usage is incomplete for an exploratory Copilot
protocol failure, the interrupted controlled Codex alternatives attempt, ordinary Codex
alternatives and interaction, and four ordinary Copilot comparison failures. The interaction
had 193 completed requests out of 195 starts, three unknown acceptances, one missing token
report and one partial report. Earlier pilot gates also rejected weak literal contrasts.
A controlled Copilot startup refusal incurred zero inference requests.

Separate ordinary Copilot source capture reported six model calls, 95,164 input tokens,
3,185 output tokens and 0.584419 AI credits. Physical retries are unknown. The subtotal excludes
capture, review-model usage and preparation effort. Complete elapsed effort and monetary charges
are unknown. Private observations and review material are excluded from the public record.
