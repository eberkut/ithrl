# ithrl documentation

<!-- rumdl-disable MD033 -->
<div class="ithrl-wordmark">
  <img class="ithrl-logo-light" src="branding/ithrl-logo-light.svg" alt="ithrl" width="280" height="138">
  <img class="ithrl-logo-dark" src="branding/ithrl-logo-dark.svg" alt="ithrl" width="280" height="138">
</div>
<!-- rumdl-enable MD033 -->

Use `ithrl` to investigate one decision in a saved coding-agent session. Inspect the recorded
context, choose a behavior to track and test how changing the context affects that behavior.

## Start here

[Install ithrl](https://github.com/eberkut/ithrl/blob/main/README.md#install) and
[run the bundled example](https://github.com/eberkut/ithrl/blob/main/README.md#try-it) to try a
reduction without a model account. For your own investigation, start with a
[saved decision](native-runs.md#select-a-saved-decision) or ask a coding agent to use the
[ithrl skill](agent-skill.md).

| Question | Guide |
| --- | --- |
| What did the agent repeat after compaction? | [Inspect recorded operations and results](results.md#inspect-recorded-compaction) |
| How much context can I remove while preserving a behavior? | [Reduce context](reduction.md) |
| Can appending text make the behavior less likely? | [Fuzz prior user text](fuzzing.md) |
| What happens if I remove a specific piece of evidence? | [Prepare a comparison](comparison.md#prepare-a-declared-removal) |
| Does a proposed change improve or degrade the behavior? | [Compare two contexts](comparison.md) |
| What did a saved run establish and what did it cost? | [Interpret results](results.md) and [estimate token costs](results.md#estimate-token-costs) |

Check [supported inputs](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs)
before running an experiment on a saved session. Native execution sends reconstructed context
to the provider. [Passive inspection](results.md#inspect-recorded-compaction) makes no model calls.

## Explore context effects without a provider

The [bundled example](comparison.md#try-without-a-provider) contains two clues. Its local runner
matches the target only when both remain.
[Export the example profile](comparison.md#export-the-example-profile) once, then use it to explore
the questions below. For these three workflows, native execution remains unqualified on Codex and
Copilot. The [qualification study](research/explanation-qualification.md) explains why.

| Question | Guide |
| --- | --- |
| Can two distinct smaller contexts preserve the same behavior? | [Discover alternatives](alternatives.md) |
| Does the effect of one component depend on the presence of another? | [Test an interaction](interactions.md) |
| Does every eligible single removal break preservation? | [Test single-removal ablations](ablation.md) |

## Reference and background

- [CLI reference](cli.md): commands, arguments, options and defaults generated from the CLI.
- [Troubleshooting](troubleshooting.md): selection, setup, refusal and resume problems.
- [Measurements](measurements.md): benchmark construction, outcomes and costs.

For development context, see [architecture](architecture.md), [decision records](decisions/index.md)
and [research](research/index.md). The
[roadmap](https://github.com/eberkut/ithrl/blob/main/ROADMAP.md) links future direction to the
public issue tracker. The [Project board](https://github.com/users/eberkut/projects/1/views/4) shows
work status and dependencies.

For help or a proposed change, see [Support](https://github.com/eberkut/ithrl/blob/main/SUPPORT.md).
Report suspected vulnerabilities through
[private vulnerability reporting](https://github.com/eberkut/ithrl/security/advisories/new).
Contributor setup and checks are in
[Contributing](https://github.com/eberkut/ithrl/blob/main/CONTRIBUTING.md).

The site's theme, fonts and browser assets have [third-party notices](third-party-notices.txt).
