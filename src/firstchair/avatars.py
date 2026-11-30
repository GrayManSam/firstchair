"""Pixel avatars for Firstchair and each agent seat.

The README banner (``docs/assets/make_banner.py``) and the console's stage
draw from these sprites, so the two always match. Each avatar is an original
character that nods to its maker's colors and motifs; none reproduces a
logo. This module has no dependencies.

A sprite is a list of rows of palette letters; ``.`` is empty. Rows are the
same width within a sprite, and the bottom row stands on the floor.
"""

from __future__ import annotations

from dataclasses import dataclass


def _shade(hex_color: str, factor: float) -> str:
    value = hex_color.lstrip("#")
    channels = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    return "#" + "".join(f"{max(0, min(255, int(c * factor))):02x}" for c in channels)


EYE = "#121214"
INK = "#0e0e10"
CHALK = "#f4f1ea"


@dataclass(frozen=True)
class Avatar:
    name: str                # seat or provider name, or "firstchair"
    label: str               # what the stage prints under the sprite
    rows: tuple[str, ...]
    palette: dict[str, str]
    text_dark: str           # the name's color on a dark background
    text_light: str          # the name's color on a light background
    lift: int = 0            # pixels above the floor (Antigravity hovers)

    @property
    def width(self) -> int:
        return max(len(row) for row in self.rows)

    def pixels(self) -> list[list[str | None]]:
        """Rows of hex colors, ``None`` where empty, padded to the sprite width."""
        return [
            [self.palette[ch] if ch != "." else None for ch in row.ljust(self.width, ".")]
            for row in self.rows
        ]


TERRA = "#d97757"
FRAME = "#e6e7ea"
GROK_BODY = "#2e3036"
PURPLE = "#8b5cf6"
BLUE = "#4285f4"
BRASS = "#f2aa3c"

AVATARS: dict[str, Avatar] = {
    "firstchair": Avatar(
        "firstchair", "firstchair",
        (
            "....kkkkkk....",
            "....kkkkkk....",
            "....kkkkkk....",
            "....rrrrrr....",
            "...kkkkkkkk...",
            "..BBBBBBBBBB..",
            ".BBLLBBBBBBBB.",
            ".BBBeBBBBeBBB.",
            ".BBBeBBBBeBBB.",
            "BBBBBBBBBBBBBB",
            "kkkkkwrrwkkkkk",
            ".kkkkwwwwkkkk.",
            ".kkkkkwwkkkkk.",
            ".kkkkkkkkkkkk.",
            "..kk......kk..",
            "..kk......kk..",
        ),
        {"B": BRASS, "L": _shade(BRASS, 1.25), "e": EYE, "k": INK, "r": "#b2342c", "w": CHALK},
        BRASS, "#7f5014",
    ),
    "claude": Avatar(
        "claude", "claude",
        (
            "......S.......",
            "....S.S.S.....",
            ".....SSS......",
            "....S.S.S.....",
            "......S.......",
            "......B.......",
            "..BBBBBBBBBB..",
            ".BBLLBBBBBBBB.",
            ".BBBeBBBBeBBB.",
            "BBBBeBBBBeBBBB",
            "BBBBBBBBBBBBBB",
            ".BBBBBBBBBBBB.",
            ".BBBBBBBBBBBB.",
            ".DDDDDDDDDDDD.",
            ".D.D......D.D.",
            ".D.D......D.D.",
        ),
        {"B": TERRA, "D": _shade(TERRA, 0.68), "L": _shade(TERRA, 1.2), "e": EYE, "S": "#f0a07f"},
        "#e8906f", "#a2492b",
    ),
    "codex": Avatar(
        "codex", "codex",
        (
            "......A.......",
            "......A.......",
            "..WWWWWWWWWW..",
            ".WWWWWWWWWWWW.",
            ".WSSSSSSSSSSW.",
            ".WSgSSSSSSSSW.",
            ".WSSgSSSSSSSW.",
            ".WSgSSgggSSSW.",
            ".WSSSSSSSSSSW.",
            ".WWWWWWWWWWWW.",
            "..DWWWWWWWWD..",
            "....DDDDDD....",
            "..WWWWWWWWWW..",
            ".WWWWWWWWWWWW.",
            ".DDDDDDDDDDDD.",
            "..DD......DD..",
            "..DD......DD..",
        ),
        {"W": FRAME, "D": _shade(FRAME, 0.62), "S": "#121418", "g": "#7df0c2", "A": "#9a9ca3"},
        "#7df0c2", "#127a55",
    ),
    "grok": Avatar(
        "grok", "grok",
        (
            "...RRRRRRRR..W",
            "..RKKKKKKKKRW.",
            ".RKKKKKKKKKKR.",
            ".RKKKKKKKKKKR.",
            ".RKKwKKKKwKKR.",
            "RKKKwKKKKwKKKR",
            "RKKKKKKKKKKWWR",
            "RKKKKKKKKKWWKR",
            ".RKKKKKKKWWKR.",
            ".RKKKKKKWWKKR.",
            ".RKKKKKWWKKKR.",
            ".RRRRRWWRRRRR.",
            "..RR.W....RR..",
            "..RRW.....RR..",
        ),
        {"K": GROK_BODY, "R": "#50535c", "w": CHALK, "W": CHALK},
        "#c9ccd3", GROK_BODY,
    ),
    "copilot": Avatar(
        "copilot", "copilot",
        (
            "...CCCCCCCC....",
            "..CCCCCCCCCC...",
            ".CCCCCCCCCCCC..",
            ".BBBBBBBBBBBB..",
            "BFFFFBBBBFFFFB.",
            "BFggFBBBBFggFB.",
            "BFgeFFFFFFgeFB.",
            "BFFFFBBBBFFFFB.",
            "BBBBBBBBBBBBBB.",
            ".BBBBBBBBBBBB..",
            ".BBBBBBBBBBBBss",
            ".DDDDDDDDDDDs.s",
            "..DD......DD..s",
            "..DD......DD...",
        ),
        {"B": PURPLE, "D": _shade(PURPLE, 0.62), "C": "#6b4a2e", "F": "#d9dee7",
         "g": "#9fd3ff", "e": EYE, "s": CHALK},
        "#a98bfa", "#6d3fd9",
    ),
    "agy": Avatar(
        "agy", "antigravity",
        (
            "......r.......",
            "......r.......",
            "....bb.yy.....",
            "......g.......",
            "......g.......",
            "...BBBBBBBB...",
            "..BBLLBBBBBB..",
            ".BBBBBBBBBBBB.",
            ".BBBeBBBBeBBB.",
            ".BBBeBBBBeBBB.",
            ".BBBBBBBBBBBB.",
            "..BBBBBBBBBB..",
            "...DDDDDDDD...",
        ),
        {"B": BLUE, "D": _shade(BLUE, 0.62), "L": _shade(BLUE, 1.3), "e": EYE,
         "r": "#ea4335", "y": "#fbbc05", "g": "#34a853", "b": BLUE},
        "#6fa3f7", "#1f5fc9", lift=6,
    ),
}
# Antigravity's executable is agy; accept its long name too.
AVATARS["antigravity"] = AVATARS["agy"]


def avatar(name: str) -> Avatar | None:
    """The avatar for a seat, provider or ``firstchair``, or ``None``."""
    return AVATARS.get(name)


def text_color(name: str, *, dark: bool) -> str | None:
    """The color a provider's name is printed in, or ``None`` for no avatar."""
    found = AVATARS.get(name)
    if found is None:
        return None
    return found.text_dark if dark else found.text_light
