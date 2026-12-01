# Handoff: GitHub Copilot CLI and Antigravity CLI seats

Status 2026-12-01: complete on branch `more-seats`, stacked on PR #16
(`measured-orchestration`). The full suite passes. The open items from the
first checkpoint are done; what remains is listed under "Still open".

## Safety note: Antigravity acts without asking in headless runs

In testing, `agy` with an empty `permissions.allow` list still ran `ls` and
created a file without asking. The owner's own Antigravity `settings.json`
already pre-approves several commands, including `gh`, and any headless run
inherits those. Firstchair's Antigravity workers block this with explicit deny
rules passed through `--settings` (`AGY_DENY` in `delegation.py`): no commands,
no URLs, no MCP, and for read work no file writes. With those rules both
actions were refused. Anyone scripting `agy` elsewhere must add deny rules; an
empty allow list is not safe.

## Verified on this host (one tiny real call each)

- Copilot CLI 1.0.117: `-p` ignores stdin, so the worker's `-p` points at a
  private prompt file (`--add-dir` its folder, `--disallow-temp-dir`).
  `--output-format json` is JSONL; the reply is the last `assistant.message`
  with no `toolRequests`, which also names the model; a final `result` event
  carries `exitCode`. `--usage-output-file` gives tokens per model
  (`inputTokens` includes cache). `--deny-tool shell/write/url/memory` was
  confirmed to block `bash` and `create`.
- Antigravity CLI 1.5.20: the prompt goes on stdin (no `-p`; `--print` takes
  a value and swallows the next flag). `--output-format json` prints one object
  (`status`, `response`, `usage`; no model). `--mode plan` is wrong for workers
  (echoed the prompt, 81 s). `--disable-slash-commands` is passed.
- Antigravity `/usage` reader works (Models & Quota, "Weekly Limit
  Remaining"). The screen shows the account email; the parser never reads it.

## Done (uncommitted before this checkpoint, now committed)

- `versions.py` gates; `copilot_jsonl.py`, `agy_json.py` parsers (checked
  against real output, which was not committed).
- `delegation.py`: providers, lead names, worker order (new seats after the
  existing ones), worker commands, `read_structured_reply`, version commands.
- `accounts.py`: Copilot named sign-ins via `COPILOT_HOME`, `--device-code`;
  Antigravity default sign-in only (no config-home variable known); `auth
  check` for both uses the no-prompt `/usage` probe.
- `live.py`: read-only adapters for `firstchair run --provider copilot|agy`.
- `quota.py`: `parse_copilot_usage`, `parse_agy_usage`, TUI readers.
- `conductor.py` seats, `inventory.py`, `bench.py` seat regex.

## Finished after the checkpoint

1. Copilot `/usage` reader: Copilot 1.0.117 draws `? help` in its status bar,
   not `/help`, so the reader never saw the session as ready. It now accepts
   either (`_copilot_ready`). Checked against the real CLI.
2. The five three-seat tests. `doctor` probes every seat at once, so
   `run_bounded` allows up to 8 calls (was 4).
3. `tests/test_copilot_agy.py`: both reply parsers, the usage file, both
   usage screens, the ready check, worker and live argv (deny rules, prompt
   file, stdin), the Antigravity profile refusal, Copilot token stripping,
   and both cleanups.
4. Console: `LEADS`, `WORKER_PROVIDERS`, the usage refresh loop and the
   dialogs list all five seats.
5. Docs: provider-contracts tables and parser sections, README, ROADMAP,
   TODO, CHANGELOG.
6. Leftovers. Copilot saves an empty session for every `/usage` probe; the
   reader now removes sessions whose `workspace.yaml` names exactly the probe
   folder and whose events are all `session.*`. Antigravity saves every
   headless run as a conversation and reports its `conversation_id`; workers
   and live runs now delete exactly that one with
   `agy conversations clean --yes ID` (never without a valid UUID, since
   `clean` with no ID matches everything). `--keep-logs` keeps it. Checked
   with one tiny real `agy` call: the conversation count did not change.

## Finished in the third pass

- Named Antigravity sign-ins. `agy` keeps its sign-in and state under
  `$HOME` (checked: an empty HOME starts fresh onboarding), so a profile gets
  a private HOME with the XDG folders inside it. `auth login agy NAME` opens
  Antigravity for its first-run terms and sign-in.
- Copilot worker and live-run sessions are removed when their folder is the
  job's own worktree or a temporary folder. A live run inside your own
  project keeps its session, since that folder may hold your own sessions.
- Pick-your-team (`--providers`, `FIRSTCHAIR_PROVIDERS`). Reviews on the same
  provider as the work they check are filed as `self-review`, never as
  verdicts.
- Console setup view (`p`) and team checkboxes in the score dialog.
- Codex 0.172.0 started plugin MCP servers despite `mcp_servers={}`; Codex
  runs now also pass `features.plugins=false` and `features.apps=false`.
- A Codex `turn.failed` or `error` event that says the account is out of
  credits or usage is `rate_limited`, including on a nonzero exit. The
  provider's message is not kept. The setup test says "out of usage or
  credits". Other Codex failures stay `provider_exit`.

## Still open

- Rotation across several real Copilot or Antigravity accounts has not been
  run. The only named sign-in on this machine is `codex/work`.
- The Codex test prompt on the development host failed because that
  workspace is out of credits, so the Codex end-to-end setup test is
  unverified there. Copilot passed. The failure now reports `rate_limited`.
