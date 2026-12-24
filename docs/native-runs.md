---
description: Extract a saved Codex or Copilot decision, choose a behavior to track and check what the native runner can reconstruct safely.
---

# Native runs

Native runs send reconstructed context to a model provider. Check the
[supported inputs](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs)
and [prerequisites](#native-prerequisites) before choosing a workflow. You can
[inspect recorded compaction](inspection.md#inspect-recorded-compaction) directly from a saved
session without sending anything to a model.

For an experiment, [select a saved decision](#select-a-saved-decision), then follow the guide
for your question.

<!-- Preserve bookmarks to sections moved into separate guides. -->
<!-- rumdl-disable MD033 -->

- <span id="prepare-native-reduction"></span>[Reduce context](reduction.md) to find a smaller
    input that preserves the behavior.
    <span id="1-inspect-the-local-capabilities"></span>[Check capabilities](reduction.md#1-inspect-the-local-capabilities),
    <span id="2-configure-the-experiment"></span>
    <span id="optional-section-removal-settings"></span>[configure the experiment](reduction.md#2-configure-the-experiment),
    <span id="3-generate-and-inspect-the-complete-plan-and-budget"></span>[review the budget](reduction.md#3-generate-and-inspect-the-complete-plan-and-budget)
    and
    <span id="4-run-the-experiment"></span>[run the reduction](reduction.md#4-run-the-experiment).
- <span id="context-fuzzing"></span>[Fuzz prior user text](fuzzing.md#use-a-saved-session) to find
    additions that lower the match rate. A
    <span id="run-the-synthetic-native-campaign"></span>[synthetic campaign](fuzzing.md#run-the-synthetic-native-campaign)
    also exercises the native runner and uses model requests.
- [Compare two contexts](comparison.md#use-a-saved-session) to test whether a specified change
  helps or hurts.

<!-- rumdl-enable MD033 -->

For alternative discovery, interactions and single-removal ablation, use the
[provider-free examples](index.md#explore-context-effects-without-a-provider).

## Select a saved decision

A **decision** is the response or tool request you want to investigate. A **case** stores
the decision, its context and dependencies, and a copy of the exact session bytes. The session
can contain credentials, code and tool arguments. Use a new case path in a private directory
outside the original workspace. See [data and privacy](results.md#data-and-privacy) before
sharing output.

### Choose a behavior

Decide what counts as a match before extracting the case. By default, a final response must
match the saved text exactly. If wording can vary, choose a **predicate**, the test ithrl applies
to each new response or tool request.

| Question | Extraction option | What counts as a match |
| --- | --- | --- |
| Does the answer mention a particular command? | `--text-contains 'uv sync'` | The response includes that exact substring. |
| Does the answer mention a service under either spelling? | `--text-contains-any 'Databricks' --text-contains-any 'databricks'` | The response includes at least one spelling. |
| Does the agent request a command? | `--command-contains 'uv sync'` | The shell request contains the substring and preserves the selected tool identity and action count. |

Check the predicate against examples you would accept and reject. Both “Run uv sync” and
“Avoid uv sync” match `uv sync`. That test measures mention. If you need to distinguish the
recommendations, narrow the predicate or reconsider the question. See the
[paragraph-removal investigation](research/ordinary-session-investigation.md) for a measured
example and its limits.

Matches are literal and case-sensitive. Use one predicate type per extraction. It must match
the saved decision. A [comparison](selections.md#use-a-different-predicate) can subsequently
test a new predicate in the same target category. Changing a predicate after seeing outcomes
requires a new experiment.

### Extract the case

Replace `CASE` with a new case path. Run `ithrl extract --output CASE` in a terminal to browse
supported session stores and choose a completed decision. To work from a saved file, replace
`path/to/session.jsonl` with its path in one of the commands. A complete selection writes the
case immediately.

For native runs with ithrl 0.6.1, choose a path outside ithrl's data directory to avoid
[`storage-overlap`](troubleshooting.md#native-setup-and-preflight).

For exact matching, use:

```bash
ithrl extract path/to/session.jsonl --output CASE
```

For a literal final-response predicate, replace `DECISION_ID` and the example phrases with
values for your decision:

```bash
ithrl extract path/to/session.jsonl --decision DECISION_ID --target final-response \
  --text-contains-any 'Databricks' --text-contains-any 'databricks' --output CASE
```

For non-interactive selection from a session store, replace `HARNESS` with `codex` or
`copilot`. Use the session, decision and target IDs reported by that adapter. When a selection
is missing, non-interactive output lists available IDs without session content or source paths.

```bash
ithrl extract --harness HARNESS --session SESSION_ID \
  --decision DECISION_ID --target TARGET_ID --output CASE --format json
```

Extraction makes no model requests. Keep the case directory intact. Use its path as `CASE`
when you [reduce context](reduction.md), [fuzz earlier messages](fuzzing.md#use-a-saved-session)
or [preview a comparison](comparison.md#use-a-saved-session).

## Native prerequisites

You need:

- The CLI that recorded the session (Codex or Copilot) and its local authentication.
- Linux with Bubblewrap available and usable by the current user.
- An extracted case and the original workspace to protect.
- A private directory, mode `0700`, outside the case and original workspace for receipts,
  configuration and the observation store.

By default, the model and provider come from captured evidence and supported local harness
configuration. A comparison can
[select execution settings](comparison.md#choose-execution-settings). Returned actions are observed
and denied. Tool-side network access, hosted tools and MCP are disabled for the current runner
profiles.

### Native limits

An **attempt** runs the harness once. One attempt can make several inference requests.
The per-attempt limit bounds those requests even if the harness needs more to finish the
turn. An attempt can also fail without producing a valid observation. Budget for maximum
attempts, including permitted replacements, and review the total allowance before executing.
Neither runner enforces a monetary cap.

| Limit | Codex | Copilot |
| --- | --- | --- |
| Physical inference requests per attempt | 1–16; default 16 | 1 |
| Inter-attempt delay | Defaults to zero; measured reduction/fuzz examples use 15 seconds | Defaults to zero; measured reduction/fuzz examples use zero |
| Native output per attempt | 8 MiB | 8 MiB |
| Runner disposable state per attempt | 64 MiB; 10,000 entries | 512 MiB; 10,000 entries |
| Token usage | Reported for completed observations in the measured profiles | Available when native events report it; unknown usage remains explicit |
| Hard input-token cap | Unavailable | Unavailable |

### Codex tool-output limits

For Codex history containing tool outputs, set `tool_output_token_limit` before any TOML tables
in `$CODEX_HOME/config.toml`, or `~/.codex/config.toml` when `CODEX_HOME` is unset. For example:

```toml
tool_output_token_limit = 65536
```

Keep `config.toml` private (mode `0600`). Set a positive integer, at most `67108864`, large enough
for every retained text output. ithrl compares it with the output's serialized ASCII JSON byte size
as a conservative truncation check; the complete worker request must also fit its 64 MiB limit. A
missing or inadequate setting is refused before dispatch because the native default may truncate
history. Changing it requires a new experiment. This setting does not cap input tokens or cost.
Image/audio tool outputs are unsupported.

## Compatibility and measurements

Extraction validates record structure and recognized relationships. Codex rollouts are recognized
by their initial `session_meta` record; they have no record-schema version field. Copilot's current
adapter reads event schema `1`. Both adapters preserve unknown records without interpreting them.

Check [supported inputs](https://github.com/eberkut/ithrl/blob/main/README.md#supported-inputs) for
qualified workflows. Local operation, permission, isolation and action-denial checks plus
calibration determine whether a run can proceed; passing them does not extend public support.
Versions are recorded, not allowlisted. After changing ithrl, the harness or its configuration,
repeat the workflow's capability checks and create a new receipt or profile. Changed identities
invalidate pinned plans and incompatible saved runs.

The [Copilot fuzzing campaign](measurements.md#native-context-fuzzing) and
[CI retry investigation](research/tool-output-interventions.md#diagnosing-a-ci-retry)
used Copilot CLI `1.0.104` with Python SDK `1.0.28`. The
[project dependencies](https://github.com/eberkut/ithrl/blob/main/pyproject.toml) pin SDK
`2.0.12`. The published outcomes describe the measured combination. Check the version and
capabilities reported for your installation before comparing results.

The [measurements](measurements.md), [bundle comparisons](research/comparative-debugging.md) and
[tool output comparisons](research/tool-output-interventions.md) record tested profiles, outcomes
and costs. Tool output text qualification covers final-response targets; denied-shell bundle
comparisons retain their separate scope. Use these results to estimate usage for the recorded
workloads; request and wall-time limits are administrative ceilings.

### Codex reconstruction

The last model input before the decision must be a supported user message or a text tool
output with a unique matching call. For example, a developer message in that position can
be preserved in the extracted case but cannot start a continuation.

Codex `compacted` rollout records are preserved as evidence. The Codex runner refuses decisions
whose source prefix includes them, even if a candidate removes the record: removing a compaction
marker cannot reconstruct the history it replaced. The ordinary paragraph-removal measurement used
an uncompacted source.

For a tool-output trigger, Codex injects the captured output with its original call identity and
continues without duplicating it as new input. Preflight identifies this reconstruction as
`codex-app-server-inject-checkpoint-v1`.

Codex verifies the returned thread policy and identity before inserting history or starting a
turn. Startup warnings are retained in private native output. A policy mismatch or a configuration
warning after verification stops the attempt.

The Codex final-response profile appends a fixed developer instruction declaring a context-only
continuation: tools are unavailable, the response must use the restored context, and missing
evidence must be stated. Captured developer instructions remain its prefix. The default
reconstruction preserves captured history and the decision input. When the selected model or
provider differs from the capture, reconstruction omits historical reasoning records, including
summaries, from both inputs. The profile records this policy and
reports `reasoning_omitted`; source evidence and the fixed trigger remain unchanged. Interpret the
comparison under that resolved history policy. The runner fingerprint binds the continuation
instruction and resolved settings.

### Copilot reconstruction

Copilot restores the selected session prefix through its installed CLI and SDK. Eligible prior-user
appends and paragraph removals require final-response targets. Reconstruction also implements
whole-record removal and comparison's
[source-bound tool output text spans](architecture.md#source-bound-tool-output-text).
Before forwarding, the runner checks that live policy and model evidence belongs to the primary
agent and that the request offers no tools for a final response or only `bash` for a shell action.
Shell execution stays denied. An SDK that sends an opaque body or unsupported request fields can
fail this check even after successful preparation.

A session with captured instructions can fail replay even if extraction succeeded. For the
supported `sandbox-guidance` history, the runner verifies the system message, guidance, task and
retained tool batches against the outgoing request before forwarding it. Subagent records, task
attachments and history changes such as a rewind can prevent replay. Removing those records
from a candidate cannot make the source eligible. See the
[Copilot history checks](architecture.md#copilot-history-and-action-checks) for the exact limits.
