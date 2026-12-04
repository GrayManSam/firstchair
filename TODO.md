# Firstchair to-do list

[Roadmap and release gates](ROADMAP.md)

## Foundation · 0.0.0

- [x] Create and verify the independent public repository, initial branch and upstream tracking.
- [x] Verify an installable package, version and help output, isolated tests and configuration defaults.
- [x] Record upstream revision, license and reuse decision. Inventory repository-local instructions, skills and available integrations.
- [x] Run starter CI on GitHub and confirm release automation can build and verify distribution artifacts.
- [x] Require annotated public tags named `v` plus the package version, with changelog notes, before a GitHub Release.
- [ ] Confirm default-branch protection and release permissions, then mark the baseline release.

- [x] Demonstrate an offline plan, review and synthesis handoff with persisted status.

## MVP · 0.1.0a1

- [x] Document supported Codex, Claude Code and Grok Build command and event contracts using versioned sources and sanitized fixtures.
- [x] Build one offline vertical slice with a synthetic CLI, config validation, explicit provider selection, bounded execution and durable state.
- [x] Test malformed responses, output limits, stage timeouts, saved-state reads and classified failures.
- [x] Clean up POSIX workers and their process group on stage failure or timeout.
- [x] Verify Ctrl-C during synthetic worker startup reaps the process and records an interrupted run.
- [x] Recover abandoned synthetic run records after a controller crash on POSIX.
- [x] List saved run IDs, stages, and statuses without printing task or result content.
- [x] Verify bundled POSIX synthetic worker exit after controller SIGKILL.
- [x] Run provider subprocesses in a temporary workspace and reap a POSIX grandchild on timeout.
- [x] Keep provider children on an environment allowlist and redact secret values in saved run records.
- [x] Kill live provider process groups on timeout and interruption, and run them read-only in a temporary or chosen workspace.
- [ ] Verify a successful Claude Code 2.1.329 headless reply on an account with headless allowance.
- [x] Preview selected stages and execution limits without starting workers.
- [x] Add read-only live adapters for Codex, Claude Code and Grok Build with version gates, fake-CLI tests and a recorded host run.
- [x] Exercise offline Codex and Claude Code output parsing with synthetic fixtures.
- [x] Validate Grok Build 1.0.77 streaming-json framing offline. Reply and usage acceptance stay disabled.
- [x] Verify a structured synthetic Leader-to-worker review and synthesis with explicit run selection.
- [x] Enforce a shared time budget across synthetic stages and test budget rejection.
- [x] Enforce per-stage request byte budgets and expose synthetic limits through explicit TOML configuration.
- [x] Report offline usage as unknown and explain provider readiness and routing.
- [x] Let Claude Code, Codex and Grok Build sessions lead the maintainer dispatcher and verify automatic worker selection with synthetic CLIs.
- [x] Record version-validated token usage for Codex delegation summaries and mark unavailable telemetry as unknown.
- [x] Defer optional Claude Swap support for alpha and document acceptance cases for a future bridge.
- [x] Verify installed-package examples locally and add a release-wheel smoke check.
- [x] Install the worktree dispatcher as `firstchair delegate` and verify live Codex and Grok read jobs on the development host.
- [x] Verify the hosted support matrix and publish the alpha prerelease.

## Conductor desk

The primary seat, whether Claude Code, Codex, or Grok Build, is the conductor.
It assigns parts, starts its own provider and the other two, and integrates.
Workers do not commit. A Grok worker still cannot start its own subagents.
The conductor starts another Grok process when the seat is `self`.

- [x] Resolve a score before any process starts. `self` is the lead's provider.
      `auto` stays on the other providers and can reach Claude Code when the
      preferred worker is absent. A named seat must be on PATH.
- [x] Run that score one part at a time in isolated worktrees. Record a board
      without task text or replies. Leave later parts unstarted when one fails.
- [x] Dispatch Claude Code as a restricted worker. Read parts get Read, Grep,
      and Glob. Write parts also get Edit and Write. Command tools stay off.
      A zero exit with a reply the versioned parser rejects is a failed part.
- [x] Run independent parts together, at most four at a time.
- [x] Let the conductor cancel the running part. `conduct cancel NAME` stops
      the running parts of a live score and leaves later parts unstarted.
- [x] Let the conductor send a follow-up part that can read the previous reply
      without writing that reply into the saved board. A part names the
      earlier part with `after`.
- [x] Resume a score whose conductor process died, without replaying a part
      that already completed. A write part that left a worktree or branch is
      refused until the lead has reviewed and finished it.
- [x] Let a resumed follow-up part read an earlier reply. The reply is not
      saved, so resume runs the earlier read part again. An earlier write
      part is not replayed, and resume refuses that score.
- [x] Refuse a Grok write worker unless the run passes `--allow-grok-write`,
      and keep Grok out of automatic write selection.
- [x] Record a lead session ID on every score and delegate job, and refuse
      cancel, resume, collect, and finish from another session.
- [x] Give the Grok read worker the deny rules the live adapter uses, then
      verify the command against the installed Grok CLI.
- [x] Run a real score with a limit above 1, a cancel, and a resume against
      the installed provider CLIs. Codex 0.172.0 on a rotated named sign-in
      and Claude Code ran a limit-2 wave. A cancel stopped the running
      Claude part. Resume kept limit 2, ran Claude and Grok Build 1.0.77
      together, and did not replay the completed Codex part.

## Measured orchestration

[Design and research](docs/engineering/measured-orchestration.md) ·
[Operator guide](docs/orchestration.md#measure-every-worker)

- [x] Record kind, requested model, effort, CLI version, prompt template and
      wall time on every part, append to an outcome ledger, and add
      `delegate verdict`.
- [x] Record verdicts without the lead: from the merge at `delegate finish`,
      from review parts' `Verdict:` lines, from an opt-in grader, and test
      results from a `check` command.
- [x] Read the model actually used from Claude Code's output. Codex and Grok
      record `unknown`.
- [x] Confirm Claude Code's `modelUsage` field on a real host run, and read
      Grok Build's model from the same `modelUsage` map in its JSON result.
- [x] Record a best-guess model for Codex and Antigravity, kept apart from
      `model_used`: a requested model, or Codex's default from `app-server`.
- [ ] Read the model Codex and Antigravity actually used, if a later CLI
      version names it in its output.
- [x] Recognize Antigravity's used-up quota (seen on 1.5.24), rest the
      account, and keep refused runs out of `stats` and bench grades.
- [ ] Recognize Grok and Copilot out-of-usage output, and Copilot and
      Antigravity refused sign-ins, once each has been seen.
- [x] Send a write worker back with the output of a failing `--verify`
      command, so workers without a shell can fix what they cannot run.
- [x] Skip bench seats whose account is resting, used up or over budget,
      and stop giving a seat tasks once its provider refuses it.
- [x] Report outcomes by provider, model, effort and kind, with sample sizes
      and intervals (`firstchair stats`).
- [x] Show the report in the console (`o`, or `fchair stats`).
- [x] Let a follow-up review a write part's diff. Require a different model
      family for review parts and refuse write parts with overlapping paths in
      one wave.
- [x] Add the `fanout-read`, `build-review` and `build-review-fix` presets
      with a round limit.
- [x] Version prompt templates per provider and mode.
- [x] Add an opt-in bench of fixture tasks with hidden tests, repeated runs
      and judging in both orders.
- [x] Route `auto` from evidence, with static fallback, exploration and
      recorded reasons.

## Beta and release

- [ ] Implement guarded recovery, eligible-provider fallback, bounded concurrency and explicit workspace isolation.
- [ ] Validate a Claude worker permissions contract and verified usage telemetry for Claude and Grok.
- [x] Add native sign-in and private named provider homes, with sanitized login and Claude inference checks.
- [ ] Verify simultaneous signed-in accounts on each supported host and validate opt-in account quota snapshots and per-process profile selection, with freshness, cooldowns and explicit account policy.
- [x] Rotate among signed-in accounts before each stage using real usage read from Codex and Claude Code, cooldowns and optional budgets, and record the selection rationale.
- [ ] Read Grok Build usage when its CLI offers a headless way. Read Claude usage from the stage's own output so no extra prompt is needed.
- [x] Rotate accounts for `delegate` and `conduct` workers.
- [x] Add GitHub Copilot CLI and Antigravity CLI seats with version gates, parsers, worker deny rules, `/usage` readers and one recorded real call each.
- [x] Named Antigravity sign-ins. `agy` has no config-home setting, so each
      named sign-in gets a private home folder.
- [ ] Rotation across several real Copilot accounts.
- [ ] Verify rotation across several real signed-in accounts of one provider.
- [x] Route among models using task requirements (evidence-based `auto`, see Measured orchestration).
- [ ] Verify state backup, restart, migration and workspace recovery paths with synthetic data.
- [ ] Rehearse install and upgrade on advertised platforms. Record opt-in provider smoke results.
- [ ] Cut a beta, triage compatibility feedback, and close release-blocking reliability and security defects.
- [ ] Freeze the supported interface, build the release candidate, and validate support, release and rollback instructions.
- [ ] Publish the stable distribution and confirm installation from release assets.

## After the first stable release

- [ ] Create issue epics for task DAGs and review, resource estimation, reporting and packaging.
- [ ] Write a design and contract tests before introducing provider extensions or an MCP control interface.
- [ ] Publish public interface and deprecation commitments for 1.0.
