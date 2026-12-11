"""Rich text for the console: bars, score cards, worker rows and account cards.

Every state is spelled out in words next to its color and glyph, so nothing
depends on color alone.
"""

from __future__ import annotations

import time

from rich.text import Text

from ..avatars import AVATARS, Avatar, text_color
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
    "skipped": ("↷", "muted"),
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


def provider_style(name: str, palette: Palette) -> str:
    """A provider's name in its avatar's color, or plain foreground."""
    return text_color(name, dark=palette.dark) or palette.foreground


# -- header -------------------------------------------------------------------------


def seats_line(seats: tuple[Seat, ...], checked: bool, palette: Palette) -> Text:
    text = Text("seats    ", style=palette.muted)
    for i, seat in enumerate(seats):
        if i:
            text.append("   ")
        text.append(seat.provider, style=f"bold {provider_style(seat.provider, palette)}")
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


# -- stage: the banner's avatars in half blocks -------------------------------------

STAGE_COLUMN = 17   # cells per avatar, gap included


def _avatar_cells(av: Avatar, height_px: int) -> list[Text]:
    """One avatar as half-block rows: two pixels per cell, bottom-aligned, lifted if it hovers."""
    pixels = av.pixels()
    blank: list[str | None] = [None] * av.width
    pixels = pixels + [blank] * av.lift
    pixels = [blank] * (height_px - len(pixels)) + pixels
    rows: list[Text] = []
    for y in range(0, height_px, 2):
        top, bottom = pixels[y], pixels[y + 1]
        row = Text()
        for upper, lower in zip(top, bottom, strict=True):
            if upper and lower:
                row.append("▀", style=f"{upper} on {lower}")
            elif upper:
                row.append("▀", style=upper)
            elif lower:
                row.append("▄", style=lower)
            else:
                row.append(" ")
        rows.append(row)
    return rows


def _seat_status(seat: Seat, checked: bool, palette: Palette) -> Text:
    if not seat.installed:
        return Text("missing", style=palette.muted)
    if not checked:
        return Text("on PATH", style=palette.muted)
    if seat.ready:
        return Text(f"{seat.version} ✓", style=palette.ok)
    return Text(f"✗ {seat.contract or 'unverified'}", style=palette.crit)


def stage(seats: tuple[Seat, ...], checked: bool, palette: Palette) -> Text | None:
    """The conductor and every seat that has an avatar, with each seat's state below.

    ``None`` when no seat has an avatar, so the caller falls back to the seats line.
    """
    cast: list[tuple[Avatar, Text, Text]] = [
        (AVATARS["firstchair"], Text("firstchair", style=f"bold {provider_style('firstchair', palette)}"),
         Text("conductor", style=palette.muted)),
    ]
    for seat in seats:
        av = AVATARS.get(seat.provider)
        if av is None:
            continue
        cast.append((av, Text(av.label, style=f"bold {provider_style(seat.provider, palette)}"),
                     _seat_status(seat, checked, palette)))
    if len(cast) == 1:
        return None
    height_px = max(len(av.rows) + av.lift for av, _, _ in cast)
    height_px += height_px % 2
    columns = [_avatar_cells(av, height_px) for av, _, _ in cast]

    def cell(text: Text) -> Text:
        out = text.copy()
        out.truncate(STAGE_COLUMN - 1)
        pad = STAGE_COLUMN - out.cell_len
        return Text(" " * (pad // 2)) + out + Text(" " * (pad - pad // 2))

    lines: list[Text] = []
    for r in range(height_px // 2):
        line = Text()
        for (av, _, _), col in zip(cast, columns, strict=True):
            pad = STAGE_COLUMN - av.width
            line.append(" " * (pad // 2)).append(col[r]).append(" " * (pad - pad // 2))
        lines.append(line)
    lines.append(Text("▔" * (STAGE_COLUMN * len(cast)), style=palette.track))
    lines.append(Text().join(cell(name) for _, name, _ in cast))
    lines.append(Text().join(cell(state) for _, _, state in cast))
    return Text("\n").join(lines)


# -- scores -------------------------------------------------------------------------


def part_line(part: Part, palette: Palette, *, indent: str = "    ") -> Text:
    text = Text(indent)
    text.append(status_mark(part.status, palette, pad=True))
    text.append(f"  {part.name}", style=palette.foreground)
    text.append("  ")
    if part.seat not in (part.provider, "auto"):
        text.append(f"{part.seat}→", style=palette.muted)
    text.append(part.provider, style=provider_style(part.provider, palette))
    text.append(f" · {part.mode}", style=palette.muted)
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
    text.append("  ")
    text.append(job.provider, style=provider_style(job.provider, palette))
    text.append(f" · {job.mode} · {job.project}", style=palette.muted)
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
    pattern = f"{run.pattern} · " if run.pattern not in (None, "review") else ""
    text.append(f"  {run.project} · {pattern}stage {run.stage}", style=palette.muted)
    if run.session:
        text.append(f" · session {run.session}", style=palette.muted)
    return text


# -- accounts ---------------------------------------------------------------------------


def _account_badges(acc: Account, palette: Palette, text: Text, *, grouped: bool = False) -> None:
    if acc.active:
        text.append("  active" if grouped else "  ● active", style=f"bold {palette.accent}")
    text.append("  ")
    text.append(status_mark(acc.status, palette))
    if acc.cooldown_seconds:
        text.append(f"  rests {format_duration(acc.cooldown_seconds)}", style=palette.warn)
    if acc.last_error:
        text.append(f" ({acc.last_error})", style=palette.muted)


def _account_key(
    acc: Account,
    palette: Palette,
    *,
    bold: bool = False,
    width: int = 0,
    grouped: bool = False,
) -> Text:
    """``provider:profile`` (or indented ``profile`` when grouped under a provider header)."""
    provider, sep, profile = acc.key.partition(":")
    weight = "bold " if bold else ""
    if grouped:
        text = Text("● " if acc.active else "  ", style=palette.accent)
        display_profile = profile if sep else provider
        name_style = weight + (palette.accent if acc.active else palette.foreground)
        text.append(display_profile, style=name_style)
        if acc.label and acc.label != display_profile:
            text.append(f" ({acc.label})", style=palette.muted)
    else:
        text = Text(provider, style=weight + provider_style(provider, palette))
        if sep:
            text.append(sep + profile, style=weight + palette.foreground)
    if width > text.cell_len:
        text.append(" " * (width - text.cell_len))
    return text


def account_group_header(
    provider: str,
    accounts: list[Account],
    palette: Palette,
    *,
    can_switch: bool = False,
) -> Text:
    """Category banner separating accounts of one provider from every other."""
    count = len(accounts)
    unit = "account" if count == 1 else "accounts"
    ready = sum(1 for a in accounts if a.status == "ready")
    active = next((a for a in accounts if a.active), None)
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(f"━━ {provider.upper()} ", style=f"bold {provider_style(provider, palette)}")
    text.append(f"({count} {unit} · {ready} ready", style=palette.muted)
    if active is not None:
        text.append(" · active: ", style=palette.muted)
        text.append(active.profile or active.key, style=f"bold {palette.accent}")
    switchable = any(a.switchable for a in accounts)
    if can_switch and switchable and count > 1:
        text.append(" · click/Enter/s to switch", style=palette.ok)
    elif not switchable:
        text.append(" · fixed in console", style=palette.muted)
    text.append(") ", style=palette.muted)
    text.append("━" * 16, style=palette.track)
    return text


def account_card(
    acc: Account,
    width: int,
    view: AccountsView,
    palette: Palette,
    *,
    grouped: bool = False,
) -> Text:
    text = Text()
    text.append(_account_key(acc, palette, bold=True, grouped=grouped))
    _account_badges(acc, palette, text, grouped=grouped)
    if grouped and acc.profile and not acc.switchable:
        text.append("  fixed", style=palette.muted)
    if acc.reading_age_seconds is not None:
        text.append(f"  read {format_duration(acc.reading_age_seconds)} ago", style=palette.muted)
    bar_width = max(12, min(30, width - 40))
    label_width = max((len(window.label) for window in acc.windows), default=3)
    for window in acc.windows:
        text.append("\n    ")
        text.append(f"{window.label:<{label_width}} ", style=palette.muted)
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
    text.append("● " if acc.active else "  ", style=palette.accent)
    text.append(_account_key(acc, palette, width=key_width))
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


def monitor(snap: Snapshot, version: str, width: int, palette: Palette, *, show_stage: bool = False) -> Text:
    lineup = stage(snap.seats, snap.seats_checked, palette) if show_stage else None
    if lineup is not None and max(line.cell_len for line in lineup.split()) > width:
        lineup = None
    blocks: list[Text] = [
        summary_line(snap, version, palette),
        lineup if lineup is not None else seats_line(snap.seats, snap.seats_checked, palette),
    ]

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


SETUP_STEPS = {
    "install": "install it",
    "update": "this version is not supported",
    "check": "press c to check",
    "sign-in": "press l to sign in",
    "test": "press t for a test prompt",
    "ready": "ready",
}


def setup_line(status: object, in_team: bool, palette: Palette) -> Text:
    """One provider in the setup view: team mark, name, version, sign-in, test, next step."""
    from .control import SetupStatus

    assert isinstance(status, SetupStatus)
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append("◆ " if in_team else "◇ ", style=palette.accent if in_team else palette.muted)
    text.append(f"{AVATARS[status.provider].label if status.provider in AVATARS else status.provider:<12}",
                style=provider_style(status.provider, palette))

    def mark(ok: bool | None, label: str) -> None:
        symbol, style = ("✓", palette.ok) if ok else ("·", palette.muted) if ok is None else ("✗", palette.crit)
        text.append(f"  {symbol} {label}", style=style)

    mark(status.installed if status.contract is not None else None, "installed")
    if status.installed:
        version = status.version or "?"
        mark(status.supported if status.contract is not None else None, f"v{version}")
        mark(status.signed_in, "signed in")
        mark(None if status.test is None else status.test == "ok", "tested")
    step = status.next_step
    text.append(f"   {SETUP_STEPS[step]}", style=palette.ok if step == "ready" else palette.warn)
    if status.detail:
        text.append(f" · {status.detail}", style=palette.muted)
    return text


# -- the auto-switch screen (cswap's dashboard, for Codex, Grok and Copilot) -------------


def _clock(moment: float) -> str:
    return time.strftime("%H:%M", time.localtime(moment))


def _pct(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def switch_header(provider: str, block: dict, settings: dict, width: int, palette: Palette, now: float) -> Text:
    """One provider's active account with a bar per usage window, cswap-style."""
    from ..switcher import HOT_RELOAD, window_label

    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(f"{provider:<8}", style=f"bold {provider_style(provider, palette)}")
    if block.get("error"):
        return text.append(f"⚠ {block['error']}", style=palette.warn)
    accounts = [a for a in block.get("accounts") or [] if isinstance(a, dict)]
    active_name = block.get("active")
    if not accounts:
        return text.append(str(block.get("decision") or "no named sign-ins"), style=palette.muted)
    active = next((a for a in accounts if a.get("profile") == active_name), None)
    text.append(str(active_name or "default (no profile)"), style=palette.foreground)
    text.append("  ● active" if active is not None else "", style=palette.accent)
    running = block.get("running")
    if isinstance(running, int) and running:
        moves = "move with a switch" if provider in HOT_RELOAD else "keep their account until they end"
        text.append(f"  · {running} open session{'s' if running != 1 else ''} ({moves})", style=palette.muted)
    threshold = float(settings.get("threshold", 70))
    active_windows = [w for w in (active or {}).get("windows") or [] if isinstance(w, list) and len(w) in (3, 4)]
    labels = [
        window_label(w[1] if isinstance(w[1], int) else None, w[3] if len(w) == 4 and isinstance(w[3], str) else None)
        for w in active_windows
    ]
    label_width = max((len(lbl) for lbl in labels), default=3)
    bar_width = max(10, min(40, width - 45 - label_width))
    for window, label in zip(active_windows, labels, strict=True):
        used = _pct(window[0])
        resets_at = window[2]
        text.append(f"\n         {label:>{label_width}} ", style=palette.muted)
        text.append(bar(used, bar_width, palette, tick=threshold))
        text.append(f" {used if used is not None else '?':>3}%", style=palette.severity(used, threshold))
        if isinstance(resets_at, (int, float)) and resets_at > now:
            text.append(f"  resets {format_duration(resets_at - now)} · {_clock(resets_at)}", style=palette.muted)
    if active is not None and not active_windows:
        text.append("\n         usage not read yet", style=palette.muted)
    return text


def switch_mode_line(settings: dict, pid: int | None, palette: Palette) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    live = bool(settings.get("live"))
    text.append(" LIVE " if live else " DRY-RUN ", style=f"bold {palette.accent if live else palette.warn} reverse")
    text.append("  auto-switch", style=palette.foreground)
    text.append(f" · threshold {settings.get('threshold')}% · poll every {settings.get('poll_seconds')}s · ",
                style=palette.muted)
    text.append(f"strategy {settings.get('strategy')}", style=palette.accent)
    text.append(f" (margin {settings.get('margin')}%, dwell {int(settings.get('dwell_seconds', 0)) // 60}m)",
                style=palette.muted)
    text.append("  ·  ")
    if pid:
        text.append(f"engine running (PID {pid})", style=palette.ok)
    else:
        text.append("engine stopped · g starts it", style=palette.crit)
        text.append(" · s manual switch", style=palette.muted)
    return text


def balance_table(provider: str, block: dict, settings: dict, palette: Palette, now: float) -> Text:
    """Every account of a provider with its score and why it can't take over."""
    from ..switcher import window_label

    text = Text(no_wrap=True, overflow="ellipsis")
    accounts = [a for a in block.get("accounts") or [] if isinstance(a, dict)]
    if not accounts:
        return text
    active = next((a for a in accounts if a.get("profile") == block.get("active")), None)
    margin = int(settings.get("margin", 25))
    text.append(f"{provider} balance (score = weighted quota/h left ×1000)", style=palette.muted)
    if active is not None and isinstance(active.get("score"), (int, float)) and settings.get("strategy") == "balance":
        text.append(f"  moves at ≥ {active['score'] * (1 + margin / 100):.1f}", style=palette.muted)
    name_width = min(24, max(len(str(a.get("profile"))) for a in accounts))
    for account in accounts:
        is_active = account is active
        text.append("\n ")
        text.append("●" if is_active else " ", style=palette.accent)
        text.append(f"{account.get('profile')!s:<{name_width}}",
                    style=f"bold {palette.accent}" if is_active else palette.foreground)
        text.append(f"  w{account.get('weight', 1)}", style=palette.muted)
        value = account.get("score")
        text.append("  score ", style=palette.muted)
        text.append(f"{value:6.1f}" if isinstance(value, (int, float)) else "     -", style=palette.foreground)
        windows = [w for w in account.get("windows") or [] if isinstance(w, list) and len(w) in (3, 4)]
        if windows:
            tight = max(windows, key=lambda w: _pct(w[0]) or 0)
            left = f"/{format_duration(tight[2] - now)}" if isinstance(tight[2], (int, float)) and tight[2] > now else ""
            pool = tight[3] if len(tight) == 4 and isinstance(tight[3], str) else None
            label = window_label(tight[1] if isinstance(tight[1], int) else None, pool)
            text.append(f"  [{label} {_pct(tight[0])}%{left}]", style=palette.muted)
        flag = account.get("flag")
        if flag:
            text.append(f"  {flag}", style=palette.crit if str(flag).startswith(("over", "refused")) else palette.warn)
        observed = account.get("observed_at")
        if isinstance(observed, (int, float)) and now - observed > 900:
            text.append(f"  read {format_ago(observed, now)}", style=palette.muted)
    return text


def activity_block(provider: str, data: dict, palette: Palette, now: float) -> Text:
    """Tokens and prompts this computer sent through each account, and the newest prompts."""
    text = Text(no_wrap=True, overflow="ellipsis")
    if not isinstance(data, dict):
        return text
    hour, today, last = data.get("hour") or {}, data.get("today") or {}, data.get("last") or []
    if not today and not last:
        return text
    tokens = provider != "grok"  # Grok's logs hold prompts, not token counts.
    text.append(f"{provider} on this computer   " + ("sent      recv  " if tokens else "") + "prompts",
                style=palette.muted)
    for label, rows in (("last hour", hour), ("today", today)):
        for i, (profile, counts) in enumerate(sorted(rows.items(), key=lambda kv: -kv[1][0] - kv[1][2])):
            text.append(f"\n  {label if i == 0 else '':<10}", style=palette.muted)
            text.append(f"{profile:<14.14}", style=palette.foreground)
            if tokens:
                text.append(f"{format_tokens(counts[0]):>8}  {format_tokens(counts[1]):>8}", style=palette.foreground)
            text.append(f"{counts[2]:>7}", style=palette.foreground)
    if last:
        text.append("\n  last prompts", style=palette.muted)
        for group in last[:4]:
            if not isinstance(group, dict) or not isinstance(group.get("at"), (int, float)):
                continue
            text.append(f"\n   {_clock(group['at'])} ", style=palette.muted)
            text.append(f"{group.get('profile')!s:<14.14} ", style=palette.foreground)
            text.append(f"{group.get('model') or '-'!s:<14.14}", style=palette.muted)
            if tokens:
                text.append(f" {group.get('calls', 0):>3} calls  sent {format_tokens(group.get('sent') or 0):>7}"
                            f"  recv {format_tokens(group.get('recv') or 0):>7}", style=palette.foreground)
    return text


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def switch_panel(view: dict, width: int, palette: Palette) -> Text:
    """The top of the Switch screen: providers, mode, balance, activity."""
    state, settings = _as_dict(view.get("state")), _as_dict(view.get("settings"))
    now = time.time()
    # state.json is the engine's file; an entry that is not an object reads as not read yet.
    providers = {key: value for key, value in _as_dict(state.get("providers")).items() if isinstance(value, dict)}
    activity = {key: value for key, value in _as_dict(state.get("activity")).items() if isinstance(value, dict)}
    watched = [p for p in settings.get("providers", ()) if isinstance(p, str)]
    blocks: list[Text] = []
    for provider in watched:
        blocks.append(switch_header(provider, providers.get(provider) or {"decision": "not read yet"},
                                    settings, width, palette, now))
    blocks.append(switch_mode_line(settings, view.get("pid"), palette))
    at = state.get("at")
    if isinstance(at, (int, float)):
        stale = view.get("pid") and now - at > float(settings.get("poll_seconds", 60)) * 3 + 60
        blocks[-1].append(f"  · last poll {format_ago(at, now)}", style=palette.warn if stale else palette.muted)
    for provider in watched:
        table = balance_table(provider, providers.get(provider) or {}, settings, palette, now)
        if table.plain:
            blocks.append(table)
    for provider in watched:
        block = activity_block(provider, activity.get(provider) or {}, palette, now)
        if block.plain:
            blocks.append(block)
    blocks.append(Text("claude   switched by cswap (run cswap to watch it)", style=palette.muted))
    text = Text()
    for i, block in enumerate(blocks):
        if i:
            text.append("\n\n")
        text.append(block)
    return text


EVENT_STYLE = {"switch": "accent", "would": "warn", "error": "crit", "start": "ok", "stop": "crit", "hold": "warn"}


def event_line(event: dict, palette: Palette) -> Text:
    text = Text()
    kind = str(event.get("kind"))
    at = event.get("at")
    if kind in ("start", "stop"):
        return text.append(f"— {event.get('text')} —", style=getattr(palette, EVENT_STYLE[kind]))
    text.append(time.strftime("%H:%M:%S", time.localtime(at)) if isinstance(at, (int, float)) else "--:--:--",
                style=palette.muted)
    text.append("  ")
    if event.get("provider"):
        text.append(f"{event['provider']}: ", style=provider_style(str(event["provider"]), palette))
    style = EVENT_STYLE.get(kind)
    text.append(str(event.get("text", "")), style=getattr(palette, style) if style else palette.foreground)
    return text
