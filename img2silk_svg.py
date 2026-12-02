"""Trace a logo bitmap into a filled-outline SVG for KiCad silkscreen (File > Import > Graphics).

WHAT IT DOES
  Silkscreen is the printed ink layer on the board (part outlines, text, logos). KiCad can import a logo as vector
  outlines (SVG), but most logos come as pixel images (PNG/JPEG). This script traces the dark (or blue) shapes of
  the image into clean closed outlines, scaled to the width you want in mm.

  Marching squares on a smoothed upscale gives sub-pixel edges; Douglas-Peucker trims the points. All loops go in one
  path with fill-rule evenodd, so holes (inside of an "o", the ring around a dot) stay open. Units are mm.
    - marching squares: look at every 2x2 block of pixels; where the ink/no-ink boundary passes between them, put an
      edge point, interpolated between the pixel values (so edges land between pixels, not on them)
    - Douglas-Peucker: drop points that lie (within a tolerance) on a straight line between their neighbours
    - evenodd: a point inside an odd number of loops is filled, inside an even number is empty (that makes holes)

HOW TO RUN (from the project root, KiCad's Python; needs numpy and Pillow, which KiCad's Python has; no board.toml)
  "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/img2silk_svg.py IN OUT --width MM [--ink dark|blue] [--up N] [--crop x0,y0,x1,y1]
  --width  final logo width in mm (default 20)
  --ink    dark = black lines on white (default); blue = blue letters on a dark background
  --up     upscale factor before tracing (default 2; more = smoother edges, slower)
  --crop   x0,y0,x1,y1 in source pixels; shapes the crop cuts through are dropped

PSEUDOCODE
  1. Load the image; transparent -> white; crop; upscale and blur slightly.
  2. Turn it into an "ink amount" 0..1 per pixel (dark or blue), with a zero border so every outline closes.
  3. Marching squares at level 0.5: an edge point on every pixel edge the boundary crosses, and links between them.
  4. Walk the links into closed loops.
  5. Drop tiny loops (JPEG specks) and, with --crop, loops touching the crop border.
  6. Scale to --width mm, simplify each loop (Douglas-Peucker), write one SVG path.

Generalized from Series-Infra tools/img2silk_svg.py (cf05a56; docstring and comments synced to 7e154ee): code unchanged.
"""
import sys
sys.setrecursionlimit(100000)                       # dp() below is recursive; long outlines go deep
import numpy as np
from PIL import Image, ImageFilter

# -----------------------------------------------------------------------------------------------------------------
# Arguments (by hand: IN OUT, then optional "--key value" pairs)
# -----------------------------------------------------------------------------------------------------------------
args = sys.argv[1:]
# QOL: no argparse: no --help, and a typo like --widht is silently ignored (width falls back to 20 mm)
SRC, DST = args[0], args[1]
opt = lambda k, d: args[args.index(k) + 1] if k in args else d   # value after option k, or default d
WIDTH, INK, UP = float(opt("--width", "20")), opt("--ink", "dark"), int(opt("--up", "2"))

# -----------------------------------------------------------------------------------------------------------------
# Step 1: load, crop, upscale + blur (the blur gives in-between grey values, so edges can be placed sub-pixel)
# -----------------------------------------------------------------------------------------------------------------
im = Image.open(SRC).convert("RGBA")
im = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im).convert("RGB")   # transparent -> white
CROP = [int(c) for c in opt("--crop", "").split(",") if c]           # x0,y0,x1,y1 in source pixels
if CROP:
    im = im.crop(CROP)
im = im.resize((im.width * UP, im.height * UP), Image.LANCZOS).filter(ImageFilter.GaussianBlur(UP * 0.6))

# -----------------------------------------------------------------------------------------------------------------
# Step 2: ink amount per pixel, 0 (paper) .. 1 (ink)
# -----------------------------------------------------------------------------------------------------------------
a = np.asarray(im).astype(float)
if INK == "dark":
    v = 1 - a.mean(axis=2) / 255                                   # black lines on white
else:
    v = np.clip((a[..., 2] - a[..., 0]) / 200, 0, 1)                # blue letters on a dark background
v = np.pad(v, 1)                                                    # zero border closes every contour
H, W = v.shape
ISO = 0.5                                                           # the boundary level: half ink


# -----------------------------------------------------------------------------------------------------------------
# Step 3: marching squares
# -----------------------------------------------------------------------------------------------------------------
def cross(p, q, vp, vq):
    """Point between pixel corners p and q where the value passes ISO (linear interpolation)."""
    t = (ISO - vp) / (vq - vp)
    return p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])


inside = v > ISO
# per 2x2 cell: how many of its 4 corners are ink (0 or 4 = no boundary through it)
mixed = inside[:-1, :-1].astype(int) + inside[:-1, 1:] + inside[1:, 1:] + inside[1:, :-1]
link, pt = {}, {}           # link: edge key -> neighbouring edge keys; pt: edge key -> (x, y) crossing point
# OPTIMIZE: per-cell Python loop; slow on large images or high --up (skimage.measure.find_contours is vectorised)
for y, x in zip(*np.nonzero((mixed > 0) & (mixed < 4))):
    # corners a b / d c (clockwise from top-left) and their values
    c = {"a": (x, y), "b": (x + 1, y), "c": (x + 1, y + 1), "d": (x, y + 1)}
    val = {k: v[p[1], p[0]] for k, p in c.items()}
    # the cell's 4 sides; key ("h"/"v", row, col) is shared with the neighbouring cell, so loops join up
    edges = {"t": (("h", y, x), "a", "b"), "r": (("v", y, x + 1), "b", "c"),
             "bo": (("h", y + 1, x), "c", "d"), "l": (("v", y, x), "d", "a")}
    # sides where one end is ink and the other isn't: the boundary crosses them
    hot = [e for e, (_, p, q) in edges.items() if (val[p] > ISO) != (val[q] > ISO)]
    for e in hot:
        k, p, q = edges[e]
        pt[k] = cross(c[p], c[q], val[p], val[q])
    if len(hot) == 2:
        pairs = [hot]
    else:                                                           # saddle: the cell centre decides
        # (4 crossings: diagonal corners match, so it's ambiguous which crossings join; the average breaks the tie)
        centre = sum(val.values()) / 4 > ISO
        if (val["a"] > ISO) == centre:
            pairs = [("t", "r"), ("bo", "l")]
        else:
            pairs = [("l", "t"), ("r", "bo")]
    for e1, e2 in pairs:
        k1, k2 = edges[e1][0], edges[e2][0]
        link.setdefault(k1, []).append(k2)
        link.setdefault(k2, []).append(k1)

# -----------------------------------------------------------------------------------------------------------------
# Step 4: follow the links into closed loops
# -----------------------------------------------------------------------------------------------------------------
loops, seen = [], set()
for start in link:
    if start in seen:
        continue
    loop, prev, cur = [], None, start
    while cur not in seen:
        seen.add(cur)
        loop.append(pt[cur])
        nxt = [n for n in link[cur] if n != prev and n not in seen]
        if not nxt:
            break
        prev, cur = cur, nxt[0]
    loops.append(loop)


def dp(p, tol):
    """Douglas-Peucker: simplify an open polyline p, keeping every point farther than tol from the simplified line."""
    if len(p) < 3:
        return p
    # distance of every point from the chord first -> last
    a_, b_ = np.array(p[0]), np.array(p[-1])
    d = b_ - a_
    n = np.hypot(*d) or 1.0
    dist = [abs(d[0] * (q[1] - a_[1]) - d[1] * (q[0] - a_[0])) / n for q in p]
    i = int(np.argmax(dist))
    # all close enough: the chord alone will do; else keep the farthest point and do both halves
    if dist[i] <= tol:
        return [p[0], p[-1]]
    return dp(p[: i + 1], tol)[:-1] + dp(p[i:], tol)


def area(p):
    """Area enclosed by loop p (shoelace formula), in upscaled pixels²."""
    x, y = np.array(p).T
    return abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))) / 2


# -----------------------------------------------------------------------------------------------------------------
# Step 5: drop specks and cut shapes
# -----------------------------------------------------------------------------------------------------------------
loops = [l for l in loops if len(l) > 4 and area(l) > (2 * UP) ** 2]    # drop JPEG specks
if CROP:                                                            # drop shapes the crop cut through
    cut = lambda l: min(q[0] for q in l) < 2 or min(q[1] for q in l) < 2 or max(q[0] for q in l) > W - 3 or max(q[1] for q in l) > H - 3
    loops = [l for l in loops if not cut(l)]

# -----------------------------------------------------------------------------------------------------------------
# Step 6: scale to --width mm, simplify, write the SVG
# -----------------------------------------------------------------------------------------------------------------
# TODO: if every loop was dropped (wrong --ink, blank image) min() below fails with an unclear error; check first
xs = [q[0] for l in loops for q in l]
ys = [q[1] for l in loops for q in l]
x0, y0 = min(xs), min(ys)
s = WIDTH / (max(xs) - x0)                                          # pixels -> mm


def dp_closed(l, tol):                                              # split at the far point so DP has a real chord
    far = int(np.argmax([np.hypot(q[0] - l[0][0], q[1] - l[0][1]) for q in l]))
    return dp(l[: far + 1], tol)[:-1] + dp(l[far:] + [l[0]], tol)[:-1]


loops = [dp_closed(l, 0.35 * UP) for l in loops]                    # tolerance 0.35 source pixels
h = (max(ys) - y0) * s
# one path: "M x,y L x,y ... Z" per loop (M = move to, L = line to, Z = close)
d = " ".join("M" + " L".join(f"{(q[0] - x0) * s:.4f},{(q[1] - y0) * s:.4f}" for q in l) + " Z" for l in loops)
with open(DST, "w", encoding="utf-8") as f:
    f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH:.3f}mm" height="{h:.3f}mm" '
            f'viewBox="0 0 {WIDTH:.4f} {h:.4f}">\n<path fill="#000" fill-rule="evenodd" d="{d}"/>\n</svg>\n')
print(f"{DST}: {len(loops)} loops, {sum(map(len, loops))} points, {WIDTH:.2f} x {h:.2f} mm")
