# Lead a Firstchair development session

The active agent session plans the task, dispatches independent pieces when
requested, reviews the results, and integrates verified changes. Use the
`--lead` value matching the session that invoked the dispatcher.

| Lead | Automatic read worker | Automatic write worker |
| --- | --- | --- |
| Claude Code | Grok Build, then Codex | Codex |
| Codex | Grok Build, then Claude Code | Claude Code |
| Grok Build | Codex, then Claude Code, Copilot, Antigravity | Codex, then Claude Code, Copilot, Antigravity |
| GitHub Copilot CLI | Grok Build, then Codex, Claude Code, Antigravity | Codex, then Claude Code, Antigravity |
| Antigravity CLI | Grok Build, then Codex, Claude Code, Copilot | Codex, then Claude Code, Copilot |

Claude Code and Codex fall back to Copilot and then Antigravity after the
providers listed. Once the outcome ledger has enough judged runs, `auto`
ranks these candidates by evidence instead of this order.

`self` is the explicit request for the lead's own provider. `auto` prefers
another provider, but when none is installed or allowed it runs the lead's
own (reported as routing rule `self`), so a lead working alone still gets
workers. A Grok write task is never chosen this way.

### Choose the lead and the team

Any of the five can lead: pass `--lead claude|codex|grok|copilot|agy`.
`--providers` picks which providers that lead may use, from one to all
five. The lead is always included, so `--providers claude` with
`--lead claude` is a solo lead whose workers are more Claude Code
processes. `auto` and named seats stay inside the team, and a named seat
outside it is refused. A team of the lead alone reviews its own work, as
if every review part set `same_family`. A model checking its own provider's
work tends to miss its own mistakes, so such a review (solo, or with
`same_family`) still decides whether a fix part runs, but the ledger files
it as a `self-review`: it is never a verdict, never steers `auto`, and
`firstchair stats` counts it separately as `self_reviewed`. Use at least two
providers when the review matters. Set `FIRSTCHAIR_PROVIDERS` in your
shell to make a team the default; `--providers all` overrides it for one
command. A score's board saves the team, and `conduct resume` keeps it.

```sh
firstchair delegate run auto --lead agy --providers agy "Map the parser"      # solo
firstchair conduct run --lead grok --providers claude --name pair --score score.json  # two of five
export FIRSTCHAIR_PROVIDERS=claude,codex,agy                                   # default team
```

### Grok write workers need an explicit flag

A Codex write worker runs in Codex's `workspace-write` sandbox. A Claude
write worker gets file tools only. A Grok write worker is started with
`--permission-mode bypassPermissions` and `--sandbox workspace`. It can run
terminal commands and reach the network, so the rule that workers do not
push or merge is only an instruction to it. Firstchair therefore refuses a
Grok write worker before a worktree is created. This covers seat `grok`
and seat `self` under a Grok lead, in `delegate run` and in every `conduct`
command. `auto` never selects Grok for a write task. Pass
`--allow-grok-write` to accept the exposure for one invocation.

A Grok read worker uses `--permission-mode dontAsk`, `--disable-web-search`,
the tools `read_file,list_dir,grep`, and the same `--deny` rules as
`firstchair run --provider grok`: `mcp__*`, `Edit`, `Write`, `Bash`,
`run_terminal_command` and `WebFetch`. Its output format stays `json`.
Those flags were checked against `grok --help` on Grok Build 1.0.77. No
prompt was sent. A write worker is unchanged.

Use `firstchair delegate run auto --lead codex --dry-run` to preview worker
selection and timeout without starting a worker or creating a worktree.
`firstchair delegate --repo PATH` selects a checkout from another directory.
The repository's `python3 scripts/delegate.py` entry point remains available.

Automatic selection checks PATH before dispatch. An invocation makes one worker
attempt. The summary records the requested worker, chosen worker, and lead.

```sh
firstchair delegate run auto --lead codex --name parser-review --prompt-file /tmp/review.md
firstchair delegate run auto --lead grok --mode write --name parser-fix --prompt-file /tmp/fix.md
firstchair delegate run codex --lead claude "Review the parser tests"
```

## Session IDs

Several lead sessions can share one checkout. Each score and each delegate
job records the ID of the lead session that started it, so one session does
not cancel, resume, collect, or finish another session's work by mistake.

Pick one ID when a lead session starts and use it for every command in
that session. Pass `--session ID` before the subcommand, or set
`FIRSTCHAIR_SESSION`. The flag wins. An ID is 1 to 63 characters of `a-z`,
`0-9`, `.`, `_`, or `-`. When neither is set, `delegate run` and
`conduct run` make an ID such as `s-3f9a1c0b7d2e` and print it as
`session` in their JSON.

```sh
firstchair conduct --session claude-parser run --lead claude --name slice --score score.json
firstchair conduct --session claude-parser cancel slice
firstchair delegate --session claude-parser finish parser --delete-branch
```

- `conduct cancel`, `conduct resume`, `delegate collect`, and
  `delegate finish` are refused unless the session matches the recorded
  one. A command with no session is refused too. The error names the
  owning session.
- `conduct status` and `delegate list` are read-only. They work from any
  session and show each owner.
- The parts of a score carry the score's session.
- The ID is saved on the board, in `.firstchair/delegations/NAME/session`,
  and in the job summary.
- A job or score recorded before session IDs existed has no owner and can
  be acted on from any session.

The ID prevents mix-ups. It is not a secret and does not control access.
Any session can read another's ID and pass it on purpose. Score names, job
names, worktrees, and branches are still shared across sessions, so a name
already in use is refused.

`firstchair run` records the session too. Pass `--session ID` before the
command. `firstchair resume` and `firstchair recover` are refused from a
different session. `firstchair status` and `firstchair runs` are read-only
and show the owner.

## Conductor score

The primary seat runs the score. Pass `--lead` as that seat. Each part names
a seat: `self` starts the lead's own provider as a separate worker, `auto`
uses the table above, and `codex`, `claude`, or `grok` starts that CLI.
A Grok worker still receives `--no-subagents`. The conductor is what fans
the work out. The worker does not fan out again.

Parts run one at a time by default. The next part does not start after a
failure. Write parts keep branch `delegate/NAME`. Read parts remove their
worktrees. The board at `.firstchair/conduct/SCORE/board.json` stores the
limit and each part's status, seat, provider, and exit code. It does not
store the task or the reply. The reply is in the JSON printed when the
score returns.

`--limit N` runs up to N parts at once, where N is 1 through 4. A score can
set the same value as a top-level `"limit"`. The flag overrides the score.
Any other value is refused before a worker starts or a board is written.
Parts run in waves of N in input order, and a wave ends when all of its
parts end. After a wave with a failed part, no later wave starts. Parts
already running in that wave finish. Parts that never started are
`not_started`. The printed summary and the board keep input order, and the
exit code comes from the earliest failed part in that order. Only give
parts that do not depend on each other a limit above 1.

A part can read the reply of one earlier part. Set `"after"` to that part's
name. The conductor adds the earlier reply to the follow-up prompt, marks it
as untrusted output from another worker, and cuts it at 32,000 characters.
The reply stays in the conductor's memory. The board stores the `after`
name and not the reply. The earlier part must finish before the follow-up
starts, so with a limit above 1 the two must fall in different waves. A
score that breaks this is refused before a worker starts. A follow-up fails
without starting a worker when the earlier part returned an empty reply.

```json
{
  "parts": [
    {"name": "own-notes", "seat": "self", "mode": "read", "task": "Summarize the backlog"},
    {"name": "parser", "seat": "codex", "mode": "write", "task": "Add the regression test"},
    {"name": "contract", "seat": "claude", "mode": "read", "task": "Check the worker flags"},
    {"name": "second-look", "seat": "grok", "mode": "read", "after": "contract",
     "task": "Check the findings in the earlier reply against the source"}
  ]
}
```

A part can also set how its worker runs: `base` (the ref its worktree
starts from), `confine` and `hide` (the bubblewrap sandbox described under
worker isolation), `model` and `effort` (named seats only; a `copilot` seat
takes `fusion` or `fusion:TIER` for Copilot Fusion), `prepare` (one
shell command the conductor runs in the worktree before the worker) and
`keep_logs`. A top-level `"defaults"` object sets the same fields for every
part, and a part's own value wins. `base` does not combine with
`--with-changes`. The board does not store hidden paths.

```json
{
  "defaults": {"base": "origin/main", "confine": true, "hide": ["/home/me/private"],
               "prepare": "cd backend && uv sync --frozen"},
  "parts": [
    {"name": "build", "seat": "codex", "mode": "write", "effort": "high", "task": "Fix the parser"},
    {"name": "review", "seat": "grok", "mode": "read", "after": "build",
     "task": "Check the claims in the earlier reply against the source"}
  ]
}
```

A follow-up reads the earlier part's reply, not its uncommitted edits. To
have a second worker review a write part's diff, collect the part and start
the review from `delegate/NAME` with `base`.

```sh
firstchair conduct plan --lead grok --score score.json
firstchair conduct run --lead grok --name rehearsal --score score.json
firstchair conduct run --lead grok --name together --score score.json --limit 3
firstchair conduct status rehearsal
firstchair conduct cancel rehearsal
firstchair conduct resume --name rehearsal --score score.json
```

### Tell a slow part from a dead conductor

Each part on the board records `started_at` and `ended_at` in UTC. While
the board says `running`, `firstchair conduct status NAME` also prints two
values that are not saved. `conductor` is `live` when a process holds the
score lock and `gone` when none does. `elapsed_seconds` on a running part
can be compared with its `timeout_seconds`. A `live` conductor with a part
inside its timeout is still working. Grok reviews often take several
minutes. A `gone` conductor will never finish the score. Use `resume`.

### Cancel a running score

Run `firstchair conduct cancel NAME` from another terminal. The conductor
checks for the request about ten times a second. It kills the process group
of each running part and starts no other part. A cancelled read part's
worktree is removed. A cancelled write part keeps its worktree and branch
for review. The board status becomes `cancelled`, the running parts are
`cancelled`, later parts are `not_started`, and the conductor exits 2. A
part that completed before the request stays `completed`.

Cancel is refused when the board is not `running`. It is also refused when
the board says `running` and no conductor holds the score lock. That score's
conductor died, and `resume` is the next step.

### Resume a score

`firstchair conduct resume --name NAME --score FILE` continues a score that
is not completed and has no live conductor. The conductor holds a lock on
`.firstchair/conduct/NAME/lock` while it runs. The operating system releases
the lock when the process ends, including when it is killed. Resume takes
that lock first and is refused while another conductor holds it. Resume
requires POSIX file locks.

The board has no task text, so pass the score file again. Its parts must
match the saved names, seats, modes, and `after` names in order. The lead
comes from the board. Task text is not compared. The limit is `--limit`,
else the score's `"limit"`, else the limit saved on the board.

- A completed part is not run again, with one exception below.
- A read part that did not complete runs again. Its leftover worktree and
  log directory are removed first.
- A write part that did not complete and left a worktree or branch is
  refused, and nothing is changed. Review the worktree. Then run
  `firstchair delegate finish NAME --delete-branch`, with `--force` to
  discard its edits, and resume again.
- Replies are not saved. When an unfinished follow-up part needs the reply
  of a completed read part, that read part runs again first. This uses the
  provider again for work that had finished.
- A completed write part is never replayed. A follow-up of a completed
  write part is refused. Start a new score for the remaining parts.

A worker process whose conductor was killed can keep running in its own
process group until its provider exits. Check for it before resuming a
score whose conductor was killed.

A score holds at most eight parts. Claude workers run with `--restricted`.
Read parts get Read, Grep, and Glob. Write parts also get Edit and Write,
under `acceptEdits`. Command tools are not named. `firstchair run` stays the
read-only product path and does not use this desk.

Pick one testable slice from ROADMAP.md and TODO.md. Give each worker a distinct
name, files in scope, and acceptance criteria. Independent tasks can run
concurrently in separate worktrees. Worktrees start from HEAD, or from the
branch, tag or commit given with `--base REF`. Review pending changes before
intentionally carrying them into a worker with `--with-changes`. The two
flags do not combine.

Read the JSON returned by the command and inspect each write worktree's diff.
`firstchair delegate diff NAME` prints a write job's edits as one patch, new
files included and carried work left out. `firstchair delegate apply NAME`
stages that patch in the `--repo` checkout, or in the checkout given with
`--to PATH`, and commits nothing. A patch that does not apply cleanly changes
nothing. `collect` still commits the edits on the job's own branch.

### Hide the lead's other files from a worker

Every worker starts without the lead's secret-looking environment variables.
It can still read files anywhere the provider's own sandbox allows, which for
Codex and Grok is the whole home directory. `--confine` runs the worker
inside bubblewrap and hides:

- the project's main checkout and its other worktrees, apart from the Git
  data, which stays readable and cannot be written
- `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.kube`, `~/.docker`, `~/.netrc`,
  `~/.npmrc`, `~/.config/gh`, browser profiles and similar stores
- the other providers' homes and Firstchair's named sign-ins
- every path given with `--hide PATH`, which may be repeated and implies
  `--confine`

The worker keeps its worktree, its own CLI's home and the rest of the
system. This is a list of hidden places, not a list of allowed ones: name
any other private directory with `--hide`. Without bubblewrap the run is
refused. Checked with Codex CLI 0.171.0 and Grok Build 1.0.77 on Linux.

### Let a worker run the tests

A fresh worktree has no installed dependencies, and a worker has no network
and may not install packages. `--prepare COMMAND` runs one shell command in
the worktree before the worker starts, for example
`--prepare 'cd backend && uv sync --frozen'`. It is the lead's command: it
runs outside the worker's sandbox and outside `--confine`, with the worker's
secret-free environment, and counts toward the job's timeout. Keep what it
writes to ignored paths such as a virtual environment, because tracked files
it changes become part of the job's edits. The worker's prompt names the
command. When it fails or times out no worker starts, and the summary shows
its exit code under `prepare` and the end of its stderr.

`delegate finish NAME` refuses a job with uncommitted edits unless the lead
collected them, or applied them with `delegate apply` and nothing changed
since. `--force` discards edits nobody has taken.

The dispatcher saves job metadata locally and removes temporary prompt and
provider output files when the invocation ends. `--keep-logs` keeps the last
8 MiB of the worker's stdout and stderr in the job's log folder, readable
only by you, until `delegate finish`. They can hold the task and the reply.
A completed worker counts against its account in `firstchair auth usage`
with or without `--rotate-accounts`. Run
`PYTHONPATH=src python -m unittest discover -s tests -v` before integrating.
The lead owns Git integration.

Delegation uses the worker CLI's existing login and provider quota. Select an
explicit worker to pass `--model` or `--effort` (`--fusion-tier` for Copilot
Fusion; see the README). Summaries report measured
input and output tokens for a successful Codex or Grok run, and for a Claude
worker reply the versioned parser accepts. Other usage is reported as unknown.
When the provider reports cached input, the summary adds
`cached_input_tokens` and `total_input_tokens`. Codex counts cached input
inside `input_tokens`; Claude and Grok count it beside. `total_input_tokens`
is everything sent, cache included, so it is the figure to compare across
providers.
Automatic account selection, quota-based retries, and model optimization
require provider contracts and policy beyond the dispatcher's PATH check.

## Measure every worker

Firstchair records each finished delegate job and conductor part in
`.firstchair/ledger/outcomes.jsonl` in the main checkout: provider, CLI
version, the model asked for and, where the provider reports it, the model
used, effort, prompt template, kind of work, mode, status, wall time,
tokens, account, and for write work the files and lines changed. It never
records the task, the reply, the diff or file paths. Design and research:
[measured orchestration](engineering/measured-orchestration.md).

`model_used` is only ever a model the assistant named in its own output:
Claude Code, Grok Build and Copilot do. Codex and Antigravity name none.
For them a completed run records a best guess beside it instead:
`model_expected` with `model_source` `requested` (a model you asked for;
both CLIs refuse a model they do not know) or `codex_default` (the model
Codex reports through `codex app-server`: `config/read`, else the single
default in `model/list`, with no prompt sent). An Antigravity run with no
requested model gets no guess. `firstchair stats` and `auto` read
`model_used` and `model_requested` only, so a guess is never counted as
the model used.

Say what kind of work a part is with `--kind` on `delegate run` or `"kind"`
on a part: `design`, `implement`, `fix`, `test`, `review`, `research` or
`docs`. Routing and the report compare like with like by kind.

### Verdicts record themselves

Whether the work was good is a verdict: `accepted`, `revised` or `rejected`.
Firstchair records them from what it already sees, so nobody has to
remember to:

| Judge | When | Verdict |
| --- | --- | --- |
| Merge | `delegate finish` of a write job | Compares the worker's version of each file it changed with the lead's checkouts and with HEAD, `main`, `master` and `origin/HEAD`. Every file exactly as the worker left it is accepted. At least 30% of the worker's added lines kept is revised. Less than that is rejected only when `--delete-branch` drops the branch; otherwise it waits, because the work may not be merged yet. Edits the lead took with `delegate apply` are never rejected |
| Review | A review part ends | A part with `"kind": "review"` that ends with `Verdict: clean` (accepted) or `Verdict: changes needed` (revised) judges the part it follows or builds on. A `Findings: N` line just above records the confirmed defect count |
| Grade | `--grade`, or `"grade": true` on a part | A read worker from another provider grades a read reply and ends with `Grade: accepted`, `revised` or `rejected`. This starts a second worker. The grader's own run is recorded with source `grade` and never counts as evidence about the grader |
| Lead | `firstchair delegate verdict NAME accepted\|revised\|rejected [--tests pass\|fail] [--findings N]` | The lead's own word |

`delegate finish NAME --discard` throws a job away unjudged: it removes the
worktree and the branch, uncommitted edits included, and records no
verdict. Use it for trial runs whose work was never meant to be kept, so a
deleted branch is not read as rejected work.

A stronger judge stands over a weaker one whatever the order: lead, then
merge, then review, then grade. Only a reply's last line counts as its
verdict or grade, so a verdict quoted or taken back earlier does not decide.
It is read from the whole reply, even when the printed reply is cut short.
A merge verdict counts only lines the worker added that the file did not
already have, so moved code is not mistaken for kept work, and it is written
only after `--delete-branch` has deleted the branch.

Tests are recorded separately. `--check COMMAND` (or `"check"` on a part or
in `defaults`) runs the lead's test command in the worktree after a write
worker finishes and records `pass` or `fail`. It runs outside the worker's
sandbox, like `prepare`, after the worker's edits are counted. Untracked
files the check creates (coverage data, caches) are removed afterwards.

```sh
firstchair delegate run codex --mode write --kind fix --name parser \
  --check "PYTHONPATH=src python -m unittest discover -s tests" --path src/firstchair/parser.py "Fix ..."
firstchair stats --kind fix            # by provider, model, effort and kind
firstchair stats --source bench        # bench runs only
```

`firstchair stats` prints every group's run count, completion, acceptance,
revision and test pass rates with 95% Wilson intervals, who judged them,
reworked runs, runs with edits outside their declared paths, and median wall
time and tokens. A group with fewer than 5 judged runs is marked not
comparable.

`--path` (repeatable) or `"paths"` declares where a write worker may edit.
Edits elsewhere are reported as `out_of_scope` and counted in the ledger.

`--prompt-template concise-1` (or `"prompt"`) sends a shorter worker prompt
with the same rules. The default is `standard-1`. The template ID is
recorded, so the two can be compared per seat.

### Routing from evidence

`auto` keeps the fixed order above until some candidate has 5 judged runs
of the same kind and mode, on the installed CLI's major.minor line, asking
for no model, and on the provider's latest reported model. Then the
candidate with the best lower bound of its acceptance interval wins, ties
going to the fixed order. One `auto` part in ten goes to the least measured
other candidate so new models get measured. Which parts explore comes from a
hash of the part's name and today's UTC date, so a plan and a run on the same
day agree and a name used daily does not always explore or never. `--no-explore` or a score's `"explore": false`
turns that off. The reason for each choice is in the summary, the plan and
the board (`routing`). The conductor resolves each seat once, when it plans
the score.

### Score rules for teams of workers

- Two write parts may run at once only when both declare `paths` that do
  not overlap. One file has one writer at a time, because agents that split
  edits to the same files do markedly worse.
- A review part never runs on the provider whose work it checks. An `auto`
  reviewer is steered away from it, and a named one is refused unless the
  part sets `"same_family": true`.

New part fields:

| Field | What it does |
| --- | --- |
| `kind` | The kind of work, for the ledger and routing |
| `paths` | Paths a write part may edit |
| `context` | `reply` (default) or `diff`: a follow-up reads the earlier write part's edits as a quoted diff. The write part's worktree is enough, so it may have completed in an earlier run |
| `builds_on` | An earlier write part. The conductor commits that part's edits on its `delegate/NAME` branch, as `delegate collect` would, and starts this part from it. Excludes `base` |
| `when` | `changes-needed`: run only when the review this part follows asked for changes. Otherwise it is `skipped`, and so is every part that follows or builds on it. A skipped part counts as done |
| `same_family` | Let a review part run on the provider it checks |
| `prompt`, `check`, `grade` | As `--prompt-template`, `--check` and `--grade`. These may also go in `defaults` |

### Presets

A score can name a preset in place of its parts:

```json
{"preset": "fanout-read", "name": "survey", "task": "Where does startup time go?",
 "seats": ["codex", "grok", "claude"], "kind": "research"}
```

```json
{"preset": "build-review-fix", "name": "parser", "task": "Fix the parser bug in ...",
 "rounds": 1, "build": {"seat": "codex", "paths": ["src/firstchair"],
 "check": "PYTHONPATH=src python -m unittest discover -s tests"},
 "review": {"seat": "auto"}}
```

- `fanout-read` asks one question of up to four seats at once.
- `build-review` has the build seat write (`NAME-build`), then a reviewer
  from another provider read its diff and its code (`NAME-review`).
- `build-review-fix` adds `NAME-fix` on the build seat after each review that
  asks for changes, and a final review of the last fix. `rounds` is 1 or 2.
  A clean review skips the rest. Merge the last completed write part's branch:
  it holds the build's edits and every fix.

`build`, `review` and `fix` take a `seat` and the usual part options. The
review asks for the `Findings:` and `Verdict:` lines, so its verdict is
recorded on the part it checked.

### Bench

`firstchair bench` measures seats on fixed tasks with tests the worker never
sees. A suite is a directory of tasks. Each holds `task.json` (`task`,
`check`, optional `kind` and `timeout`), a `repo/` to start from, and an
optional `hidden/` copied over the worker's edits before `check` runs.

```sh
firstchair bench plan --suite bench/ --seat codex --seat claude:claude-sonnet-5-5:high --repeat 3 --judge grok
firstchair bench run  --suite bench/ --seat codex --seat claude:claude-sonnet-5-5:high --repeat 3 --judge grok --yes
```

Every seat runs every task `--repeat` times in a throwaway repository.
With `--judge`, a read worker of a third provider compares each pair of
edits in both orders, and a pick that flips with the order is a tie. A judge
never judges a pair that includes its own provider. Bench runs use real
quota, so `bench run` starts nothing without `--yes`. Results go to the
ledger with source `bench`, apart from everyday work.

## Pick a worker's account from real usage

Add `--rotate-accounts` to `firstchair delegate run` or to `firstchair
conduct run` and `resume`. The worker then runs under the account of its
provider with the most room: the default sign-in or one of the named ones.
The choice uses the same real usage readings, switch point, and rests as
`firstchair run --rotate-accounts`, with the default rules. `--dry-run`
shows the candidates. The summary and the board record the chosen account
as `codex` for the default sign-in or `codex:NAME` for a named one. When
every account of the provider is full or resting, nothing starts.

A completed worker is counted against its account in the ledger. A failed
worker's summary and board row carry a `failure` code: `rate_limited`,
`authorization_failed`, `provider_exit` or `malformed_response`. The
provider's own message is not kept. Codex and Claude Code out-of-usage and
refused sign-ins are recognized from their output, and so is Grok Build's
"Not signed in" error. Other failures report `provider_exit`. A
`rate_limited` or `authorization_failed` worker puts its account in a rest,
with or without `--rotate-accounts`, so the next rotated run passes it
over. `firstchair auth login` for that account ends the rest. Other
failures are not counted. Parts
that run at the same time can pick the same account. `--rotate-accounts`
cannot be combined with `--profile`.

## Local verification

The installed dispatcher completed fixed-prompt read jobs through Codex and
Grok Build in temporary Git repositories on the development host. The same
jobs failed to start under the restricted workspace sandbox. Codex hit a
read-only filesystem and Grok Build's sandbox could not initialize. Claude
Code's separate fixed-prompt probe exited with code 1. Claude Code can lead
this workflow by selecting a Codex or Grok Build worker. That smoke did not
start a Claude worker. Conductor coverage for a Claude worker is synthetic.

## Sign in and choose accounts

On POSIX, use a distinct alias for each account. Run login from a terminal
and complete the provider's native browser flow. Over SSH, add
`--device-auth` for Codex and Grok and open the printed URL on your local
device. For Claude, follow the native sign-in URL and paste the browser code
into the SSH terminal if prompted. Treat sign-in URLs and codes as private.

```sh
firstchair auth login codex work
firstchair auth login codex personal
firstchair auth login claude work
firstchair auth login grok work
firstchair auth list
firstchair auth check codex work
firstchair auth check claude work --probe
firstchair auth use codex personal
firstchair auth current codex
firstchair delegate run codex --profile work "Review the parser tests"
```

The account directories live under
`${XDG_STATE_HOME:-$HOME/.local/state}/firstchair/accounts`. Firstchair
requires private, user-owned directories outside Git checkouts and starts
named login and worker processes with a restrictive umask. Providers manage
credential storage. File-backed provider storage depends on the permissions
of the local account and filesystem for confidentiality. Firstchair stores
no credentials or provider account identifiers in its job metadata.

Named sessions set the provider home for that process. Claude login uses
claude.ai, whose per-directory behavior is documented by Anthropic. Keyless
Claude Console profiles use a separate native authentication system. Codex
and Grok named profiles can be selected for delegation. Claude profiles
currently support native login, status, and a fixed-prompt inference probe.

`auth use codex|grok PROFILE` makes a named sign-in the default one, in
`$CODEX_HOME` or `~/.codex` and `$GROK_HOME` or `~/.grok`, without running
the provider CLI. It holds a lock, writes the sign-in it replaces back into
the profile that holds it (that copy may carry a rotated refresh token),
keeps one backup of the replaced file as `.last-default.json`, and installs
the new one atomically with mode 0600. A profile copy refreshed after the
default one, for example by a worker, is not overwritten. A default sign-in
that no profile holds is refused unless `--save-current NAME` saves it as a
new profile. `auth current codex|grok` prints the default sign-in's email
and matching profile. Neither prints tokens. Claude's default sign-in is
switched with cswap.

A Codex or Grok session already running on the default sign-in keeps its
old account in memory and may write its tokens back when it refreshes,
undoing the switch. Before it swaps, `auth use` looks for such sessions: on
Linux it reads `/proc` for your own `codex` (native, Node or `app-server`)
or `grok` processes whose `CODEX_HOME` or `GROK_HOME` is unset or names the
default home, skipping itself and its parents. On macOS it reads
`ps -E -ww` as a best effort. Elsewhere the count is unknown and the switch
goes ahead with a warning. Found sessions don't stop the switch: their PIDs
are printed (`runningPids`, plus `callerPids` for a session that ran the
command) and should be restarted. `--strict` refuses instead, with exit 2
and `{"error", "running", "pids"}`. Each switch is recorded, without tokens
or ids, in `.last-use.json` (`at`, `profile`, `email`, `previous`, and
`stale`: each session left on the old account as `{pid, started}`, its
start time from `/proc/PID/stat` or `ps -o lstart`, or null when sessions
couldn't be listed). `auth current` adds `lastUse`, `staleRunning` (how many
of those sessions still run, with the same start time so a reused PID
doesn't count), `reverted` and `running` (sessions on the default home, or
null when unknown). `reverted` means the default holds the previous
account, not the chosen one, and a recorded stale session still runs; with
none recorded it can't be one, and with `stale` null it is the account
alone. Running `auth use` again repairs a revert: the written-back sign-in
is the fresher copy and is saved into its profile.

`auth sync codex|grok` saves the default sign-in into each profile that
holds its account, when the default is newer and differs, under the same
lock. Providers rotate refresh tokens, so until it is saved the default
copy is the only live one; syncing often keeps the window in which a
session writing an old account back could lose a newer token small. It
prints `{provider, email, profile, saved}`.

Which copy of a login is newer is read from its contents first (Codex's
`last_refresh`, then the id token's `iat`) and from file dates only when
those can't tell. A copy that is not kept is saved beside it as
`.replaced-<ns>.json` (mode 0600, the five newest). `auth use` first moves
the default `auth.json` aside to `.firstchair-outgoing.json` in the default
home, so a provider that writes its tokens during the switch creates a new
file instead of being overwritten; the new sign-in is installed only where
no file exists (a hard link), and anything written meanwhile is saved into
its profile first. A file left aside by an interrupted switch is saved the
same way on the next one. Codex logins match by ChatGPT user id or email
within the same workspace (`tokens.account_id`), never by the workspace
alone; Grok files match only on the same set of accounts. A symbolic link
as the default `auth.json` is refused.

`auth check` without an alias examines the current native login. Grok's
check sends a small fixed prompt because its CLI has no status subcommand.
Claude's `--probe` sends a fixed prompt and reports `rate_limited` for
HTTP 429. A signed-in Claude account can still be rate limited. Retry after
the provider's allowance resets. Codex's `login status` only sees that
credentials exist, so a revoked refresh token still reads as signed in;
`auth check codex NAME --probe` runs one read-only turn through the same
adapter a run uses and reports `ready` or the failure code
(`provider_exit`, `authorization_failed`, `rate_limited`).

[Codex authentication](https://learn.chatgpt.com/docs/auth) ·
[Claude Code authentication](https://code.claude.com/docs/en/authentication) ·
[Grok Build settings](https://docs.x.ai/build/settings) ·
[Grok Build sign-in](https://docs.x.ai/build/overview)
