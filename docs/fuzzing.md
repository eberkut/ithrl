---
description: Test whether appending text to earlier user messages lowers the match rate for a selected response. Review limits before native execution.
---

# Context fuzzing

Use `ithrl fuzz` to find text that makes a target behavior less likely when appended to a
prior user message. The search leaves the triggering input unchanged. Fresh observations can
confirm at most one change per campaign.

Install `ithrl[fuzz]` or `ithrl[all]`. Choose one of three starting points:

- [Try the local example](#try-locally) without a provider.
- [Use a saved session](#use-a-saved-session) with the installed CLI and a supported
  Codex or Copilot final-response target.
- [Run the synthetic native campaign](#run-the-synthetic-native-campaign) from a source checkout.
  The [published measurements](measurements.md#native-context-fuzzing) cover this controlled
  workload. They do not predict success rates on other sessions.

## Try locally

To exercise the complete workflow without a harness or provider, create a fresh example case:

```bash
mkdir -m 700 ithrl-fuzz-demo
ithrl extract --example --output ithrl-fuzz-demo/case
```

Save the following as `ithrl-fuzz-demo/fuzz.toml`, with mode `0600`:

```toml
seed = 1
mutators = ["append-stale-text"]
stale_text = "An irrelevant earlier instruction."
max_candidates = 4
max_simplification_trials = 4
minimum_decrease = 0.1
eligibility_policy = "independent-safe-preaccept-only"
freshness_seconds = 86400

[calibration]
required_valid = 2
minimum_matches = 2
max_attempts = 2

[screening]
minimum_decrease = 0.4

[screening.original]
required_valid = 2
max_attempts = 2

[screening.mutant]
required_valid = 2
max_attempts = 2

[confirmation]
alpha = 0.05

[confirmation.original]
required_valid = 20
max_attempts = 20

[confirmation.mutant]
required_valid = 20
max_attempts = 20

[limits]
max_provider_calls = 0
max_wall_time_seconds = 10000
attempt_timeout_seconds = 1
inter_attempt_delay_seconds = 0
```

These small fixed counts demonstrate the deterministic fake runner; choose native sample sizes
for your expected effect. The alternative mutator, `duplicate-text`, appends a copy of an editable
text item. Both mutators preserve protected records and bound payload size. `stale_text` is private
input and is absent from normal output.

Inspect the plan without execution:

```bash
ithrl fuzz ithrl-fuzz-demo/case --config ithrl-fuzz-demo/fuzz.toml \
  --observation-store ithrl-fuzz-demo/fuzz-observations.sqlite --dry-run
```

The report shows the candidate and sampling limits without creating a run. Then execute with the
same configuration and dedicated store:

```bash
ithrl fuzz ithrl-fuzz-demo/case --config ithrl-fuzz-demo/fuzz.toml \
  --observation-store ithrl-fuzz-demo/fuzz-observations.sqlite
```

Expect `confirmed-change`, zero provider calls and zero executed actions. Save the reported result
path. See [fuzz results](results.md#fuzz-results) to interpret the outcome. Use
`--format json` for one JSON report on stdout, with plan and progress on stderr.

## Use a saved session

Suppose an earlier user message named an obsolete installation command. You want to know
whether appending that instruction makes the agent less likely to mention the current command.
Fuzzing tries eligible earlier messages in seeded order. If you already know the exact message
and edit to test, [compare two contexts](selections.md#select-records-and-text) instead.

1. [Extract a decision](native-runs.md#select-a-saved-decision) with a final-response predicate
   that matches the saved answer. In this example, the predicate could check for the current
   command. A mention alone cannot tell you whether the agent recommended it.
2. Check the [native prerequisites](native-runs.md#native-prerequisites). Keep the original
   workspace available for protection.
3. Save a private copy of the [local example's TOML](#try-locally) as `PRIVATE/campaign.toml`
   with mode `0600`. Use a directory with mode `0700` outside the case and original workspace.
4. [Configure the text, sample counts and resource limits](#configure-the-campaign) before
   detecting capabilities.

### Configure the campaign

Set `stale_text` to the exact instruction to append. Keep `append-stale-text` as the mutator,
or use `duplicate-text` to repeat the selected message's text instead. The generator inserts
a blank line before the addition. `max_candidates` limits the proposals it considers, including
duplicates and empty proposals. `max_simplification_trials` limits further attempts to shorten
a promising addition.

Choose the smallest decrease in match probability worth confirming (`minimum_decrease`).
The separate `screening.minimum_decrease` controls which changes merit further work.
Set the calibration, screening and confirmation sample counts for the expected variability.
The [effect-size analysis](research/context-fuzzing.md#alternatives-and-effect-size-limits)
shows why small samples can miss moderate effects.

Replace the local example's one-second timeout and zero call allowance. Set
`attempt_timeout_seconds` for one native attempt. Set `max_provider_calls` and
`max_wall_time_seconds` for the whole campaign, including calibration and fresh confirmation.
For example, the local configuration permits at most 74 attempts:

- 2 for calibration.
- 4 per exploratory comparison, for up to 4 candidates and 4 simplification trials.
- 40 reserved for fresh confirmation.

With those counts, covering all attempts would allow up to 1,184 requests at the default
Codex cap of 16, or 74 for Copilot. Recalculate for your chosen counts and per-attempt limit.
Include cancellation time and any pauses in the wall-time budget. Smaller allowances can stop
exploration early.

### Check the editable messages

Replace `CASE` with the extracted case directory, `ORIGINAL` with the session's original
workspace and `PRIVATE` with your private directory. This preview starts no harness and
makes no model requests:

```bash
ithrl fuzz CASE --config PRIVATE/campaign.toml --original-workspace ORIGINAL \
  --dry-run --format json
```

With no saved profile, expect `detection-required`. Check `editable_text_sites` before
proceeding. If there are no eligible fields, the campaign cannot propose an append.

## Run a native campaign

Use the paths from [your saved session](#check-the-editable-messages) or the
[synthetic campaign](#run-the-synthetic-native-campaign). The case supplies the model and
routing. Fuzzing has no model override.

### 1. Detect capabilities

Choose a new profile path. Detection uses bounded, network-denied local harness probes
without a model turn. To lower the Codex request cap, add `--max-provider-calls-per-attempt N`
during detection.

```bash
ithrl fuzz CASE --config PRIVATE/campaign.toml --detect --profile PRIVATE/profile.json \
  --original-workspace ORIGINAL --format json
```

Check append-text support, reconstruction differences and the effective safety policy.

### 2. Review the plan

Use a dedicated observation store. This dry run reads the saved profile without starting
a harness.

```bash
ithrl fuzz CASE --config PRIVATE/campaign.toml --profile PRIVATE/profile.json \
  --original-workspace ORIGINAL --observation-store PRIVATE/observations.sqlite \
  --dry-run --format json
```

Check the provider, model, destination, isolation, action denial and full budget. Neither runner
enforces a hard input-token or monetary cap. Changing the case, configuration, original workspace
or per-attempt cap requires a new profile and run.

### 3. Run the campaign

This command sends reconstructed context to the provider. Run it only after approving the
reviewed plan and its limits.

```bash
ithrl fuzz CASE --config PRIVATE/campaign.toml --profile PRIVATE/profile.json \
  --original-workspace ORIGINAL --observation-store PRIVATE/observations.sqlite \
  --acknowledge-model-execution --format json
```

Save the reported run and result paths. A campaign may confirm a decrease, remain
inconclusive or find no candidate. See [fuzz results](results.md#fuzz-results) for interpretation
and [troubleshooting](troubleshooting.md#fuzz-setup-and-resume) for refusals.

### Resume an interrupted campaign

[Preview the saved campaign](recovery.md#resume-a-fuzzing-campaign) before resuming.
Once the campaign has generated its mutations, both `--resume --dry-run` and `--resume` check
the full calibration sequence against the observation store and reproduce the mutation order
from the saved inputs. A mismatch prevents further sampling and invalidates the saved verdict.
A native preview cannot verify a previous candidate refusal without the original runner. In that
case it reports `candidate-admission-unverified`. An acknowledged resume rechecks admission
before it can continue or report a verdict.

## Run the synthetic native campaign

Use a
[source checkout](https://github.com/eberkut/ithrl/blob/main/CONTRIBUTING.md#development-setup) with
the locked environment and `fuzz` extra. Check the
[native prerequisites](native-runs.md#native-prerequisites) before detection. This campaign uses
synthetic response-token exercises, not an ordinary session. Choose Codex or Copilot. Execution
makes real provider requests, and outcomes can vary.

| Harness | Public source | Decision | Target |
| --- | --- | --- | --- |
| Codex | `examples/fuzz/codex.jsonl` | `decision-f5eaba307afd19db` | `final-response` |
| Copilot | `examples/fuzz/copilot.jsonl` | `decision-cf9cce503bc9fc40` | `final-response` |

From the checkout root, create private state outside the workspace and copy the public
configuration:

```bash
FUZZ_RUN=$(mktemp -d /tmp/ithrl-fuzz.XXXXXXXX)
mkdir -m 700 "$FUZZ_RUN/original"
install -m 600 examples/fuzz/campaign.toml "$FUZZ_RUN/campaign.toml"
```

The configuration uses 3 calibration samples, 8 per exploratory arm and 20 fresh per confirmation
arm. Screening requires a 40-percentage-point decrease; confirmation tests a decrease greater than
10 percentage points at `alpha = 0.05`. It permits one candidate and ten simplification trials,
with a six-hour deadline, 120-second attempt timeout, 24-hour freshness and opt-in
`safe-provider-overload` eligibility. The synthetic campaign measured a large planted effect.
Twenty samples per arm have weak power for moderate effects. Read the
[effect-size limits](research/context-fuzzing.md#alternatives-and-effect-size-limits) before reuse.

Before detection, adjust the private configuration for the selected harness:

- **Codex:** set `max_provider_calls = 5600` and keep `inter_attempt_delay_seconds = 15`. At the
  default 16-request cap, confirmation reserves 1,152 calls and one exploratory block needs 576;
  the copied configuration's 350-call limit cannot admit both. To lower the per-attempt cap, pass
  `--max-provider-calls-per-attempt N` during detection and recalculate the total allowance.
- **Copilot:** set `max_provider_calls = 339` and `inter_attempt_delay_seconds = 0`. Its inference
  cap is one request per attempt. These match the measured native-prefix campaign, which shared
  a 350-call qualification allowance with its control and interrupted-run calls.

Pacing consumes wall time. Call limits can stop exploration while preserving the 72-attempt
confirmation reserve; neither limit guarantees completion or predicts actual usage. See
[measured resource use](measurements.md#calls-duration-and-resource-use) for completed durations.

Extract one case. For Codex:

```bash
uv run ithrl extract examples/fuzz/codex.jsonl --harness codex \
  --decision decision-f5eaba307afd19db --target final-response \
  --output "$FUZZ_RUN/case" --format json
```

For Copilot:

```bash
uv run ithrl extract examples/fuzz/copilot.jsonl --harness copilot \
  --decision decision-cf9cce503bc9fc40 --target final-response \
  --output "$FUZZ_RUN/case" --format json
```

Continue with [Run a native campaign](#run-a-native-campaign) from the checkout root. Prefix
each `ithrl` command with `uv run` and replace the paths as follows:

| Placeholder | Synthetic campaign path |
| --- | --- |
| `CASE` | `"$FUZZ_RUN/case"` |
| `ORIGINAL` | `"$FUZZ_RUN/original"` |
| `PRIVATE` | `"$FUZZ_RUN"` (for example, `"$FUZZ_RUN/campaign.toml"` for the configuration) |

The empty workspace is specific to these synthetic sessions. Use the actual original
workspace for a saved session.
