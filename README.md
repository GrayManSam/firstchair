<p align="center">
  <img src="docs/assets/banner.png" alt="Firstchair: pixel-art avatars for Claude Code, Codex, Grok Build, GitHub Copilot and Antigravity line up on a stage, with the Firstchair conductor in a top hat raising a baton on the podium" width="760">
</p>

# Firstchair

**One conductor for Codex, Claude Code, Grok Build, GitHub Copilot and Antigravity.**

Firstchair runs the AI coding assistants you already use as one team. It
can have one model plan, a second review and the first finish. It can split
a job into parts and send each one to a different model in its own Git
worktree. It can spread the work across all your accounts by how much usage
each one has left. And `fchair` gives you a live console to watch and steer
all of it.

Everything runs on your machine through each assistant's own CLI and
sign-in. There's no new service and no API keys.

![The fchair console: providers, a running score with its parts, a worker and account usage](docs/assets/console.svg)

> Alpha software (`0.1.0a11`). Commands and file formats can change before 1.0.
> The [roadmap](ROADMAP.md#where-firstchair-is-now) shows what's done and what's next.

## Contents

- [Install](#install)
- [The console](#the-console)
- [Get a reviewed answer](#get-a-reviewed-answer)
- [Firstchair and Copilot Fusion](#firstchair-and-copilot-fusion)
- [Run a team of workers](#run-a-team-of-workers)
- [What each assistant can do](#what-each-assistant-can-do)
- [Accounts and usage](#accounts-and-usage)
- [Safety and privacy](#safety-and-privacy)
- [Command reference](#command-reference)
- [Where things are kept](#where-things-are-kept)
- [Development](#development)

## Install

You need Python 3.12 or newer and at least one of
[Codex CLI](https://github.com/openai/codex),
[Claude Code](https://docs.claude.com/en/docs/claude-code), Grok Build,
[GitHub Copilot CLI](https://github.com/github/copilot-cli) or Antigravity CLI
(`agy`), installed and signed in.

```sh
# with the console (recommended)
pipx install 'firstchair[tui] @ git+https://github.com/GrayManSam/firstchair'
# or with uv
uv tool install --prerelease allow 'firstchair[tui] @ git+https://github.com/GrayManSam/firstchair'

firstchair doctor
```

`doctor` finds each assistant on your PATH, asks its version, and says
whether Firstchair has verified it, considers it compatible, or refuses it.
An unsupported version is refused, never guessed at.

Leave off `[tui]` if you don't want the console. Every other command works
without it.

## The console

```sh
fchair                 # or just: firstchair
fchair scores          # open straight to scores, workers, accounts, runs or switch
fchair --repo ../api   # also watch another checkout
fchair --no-mouse      # leave clicks to tmux or another multiplexer
```

Run inside a project and the console watches that project. Run it in a
folder of projects and it watches every one that has Firstchair state.

The top of the screen updates every two seconds and shows:

- **Seats.** The conductor and each assistant's avatar on a small stage,
  with its version and whether it passed the check. In a terminal shorter
  than 34 rows this folds into one line.
- **Scores.** Running scores with a progress bar, the conductor's state
  (live, or gone and needing a resume), and the parts working now.
- **Workers.** Delegate jobs that are running, with their time so far.
- **Accounts.** Every sign-in's 5-hour and 7-day usage and whether it is
  ready, over its switch point, used up or resting.

The menu below opens full views and the things the console can do:

| Action | What happens |
| --- | --- |
| Set up providers (`p`) | One row per assistant: installed, a supported version, signed in, tested. Enter does the next step: it points you to the install page, hands the terminal to the assistant's own sign-in, or sends one tiny test prompt after you confirm. Checking sends no prompt. Space picks your default team for new scores |
| Start a score | Pick a score file, name, lead and team. The console checks it the way `conduct run` would, shows every part, and starts it only after you confirm |
| Dispatch a worker | Type a task, choose Codex, Claude Code, Grok, Copilot or Antigravity, read or write. Open the job later to read its reply |
| Cancel a score | Stops the running parts after you confirm. Finished parts keep their results |
| Resume a score | Continues a score whose conductor died, without re-running completed parts |
| Clear a cooldown | Lets a resting account be used again |
| Refresh usage | Reads every account's real usage again. No prompt is sent |
| Auto-switch (`u`) | The switch engine live, laid out like cswap's dashboard: each provider's active account with its usage bars, LIVE or DRY-RUN, every account's score and why it can't take over, tokens and prompts this computer sent per account, and the engine's decision log scrolling below. `l` goes live (asks first), `t` sets the threshold, `b` the strategy, `g` starts or stops the engine, `f` polls now |
| Check providers | Runs `doctor` again |

Work the console starts runs as a normal `firstchair` process in the
background, so it keeps going after you close the console. You get an alert
when a part, score or worker finishes or fails.

**Keys:** arrows or `j`/`k` move, Enter chooses, Esc goes back. `s`, `w`
and `a` jump to scores, workers and accounts. `n` starts a score, `d`
dispatches a worker, `f` refreshes, Ctrl-T switches between dark and light
(remembered), `?` lists every key, and `q` or Ctrl-C quits. Every state is
spelled out in words, not only shown as a color.

![The scores view: each part's status, seat, time and tokens](docs/assets/console-scores.svg)

## Get a reviewed answer

`firstchair run` gives one task to a lead model and a reviewer:

1. **Plan.** The lead plans the task.
2. **Review.** The reviewer critiques the plan.
3. **Answer.** The lead writes the final answer with the review in hand.

That's the default `review` pattern. `single`, `cascade` and `critique`
shape the run differently, and `--effort-preset` picks one for you (see
[Patterns and presets](#patterns-and-presets)).

```sh
firstchair run --provider codex --reviewer claude --workspace . --format text \
  "Find the riskiest error handling in src/ and propose fixes"
```

These runs are read-only. The assistants can read the folder you pass with
`--workspace` but can't change it. Without `--workspace` they work in an
empty temporary folder.

| Option | Effect |
| --- | --- |
| `--reviewer codex\|claude\|grok\|copilot\|agy` | Who reviews. Defaults to the lead |
| `--fallback PROVIDER[:PROFILE]` | Who takes over when an earlier seat runs out of usage. Repeatable |
| `--rotate-accounts` | Use every named sign-in and pick the one with the most room for each stage |
| `--profile NAME`, `--reviewer-profile NAME` | Use a named sign-in |
| `--timeout SECONDS`, `--total-timeout SECONDS` | Per-stage limit (default 600) and a budget for the whole run |
| `--pattern review\|single\|cascade\|critique` | How the run is shaped (see below). Defaults to `review` |
| `--effort-preset standard\|high\|max` | Pick a pattern and fill the seats you didn't name from the assistants `doctor` verifies |
| `--judge PROVIDER[:PROFILE]` | Cascade: who scores the draft. Defaults to the reviewer |
| `--accept-score N` | Cascade: the lowest score, 1 to 5, that accepts the draft (default 3) |
| `--escalate PROVIDER[:PROFILE]` | Cascade: who repairs a draft scored below the threshold. Defaults to the judge |
| `--critic PROVIDER[:PROFILE]` | Critique: a critic. Repeatable, up to 3. Defaults to the reviewer |
| `--format text` | Print the stages and the answer instead of the JSON record |
| `--dry-run` | Show the pattern, each seat and why it was chosen, versions and limits, without starting a model |

### Patterns and presets

`--pattern` picks how the run is shaped:

| Pattern | Stages | Use it for |
| --- | --- | --- |
| `review` (default) | plan → review → answer | Today's flow: the lead plans, a reviewer critiques, the lead answers |
| `single` | answer | A quick question one model can answer |
| `cascade` | draft → judge → escalate | Let an efficient model try first. A read-only judge scores the draft from 1 to 5. At `--accept-score` or more the draft is the answer. Below it, the escalation seat repairs the draft using the judge's reason |
| `critique` | draft → critique → revise | The lead drafts, up to three critics review the draft at the same time, and the lead revises with every critique |

```sh
# An efficient drafter, a judge from another vendor, and a stronger model when the score is low
firstchair run --pattern cascade --provider grok --judge claude --escalate codex \
  --workspace . "Explain how the retry logic in src/client.py handles timeouts"

# Three critics from other vendors review Claude's draft in parallel
firstchair run --pattern critique --provider claude \
  --critic codex --critic grok --critic copilot --workspace . "Propose a schema migration plan"

# Let Firstchair pick: high = cascade, from whatever is installed and verified
firstchair run --effort-preset high --dry-run "Find the riskiest error handling in src/"
```

The judge must reply with exactly `{"score": 1-5, "reason": "..."}`. A reply
that isn't valid JSON gets one retry with a stricter reminder. A second bad
reply fails the run with `invalid_judge_verdict`, and the draft is never
accepted by default. The score, the reason and the decision (`accept` or
`escalate`) are saved under `cascade` in the run record.

Critics see only the task and the draft. Critique works best when the
critics come from vendors other than the drafter's. A critic, or a cascade
judge, from the drafter's own provider is allowed, but Firstchair prints a
warning and saves it with the run.

`--effort-preset` maps effort to a pattern and a team:

| Preset | Pattern | Seats it fills |
| --- | --- | --- |
| `standard` | `single` | The first verified assistant in the default order (Claude Code, Codex, Grok Build, Copilot, Antigravity) |
| `high` | `cascade` | The drafter is the first verified assistant in the efficient-draft order (Grok Build, Antigravity, Copilot, Codex, Claude Code). The judge and the escalation seat are the first verified assistant from another vendor |
| `max` | `critique` | The lead from the default order, and up to three critics, one from each other verified vendor |

These orders are fixed defaults, not measurements. Anything you pass
yourself, such as `--provider`, `--judge`, `--critic` or `--pattern`,
overrides the preset. `--dry-run` shows the resolved pattern, every seat
and why it was chosen.

Every pattern runs read-only, and fallback, `--rotate-accounts` and the
consent rules apply to every stage. When a seat runs out of usage, another
seat in the run takes the stage. A judge, critic or escalation seat prefers
one from another vendor than the drafter, and each handover is saved in the
record's `exhausted` list.

### Records and resume

Every run is saved with each stage's text, the provider and its version,
the model when the CLI reports it, the token counts and the stage's time.
`firstchair runs` lists them with their pattern and current stage, and
`firstchair status RUN_ID` shows one. If a run stops partway,
`firstchair resume RUN_ID` continues from the last finished stage, for every
pattern. A critic that finished is not asked again. Add `--provider` to hand
the rest to someone with usage left, or `--retry-exhausted` after a limit
resets.

No assistant installed yet? `firstchair run --demo "Review the build"` runs
the whole flow offline.

## Firstchair and Copilot Fusion

GitHub Copilot's Fusion plans each turn on GitHub's servers. It picks among
Copilot's models: one model answers, or an efficient model drafts and a
judge decides whether a stronger model should repair the draft, or critics
from another model family review a draft. Effort levels choose which plans
are allowed. It is built into Copilot, needs nothing to set up, and is billed
per model through your Copilot plan. GitHub chooses the models for each turn,
so you don't pick them yourself, and you see less of which models ran.

Firstchair's `cascade` and `critique` patterns borrow those ideas and run
them somewhere else:

| | Copilot Fusion | Firstchair |
| --- | --- | --- |
| Where it runs | GitHub's servers, inside Copilot | Your machine, through each vendor's own CLI |
| Models | Copilot's models, routed per turn | Codex, Claude Code, Grok Build, Copilot and Antigravity, on your own subscriptions |
| Who picks | GitHub's router | You, or a preset you can read and override in `--dry-run` |
| Critics | Another family within Copilot | Another vendor's CLI: a Claude draft reviewed by Codex, Grok and Copilot |
| Records | Copilot's own reporting | Every stage saved with its text, provider, version, model when reported, tokens and time |
| Accounts | Your Copilot plan | Several sign-ins per vendor, switched by real usage |
| Beyond one answer | A conversation turn | Also worktree delegation and scores of parallel workers |

They work well together. Firstchair can use Copilot as one seat among
others, and another branch is adding `--model fusion` so that the Copilot
seat itself can be Fusion.

## Run a team of workers

For bigger jobs, one session leads and the others work. Each worker gets
its own Git worktree outside your checkout. A **read** worker investigates
and its worktree is thrown away. A **write** worker edits on branch
`delegate/NAME`, and you review and merge. Workers never commit.

**One task:**

```sh
firstchair delegate run codex --mode write --name parser-test "Add a regression test for the parser"
firstchair delegate list
firstchair delegate diff parser-test             # look at the edits
firstchair delegate collect parser-test          # commit them on their branch
firstchair delegate finish parser-test --delete-branch
firstchair delegate finish trial-run --discard    # throw a trial away unjudged
```

`finish` judges a write job by what you kept: merged work counts as
accepted, a deleted unmerged branch as rejected. That record steers `auto`
later. Use `--discard` for work that was never meant to be kept, such as a
trial run. It removes the worktree and branch and records no verdict.
`firstchair delegate verdict NAME accepted|revised|rejected` sets the
verdict yourself and outranks the automatic one.

A failed worker names its cause in a `failure` field: `rate_limited`,
`authorization_failed`, `provider_exit` or `malformed_response`. The
provider's own message is never kept.

`auto` picks a worker for you based on who leads, and `self` starts another
copy of the lead's own assistant.

**Your choice of lead and team.** Any of the five assistants can lead
(`--lead claude|codex|grok|copilot|agy`), and `--providers` picks which of
them it may use: one, some or all five. The lead is always on the team. A
lead on its own still gets workers: they're more copies of itself, and it
reviews its own work. Those self-reviews don't count toward a provider's
measured quality, since a model tends to miss its own mistakes. Use two or
more providers when the review matters. Set `FIRSTCHAIR_PROVIDERS=claude,agy` to make a team
your default.

```sh
firstchair conduct run --lead agy --providers agy --name solo --score score.json
firstchair conduct run --lead grok --providers claude,copilot --name trio --score score.json
```

**A score** is a JSON file of up to eight parts. The conductor runs them
one at a time, or up to four at once with `--limit`. It stops starting new
parts after a failure. A part can read an earlier part's reply with
`"after"`.

```json
{
  "parts": [
    {"name": "map-errors", "seat": "codex", "mode": "read", "task": "List every error path in src/parser"},
    {"name": "second-look", "seat": "grok", "mode": "read", "after": "map-errors",
     "task": "Check the earlier list against the source and add what it missed"},
    {"name": "fix-parser", "seat": "codex", "mode": "write", "after": "second-look",
     "task": "Fix the three most serious problems and add tests"}
  ]
}
```

```sh
firstchair conduct plan   --lead claude --score score.json         # check it, start nothing
firstchair conduct run    --lead claude --name hardening --score score.json
firstchair conduct status hardening
firstchair conduct cancel hardening
firstchair conduct resume --name hardening --score score.json      # after a crash
```

Or press `n` in the console. Parts can also set a base branch, a model,
reasoning effort, a setup command such as installing test dependencies,
and confinement that hides your other files from the worker. The
[orchestration guide](docs/orchestration.md) covers all of it.

Grok write workers need `--allow-grok-write`
([why](#what-each-assistant-can-do)). Delegation uses your real logins and
quota.

## What each assistant can do

All five can lead, review, run read and write workers, report measured
token usage, read their real account usage without a prompt, and rotate
across named sign-ins. Each worker command passes a requested model and
reasoning effort through to the assistant's own flags. These were checked
with real runs on Codex 0.172.0, Claude Code 2.1.333, Grok Build 1.0.77,
Copilot CLI 1.0.117 and Antigravity 1.5.21. Where they differ:

| | Codex | Claude Code | Grok Build | Copilot CLI | Antigravity |
| --- | --- | --- | --- | --- | --- |
| Write workers | yes | yes | with `--allow-grok-write` | yes | yes |
| Model it ran, from its own output | no | yes | yes | yes | no |
| Model it should have run (best guess) | requested, else its default | | | | requested |
| Multi-model router | | | | Copilot Fusion: `--model fusion[:TIER]`, `--fusion-tier` | |
| Out-of-usage failure recognized | yes | yes | not yet | its "Switch to Copilot Fusion mode?" question | not yet |
| Refused sign-in recognized | yes | yes | yes | not yet | not yet |

- **Grok writes are opt-in.** A Grok write worker can run terminal
  commands with network access, so it's refused unless you pass
  `--allow-grok-write`. Read workers are confined to read-only tools.
- **Model names.** The outcome ledger's `model_used` holds only a model the
  assistant named in its own output. Codex and Antigravity name none, so
  Firstchair records a best guess apart from it, in `model_expected` with
  `model_source`: `requested` when you asked for a model (both refuse a
  model they don't know), or `codex_default`, the default Codex reports
  through `codex app-server`. Stats and `auto` routing never count a guess
  as the model used.
- **"Not yet"** means nobody has seen that assistant's error for the case,
  so Firstchair reports `provider_exit` instead of guessing. Copilot and
  Antigravity also find a sign-in outside their home folder, so an empty
  named sign-in doesn't reproduce the error.

### Copilot Fusion

[Copilot Fusion](https://github.com/github/copilot-cli/blob/main/changelog.md)
is GitHub's server-side router: Copilot picks the model for each turn. Pick
it for a Copilot worker or a Copilot part of a score:

```sh
firstchair delegate run copilot --model fusion "Review the parser"
firstchair delegate run copilot --model fusion:high "Review the parser"   # same as --fusion-tier high
```

In a score, set `"model": "fusion"` or `"model": "fusion:max"` on a
`copilot` part.

| Option | Effect |
| --- | --- |
| `--model fusion` | Run on Copilot Fusion, at the tier your Copilot settings name |
| `--model fusion:TIER`, `--fusion-tier TIER` | Also require that tier: `standard`, `high` or `max` |

- **The tier comes from your Copilot settings.** Outside its ACP mode,
  Copilot CLI takes the Fusion tier only from its `fusionTier` setting
  (`COPILOT_AUTO_TIER` is a different setting, the Auto routing profile).
  Firstchair never changes your Copilot settings, so a tier you ask for is
  checked against that setting before the worker starts, and a mismatch is
  refused with the command to run, such as `copilot config fusionTier high`.
  A named sign-in has its own settings. An organization can pin a tier that
  overrides yours; Copilot then says so in its own output.
- **Fusion needs Copilot CLI 1.0.106 or later.** An older one, or one whose
  version can't be read, is refused before anything starts.
- **Fusion is Copilot only.** A Fusion model or tier for any other assistant
  is refused, and so is an unknown tier.
- **Which models ran.** The outcome ledger records the models Copilot named
  in its usage report, most output first, in `models_used`, the first of
  them as `model_used`, and the tier in `fusion_tier`. When Copilot names no
  routed model, `model_used` is `fusion:TIER` (or `fusion`). Firstchair
  never guesses a model name.
- **Billing.** Fusion is billed per model on your own Copilot plan: each
  turn counts against your plan at the rate of the model Copilot routed it
  to. Firstchair adds no charge of its own.
- **Copilot's rate-limit question.** When an account hits a rate limit,
  Copilot may ask "Switch to Copilot Fusion mode?". Firstchair never answers
  it, so nothing switches to Fusion behind your back. The worker or stage
  fails with `rate_limited`, the account rests, and rotation or a fallback
  takes the work.

## Accounts and usage

A **seat** is one assistant under one sign-in. Sign in more than once to
give Firstchair more seats:

```sh
firstchair auth login claude work
firstchair auth login claude personal
firstchair auth list
```

**Add the account you just signed in with**, the way `cswap add` works for
Claude. Sign in with the assistant's own CLI, quit it, then add:

```sh
codex login          # or: grok login · copilot, then /login · agy (first run signs in)
firstchair auth add  # saves every assistant's current sign-in as a named account
```

The account is named after its email (`hello.county@…` becomes
`hello-county`) unless you give a name (`firstchair auth add codex work`).
An account already saved isn't added twice; its fresh tokens are saved into
it instead. Added accounts join `auth use`, the switch engine and worker
rotation straight away. Sign in with the next account and run
`firstchair auth add` again to add it.

When a seat runs out of usage, Firstchair keeps the work already done and
moves on to the next seat you named. With `--rotate-accounts`, every
named sign-in joins a pool of up to 100. Before each stage or worker,
Firstchair reads each account's real usage and picks the one with the most
room. It moves off an account when any usage window reaches the switch
point (`--account-switch-percent`, default 90), before the provider refuses.

| Assistant | Real usage | How Firstchair reads it |
| --- | --- | --- |
| Codex CLI | 5-hour and weekly windows | `codex app-server`. No prompt is sent |
| Claude Code | Session (5-hour) and all-models weekly windows | Claude Code's own `/usage`, read from a private terminal session with your hooks, plugins and MCP servers switched off. No prompt is sent |
| Claude Code via claude-swap | 5-hour and 7-day windows | `cswap list --json`. No prompt is sent |
| Grok Build | Weekly (and any other) limit with its reset time | Grok's own `/usage`, read from a private terminal session. No prompt is sent. A reading is kept 15 minutes, since each takes a few seconds |
| GitHub Copilot CLI | Monthly plan, plus session and weekly rows when shown | Copilot's own `/usage`, read the same way. No prompt is sent |
| Antigravity CLI | Weekly limit of the model group in use | Antigravity's own `/usage`, read the same way. No prompt is sent. A named sign-in gets a private home folder, because `agy` keeps its sign-in under the home directory |

`firstchair auth usage` shows where every account stands, and
`firstchair auth clear-cooldown` ends a rest early. An account rests after
it runs out of usage or its sign-in is refused. Signing it in again with
`firstchair auth login` ends that rest. The console shows the
same thing as bars, with the switch point marked.

**Default sign-in.** Plain `codex`, `grok` and `copilot` use their default
home (`$CODEX_HOME` or `~/.codex`, `$GROK_HOME` or `~/.grok`,
`$COPILOT_HOME` or `~/.copilot`). Antigravity keeps its one sign-in in the
system keyring (Linux, through `secret-tool`), so its named accounts are
copies of that keyring item and `auth use agy NAME` writes one back. To make a named sign-in the default one,
as `cswap switch` does for Claude:

```sh
firstchair auth current codex
firstchair auth use codex personal
```

`auth use` first saves the sign-in it replaces back into its own profile,
since the provider may have refreshed its token. A default sign-in that no
profile holds is refused; pass `--save-current NAME` to keep it as a new
profile. The replaced file is also kept once, as `.last-default.json` in
the provider's profile folder.

Copilot keeps its GitHub logins in `config.json` and their tokens in the
system keyring, so for Copilot `auth use` only points `lastLoggedInUser` at
the profile's login and keeps everything else in the file.

A switch never interrupts a session that is already working:

- **Grok** re-reads `~/.grok/auth.json` before its next request, so an open
  Grok session moves to the new account mid-conversation, as Claude Code
  does under cswap.
- **Codex** keeps its sign-in in memory and re-reads the file only to
  refresh a token (they last 10 days), adopting it only within the same
  ChatGPT workspace. An open Codex session finishes on the old account; a
  new one, or `codex resume --last`, uses the new account.
- **Copilot** is treated like Codex.

`auth use` holds the provider's own refresh lock (`auth.json.lock`) while it
switches, so a refresh running at that moment can't write the old account
back over the new one. It lists the sessions on the old sign-in and records
them; `--strict` refuses instead. `auth current`
shows the last switch and reports `"reverted": true` when the default has
gone back to the previous account while one of those sessions still runs.
Signing back in yourself after they exit is not a revert. (With no session
list on this platform, the account alone decides.) Running `auth use` again
repairs a revert: the written-back account is saved into its own profile
and the chosen one is put back. `auth sync codex|grok|copilot` saves the default
sign-in's current tokens into its profile; run often (Lockstep runs it
whenever the file changes), it keeps the window in which a write-back can
lose a newer token small.

Codex logs in to one ChatGPT workspace, so one email in two workspaces is
two profiles (say `hello-county` and `hello-personal`); profiles match by
user and workspace, never by a shared workspace alone. Whichever copy of a
login has the newer tokens (Codex's own `last_refresh`, then file dates) is
kept, and a copy that is not kept is saved beside it as `.replaced-*.json`
(the five newest), so no refresh token is dropped. A default `auth.json`
that is a symbolic link is refused, since a switch would replace it.

**Auto-switch.** `firstchair auth watch` does for Codex, Grok and Copilot
what `cswap auto` does for Claude. Every minute it reads the default
sign-in and the real usage of every named sign-in, gives each a score (the
quota it has left per hour until that quota resets, on its tightest window,
times its weight, times 1000) and decides:

- The active account reached the threshold (default 70%) on any window, or
  was refused: move to the best ready account.
- Strategy `balance` (the default): also move when another account scores
  at least the margin (25%) higher, at most once per dwell time (5
  minutes). For Grok, whose open sessions would move along, this waits
  until no Grok session is running.

```sh
firstchair auth watch                 # dry-run: log what it would do, change nothing
firstchair auth watch --live          # switch (saved; the console's l does the same)
firstchair auth watch --start         # run it in the background; --stop ends it
firstchair auth watch --status        # the latest reading of every provider, as JSON
firstchair auth watch --threshold 80 --strategy threshold --weight codex:personal=2
firstchair auth watch --service       # a systemd user unit that keeps it running
```

It starts in dry-run. Every switch goes through `auth use`, so the replaced
sign-in's tokens are saved first and `.last-use.json` records it with
`"source": "auto"` and the reason (Lockstep reads this, so it never mistakes
an automatic switch for a stale terminal). An account it switched to is
held for the dwell time unless the active one is used up, so a browser that
follows the CLI isn't reloaded over and over. Its log, state and settings
live in `~/.local/state/firstchair/switch/`. The console's Switch screen
(`u`) shows them live. More in [docs/auto-switch.md](docs/auto-switch.md).

**claude-swap.** If you keep several Claude logins in
[claude-swap](https://github.com/realiti4/claude-swap) 1.2.0 or newer, set
`FIRSTCHAIR_CSWAP=1`. Each slot becomes a Claude profile named `cswap-N`,
with no extra sign-in. Reading its usage costs nothing.

```sh
export FIRSTCHAIR_CSWAP=1
firstchair delegate run claude --rotate-accounts "Review the parser tests"
```

Use only accounts you own, and check that your provider's terms allow the
way you use more than one.

## Safety and privacy

- **Review runs are read-only.** Codex runs in its read-only sandbox,
  Claude Code gets only Read, Grep and Glob, and Grok gets only its
  read-only tools. Copilot is denied shell, writes, URLs and memory, and
  Antigravity gets explicit deny rules for commands, writes, URLs and MCP.
  MCP servers are switched off for all of them.
- **Antigravity needs deny rules.** In a headless run `agy` acts without
  asking, even with an empty allow list, and inherits the commands your own
  Antigravity settings pre-approve. Firstchair always passes deny rules. If
  you script `agy` yourself, add your own.
- **No keys are passed along.** Assistants get a minimal environment and
  use their own sign-in. Firstchair never opens a credential file.
- **Clean stops.** On a timeout, a cancel or Ctrl-C, the whole process
  group is stopped and the record says so.
- **Earlier replies stay data.** A follow-up part sees an earlier reply
  inside a quote that the reply can't close, so text in it can't pose as
  the conductor's instructions.
- **Records stay local.** Secret-looking environment values are replaced
  with `[redacted]` before anything is saved. Score boards and job records
  keep status only, never the task or the reply.
- **Sessions keep work apart.** Each run, score and job records the lead
  session that started it, and other sessions can't resume, cancel or
  finish it by mistake. Pass `--session ID` or set `FIRSTCHAIR_SESSION`.
  The ID prevents mix-ups. It doesn't control access.

Report security problems through the [security policy](SECURITY.md).

## Command reference

| Command | What it does |
| --- | --- |
| `fchair`, `firstchair`, `firstchair console` | Open the live console |
| `firstchair doctor` | Find and version-check the assistants |
| `firstchair run` | Answer one task: review (plan, review, answer), single, cascade or critique |
| `firstchair runs`, `status`, `resume`, `recover` | List, show, continue or close out saved runs |
| `firstchair delegate run\|list\|diff\|apply\|collect\|finish\|verdict` | One worker in its own worktree |
| `firstchair conduct plan\|run\|status\|cancel\|resume` | A score of several workers, or a preset such as `build-review-fix` |
| `firstchair stats` | How each provider, model and effort did, by kind of work |
| `firstchair bench plan\|run` | Measure seats on fixed tasks with hidden tests (uses real quota) |
| `firstchair auth add\|login\|check\|list\|use\|current\|sync\|usage\|clear-cooldown` | Named sign-ins, the default sign-in, and their usage |
| `firstchair auth watch` | Auto-switch the default Codex, Grok and Copilot sign-in on real usage |

Every command takes `--help`. Commands print JSON, so scripts and agent
sessions can read them.

## Where things are kept

| What | Where |
| --- | --- |
| Runs, score boards, job records | `.firstchair/` in the project (Git-ignored) |
| Worker outcomes and verdicts | `.firstchair/ledger/outcomes.jsonl` in the project: counts, names, versions and models, never task or reply text |
| Worker worktrees | `~/.cache/firstchair/worktrees/PROJECT/` |
| Named sign-ins and the usage ledger | `~/.local/state/firstchair/` |
| Console settings, logs and replies of work it started | `~/.local/state/firstchair/console/`, readable only by you |
| The auto-switch engine's settings, state and decision log | `~/.local/state/firstchair/switch/`, readable only by you |

## Development

```sh
git clone https://github.com/GrayManSam/firstchair && cd firstchair
python -m venv .venv && .venv/bin/pip install -e '.[tui]'
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
```

Tests use synthetic providers and temporary folders, so they need no
sign-in. CI runs Python 3.12–3.14 on Ubuntu and 3.12 on macOS. Read
[CONTRIBUTING.md](CONTRIBUTING.md) first. The [roadmap](ROADMAP.md) and
[to-do list](TODO.md) show what's next, and the [changelog](CHANGELOG.md)
shows what changed. [Provider contracts](docs/provider-contracts.md) list
the exact commands each adapter runs.

Firstchair was called TriadMux. The `triadmux` command still works for one
more release.

MIT licensed. Firstchair is independent and not affiliated with OpenAI,
Anthropic, xAI, GitHub or Google.
