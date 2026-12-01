# Handoff: GitHub Copilot CLI and Antigravity CLI seats

Status 2026-12-01: work in progress on branch `more-seats`, stacked on PR #16
(`measured-orchestration`). Stopped at the owner's request when usage ran out.
Not merge-ready.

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

## Open, in order

1. Copilot `/usage` reader returns None on the real CLI. The probe folder is
   empty and private, so the `ready`/`answered`/trust-prompt detection in
   `read_copilot_tui_quota` is wrong. The trust prompt text
   ("trust the files in this folder") was a guess.
2. Five failing tests that hard-code three seats: `test_doctor_parallel` (set
   `cli.py` doctor `limit` to `len(LIVE_PROVIDERS)` and update the barrier and
   contracts), `test_inventory` and `test_workflow` routing dicts (add
   `copilot` and `agy`).
3. New tests: both parsers with invented fixtures, both usage parsers, worker
   argv for both providers (deny rules present, prompt file, stdin), account
   refusal of Antigravity named profiles.
4. Console: `console/control.py` `LEADS`, `WORKER_PROVIDERS`, the usage refresh
   loop, and `console/modals.py` selects still list three seats.
5. Docs: provider-contracts sections for both CLIs, README, ROADMAP "More
   seats", TODO, CHANGELOG.
6. Leftover sessions: each Copilot `/usage` probe may leave an empty saved
   session; Antigravity saves conversations for headless runs.
