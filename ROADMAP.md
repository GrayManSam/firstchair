# Firstchair roadmap

Firstchair coordinates local coding CLIs through a Python controller. The first useful workflow takes a user-approved task, runs a bounded provider invocation, and records an inspectable outcome. Each milestone expands that workflow through observable acceptance tests.

| Stage | Git tag | Python version | Goal |
| --- | --- | --- | --- |
| Foundation | `v0.0.0` | `0.0.0` | Independent repository and a reproducible local development loop |
| First alpha | `v0.1.0a1` | `0.1.0a1` | A complete, bounded Leader-to-worker workflow |
| First beta | `v0.1.0b1` | `0.1.0b1` | Validate recovery, portability and real provider compatibility |
| Release candidate | `v0.1.0rc1` | `0.1.0rc1` | Freeze public interfaces and rehearse release and upgrade |
| First stable release | `v0.1.0` | `0.1.0` | Publish a documented, supported first release |
| Compatibility commitment | `v1.0.0` | `1.0.0` | Commit to versioned CLI, configuration and adapter contracts |

## Where Firstchair is now

Firstchair is in alpha. The latest published build is `0.1.0a3`, and the
work on `main` since then is listed under "Unreleased" in the
[changelog](CHANGELOG.md). Most of the beta feature work is in; the beta
gate still needs real-provider runs and recovery rehearsals.

| Stage | Status |
| --- | --- |
| Foundation · `0.0.0` | Done, apart from branch protection on `main` |
| MVP and alpha · `0.1.0a1`–`0.1.0a3` | Published |
| Beta · `0.1.0b1` | In progress |
| Release candidate and stable · `0.1.0rc1` → `0.1.0` | Not started |
| Compatibility commitment · `1.0.0` | Not started |

**Shipped since the alpha**

- The conductor: a score of up to eight parts across Codex, Claude Code and
  Grok Build, each in its own Git worktree, up to four at a time, with
  cancel, resume and follow-up parts that read an earlier reply.
- The `fchair` live console for providers, scores, workers, runs and
  account usage, tested on Python 3.12–3.14 and macOS.
- Real usage for every seat, read without sending a prompt: Codex through
  `codex app-server`, Claude Code and Grok Build through their own `/usage`
  screens, and claude-swap slots through `cswap list`.
- Account rotation across up to 100 named sign-ins, switching before a
  provider refuses.
- A follow-up part's quoted earlier reply can no longer close its own quote
  and pose as instructions.
- GitHub Copilot CLI 1.0.117 and Antigravity CLI 1.5.20 as seats: version
  gates, read-only `run` adapters, delegate and conductor workers, and real
  usage from their own `/usage` screens, each checked with one real call.
  A named Antigravity sign-in gets a private home folder, because `agy`
  keeps its sign-in under the home directory.
- A Grok read worker uses the same deny rules as the live adapter, checked
  on Grok Build 1.0.77 with real read parts in a score.
- A real score with a limit of 2, a cancel and a resume ran against Codex,
  Claude Code and Grok Build, with Codex on a rotated named sign-in. A
  failed worker now names its cause, such as `rate_limited` or
  `authorization_failed`.
- Run patterns for `firstchair run`, after Copilot Fusion's per-turn plans:
  `single`, `cascade` (draft, a judge's strict 1-5 score, escalation below
  the threshold) and `critique` (up to three parallel critics, from other
  vendors where installed), next to the default `review`. Effort presets
  `standard`, `high` and `max` pick a pattern and a team from the verified
  assistants. Every stage is saved with its model, tokens and time, and
  every pattern resumes from its last finished stage.

**Next, for the beta**

- A published platform, Python and provider version matrix, clean-install
  and upgrade rehearsals, and branch protection on `main`.
- Rotation across several real Copilot or Antigravity accounts. It has not
  been run.

Increment the prerelease counter for each new build in a stage. Patch releases fix defects in a stable line. Minor releases add capabilities. Document breaking changes and migration paths during 0.x, then reserve breaking public interface changes for major releases from 1.0 onward.

## Foundation · 0.0.0

- Create the public repository and local Python package with license, setup instructions, contribution policy, security contact, changelog and test commands.
- Document the upstream revision, license and reuse decision. Record evidence for each supported provider contract and the state of repository-scoped agent tooling.
- Establish pull request CI and tag-triggered packaging. Keep provider authentication and live usage outside ordinary CI.
- Exit gate. A clean checkout runs the local verification commands and installs an artifact that reports version 0.0.0. The public repository shows the same revision and a recorded CI run.

## MVP and alpha · 0.1.0a1

- Implement diagnostics and configuration first. Discover Codex, Claude Code and Grok Build and report missing, installed, and verified capabilities.
- Add a shared process runner with explicit arguments, bounded output, deadlines and cancellation. Develop and test the normalized event contract with a synthetic CLI before adding real adapters.
- Persist task attempts and terminal outcomes. Ship inspectable execution state, a dry-run path, and a user-approved, read-only Leader-to-worker handoff that returns a structured result for synthesis.
- Add explicit provider selection, readiness checks, conservative budgets and an explanation of eligible candidates. Distinguish measured, estimated and unknown usage. Evaluate an optional claude-swap bridge through its documented interfaces.
- Exit gate. An installed artifact completes the synthetic Leader-to-worker demonstration. Tests cover absent tools, malformed events, process failure, deadline and cancellation, budget rejection and secret redaction. Document real-provider smoke results and any remaining unverified capabilities.

## Beta · 0.1.0b1

- Let the primary seat conduct a score: assign parts to its own provider and to Codex, Claude Code, and Grok Build, run them one at a time in isolated worktrees, and stop when a part fails.
- Expand test coverage to real provider contract smoke checks run by maintainers with explicit opt-in. Publish a supported platform, Python and provider version matrix.
- Verify restart recovery, bounded parallel read-only tasks, worktree isolation for approved write tasks, and transactional state migrations. Preserve completed work and require review when an interrupted write has an ambiguous outcome.
- Exercise fallback against classified transient failures, with cooldowns and bounded retries for eligible idempotent work. Document the difference between observed usage and charges.
- Exit gate. Successful clean-install and upgrade rehearsals, one credential-isolated smoke for each advertised provider, and recovery tests for interrupt, timeout, and partial failure. Resolve release-blocking security and data integrity defects.

## Release candidate and stable · 0.1.0rc1 → 0.1.0

- Freeze the first supported CLI, configuration and state interfaces. Document configuration precedence, permission boundaries, troubleshooting, data retention, backup and recovery.
- Verify a wheel and source distribution from the release commit. Compare package metadata, Git tag and changelog. Rehearse fresh install and upgrade from the prior supported build before publishing.
- Exit gate. Required CI checks pass on the release commit. A maintainer approves the release notes, known limitations, artifact checksums and rollback procedure. Verify the published artifacts from a clean environment.
- Service the release with focused patches. For a faulty release, publish a corrected version and document recovery. Preserve Git tag history.

## Post-release development

| Area | Planned work | Acceptance evidence |
| --- | --- | --- |
| Collaboration | User-approved task DAGs, cross-model review, context compression, capability profiles and improved interruption recovery | Bounded fixtures preserve dependency order, completed work and context limits |
| Resource intelligence | Historical cost and latency estimates, quota-window forecasts and explainable policy selection | Backtests compare estimates with observed values and document uncertainty |
| Developer experience | Task and usage views, collaboration presets, exportable reports, provider plugin API and optional MCP control interface | Contract tests pass and operators can inspect the permissions and data exposed |
| Hardening | Wider packaging, migration tooling, performance profiling and security review | Clean installs and upgrades on each advertised platform with repeatable verification |
| 1.0 readiness | Version stable public interfaces and publish compatibility and deprecation policy | Upgrade fixtures and compatibility tests cover every supported interface |
| More seats | Done for Copilot CLI 1.0.117 and Antigravity CLI 1.5.20, except named Antigravity sign-ins. Antigravity CLI (`agy`) and GitHub Copilot CLI as full seats: version gates, read-only adapters for `run`, delegate and conductor workers, account profiles, and real usage readers so rotation and the console treat them like Codex, Claude Code and Grok. Gemini CLI is not a target: Google moved individual sign-in to Antigravity. Both CLIs have a non-interactive prompt mode and an in-session usage screen that the terminal probe used for Claude Code and Grok can read | Documented non-interactive contracts with sanitized fixtures, fail-closed handling for unknown versions, and a recorded host run per CLI |

## Development and release lifecycle

1. Track work in GitHub Issues. For each change, define scope, acceptance criteria and test evidence. Record durable architecture decisions in the repository.
2. Use short-lived branches and focused pull requests. Link the issue, describe user-visible changes and document verification, skipped checks and migration effects.
3. Run lint, tests and an installed-package smoke check on pull requests and protected-branch updates. Require passing checks and maintainer review where available, including review of workflow, state and provider changes. Use squash merges for independent work and keep `main` releasable.
4. Build on annotated `v` tags that match the package version and changelog. Verify artifacts before attaching them to a GitHub Release, and mark `v0.0.0`, alpha, beta, and candidate builds as prereleases. Published tags stay immutable. Give fork pull request CI read-only permissions and scope write permissions to the release job. Keep authentication for provider smoke checks local to the maintainer.
5. Start with standard GitHub-hosted runners for the public repository and use short-lived CI artifacts. Standard runner compute is free for public repositories. Review storage usage and keep long-lived distribution files on versioned Releases. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
6. Triage reports against the published support window. Handle security reports through the project security policy, then add regression coverage, publish fixes and update affected release notes.
