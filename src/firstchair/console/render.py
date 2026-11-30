"""Rich text for the console: bars, score cards, worker rows and account cards.

Every state is spelled out in words next to its color and glyph, so nothing
depends on color alone.
"""

from __future__ import annotations

import time

from rich.text import Text

from .engine import (
    Account, AccountsView, Job, Part, Run, Score, Seat, Snapshot, format_ago, format_duration, format_tokens,
)
from .theme import Palette

FILLED, HALF, EMPTY, TICK = "━", "╸", "─", "┃"
STALE_S = 15.0  # The work lane reads every 2 s; older than this means it is stuck.

# status -> (glyph, palette attribute)
STATUS = {
    "running": ("●", "accent"),
    "completed": ("✓", "ok"),
    "ready": ("✓", "ok"),
    "failed": ("✗", "crit"),
    "timeout": ("⏱", "crit"),
    "interrupted": ("✗", "crit"),
    "terminated": ("✗", "crit"),
    "exhausted": ("✗", "crit"),
    "abandoned": ("?", "warn"),
    "over_budget": ("▲", "warn"),
    "cooling_down": ("◌", "warn"),
    "cancelled": ("■", "muted"),
    "not_started": ("–", "muted"),
    "queued": ("○", "muted"),
}


STATUS_WIDTH = 13  # "– not started", the longest a part or job can show


def status_mark(status: str, palette: Palette, *, pad: bool = False) -> Text:
    glyph, attr = STATUS.get(status, ("·", "muted"))
    label = f"{glyph} {status.replace('_', ' ')}"
    return Text(label.ljust(STATUS_WIDTH) if pad else label, style=getattr(palette, attr))


def bar(
    pct: float | None, width: int, palette: Palette, *, color: str | None = None,
    tick: float | None = None,
) -> Text:
    """``━━━━╸────┃──``: fill, half cell, track, and an optional switch-point tick."""
    text = Text()
    if pct is None:
        return text.append(EMPTY * width, style=palette.track)
    cells = min(max(pct, 0.0), 100.0) / 100.0 * width
    full = int(cells)
    half = cells - full >= 0.5 and full < width
    tick_at = None if tick is None else min(width - 1, max(0, round(tick / 100.0 * width)))
    fill = color or palette.severity(pct, tick or 90.0)
    for i in range(width):
        if i == tick_at:
            text.append(TICK, style=palette.warn)
        elif i < full:
            text.append(FILLED, style=fill)
        elif i == full and half:
            text.append(HALF, style=fill)
        else:
            text.append(EMPTY, style=palette.track)
    return text


# -- header -------------------------------------------------------------------------


def seats_line(seats: tuple[Seat, ...], checked: bool, palette: Palette) -> Text:
    text = Text("seats    ", style=palette.muted)
    for i, seat in enumerate(seats):
        if i:
            text.append("   ")
        text.append(seat.provider, style=f"bold {palette.foreground}")
        if not seat.installed:
            text.append(" missing", style=palette.muted)
        elif not checked:
            text.append(" on PATH", style=palette.muted)
        elif seat.ready:
            text.append(f" {seat.version} ✓", style=palette.ok)
        else:
            text.append(f" {seat.version or ''} ✗ {seat.contract or 'unverified'}", style=palette.crit)
    return text


def summary_line(snap: Snapshot, version: str, palette: Palette) -> Text:
    work = snap.work
    names = [name for name, _ in work.projects]
    text = Text()
    text.append("firstchair ", style=f"bold {palette.accent}")
    text.append(version, style=palette.muted)
    text.append("  ·  ", style=palette.track)
    if not names:
        text.append("no projects found", style=palette.warn)
    elif len(names) == 1:
        text.append(f"watching {names[0]}", style=palette.foreground)
    else:
        text.append(f"watching {len(names)} projects", style=palette.foreground)
        text.append(f" ({', '.join(names[:4])}{', …' if len(names) > 4 else ''})", style=palette.muted)
    text.append("  ·  ", style=palette.track)
    text.append(time.strftime("%H:%M:%S"), style=palette.muted)
    if work.taken_at and time.time() - work.taken_at > STALE_S:
        text.append(f"  ⚠ last read {format_ago(work.taken_at)}", style=palette.warn)
    return text


# -- scores -------------------------------------------------------------------------


def part_line(part: Part, palette: Palette, *, indent: str = "    ") -> Text:
    text = Text(indent)
    text.append(status_mark(part.status, palette, pad=True))
    text.append(f"  {part.name}", style=palette.foreground)
    seat = part.provider if part.seat in (part.provider, "auto") else f"{part.seat}→{part.provider}"
    text.append(f"  {seat} · {part.mode}", style=palette.muted)
    if part.after:
        text.append(f" · after {part.after}", style=palette.muted)
    if part.elapsed_seconds is not None:
        text.append(f" · {format_duration(part.elapsed_seconds)}", style=palette.muted)
    if part.usage_provenance != "unknown":
        text.append(
            f" · {format_tokens(part.input_tokens)} in / {format_tokens(part.output_tokens)} out",
            style=palette.muted,
        )
    return text


def score_header(score: Score, width: int, palette: Palette) -> Text:
    text = Text()
    text.append(score.name, style=f"bold {palette.accent if score.running else palette.foreground}")
    text.append(f"  {score.project} · lead {score.lead}", style=palette.muted)
    text.append("   ")
    text.append(status_mark(score.status, palette))
    if score.running:
        if score.conductor == "live":
            text.append("  conductor live", style=palette.ok)
        elif score.conductor == "gone":
            text.append("  conductor gone · resume or cancel", style=palette.warn)
    total = len(score.parts)
    if total:
        pct = 100.0 * score.done / total
        color = palette.crit if score.status in ("failed", "timeout") else palette.accent
        text.append("\n  ")
        text.append(bar(pct, max(10, min(30, width - 30)), palette, color=color))
        text.append(f"  {score.done}/{total} parts", style=palette.muted)
        if score.limit and score.limit > 1:
            text.append(f" · {score.limit} at once", style=palette.muted)
        if score.tokens:
            text.append(f" · {format_tokens(score.tokens)} tokens", style=palette.muted)
        if score.ended_at:
            text.append(f" · ended {format_ago(score.ended_at)}", style=palette.muted)
    return text


def score_card(score: Score, width: int, palette: Palette, *, only_active: bool = False) -> Text:
    text = score_header(score, width, palette)
    parts = [p for p in score.parts if p.status == "running"] if only_active else list(score.parts)
    for part in parts:
        text.append("\n")
        text.append(part_line(part, palette))
    return text


# -- workers and runs -------------------------------------------------------------------


def job_line(job: Job, palette: Palette) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(status_mark(job.status, palette, pad=True))
    text.append(f"  {job.name}", style=palette.foreground)
    text.append(f"  {job.provider} · {job.mode} · {job.project}", style=palette.muted)
    if job.elapsed_seconds is not None:
        text.append(f" · {format_duration(job.elapsed_seconds)}", style=palette.muted)
    if job.input_tokens is not None or job.output_tokens is not None:
        text.append(
            f" · {format_tokens(job.input_tokens)} in / {format_tokens(job.output_tokens)} out",
            style=palette.muted,
        )
    if job.status != "running" and job.started_at:
        text.append(f" · started {format_ago(job.started_at)}", style=palette.muted)
    if job.session:
        text.append(f" · session {job.session}", style=palette.muted)
    return text


def run_line(run: Run, palette: Palette) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(status_mark(run.status, palette, pad=True))
    text.append(f"  {run.run_id[:8]}", style=palette.foreground)
    text.append(f"  {run.project} · stage {run.stage}", style=palette.muted)
    if run.session:
        text.append(f" · session {run.session}", style=palette.muted)
    return text


# -- accounts ---------------------------------------------------------------------------


def _account_badges(acc: Account, palette: Palette, text: Text) -> None:
    text.append("  ")
    text.append(status_mark(acc.status, palette))
    if acc.cooldown_seconds:
        text.append(f"  rests {format_duration(acc.cooldown_seconds)}", style=palette.warn)
    if acc.last_error:
        text.append(f" ({acc.last_error})", style=palette.muted)


def account_card(acc: Account, width: int, view: AccountsView, palette: Palette) -> Text:
    text = Text()
    text.append(acc.key, style=f"bold {palette.foreground}")
    _account_badges(acc, palette, text)
    if acc.reading_age_seconds is not None:
        text.append(f"  read {format_duration(acc.reading_age_seconds)} ago", style=palette.muted)
    bar_width = max(12, min(30, width - 40))
    for window in acc.windows:
        text.append("\n    ")
        text.append(f"{window.label:<3} ", style=palette.muted)
        text.append(bar(window.used_percent, bar_width, palette, tick=view.switch_percent))
        color = palette.severity(window.used_percent, view.switch_percent)
        text.append(f" {window.used_percent:3d}%", style=color)
        if window.resets_in_seconds is not None:
            text.append(f"  resets {format_duration(window.resets_in_seconds)}", style=palette.muted)
    if not acc.windows:
        text.append("\n    ")
        text.append("provider usage not read", style=palette.muted)
    text.append("\n    ")
    text.append(f"sent by Firstchair (5h): {acc.calls} calls · {format_tokens(acc.tokens)} tokens",
                style=palette.muted)
    return text


def account_mini(acc: Account, view: AccountsView, palette: Palette, key_width: int) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(f"  {acc.key:<{key_width}}", style=palette.foreground)
    for i, window in enumerate(acc.windows):
        text.append(" · " if i else "  ", style=palette.track)
        text.append(f"{window.label} ", style=palette.muted)
        color = palette.severity(window.used_percent, view.switch_percent)
        text.append(f"{window.used_percent}%", style=color)
    if not acc.windows:
        text.append("  usage not read", style=palette.muted)
    _account_badges(acc, palette, text)
    return text


# -- the dashboard's always-visible monitor -----------------------------------------------


def monitor(snap: Snapshot, version: str, width: int, palette: Palette) -> Text:
    blocks: list[Text] = [summary_line(snap, version, palette), seats_line(snap.seats, snap.seats_checked, palette)]

    work = snap.work
    live = [s for s in work.scores if s.running]
    scores = Text()
    if live:
        for i, score in enumerate(live):
            if i:
                scores.append("\n")
            scores.append(score_card(score, width, palette, only_active=True))
    else:
        finished = len(work.scores)
        scores.append("scores   ", style=palette.muted)
        scores.append("none running", style=palette.foreground)
        if finished:
            failed = sum(1 for s in work.scores if s.status in ("failed", "timeout", "interrupted"))
            scores.append(f" · {finished} on file" + (f", {failed} failed" if failed else ""), style=palette.muted)
    blocks.append(scores)

    running_jobs = [j for j in work.jobs if j.status == "running"]
    workers = Text("workers  ", style=palette.muted)
    if running_jobs:
        workers.append(f"{len(running_jobs)} running", style=palette.accent)
    else:
        workers.append("none running", style=palette.foreground)
    if len(work.jobs) > len(running_jobs):
        workers.append(f" · {len(work.jobs) - len(running_jobs)} finished on file", style=palette.muted)
    for job in running_jobs[:6]:
        workers.append("\n  ")
        workers.append(job_line(job, palette))
    if len(running_jobs) > 6:
        workers.append(f"\n  … {len(running_jobs) - 6} more · press w", style=palette.muted)
    blocks.append(workers)

    view = snap.accounts
    accounts = Text("accounts", style=palette.muted)
    if view.accounts:
        key_width = min(24, max(len(a.key) for a in view.accounts))
        for acc in view.accounts:
            accounts.append("\n")
            accounts.append(account_mini(acc, view, palette, key_width))
    elif view.taken_at:
        accounts.append("  no named sign-ins yet · firstchair auth login PROVIDER NAME", style=palette.muted)
    else:
        accounts.append("  loading…", style=palette.muted)
    blocks.append(accounts)

    for error in (*work.errors, *view.errors):
        blocks.append(Text(f"⚠ {error}", style=palette.warn))

    text = Text()
    for i, block in enumerate(blocks):
        if i:
            text.append("\n" if i == 1 else "\n\n")
        text.append(block)
    return text
