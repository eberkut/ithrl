# Research

Start with a debugging question. The worked investigations show what the authors tested,
what changed and which conclusions the observations support. The design studies explain
how the tests work and how much evidence they need.

## Worked investigations

| Question | Evidence |
| --- | --- |
| When did removing context change the quality of an answer? | [Explanation workflow qualification](explanation-qualification.md) separates literal matches from practical usefulness across controlled and ordinary Codex and Copilot cases. |
| What did a smaller context preserve? | [Ordinary-session investigation](ordinary-session-investigation.md) follows one Codex decision through paragraph removal and confirmation. |
| What did an agent repeat after compaction? | [Passive compaction investigation](passive-compaction-investigation.md) compares recorded operations and captured results on both harnesses. |
| Did a particular change repair or degrade behavior? | [Comparative debugging](comparative-debugging.md) tests context bundles. [Tool output interventions](tool-output-interventions.md) isolate a text span. |
| Which investigations failed to reach confirmation? | The [ordinary-workflow cohort](reduction-design.md#prospective-ordinary-workflow-cohort) traces selection, exclusions, field loss and resource use. |
| Can a public task stand in for a saved session? | [Debugging benchmarks](https://github.com/eberkut/ithrl/tree/main/research/benchmarks) pair pinned tasks with offline patch graders and report where transfer is limited. |

[Measurements](../measurements.md) records tested profiles, unsuccessful runs and costs.
For current product support, check the
[supported-inputs table](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs).

## Design studies

| Method | Design question |
| --- | --- |
| [Feasibility and portability](feasibility.md) | What evidence can each harness recover and reconstruct? |
| [Reduction](reduction-design.md) | How can a search find a smaller context without reusing its observations for confirmation? |
| [Context fuzzing](context-fuzzing.md) | How can a bounded campaign discover, simplify and confirm one change? |
| [Context ablation](ablation-design.md) | When should a removal start from the original or from a retained context? |
| [Alternatives and interactions](alternatives-and-interactions.md) | How do separate preservation tests differ from a four-context interaction test? |
| [Single-removal minimality](single-removal-minimality.md) | What evidence establishes that every eligible single removal breaks preservation? |

## Reproduce the synthetic studies

Source packages contain the models, configurations and reference results:

- [`research/reduction/`](https://github.com/eberkut/ithrl/tree/main/research/reduction): selected
  sampling decisions, baseline sharing, failure/freshness scenarios and native-layout budgets.
- [`research/fuzzing/`](https://github.com/eberkut/ithrl/tree/main/research/fuzzing): numerical
  confirmation checks, discovery, mutation simplification and validity sensitivities.
- [`research/ablation/`](https://github.com/eberkut/ithrl/tree/main/research/ablation): constructed
  baseline/closure examples and exact confirmation/validation-budget calculations for the ablation
  design; no native execution or preparation implementation.
- [`research/explanations/`](https://github.com/eberkut/ithrl/tree/main/research/explanations):
  constructed alternatives and interaction counterexamples, exact family inference/power, logical
  recovery checks and prospective complete-workflow budgets; no native execution or feature
  implementation.
- [`research/minimality/`](https://github.com/eberkut/ithrl/tree/main/research/minimality): complete
  dependency-valid neighborhoods, conjunctive minimality inference, independent numerical checks
  and complete-phase power/cost comparisons for the single-removal claim.

Each package documents its verification commands and coverage. They run without credentials or
provider calls. Native measurements are reported separately;
synthetic replay does not repeat model execution.

Analytic guarantees, simulations, fixture checks and live measurements answer different questions.
Read each result with its tested domain, criteria, seeds, complete-workflow costs and limitations.
[Issues](https://github.com/eberkut/ithrl/issues) track follow-up work;
[decision records](../decisions/index.md) explain adopted designs.
