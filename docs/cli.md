# CLI reference

Test how agent context affects a model decision.

**Usage**:

```console
$ ithrl [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--version`: Show the installed version and exit.
* `--install-completion`: Install completion for the current shell.
* `--show-completion`: Show completion for the current shell, to copy it or customize the installation.
* `--help`: Show this message and exit.

**Commands**:

* `fuzz`: Find text appends that decrease the...
* `compare`: Test whether a context change improves or...
* `cost`: Estimate recorded or hypothetical token...
* `extract`: Create a case from a saved session or...
* `shrink`: Find a smaller context that preserves the...
* `alternatives`: Discover alternative contexts, review...
* `interaction`: Calibrate four declared contexts, review,...
* `ablate`: Calibrate a frozen candidate and its...
* `inspect`: Inspect saved sessions, cases and reports...
* `prepare`: Prepare private experiment configurations...

## `ithrl fuzz`

Find text appends that decrease the selected behavior&#x27;s match rate.

Requires the fuzz extra. Use --config to choose mutations, samples and limits,
then inspect with --dry-run. A selected append receives separate fresh
confirmation. For native cases, first save a profile with --detect; execution
requires --acknowledge-model-execution.

**Usage**:

```console
$ ithrl fuzz [OPTIONS] {CASE_OR_RUN}
```

**Arguments**:

* `CASE_OR_RUN <path>`: Case, or saved run/result with --resume.  [required]

**Options**:

* `--config <path>`: Private TOML with explicit mutation, sampling and resource limits.
* `--profile <path>`: Private structural profile; output path with --detect.
* `--original-workspace <path>`: Protected original workspace for a native case.
* `--max-provider-calls-per-attempt <int range>`: Hard provider-call limit per native attempt. Codex default: 16; Copilot requires 1. Resume preserves the saved limit. This budget does not guarantee turn completion.  [1&lt;=x&lt;=16]
* `--observation-store <path>`: Private SQLite store outside protected state.
* `--dry-run`: Inspect saved inputs and limits without starting a harness or provider.
* `--detect`: Probe local capabilities without provider requests; save a profile.
* `--resume`: Continue exactly the saved campaign, without changing its inputs or budget.
* `--acknowledge-model-execution`: Approve the inspected native execution within its frozen limits.
* `--format <human|json>`: Output format.  [default: human]
* `--help`: Show this message and exit.

## `ithrl compare`

Test whether a context change improves or degrades the selected behavior.

Requires the compare extra. Both contexts come from one case and keep the same
triggering input. Use --config to select the pair, direction, samples and
limits, then inspect with --dry-run. Native execution requires a detected
profile and --acknowledge-model-execution. Calibration precedes fresh
confirmation of the declared effect.

**Usage**:

```console
$ ithrl compare [OPTIONS] {CASE_OR_RUN}
```

**Arguments**:

* `CASE_OR_RUN <path>`: Case, or canonical saved run with --resume.  [required]

**Options**:

* `--config <path>`: Private TOML selecting both contexts, direction, samples and limits.
* `--experiment <path>`: Existing experiment with the fixed target, oracle and optional grader.
* `--profile <path>`: Private structural profile; output path with --detect-capabilities.
* `--preparation <path>`: Private preparation report binding this exact draft and profile.
* `--original-workspace <path>`: Protected original workspace for native execution.
* `--max-provider-calls-per-attempt <int range>`: Hard native request ceiling per attempt; resume preserves its saved value.  [1&lt;=x&lt;=16]
* `--observation-store <path>`: Private SQLite store outside protected inputs.
* `--dry-run`: Inspect inputs and limits without starting a native harness or provider.
* `--detect-capabilities, --detect`: Probe local capabilities without provider requests; save a profile.
* `--resume`: Continue the same frozen comparison without redispatching completed work.
* `--calibration-only`: Stop after calibration; the plan must still reserve confirmation capacity.
* `--acknowledge-model-execution`: Approve the inspected native execution within its frozen limits.
* `--format <human|json>`: Output format.  [default: human]
* `--help`: Show this message and exit.

## `ithrl cost`

Estimate recorded or hypothetical token costs using reference rates.

Supply an observation database with --case-digest and --experiment-digest,
or use --scenario for hypothetical token counts. --pricing selects reference
prices or custom rates; estimates do not establish billed or subscription charges.
Prices are resolved offline, without provider requests.

**Usage**:

```console
$ ithrl cost [OPTIONS] [observations]
```

**Arguments**:

* `observations <path>`: Existing observation database; omit with --scenario.

**Options**:

* `--pricing <path>`: Private JSON reference-pricing specification.  [required]
* `--output <path>`: New private cost report; existing files are not overwritten.  [required]
* `--case-digest <str>`: Exact case digest for recorded observations.
* `--experiment-digest <str>`: Exact experiment digest for recorded observations.
* `--scenario <path>`: Explicit hypothetical token counts as JSON.
* `--max-observations <int range>`: Maximum recorded observations; larger selections are refused, not truncated.  [default: 10000; 1&lt;=x&lt;=10000]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

## `ithrl extract`

Create a case from a saved session or supported synthetic trace.

Omit SOURCE to browse saved sessions in a terminal. Without a terminal, supply
the IDs listed by the command. Extraction copies source evidence into a new
private case and makes no network requests.

**Usage**:

```console
$ ithrl extract [OPTIONS] [SOURCE]
```

**Arguments**:

* `SOURCE <path>`: Saved native session or supported synthetic trace. Omit to discover sessions.

**Options**:

* `--example`: Use the bundled deterministic example; no harness or provider calls.
* `--inference <str>`: Synthetic trace inference ID.
* `--harness codex|copilot`: Native session harness.
* `--session <str>`: Native session ID.
* `--decision <str>`: Completed decision ID.
* `--target <str>`: Target ID or unique target type.
* `--text-contains <str>`: Literal text required in a native final response.
* `--text-contains-any <list[str]>`: Alternative literal text for a native final response. Repeat for each alternative.
* `--command-contains <str>`: Literal text required in a native shell command.
* `-o, --output <path>`: Path for the new case. Existing paths are not overwritten.
* `--format <human|json>`: Output format.  [default: human]
* `--help`: Show this message and exit.

Saved session: ithrl extract path/to/session.jsonl
Synthetic trace: ithrl extract trace.json --inference inference-001

## `ithrl shrink`

Find a smaller context that preserves the selected behavior.

Use --dry-run to inspect the plan. Native cases require explicit sampling
settings, the original workspace and --acknowledge-model-execution. A native
dry-run can start local harness probes but makes no provider requests.

**Usage**:

```console
$ ithrl shrink [OPTIONS] {CASE_OR_RESULT}
```

**Arguments**:

* `CASE_OR_RESULT <dir>`: Case directory. With --resume, use a result or active run directory.  [required]

**Options**:

* `--max-candidates <int range>`: Maximum candidate tests across the active run and any resumed runs. Default: 100 for a new search; sampled resume preserves the saved limit. Deterministic resume defaults to 100 or twice the saved count, whichever is larger, capped at 10,000.  [1&lt;=x&lt;=10000]
* `--resume`: Resume a saved search.
* `--calibrate-only`: Test and save the original context without searching for a smaller one.
* `--dry-run`: Check the case and execution plan without running the experiment.
* `--acknowledge-model-execution`: Allow the selected native runner to send case context to its provider.
* `--original-workspace DIRECTORY`: Original workspace to protect during native execution.
* `--required-valid <int range>`: Number of valid baseline samples required for native calibration.  [1&lt;=x&lt;=16]
* `--minimum-matches <int range>`: Required matching baseline samples. Set with both other sample limits.  [1&lt;=x&lt;=16]
* `--max-attempts <int range>`: Total calibration attempt limit, including operational failures.  [1&lt;=x&lt;=16]
* `--max-provider-calls <int range>`: Maximum total provider calls allowed for the native run.  [x&gt;=1]
* `--max-provider-calls-per-attempt <int range>`: Hard provider-call limit per native attempt. Codex default: 16; Copilot requires 1. Resume preserves the saved limit. This budget does not guarantee turn completion.  [1&lt;=x&lt;=16]
* `--max-wall-time <int range>`: Total elapsed-time limit in seconds for a sampled run, including calibration.  [x&gt;=1]
* `--inter-attempt-delay SECONDS`: Pause between attempts during sampled reduction. Default: 0; resume preserves the saved delay. Counts toward the overall wall-time limit.  [0&lt;=x&lt;=86400]
* `--experiment TOML`: Private sampled experiment TOML, including search and fresh confirmation samples (0600 on POSIX).
* `--attempt-timeout <int range>`: Per-attempt wall-time deadline in seconds. Native default: 300.  [1&lt;=x&lt;=86400]
* `--max-input-tokens <int range>`: Hard per-attempt input-token cap; refused unless the runner can enforce it.  [x&gt;=1]
* `--format <human|json>`: Output format.  [default: human]
* `--verbose`: Show detailed sampled limits, assumptions and accounting.
* `--observation-store <path>`: SQLite observation store. Default: platform user data directory.
* `--save-preflight <path>`: Export a private native preparation receipt; requires --dry-run and a new case run.
* `--help`: Show this message and exit.

Example: ithrl shrink .ithrl/case
Resume:  ithrl shrink RESULT_DIRECTORY --resume

## `ithrl alternatives`

Discover alternative contexts, review calibration, then confirm a frozen family.

**Usage**:

```console
$ ithrl alternatives [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `discover`: Discover and calibrate a frozen family,...
* `confirm`: Approve the reviewed frozen family and...
* `resume`: Continue an interrupted authorized phase;...

### `ithrl alternatives discover`

Discover and calibrate a frozen family, then stop for inspection and review.

**Usage**:

```console
$ ithrl alternatives discover [OPTIONS] {plan}
```

**Arguments**:

* `plan <path>`: Private plan directory from prepare alternatives.  [required]

**Options**:

* `--dry-run`: Validate recorded facts and show the budget without detection or creating a run.
* `--acknowledge-model-execution`: Approve this command&#x27;s bounded native model execution.
* `--observation-store <path>`: Private SQLite store outside protected inputs.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl alternatives confirm`

Approve the reviewed frozen family and open its final confirmation once.

**Usage**:

```console
$ ithrl alternatives confirm [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical alternatives run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve opening this frozen family&#x27;s confirmation once.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl alternatives resume`

Continue an interrupted authorized phase; never open confirmation at review.

**Usage**:

```console
$ ithrl alternatives resume [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical alternatives run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve continuation within the already authorized phase.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

## `ithrl interaction`

Calibrate four declared contexts, review, then confirm their interaction.

**Usage**:

```console
$ ithrl interaction [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `calibrate`: Calibrate all four frozen cells, then stop...
* `confirm`: Approve the reviewed frozen family and...
* `resume`: Continue an interrupted authorized phase;...

### `ithrl interaction calibrate`

Calibrate all four frozen cells, then stop for inspection and review.

Each cell requires three eligible observations. Zero target matches can pass;
calibration imposes no rate ordering and contributes no confirmation samples.

**Usage**:

```console
$ ithrl interaction calibrate [OPTIONS] {plan}
```

**Arguments**:

* `plan <path>`: Private plan directory from prepare interaction.  [required]

**Options**:

* `--dry-run`: Validate recorded facts and show the budget without detection or creating a run.
* `--acknowledge-model-execution`: Approve this command&#x27;s bounded native model execution.
* `--observation-store <path>`: Private SQLite store outside protected inputs.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl interaction confirm`

Approve the reviewed frozen family and open its final confirmation once.

**Usage**:

```console
$ ithrl interaction confirm [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical interaction run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve opening this frozen family&#x27;s confirmation once.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl interaction resume`

Continue an interrupted authorized phase; never open confirmation at review.

**Usage**:

```console
$ ithrl interaction resume [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical interaction run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve continuation within the already authorized phase.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

## `ithrl ablate`

Calibrate a frozen candidate and its complete removal neighborhood, then confirm minimality.

**Usage**:

```console
$ ithrl ablate [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `calibrate`: Calibrate every frozen original/context...
* `confirm`: Approve the reviewed frozen family and...
* `resume`: Continue an interrupted authorized phase;...

### `ithrl ablate calibrate`

Calibrate every frozen original/context pair, then stop for whole-family review.

Each arm requires three eligible observations. Every original and the selected
candidate require at least two matches; neighbors may have zero. Calibration
contributes no final confirmation samples.

**Usage**:

```console
$ ithrl ablate calibrate [OPTIONS] {plan}
```

**Arguments**:

* `plan <path>`: Private plan directory from prepare ablate.  [required]

**Options**:

* `--dry-run`: Validate recorded facts and show the budget without detection or creating a run.
* `--acknowledge-model-execution`: Approve this command&#x27;s bounded native model execution.
* `--observation-store <path>`: Private SQLite store outside protected inputs.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl ablate confirm`

Approve the reviewed frozen family and open its final confirmation once.

**Usage**:

```console
$ ithrl ablate confirm [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical ablation run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve opening this frozen family&#x27;s confirmation once.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl ablate resume`

Continue an interrupted authorized phase; never open confirmation at review.

**Usage**:

```console
$ ithrl ablate resume [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical ablation run directory.  [required]

**Options**:

* `--acknowledge-model-execution`: Approve continuation within the already authorized phase.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

## `ithrl inspect`

Inspect saved sessions, cases and reports without running a harness.

**Usage**:

```console
$ ithrl inspect [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `alternatives`: Inspect published alternative evidence...
* `interaction`: Inspect published interaction evidence...
* `ablate`: Validate the removal domain against source...
* `costs`: Inspect a saved token-cost report.
* `comparison`: Inspect a saved context comparison.
* `tool`: List captured tool output fields or...
* `reacquire`: Compare recorded operations and results...
* `sections`: List editable prior-user fields and...
* `retained`: Explain retained context and removal...

### `ithrl inspect alternatives`

Inspect published alternative evidence without a harness or observation database.

**Usage**:

```console
$ ithrl inspect alternatives [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical run directory or saved alternative result JSON.  [required]

**Options**:

* `--member <int range>`: Show frozen member 1 or 2.  [1&lt;=x&lt;=2]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect interaction`

Inspect published interaction evidence without a harness or observation database.

**Usage**:

```console
$ ithrl inspect interaction [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical run directory or saved interaction result JSON.  [required]

**Options**:

* `--cell <11|10|01|00>`: Show one frozen cell (11, 10, 01 or 00).
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect ablate`

Validate the removal domain against source without a harness or observation database.

Canonical run and result paths supply their containing case. For a copied
result elsewhere, supply --case explicitly; recorded paths grant no authority.

**Usage**:

```console
$ ithrl inspect ablate [OPTIONS] {run}
```

**Arguments**:

* `run <path>`: Canonical run directory or saved ablation result JSON.  [required]

**Options**:

* `--case <path>`: Source case for a copied snapshot outside its case directory.
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect costs`

Inspect a saved token-cost report.

Validates the saved identities and arithmetic without resolving prices or
opening the source observation database.

**Usage**:

```console
$ ithrl inspect costs [OPTIONS] {report}
```

**Arguments**:

* `report <path>`: Saved token-cost report.  [required]

**Options**:

* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect comparison`

Inspect a saved context comparison.

Reads the snapshot without a harness or observation database. Add --case to
verify both selections against their source; --show-text includes retained
tool output text and requires --case.

**Usage**:

```console
$ ithrl inspect comparison [OPTIONS] {result}
```

**Arguments**:

* `result <path>`: Saved comparison evidence.  [required]

**Options**:

* `--case <path>`: Revalidate both context selections against this source case.
* `--show-text`: Include bounded retained tool output text; requires --case.
* `--max-text-bytes <int range>`: Total escaped text byte limit.  [default: 4096; 0&lt;=x&lt;=65536]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect tool`

List captured tool output fields or describe a text deletion.

Supply --field, --start and --end to create a source-bound edit descriptor;
the case remains unchanged. Offsets select a nonempty half-open range in
original Unicode codepoints; sizes are UTF-8 bytes. --show-text displays the
retained field when a range is selected.

**Usage**:

```console
$ ithrl inspect tool [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Case containing captured tool output.  [required]

**Options**:

* `--field <str>`: Discovered source-bound tool output text field ID.
* `--start <int range>`: Inclusive original Unicode codepoint offset.  [x&gt;=0]
* `--end <int range>`: Exclusive original Unicode codepoint offset.  [x&gt;=1]
* `--show-text`: Include bounded escaped text; requires --field. Keep private.
* `--max-text-bytes <int range>`: Escaped text byte limit.  [default: 4096; 0&lt;=x&lt;=65536]
* `--format <human|json>`: Human-readable or JSON output.  [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect reacquire`

Compare recorded operations and results across compaction.

Omit --boundary to list compaction IDs, then select one to compare adjacent
intervals. Reads saved JSONL without starting a harness or making model requests.

**Usage**:

```console
$ ithrl inspect reacquire [OPTIONS] {session}
```

**Arguments**:

* `session <path>`: Explicit saved Codex or Copilot JSONL source.  [required]

**Options**:

* `--boundary <str>`: Boundary ID; omit to list compactions.
* `--max-groups <int range>`: Maximum reported groups or boundaries.  [default: 100; 1&lt;=x&lt;=1000]
* `--show-text`: Include bounded escaped detail; keep output private.
* `--max-text-bytes <int range>`: Total escaped detail byte limit.  [default: 4096; 1&lt;=x&lt;=65536]
* `--format <human|json>`: Human-readable or JSON output.  [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect sections`

List editable prior-user fields and paragraph section IDs.

Reports source-bound selectors, half-open Unicode codepoint offsets and
UTF-8 byte sizes without displaying text or collecting observations.

**Usage**:

```console
$ ithrl inspect sections [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Case containing the original evidence.  [required]

**Options**:

* `--format <human|json>`: Human-readable or JSON output.  [default: human]
* `--help`: Show this message and exit.

### `ithrl inspect retained`

Explain retained context and removal trials from a saved reduction.

Supply the original case and --result directory. Reads saved evidence without
a harness or observation database. Default output omits private text; use
--show-text for bounded retained content.

**Usage**:

```console
$ ithrl inspect retained [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Case containing the original evidence.  [required]

**Options**:

* `--result <path>`: Saved deterministic or sampled reduction result directory.  [required]
* `--format <human|json>`: Human-readable or JSON output.  [default: human]
* `--show-text`: Include bounded retained content; keep output private.
* `--text-node <str>`: Display text only for this retained unit ID; requires --show-text.
* `--max-text-bytes <int range>`: Maximum total UTF-8 bytes of escaped retained content with --show-text.  [default: 4096; 1&lt;=x&lt;=65536]
* `--help`: Show this message and exit.

## `ithrl prepare`

Prepare private experiment configurations without starting a harness.

**Usage**:

```console
$ ithrl prepare [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--help`: Show this message and exit.

**Commands**:

* `shrink`: Generate a native reduction configuration...
* `compare`: Prepare one source-bound ablation without...
* `alternatives`: Prepare bounded alternative discovery...
* `interaction`: Prepare a declared interaction without...
* `ablate`: Prepare a complete frozen single-removal...

### `ithrl prepare shrink`

Generate a native reduction configuration from a saved preflight receipt.

Combine --preflight with statistical choices in --settings and explicit
call/time limits. Writes a new private experiment TOML and prints its
dry-run command without starting a harness or making provider requests.

**Usage**:

```console
$ ithrl prepare shrink [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Extracted native case directory.  [required]

**Options**:

* `--preflight <path>`: Private native preflight receipt.  [required]
* `--settings <path>`: Explicit reduction preparation TOML.  [required]
* `--output <path>`: New private experiment TOML; never overwritten.  [required]
* `--max-candidates <int range>`: Maximum candidate tests across coarse and fine search.  [1&lt;=x&lt;=10000; required]
* `--max-provider-calls <int range>`: Maximum total provider calls for calibration, search and confirmation.  [x&gt;=1; required]
* `--max-wall-time <int range>`: Total elapsed-time limit in seconds, including calibration.  [x&gt;=1; required]
* `--inter-attempt-delay <int range>`: Seconds between attempts; included in admission bounds.  [default: 0; 0&lt;=x&lt;=86400]
* `--observation-store <path>`: Forward a store path without opening it.
* `--format <human|json>`: Output format.  [default: human]
* `--help`: Show this message and exit.

### `ithrl prepare compare`

Prepare one source-bound ablation without detecting or starting a harness.

Choose an original or retained baseline and original removal IDs. Supply recorded
execution facts and explicit statistical limits, directly or through --settings.
The private output remains subject to current preflight and separate execution approval.

**Usage**:

```console
$ ithrl prepare compare [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Immutable source case directory.  [required]

**Options**:

* `--output <path>`: New private comparison bundle directory.  [required]
* `--original-workspace <path>`: Independently verified protected workspace root.  [required]
* `--baseline <original|retained>`: Reference context to ablate.  [required]
* `--objective <degradation|repair>`: Prespecified direction; defaults to degradation unless settings supply it.
* `--preflight <path>`: Recorded native preparation receipt.
* `--profile <path>`: Existing private comparison profile supplying execution facts.
* `--experiment <path>`: Exact experiment for the receipt; defaults to the case experiment.
* `--result <path>`: Published retained reduction snapshot.
* `--selection <path>`: Private explicit ContextSelection JSON; always a proposal.
* `--proposal`: Accept an unconfirmed or incompatible saved selection without preservation claims.
* `--remove <list[str]>`: Original context ID to remove; repeat for more IDs.
* `--section <list[str]>`: Original CONTEXT:INDEX:SECTION_ID to remove; repeat within one field.
* `--span <str>`: One original tool text FIELD_ID:START:END span.
* `--settings <path>`: Optional reusable comparison preparation TOML; explicit options override it.
* `--calibration-samples <int range>`: Valid calibration samples per arm, without replacement slots.  [x&gt;=1]
* `--confirmation-samples <int range>`: Fresh confirmation samples per arm, without replacement slots.  [x&gt;=1]
* `--positive-minimum-matches <int range>`: Minimum calibration matches: reference for degradation, candidate for repair.  [x&gt;=1]
* `--negative-maximum-matches <int range>`: Maximum calibration matches: candidate for degradation, reference for repair.  [x&gt;=0]
* `--alpha <float range>`: Prespecified comparison error allocation.  [0&lt;=x&lt;=1]
* `--minimum-effect <float range>`: [0&lt;=x&lt;=1]
* `--seed <int range>`: [x&gt;=0]
* `--freshness <int range>`: Frozen sampling freshness window in seconds.  [x&gt;=1]
* `--max-provider-calls <int range>`: [x&gt;=0]
* `--max-wall-time <int range>`: Comparison wall allowance in seconds.  [x&gt;=1]
* `--format <human|json>`: Human-readable or JSON output.  [default: human]
* `--help`: Show this message and exit.

### `ithrl prepare alternatives`

Prepare bounded alternative discovery without detecting or starting a harness.

Supply a saved comparison profile, or a receipt and its exact saved experiment.
Required statistics and budgets have no implicit values. The full original remains
unedited; an optional paragraph selection is frozen on candidate contexts only.

**Usage**:

```console
$ ithrl prepare alternatives [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Immutable source case directory.  [required]

**Options**:

* `--output <path>`: New private immutable plan directory.  [required]
* `--profile <path>`: Recorded comparison profile supplying execution facts.
* `--preflight <path>`: Recorded native receipt; requires its exact saved experiment.
* `--experiment <path>`: Exact resolved experiment associated with --preflight.
* `--selection <path>`: Optional paragraph-only ContextSelection applied to candidates; grants no preservation credit.
* `--settings <path>`: Optional reusable alternatives TOML; explicit options override it.
* `--margin <float range>`: Maximum tolerated preservation loss.  [0&lt;=x&lt;=1]
* `--alpha <float range>`: Whole-family error allocation; Kmax stays two.  [0&lt;=x&lt;=1]
* `--original-samples <int range>`: Fresh original confirmation samples for each member.  [x&gt;=1]
* `--candidate-samples <int range>`: Fresh candidate confirmation samples for each member.  [x&gt;=1]
* `--seed <int range>`: [x&gt;=0]
* `--freshness <int range>`: Frozen block freshness window in seconds.  [x&gt;=1]
* `--max-provider-calls <int range>`: [x&gt;=0]
* `--max-wall-time <int range>`: Entire family wall allowance in seconds.  [x&gt;=1]
* `--inter-attempt-delay <int range>`: Global pacing in seconds; defaults to zero.  [x&gt;=0]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl prepare interaction`

Prepare a declared interaction without detecting or starting a harness.

Supply a saved comparison profile, or a receipt and its exact saved experiment.
Required statistics and budgets have no implicit values. Coordinates indicate
retained components: 11 keeps A+B, 10 keeps A, 01 keeps B and 00 keeps neither.
A common selection is preserved in all four cells and grants no sample credit.

**Usage**:

```console
$ ithrl prepare interaction [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Immutable source case directory.  [required]

**Options**:

* `--output <path>`: New private immutable plan directory.  [required]
* `--profile <path>`: Recorded comparison profile supplying execution facts.
* `--preflight <path>`: Recorded native receipt; requires its exact saved experiment.
* `--experiment <path>`: Exact resolved experiment associated with --preflight.
* `--selection <path>`: Optional common omissions and frozen paragraph removal applied to every cell.
* `--settings <path>`: Optional reusable interaction TOML; explicit options override it.
* `--component-a <list[str]>`: ID in the complete component A group; repeat for each record.
* `--component-b <list[str]>`: ID in the complete component B group; repeat for each record.
* `--direction <positive|negative>`: Prespecified direction of the probability contrast J.
* `--threshold <float range>`: Strict minimum directed interaction on the probability scale.  [0&lt;=x&lt;=2]
* `--alpha <float range>`: Whole-family error allocation; each cell receives alpha/4.  [0&lt;=x&lt;=1]
* `--samples <int range>`: Fixed fresh confirmation observations in each of the four cells.  [x&gt;=1]
* `--seed <int range>`: [x&gt;=0]
* `--freshness <int range>`: Complete family confirmation freshness window in seconds.  [x&gt;=1]
* `--max-provider-calls <int range>`: [x&gt;=0]
* `--max-wall-time <int range>`: Entire family wall allowance in seconds.  [x&gt;=1]
* `--inter-attempt-delay <int range>`: Global pacing in seconds; defaults to zero.  [x&gt;=0]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.

### `ithrl prepare ablate`

Prepare a complete frozen single-removal family without starting a harness.

Exactly one selection source is required. Earlier preservation is provenance,
never execution authority or new confirmation evidence. Statistical settings
and complete-family budgets have no implicit values.

**Usage**:

```console
$ ithrl prepare ablate [OPTIONS] {case}
```

**Arguments**:

* `case <path>`: Immutable source case directory.  [required]

**Options**:

* `--profile <path>`: Recorded comparison profile supplying execution facts.  [required]
* `--output <path>`: New private immutable plan directory.  [required]
* `--selection <path>`: Private saved context selection; preservation is unconfirmed.
* `--result <path>`: Saved deterministic or sampled reduction supplying a selection.
* `--settings <path>`: Optional reusable ablation TOML; explicit options override it.
* `--margin <float range>`: Original-relative preservation tolerance.  [0&lt;=x&lt;=1]
* `--alpha <float range>`: Error allocation for the single conjunction claim.  [0&lt;=x&lt;=1]
* `--original-samples <int range>`: Fresh original observations in every final pair.  [x&gt;=1]
* `--candidate-samples <int range>`: Final observations of the frozen candidate.  [x&gt;=1]
* `--neighbor-samples <int range>`: Final observations of each distinct neighbor.  [x&gt;=1]
* `--seed <int range>`: [x&gt;=0]
* `--freshness <int range>`: One complete-family confirmation window in seconds.  [x&gt;=1]
* `--max-provider-calls <int range>`: [x&gt;=0]
* `--max-wall-time <int range>`: Entire family elapsed allowance in seconds.  [x&gt;=1]
* `--inter-attempt-delay <int range>`: Global pacing in seconds; defaults to zero.  [x&gt;=0]
* `--format <human|json>`: [default: human]
* `--help`: Show this message and exit.
