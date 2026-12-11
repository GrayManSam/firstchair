"""The Firstchair console: a live dashboard for scores, workers and accounts.

Layout follows claude-swap's dashboard: an always-visible monitor on top and
a nested action menu below, with full-screen live views one key away. Every
blocking read and action runs in a thread worker, so the screen never waits
on Git, a lock file or ``cswap``.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.reactive import reactive
from textual.screen import Screen
from textual.containers import VerticalScroll
from textual.widgets import Footer, ListItem, ListView, RichLog, Static
from textual.worker import WorkerState

from .. import __version__
from . import control, engine, render
from .modals import CSS as MODAL_CSS
from .modals import ConfirmModal, NumberModal, ScoreForm, ScoreRequest, TextModal, WorkerForm, WorkerRequest
from .theme import DARK, LIGHT, Palette

# Below this many rows the dashboard keeps the one-line seats summary
# instead of the avatar stage, so the menu still fits.
STAGE_MIN_HEIGHT = 34

CSS = MODAL_CSS + """
Screen { background: $background; }

#monitor {
    height: auto;
    max-height: 70%;
    padding: 1 3;
    background: $background;
    border-bottom: solid $panel;
    overflow-y: auto;
}

#menu-title, #list-title {
    height: 1;
    margin-top: 1;
    padding: 0 3;
    color: $secondary;
}

#menu, #items {
    background: $background;
    padding: 1 2 0 1;
    scrollbar-size-vertical: 1;
}

#menu:focus, #items:focus { background-tint: $foreground 0%; }

#menu ListItem, #items ListItem {
    background: transparent;
    padding: 0 1;
    border-left: thick $background;
}

#items ListItem { margin-bottom: 1; }
#items ListItem.group-header { margin-top: 1; margin-bottom: 0; }
WorkersScreen #items ListItem, RunsScreen #items ListItem { margin-bottom: 0; }

#menu ListItem.-highlight, #menu:focus ListItem.-highlight,
#items ListItem.-highlight, #items:focus ListItem.-highlight {
    color: $foreground;
    background: $surface;
    text-style: none;
    border-left: thick $primary;
}

#items ListItem.flash { background: $panel; }

ListItem Static.muted { color: $secondary; }

#switch-top {
    height: auto;
    max-height: 62%;
    padding: 1 3;
    border-bottom: solid $panel;
}
#switch-log {
    background: $background;
    padding: 0 2;
    scrollbar-size-vertical: 1;
}
"""

HELP = """\
Everywhere
  ↑ ↓ or j k     move
  enter          choose
  esc            back
  ?              this list
  f              read everything again now
  ctrl+t         dark or light theme (remembered)
  q / ctrl+c     quit (from the dashboard, q; ctrl+c anywhere)

  Run fchair --no-mouse (or set FIRSTCHAIR_CONSOLE_MOUSE=0) to leave the
  mouse to tmux or another multiplexer.

Dashboard
  s  scores      w  workers      a  accounts
  n  start a score               d  dispatch a worker
  p  set up providers

Set up providers
  enter  the next step for the highlighted provider
  c      check it again (version and sign-in; no prompt is sent)
  C      check all five
  l      sign in (the provider's own sign-in takes over the terminal)
  t      send one tiny test prompt (asks first; uses a little quota)
  space  add it to, or take it out of, your default team for new scores

Scores
  enter  the conductor's output (for a score the console started)
  c      cancel a running score (asks first)
  r      resume a score whose conductor is gone (console-started scores)

Workers
  enter  the worker's reply, or its output while it runs

Auto-switch (u): switch engine for Codex, Grok, Copilot and Antigravity
  l  go live / back to dry-run (live asks first)
  t  switch threshold      b  balance or threshold-only strategy
  g  start or stop the engine (it keeps running after the console closes)
  s  open Accounts to switch manually (when the engine is stopped)
  f  poll now
  Grok sessions already open move to the new account on their next
  request. Codex, Copilot and Antigravity sessions finish on the old one,
  never interrupted; new sessions use the new one.

Accounts
  ↑ ↓ / click    choose an account within its provider group
  enter / s      switch active account (when auto-switch engine is stopped)
  x              clear the highlighted account's cooldown
  r              read usage again (each provider's own usage screen; no prompt is sent)

The console reads the same records as conduct status, delegate list and
auth usage. Work it starts runs as a normal firstchair process in the
background and keeps going after the console closes. Its output and the
replies of workers it dispatched stay in ~/.local/state/firstchair/console/,
readable only by you.
"""

MenuEntries = list[tuple[str, str]]  # (label, action id)
BACK = ("← back", "back")
FLASH_S = 1.5


def _score_key(score: engine.Score) -> str:
    return f"{score.project}/{score.name}"


class MenuItem(ListItem):
    def __init__(self, label: str, action_id: str) -> None:
        body = Static(label, markup=False)
        if action_id == "back":
            body.add_class("muted")
        super().__init__(body)
        self.action_id = action_id


class Row(ListItem):
    """One live row: a key (score, job or account), its text and a state signature."""

    def __init__(self, key: str, text: Text, state: str = "", *, disabled: bool = False) -> None:
        super().__init__(Static(text), disabled=disabled)
        self.key = key
        self.state = state
        if disabled:
            self.add_class("group-header")

    def update(self, text: Text) -> None:
        # A rebuild can clear the row while an older update is still queued.
        matches = list(self.query(Static))
        if matches:
            matches[0].update(text)


class Monitor(Static):
    def on_mount(self) -> None:
        self.watch(self.app, "generation", lambda _g: self.refresh(layout=True))
        self.watch(self.app, "theme", lambda _t: self.refresh(layout=True))

    def render(self) -> Text:
        app: FirstchairConsole = self.app  # type: ignore[assignment]
        return render.monitor(
            app.snap, __version__, (self.size.width or 80) - 2, app.palette,
            show_stage=app.size.height >= STAGE_MIN_HEIGHT,
        )


class DashboardScreen(Screen):
    BINDINGS = [
        Binding("s", "app.open('scores')", "Scores"),
        Binding("w", "app.open('workers')", "Workers"),
        Binding("a", "app.open('accounts')", "Accounts"),
        Binding("u", "app.open('switch')", "Auto-switch"),
        Binding("n", "app.start_score", "New score"),
        Binding("d", "app.dispatch_worker", "Dispatch"),
        Binding("p", "app.open('setup')", "Set up"),
        Binding("question_mark", "app.help", "Help"),
        Binding("escape,left", "menu_back", "Back", show=False),
        Binding("q", "app.quit", "Quit"),
        Binding("j", "cursor('down')", show=False),
        Binding("k", "cursor('up')", show=False),
    ]

    app: "FirstchairConsole"

    def __init__(self) -> None:
        super().__init__()
        self._stack: list[tuple[str, MenuEntries]] = []

    def compose(self) -> ComposeResult:
        yield Monitor(id="monitor")
        yield Static("", id="menu-title")
        yield ListView(id="menu")
        yield Footer()

    async def on_mount(self) -> None:
        self.query_one("#menu", ListView).focus()
        await self._push("menu", self._root())

    def _root(self) -> MenuEntries:
        return [
            ("Watch scores", "scores"),
            ("Watch workers", "workers"),
            ("Accounts and usage", "accounts"),
            ("Auto-switch: Codex, Grok, Copilot, Agy (live log)", "switch"),
            ("Run history", "runs"),
            ("Start a score…", "start-score"),
            ("Dispatch a worker…", "dispatch"),
            ("Cancel a running score…", "cancel-menu"),
            ("Clear an account cooldown…", "cooldown-menu"),
            ("Refresh usage (no prompt sent)", "refresh"),
            ("Set up providers: install, sign in, test, pick a team…", "setup"),
            ("Check providers (doctor)", "doctor"),
            ("Theme…", "theme-menu"),
            ("Keys and help", "help"),
            ("Quit", "quit"),
        ]

    def _cancel_entries(self) -> MenuEntries:
        entries = [(f"{s.name}  {s.project} · {s.done}/{len(s.parts)} parts", f"cancel:{_score_key(s)}")
                   for s in self.app.snap.work.scores if s.running]
        return entries + [BACK] if entries else [("no score is running", "back")]

    def _cooldown_entries(self) -> MenuEntries:
        cooling = [a for a in self.app.snap.accounts.accounts if a.cooldown_seconds]
        if not cooling:
            return [("no account is resting", "back")]
        return [(f"{a.key}  rests {engine.format_duration(a.cooldown_seconds)}", f"cooldown:{a.key}")
                for a in cooling] + [BACK]

    def _theme_entries(self) -> MenuEntries:
        current = self.app.theme
        return [(f"{'●' if current == t.name else ' '} {label}", f"theme:{t.name}")
                for label, t in (("dark", DARK), ("light", LIGHT))] + [BACK]

    async def _push(self, title: str, entries: MenuEntries) -> None:
        self._stack.append((title, entries))
        await self._draw_menu()

    async def _pop(self) -> None:
        if len(self._stack) > 1:
            self._stack.pop()
            await self._draw_menu()

    async def _draw_menu(self) -> None:
        _title, entries = self._stack[-1]
        self.query_one("#menu-title", Static).update(" › ".join(t for t, _ in self._stack))
        menu = self.query_one("#menu", ListView)
        await menu.clear()
        await menu.extend(MenuItem(label, action) for label, action in entries)
        menu.index = 0

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, MenuItem):
            await self._dispatch(event.item.action_id)

    async def _dispatch(self, action: str) -> None:
        app = self.app
        simple: dict[str, Callable[[], object]] = {
            "scores": partial(app.action_open, "scores"),
            "workers": partial(app.action_open, "workers"),
            "accounts": partial(app.action_open, "accounts"),
            "switch": partial(app.action_open, "switch"),
            "runs": partial(app.action_open, "runs"),
            "setup": partial(app.action_open, "setup"),
            "start-score": app.action_start_score,
            "dispatch": app.action_dispatch_worker,
            "refresh": app.action_refresh_usage,
            "doctor": app.check_seats,
            "help": app.action_help,
            "quit": app.exit,
        }
        if action == "back":
            await self._pop()
        elif action == "cancel-menu":
            await self._push("cancel score", self._cancel_entries())
        elif action.startswith("cancel:"):
            key = action.split(":", 1)[1]
            score = next((s for s in app.snap.work.scores if _score_key(s) == key), None)
            await self._pop()
            if score is not None:
                app.confirm_cancel(score)
        elif action == "cooldown-menu":
            await self._push("clear cooldown", self._cooldown_entries())
        elif action.startswith("cooldown:"):
            app.clear_cooldown(action.split(":", 1)[1])
            await self._pop()
        elif action == "theme-menu":
            await self._push("theme", self._theme_entries())
        elif action.startswith("theme:"):
            app.set_theme(action.split(":", 1)[1])
            await self._pop()
        else:
            simple[action]()

    async def action_menu_back(self) -> None:
        await self._pop()

    def action_cursor(self, direction: str) -> None:
        menu = self.query_one("#menu", ListView)
        menu.action_cursor_down() if direction == "down" else menu.action_cursor_up()


class LiveList(Screen):
    """A full-screen list that rebuilds from every snapshot and keeps the cursor.

    A row whose state signature changes (a part finishing, an account
    tipping over its switch point) flashes for a moment.
    """

    TITLE_TEXT = ""
    EMPTY_TEXT = "nothing yet"
    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("question_mark", "app.help", "Help"),
        Binding("j", "cursor('down')", show=False),
        Binding("k", "cursor('up')", show=False),
    ]

    app: "FirstchairConsole"

    def __init__(self) -> None:
        super().__init__()
        self._keys: list[str] = []

    def compose(self) -> ComposeResult:
        yield Static(self.TITLE_TEXT, id="list-title")
        yield ListView(id="items")
        yield Footer()

    def on_mount(self) -> None:
        self._rebuilding = False
        self._rebuild_pending = False
        self.query_one("#items", ListView).focus()
        self.watch(self.app, "generation", self._rebuild)
        self.watch(self.app, "theme", self._rebuild)

    def title_text(self) -> str:
        return self.TITLE_TEXT

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        """(key, text, state signature) for every row."""
        raise NotImplementedError

    async def _rebuild(self, _value: object = None) -> None:
        # Setup checks finish close together. Overlapping rebuilds clear a row
        # that the earlier one is still updating.
        if self._rebuilding:
            self._rebuild_pending = True
            return
        self._rebuilding = True
        try:
            while True:
                self._rebuild_pending = False
                await self._rebuild_once()
                if not self._rebuild_pending:
                    break
        finally:
            self._rebuilding = False

    async def _rebuild_once(self) -> None:
        self.query_one("#list-title", Static).update(self.title_text())
        listview = self.query_one("#items", ListView)
        rows = self.rows((self.size.width or 80) - 6, self.app.palette)
        if not rows:
            rows = [("", Text(self.EMPTY_TEXT, style=self.app.palette.muted), "")]
        keys = [key for key, _, _ in rows]
        if keys == self._keys:
            for item, (_key, text, state) in zip(listview.query(Row), rows):
                item.update(text)
                if state != item.state:
                    item.state = state
                    self._flash(item)
            return
        previous = self.highlighted()
        await listview.clear()
        await listview.extend(
            Row(key, text, state, disabled=key.startswith("__group__:"))
            for key, text, state in rows
        )
        self._keys = keys
        if previous in keys and not previous.startswith("__group__:"):
            listview.index = keys.index(previous)
        else:
            listview.index = next(
                (i for i, key in enumerate(keys) if not key.startswith("__group__:")),
                0,
            )

    def _flash(self, item: Row) -> None:
        if not item.has_class("flash"):
            item.add_class("flash")
            self.set_timer(FLASH_S, partial(item.remove_class, "flash"))

    def highlighted(self) -> str | None:
        item = self.query_one("#items", ListView).highlighted_child
        if isinstance(item, Row) and item.key and not item.disabled:
            return item.key
        return None

    def action_cursor(self, direction: str) -> None:
        items = self.query_one("#items", ListView)
        items.action_cursor_down() if direction == "down" else items.action_cursor_up()


class ScoresScreen(LiveList):
    TITLE_TEXT = "scores · running first · enter output · c cancel · r resume · n new"
    EMPTY_TEXT = "No scores on file. Press n to start one, or run firstchair conduct run --lead claude …"
    BINDINGS = [
        *LiveList.BINDINGS,
        Binding("enter", "output", "Output", priority=True),
        Binding("c", "cancel", "Cancel score"),
        Binding("r", "resume", "Resume"),
        Binding("n", "app.start_score", "New score"),
    ]

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        return [
            (_score_key(s), render.score_card(s, width, palette),
             s.status + "|" + ",".join(p.status for p in s.parts))
            for s in self.app.snap.work.scores
        ]

    def _score(self) -> engine.Score | None:
        key = self.highlighted()
        return next((s for s in self.app.snap.work.scores if _score_key(s) == key), None)

    def action_cancel(self) -> None:
        if (score := self._score()) is not None:
            self.app.confirm_cancel(score)

    def action_resume(self) -> None:
        if (score := self._score()) is not None:
            self.app.confirm_resume(score)

    def action_output(self) -> None:
        if (score := self._score()) is not None:
            self.app.show_output(score.root, score.name, f"score {score.name}")


class WorkersScreen(LiveList):
    TITLE_TEXT = "delegate workers · running first · enter reply · d dispatch"
    EMPTY_TEXT = "No delegate jobs on file. Press d to dispatch one."
    BINDINGS = [
        *LiveList.BINDINGS,
        Binding("enter", "reply", "Reply", priority=True),
        Binding("d", "app.dispatch_worker", "Dispatch"),
    ]

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        return [(f"{j.project}/{j.name}", render.job_line(j, palette), j.status) for j in self.app.snap.work.jobs]

    def action_reply(self) -> None:
        key = self.highlighted()
        job = next((j for j in self.app.snap.work.jobs if f"{j.project}/{j.name}" == key), None)
        if job is not None:
            self.app.show_reply(job)


class RunsScreen(LiveList):
    TITLE_TEXT = "plan → review → synthesize runs"
    EMPTY_TEXT = "No runs on file. Start one with firstchair run --provider …"

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        return [(f"{r.project}/{r.run_id}", render.run_line(r, palette), r.status) for r in self.app.snap.work.runs]


class AccountsScreen(LiveList):
    TITLE_TEXT = "accounts · grouped by provider · click/enter/s switch · x clear cooldown · r refresh usage"
    EMPTY_TEXT = "No accounts yet. Add one with firstchair auth login PROVIDER NAME, or cswap add."
    BINDINGS = [
        *LiveList.BINDINGS,
        Binding("enter", "switch_account", "Switch", priority=True),
        Binding("s", "switch_account", "Switch"),
        Binding("x", "clear", "Clear cooldown"),
        Binding("r", "app.refresh_usage", "Refresh usage"),
    ]

    def title_text(self) -> str:
        pid = self.app.snap.accounts.engine_pid
        if pid:
            return f"accounts · grouped by provider · engine running (PID {pid}) · non-claude auto · x clear · r refresh"
        return self.TITLE_TEXT

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        view = self.app.snap.accounts
        groups: dict[str, list[engine.Account]] = {}
        for acc in view.accounts:
            groups.setdefault(acc.provider, []).append(acc)
        order = [p for p in engine.PROVIDER_ORDER if p in groups] + [
            p for p in groups if p not in engine.PROVIDER_ORDER
        ]
        out: list[tuple[str, Text, str]] = []
        for provider in order:
            members = groups[provider]
            can_switch = view.engine_pid is None or provider == "claude"
            active = next((a.profile for a in members if a.active), "")
            out.append((
                f"__group__:{provider}",
                render.account_group_header(provider, members, palette, can_switch=can_switch),
                f"{len(members)}:{active}:{'manual' if can_switch else 'auto'}",
            ))
            for acc in members:
                state = f"{acc.status}:{'active' if acc.active else ''}"
                out.append((acc.key, render.account_card(acc, width, view, palette, grouped=True), state))
        return out

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, Row) and event.item.key and not event.item.disabled:
            self._switch_key(event.item.key)

    def action_switch_account(self) -> None:
        if key := self.highlighted():
            self._switch_key(key)

    def _switch_key(self, key: str) -> None:
        view = self.app.snap.accounts
        acc = next((a for a in view.accounts if a.key == key), None)
        if acc is None:
            return
        if view.engine_pid is not None and acc.provider != "claude":
            self.app.notify(
                f"Stop the auto-switch engine (PID {view.engine_pid}) before switching manually",
                severity="warning",
                title="Auto-switch active",
            )
            return
        if not acc.switchable:
            self.app.notify(f"{acc.key} cannot be switched here", severity="warning")
            return
        if acc.active:
            self.app.notify(f"{acc.key} is already active")
            return
        self.app.switch_account(acc.provider, acc.profile)

    def action_clear(self) -> None:
        if key := self.highlighted():
            self.app.clear_cooldown(key)


class SetupScreen(LiveList):
    """Every provider's setup, one row each, with the next step to take."""

    TITLE_TEXT = ("set up providers · enter next step · l sign in · t test · c check · C check all"
                  " · space team")
    BINDINGS = [
        *LiveList.BINDINGS,
        Binding("enter", "next_step", "Next step", priority=True),
        Binding("l", "sign_in", "Sign in"),
        Binding("t", "test", "Test"),
        Binding("c", "check", "Check"),
        Binding("C", "check_all", "Check all"),
        Binding("space", "toggle_team", "Team"),
    ]

    def on_mount(self) -> None:
        super().on_mount()
        if not any(status.contract is not None for status in self.app.setup.values()):
            self.app.check_setup_all()

    def rows(self, width: int, palette: Palette) -> list[tuple[str, Text, str]]:
        app = self.app
        rows = [
            (name, render.setup_line(status, name in app.team, palette),
             f"{status.next_step}|{name in app.team}|{status.detail}")
            for name, status in app.setup.items()
        ]
        solo = len(app.team) == 1
        note = Text(
            f"team for new scores: {', '.join(sorted(app.team)) if len(app.team) < 5 else 'all five'}"
            + (" · a lead on its own reviews its own work, and those reviews are not counted as verdicts"
               if solo else ""),
            style=palette.muted,
        )
        return [*rows, ("", note, ",".join(sorted(app.team)))]

    def action_next_step(self) -> None:
        name = self.highlighted()
        if not name:
            return
        step = self.app.setup[name].next_step
        if step == "install":
            self.app.notify(f"Install {name} from {control.INSTALL_HINTS[name]}, then press c.", timeout=10)
        elif step == "update":
            self.app.notify(f"Firstchair does not support this {name} version. Update or change it, then press c.",
                            severity="warning", timeout=10)
        elif step == "sign-in":
            self.app.sign_in(name)
        elif step == "test":
            self.app.confirm_test(name)
        elif step == "check":
            self.app.check_setup(name)
        else:
            self.app.notify(f"{name} is ready. Press t to test it again.")

    def action_sign_in(self) -> None:
        if name := self.highlighted():
            self.app.sign_in(name)

    def action_test(self) -> None:
        if name := self.highlighted():
            self.app.confirm_test(name)

    def action_check(self) -> None:
        if name := self.highlighted():
            self.app.check_setup(name)

    def action_check_all(self) -> None:
        self.app.check_setup_all()

    def action_toggle_team(self) -> None:
        if name := self.highlighted():
            self.app.toggle_team(name)


class SwitchScreen(Screen):
    """The auto-switch engine, live: providers and scores on top, its decision log below.

    Reads only the engine's files (state.json, events.jsonl), every second, so
    watching never probes a provider. The engine itself runs apart and keeps
    going after the console closes.
    """

    BINDINGS = [
        Binding("l", "toggle_live", "Go live / dry-run"),
        Binding("t", "threshold", "Threshold"),
        Binding("b", "strategy", "Strategy"),
        Binding("g", "engine", "Start/stop engine"),
        Binding("s", "manual_switch", "Switch account"),
        Binding("f", "poll", "Poll now"),
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("question_mark", "app.help", "Help", show=False),
    ]
    INTERVAL_S = 1.0

    app: "FirstchairConsole"

    def __init__(self) -> None:
        super().__init__()
        self.view: dict = {}
        self._shown: tuple[float, str, str, str] | None = None  # The newest event already in the log.

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="switch-top"):
            yield Static("reading the engine's state…", id="switch-panel")
        yield RichLog(id="switch-log", wrap=True, max_lines=2000, auto_scroll=True)
        yield Footer()

    def on_mount(self) -> None:
        self.watch(self.app, "theme", lambda _t: self._draw(rebuild=True))
        self.set_interval(self.INTERVAL_S, self._read)
        self._read()

    def _read(self) -> None:
        def apply(view: object) -> None:
            self.view = view  # type: ignore[assignment]
            self._draw()

        self.app._lane("switch", control.switch_view, apply)

    def _draw(self, rebuild: bool = False) -> None:
        if not self.view:
            return
        palette = self.app.palette
        self.query_one("#switch-panel", Static).update(
            render.switch_panel(self.view, (self.size.width or 100) - 6, palette))
        log = self.query_one("#switch-log", RichLog)
        events = [e for e in self.view.get("events", []) if isinstance(e, dict)]
        if rebuild:
            log.clear()
            self._shown = None
        keys = [
            (float(e.get("at", 0)), str(e.get("kind") or ""), str(e.get("provider") or ""), str(e.get("text")))
            for e in events
        ]
        start = 0
        if self._shown is not None:
            idx = next((i for i in range(len(keys) - 1, -1, -1) if keys[i] == self._shown), None)
            if idx is not None:
                start = idx + 1
            else:
                log.clear()  # The log was trimmed under us: draw it again.
        for event in events[start:]:
            log.write(render.event_line(event, palette))
        if events:
            self._shown = keys[-1]
        elif not log.lines:
            log.write(Text("No decisions yet. Press g to start the engine; it starts in dry-run.",
                           style=palette.muted))

    def _settings(self) -> dict:
        return self.view.get("settings") or {}

    def _save(self, key: str, value: object, message: str) -> None:
        def apply(_settings: object) -> None:
            self.app.notify(message, title="Auto-switch")
            self._read()

        self.app._lane("switch-set", partial(control.switch_setting, key, value), apply)

    def action_toggle_live(self) -> None:
        if self._settings().get("live"):
            self._save("live", False, "Dry-run: the engine only logs what it would do")
            return

        def answered(yes: bool | None) -> None:
            if yes:
                self._save("live", True, "Live: the engine switches accounts")

        self.app.push_screen(ConfirmModal(
            "Go live?",
            "The engine will switch the default Codex, Grok, Copilot and Antigravity sign-ins through auth use when "
            "an account crosses the threshold (and, with the balance strategy, when another scores "
            "clearly higher).\n\nGrok sessions already open move to the new account on their next "
            "request. Codex, Copilot and Antigravity sessions already open finish on the old account, uninterrupted; "
            "new sessions use the new one.",
            "Go live",
        ), answered)

    def action_threshold(self) -> None:
        current = int(self._settings().get("threshold", 70))

        def answered(value: int | None) -> None:
            if value is not None:
                self._save("threshold", value, f"Switch at {value}% used")

        self.app.push_screen(NumberModal(
            "Switch threshold", "Switch away from an account once any usage window reaches this percent.",
            current, 1, 100,
        ), answered)

    def action_strategy(self) -> None:
        strategy = "threshold" if self._settings().get("strategy") == "balance" else "balance"
        self._save("strategy", strategy, f"Strategy: {strategy}")

    def action_engine(self) -> None:
        running = bool(self.view.get("pid"))

        def apply(pid: object) -> None:
            if running:
                self.app.notify("Engine stopped" if pid else "The engine was not running", title="Auto-switch")
            else:
                self.app.notify(f"Engine started (PID {pid})", title="Auto-switch")
            self._read()

        self.app._lane("switch-engine", partial(control.switch_engine, not running), apply)

    def action_poll(self) -> None:
        if not self.view.get("pid"):
            self.app.notify("The engine is not running. Press g to start it.", severity="warning")
            return
        self.app._lane("switch-poke", control.switch_poke,
                       lambda _r: self.app.notify("Polling now…", title="Auto-switch", timeout=2))

    def action_manual_switch(self) -> None:
        if pid := self.view.get("pid"):
            self.app.notify(
                f"Stop the auto-switch engine (PID {pid}) first (press g), then switch manually in Accounts.",
                severity="warning",
                title="Auto-switch active",
            )
            return
        self.app.action_open("accounts")


SCREENS: dict[str, type[Screen]] = {
    "scores": ScoresScreen, "workers": WorkersScreen, "accounts": AccountsScreen, "runs": RunsScreen,
    "setup": SetupScreen, "switch": SwitchScreen,
}


class FirstchairConsole(App):
    TITLE = "firstchair"
    CSS = CSS
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+t", "toggle_theme", "Theme", show=False),
        Binding("f", "refresh_now", "Refresh", show=False),
    ]

    WORK_INTERVAL_S = 2.0
    ACCOUNTS_INTERVAL_S = 30.0

    generation: reactive[int] = reactive(0)

    def __init__(self, start: Path, extra: tuple[Path, ...] = (), *, open_view: str | None = None) -> None:
        super().__init__()
        self._start, self._extra, self._open_view = start, extra, open_view
        self.snap = engine.Snapshot()
        self._busy: set[str] = set()
        self._settings = control.load_settings()
        self.setup: dict[str, control.SetupStatus] = {
            name: control.SetupStatus(name) for name in control.WORKER_PROVIDERS
        }
        saved_team = self._settings.get("team")
        self.team: set[str] = (
            {name for name in saved_team if name in control.WORKER_PROVIDERS}
            if isinstance(saved_team, list) else set(control.WORKER_PROVIDERS)
        ) or set(control.WORKER_PROVIDERS)

    @property
    def palette(self) -> Palette:
        return Palette.from_theme(self.current_theme)

    @property
    def projects(self) -> tuple[tuple[str, Path], ...]:
        return self.snap.work.projects or engine.discover_projects(self._start, self._extra)

    def on_mount(self) -> None:
        self.register_theme(DARK)
        self.register_theme(LIGHT)
        saved = self._settings.get("theme")
        self.theme = saved if saved in (DARK.name, LIGHT.name) else DARK.name
        self.snap.seats = engine.seats_offline()
        self.push_screen(DashboardScreen())
        if self._open_view in SCREENS:
            self.push_screen(SCREENS[self._open_view]())
        self.set_interval(self.WORK_INTERVAL_S, self._poll_work)
        self.set_interval(self.ACCOUNTS_INTERVAL_S, self._poll_accounts)
        self._poll_work()
        self._poll_accounts()
        self.check_seats(quiet=True)
        if not self._settings.get("setup_seen"):
            self.notify("New here? Press p to install, sign in to and test your providers.",
                        title="Set up", timeout=12)
            try:
                control.save_setting("setup_seen", True)
            except (OSError, ValueError):
                pass

    # -- lanes ----------------------------------------------------------------------

    def _lane(self, name: str, read: Callable[[], object], apply: Callable[[object], None]) -> None:
        """Run one read or action in a thread unless the same lane is still busy."""
        if name in self._busy:
            if name not in ("work", "accounts", "seats", "switch"):
                self.notify("Still working on the last request", severity="warning")
            return
        self._busy.add(name)

        def release() -> None:
            # A plain function, not ``self._busy.discard``: Textual inspects the callback's
            # signature, and Python before 3.14 cannot inspect a builtin method.
            self._busy.discard(name)

        def blocking() -> None:
            try:
                value = read()
            finally:
                self.call_from_thread(release)
            self.call_from_thread(apply, value)

        self.run_worker(blocking, thread=True, group=name, exit_on_error=False, name=name)

    def _poll_work(self) -> None:
        def apply(view: object) -> None:
            assert isinstance(view, engine.WorkView)
            for severity, message in engine.changes(self.snap.work, view):
                self.notify(message, severity=severity, timeout=8 if severity == "error" else 5)
            self.snap.work = view
            self.generation += 1

        projects = engine.discover_projects(self._start, self._extra)
        self._lane("work", partial(engine.work, projects), apply)

    def _poll_accounts(self) -> None:
        def apply(view: object) -> None:
            assert isinstance(view, engine.AccountsView)
            self.snap.accounts = view
            self.generation += 1

        self._lane("accounts", engine.accounts, apply)

    def check_seats(self, quiet: bool = False) -> None:
        def apply(seats: object) -> None:
            self.snap.seats = seats  # type: ignore[assignment]
            self.snap.seats_checked = True
            self.generation += 1
            if not quiet:
                ready = sum(1 for seat in self.snap.seats if seat.ready)
                self.notify(f"{ready} of {len(self.snap.seats)} providers ready", title="Doctor")

        if not quiet:
            self.notify("Asking each provider for its version…", timeout=2)
        self._lane("seats", engine.seats, apply)

    def on_worker_state_changed(self, event) -> None:
        if event.state is WorkerState.ERROR:
            self._busy.discard(event.worker.group)
            error = event.worker.error
            message = str(error) if isinstance(error, control.ControlError) else f"{event.worker.name} failed: {error}"
            self.notify(message, severity="error" if event.worker.group not in ("work", "accounts", "switch") else "warning",
                        timeout=8)

    # -- navigation ---------------------------------------------------------------------

    def action_open(self, view: str) -> None:
        screen = SCREENS[view]
        if not isinstance(self.screen, screen):
            self.push_screen(screen())

    def action_help(self) -> None:
        self.push_screen(TextModal("Keys and help", HELP))

    def action_refresh_now(self) -> None:
        self._poll_work()
        self._poll_accounts()
        self.notify("Reading everything again…", timeout=2)

    def set_theme(self, name: str) -> None:
        self.theme = name
        try:
            control.save_setting("theme", name)
        except (OSError, ValueError) as error:
            self.notify(f"Could not save the theme: {error}", severity="warning")

    def action_toggle_theme(self) -> None:
        self.set_theme(LIGHT.name if self.theme == DARK.name else DARK.name)

    # -- provider setup ----------------------------------------------------------------

    def check_setup(self, provider: str, *, quiet: bool = False) -> None:
        def apply(status: object) -> None:
            assert isinstance(status, control.SetupStatus)
            self.setup[provider] = status
            self.generation += 1
            if not quiet:
                self.notify(f"{provider}: {render.SETUP_STEPS[status.next_step]}", title="Setup")

        previous = self.setup.get(provider)
        self._lane(f"setup-{provider}", partial(control.check_setup, provider, previous), apply)

    def check_setup_all(self) -> None:
        self.notify("Checking each provider's version and sign-in (no prompt is sent)…", timeout=4)
        for provider in control.WORKER_PROVIDERS:
            self.check_setup(provider, quiet=True)

    def sign_in(self, provider: str) -> None:
        """Hand the terminal to the provider's own sign-in, then check it again."""
        import subprocess

        status = self.setup.get(provider)
        if status is not None and status.next_step == "install":
            self.notify(f"Install {provider} first: {control.INSTALL_HINTS[provider]}", severity="warning")
            return
        argv = control.login_argv(provider)
        hint = control.login_hint(provider)
        try:
            with self.suspend():
                print(f"\nSigning in to {provider}. Finish its sign-in; the console comes back after.\n",
                      flush=True)
                if hint:
                    print(hint, flush=True)
                code = subprocess.run(argv, check=False).returncode
        except Exception as error:  # noqa: BLE001 - suspend is unsupported in some terminals
            self.notify(f"Could not hand over the terminal ({error}). Run: {' '.join(argv)}",
                        severity="warning", timeout=10)
            return
        if code != 0:
            self.notify(f"{provider} sign-in did not finish", severity="warning")
        self.check_setup(provider)

    def confirm_test(self, provider: str) -> None:
        status = self.setup.get(provider)
        if status is None or not status.supported:
            self.notify(f"Check {provider} first (press c)", severity="warning")
            return

        def answered(yes: bool | None) -> None:
            if not yes:
                return

            def apply(result: object) -> None:
                outcome, detail = result  # type: ignore[misc]
                current = self.setup[provider]
                self.setup[provider] = control.SetupStatus(
                    provider, current.installed, current.version, current.contract,
                    True if outcome == "ok" else current.signed_in, outcome, detail,
                )
                self.generation += 1
                self.notify(f"{provider}: {detail}", title="Test passed" if outcome == "ok" else "Test failed",
                            severity="information" if outcome == "ok" else "error", timeout=8)

            self.notify(f"Sending {provider} a test prompt…", timeout=3)
            self._lane(f"test-{provider}", partial(control.test_provider, provider), apply)

        self.push_screen(ConfirmModal(
            f"Test {provider}?",
            f"Send {provider} one tiny read-only prompt, asking it to reply with one word. "
            "It uses your real sign-in and a little quota.",
            "Send it",
        ), answered)

    def toggle_team(self, provider: str) -> None:
        team = set(self.team)
        team.symmetric_difference_update({provider})
        if not team:
            self.notify("A team needs at least one provider", severity="warning")
            return
        self.team = team
        try:
            control.save_setting("team", sorted(team))
        except (OSError, ValueError):
            pass
        self.generation += 1

    # -- accounts ---------------------------------------------------------------------

    def action_refresh_usage(self) -> None:
        def apply(keys: object) -> None:
            count = len(keys)  # type: ignore[arg-type]
            self.notify(f"Read usage for {count} account{'s' if count != 1 else ''}", title="Usage")
            self._poll_accounts()

        self.notify("Reading usage…", timeout=2)
        self._lane("refresh", control.refresh_free_usage, apply)

    def clear_cooldown(self, key: str) -> None:
        def apply(cleared: object) -> None:
            if cleared:
                self.notify(f"{key} can be used again", title="Cooldown cleared")
            else:
                self.notify(f"{key} was not resting", severity="warning")
            self._poll_accounts()

        self._lane("cooldown", partial(control.clear_cooldown, key), apply)

    def switch_account(self, provider: str, profile: str) -> None:
        def apply(result: object) -> None:
            data = result if isinstance(result, dict) else {}
            note = str(data.get("sessionNote") or data.get("detail") or "").strip()
            body = f"{provider} is already on {profile}" if data.get("already") else f"Switched {provider} to {profile}"
            if note:
                body = f"{body} — {note}"
            self.notify(body, title="Account switched", timeout=6)
            self._poll_accounts()

        self._lane(f"switch-{provider}", partial(control.switch_account, provider, profile), apply)

    # -- scores -------------------------------------------------------------------------

    def confirm_cancel(self, score: engine.Score) -> None:
        if not score.running:
            self.notify(f"Score {score.name} is not running", severity="warning")
            return
        if score.conductor == "gone":
            self.notify(
                f"Score {score.name} has no live conductor. Press r to resume it, "
                "or run firstchair conduct resume",
                severity="warning", timeout=8,
            )
            return
        owner = f"\n\nIt belongs to lead session {score.session}." if score.session else ""
        message = (
            f"Stop the running parts of {score.name} in {score.project}?{owner}\n\n"
            "Parts already finished keep their results. The conductor marks the rest cancelled."
        )

        def answered(yes: bool | None) -> None:
            if not yes:
                return

            def apply(_result: object) -> None:
                self.notify(f"Asked the conductor of {score.name} to stop", title="Cancel")
                self._poll_work()

            self._lane("cancel", partial(control.cancel_score, score), apply)

        self.push_screen(ConfirmModal("Cancel score", message, "Stop it"), answered)

    def confirm_resume(self, score: engine.Score) -> None:
        if not score.running or score.conductor != "gone":
            self.notify(f"Score {score.name} does not need resuming", severity="warning")
            return
        if not control.can_resume(score):
            self.notify(
                f"The console did not start {score.name}. Resume it with "
                f"firstchair conduct resume --name {score.name} --score FILE",
                severity="warning", timeout=8,
            )
            return

        def answered(yes: bool | None) -> None:
            if yes:
                self._lane("resume", partial(control.resume_score, score),
                           lambda _log: self.notify(f"Resuming {score.name}", title="Resume"))

        self.push_screen(ConfirmModal(
            "Resume score",
            f"Continue {score.name} in {score.project}? Completed parts are not run again.",
            "Resume",
        ), answered)

    def action_start_score(self) -> None:
        if not self.projects:
            self.notify("No project to run a score in. Open the console inside a checkout.", severity="warning")
            return
        defaults = {**self._settings.get("last_score", {}), "team": sorted(self.team)}
        self.push_screen(ScoreForm(self.projects, defaults), self._score_requested)

    def _score_requested(self, request: ScoreRequest | None) -> None:
        if request is None:
            return

        def apply(plan: object) -> None:
            assert isinstance(plan, control.ScorePlan)
            self._confirm_plan(plan)

        self._lane("plan", partial(
            control.plan_score, request.root, request.score_path, request.lead, request.name,
            request.limit, request.rotate, control.team_for(request.lead, request.team),
        ), apply)

    def _confirm_plan(self, plan: control.ScorePlan) -> None:
        palette = self.palette
        body = Text()
        body.append(f"{plan.name}", style=f"bold {palette.accent}")
        body.append(f" in {plan.root.name} · lead {plan.lead} · {plan.limit} at once", style=palette.muted)
        if plan.rotate:
            body.append(" · rotating accounts", style=palette.muted)
        body.append(f" · team {', '.join(plan.team) if plan.team else 'all five'}", style=palette.muted)
        for part in plan.parts:
            body.append("\n  ")
            body.append(str(part.get("name")), style=palette.foreground)
            seat, provider = part.get("seat"), part.get("provider")
            body.append(f"  {seat if seat == provider else f'{seat}→{provider}'} · {part.get('mode')}",
                        style=palette.muted)
            if part.get("after"):
                body.append(f" · after {part['after']}", style=palette.muted)
            body.append(f" · up to {engine.format_duration(float(str(part.get('timeout_seconds') or 0)))}",
                        style=palette.muted)
        writes = sum(1 for p in plan.parts if p.get("mode") == "write")
        body.append("\n\nIt uses your real provider logins and quota.", style=palette.warn)
        if writes:
            body.append(f" {writes} write part{'s' if writes != 1 else ''} will leave branches to review.",
                        style=palette.warn)

        def answered(yes: bool | None) -> None:
            if not yes:
                return

            def apply(_log: object) -> None:
                self.notify(f"Score {plan.name} starting…", title="Score")
                self._poll_work()
                self._check_launch(plan.root, plan.name, f"Score {plan.name}")

            self._settings["last_score"] = {"score": str(plan.score_path), "lead": plan.lead}
            try:
                control.save_setting("last_score", self._settings["last_score"])
            except (OSError, ValueError):
                pass
            self._lane("launch", partial(control.launch_score, plan), apply)

        self.push_screen(ConfirmModal("Start this score?", body, "Start"), answered)

    LAUNCH_CHECK_S = 5.0

    def _check_launch(self, root: Path, name: str, label: str) -> None:
        """A few seconds after a launch, report a refusal that left no record behind."""

        def check() -> None:
            def apply(error: object) -> None:
                if error:
                    self.notify(f"{label} did not start: {error}", severity="error", timeout=12)

            self._lane(f"check-{name}", partial(control.early_failure, root, name), apply)

        self.set_timer(self.LAUNCH_CHECK_S, check)

    def show_output(self, root: Path, name: str, label: str) -> None:
        def apply(text: object) -> None:
            if text:
                self.push_screen(TextModal(f"Output of {label}", str(text)))
            else:
                self.notify(f"No console output for {label}. The console shows output only for "
                            "work it started.", severity="warning", timeout=6)

        self._lane("output", partial(control.launch_log, root, name), apply)

    # -- workers --------------------------------------------------------------------------

    def action_dispatch_worker(self) -> None:
        if not self.projects:
            self.notify("No project to work in. Open the console inside a checkout.", severity="warning")
            return
        self.push_screen(WorkerForm(self.projects), self._worker_requested)

    def _worker_requested(self, request: WorkerRequest | None) -> None:
        if request is None:
            return

        def apply(name: object) -> None:
            self.notify(f"Worker {name} dispatched to {request.provider}", title="Worker")
            self._poll_work()
            self._check_launch(request.root, str(name), f"Worker {name}")

        self._lane("dispatch", partial(
            control.dispatch_worker, request.root, request.provider, request.mode, request.task, request.name,
        ), apply)

    def show_reply(self, job: engine.Job) -> None:
        def read() -> tuple[str, str] | None:
            reply = control.worker_reply(job)
            if reply:
                return f"Reply from {job.name} ({job.provider})", reply
            log = control.launch_log(job.root, job.name)
            if log:
                return f"Output of {job.name} so far", log
            return None

        def apply(result: object) -> None:
            if result:
                title, body = result  # type: ignore[misc]
                self.push_screen(TextModal(title, body))
            else:
                self.notify(
                    f"No reply on file for {job.name}. The console keeps replies of workers it "
                    "dispatched; for others, the lead's terminal has the reply.",
                    severity="warning", timeout=6,
                )

        self._lane("reply", read, apply)
