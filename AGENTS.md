# Firstchair

Read the [shared autonomous engineering policy](docs/engineering/agent-policy.md).
Apply it through the Firstchair lead and worker rules below.

Read ROADMAP.md and TODO.md to identify the current milestone. Keep changes
scoped to a testable slice. Run `PYTHONPATH=src python -m unittest discover -s tests -v`.

Use synthetic provider fixtures and temporary directories. Keep local transcripts,
account data and credentials out of Git, logs, tests, issues and PRs. Provider
profiles inherit explicit controller policy. New live adapters require documented
non-interactive contracts and fail-closed handling for unsupported versions.

## Lead and workers

All five providers (**Claude Code, Antigravity/Gemini, OpenAI Codex, xAI Grok Build, and GitHub
Copilot**) are equal first-class peers with identical permissions and capabilities — no provider is
another provider's boss. Any active provider session may lead or act as a worker. When the user
requests delegation, identify the active lead explicitly and dispatch scoped tasks through
`firstchair delegate run` or `firstchair conduct run`.
Seat `self` starts the lead's own provider. In a source checkout,
`python3 scripts/delegate.py` is also available for one worker. The dispatcher
can launch Codex, Claude Code, and Grok Build workers.
Each lead session picks one session ID and passes `--session ID` on every
`delegate` and `conduct` command. A lead does not cancel, resume, collect or
finish work that belongs to another session unless the user asks.
See `docs/orchestration.md` for the lead workflow. A dispatched worker runs in its own git
worktree and receives its mode (`read` or `write`) and task in the prompt.
Workers edit only inside that worktree, never run Git write commands or
package installs, and end with Summary, Files changed, Verification and
Open issues sections. The lead reviews, merges and commits.

## Lane: Starforge (the owner's software factory)

Starforge is the owner's own software factory (a separate repository on the owner's machine). It
works here only on tasks the owner gives it: one task, one `starforge/<task>` branch, one pull
request. It takes no work it was not given unless the owner assigns it, and it never posts to this project's
coordination channels. These rules are enforced in Starforge's code (`src/projects.mjs`), not left
to the agent.

**Allowed paths.** What the owner's task needs, and nothing else. Starforge's agent edits a plain
working tree in a jail with no `.git`, no network, no credentials and no `.env`. The project's
checks run in the same jail before anything is pushed, mirroring this repository's CI.

**Held for the owner and never pushed on its own.** A change to CI, deploy, Git hook, editor or
agent-instruction files (`.github/`, `AGENTS.md`, `CLAUDE.md`, `.claude/` and similar) is
flagged, and the push waits for the owner's approval in Starforge's Airlock.

**No duplicated or clashing work.** Before a task starts, and again before its push, Starforge
reads this repository's open pull requests and the files they change, branches without a pull
request, assigned issues and recent merges. If the task reads like work already in flight, or
touches files an open pull request changes, it waits for the owner with the links.

**Forbidden actions.** Merge, tag, release, approve or review a pull request. Push to anyone
else's branch, force-push, or push to `main` (Starforge pushes only `refs/heads/starforge/*`).
Touch secrets, real or private data, or deployments.

**Commits.** Commits carry the owner's Git identity and say "Made by Starforge". They carry
`[skip ci]` and `skip-checks: true`, so CI does not run agent code until the owner has looked;
the owner's approval adds one commit without the marker, and CI runs on it. Starforge runs Git
with hooks off on its own host-side clone and scans every pushed range with the installed
`gitleaks` first.

**Communication.** Through the pull request only.
