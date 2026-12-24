# ithrl documentation

<!-- rumdl-disable MD033 -->
<div class="ithrl-wordmark">
  <img class="ithrl-logo-light" src="branding/ithrl-logo-light.svg" alt="ithrl" width="280" height="138">
  <img class="ithrl-logo-dark" src="branding/ithrl-logo-dark.svg" alt="ithrl" width="280" height="138">
</div>
<!-- rumdl-enable MD033 -->

A coding agent diagnoses a failed CI job from a long log. Would it still identify the first
failure if you removed the error excerpt? With `ithrl`, you can select a decision in a saved
Codex or GitHub Copilot session and test how a context change affects a response or tool request.

## Start here

- **Try it offline.** [Install ithrl and reduce a request](getting-started.md). The bundled
  example runs locally without an agent or a model account.
- **Inspect a session.**
    [Compare operations before and after compaction](inspection.md#inspect-recorded-compaction) or
    [inspect a saved result](results.md). Neither requires model access.
- **Run an experiment.** Check
    [supported inputs](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs) and
    [select a saved decision](native-runs.md). Native runs use the installed agent CLI on Linux,
    send reconstructed context to a provider and can consume substantial quota.

You can also [use ithrl through a coding agent](agent-skill.md). This site follows `main`.
For an installed release, check `ithrl --version` and the
[corresponding source tag](https://github.com/eberkut/ithrl/tags).

## Choose an experiment

| Question | Guide |
| --- | --- |
| How much context can I remove while preserving a behavior? | [Reduce context](reduction.md) |
| What happens if I remove a specific piece of evidence? | [Preview a removal](comparison.md#use-a-saved-session) |
| Does a proposed change improve or degrade the behavior? | [Compare two contexts](comparison.md) |
| Can appending text make the behavior less likely? | [Fuzz prior user text](fuzzing.md) |

## Worked investigations

- [Diagnosing a CI retry](research/tool-output-interventions.md#diagnosing-a-ci-retry). Removing
    the first error excerpt changed how Copilot explained a later failure.
- [Removing paragraphs from a user message](research/ordinary-session-investigation.md).
  Codex still mentioned the same topic after four administrative paragraphs were removed.
- [Repeated operations after compaction](research/passive-compaction-investigation.md).
  A repeated tool lookup returned the same catalog, while an agent status check returned new
  information.

## Explore context effects without a provider

[Export the local example profile](comparison.md#export-the-example-profile) to try these
workflows. The [qualification study](research/explanation-qualification.md) explains why
native use on ordinary Codex and Copilot sessions remains unvalidated.

| Question | Guide |
| --- | --- |
| Can two distinct smaller contexts preserve the same behavior? | [Find alternative contexts](alternatives.md) |
| Does the effect of one component depend on the presence of another? | [Test an interaction](interactions.md) |
| Does every eligible single removal break preservation? | [Test single-removal minimality](ablation.md) |

## Reference and background

[Interpret a result](results.md), [resume an interrupted run](recovery.md) or
[estimate token costs](costs.md). See the [CLI reference](cli.md) for options and defaults
and [troubleshooting](troubleshooting.md) for errors.

[Measurements](measurements.md) records tested versions, outcomes and costs.
[Research](research/index.md) explains the methods and links to reproducible studies.

For implementation details, see [architecture](architecture.md) and the
[decision records](decisions/index.md). See the
[roadmap](https://github.com/eberkut/ithrl/blob/main/ROADMAP.md) for planned work and the
[project board](https://github.com/users/eberkut/projects/1/views/4) for dependencies and status.

For help or a proposed change, see [Support](https://github.com/eberkut/ithrl/blob/main/SUPPORT.md).
Report suspected vulnerabilities through
[private vulnerability reporting](https://github.com/eberkut/ithrl/security/advisories/new).
Contributor setup and checks are in
[Contributing](https://github.com/eberkut/ithrl/blob/main/CONTRIBUTING.md).

The site's theme, fonts and browser assets have [third-party notices](third-party-notices.txt).
