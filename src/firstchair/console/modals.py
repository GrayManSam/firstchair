"""Dialogs: confirm, read a long text, start a score, dispatch a worker."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select, Static, TextArea

from .control import LEADS, WORKER_PROVIDERS

CSS = """
ConfirmModal, TextModal, ScoreForm, WorkerForm, NumberModal { align: center middle; background: $background 60%; }

.modal-box {
    width: 72;
    max-width: 94%;
    height: auto;
    max-height: 90%;
    overflow-y: auto;
    background: $surface;
    border: round $panel;
    padding: 1 2;
}
.modal-wide { width: 100; }
.modal-title { text-style: bold; color: $primary; margin-bottom: 1; }
.modal-body { color: $foreground; margin-bottom: 1; }
.modal-text { height: auto; max-height: 30; background: $background; padding: 0 1; }
.modal-buttons { height: auto; align-horizontal: right; margin-top: 1; }
.modal-buttons Button {
    border: none; height: 1; min-width: 12; padding: 0 2; margin-left: 2;
    background: $panel; color: $foreground; text-style: none;
}
.modal-buttons Button:hover { background: $panel-lighten-1; }
.modal-buttons Button:focus { background: $primary; color: $background; text-style: bold; }
.modal-hint { height: 1; margin-top: 1; color: $secondary; }
.field-label { color: $secondary; height: 1; margin-top: 1; }
.form-error { color: $error; height: auto; }
.modal-box Input, .modal-box Select { margin: 0; }
.modal-box TextArea { height: 8; }
.team-row { height: auto; }
.team-row Checkbox { width: auto; margin-right: 1; }
"""


def _buttons(yes: str, yes_id: str = "yes") -> Horizontal:
    return Horizontal(Button(yes, id=yes_id), Button("Cancel", id="no"), classes="modal-buttons")


class ConfirmModal(ModalScreen[bool]):
    """Yes or no. Cancel has focus, so a stray Enter changes nothing."""

    BINDINGS = [
        Binding("y", "answer(True)", "Yes", show=False),
        Binding("n,escape", "answer(False)", "No", show=False),
        Binding("left", "app.focus_previous", show=False),
        Binding("right", "app.focus_next", show=False),
    ]

    def __init__(self, title: str, message: str | Text, yes: str) -> None:
        super().__init__()
        self._title, self._message, self._yes = title, message, yes

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Label(self._title, classes="modal-title")
            with VerticalScroll(classes="modal-text"):
                yield Static(self._message, classes="modal-body", markup=False)
            yield _buttons(self._yes)
            yield Static(f"← → · enter  ·  y {self._yes.lower()}  ·  n / esc cancel", classes="modal-hint")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


class TextModal(ModalScreen[None]):
    """A scrollable page of text: a worker's reply, a log, the key list."""

    BINDINGS = [
        Binding("escape,q,enter", "close", "Close", show=False),
        Binding("j,down", "scroll('down')", show=False),
        Binding("k,up", "scroll('up')", show=False),
    ]

    def __init__(self, title: str, body: str | Text) -> None:
        super().__init__()
        self._title, self._body = title, body

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box modal-wide"):
            yield Label(self._title, classes="modal-title")
            with VerticalScroll(classes="modal-text", id="scroll"):
                body = self._body if isinstance(self._body, Text) else Text(self._body or "(empty)")
                yield Static(body, markup=False)
            yield Static("↑ ↓ scroll  ·  esc close", classes="modal-hint")

    def action_close(self) -> None:
        self.dismiss(None)

    def action_scroll(self, direction: str) -> None:
        scroll = self.query_one("#scroll", VerticalScroll)
        scroll.scroll_down() if direction == "down" else scroll.scroll_up()


def _project_select(projects: tuple[tuple[str, Path], ...], widget_id: str) -> Select:
    options = [(name, str(root)) for name, root in projects]
    return Select(options, value=options[0][1] if options else Select.BLANK, allow_blank=False, id=widget_id)


@dataclass(frozen=True)
class ScoreRequest:
    root: Path
    score_path: Path
    lead: str
    name: str
    limit: int | None
    rotate: bool
    team: tuple[str, ...] = WORKER_PROVIDERS


class ScoreForm(ModalScreen["ScoreRequest | None"]):
    """Collects what ``conduct run`` needs. The app checks it before anything starts."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, projects: tuple[tuple[str, Path], ...], defaults: dict) -> None:
        super().__init__()
        self._projects = projects
        self._defaults = defaults

    def compose(self) -> ComposeResult:
        lead = self._defaults.get("lead") if self._defaults.get("lead") in LEADS else "claude"
        with Vertical(classes="modal-box"):
            yield Label("Start a score", classes="modal-title")
            yield Static(
                "A score is a JSON file of parts (see docs/orchestration.md). "
                "The console checks it with conduct plan and shows the parts before it starts.",
                classes="modal-body",
            )
            yield Label("project", classes="field-label")
            yield _project_select(self._projects, "project")
            yield Label("score file (absolute, or relative to the project)", classes="field-label")
            yield Input(value=str(self._defaults.get("score", "")), placeholder="score.json", id="score")
            yield Label("score name (also the board's folder)", classes="field-label")
            yield Input(placeholder="night-review", id="name")
            yield Label("lead seat", classes="field-label")
            yield Select([(n, n) for n in LEADS], value=lead, allow_blank=False, id="lead")
            yield Label("parts at once (1-4, blank uses the score's limit)", classes="field-label")
            yield Input(placeholder="1", id="limit", type="integer")
            yield Label("team: providers this score may use (the lead is always on it)", classes="field-label")
            team = self._defaults.get("team") or WORKER_PROVIDERS
            with Horizontal(classes="team-row"):
                for provider in WORKER_PROVIDERS:
                    yield Checkbox(provider, value=provider in team, id=f"team-{provider}")
            yield Checkbox("pick each part's account from real usage (--rotate-accounts)", id="rotate")
            yield Static("", id="error", classes="form-error")
            yield _buttons("Check", "go")
            yield Static("tab next field  ·  enter check  ·  esc cancel", classes="modal-hint")

    def on_mount(self) -> None:
        self.query_one("#score" if not self.query_one("#score", Input).value else "#name", Input).focus()

    def show_error(self, message: str) -> None:
        self.query_one("#error", Static).update(message)

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "no":
            self.dismiss(None)
        else:
            self._submit()

    def _submit(self) -> None:
        score = self.query_one("#score", Input).value.strip()
        name = self.query_one("#name", Input).value.strip()
        limit_text = self.query_one("#limit", Input).value.strip()
        project = self.query_one("#project", Select).value
        if not isinstance(project, str):
            return self.show_error("Pick a project.")
        if not score:
            return self.show_error("Give the score file.")
        if not name:
            return self.show_error("Give the score a name.")
        try:
            limit = int(limit_text) if limit_text else None
        except ValueError:
            return self.show_error("Parts at once must be a number from 1 to 4.")
        team = tuple(p for p in WORKER_PROVIDERS if self.query_one(f"#team-{p}", Checkbox).value)
        self.dismiss(ScoreRequest(
            Path(project), Path(score), str(self.query_one("#lead", Select).value), name, limit,
            self.query_one("#rotate", Checkbox).value, team,
        ))

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class WorkerRequest:
    root: Path
    provider: str
    mode: str
    task: str
    name: str | None


class WorkerForm(ModalScreen["WorkerRequest | None"]):
    """Collects one delegate task: who works on it, read or write, and the task text."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "submit", "Dispatch", show=False),
    ]

    def __init__(self, projects: tuple[tuple[str, Path], ...]) -> None:
        super().__init__()
        self._projects = projects

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Label("Dispatch a worker", classes="modal-title")
            yield Static(
                "The worker runs in its own git worktree. A read worker changes nothing; a write "
                "worker's edits wait on branch delegate/NAME for you to collect and review.",
                classes="modal-body",
            )
            yield Label("project", classes="field-label")
            yield _project_select(self._projects, "project")
            yield Label("worker", classes="field-label")
            yield Select([(n, n) for n in WORKER_PROVIDERS], value="codex", allow_blank=False, id="provider")
            yield Label("mode", classes="field-label")
            yield Select([("read: investigate, change nothing", "read"), ("write: edit on a branch", "write")],
                         value="read", allow_blank=False, id="mode")
            yield Label("task", classes="field-label")
            yield TextArea(id="task")
            yield Label("job name (optional)", classes="field-label")
            yield Input(placeholder="codex-<date>-<time>", id="name")
            yield Static("", id="error", classes="form-error")
            yield _buttons("Dispatch", "go")
            yield Static("tab next field  ·  ctrl+s dispatch  ·  esc cancel", classes="modal-hint")

    def on_mount(self) -> None:
        self.query_one("#task", TextArea).focus()

    def show_error(self, message: str) -> None:
        self.query_one("#error", Static).update(message)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "no":
            self.dismiss(None)
        else:
            self.action_submit()

    def action_submit(self) -> None:
        task = self.query_one("#task", TextArea).text
        project = self.query_one("#project", Select).value
        if not isinstance(project, str):
            return self.show_error("Pick a project.")
        if not task.strip():
            return self.show_error("Type the task for the worker.")
        provider = str(self.query_one("#provider", Select).value)
        mode = str(self.query_one("#mode", Select).value)
        if provider == "grok" and mode == "write":
            return self.show_error("A Grok write worker has terminal and network access. Start it from the CLI.")
        self.dismiss(WorkerRequest(
            Path(project), provider, mode, task, self.query_one("#name", Input).value.strip() or None,
        ))

    def action_cancel(self) -> None:
        self.dismiss(None)


class NumberModal(ModalScreen["int | None"]):
    """Ask for one whole number in a range."""

    BINDINGS = [Binding("escape", "dismiss_none", "Cancel")]

    def __init__(self, title: str, message: str, value: int, low: int, high: int) -> None:
        super().__init__()
        self._title, self._message, self._value, self._low, self._high = title, message, value, low, high

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Label(self._title, classes="modal-title")
            yield Static(self._message, classes="modal-body")
            yield Input(str(self._value), id="number", type="integer")
            yield Static("", id="number-error", classes="modal-body")
            yield _buttons("Save")

    def on_mount(self) -> None:
        self.query_one("#number", Input).focus()

    def _submit(self) -> None:
        text = self.query_one("#number", Input).value.strip()
        if text.isdigit() and self._low <= int(text) <= self._high:
            self.dismiss(int(text))
        else:
            self.query_one("#number-error", Static).update(f"Enter a whole number from {self._low} to {self._high}.")

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "yes":
            self._submit()
        else:
            self.dismiss(None)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)
