"""Draw the README banner: a pixel-art note ensemble on a staff and the wordmark.

Run from the repository root: python3 docs/assets/make_banner.py [OUT.png]
Needs Pillow. Writes docs/assets/banner.png by default.
"""
import sys

from PIL import Image, ImageDraw

W, H, S = 192, 50, 6          # grid size and pixel scale
OUT = sys.argv[1] if len(sys.argv) > 1 else "docs/assets/banner.png"

BG = (22, 23, 26, 255)
STAFF = (58, 62, 68, 255)
CHALK = (244, 241, 234, 255)
EYE = (20, 20, 22, 255)
INK = (16, 16, 18, 255)

def shade(c, f):
    return tuple(int(v * f) for v in c[:3]) + (255,)

px: dict[tuple[int, int], tuple] = {}
def put(x, y, c):
    if 0 <= x < W and 0 <= y < H:
        px[(x, y)] = c

def rect(x, y, w, h, c):
    for i in range(w):
        for j in range(h):
            put(x + i, y + j, c)

def line(x0, y0, x1, y1, c, t=1):
    n = max(abs(x1 - x0), abs(y1 - y0))
    for k in range(n + 1):
        x = round(x0 + (x1 - x0) * k / n)
        y = round(y0 + (y1 - y0) * k / n)
        rect(x, y, 1, t, c)

# ---- staff (drawn first, sprites cover it)
STAFF_LINES = (21, 27, 33, 39, 45)
for y in STAFF_LINES:
    rect(4, y, 112, 1, STAFF)
rect(4, 21, 1, 25, STAFF)
rect(115, 21, 1, 25, STAFF); rect(113, 21, 1, 25, STAFF)

HEAD = [
    ".....######..",
    "...##########",
    ".############",
    "#############",
    "#############",
    "############.",
    "###########..",
    ".#########...",
    "...######....",
]

def note(x, y, color, stem=12):
    """Head top-left at (x, y); returns the stem's top (x, y)."""
    dark = shade(color, 0.62)
    light = tuple(min(255, int(v * 1.22)) for v in color[:3]) + (255,)
    for j, row in enumerate(HEAD):
        for i, ch in enumerate(row):
            if ch == "#":
                c = color
                if j >= 6 and i <= 6 or (i == 0 and j >= 3):
                    c = dark
                elif j <= 1 and 4 <= i <= 8:
                    c = light
                put(x + i, y + j, c)
    # eyes: 2x2 with a glint
    for ex in (x + 3, x + 7):
        rect(ex, y + 3, 2, 2, EYE)
        put(ex, y + 3, CHALK)
    rect(x + 5, y + 6, 3, 1, shade(color, 0.45))
    # stem on the right
    top = y + 3 - stem
    rect(x + 11, top, 2, stem, color)
    return x + 11, top

def beam(a, b, color, rows=(0,)):
    x0, y0 = a; x1, y1 = b[0] + 1, b[1]
    for x in range(x0, x1 + 1):
        y = round(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
        for r in rows:
            rect(x, y + r, 1, 2, color)

def mini_note(x, y, c):
    for (i, j) in [(2, 0), (3, 0), (2, 1), (4, 1), (2, 2), (2, 3), (0, 3), (1, 3), (0, 4), (1, 4)]:
        put(x + i, y + j, c)

def sparkle(x, y, c):
    for d in (-2, -1, 1, 2):
        put(x + d, y, c); put(x, y + d, c)
    put(x, y, c)

# ---- the ensemble
TEAL = (95, 163, 154, 255)
VIOLET = (154, 134, 201, 255)
BRASS = (242, 170, 60, 255)
ROSE = (208, 122, 110, 255)
SAGE = (141, 179, 106, 255)

# left pair: beamed eighths, rising
a = note(8, 32, TEAL)
b = note(27, 28, VIOLET)
beam(a, b, shade(VIOLET, 0.85))

# right pair: beamed sixteenths, falling
d = note(77, 25, ROSE)
e = note(96, 30, SAGE)
beam(d, e, shade(ROSE, 0.85), rows=(0, 3))

# the first chair: conductor quarter note in the spotlight
CX, CY = 52, 19
s = note(CX, CY, BRASS, stem=13)
# top hat
rect(CX + 3, CY - 1, 8, 1, INK)            # brim
rect(CX + 4, CY - 6, 6, 5, INK)            # crown
rect(CX + 4, CY - 2, 6, 1, (178, 52, 44, 255))  # band
# arm + baton raised to the left, sparkle at the tip
for k in range(1, 4):
    put(CX - k, CY + 5 - k, BRASS)
line(CX - 4, CY + 1, CX - 10, CY - 7, CHALK)
sparkle(CX - 12, CY - 9, BRASS)
# a small dais
rect(CX - 3, 47, 19, 1, shade(BRASS, 0.75))

# floating notes around the ensemble
mini_note(7, 12, shade(TEAL, 0.8))
mini_note(20, 6, shade(VIOLET, 0.75))
mini_note(98, 6, shade(ROSE, 0.8))
mini_note(110, 12, shade(SAGE, 0.75))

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
WX = 122 + (W - 122 - 4 - width) // 2
WY = 18
x = WX
for ch in WORD:
    rows = G[ch]
    gw = max(len(r) for r in rows)
    for j, row in enumerate(rows):
        for i, c in enumerate(row):
            if c == "#":
                put(x + i, WY + j, CHALK)
                # drop shadow
                if (x + i + 1, WY + j + 1) not in px:
                    px.setdefault((x + i + 1, WY + j + 1), (0, 0, 0, 0))
    x += gw + gap
# replace placeholder shadows with a real shadow color where not covered by letters
for k, v in list(px.items()):
    if v == (0, 0, 0, 0):
        px[k] = (46, 44, 42, 255)
# brass underline: the "first" in first chair
first_w = sum(max(len(r) for r in G[c]) for c in 'first') + gap * 4
rect(WX, WY + 12, first_w, 1, BRASS)

# ---- render
img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
mask = Image.new("L", img.size, 0)
ImageDraw.Draw(mask).rounded_rectangle([0, 0, W * S - 1, H * S - 1], radius=30, fill=255)
base = Image.new("RGBA", img.size, BG)
glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
gd = ImageDraw.Draw(glow)
# stepped pixel halo around the conductor
hx, hy = 59, 22
for r, al in ((21, 10), (16, 12), (11, 16)):
    for gy in range(H):
        for gx in range(W):
            if (gx - hx) ** 2 + ((gy - hy) * 1.0) ** 2 <= r * r:
                gd.rectangle([gx * S, gy * S, gx * S + S - 1, gy * S + S - 1], fill=(255, 205, 120, al))
    glow = Image.alpha_composite(Image.new("RGBA", img.size, (0, 0, 0, 0)), glow)
    layer = glow; glow = Image.new("RGBA", img.size, (0, 0, 0, 0)); gd = ImageDraw.Draw(glow)
    base = Image.alpha_composite(base, layer)
pool = Image.new("RGBA", img.size, (0, 0, 0, 0))
pd = ImageDraw.Draw(pool)
for gx in range(W):
    for gy in range(44, 50):
        if ((gx - 58) / 16) ** 2 + ((gy - 47) / 2.6) ** 2 <= 1:
            pd.rectangle([gx * S, gy * S, gx * S + S - 1, gy * S + S - 1], fill=(255, 205, 120, 34))
glow = Image.alpha_composite(glow, pool)
base = Image.alpha_composite(base, glow)
d = ImageDraw.Draw(base)
for (x, y), c in px.items():
    d.rectangle([x * S, y * S, x * S + S - 1, y * S + S - 1], fill=c)
img.paste(base, (0, 0), mask)
img.save(OUT)
print(OUT, img.size)
