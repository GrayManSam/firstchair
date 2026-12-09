# Auto-switch: how it works, and what open sessions do

`firstchair auth watch` switches the default Codex, Grok and Copilot sign-in
the way `cswap auto` switches Claude's. This page records how it decides,
and what each CLI does with a session that is already open when the default
changes. Those are measured, not assumed; the versions are listed.

## The poll

Every `poll_seconds` (60) the engine, for each provider:

1. Lists the named sign-ins (`auth list`) and saves the default sign-in's
   current tokens into its profile (`auth sync`), so a refreshed token is
   never only in the default home.
2. Reads which profile the default sign-in is (`auth current`) and how many
   sessions of the provider run on it.
3. Reads real usage: the active account through the default home every
   poll, the others through their own profiles. Grok and Copilot readers
   open a whole interactive session, so their other accounts are read at
   most every 5 minutes. A reader that fails waits the same interval.
4. Scores each account and decides (below), then logs one `tick` line and
   one decision line to `events.jsonl` and writes `state.json`.

A score is the quota an account has left per hour until it resets, on its
tightest window, times its weight, times 1000. A window about to reset
counts at least a quarter hour. High means quota that would go unused.

An account can't take over while it is `resting` (after a refusal),
`refused` by the provider, has `no reading`, weight 0, or is `over` the
threshold on any window.

## The decision

- **Threshold.** The active account can't take over (over the line,
  refused, resting): switch to the best ready account. If the last switch
  was less than `dwell_seconds` ago, hold, unless the active account is
  used up (a window at 100%, refused or resting). If the default went back
  to the account the engine just left, hold for the dwell time instead of
  switching again at once.
- **Balance** (strategy `balance`): another ready account scores at least
  `margin` percent higher than the active one, and the last switch was at
  least `dwell_seconds` ago. For Grok it also waits while a Grok session
  runs, because that session would move along and lose its prompt cache.
- Otherwise no switch, with the reason in the log.

Live, the switch is `auth use PROVIDER PROFILE`, always: the replaced
sign-in is saved into its profile first, the provider's refresh lock is
held, and `.last-use.json` is rewritten with `"source": "auto"` and the
reason. Lockstep reads that file to tell a switch from a stale terminal
writing its login back, so the engine must never write `auth.json` itself.

## What an open session does after a switch

cswap can switch Claude under a running session because Claude Code
re-reads its credential before each refresh, under its own lock, and cswap
swaps the credential while holding that lock. The same was checked here for
each CLI.

| CLI (version checked) | Open session after a switch | Measured how |
| --- | --- | --- |
| Grok Build 1.0.77 | Moves to the new account on its next request. Its docs: "Grok picks up changes to `~/.grok/auth.json` automatically … uses the new credentials on the next API call without a restart." Its refresh takes a blocking `flock` on `auth.json.lock` | Grok's bundled docs and log strings |
| Codex CLI 0.172.0 | Keeps the old account in memory and finishes its work there. It re-reads `auth.json` only before a token refresh (access tokens last 10 days) or after a 401, and adopts it only if the ChatGPT workspace (`tokens.account_id`) matches ("Skipping auth reload due to account id mismatch"). It does not write the old account back ("Skipping token refresh because auth changed after guarded reload") | A long-running `codex app-server` whose `auth.json` was swapped: its rate-limit reads kept the old account's limits in both a same-workspace and a cross-workspace swap |
| Copilot CLI 1.0.117 | Treated like Codex: not verified to reload, so assumed to keep the old login until restarted | Only one Copilot login was available to test |

So no switch interrupts work in progress. A new Codex or Copilot session,
or `codex resume --last` / `copilot --continue`, uses the new account.

`auth use` holds the CLI's refresh lock (`auth.json.lock` in the default
home, opened and never replaced, since the CLI keeps its holder PID in it)
for the length of the switch, waiting up to 10 seconds for a refresh in
progress. That closes the one real race: a refresh that read the old
account, refreshed it over the network and saved it after the switch.

## Consent questions

Claude Code 2.1.340 asks before it continues a session under a different
account than the one that started it ("Continue this session as …"). Other
CLIs may add an account or terms question like it. Firstchair never answers
one: `consent.py` recognizes the dialog's wording on a CLI's own screen or
error output (never a model's reply), the run fails with
`consent_required`, and the account is flagged **needs consent**. The engine
never switches onto it; when the active account needs consent it leaves it
alone, because the person's own terminal can answer. Open the CLI on that
sign-in once and answer it.

## Files

All in `~/.local/state/firstchair/switch/`, private to you:

| File | What |
| --- | --- |
| `settings.json` | `live`, `threshold`, `poll_seconds`, `strategy`, `margin`, `dwell_seconds`, `providers`, `weights` (`"codex:personal": 2`) |
| `state.json` | The latest poll: each provider's accounts, scores, flags and decision; the last switch; a timeline of which profile was the default when; activity per account |
| `events.jsonl` | The decision log (about the last 2000 lines) |
| `engine.lock` | Held by the running engine; holds its PID |
| `engine.out` | Output of an engine started with `--start` or from the console |

The activity numbers come from each CLI's own session logs (Codex
`sessions/…/rollout-*.jsonl`, Copilot `session-state/*/events.jsonl`, Grok
`sessions/*/prompt_history.jsonl`): counts and model names only, no prompt
or reply text. A session in a profile's own home belongs to that profile;
one in the default home belongs to whichever profile was the default then.
Grok's logs carry prompts but no token counts.
