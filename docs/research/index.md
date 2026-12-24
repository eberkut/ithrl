# Research

The [worked investigations](#worked-investigations) follow decisions from saved sessions. The
[design studies](#design-studies) explain the methods and their assumptions. To check the
calculations without running a model,
[reproduce the synthetic studies](#reproduce-the-synthetic-studies).

## Worked investigations

| Question | What the investigation found |
| --- | --- |
| [What did a smaller context preserve?](ordinary-session-investigation.md) | Codex still mentioned the expected topic after removing administrative paragraphs. The check did not assess the recommendation itself. |
| [What did the agent repeat after compaction?](passive-compaction-investigation.md) | Copilot repeated three file views with identical captured results. A repeated Codex status query returned different information. |
| [Did a batch of diagnostics affect the test command?](comparative-debugging.md#ordinary-investigation-selecting-an-isolated-test-command) | With the diagnostics, Copilot requested the documented test command more often. The experiment removed the entire batch, so it could not isolate one record. |
| [Which part of a tool result mattered?](tool-output-interventions.md) | Removing the first error excerpt changed the diagnosis of a CI retry. In a separate permissions example, a literal role name was an imperfect measure of correctness. |
| [Does keeping an identifier preserve the advice?](explanation-qualification.md) | In one reduced Codex context, all 49 answers named the repository. Both reviewers found most answers inadequate. |
| [What stopped fine-grained reduction?](reduction-design.md#prospective-ordinary-workflow-cohort) | On both selected sessions, whole-record removal discarded the field before the proposed paragraph edit could be tested. |
| [Can public debugging tasks stand in for saved sessions?](https://github.com/eberkut/ithrl/tree/main/research/benchmarks) | Fixed tests made proposed repairs independently checkable. The benchmark results apply to the constructed tasks. |

See [measurements](../measurements.md) for tested profiles, unsuccessful runs and costs.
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

Each package documents its commands, inputs, applicable seeds and verification coverage. The checks
run without credentials or provider calls. Replaying a simulation cannot reproduce a private model
response or establish how often an experiment succeeds on saved sessions.

[Issues](https://github.com/eberkut/ithrl/issues) track follow-up work.
[Decision records](../decisions/index.md) explain adopted designs.
