"""Console themes: a flat, low-chrome dark layout and a light companion.

Neutrals and accent come from Firstchair's dark and light design tokens
(docs/design/design-system.md). Text and state marks are chosen for at least
4.5:1 and 3:1 contrast against the backgrounds set here (docs/design/ux-audit.md,
"Future terminal UI").
"""

from __future__ import annotations

from dataclasses import dataclass

from textual.theme import Theme

WARN_PCT = 70.0


@dataclass(frozen=True)
class Palette:
    """Colors for Rich renderables, which cannot read Textual's $variables."""

    accent: str
    foreground: str
    muted: str
    ok: str
    warn: str
    crit: str
    track: str

    def severity(self, pct: float | None, switch: float = 90.0) -> str:
        if pct is None:
            return self.muted
        if pct >= switch:
            return self.crit
        if pct >= WARN_PCT:
            return self.warn
        return self.ok

    @classmethod
    def from_theme(cls, theme: Theme) -> "Palette":
        return cls(
            accent=theme.primary,
            foreground=theme.foreground or "#f4f1ea",
            muted=theme.secondary or "#9a978f",
            ok=theme.success or "#9ddbb4",
            warn=theme.warning or "#e6c07b",
            crit=theme.error or "#ffb4a8",
            track=theme.variables.get("track", "#34382f"),
        )


DARK = Theme(
    name="firstchair-dark",
    primary="#8fb4ff",  # cobalt
    secondary="#9a978f",
    accent="#8fb4ff",
    foreground="#f4f1ea",  # chalk
    background="#121410",  # ground
    surface="#1c1f1a",  # panel
    panel="#262a23",
    success="#9ddbb4",
    warning="#e6c07b",
    error="#ffb4a8",
    dark=True,
    variables={
        "footer-key-foreground": "#8fb4ff",
        "block-cursor-background": "#262a23",
        "block-cursor-foreground": "#f4f1ea",
        "block-cursor-text-style": "none",
        "track": "#34382f",  # line
    },
)

LIGHT = Theme(
    name="firstchair-light",
    primary="#7f5014",  # brass, deepened for text on panel
    secondary="#4a433a",  # ink-soft
    accent="#7f5014",
    foreground="#1c1915",  # ink
    background="#fffbf5",  # paper
    surface="#f4efe6",  # ground
    panel="#e8e0d3",
    success="#1b5e3b",  # pine
    warning="#7a5410",
    error="#8e2f24",  # clay
    dark=False,
    variables={
        "footer-key-foreground": "#7f5014",
        "block-cursor-background": "#e8e0d3",
        "block-cursor-foreground": "#1c1915",
        "block-cursor-text-style": "none",
        "track": "#d9d0c3",  # rule
    },
)
