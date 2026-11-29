# Provider-free explanation-family design checks

Reproduce the constructed examples, statistical calculations, logical recovery traces and
prospective budgets for [#62](https://github.com/eberkut/ithrl/issues/62). The
[design and numerical results](../../docs/research/alternatives-and-interactions.md) own the
method, interpretation and cost tables. The package runs 14 `FakeRunner` attempts, numerical
calculations and pure JSON lifecycle simulations. It makes zero provider requests and starts no
native harness or probe. Sources are synthetic; private sessions, cases and authentication are not
included.

## Reproduce

Prepare the repository's [locked environment](../../CONTRIBUTING.md#development-setup) before
running offline commands. From the repository root:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.explanations.study --verify
```

The command recomputes the report and checks it against `results.json`. It prints verification
success only after the example assertions, independent numerical checks, lifecycle traces and
cost calculations pass. Synthetic example files use a temporary directory removed on completion.
Omit `--verify` to print the report. To save a separate report, choose a new destination:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.explanations.study --output NEW_FILE.json
```

`--output` refuses an existing destination and cannot be combined with `--verify`. Python
optimization (`-O`, `-OO` or nonzero `PYTHONOPTIMIZE`) is refused because the study requires its
assertions.

## Interpret the report

- `examples` checks whole-record dependency-group components, exact common background, distinct
  alternatives, four-cell construction and unsafe or collapsed-cell refusals. Existing paragraph
  edits remain frozen background; paragraph component search is deferred. These are constructed
  behavior examples, not statistical confirmation samples or evidence of semantic diversity.
- `statistics` implements proposed noninferiority and signed interaction rules using
  Clopper–Pearson endpoints and union-bound allocations. It reuses the endpoint owner while
  ignoring the existing comparison verdict. Power uses floating-point weighted finite-count
  enumeration, with independent endpoint inversion and small-grid checks; it is not Monte Carlo.
  It conditions on fixed complete eligible samples after selection and independent stationary
  Bernoulli outcomes. It does not forecast discovery, review or operational completion.
- `lifecycle` models separate alternative and interaction families with fixed child allocations,
  one final block per child, distinct cell observations and no baseline sharing. JSON checkpoints
  test logical reservation/reconciliation ordering only. Pacing and one global family confirmation
  deadline survive child advancement and resume: saved dispatch times bind pacing, and the opening
  time binds the deadline to the frozen window. Malformed outcomes and stale observations refuse
  without appending them. Child clocks do not renew freshness. These traces
  establish no filesystem atomicity, concurrency safety, runtime isolation or native support.
- `costs` uses existing budget arithmetic for complete prospective packages, including setup,
  controls and review allowances. Primary proposals use the existing 120-second attempt bound with
  explicit 12-hour alternative and 8-hour interaction freshness windows within the existing
  24-hour contract. The four-hour refusal and shorter-timeout sensitivity rows remain diagnostic;
  the recommendation requires no faster profile. Completion sensitivity assumes independent,
  constant per-attempt validity and does not forecast overall acceptance. Static admission is
  neither measured runtime nor execution approval. The reserves and unmeasured review allowances
  do not estimate expected working hours. These historical package options are not the integrated
  #103 campaign's approved plan. Exact
  native process counts, tokens, monetary costs and human effort remain unknown.

The reference rounds numerical fields to twelve significant digits. Independent-solver residuals are
diagnostics: verification rechecks their declared absolute tolerances (`1e-11` for endpoint checks
and `1e-12` for convolution residuals), rather than requiring identical rounded residuals across
platforms. The remaining report structure and values must match the frozen reference.
Near-boundary rows retain a `theta_relation_to_lower_bound` value of `below`, `equal` or `above`,
because display rounding can make adjacent floating-point operands look equal. To reconstruct
those thresholds, recompute the unrounded bound from `cp_endpoints(7, FAMILY_ALPHA / 4)`, then use
`math.nextafter(bound, -math.inf)`, the bound itself, or `math.nextafter(bound, math.inf)`.
Both reference loaders reject duplicate JSON keys and nonfinite values.

The production family runner, sampler integration and CLI are unimplemented. This package supplies
the accepted design for provider-free implementation under
[#99](https://github.com/eberkut/ithrl/issues/99) and
[#100](https://github.com/eberkut/ithrl/issues/100). Complete all scoped provider-free features
before one integrated maintainer qualification campaign under
[#103](https://github.com/eberkut/ithrl/issues/103); separate ablation qualification is not a
prerequisite. Ordinary users do not repeat that research suite. Every investigation still requires
its own frozen plan, calibration, fresh confirmation and stated assumptions; qualification supplies
no universal statistical guarantee. This package authorizes no native, probe or provider execution.
Research source packages remain checkout-only; existing sdist policy excludes `research/`.

## Validate changes

Run the focused Python checks and reproduce the report from the repository root:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff check research/explanations
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff format --check research/explanations
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.explanations.study --verify
```

For Markdown and public documentation changes, also follow the
[contributor documentation checks](../../CONTRIBUTING.md#documentation).
