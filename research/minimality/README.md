# Provider-free single-removal minimality study

Reproduce the claim, constructed counterexamples, independent numerical checks and complete-phase
power/cost proposal for [#63](https://github.com/eberkut/ithrl/issues/63). The
[design](../../docs/research/single-removal-minimality.md) defines the interpretation, source
domain, reporting limits and implementation contract for #101. The production
[ablation workflow](../../docs/ablation.md) uses that contract. This checkout-only research
package makes no native, probe or provider requests and supplies no native qualification credit.

## Reproduce

Prepare the repository's [locked environment](../../CONTRIBUTING.md#development-setup). From the
repository root:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.minimality.study --verify
```

Verification recomputes every example, numerical check, declared allocation and cost. It compares
the report with `results.json`, using twelve-significant-digit output and numeric comparison
tolerances of `1e-10` relative/`1e-12` absolute. Those tolerances apply only to frozen numerical
reproduction, never to an inference gate. Boundary decisions use unrounded endpoints and explicit
adjacent-float checks. Reference loading rejects duplicate JSON keys and nonfinite values.

Omit `--verify` to print the report. To save a separate report, choose a new destination:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.minimality.study --output NEW_FILE.json
```

`--output` refuses an existing path and cannot be combined with `--verify`. Assertions establish
research checks, so Python optimization (`-O`, `-OO` or `PYTHONOPTIMIZE`) is refused.

## Interpret the evidence

- `examples.py` uses sanitized exact requests and production candidate preparation/materialization
  owners. It checks dependency closure, complete root mapping, protected/fixed exclusions,
  duplicate delivery, frozen paragraph edits and minimal/redundant carriers. No runner executes.
- `inference.py` reuses the exact-binomial endpoint owner. Its primary intersection–union rule
  confirms one complete conjunction; marginal passing diagnostics cannot become standalone
  findings on an unresolved family. The simultaneous policy is a prespecified design sensitivity.
- `study.py` independently inverts binomial tails, checks scalar finite-count sums and a finite
  coverage/null grid, and exercises exact weak/strict boundary conventions. It evaluates 240
  prospective rate/allocation combinations and reports nondominated power/cost choices. Power
  assumes independent stationary valid Bernoulli observations within each arm, conditional on the
  frozen exploratory history, with independent samples across arms and comparisons. Difference-bound
  coverage uses valid marginal arm bounds and a union bound without requiring cross-arm
  independence; the IUT error proof needs no independence between component tests. The stronger
  independence assumptions belong to the power model, not findings of the study.
- Costs reuse current runner/pacing/freshness arithmetic. They include fresh originals,
  calibration, controls, setup and bounded practical review for the postselection phase.
  Reservations, hypothetical duration sensitivity and operational completion sensitivity are
  distinct from measured expected time, monetary cost or successful native qualification.

See the design's method references for classical 1-minimality, exact binomial bounds, the IUT
argument and the limited role of holdout-reuse literature. The study's allocations, assumptions and
power results remain project-specific.

The limits of eight effective neighbors and 960 observations per arm bound this research
computation. The initial workflow domain and ordinary validation package are stated
separately in the design. Previous candidate acquisition, actual preparation effort and
ordinary full-family minimality latency remain unknown. The historical short Codex spike does not
fill those gaps; the narrower ordinary semantic comparison is measured separately below.

`ordinary-inventory.json` and `ordinary-feasibility.json` preserve the 2026-12-08 source and
preparation audits, including historical four-neighbor Codex and two-neighbor Copilot candidates.
The design's
[historical preparation](../../docs/research/single-removal-minimality.md#historical-ordinary-preparation)
section explains their scope and full-family reservations. Later execution did not validate those
complete families: the pilot stopped on Codex calibration and Copilot startup/model refusal.

`ordinary-outcomes.json` records sanitized later outcomes and native costs, including failed work
and the completed Codex retained-context semantic comparison. The
[measurements](../../docs/measurements.md#retained-context-semantic-ablation) own its observed
counts, costs and timing amendment; the
[method](../../docs/research/single-removal-minimality.md#semantic-measurement-and-production-targets)
explains its research-side grading. It establishes a useful context effect for one archived case,
not full-original preservation, minimality or production semantic-target support. Earlier audit
fields remain dated observations rather than statements of current execution status.

Private source and result artifacts are required to reproduce the preparation audits and native
measurements. `--verify` recomputes only the synthetic, numerical and prospective cost report;
it does not rerun native execution or independently authenticate the outcome summaries.

## Local verification resources

Three fresh verification processes in the locked Python 3.14 environment took 1.99–2.12 seconds
(2.04-second median). Traced peak allocation during report generation was about 1.04 MiB, excluding
imports; a single pair at the 960-per-arm computation limit used about 11.8 MiB while tracing.
Report contents were identical after clearing derived endpoint caches. Profiling located most
report time in the independent endpoint checks, so no numerical checks were removed or additional
optimization introduced. These local measurements predict neither provider latency nor native
workflow memory. Recheck them when the workload or numerical environment changes.

## Validate changes

Run the focused checks and reproduce the report:

```sh
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff check research/minimality tests/unit/test_minimality_*.py
UV_PYTHON=3.14 uv run --locked --offline --no-sync ruff format --check research/minimality tests/unit/test_minimality_*.py
UV_PYTHON=3.14 uv run --locked --offline --no-sync pytest -o addopts= tests/unit/test_minimality_examples.py tests/unit/test_minimality_inference.py tests/integration/test_minimality_research.py
UV_PYTHON=3.14 uv run --locked --offline --no-sync python -m research.minimality.study --verify
```

Follow the [contributor checks](../../CONTRIBUTING.md#checks) for typing, Markdown, documentation
tests and the strict site build. Research programs remain outside the project's typing scope and
distributed package; the focused tests follow the existing checkout-only research loading pattern.
