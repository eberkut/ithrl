# Architecture decisions

These records explain consequential design choices and their alternatives. Update the current
architecture reference when implementation changes; supersede an accepted decision explicitly
when new evidence changes its rationale. Issue and pull-request links record the work itself.

| Decision record | Adopted approach |
| --- | --- |
| [0001 — Native evidence and runners](0001-native-evidence-and-controlled-runners.md) | Preserve native evidence and qualify controlled execution separately. |
| [0002 — Sampling and dispatch](0002-fixed-samples-and-durable-dispatch.md) | Fix sample sizes, reserve fresh confirmation and reconcile recorded attempts on resume. |
| [0003 — Fresh baselines](0003-strict-fresh-baselines.md) | Collect fresh original observations for each comparison. Sharing needs evidence of practical savings within freshness limits. |
| [0004 — Fuzz confirmation](0004-single-finding-fuzz-confirmation.md) | Confirm one selected change with fresh samples and exact binomial bounds. |
| [0005 — Repair grading](0005-cooperative-repair-grading.md) | Grade cooperative Python repairs with fixed task tests. |
| [0006 — Context comparison](0006-explicit-context-comparison.md) | Compare two contexts from the same source in a prespecified direction with fresh confirmation. |

Records 0001-0004 consolidate the decisions behind the initial reduction implementation and fuzz
services. They were written retrospectively from development evidence and checked against the
implementation. Research dates identify the underlying studies; record numbers do not imply that
the files existed at those dates.

See [architecture](../architecture.md) for current ownership, [research](../research/index.md)
for supporting evidence and the [roadmap](https://github.com/eberkut/ithrl/blob/main/ROADMAP.md)
for future direction.
