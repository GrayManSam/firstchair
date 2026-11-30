"""Draw the README banner: the agent seats in a pixel-art lineup and the wordmark.

Run from the repository root: python3 docs/assets/make_banner.py [OUT.png]
Needs Pillow. Writes docs/assets/banner.png by default.

Each avatar is an original character that nods to its maker's colors and
motifs (Claude's terracotta starburst, Codex's terminal, Grok's slash,
Copilot's pilot goggles, Antigravity floating in Google colors). None of
them reproduces a logo. Firstchair's own conductor stands on the podium.
"""

import sys

from PIL import Image, ImageDraw

W, H, S = 212, 42, 6
OUT = sys.argv[1] if len(sys.argv) > 1 else "docs/assets/banner.png"
FLOOR = 35

BG = (22, 23, 26, 255)
CHALK = (244, 241, 234, 255)
EYE = (18, 18, 20, 255)
INK = (14, 14, 16, 255)
FLOOR_C = (226, 221, 210, 255)


def rgb(h, a=255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def shade(c, f):
    return tuple(max(0, min(255, int(v * f))) for v in c[:3]) + (255,)


px: dict[tuple[int, int], tuple] = {}


def put(x, y, c):
    if 0 <= x < W and 0 <= y < H:
        px[(x, y)] = c


def rect(x, y, w, h, c):
    for i in range(w):
        for j in range(h):
            put(x + i, y + j, c)


def line(x0, y0, x1, y1, c):
    n = max(abs(x1 - x0), abs(y1 - y0))
    for k in range(n + 1):
        put(round(x0 + (x1 - x0) * k / n), round(y0 + (y1 - y0) * k / n), c)


def sprite(x, y, rows, pal):
    """Draw rows of palette letters with the bottom row at y; '.' is empty."""
    top = y - len(rows) + 1
    for j, row in enumerate(rows):
        for i, ch in enumerate(row):
            if ch != ".":
                put(x + i, top + j, pal[ch])
    return top


def sparkle(x, y, c, r=2):
    for d in range(-r, r + 1):
        put(x + d, y, c)
        put(x, y + d, c)


# ---- the floor, with a break for the podium
rect(6, FLOOR, 136, 1, FLOOR_C)

# ---- Claude: terracotta critter with a starburst
TERRA = rgb("D97757")
CLAUDE = [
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
]
sprite(10, FLOOR - 1, CLAUDE, {
    "B": TERRA, "D": shade(TERRA, 0.68), "L": shade(TERRA, 1.2), "e": EYE, "S": rgb("F0A07F"),
})

# ---- Codex: a little robot whose face is a terminal
FRAME = rgb("E6E7EA")
CODEX = [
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
]
sprite(30, FLOOR - 1, CODEX, {
    "W": FRAME, "D": shade(FRAME, 0.62), "S": rgb("121418"), "g": rgb("7DF0C2"), "A": rgb("9A9CA3"),
})

# ---- Grok: near-black, with a white slash for a sash
GROK_C = rgb("2E3036")
GROK = [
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
]
sprite(84, FLOOR - 1, GROK, {
    "K": GROK_C, "R": rgb("50535C"), "w": CHALK, "W": CHALK,
})

# ---- Copilot: GitHub purple, pilot cap and goggles
PURPLE = rgb("8B5CF6")
COPILOT = [
    "...CCCCCCCC...",
    "..CCCCCCCCCC..",
    ".CCCCCCCCCCCC.",
    ".BBBBBBBBBBBB.",
    "BFFFFBBBBFFFFB",
    "BFggFBBBBFggFB",
    "BFgeFFFFFFgeFB",
    "BFFFFBBBBFFFFB",
    "BBBBBBBBBBBBBB",
    ".BBBBBBBBBBBB.",
    ".BBBBBBBBBBBBss",
    ".DDDDDDDDDDDs.s",
    "..DD......DD..s",
    "..DD......DD...",
]
sprite(104, FLOOR - 1, COPILOT, {
    "B": PURPLE, "D": shade(PURPLE, 0.62), "C": rgb("6B4A2E"), "F": rgb("D9DEE7"),
    "g": rgb("9FD3FF"), "e": EYE, "s": CHALK,
})

# ---- Antigravity: Google blue, hovering, a four-color sparkle on top
BLUE = rgb("4285F4")
AGY = [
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
]
sprite(124, FLOOR - 7, AGY, {
    "B": BLUE, "D": shade(BLUE, 0.62), "L": shade(BLUE, 1.3), "e": EYE,
    "r": rgb("EA4335"), "y": rgb("FBBC05"), "g": rgb("34A853"), "b": rgb("4285F4"),
})
# hover lines and a shadow on the floor
for dx, dy in ((3, 0), (6, 2), (9, 0), (12, 2)):
    rect(124 + dx, FLOOR - 5 + dy, 1, 1, shade(BLUE, 0.45))
rect(126, FLOOR - 1, 10, 1, shade(BG, 0.55))

# ---- Firstchair's conductor on the podium
BRASS = rgb("F2AA3C")
CONDUCTOR = [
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
]
CX = 57
PODIUM_TOP = FLOOR - 3
sprite(CX, PODIUM_TOP - 1, CONDUCTOR, {
    "B": BRASS, "D": shade(BRASS, 0.66), "L": shade(BRASS, 1.25), "e": EYE,
    "k": INK, "r": rgb("B2342C"), "w": CHALK,
})
cy = PODIUM_TOP - len(CONDUCTOR)          # top row of the conductor
# raised arm and baton
for k in range(1, 3):
    put(CX - k, cy + 10 - k, BRASS)
line(CX - 3, cy + 7, CX - 9, cy + 1, CHALK)
sparkle(CX - 11, cy - 1, BRASS)
# podium
rect(CX - 3, PODIUM_TOP, 20, 3, rgb("3A3530"))
rect(CX - 3, PODIUM_TOP, 20, 1, rgb("5A5148"))
rect(CX + 4, PODIUM_TOP + 1, 6, 1, BRASS)   # a brass plate

# ---- floating code glyphs instead of music
GLYPHS = {
    "lt": ["..#", ".#.", "#..", ".#.", "..#"],
    "gt": ["#..", ".#.", "..#", ".#.", "#.."],
    "sl": ["..#", "..#", ".#.", "#..", "#.."],
    "lb": [".##", ".#.", "#..", ".#.", ".##"],
    "rb": ["##.", ".#.", "..#", ".#.", "##."],
    "dl": [".##", "##.", ".#.", ".##", "##."],
    "us": ["...", "...", "...", "...", "###"],
}


def code(x, y, seq, c):
    for g in seq:
        for j, row in enumerate(GLYPHS[g]):
            for i, ch in enumerate(row):
                if ch == "#":
                    put(x + i, y + j, c)
        x += 4


code(6, 6, ("lt", "sl", "gt"), shade(TERRA, 0.75))
code(32, 3, ("lb", "rb"), shade(FRAME, 0.55))
code(96, 4, ("dl", "us"), shade(PURPLE, 0.85))
code(126, 6, ("lt", "gt"), shade(BLUE, 0.8))

# ---- wordmark: chunky lowercase, 2-px stems, rows 0-9 (x-height rows 3-9)
G = {
    "f": ["..###", ".##..", ".##..", "#####", ".##..", ".##..", ".##..", ".##..", ".##..", ".##.."],
    "i": ["##", "##", "..", "##", "##", "##", "##", "##", "##", "##"],
    "r": ["....", "....", "....", "##.##", "####.", "##...", "##...", "##...", "##...", "##..."],
    "s": ["......", "......", "......", ".#####", "##....", "##....", ".####.", "....##", "....##", "#####."],
    "t": [".....", ".##..", ".##..", "#####", ".##..", ".##..", ".##..", ".##..", ".##..", "..###"],
    "c": ["......", "......", "......", ".#####", "##....", "##....", "##....", "##....", "##....", ".#####"],
    "h": ["##....", "##....", "##....", "#####.", "##..##", "##..##", "##..##", "##..##", "##..##", "##..##"],
    "a": ["......", "......", "......", ".####.", "....##", ".#####", "##..##", "##..##", "##..##", ".#####"],
}
WORD = "firstchair"
gap = 1
width = sum(max(len(r) for r in G[ch]) for ch in WORD) + gap * (len(WORD) - 1)
WX = 146 + (W - 146 - 4 - width) // 2
WY = 14
shadow = set()
x = WX
for ch in WORD:
    rows = G[ch]
    for j, row in enumerate(rows):
        for i, c in enumerate(row):
            if c == "#":
                put(x + i, WY + j, CHALK)
                shadow.add((x + i + 1, WY + j + 1))
    x += max(len(r) for r in rows) + gap
for p in shadow:
    if p not in px:
        px[p] = (46, 44, 42, 255)
first_w = sum(max(len(r) for r in G[c]) for c in "first") + gap * 4
rect(WX, WY + 12, first_w, 1, BRASS)

# ---- render
img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
mask = Image.new("L", img.size, 0)
ImageDraw.Draw(mask).rounded_rectangle([0, 0, W * S - 1, H * S - 1], radius=30, fill=255)
base = Image.new("RGBA", img.size, BG)


def cells(layer, test, color):
    d = ImageDraw.Draw(layer)
    for gy in range(H):
        for gx in range(W):
            if test(gx, gy):
                d.rectangle([gx * S, gy * S, gx * S + S - 1, gy * S + S - 1], fill=color)


# stepped halo behind the conductor and a pool of light on the floor
hx, hy = CX + 6, 18
for r, al in ((19, 10), (14, 12), (10, 16)):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    cells(layer, lambda gx, gy, r=r: (gx - hx) ** 2 + (gy - hy) ** 2 <= r * r, (255, 205, 120, al))
    base = Image.alpha_composite(base, layer)
pool = Image.new("RGBA", img.size, (0, 0, 0, 0))
cells(pool, lambda gx, gy: ((gx - hx) / 18) ** 2 + ((gy - FLOOR) / 3) ** 2 <= 1, (255, 205, 120, 30))
base = Image.alpha_composite(base, pool)

d = ImageDraw.Draw(base)
for (gx, gy), c in px.items():
    d.rectangle([gx * S, gy * S, gx * S + S - 1, gy * S + S - 1], fill=c)
img.paste(base, (0, 0), mask)
img.save(OUT)
print(OUT, img.size)
