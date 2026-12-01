# Measured orchestration

Status: built, 2026-12-01. The operator's guide is
[Measure every worker](../orchestration.md#measure-every-worker). The console
shows the report (`o`). Claude Code, Grok Build and GitHub Copilot report the
model they used. Codex and Antigravity name none, so `model_used` stays
empty and a best guess is kept apart in `model_expected`.

Firstchair runs three providers, Claude Code, Codex and Grok Build, and each
offers several models and effort levels. They differ in how well they design,
write code, review and research. Today the conductor routes with a fixed table
(`WORKER_ORDER` in `src/firstchair/delegation.py`): one preference list per
lead and mode. The board records status, seat, provider, usage and account. It
does not record the model, the effort, what kind of work the part was, or
whether the lead kept the result. So Firstchair cannot yet say which seat is
good at what.

This document proposes how Firstchair should measure that, and how the
conductor should route from what it measures.

## What the research says

**Public rankings go stale within weeks, and the sources disagree.**

- Codex 0.171.0 added GPT-6.2 Sol and Astra about a week ago, with Sol as the
  default. Guides from May and June still name GPT-5.5 as the default, and
  some older Codex models have already been shut down.
- Grok Build's default model changed at least twice over the summer (Grok 4.5,
  then Grok 4.6). Its headline SWE-bench Verified score (70.8%) is self-reported
  and comes with conflicting accounts of which model produced it.
- For Claude 5.5, Sonnet 5.5 beats Opus 5.5 on Terminal-Bench 4.0 in
  Anthropic's table, but the two were measured at different effort levels, and
  Artificial Analysis's independent runs come out lower for both. On SWE-bench
  Pro, Opus leads.
- Effort levels vary by model and provider: low to xhigh, max, and now "off" in
  some Codex catalog entries.

So a ranking built into Firstchair would be wrong within weeks, and its
benchmarks would not be the owner's work. Firstchair should **measure on its own
runs, tag every result with the exact CLI version, model and effort, and treat
a model change as a new contestant**.

**Splitting work can hurt.** CooperBench (as summarized secondhand) found that
success roughly halved, from about 50% to 25%, when two coding agents split
work that edited the same files. AdaptOrch argues that topology (who does what,
in what order) now matters more than which model you pick, reporting 12–23%
gains over fixed topologies. In practice: fan out reads freely, keep any one
file with a single writer, and pick the topology to fit the task.

**Model judges are biased in predictable ways.** Models favor their own outputs
(self-preference), and the size of that bias swings widely by dataset.
Pairwise judges favor one position, and the direction of that tilt is not
stable across tasks. Comparing two outputs side by side works better than
scoring each one alone on code. Reviews from several model families catch more
defects than one pass by one model. That claim comes from a preprint, so treat
it as provisional.

**Each provider wants its own prompt style.** OpenAI's GPT-5-Codex guide says
"less is more": its reference Codex prompt is about 40% the length of GPT-5's,
and vague or conflicting AGENTS.md rules derail it. Firstchair sends every
provider nearly the same worker prompt. Which prompt style suits each provider
should itself be measured.

## The roles, mapped onto Firstchair

The owner asked for an agentic AI engineer, a prompt engineer, a provider
engineer for each seat, and a full-stack engineer to implement the fixes. In
Firstchair these become parts of the system, not people:

| Role | What it becomes in Firstchair |
| --- | --- |
| Provider engineer (one per seat) | A **seat profile** per provider: CLI version gate, models and effort levels it accepts, how to read the model actually used, its prompt template, and its known quirks (Grok write refusal, Claude tool limits). Profiles already exist in pieces across `live.py`, `delegation.py` and the usage readers. |
| Prompt engineer | **Versioned prompt templates** per provider and mode. Each part records the template ID it ran with, so two templates can be compared on real outcomes. |
| Agentic AI engineer | **Topology presets** for the conductor: fan-out read, single writer then a review from another model family, and a bounded fix loop. Plus rules that refuse topologies the evidence says fail, such as two write parts on overlapping files. |
| Evaluator (implied by "monitor, measure, check, verify") | The **outcome ledger**, the **bench**, and a stats report. |
| Full-stack implementer | The write part in a preset. The lead still reviews, runs the tests and owns Git. |

## Design

### 1. Outcome ledger

Each finished part appends one record to `.firstchair/ledger/outcomes.jsonl`.
Following the board's rule, it stores no task text, reply or file contents.

- `provider`, `cli_version`, `model_requested`, `model_used`, `effort`,
  `prompt_template`
- `kind`: one value from a closed list the lead declares on the part (`design`,
  `implement`, `fix`, `test`, `review`, `research`, `docs`)
- `mode`, `status`, `exit_code`, `wall_seconds`, tokens including cache, `account`
- `changes`: files touched and lines added and removed, for write parts
- Later signals, joined by run ID:
  - `verdict`: `accepted`, `revised` or `rejected`
  - `tests`: whether the lead's `check` command passed on the worker's edits
  - `findings`: the count of confirmed findings from a cross-review part
  - `reworked`: a later part built on this one to fix it

### Verdicts must record themselves

Quality numbers mean nothing if they depend on a person remembering to
record a verdict, so Firstchair reads verdicts from what it already sees.
In order of trust:

1. **Lead.** `firstchair delegate verdict` records the lead's word, and nothing
   automatic overrides it.
2. **Merge.** At `delegate finish`, the worker's version of each changed file
   is compared with the lead's checkouts and branches. Work kept exactly is
   accepted, partly kept is revised, and a dropped branch is rejected.
   Squash-merging and then finishing, the usual flow, records accepted on its own.
3. **Review.** A review part ends with `Verdict: clean` or `Verdict: changes
   needed`, which judges the part it checked. The presets ask for it.
4. **Grade.** An opt-in grader from another provider scores a read reply.
   It costs a second worker run, so it stays off unless asked for.

Tests come from a `check` command the conductor runs after each write worker.

The worker reports `model_used` in its own output. A requested model can be
quietly swapped or remapped, so the requested name is not evidence. Reading
`model_used` needs a documented contract per provider, per the provider
contracts doc. Where it can't be read, it is recorded as `unknown`, never guessed.

### 2. Stats report

`firstchair stats [--kind K] [--since DATE]` summarizes the ledger by
provider, model, effort and kind: count, acceptance rate, revision rate, median
wall time, median tokens, and test pass rate. Every rate is shown with its
sample size and a Wilson interval. Groups with fewer than 5 runs are marked
"too few to compare". The console gets the same view.

### 3. Bench

`firstchair bench` runs a fixed set of sanitized fixture tasks, each with tests
the worker can't see, against the chosen seats, models and efforts. Each pairing
runs at least 3 times because results vary between runs. Bench runs use real
quota, so it is opt-in, prints its cost estimate first, and never runs in CI.

- **Objective grading first:** do the hidden tests pass, did the worker touch
  files outside the task's scope, and how large is the diff.
- **Model judging second**, and only where tests can't decide (design, review
  quality): side-by-side comparison, each pair judged in both orders, no model
  judging its own family, and labels hidden. A verdict that flips when the order
  is swapped counts as a tie.
- Results go to the same ledger with `source: bench`, so stats can show bench
  and real work separately.

The bench is how a new model gets measured before it takes real work.

### 4. Topology presets

A score can name a preset in place of writing out its parts:

- `fanout-read`: up to four read parts on different seats, then the lead
  combines them.
- `build-review`: one write part, then a read review from a **different model
  family** that reads the write part's **diff**. Today a follow-up reads only
  the earlier part's reply, so this needs a follow-up that reads the diff.
- `build-review-fix`: as above, then a fix part on the same branch. At most 2
  rounds, then the lead takes over.

Rules the conductor enforces, whether or not a preset is used:

- No two write parts in one wave may name overlapping paths. Write parts declare
  the paths they will touch, and an undeclared write part runs alone.
- A review part may not run on the same model family as the part it reviews,
  unless the score says so explicitly.

### 5. Routing from evidence

`seat: auto` keeps the current fixed table as the starting point, and adds a
second step once the ledger has enough evidence:

1. Keep only candidates that are installed, pass the version gate, have quota
   (from rotation), and are allowed in this mode (no Grok writes without the flag).
2. For the part's `kind`, rank the candidates by acceptance rate, using the
   lower end of its Wilson interval, over runs on the same CLI major version
   and model. A model change resets its evidence.
3. With fewer than 5 runs for a candidate, use the static order. Give 10% of
   `auto` parts to a candidate other than the best one so new models get
   measured. Scores can turn this exploration off.
4. Record the reason for each choice the way rotation already does, so the lead
   can see why a seat was picked.

This is the open TODO item "Route among models using task requirements".

## Slices

Each slice is separately testable with synthetic fixtures and temporary
directories.

All eight slices are built.

1. **Ledger.** Add `kind`, `model_requested`, `effort`, `cli_version`,
   `prompt_template` and `wall_seconds` to delegate summaries and board rows.
   Append to the ledger. Add `delegate verdict`. Tests: records leave out task
   text and replies, an invalid `kind` is refused, and a verdict joins to the
   right part.
2. **Model actually used.** Read it from each provider's output, behind a
   version gate, with sanitized fixtures. Record `unknown` when it can't be read.
3. **Stats.** The report and a console view, with sample sizes and intervals.
4. **Review of a diff, and the overlap rule.** A follow-up reads a write part's
   diff, plus the different-family review rule and the overlapping-paths check.
5. **Presets.** `fanout-read`, `build-review` and `build-review-fix` with the
   round limit.
6. **Prompt templates.** Versioned templates per provider and mode, with the
   template ID recorded on each part.
7. **Bench.** Fixture tasks with hidden tests, repeated runs, and judging in
   both orders.
8. **Routing.** Evidence-based `auto`, with static fallback, exploration and
   recorded reasons.

Slices 1 to 3 pay off right away: they start collecting evidence on every
score the owner already runs. Routing comes last because it needs that evidence.

## Sources

- [Codex CLI model landscape, May 2026](https://codex.danielvaughan.com/2026/05/03/codex-cli-model-landscape-may-2026-gpt-5-5-5-4-5-3-routing-guide/)
- [GPT-5-Codex June refresh and selection guide](https://codex.danielvaughan.com/2026/06/15/gpt-5-codex-june-14-refresh-model-selection-decision-tree-cli-configuration-pricing-benchmarks/)
- [OpenAI release notes, November 2026](https://releasebot.io/updates/openai)
- [openai/codex PR 60651, model and effort selection](https://github.com/openai/codex/pull/60651)
- [Grok Build changelog](https://x.ai/build/changelog)
- [Grok Build on Wikipedia](https://en.wikipedia.org/wiki/Grok_Build)
- [Grok Build v0.2.96 and the Grok 4.5 default](https://www.allthings-elon.com/articles/xai-grok-build-v0-2-96-agent-tools-grok-4-5-default-2026)
- [Grok Build trails on SWE-bench](https://agentmarketcap.ai/blog/2026/07/14/grok-build-xai-coding-agent-codex-claude-cursor)
- [Introducing Claude Sonnet 5.5](https://www.anthropic.com/claude-sonnet-5-5)
- [Opus 5.5 vs Sonnet 5.5 benchmarks](https://tech-now.io/en/blogs/claude-opus-5-5-vs-sonnet-5-5-which-model-for-which-job/)
- [AdaptOrch: task-adaptive multi-agent orchestration](https://arxiv.org/html/2602.16873)
- [Multi-agent orchestration: what works (CooperBench summary)](https://www.13labs.au/guides/multi-agent-orchestration-what-works)
- [Retrieval-conditioned topology selection for multi-agent code generation](https://arxiv.org/html/2605.05657)
- [Judging the Judges: position bias in LLM-as-a-judge](https://arxiv.org/html/2406.07791v9)
- [UDA: debiasing pairwise LLM judges](https://arxiv.org/pdf/2508.09724)
- [CodeJudgeBench](https://arxiv.org/pdf/2507.10535)
- [When does a second model help? Cross-model review](https://arxiv.org/pdf/2610.01471)
- [Cross-model LLM code review: Claude vs Codex](https://arxiv.org/pdf/2607.21656)
- [GPT-5-Codex prompting guide](https://cookbook.openai.com/examples/gpt-5-codex_prompting_guide)
- [GPT-5 for coding cheatsheet](https://cdn.openai.com/API/docs/gpt-5-for-coding-cheatsheet.pdf)
