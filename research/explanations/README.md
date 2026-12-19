# Provider-free explanation-family design checks

Reproduce the
[alternatives and interaction study](../../docs/research/alternatives-and-interactions.md). The
checks use 14 `FakeRunner` attempts, numerical calculations and JSON simulations of interrupted
runs. They need no credentials, native harness or provider access.

For the CLI workflows, see [alternative discovery](../../docs/alternatives.md) and
[interaction testing](../../docs/interactions.md). Each investigation requires its own frozen plan,
calibration and fresh confirmation. The
[qualification study](../../docs/research/explanation-qualification.md) reports native outcomes and
measured costs.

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
- `costs` models complete investigations, including setup, controls and review. The historical
  proposals use a 120-second attempt limit and freshness windows of 12 hours for alternatives
  and 8 hours for interactions. Both fit the 24-hour ceiling. The four-hour refusal and shorter
  timeouts illustrate sensitivity. Completion calculations assume independent attempts with a
  constant probability of validity. The reserves cannot predict elapsed time, token use,
  monetary cost or human effort.

The reference rounds numerical fields to twelve significant digits. Independent-solver residuals are
diagnostics: verification rechecks their declared absolute tolerances (`1e-11` for endpoint checks
and `1e-12` for convolution residuals), rather than requiring identical rounded residuals across
platforms. The remaining report structure and values must match the frozen reference.
Near-boundary rows retain a `theta_relation_to_lower_bound` value of `below`, `equal` or `above`,
because display rounding can make adjacent floating-point operands look equal. To reconstruct
those thresholds, recompute the unrounded bound from `cp_endpoints(7, FAMILY_ALPHA / 4)`, then use
`math.nextafter(bound, -math.inf)`, the bound itself, or `math.nextafter(bound, math.inf)`.
Both reference loaders reject duplicate JSON keys and nonfinite values.

Run the study from a checkout. The source distribution excludes `research/`.

## Validate changes

Run the focused Python checks and reproduce the report from the repository root:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff check research/explanations
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff format --check research/explanations
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.explanations.study --verify
```

For Markdown and public documentation changes, also follow the
[contributor documentation checks](../../CONTRIBUTING.md#documentation).
