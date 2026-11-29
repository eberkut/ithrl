# Provider-free ablation design examples

Reproduce the constructed examples and prospective cost calculations for
[#61](https://github.com/eberkut/ithrl/issues/61). This package invokes only the existing fake
runner, pure source-bound comparison preparation and numerical routines. It starts no native
harness, looks up no authentication and makes no network or provider requests. It does not
implement the production preparation workflow documented in the
[comparison guide](../../docs/comparison.md), establish native support or authorize execution.
That workflow has separate provider-free implementation and installed-artifact checks. Complete
the remaining provider-free features before the integrated maintainer qualification campaign in
[#103](https://github.com/eberkut/ithrl/issues/103); separate ablation qualification does not block
alternative or interaction implementation. Ordinary users do not repeat the maintainer research
suite, but each investigation still needs its own calibration and fresh confirmation.

## Reproduce

Use the repository's locked environment from
[contributor setup](../../CONTRIBUTING.md#development-setup).
From the repository root, run:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync python research/ablation/study.py --verify
```

The command checks constructed behavior and refusal cases, the original 441-pair decision region
and four-contrast budget, and the power/cost frontier across 12,404 count pairs against
`results.json`. Temporary cases and observation stores use a
standard temporary directory and are removed on completion. To inspect the complete report, omit
`--verify`. `--output NEW_FILE` writes a new JSON file and refuses an existing destination.
The study refuses Python optimization (`-O`, `-OO` or nonzero `PYTHONOPTIMIZE`) because its checks
require assertions; it cannot print verification success with those checks disabled.

The frozen reference rounds numerical report fields to twelve decimal places. The original
examples, statistics and budget retain their values and a separate frozen digest; the new
`power_cost_frontier` field extends the schema-1 report. Verification checks that digest as well as
the complete extended reference. An independent all-success/all-failure boundary formula checks
the library's extreme directed bound within absolute tolerance `1e-12`.

## Measure offline preparation

The durable [preparation benchmark](../../tests/benchmarks/test_preparation_workloads.py) measures
fresh case loading and authoring for original baselines, and fresh saved-result validation plus
authoring for retained baselines. It covers small, large-graph, large-payload and sampled-history
shapes. Fixture creation, publication/fsync, profile serialization and bookkeeping checks remain
outside timing; production hashes and validation remain inside. It also records a separate
`tracemalloc` allocation reading with the loaded owners and prepared output alive.

Use the [contributor benchmark entrypoint](../../CONTRIBUTING.md#benchmarks) from the repository
root, restricted to this file:

```bash
UV_PYTHON=3.14 uv run --locked --offline --no-sync pytest \
  tests/benchmarks/test_preparation_workloads.py --benchmark-only --no-cov \
  -k 'not installed_console' \
  --benchmark-save=preparation-before-validated -q
```

The fixture fixes seven rounds, one operation per round and one warmup. Garbage collection remains
enabled. Each operation fresh-loads its Python evidence owners, although filesystem pages and
imports may be warm. For a separate diagnostic run, append
`--benchmark-cprofile=cumtime --benchmark-cprofile-top=18 --benchmark-cprofile-loops=3`.
Do not compare profiled timings directly with unprofiled latency.

To measure the complete installed command, including interpreter startup, profile parsing,
serialization, path checks and publication with fsync, use Linux with the publication prerequisites
in the [comparison guide](../../docs/comparison.md#prepare-a-declared-removal). The fixture builds
and installs offline: its build and locked runtime dependencies must remain in the uv cache.
A synchronized `.venv` alone is insufficient after cache pruning. To repopulate that cache, run
these commands with package-index access before the offline benchmark:

```bash
UV_PYTHON=3.14 uv sync --locked --all-groups --all-extras --reinstall
UV_PYTHON=3.14 uv build --wheel --no-sources
```

Then run the separate console cases:

```bash
UV_PYTHON=3.14 uv run --locked --offline --no-sync pytest \
  tests/benchmarks/test_preparation_workloads.py --benchmark-only --no-cov \
  -k installed_console --benchmark-save=ablation-installed-cli-near-limit
```

The fixture builds a wheel and installs its locked runtime dependencies into a temporary
environment before timing. Each measured operation starts that wheel's console entrypoint in a
fresh process and writes a new private bundle. Setup, synthetic fixture generation and the
benchmark's verification hashes remain outside timing. The child receives temporary operator
directories and no provider or GitHub authentication. The same four shapes, two baseline modes
and seven-round protocol apply; OS caches may be warm. The retained graph profile must occupy
90%–100% of the 1 MiB preparation-input bound. These cases make no native or provider
requests. They measure a complete preparation command, not later detection or collection.

The [measured results](../../docs/research/ablation-design.md#measured-offline-preparation-cost)
record the environment, input scales, timing variability, allocation scope and limits. All work is
provider-free. Native-shaped sampled-history accounting is synthetic; the prospective fake profile
is incompatible and receives only a proposal label with zero sample credit. These measurements
establish neither native qualification nor a whole-workflow wall-time ceiling or speedup.

Saved benchmark JSON stays under ignored `.benchmarks/` and can contain machine names and local
paths. Keep it and raw profiler output private; publish only reviewed, sanitized summaries. The
measured results describe `13aeafe` plus local changes, rather than an immutable released revision.

## Constructed interpretations

The toy target matches when carrier `A` or carrier `B` remains. Both are present in the immutable
original; the retained selection removes `B`.

| Baseline | Reference | Ablation of `A` | Interpretation |
| --- | --- | --- | --- |
| Full original | Match | Match | The known toy function has an alternative carrier; a native no-contrast result would not establish equivalence or redundancy. |
| Retained context | Match | Nonmatch | The same removal changes this declared toy baseline; this is not a historical necessity claim. |

With the proposed deterministic calibration pattern, the full-original pair fails the negative-arm
gate rather than producing confirmed evidence of no effect. The retained pair satisfies the gates
and could enter separately fresh confirmation. These rows are direct fake-runner observations;
they are not completed sampled campaigns or model observations.

A second target uses a prior tool-result marker. Removing its call also removes the dependent
result: one requested removal becomes a two-record intervention. The observed effect concerns the
complete group and cannot be assigned to its call alone. A separate constructed graph marks its
result protected and refuses the call removal because its closure reaches that result. Additional
checks refuse a frozen request field, the fixed triggering input and two simultaneous text-field
edits. A valid nonmatch and an injected runner error pass through the existing observation mechanism
and remain distinct outcomes: only the nonmatch enters the constructed Bernoulli denominator.
Incomplete valid sample targets yield no effect bound. Source/request hashes remain unchanged;
all fake outputs execute zero actions and make zero provider calls.

The retained-edit example starts with an existing whole-record omission and one source-bound
paragraph removal. A candidate then removes a separate call/result group while leaving the edited
field retained. The expected reference is independently derived from the full original by removing
exactly the declared old record and changing only the intended text field; the complete actual
reference request must equal it. Exact materialized requests then show that the old omission and
paragraph edit survive and only the additional two-record group differs. Undo restores the exact
retained reference, including its old omission and edit, rather than the full original.

An explicitly bound no-mutation candidate drops the old edit, silently restores text and changes
the materialized input. Executing it through the fake runner still matches the target; matching
behavior alone therefore cannot validate the intended intervention. This negative control is
recorded separately from the correctly composed candidate.
A second candidate unions the old and added paragraph section IDs in original source order. It
preserves the original field/policy digests and common whole-record omission, and materialization
differs only by the additional paragraph. All these fake outputs match. They validate supported
composition and undo semantics, not a confirmed degradation or a new preparation/native capability.
The example constructs selections directly through existing primitives; production saved-result
loading and authoring are validated separately from this research package.

## Historical inference and budget proposal

The following numerical record preserves the design's unapproved package options. The integrated
campaign under #103 must freeze its own exact packages and complete budget after provider-free
implementation. Full attempt reserves and unmeasured review allowances are not expected elapsed or
working hours.

The design's modeled family contains four predeclared degradation comparisons: full-original and
retained baselines for each of Codex and Copilot. Bonferroni allocation uses family alpha `0.05`,
contrast alpha `0.0125`, and the existing exact directed method's per-arm tail alpha `0.00625`. This
controls the declared family through the union bound if each contrast's inferential assumptions
hold; it does not require independence between the four contrasts.

Each contrast proposes three valid calibration observations per arm, requiring reference matches
at least two and ablated matches at most one, then twenty fresh valid observations per arm. The
minimum directed decrease is `0.10`; strict eligibility has no replacement slots. Calibration and
any earlier selection observations supply no confirmation credit. This package does not add a
family runner or append tests to completed runs; the four contrasts are separately planned runs.

At twenty versus zero matches, the exact lower difference bound is `0.551758012461`. Complete
enumeration gives confirmation probability about `0.901` at true rates `0.9/0.1`, falling to `0.287`
at `0.8/0.2`; including independent calibration yields about `0.851` and `0.231`. These are analytic
probabilities under independent, stationary valid Bernoulli attempts with specified rates and no
operational failure. They are not measured native success rates, and twenty samples per arm do not
give good power for every decrease exceeding `0.10`.

| Proposed profile | Attempts per contrast | Requests per contrast | Runner seconds per contrast |
| --- | ---: | ---: | ---: |
| Codex, three-request attempt cap | 46 | 138 | 5,658 |
| Copilot, one-request attempt cap | 46 | 46 | 5,658 |

The four-contrast ceiling is 184 model attempts and 368 physical inference requests, with 22,632
seconds of summed model-runner ceilings. Each model attempt has 120 seconds plus three seconds
cancellation grace; pacing is zero. The modeled comparison configuration gives each contrast a
7,200-second administrative wall allowance and each block a 14,400-second freshness window. The
forty-attempt confirmation reserve alone is 4,920 seconds; the collector requires strictly more
freshness time than that amount. Four comparison wall allowances sum to 28,800 seconds (eight
hours), separately from the larger operator windows below.

The proposed control allowance is five named provider-free controls per contrast: unchanged
original, exact baseline, ablated context, undo and denied-action challenge. At the same
120-second timeout plus three-second cleanup grace, this adds 615 runner seconds per contrast
and 2,460 runner seconds for twenty named controls across the family. Controls forward zero
inference requests and supply no experimental sample credit. The model-attempt plus named-control
count is 204. It is not a native process-invocation ceiling: setup, detection and controls can
start processes, and the exact process count remains unknown until the execution profile is frozen.

Each contrast also allows four bounded setup operations: at most one receipt/profile acquisition and
three capability/detection phases for the saved profile, calibration-only run and resume. Each setup
operation has a proposed 150-second inclusive cleanup ceiling, or 600 seconds per contrast.
Receipt/runtime/input/workspace preparation availability is unverified. An unavailable receipt,
refusal, timeout or failed cleanup stops the package; there is no hidden extra setup allowance.

The calibration blind-review allowance is 600 seconds inside the comparison clock before fresh
confirmation. Final blind review is allowed 1,800 seconds after terminal collection, within a
10,800-second (three-hour) outer operator window. Conservatively charging all setup, calibration
review and model-runner ceilings to the comparison clock gives 6,858 seconds, below its 7,200-second
allowance. The 4,920-second confirmation reserve remains protected during the calibration handoff.
Controls precede model collection and final review follows its terminal state.

| Per-contrast allowance | Seconds |
| --- | ---: |
| Model-runner attempts | 5,658 |
| Five named controls | 615 |
| Four setup operations | 600 |
| Calibration blind review | 600 |
| Final blind review | 1,800 |
| Modeled total | 9,273 |
| Outer operator window | 10,800 |

Across all four contrasts, the modeled total is 37,092 seconds (10h18m12s), within four proposed
operator windows totaling 43,200 seconds (twelve hours). The model/control runner component is
25,092 seconds (6h58m12s). These are prospective operator allowances, not measured human effort,
hard end-to-end runtime guarantees or controls/setup executed by this research package. Exact
profile freeze must establish how the proposed operation bounds and cleanup are enforced.

The current budget owners validate these arithmetic assumptions without loading a native profile.
Actual capability, request-cap enforcement, timeout/grace behavior, input visibility, data scope,
provider destination and execution-plan identities require later separately approved validation.
These proposed caps are not product defaults. There is no aggregate token or monetary cap, and
actual billing and effort beyond these proposed allowances remain unknown. New source generation,
additional diagnostic probes and paid pilots are outside the proposal; any need for them requires a
revised complete budget before dispatch. Native controls and model collection require approved exact
packages. Failed calibration stops its contrast, and invalid/incomplete evidence supplies neither
behavioral loss nor an automatic extension/replacement opportunity.

### Power versus cost frontier

The frontier compares **alternative frozen designs** with `20`, `40`, `60` or `80` fresh valid
confirmation observations per arm. Every design retains family alpha `.05` over the same four
contrasts, contrast alpha `.0125`, minimum effect `.10`, and the three-per-arm calibration gates
above. Select one design before observations; this table does not authorize interim looks,
extending a completed holdout, extra contrasts or sample-size selection from observed outcomes.
The historical twenty-per-arm proposal and its ceilings remain unchanged.

For each size, the script obtains each count's arm bounds from `confirm_exact_change` once and
reuses their separable difference over the full count grid. It checks each row's last accepted and
first refused pair against that public inference function. A separate bisection inverts finite
binomial tail sums without SciPy's beta inverse, checks every arm bound within `1e-12`, and checks
every count-pair decision. The extreme closed form supplies another boundary check. The four
regions contain `30`, `238`, `682` and `1,375` accepted pairs; their digests are frozen in JSON.
This avoids repeating numerical inversions for every pair while retaining the current method.

Confirmation probability is the sum of the independent joint binomial mass over the actual
accepted region, not an approximation or Monte Carlo estimate. The next table gives conditional
confirmation probability / calibration-plus-confirmation probability. The latter multiplies by
the separately fresh, independent calibration gate. All calculations assume independent,
stationary Bernoulli attempts at the stated arm rates and all attempts valid under the frozen
eligibility policy. They exclude practical review, delivery, safety and operational failures;
they do not forecast completed native investigations.

| Reference / ablated rates | 20 per arm | 40 per arm | 60 per arm | 80 per arm |
| --- | ---: | ---: | ---: | ---: |
| `1 / 0` | `1 / 1` | `1 / 1` | `1 / 1` | `1 / 1` |
| `.95 / .05` | `.996630 / .982232` | `1.000000 / .985553` | `1.000000 / .985553` | `1.000000 / .985553` |
| `.90 / .10` | `.900963 / .851215` | `.999912 / .944701` | `1.000000 / .944784` | `1.000000 / .944784` |
| `.80 / .20` | `.287149 / .230528` | `.840524 / .674786` | `.989505 / .794391` | `.999495 / .802411` |
| `.70 / .30` | `.024023 / .014766` | `.139573 / .085790` | `.387369 / .238099` | `.606204 / .372607` |
| `.50 / .50` | `.000004323 / .000001081` | `.000001570 / .000000393` | `.000001140 / .000000285` | `.000000526 / .000000132` |

Displayed `1.000000` values can be rounded; the JSON retains twelve decimal places. Calibration gate
probabilities remain `1`, `.9855525625`, `.944784`, `.802816`, `.614656` and `.25`, respectively.
Increasing confirmation alone therefore cannot make the `.80/.20` gate-plus-confirmation chance
exceed `.802816`, even in this all-valid model.

The cost calculation calls the existing `comparison_budget_bounds`,
`comparison_budget_refusal` and `sampling_freshness_refusal` owners for both proposed profiles.
Calibration always reserves six attempts per contrast; confirmation reserves `2n`. Every attempt
retains the 120-second timeout plus three-second cleanup and Codex/Copilot request caps of `3/1`.
There are no replacement slots or pacing. These are conservative ceilings, not expected costs.

| Per-arm confirmation size | Attempts per contrast | Codex / Copilot requests per contrast | Model-runner seconds per contrast | Four-contrast attempts / requests | Four-contrast model-runner seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| 20 | 46 | 138 / 46 | 5,658 | 184 / 368 | 22,632 |
| 40 | 86 | 258 / 86 | 10,578 | 344 / 688 | 42,312 |
| 60 | 126 | 378 / 126 | 15,498 | 504 / 1,008 | 61,992 |
| 80 | 166 | 498 / 166 | 20,418 | 664 / 1,328 | 81,672 |

The original call ceilings remain **138 Codex / 46 Copilot requests per contrast**. Every larger
design receives `provider-call-budget` as the budget owner's first refusal. The JSON also reports
each time violation separately; the first refusal does not conceal later constraints.

| Per-arm confirmation size | Comparison clock including setup/calibration review, seconds | Model + controls + setup + both review allowances, seconds | Confirmation reserve, seconds | Unchanged-ceiling assessment |
| --- | ---: | ---: | ---: | --- |
| 20 | 6,858 | 9,273 | 4,920 | Fits the 7,200-second comparison clock, 10,800-second operator window and strict 14,400-second freshness window |
| 40 | 11,778 | 14,193 | 9,840 | Exceeds comparison/operator windows; confirmation freshness fits |
| 60 | 16,698 | 19,113 | 14,760 | Exceeds comparison/operator windows and confirmation freshness |
| 80 | 21,618 | 24,033 | 19,680 | Exceeds comparison/operator windows and confirmation freshness |

Controls, setup and review retain the original fixed allowances, including 1,800 seconds for final
review. More samples may need more human review; its adequacy has not been measured. Even with
these unchanged allowances, family totals become `37,092`, `56,772`, `76,452` and `96,132` seconds.
These sums remain prospective allocations; they are neither completion forecasts nor approvals
to raise any ceiling. Token, monetary and complete native-process ceilings remain unknown.

The historical bounded proposal keeps twenty per arm: it is the only listed design that fits its
ceilings, and it addresses strong contrasts. If a future separately reviewed budget targets
`.80/.20` rates, forty per arm raises conditional confirmation to `.841`, while sixty raises it
to `.990`; eighty adds only about one percentage point beyond sixty. A sixty-per-arm design is
therefore a useful future budget comparison for that declared sensitivity, subject to revised
call, clock, freshness and review feasibility. It is not approved for dispatch. At `.70/.30`, even
eighty yields only `.606` conditional confirmation and `.373` with calibration, so this frontier
does not justify a broadly sensitive design or infer actual native rates.
