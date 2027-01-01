# Changelog

## Unreleased

- A failed sign-in no longer ends a run after one attempt (#41). With
  `--rotate-accounts` or `--fallback`, `provider_exit` (Codex exits this way
  when its refresh token was revoked) and `authorization_failed` move the
  stage to the provider's next named account, never to another provider.
  Every account tried is listed in `exhausted` with its error, and a
  refused sign-in rests the account. `auth check codex --probe` runs one
  read-only turn, so a revoked Codex profile no longer reads as
  authenticated.
- `doctor`, dry runs and the gate before a run share one fresh version
  probe (#42). Doctor reports each live provider's `supported` range and a
  `hint` with the found version when it is unsupported, and the run error
  names the same range.

## 0.1.0a11

- Ctrl-C stops the workers. `conduct` handled SIGTERM but not Ctrl-C: with
  `--limit` above 1 it waited for every running part to finish or time out,
  and killing it then left the workers running. Ctrl-C now kills every
  running worker's process group and records the parts as `interrupted by
  Ctrl-C; worker stopped`, with the rest `not_started`. `delegate` records
  a job stopped that way as `terminated`. During a `critique` run, Ctrl-C
  also stops the critics' CLIs at once, instead of waiting for them. The
  run is saved `interrupted`, and `resume` asks only the unfinished critics.
- A Copilot account out of AI credits (`session.error` with `errorType`
  quota, status 402) or rate limited (429) is `rate_limited`, in runs and
  delegated workers. It was `provider_exit`, which stopped the run instead
  of handing the stage to another seat or account, and could not be resumed.
- Claude Code's overloaded (529) and unavailable (503) errors map to
  `provider_unavailable`, so another seat takes the stage instead of the
  run failing.
- Cascade: a judge reply that needed its retry keeps both calls' tokens, and
  the run total counts calls. A fully measured run with a retry no longer
  reads `partial` or undercounts.
- The console's Switch screen no longer crashes on a damaged entry in the
  switch engine's `state.json`; it reads as not read yet.
- `status` and `resume` on an unknown run say `no saved run ID` instead of
  a file-not-found error with the state path, and a malformed ID says so.

## 0.1.0a10

- Run patterns, inspired by GitHub Copilot Fusion's per-turn plans:
  `firstchair run --pattern review|single|cascade|critique`. `review` (plan,
  review, answer) stays the default and behaves as before. `single` answers
  in one stage. `cascade` has a drafter answer, a read-only judge
  (`--judge`, default the reviewer) score the draft as strict JSON
  `{"score": 1-5, "reason": ...}`, and below `--accept-score` (default 3)
  `--escalate` repairs the draft using the judge's reason. A judge reply
  that isn't valid JSON gets one retry, then fails the run with
  `invalid_judge_verdict`; it is never taken as an accept. `critique` has
  the lead draft, up to three `--critic` seats review it in parallel, and the
  lead revise with every critique. A critic or judge from the drafter's own
  provider is allowed, with a warning saved in the record.
- `--effort-preset standard|high|max` picks `single`, `cascade` or
  `critique` and fills the seats you didn't name from the assistants that
  are installed and pass the version check, preferring other vendors for
  the judge and critics. `max` takes up to three critics. Explicit flags
  override the preset, and `--dry-run` shows the resolved pattern, every
  seat and why it was chosen.
- Fallback, account rotation and the consent rules apply to every new
  stage. A judge, critic or escalation seat that runs out of usage hands its
  stage to another seat, preferring one from another vendor than the
  drafter.
- Every stage in a run record now also saves the model (when the CLI
  reports it), its start time and its duration. Cascade runs save the
  score, the reason and the decision under `cascade`.
- Run records are schema version 2, with a `pattern` field. Version 1
  records still list, show and resume as `review` runs. `firstchair runs`
  and the console's runs list show the pattern and the new stage names, and
  `resume` continues every pattern from its last finished stage without
  asking a finished critic again.
- README: "Patterns and presets" under "Get a reviewed answer", and a new
  "Firstchair and Copilot Fusion" section.

## 0.1.0a9

- Copilot Fusion, GitHub's server-side multi-model router, for Copilot
  workers and score parts: `--model fusion`, `--model fusion:high` or
  `--fusion-tier standard|high|max` (`"model": "fusion:max"` in a score).
  Copilot CLI takes the tier only from its `fusionTier` setting outside ACP
  mode, so Firstchair checks that setting before the worker starts and
  refuses a mismatch with the `copilot config fusionTier TIER` command to
  run; it never changes your Copilot settings. Fusion needs Copilot CLI
  1.0.106 or later, and a Fusion model or tier for another assistant, or an
  unknown tier, is refused. The outcome ledger records the models Copilot
  named in its usage report (`models_used`, `model_used`) and the tier
  (`fusion_tier`), or `fusion:TIER` when it names none. Billing is per model
  on your own Copilot plan.
- Copilot's rate-limit question "Switch to Copilot Fusion mode?" is never
  answered. Workers and stages fail with `rate_limited`, the account rests,
  and rotation or a fallback takes the work. The usage probe stops on it
  before typing anything.

## 0.1.0a8

- The switch engine's reason in `.last-use.json` is one line of at most 120
  characters; Lockstep shows it as is in the browser's sign-in history.
- `firstchair auth add [PROVIDER] [NAME]`, like `cswap add`: sign in with the
  assistant's own CLI, quit it, and add. The current sign-in of Codex, Grok,
  Copilot or Antigravity becomes a named account (named after its email),
  ready for `auth use`, the switch engine and rotation. An account already
  saved gets its fresh tokens instead of a duplicate.
- Antigravity can switch accounts: `auth use|current|sync agy`. Its sign-in
  lives in the system keyring, so a named account is a copy of that item and a
  switch writes it back, saving the replaced account's refreshed tokens first.
- The switch engine covers Antigravity. Only the active Antigravity account
  can be read (every account shares the keyring item), so the others use
  their last reading, with windows that have since reset counted as unused.

## 0.1.0a7

- Consent questions: when a CLI stops to ask the user something (Claude
  Code 2.1.340's "Continue this session as …" account dialog, or a terms or
  account screen another CLI may add), Firstchair never answers it. Workers
  and stages fail with `consent_required`, which hands the stage to another
  account; usage probes stop at once; the switch engine flags the account
  "needs consent" and never switches onto it. Open the CLI in a terminal on
  that sign-in once and answer it yourself.

## 0.1.0a6

- `firstchair auth watch`: an auto-switch engine for Codex, Grok and
  Copilot, like `cswap auto` for Claude. It reads real usage, scores every
  named sign-in (quota left per hour until reset), and switches the default
  sign-in through `auth use` when the active one crosses the threshold, or,
  with the balance strategy, when another scores clearly higher. Dry-run by
  default; `--live`, `--start`, `--stop`, `--status`, `--service`.
- The console's new Switch screen (`u`, or `fchair switch`) shows it live,
  laid out like cswap's dashboard: usage bars, LIVE or DRY-RUN, scores,
  tokens and prompts per account from the local session logs, and the
  decision log.
- `auth use`, `auth current` and `auth sync` support Copilot: a switch
  points `config.json`'s `lastLoggedInUser` at the profile's GitHub login.
- `auth use` holds the provider's own refresh lock (`auth.json.lock`) while
  it switches, so a running session's token refresh can't write the old
  account back mid-switch. Grok picks up the new account on its next
  request; open Codex and Copilot sessions finish on the old one.
- `.last-use.json` records `"source": "user"|"auto"` and, for automatic
  switches, a `"reason"`.
- Grok usage reads work again with Grok Build 1.0.77, which asks to trust a
  new folder: the reader now runs in one fixed, trusted, empty folder.

## 0.1.0a5

- `auth use` no longer loses a refresh token that Codex or Grok rotates
  during the switch: the default sign-in is moved aside first, the new one
  is installed only where no file exists, and anything written meanwhile is
  saved into its profile. A default that can't be read is refused where it
  is, and a switch cut short (killed, power loss) is put back by the next
  `auth use`, `auth sync` or `auth current`.
- Which copy of a login is newer is judged by its tokens (Codex's
  `last_refresh`, then the id token's `iat`) before file dates, and a copy
  that isn't kept is saved as `.replaced-*.json` in the profile (five
  distinct copies kept) instead of being dropped. A sign-in no profile holds
  is kept as `.unclaimed-*.json` in the provider folder and never pruned.
- Codex profiles match by user and workspace: a shared ChatGPT workspace id
  alone no longer matches a teammate's profile, and one email in two
  workspaces is two logins; ids are compared claim by claim, so copies
  whose tokens carry different claims still match by email. Grok files
  naming several accounts match only the same set. Switch records from
  0.1.0a4 are still read on Linux; on macOS they count no sessions until
  the next switch (start times are now read in UTC).
- The switch lock lives in `$XDG_STATE_HOME`; every program that switches
  one default home must share it (Lockstep's bridge does).
- `auth current` judges a revert by the recorded profile, so the same email
  in another workspace counts; the email is used only if the profile is gone.
- A symbolic-link default `auth.json` is refused, stray files in the
  profile folders are ignored, macOS skips the session that ran the
  command (as Linux does), and start times carry the boot id (Linux) or
  are read in UTC (macOS).

## 0.1.0a4

Not published to PyPI: a review found `auth use` could lose a rotated
refresh token. Use 0.1.0a5.

- `auth use codex|grok PROFILE` makes a named sign-in the default one
  that plain `codex` and `grok` use, as `cswap switch` does for Claude.
  The sign-in it replaces is saved back into its own profile first, since
  the provider may have rotated its refresh token, unless that profile's
  copy is newer. A default sign-in that no profile holds is refused;
  `--save-current NAME` keeps it as a new profile. `auth current
  codex|grok` names the default sign-in's email and profile. Neither runs
  the provider or prints a token. A Codex or Grok session already running
  on the default sign-in keeps its old account and can write it back when
  it refreshes. `auth use` finds those sessions (through `/proc` on Linux
  and `ps` on macOS), still switches so a terminal kept open all day
  doesn't block it, names them, and records them with their start times;
  `--strict` refuses instead. `auth current` shows the last switch, how
  many of those sessions still run, and reports a revert only while one
  does, so signing back in yourself later isn't one. Running `auth use`
  again repairs a revert.
- `auth sync codex|grok` saves the default sign-in's tokens into its
  profile, so a session writing an old account back can't lose the
  rotated refresh token of the account it replaced.
- `delegate finish NAME --discard` throws a job away unjudged: worktree and
  branch removed, no verdict recorded. Finishing a trial run with
  `--delete-branch --force` recorded its work as rejected, which steers
  `auto` away from the provider.
- Codex and Antigravity runs record a best-guess model apart from
  `model_used`: `model_expected` with `model_source` `requested` or
  `codex_default` (from `codex app-server` `config/read` and `model/list`,
  no prompt). Stats and routing never count a guess as the model used. A
  real Codex 0.172.0 run recorded `gpt-6.2-sol` this way.
- A Grok worker or `run` stage that fails with "Not signed in" reports
  `authorization_failed` and rests its account. Seen on Grok Build 1.0.77
  with an empty sign-in folder.
- The README has a table of what each assistant can do, lists all five
  reviewers, and no longer says Antigravity lacks named sign-ins.
- A Grok `delegate` or `conduct` worker records the model it used, read
  from the `modelUsage` map in its JSON result, as Claude Code's is. A real
  Grok Build 1.0.77 run recorded `grok-4.7-build`. Codex and Antigravity
  still record `unknown`: their output names no model.
- Every provider led a real five-part score, one read part per provider,
  with `--limit 4` and account rotation. All 25 parts completed with
  measured usage.
- Every provider also completed a real write part: Codex, Claude Code,
  Grok Build (with `--allow-grok-write`), Copilot and Antigravity each wrote
  one new test file inside its declared path, and each part's `check`
  passed. The edits were thrown away after review.
- A failed `delegate` or `conduct` worker names its cause in a `failure`
  field on the summary and the board row: `rate_limited`,
  `authorization_failed`, `provider_exit` or `malformed_response`. Codex and
  Claude Code refusals are read from their output. The provider's message is
  not kept. A `rate_limited` worker puts its account in a rest, so rotation
  skips it. Before this, a Codex worker that ran out of credits in a real
  score showed only `failed` with exit code 1.
- `conduct resume` keeps the limit saved on the board when neither
  `--limit` nor the score sets one. Before, a score started with
  `--limit 2` resumed one part at a time.
- A Codex turn that fails with `401 Unauthorized` or `403 Forbidden` is
  reported as `authorization_failed`, not `provider_exit`. A named Codex
  sign-in with no credentials showed this in a real score.
- An `authorization_failed` account now rests like one out of usage, in
  `run`, `delegate` and `conduct`, so rotation stops sending work to a
  signed-out account. A successful `firstchair auth login` ends that
  account's rest.
- A Grok read worker in `delegate` and `conduct` uses the live adapter's
  deny rules: `--permission-mode dontAsk`, `--disable-web-search`, tools
  `read_file,list_dir,grep`, and `--deny` for `mcp__*`, `Edit`, `Write`,
  `Bash`, `run_terminal_command` and `WebFetch`. A write worker stays
  `bypassPermissions`. The flags match `grok --help` on 1.0.77, and real
  read parts completed with them in a live score.
- Setup sign-in runs the provider's own login. `firstchair auth login` still
  needs a profile name.
- A confined Antigravity worker keeps `~/.gemini`, not the whole home.
  Other seats also lose `~/.config/antigravity`. Named sign-in drops
  credential-file variables such as `GOOGLE_APPLICATION_CREDENTIALS`.
- A Codex turn that fails because the account is out of credits or usage is
  reported as `rate_limited`. The setup test says "out of usage or credits".
  The provider's own message is not kept. Other Codex failures stay
  `provider_exit`.
- The console has a setup view (`p`): every provider's install, version,
  sign-in and test status, with the next step one key away. Sign-in hands
  the terminal to the provider's own login; the test sends one tiny prompt
  after you confirm; checking sends none. Space picks a default team, and
  the score dialog has team checkboxes.
- Codex runs (live adapter and delegate workers) now also turn off plugins
  and apps. On Codex 0.172.0, `mcp_servers={}` left MCP servers from
  installed plugins running.
- Pick the team: `--providers` on `delegate run`, `conduct plan` and
  `conduct run` (or `FIRSTCHAIR_PROVIDERS`) limits a lead to the providers
  you choose, from one to all five. The lead is always included. `auto`
  runs the lead's own provider when no other is installed or allowed, and a
  solo lead reviews its own work. A score's board keeps its team on resume.
- A review on the same provider as the work it checks (solo or
  `same_family`) is filed as a `self-review`. It still decides whether a
  fix part runs, but never counts as a verdict or steers `auto`.
- Named Antigravity sign-ins: each gets a private `HOME` (Antigravity keeps
  its sign-in there), and `firstchair auth login agy NAME` opens Antigravity
  for its first-run terms and sign-in.
- Copilot and Antigravity runs no longer leave saved sessions behind: a
  Copilot worker's session for its own worktree (or a live run's temporary
  folder) is removed afterwards, unless `--keep-logs`.
- GitHub Copilot CLI 1.0.117 and Antigravity CLI 1.5.20 join as seats
  `copilot` and `agy`: `firstchair run --provider`, delegate and conductor
  workers, leads, `doctor`, `auth check`, the console, and real usage read
  from each CLI's own `/usage` screen with no prompt sent. Copilot workers
  are denied shell, URLs and memory (and writes for read work). Antigravity
  workers carry explicit deny rules, because a headless `agy` run acts
  without asking even with an empty allow list. Copilot supports named
  sign-ins; Antigravity uses its default sign-in only.
- Antigravity's saved conversation for each run, and Copilot's empty
  session for each usage probe, are removed afterwards.
- `run_bounded` now allows up to 8 calls at once, so `doctor` probes all
  five seats together.
- Firstchair now measures its workers. Every delegate job and conductor
  part appends an outcome to `.firstchair/ledger/outcomes.jsonl`: provider,
  CLI version, requested and (for Claude Code) actual model, effort, prompt
  template, kind of work, status, wall time, tokens and edit counts, never
  task text, replies or paths. Verdicts record themselves: from the merge
  at `delegate finish`, from a review part's `Verdict:` line, from an
  opt-in grader of another provider (`--grade`), or from the lead with
  `delegate verdict`, which wins. `--check` runs the project's tests on a
  write worker's edits and records the result. `firstchair stats` reports
  it all by provider, model, effort and kind with sample sizes and Wilson
  intervals.
- `auto` seats route from that evidence once a candidate has 5 judged runs
  on the same CLI line and model, explore one part in ten, and say why.
- Scores gain `kind`, `paths`, `context: "diff"`, `builds_on`, `when`,
  `same_family`, `prompt`, `check` and `grade`, and the presets
  `fanout-read`, `build-review` and `build-review-fix`. Two write parts run
  together only with paths that do not overlap, and a review never runs on
  the provider whose work it checks. A part skipped by its condition is
  `skipped`.
- `firstchair bench` measures seats on fixed tasks with hidden tests,
  repeated runs and a pairwise judge that compares in both orders. It
  starts nothing without `--yes`.
- `--prompt-template concise-1` sends a shorter worker prompt with the same
  rules, so prompt styles can be compared per seat.

- The README opens with a pixel-art banner: an avatar for each agent seat
  and the Firstchair conductor on the podium. `docs/assets/make_banner.py`
  draws it with Pillow.
- The console matches the banner. Its dashboard opens on a stage with the
  conductor and each seat's avatar drawn in half blocks, with the seat's
  version and check underneath (a terminal under 34 rows keeps the one-line
  seats summary). Provider names in parts, workers and accounts take their
  avatar's color, and the dark theme moves to the banner's stage colors
  with brass as the accent. The avatars live in `firstchair.avatars`, which
  both the console and `make_banner.py` read.

- The roadmap opens with where Firstchair stands: what shipped since the
  alpha and what the beta still needs. Host-specific account details are
  gone from it. The README links there and notes the Grok usage cache and
  the quoted-reply guard.

- A score's follow-up part can no longer be steered by the earlier part's
  reply closing the `<earlier-reply>` quote early: any such tag inside the
  quoted reply loses its angle bracket, and bidirectional-control characters
  are removed (`conductor.quote_untrusted`).

- Claude Code's real usage is read from its own `/usage` screen, so reading
  it no longer sends a prompt or spends usage, and it works for one plain
  login with no claude-swap. The probe runs Claude Code with no settings
  sources (your hooks, plugins and MCP servers stay off) in one empty folder
  under `$XDG_STATE_HOME/firstchair/`, accepting its trust prompt once. The
  console's "Refresh usage" and `auth usage --refresh` now include Claude.

- Grok Build now reports real usage. `grok usage --json` refuses plan
  usage outside an interactive session, so the reader opens Grok's own
  session in a private pseudo-terminal, types `/usage`, and reads the
  weekly (or other) limit and its reset time. No prompt is sent. Rotation,
  `firstchair auth usage --refresh` and the console's "Refresh usage" use
  it, and readings are kept 15 minutes because each one takes a few
  seconds. The reader removes the empty session Grok files for it.
  `src/firstchair/tty_probe.py` holds the terminal driver for readers like it.

- `fchair`, or `firstchair` with no command in a terminal, opens a live
  console (install the `tui` extra, `firstchair[tui]`). It watches one
  project, or every project with Firstchair state below the folder it opens
  in, and shows provider checks, running scores with their parts, delegate
  workers, runs, and each account's real 5-hour and 7-day usage with the
  switch point marked. From its menu you can start a score (checked like
  `conduct plan` and shown before it starts), dispatch a worker and read its
  reply, cancel or resume a score, clear a cooldown, refresh usage where
  that sends no prompt, and re-run `doctor`. It alerts when parts, scores
  or workers finish or fail, and remembers the theme. Work it starts runs as
  a detached `firstchair` process with a private log under
  `$XDG_STATE_HOME/firstchair/console/`. It checks a conductor's lock
  through `/proc/locks` instead of taking it. `fchair --no-mouse` (or
  `FIRSTCHAIR_CONSOLE_MOUSE=0`) leaves the mouse to tmux or another
  multiplexer.
- The console works on Python 3.12 and 3.13: it no longer hands Textual a
  builtin method as a thread callback, which those versions cannot inspect,
  so the console never received data. CI now installs the `tui` extra and
  fails, instead of skipping, when the console's screen tests cannot run.
- On macOS, which has no `/proc/locks`, the console tells a live conductor
  from a gone one by trying the score's lock for an instant, as
  `conduct status` does, instead of showing every running score as unknown.
- `accounts.list_profiles(include_cswap=False)` leaves out claude-swap
  slots for a caller that reads `cswap list` itself.
- The README is rewritten around the console, reviewed answers, worker
  teams and accounts.
- A score can set `base`, `confine`, `hide`, `model`, `effort`, `prepare`
  and `keep_logs` on a part, or for every part under a top-level
  `"defaults"`. A part's value wins. `model` and `effort` need a named
  seat, and `base` does not combine with `--with-changes`. The board does
  not store hidden paths.
- `delegate run --prepare COMMAND` runs one shell command in the worktree
  before the worker starts, outside the worker's sandbox and with the
  worker's secret-free environment, so the lead can install what the tests
  need. The worker is told the command ran. When it fails or times out, no
  worker starts and the summary carries its exit code under `prepare`.
- `delegate run --keep-logs` saves the last 8 MiB of the worker's stdout
  and stderr in the job's log folder, readable only by the owner, until
  `delegate finish`. The files can hold the task and the reply.
- A completed delegate worker now counts against its account without
  `--rotate-accounts`, so `firstchair auth usage` shows the work and a
  later rotated run takes it into account.
- `delegate finish` no longer needs `--force` when the job's edits are
  exactly the ones `delegate apply` last took. An edit made after the apply
  is still refused.

## 0.1.0a3

- Opt-in claude-swap bridge (`FIRSTCHAIR_CSWAP=1`): each cswap slot is a
  Claude profile `cswap-N` for `--profile`, `--fallback` and
  `--rotate-accounts`. Stages and workers run through `cswap run N --`, and
  usage comes from `cswap list --json` with no prompt sent. Requires
  claude-swap 1.2.x; other versions are refused.
- Tagged releases also publish the verified wheel and sdist to PyPI through
  trusted publishing.
- `delegate run --confine` runs the worker inside bubblewrap and hides the
  project's other checkouts, common secret stores and the other providers'
  files. `--hide PATH` hides more and implies `--confine`. The run is
  refused when bubblewrap is missing.
- `delegate diff NAME` prints a write job's edits as one patch, new files
  included. `delegate apply NAME [--to PATH]` stages them in a checkout
  without committing, and changes nothing when the patch does not apply.
- `delegate run --base REF` starts the worktree from a branch, tag or
  commit other than HEAD. It does not combine with `--with-changes`.
- Grok delegate workers now report measured token usage. When a provider
  reports cached input, summaries add `cached_input_tokens` and
  `total_input_tokens`, the figure to compare across providers.
- A delegate job's record now lives in the main checkout's
  `.firstchair/delegations/NAME/`, also when `--repo` is a linked worktree,
  and its worktree is filed under the project's name. `.firstchair/` gets
  its own `.gitignore`, so it no longer shows in `git status`. Records and
  worktrees from earlier builds are still found.
- `delegate finish NAME` also removes the job's record, so the name can be
  used again. It works on a read job or a stopped job that has no worktree
  left, and refuses a job that is still running unless `--force` is given.
- A job writes its record when it starts. `delegate list` adds `jobs`, with
  each job's status and elapsed time: `running`, `completed`, `failed`,
  `timeout`, `terminated`, or `abandoned` when its controller is gone. A
  job stopped by SIGTERM used to leave an empty directory.
- A worker that fails or times out reports the last 2,000 characters of its
  stderr as `stderr_tail`. A write job that changes no file carries a warning.
- `delegate run --output FILE` also writes the summary, reply included, to
  a file only you can read.
- Read jobs now default to 1,800 seconds, the same as write jobs. Real
  reviews took up to 20 minutes against the old 600.
- Delegate and conduct workers no longer inherit the lead's secrets. Every
  worker's environment drops secret-looking names (`TOKEN`, `API_KEY`,
  `_KEY`, `SECRET`, `PASSWORD`, `CREDENTIAL`), provider API keys, agent
  sockets such as `SSH_AUTH_SOCK`, and `DATABASE_URL`. Before, only a
  worker on a named login had provider keys removed.
- The worker prompt names the repository it runs in and no longer tells
  write workers to run Firstchair's own test command. Name the tests in the
  task or in `AGENTS.md`.
- `firstchair --version` adds the commit the copy was built from, for
  example `0.1.0a2 (8b6ee39)`, so an out-of-date install is visible.
- The primary seat can run a score with `firstchair conduct`. Seat `self`
  starts that seat's own provider. Seats `codex`, `claude`, and `grok` start
  those CLIs. Parts run one at a time in isolated worktrees, and a failed
  part leaves the rest unstarted. The saved board does not store task text
  or replies.
- `firstchair conduct run --limit N` runs up to N parts at once, from 1
  through 4. A score can set a top-level `"limit"`, and the flag overrides
  it. The default is still 1. Parts run in waves of N. After a wave with a
  failed part, no later wave starts, and parts already running finish. The
  summary and the board stay in input order.
- A part can set `"after"` to the name of an earlier part. Its prompt then
  includes that part's reply, marked as untrusted output and cut at 32,000
  characters. The reply stays in memory. The board stores only the name.
- `firstchair run` records its lead session. `resume` and `recover` are
  refused from a different session. `runs` shows each owner.
- A second account of the same provider is its own seat and takes over
  when the first is out of usage. `--fallback PROVIDER:PROFILE` names one
  directly. `firstchair resume --retry-exhausted` tries the skipped seats
  again, for example after a limit reset.
- `firstchair run --rotate-accounts` pools every named sign-in of the
  providers in the run, up to 100, and picks an account before each stage
  from real usage. Codex usage is read with `codex app-server` request
  `account/rateLimits/read`. Claude Code usage is read from the
  `rate_limit_event` of a `stream-json` call, which sends one short fixed
  prompt per reading. Grok Build has no reader and falls back to counted
  calls and refusals. `--account-switch-percent` (default 90) sets when to
  move off an account. A full window or a refusal rests the account until
  its reset time. `--account-token-limit` and `--account-call-limit` add
  budgets counted by Firstchair. The run record lists the accounts
  considered for each stage. `firstchair auth usage [--refresh]` shows the
  per-user ledger and `auth clear-cooldown` ends a rest.
- `firstchair delegate run --rotate-accounts` and `firstchair conduct run
  --rotate-accounts` pick each worker's account from the same real usage
  readings. The summary and the board record the chosen account.
- Each saved stage records the profile that ran it.
- The README is reorganized around what Firstchair is for, and the package
  metadata gains keywords, classifiers, and project links.
- The saved roster records which seat leads and which reviews, so a resumed
  run keeps the same roles. Providers named on resume are extra seats.
- Removed the unused `fallback.run_stage` helper.
- Every score and delegate job records the lead session that started it.
  Pass `--session ID` or set `FIRSTCHAIR_SESSION`. `delegate run` and
  `conduct run` make an ID when none is given and print it. `conduct
  cancel`, `conduct resume`, `delegate collect`, and `delegate finish` are
  refused from a different session or from none. Work recorded before this
  change has no owner.
- The board records when each part started and ended. While a score is
  running, `conduct status` also reports whether a conductor still holds
  the score lock and how long each running part has run.
- `firstchair conduct cancel NAME` stops the running parts of a live score.
  Those parts are recorded as `cancelled`, later parts as `not_started`, and
  the conductor exits 2.
- `firstchair conduct resume --name NAME --score FILE` continues a score
  that has no live conductor. Completed parts are not run again. Read parts
  that did not complete run again. A write part that left a worktree or
  branch is refused until the lead runs `delegate finish`. A completed
  read part runs again only when an unfinished follow-up needs its reply,
  which is never saved. A follow-up of a completed write part is refused.
  A score lock held by the conductor process shows whether it is still
  alive.
- A Grok write worker is refused unless the run passes `--allow-grok-write`.
  That worker bypasses permission prompts and can run terminal commands with
  network access. This applies to `delegate run` and to `conduct plan`,
  `run`, and `resume`, for seat `grok` and for seat `self` under a Grok
  lead. `auto` no longer selects Grok for a write task, so a Codex lead's
  automatic write worker is now Claude Code only.
- Claude Code can run as a delegated worker under `--restricted`. Read parts
  use Read, Grep, and Glob. Write parts also use Edit and Write. Command
  tools are not enabled. A reply is accepted only by the versioned parser.
- `firstchair delegate run auto` can select Claude Code when the preferred
  worker is not on PATH. `auto` still does not select the lead. Grok workers
  still receive `--no-subagents`.
- When a named provider is rate-limited, unavailable, or timed out,
  Firstchair keeps the finished stages and continues with the next named
  provider. One remaining provider can finish the run. `firstchair resume`
  continues an interrupted run, or a run stopped because every named
  provider was out of usage, from the last finished stage.
- `firstchair doctor` checks Codex, Claude Code, and Grok Build together,
  with at most three version probes in flight. `doctor --offline` still
  only searches PATH.
- Resume rejects a malformed exhausted seat, attempt count, or saved stage
  instead of retrying a spent provider or continuing with a missing plan.
  A stage failure is still written when usage details cannot be read.
- Grok Build runs are started with `--deny run_terminal_command` as well as
  the existing write and MCP denies. The installed Grok binary was not
  re-run for this change.

## 0.1.0a2

Fixes from the post-release review of the live adapters.

- Secret-looking variables, including test-prefixed ones, no longer reach
  live provider processes.
- Each provider executable is resolved once to an absolute path, so the
  version probe and every stage run the same file even with a relative
  `PATH` entry.
- The `--version` probe now has bounded output and process-group cleanup.
- Cleanup after a timeout or Ctrl-C no longer waits indefinitely on a
  descendant that left the process group but still holds stdout.
- A run whose failed stage reported no token counts now shows `partial`
  usage instead of `measured`.
- `--profile` and `--reviewer-profile` are validated before a dry run
  reports readiness.

## 0.1.0a1

- Added read-only live adapters for Codex CLI, Claude Code and Grok Build.
  `firstchair run --provider codex|claude|grok` runs plan, review and
  synthesis with your existing sign-in. `--reviewer` picks a different model
  for the review, `--workspace` lets providers read a directory, and
  `--format text` prints a readable summary. Each run records stage outputs
  and measured token usage where the provider reports it.
- Live providers run without write tools or MCP servers, never receive API key
  variables, and are killed with their process group on timeout or Ctrl-C.
- Accept verified provider versions and a bounded compatible range. Unknown
  versions are rejected before any run starts. `firstchair doctor` reports
  each provider's version and contract status.
- Claude Code rate-limit and authorization failures are reported as
  `rate_limited` and `authorization_failed`.
- Added `firstchair delegate` for dispatching Codex and Grok Build workers
  into Git worktrees, and `firstchair auth` for named provider sign-ins.
- Renamed the project from TriadMux to Firstchair. The distribution, import
  package and command are now `firstchair`, and the default state directory
  is `.firstchair/`. For one release, a `triadmux` command prints a notice
  and runs the same CLI, `.triadmux/` is read when `.firstchair/` is absent,
  and `TRIADMUX_TEST_` variables still reach provider children. Old run
  records stay valid.
- Added structured synthetic reviews, explicit usage provenance, provider
  readiness reporting, and dry-run routing explanations.
- Added synthetic request and workflow budgets with optional TOML configuration.
- Added run summaries, guarded POSIX recovery, and bundled worker cleanup after
  controller exit.
- Added offline Codex and Claude result parser tests and an installed-wheel
  workflow smoke check.
- Added offline Grok Build 1.0.77 streaming-json framing checks. Reply and
  usage acceptance stay disabled.
- Run each provider subprocess in a temporary workspace. A dry-run reports
  that workspace as `temporary`. Relative `PYTHONPATH` entries stay resolvable.
- Give provider children an explicit environment allowlist, and replace
  secret environment values in saved run records with `[redacted]`.
- Require an annotated `v` tag that matches the package version and changelog
  before publishing a GitHub Release.

## 0.0.0

- Added a credential-free leader, reviewer and synthesis demo with persisted run status.
- Added executable discovery for Codex, Claude Code and Grok Build.
- Established the MIT-licensed project, contributor workflow and release pipeline.
