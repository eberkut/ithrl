# Roadmap

The priority for `ithrl` is to help developers explain a decision in an ordinary saved Codex or
GitHub Copilot session at a practical cost. The [supported inputs](README.md#supported-inputs)
describe what users can run today. [Milestones](https://github.com/eberkut/ithrl/milestones)
show the intended sequence. Each issue defines its scope, dependencies and acceptance criteria.

## Portable investigations (v0.7)

The [v0.7.0 milestone](https://github.com/eberkut/ithrl/milestone/6) covers the
[portable archive design](https://github.com/eberkut/ithrl/issues/18) and
[export, import and offline inspection](https://github.com/eberkut/ithrl/issues/102) of cases
and results after deliberate privacy review. Archives must identify omitted evidence and external
state needed for replay. An archive alone cannot guarantee replay.

## Priorities without a release assignment

- [Additional harnesses](https://github.com/eberkut/ithrl/issues/14). Assess Claude Code, OpenCode
  and Pi before choosing an integration order. The [feasibility study](docs/research/feasibility.md)
  covers Claude Code and OpenCode. Each integration needs faithful reconstruction, isolation,
  calibration and a useful live workflow. Keep Codex and Copilot at parity as support expands.
- [Baseline sharing](https://github.com/eberkut/ithrl/issues/17). Measure savings over complete
  investigations before taking on the statistical, ownership and recovery costs of reusing
  observations.
- [Platform support](https://github.com/eberkut/ithrl/issues/106). Evaluate the installed offline
  CLI on macOS and Windows separately from Linux-specific native execution.

### Choosing workloads

A useful study should measure what the developer learned alongside reliability and cost. Freeze
selection rules before inspecting outcomes. Tools such as
[ctx](https://github.com/ctxrs/ctx/blob/33ba4645b620fd89d138c6db1fabf33096a0ee16/docs/search.md)
can locate sessions. `ithrl` must independently snapshot and validate the native evidence.

- In the
  [ordinary reduction cohort](docs/research/reduction-design.md#prospective-ordinary-workflow-cohort),
  coarse search removed both fields selected for fine search. Neither workload reached fresh
  confirmation. The [comparison study](docs/research/comparative-debugging.md) found useful bundle
  effects under specific profiles. Broader cohorts could measure how often comparison helps.
- The [public benchmark](research/benchmarks/README.md) supplements ordinary sessions. Both
  harnesses reached fresh confirmation on iniconfig with incomplete coarse sweeps. Migration-linter
  exposed a baseline calibration limit.
- Synthetic qualification covers a planted workload of about 10,000 estimated input tokens.
  [Saved-session experiments](docs/measurements.md#saved-session-experiments) include larger
  contexts and incomplete or inconclusive results. General capacity at 100,000 tokens remains
  unestablished and would need a separate cost proposal.

### Passive reacquisition analysis

[Passive inspection](docs/inspection.md#inspect-recorded-compaction) compares recorded operations
and captured results across explicit compaction boundaries in one session. Exact matches cannot
establish avoidable retrieval, forgetting or causation. Active reconstruction across Codex
compaction remains unsupported.

Resume, fork, handoff and cross-harness comparisons are possible extensions. Normalized or
heuristic matching would need a separate policy and qualification.

### Further capability candidates

- Further mutation operations: supported whitespace changes, independent reordering and adding
  stale or irrelevant observations outside prior-user text. State whether each tests expected
  invariance or introduces intentional stress; a mutator name cannot prove semantic equivalence.
- Optional `record` adapters for future sessions when ordinary saved evidence is insufficient.
  Prior instrumentation must remain unnecessary for supported post-hoc extraction.
- Trajectory runners where faithful execution seams and safe action policies exist. The current
  single-decision experiment does not claim to reproduce a complete agent trajectory.
- Custom command/Python runners and additional provider integrations with the same observation,
  safety, identity and accounting contracts.
- Optional editor/agent integrations and handoff analysis that compose the CLI rather than
  introducing separate experimental semantics.

Fuzzing already accepts supplied `stale_text`. New field-specific proposals need evidence of
ordinary use. Broader mutation families or multiple findings per campaign need prospective error
allocation. Results from
[SkillOpt](https://github.com/microsoft/SkillOpt/blob/45f65ca04f5f6713bca7b9797b495696ba812751/docs/guide/training-loop.md)
and
[Sift](https://github.com/ctxrs/sift/blob/c22fb1b3747352dba8f8323c057d60e7afd92bf5/benchmarks/results/2026-09-21-release-v0.4.0/README.md)
motivate candidate selection and tool-output studies. Their performance and size measurements cannot
establish debugging usefulness. Search engines and skill optimization are out of scope.

## Completed milestones

The [v0.6 qualification study](docs/research/explanation-qualification.md) found that a literal
target could survive even when an answer lost essential advice. Native comparison support remains
unchanged. Alternatives, interactions and single-removal ablation support provider-free use on
both harnesses.

| Version | What changed |
| --- | --- |
| [v0.6.0](https://github.com/eberkut/ithrl/milestone/5) | [Comparison preparation](docs/comparison.md#prepare-a-declared-removal) for original and retained contexts, [preserving alternatives](docs/alternatives.md), [two-component interactions](docs/interactions.md) and [single-removal ablation](docs/ablation.md) |
| [v0.5.0](https://github.com/eberkut/ithrl/releases/tag/v0.5.0) | [Context comparison](docs/research/comparative-debugging.md), [tool output interventions](docs/research/tool-output-interventions.md), self-describing reports, cost estimates and the [agent skill](docs/agent-skill.md) |
| [v0.4.0](https://github.com/eberkut/ithrl/releases/tag/v0.4.0) | [Experiment preparation](docs/reduction.md) and [passive compaction inspection](docs/research/passive-compaction-investigation.md) |
| [v0.3.0](https://github.com/eberkut/ithrl/releases/tag/v0.3.0) | Retained context inspection and [paragraph removal](docs/research/ordinary-session-investigation.md) |
| [v0.2.0](https://github.com/eberkut/ithrl/releases/tag/v0.2.0) | [Context fuzzing](docs/research/context-fuzzing.md) with fresh confirmation of at most one finding per campaign |

See the [changelog](CHANGELOG.md) for individual changes and the
[public project](https://github.com/users/eberkut/projects/1/views/4) for work in progress.

## Release policy

Before 1.0, project-owned schema tags remain at `1` while formats evolve directly. Breaking changes
are acceptable; current-format validation and evidence identity remain strict. A future stable
release needs stable case/runner/oracle contracts, useful adapters, documented statistics,
portable artifacts, reviewed export privacy, migrations and practical ordinary-case cost evidence.
There is no fixed 1.0 feature list or release date.
