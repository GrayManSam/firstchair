# Provider contract inventory

## Live read-only adapters

`firstchair run --provider codex|claude|grok|copilot|agy` uses the commands below. The
controller checks `--version` first and accepts only a verified version or
one inside the compatible range in `src/firstchair/versions.py`.

| Provider | Verified | Command | Prompt |
| --- | --- | --- | --- |
| Codex CLI | 0.170.0, 0.171.0 | `codex --ask-for-approval never exec --ephemeral --sandbox read-only --skip-git-repo-check --color never --config mcp_servers={} --config features.plugins=false --config features.apps=false --json -` | stdin |
| Claude Code | 2.1.328, 2.1.329 | `claude -p --output-format json --no-session-persistence --setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools TOOLS --permission-mode dontAsk` | stdin |
| Grok Build | 1.0.77 | `grok --no-auto-update --prompt-file FILE --output-format streaming-json --no-subagents --disable-web-search --sandbox workspace --permission-mode dontAsk --tools TOOLS --deny mcp__* --deny Edit --deny Write --deny Bash --deny run_terminal_command --deny WebFetch` | file |
| GitHub Copilot CLI | 1.0.117 | `copilot -p "…instructions are in the file FILE…" --output-format json --no-auto-update --no-color --disable-builtin-mcps --no-ask-user --disallow-temp-dir --add-dir DIR --usage-output-file DIR/usage.json --deny-tool shell --deny-tool write --deny-tool url --deny-tool memory` | file (`-p` ignores stdin) |
| Antigravity CLI | 1.5.20 | `agy --output-format json --disable-slash-commands --settings '{"permissions":{"allow":[],"deny":["command(*)","write_file(/)","read_url(*)","execute_url(*)","mcp(*)"]}}'` | stdin |

`TOOLS` is empty without `--workspace`. With a workspace it is
`Read,Grep,Glob` for Claude Code and `read_file,list_dir,grep` for Grok
Build. The working directory is the workspace, or an empty temporary
directory. The child environment is the controller allowlist plus `HOME`,
`USER`, XDG directories, proxy and CA variables and the provider's own home
variable (`CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `GROK_HOME`, `COPILOT_HOME`).
Credential variables such as `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`XAI_API_KEY`, `GH_TOKEN`, `GITHUB_TOKEN`, `COPILOT_GITHUB_TOKEN`,
`GEMINI_API_KEY` and `GOOGLE_API_KEY` are removed.

**Antigravity acts without asking in headless runs.** On 1.5.20 an `agy`
run with an empty `permissions.allow` list still ran `ls` and created a
file, and it inherits whatever the user's own `settings.json` pre-approves
(on the development host that included `gh`). Only explicit deny rules
stopped both actions, so every Firstchair `agy` command passes them through
`--settings`, which applies for that run only. Anyone scripting `agy`
elsewhere must add deny rules too: an empty allow list is not safe.

Antigravity saves every headless run as a conversation and reports its
`conversation_id`. After each run Firstchair deletes exactly that one with
`agy conversations clean --yes ID`, and only when the ID is a well-formed
UUID, since `clean` with no ID matches every saved conversation.
Copilot's `-p` run keeps its session too; Copilot has no command to delete
one.

Host findings on 2026-11-20 (Fedora 43):

- Grok Build `--tools ""` still offers `run_terminal_command`, and `--tools`
  never removes MCP tools. A user's configured MCP servers, including ones
  with write actions, stay callable unless denied. The adapter therefore
  combines `--permission-mode dontAsk` with explicit `--deny` rules, including
  `--deny run_terminal_command`. The 2026-11-20 host note did not recheck
  whether that deny name removes the tool.
- Grok Build streaming-json emits `available_commands`, a series of `text`
  fragments, `usage`, and a final `end` with `stopReason: end_turn` and a
  `usage` object. The reply is the concatenated `text` data.
- Codex CLI 0.171.0 emits the same event sequence as 0.170.0.
- Codex CLI 0.172.0 still starts MCP servers that come from installed
  plugins when `mcp_servers={}` is set (observed 2026-12-01 with a
  marketplace plugin). The adapter and delegate workers therefore also pass
  `features.plugins=false` and `features.apps=false`, after which no MCP
  server starts.
- Claude Code 2.1.329 on an account without headless allowance exits 1 with
  a result envelope where `is_error` is true and `api_error_status` is 429.
  Firstchair reports `rate_limited`. A successful 2.1.329 reply on this host
  is still unverified, so the Claude success path relies on the documented
  envelope. `rate_limited`, `provider_unavailable`, and `provider_timeout`
  retire that seat for the rest of the run. A seat is one provider under one
  sign-in, so a second named account of the same provider is a separate seat.
  `firstchair resume --retry-exhausted` clears the retired seats. The next named provider, from
  `--reviewer` or `--fallback`, finishes the current stage and any stage
  that seat would have done. A single remaining provider completes the run.
  `authorization_failed` and every other code stop the run. `firstchair resume`
  continues from the last saved stage after an interrupt or after every
  named provider was out of usage.

## Real usage readers

`firstchair run --rotate-accounts` and `firstchair auth usage --refresh` ask
the signed-in CLI how much of an account is used. Firstchair does not open
a credential file or call a provider web API itself. A reader that fails
or returns an unexpected shape reports nothing, and the account falls back
to counted usage.

| Provider | Checked version | Command | Fields read |
| --- | --- | --- | --- |
| Codex CLI | 0.171.0 | `codex app-server`, newline-delimited JSON-RPC: `initialize`, `initialized`, then `account/rateLimits/read` | `rateLimits.primary` and `secondary`: `usedPercent`, `windowDurationMins`, `resetsAt`. `ordinaryUsageAllowed`. `accountId` is not kept |
| Claude Code | 2.1.332 | `claude --setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}'` in a pseudo-terminal in `$XDG_STATE_HOME/firstchair/claude-usage-probe` (one empty folder; its trust prompt is accepted once), then `/usage` | `Current session … N% used Resets 8:50pm (ZONE)` and `Current week (all models) … N% used Resets Dec 5, 7pm (ZONE)`. Per-model weekly windows are left out. Anything else fails closed |
| Claude Code (no pseudo-terminal) | 2.1.330 | `claude -p FIXED_PROMPT --tools "" --setting-sources "" --no-session-persistence --strict-mcp-config --mcp-config '{"mcpServers":{}}' --output-format stream-json --verbose` | The last `rate_limit_event`: `rate_limit_info.status` and each `unifiedWindows` entry's `utilization` and `resetsAt`. A `result` with `api_error_status` 429 is a refusal |
| Grok Build | 1.0.77 | `grok --no-auto-update --no-alt-screen --minimal --disable-web-search --no-subagents` in a pseudo-terminal (`src/firstchair/tty_probe.py`) in an empty temporary folder, then `/usage` typed into the session | `Weekly limit: N%` and `Next reset: Month D, HH:MM` (local time), or the full panel's `Weekly limit (PLAN)` / `N%` / `Resets:`. Also 5-hour, daily, hourly and monthly windows. Anything else fails closed |
| GitHub Copilot CLI | 1.0.117 | `copilot --no-auto-update --no-color --disable-builtin-mcps` in a pseudo-terminal in `$XDG_STATE_HOME/firstchair/copilot-usage-probe`, then `/usage` | The `Plan`, `Session` and `Weekly` rows: `N% used • resets in N days` (Plan is 30 days, Weekly 7). The account name on the same screen is not read. Anything else fails closed |
| Antigravity CLI | 1.5.20 | `agy` in a pseudo-terminal in `$XDG_STATE_HOME/firstchair/agy-usage-probe`, then `/usage` | Each `… MODELS` group's `Weekly Limit Remaining … N%`, as used = 100 − N. The group holding the model in the status bar counts, otherwise the most used one. The account email on the same screen is not read. Anything else fails closed |

The Codex shape matches the schema from `codex app-server generate-json-schema`,
which marks the app server experimental. The Claude event was observed on
one signed-in account on 2026-11-21 and is not in Claude Code's `--help`.
Both readers were run on the development host against the default
sign-ins. Rotation across several real accounts of one provider has not
been run. On POSIX, Claude Code's usage comes from its own `/usage` screen,
read the same way as Grok's below: no prompt is sent, and the reading is kept
15 minutes because a read starts a whole session (about three seconds). The
probe runs with no settings sources, so the user's hooks, plugins and MCP
servers do not run, in one fixed empty private folder, so the trust prompt
appears once. It creates no transcript, because no message is sent. Checked on
Claude Code 2.1.332 (Pro) on 2026-11-30 against `/usage` typed by hand. Where
there are no pseudo-terminals, the older reader sends one short fixed prompt.

`grok usage --json` refuses to show plan usage outside an interactive
session, even with a background leader (`grok agent leader`) running. So the
Grok reader opens Grok's own interactive session the way a person would,
types `/usage`, reads the answer and stops the session's process group. The
probe answers the terminal queries Grok waits on at startup (cursor
position, `XTVERSION`), treats the status bar (`· /help`, the context meter)
as "ready", and turns cursor moves into spaces before parsing. No prompt is
sent and no model runs. A reading takes about four seconds, so it is
refreshed at most every 15 minutes like Claude's. Grok files an empty session
for the probe's temporary folder. The reader removes that one folder,
`$GROK_HOME/sessions/<the folder, URL-encoded>`, and nothing else. Checked
on Grok Build 1.0.77 (SuperGrok, Linux) on 2026-11-30 against `/usage` typed
by hand. The reader is POSIX only.

Copilot and Antigravity are read the same way: no prompt is sent. Copilot
1.0.117 draws `? help` in its status bar (older builds drew `/help`), and the
reader waits for either beside the `❯` prompt. Copilot saves an empty
session for each probe under `$COPILOT_HOME/session-state/<id>/`. The reader
then removes only sessions whose `workspace.yaml` names exactly the probe
folder and whose events are all `session.*` bookkeeping, so no conversation
is touched. Both were checked against the real CLIs on 2026-12-01.

## Maintainer delegation workers

`firstchair delegate` and `firstchair conduct` launch worker CLIs in a git
worktree. This is separate from `firstchair run`, which stays read-only.
The Claude worker command was checked against `claude --help` on Claude Code
2.1.330. No model prompt was sent for this check. Reply text is accepted
only by `parse_claude_json` and the version gate in `versions.py`. A process
exit of 0 with a rejected envelope is a failed part.

| Provider | Worker command |
| --- | --- |
| Codex CLI | The existing delegate command: `exec --ephemeral`, `read-only` or `workspace-write`. |
| Claude Code | `claude --restricted -p --output-format json --no-session-persistence --setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools TOOLS --permission-mode MODE --permission-prompts none` |
| Grok Build | A read worker uses the live deny list above, with `--output-format json`, `--permission-mode dontAsk`, `--disable-web-search` and tools `read_file,list_dir,grep`. A write worker stays `--permission-mode bypassPermissions` with no `--deny` rules, which is why it needs `--allow-grok-write`. Both pass `--no-subagents`. Seat `self` starts another Grok process. That process does not start its own subagents. |
| GitHub Copilot CLI | The live command above with `--allow-tool write` instead of `--deny-tool write` for a write part, plus `--model` and `--reasoning-effort`. Deny rules win over every allow, and in `-p` a tool request no rule allows is denied. Copilot Fusion is `--model fusion` (see below). |
| Antigravity CLI | The live command above. A write part drops `write_file(/)` from the deny list and keeps the rest. `--model` and `--effort` pass through. |

`TOOLS` is `Read,Grep,Glob` for a read part. A write part uses
`Read,Grep,Glob,Edit,Write`. `MODE` is `dontAsk` for a read part and
`acceptEdits` for a write part. `--restricted` on 2.1.330 removes command
and WebFetch tools unless `--tools` names them, and confines file tools to
the working directory. The controller sets that directory to the part's
worktree and does not name Bash, PowerShell, or WebFetch.

### Copilot Fusion

Copilot Fusion is GitHub's server-side multi-model router. A delegate
worker or a conduct part picks it with `--model fusion`, `--model
fusion:TIER` or `--fusion-tier TIER` (score parts: `"model": "fusion"` or
`"fusion:TIER"` on a `copilot` seat). `firstchair run` stages pass no model
to any provider, so they have no Fusion option. Sources, quoted from the
[Copilot CLI changelog](https://github.com/github/copilot-cli/blob/main/changelog.md)
and the installed 1.0.117's own help:

| Version | Entry |
| --- | --- |
| 1.0.104 | "Managed model "fusion" now starts sessions on Auto and applies fusionTier settings" |
| 1.0.106, 1.0.107 | "Shell completion for --model suggests the fusion alias"; "Add a Fusion tier setting to `copilot config`" |
| 1.0.106, 1.0.107 | "`copilot help environment` now says a `COPILOT_AUTO_TIER` value of "fast" is ignored with a notice rather than rejected" |
| 1.0.108 | "copilot help limits now quotes the rate-limit prompt as local sessions show it, "Switch to Copilot Fusion mode?", instead of "Switch to auto mode?"" |
| 1.0.124 | "Choose a Copilot Fusion tier when launching the CLI in ACP mode with `--fusion-tier` or `--auto-tier`" |
| 1.0.117 `copilot help config` | `fusionTier`: "Copilot Fusion tier used when the selected model is Auto: "standard", "high", or "max". Set with `copilot config fusionTier <tier>`; a managed organization setting may override it". "The CLI and SDK accept `fusion` as the model name; stored model IDs remain `auto`" |
| 1.0.117 `copilot help environment` | `COPILOT_AUTO_TIER`: "optionally set the Auto routing profile to "efficiency", "balance", or "intelligence" […] Requires the effective model to be Auto and is overridden by --auto-tier or persisted configuration" |

So `COPILOT_AUTO_TIER` is not the Fusion tier: it names an Auto routing
profile, a separate setting. Outside ACP mode, the only official way to
choose standard, high or max is the persisted `fusionTier` setting, and
Firstchair runs prompt mode (`-p`), not ACP. The contract is therefore:

- The worker command gets `--model fusion` and nothing else for Fusion. No
  tier flag and no `COPILOT_AUTO_TIER` are passed.
- Before a Fusion worker starts, Firstchair runs `copilot --version` and
  `copilot config fusionTier` with the worker's environment (so a named
  sign-in's `COPILOT_HOME` is used). Both read local state and send no
  prompt. `copilot config KEY` prints the value, or exits 1 when it is
  unset.
- Fails closed: a version below 1.0.106 or an unreadable version is
  refused. A requested tier the setting does not name (or an unset setting)
  is refused with the `copilot config fusionTier TIER` command to run.
  Firstchair never writes the user's Copilot settings. An organization's
  managed tier can still override the setting; Firstchair cannot see it.
- A Fusion model or tier for another provider, an unknown tier, or a
  shorthand and `--fusion-tier` naming different tiers is refused.
- Recording: `--usage-output-file` lists usage per model
  (`modelMetrics.<model>`). For a Fusion run the outcome event gets
  `models_used` (those names, most `outputTokens` first, without the
  router names `auto` and `fusion`), `model_used` (the first of them, else
  the reply event's `model` when it is not a router name, else
  `fusion:TIER` or `fusion`) and `fusion_tier` (the one asked for, else the
  configured one). Whether Copilot 1.0.117 writes routed model names there
  for a Fusion run has not been checked against a real run; if it writes
  only `auto`, the run records `fusion:TIER`. No name is ever guessed.

Copilot's rate-limit question "Switch to Copilot Fusion mode?" ("Switch to
auto mode?" in remote sessions) offers Yes, "Yes, and always switch when
rate limited (saves a setting)" and No (`copilot help limits`, 1.0.117).
Firstchair never answers it: worker stdin is `/dev/null`, and the usage
probe checks every screen for it before typing anything, since Enter would
choose Yes. The question means the account hit a rate limit, so it maps to
`rate_limited`, not `consent_required`: found in Copilot's stderr or in an
`error` or `session.error` event, never in assistant text, it fails the
worker or stage, rests the account, and lets rotation or a fallback take
the work. A worker that times out while the question is in its logs is
also recorded as `rate_limited`. The question has not been seen in a real
`-p` run; the fixtures use the wording from Copilot's help.

## Historical provider discovery

The following observations predate the live adapters. Use the live
read-only adapter table above for current supported commands and versions.

| Provider | Observed version | Candidate headless contract |
| --- | --- | --- |
| Codex CLI | 0.170.0 | `codex exec --json` emits JSONL. The CLI exposes a read-only sandbox and ephemeral mode. Use stdin for prompts and inspect its permissions and configuration controls before integration. |
| Claude Code | 2.1.328 | `claude -p` supports JSON, streaming JSON and output schema validation. Validate permission mode and tool availability independently from the output schema. |
| Grok Build | 1.0.77 | `grok --no-auto-update -p TASK --output-format streaming-json` uses newline-delimited events. Verify unattended denial behavior and sandbox scope before enabling it. |

For alpha, test supported event versions, terminal result detection, timeout
and cancellation, authentication failure and unknown usage with fixtures.
Treat provider output as data. Keep executable selection, working directory,
permissions and budget in controller-owned policy. Each current subprocess
invocation uses a fresh `firstchair-workspace-*` directory and does not inherit
the controller cwd. The child environment is an allowlist: interpreter and
loader paths, locale, and `FIRSTCHAIR_TEST_*`. API keys and `HOME` are not
passed. Saved run records replace values of environment names containing
`SECRET`, `TOKEN`, `PASSWORD`, `CREDENTIAL`, `API_KEY`, or `_KEY` when the
value is at least 12 characters. The replacement text is `[redacted]`.
POSIX timeout kills that process group. This check uses
a synthetic process tree. It does not launch Codex, Claude Code, or Grok.

## Result parsing

The parsers return a common `Reply(text, usage)`. The version gate distinguishes
verified versions from compatible releases. It rejects other versions and
prerelease strings with `unsupported_provider_version`.

| Provider | Verified versions | Accepted range |
| --- | --- | --- |
| Codex CLI | 0.170.0, 0.171.0 | 0.170.0 inclusive to 0.180.0 exclusive |
| Claude Code | 2.1.328, 2.1.329 | 2.1.328 inclusive to 2.2.0 exclusive |
| Grok Build | 1.0.77 | 1.0.77 inclusive to 1.1.0 exclusive |

Measured usage requires both input and output counts and at least one nonzero
count. Missing, incomplete, or all-zero usage is recorded as unknown. Reported
counts used by the parser must be integers from zero through 2⁶³ − 1.
Malformed usage fails closed. Token counts alone do not establish a billable amount.

### Codex CLI 0.170.0

The candidate command is `codex --ask-for-approval never exec --ephemeral
--sandbox read-only --skip-git-repo-check --json -`. The final hyphen
selects stdin for the prompt. The pinned source defines response text in
`item.completed` events containing an `agent_message` item, turn usage in
`turn.completed`, and failure in `turn.failed` or a top-level `error`
event. The parser requires a complete successful turn and a successful
process exit, then returns the last completed agent message with turn usage.
A `turn.failed` or top-level `error` event whose message says the account is
out of credits or usage (`out of credits`, `usage limit`, `rate limit`,
`add credits`, or `quota`) maps to `rate_limited`, including when the process
exits nonzero. The provider's message is not kept. Any other nonzero exit
stays `provider_exit`. The smoke checker
only looks for its marker in a completed agent message. Verify inherited
configuration and tool availability before launching unattended work.
[0.170.0 CLI arguments](https://github.com/openai/codex/blob/rust-v0.170.0/codex-rs/exec/src/cli.rs) ·
[0.170.0 event definitions](https://github.com/openai/codex/blob/rust-v0.170.0/codex-rs/exec/src/exec_events.rs)

Example success stream with invented identifiers, reply and counts.

```jsonl
{"type":"thread.started","thread_id":"00000000-0000-4000-8000-000000000001"}
{"type":"turn.started"}
{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"Synthetic reply"}}
{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":0,"cache_write_input_tokens":0,"output_tokens":3,"reasoning_output_tokens":0}}
```

### Claude Code 2.1.328

The host smoke command uses `claude -p TASK --tools "" --setting-sources ""
--no-session-persistence --output-format json`. JSON mode yields a single
result object. A future adapter should require a successful process exit,
a successful result envelope and the expected payload. If it opts into
`--json-schema`, it must validate `structured_output` from that envelope.
An empty tool list disables built-in tools. Verify remaining configuration
and tool sources independently before enabling unattended runs. [2.1.328
release](https://github.com/anthropics/claude-code/releases/tag/v2.1.328) ·
[Headless output](https://code.claude.com/docs/en/headless#get-structured-output) ·
[CLI flags](https://code.claude.com/docs/en/cli-reference)

The parser requires one UTF-8 result object with an explicit success subtype,
`is_error: false`, and a nonblank `result` string. It reads input and output
token counts from the result's `usage` object. When `is_error` is true, API status
429 maps to `rate_limited`, 401 or 403 maps to `authorization_failed`, and 529
(overloaded) or 503 maps to `provider_unavailable`, so another seat takes the stage,
even on a failed process exit. Other failed exits map to `provider_exit`. An invented
success fixture follows.

```json
{"type":"result","subtype":"success","is_error":false,"result":"Synthetic reply"}
```

For the outcome ledger, the parser also reads the optional `modelUsage`
object, keyed by model name, and records the model with the most
`outputTokens` as the model used, since Claude Code can spend a few tokens on
a small model beside the main one. A missing or malformed `modelUsage` records
no model and never fails the reply. Real worker runs on Claude Code 2.1.333
recorded `claude-opus-5-5` this way on 2026-12-01.

Grok Build 1.0.77's `--output-format json` result carries the same
`modelUsage` map (`"grok-4.7-build": {"outputTokens": N, ...}`). A delegate
or conduct worker reads it with the same rule, only after the result's
`usage` passed the version-gated parser.

Codex `exec --json` 0.172.0 and Antigravity 1.5.21's JSON and stream-json
output name no model, so `model_used` stays empty for them. A completed
run records a best guess in `model_expected` and `model_source` instead:

- `requested`: the run passed `--model`. Both CLIs refuse a model they do
  not know (Codex fails the turn with "not supported"; Antigravity returns
  `status: ERROR` with "invalid model selection"), so a completed run used
  a model by that name.
- `codex_default`: no model was requested. `codex app-server` answers
  `config/read` (with the worker's folder as `cwd`) with the configured
  `model`, or null. When it is null, `model/list` marks one entry
  `isDefault: true`. On 0.172.0 that was `gpt-6.2-sol`, the model the plain
  `codex exec` header named. No prompt is sent. Anything malformed records
  no guess.

Antigravity marks no default in `agy models` or its settings, so a run
without a requested model records no guess.

Grok Build 1.0.77 with no sign-in exits 1 and prints one JSON object,
`{"type":"error","message":"Not signed in. ..."}`, in both JSON and
streaming-json modes. A message starting "Not signed in" is
`authorization_failed`. No Grok out-of-usage output has been seen, so other
failures stay `provider_exit`. Copilot CLI 1.0.117 and Antigravity 1.5.21
still answered with an empty home folder (their sign-in is found outside
it), so their refusal output has not been captured either.

### Grok Build 1.0.77

The host evidence establishes newline-delimited JSON framing for
`grok --no-auto-update -p TASK --output-format streaming-json`.
Each line in a reply stream must be a JSON object with a nonblank string
`type`. The parser ignores unfamiliar event types and joins the string `data`
from each `text` event in order. It requires one final `end` with
`stopReason: "end_turn"` and a nonblank reply. An `error` event or a different
stop reason fails the turn. Usage comes from the final event, falling back to
the last `usage` event when the final event omits the field. The framing-only
validator still reports event counts and types for version 1.0.77.
[Headless output modes](https://docs.x.ai/build/cli/headless-scripting) ·
[Permissions](https://docs.x.ai/build/features/permissions)

Invented success stream.

```jsonl
{"type":"probe","id":"fixture-0001","unused":true}
{"type":"text","data":"Invented "}
{"type":"text","data":"reply"}
{"type":"end","stopReason":"end_turn","usage":{"input_tokens":10,"output_tokens":3}}
```

### GitHub Copilot CLI 1.0.117

`--output-format json` prints one JSON object per line, each with a string
`type`. The reply is the `content` of the last `assistant.message` whose
`toolRequests` is empty, and that event's `model` is the model used. A
single `result` event must come last with `exitCode: 0`. An `error` or
`session.error` event fails the turn. One whose `data.errorType` is
`quota` (an account out of AI credits, `statusCode` 402 on 1.0.117) or
`rate_limit`, or whose `statusCode` is 402 or 429, maps to `rate_limited`,
whether or not the process exited 0. The run and delegated workers then rest
that account, so fallback and rotation can take over and the run can be
resumed. Token counts are not in the stream:
`--usage-output-file` writes `modelMetrics.<model>.usage` with
`inputTokens` (cache reads and writes included), `outputTokens` and
`cacheReadTokens`, summed over every model. A missing or malformed file is
unknown usage, never a failed reply.

Invented success stream.

```jsonl
{"type":"assistant.message","data":{"content":"Looking.","toolRequests":[{"name":"view"}],"model":"fixture-model"}}
{"type":"assistant.message","data":{"content":"Invented reply","toolRequests":[],"model":"fixture-model"}}
{"type":"result","exitCode":0}
```

### Antigravity CLI 1.5.20

With the prompt on stdin, `--output-format json` prints one object.
`status` must be `SUCCESS` and `response` a nonblank string. `usage` holds
`input_tokens` (cache reads included), `output_tokens`,
`cache_read_tokens`, `thinking_tokens` and `total_tokens`. No model is
named, so runs record the model as unknown. Do not pass `-p` or `--print`:
`--print` takes a value and swallows the next flag. `--mode plan` is wrong
for workers (it echoed the prompt and took 81 s).

Invented result.

```json
{"conversation_id":"00000000-0000-4000-8000-000000000000","status":"SUCCESS","response":"Invented reply","usage":{"input_tokens":10,"output_tokens":3,"cache_read_tokens":0}}
```

## Claude Swap bridge

Opt-in with `FIRSTCHAIR_CSWAP=1`. Each claude-swap slot becomes a Claude
profile named `cswap-N`, usable with `--profile`, `--fallback claude:cswap-N`
and `--rotate-accounts`. Implemented in `src/firstchair/cswap.py`. This
replaces the earlier decision to defer the bridge, and follows the
conditions it set: explicit opt-in, a synthetic executable tested for valid,
stale, missing and unsupported answers, and no account identifiers in
Firstchair output or records.

| Step | Command | Contract |
| --- | --- | --- |
| Version gate | `cswap --version` | Exactly `cswap X.Y.Z`. Verified 1.2.0, compatible from 1.2.0 up to (not including) 1.3.0. Anything else, local builds included, is refused with `unsupported_provider_version` before a stage starts |
| Slots and usage | `cswap list --json` | `schemaVersion` 1. From each `accounts[]` row: `number`, `usageStatus`, `usageAgeSeconds`, and `usage.fiveHour` / `usage.sevenDay` with `pct` and `resetsAt`. A row whose `usageStatus` is not `ok` counts as no reading, since cswap itself would not act on it. `email` and the other identity fields are not read |
| Launch | `cswap run N -- CLAUDE_ARGS` | cswap sets `CLAUDE_CONFIG_DIR` to the slot's session profile and runs Claude Code with the arguments unchanged. stdin passes through. Since 1.2.0 its own notices go to stderr, so stdout is Claude's JSON alone |

The usage reading sends no prompt, so a cswap profile is not throttled like
the Claude `rate_limit_event` probe. Firstchair does not open cswap's files
or credentials. Checked on the development host against claude-swap 1.2.0
on 2026-11-24 with three real slots (read and dry-run only). No stage has
been run through `cswap run` against a real account yet. A slot that is
cswap's active default login runs on that login, which `cswap auto` may
switch during a stage.
[Claude Swap JSON output reference](https://github.com/realiti4/claude-swap/blob/main/docs/json-output.md)

## Live smoke attempt

Each CLI ran from an empty temporary directory with the same fixed-text
prompt and requested structured output. No provider returned a result.

| Provider | Result in the restricted execution environment |
| --- | --- |
| Codex | The app server failed to initialize on a read-only filesystem. The error persisted with writable log and SQLite paths. |
| Claude Code | The headless process timed out after 55 seconds without output. |
| Grok Build | The Linux sandbox refused to start because it could not create a required bubblewrap placeholder. |

The local Firstchair CLI suite still passed, including both the in-process demo
and synthetic subprocess workflow. A successful provider response remains
necessary to verify authentication and collect a sanitized event fixture.

Run the same fixed-prompt checks from a normal terminal with the existing
provider logins:

```sh
python3 scripts/live-smoke.py
```

The checks run in temporary working directories and print only their
outcomes. It saves those same outcomes to `.firstchair/live-smoke.json` and
exits with status 1 if any check fails. Use `--report PATH` to save elsewhere.

## Host-terminal results

Codex and Claude Code both returned the expected structured reply using
the existing host logins. Grok Build exited successfully and produced
parseable JSONL, but the smoke test did not find the marker as a single
value. This leaves the Grok model reply unverified. The smoke runner now
uses [Grok's plain output mode](https://docs.x.ai/build/cli/headless-scripting)
to check the final text separately from its streaming contract.

```sh
python3 scripts/live-smoke.py --provider "Grok Build" --report .firstchair/grok-smoke.json
```
