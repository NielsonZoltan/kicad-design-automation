"""Shared helpers for the board maps (weak_map.py, prox_map.py, ...): copper layer names, a 0.1 mm raster grid of the
board, in-memory zone fill and the GND tie points. A library, not a command.

WHAT IT DOES
  copper_layers(b): the board's copper layers in stack order as (KiCad layer id, "L1".."Ln"), top = L1.
  Grid(b): the board outline + 0.2 mm as a 2-D True/False array (0.1 mm squares) with painters for a capsule (a track,
    via or pad outline: a line segment with a radius) and a polygon set (zone fill, with holes).
  fill(b): fill every zone in memory (the file is never written).
  gnd_points(b, net): the points that tie inner-layer fill to a net (its vias and through-hole pads).

HOW TO USE (KiCad's Python)
  import pcb_grid as PG
  b = pcbnew.LoadBoard(path); PG.fill(b); g = PG.Grid(b); m = g.blank(); g.capsule(m, x1, y1, x2, y2, r)

PSEUDOCODE
  Grid: bounding box of Edge.Cuts + 0.2 mm, columns / rows every G mm. capsule(): distance of each grid point (inside
  the capsule's bounding box only) to the segment <= r. polyset(): even-odd scanline fill of every outline and hole.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/gnd_study.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard); same numbers on that board.
"""
import math
import numpy as np
import pcbnew

MM, NM = pcbnew.ToMM, pcbnew.FromMM
G = 0.1                                     # raster step (mm)


def copper_layers(b):
    """[(layer id, 'L1'), ...] for the board's enabled copper layers, top to bottom."""
    return [(lid, f"L{i}") for i, lid in enumerate(b.GetEnabledLayers().CuStack(), 1)]


def fill(b):
    """Fill all zones in memory (connectivity first, so KiCad knows which copper belongs to which net)."""
    b.BuildConnectivity()
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())


def gnd_points(b, net):
    """Vias + through-hole pads of net code `net`: everything that ties inner-layer fill together."""
    pts = [(MM(t.GetPosition().x), MM(t.GetPosition().y)) for t in b.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetCode() == net]
    pts += [(MM(p.GetPosition().x), MM(p.GetPosition().y)) for f in b.GetFootprints() for p in f.Pads()
            if p.GetNetCode() == net and p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
    return pts


def pad_capsule(p):
    """A pad approximated as a capsule over its bounding box (long axis = the capsule's line): (x1, y1, x2, y2, r)."""
    bb = p.GetBoundingBox()
    l, tp, r, bt = MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())
    cx, cy, hw, hh = (l + r) / 2, (tp + bt) / 2, (r - l) / 2, (bt - tp) / 2
    return (cx - hw + hh, cy, cx + hw - hh, cy, hh) if hw > hh else (cx, cy - hh + hw, cx, cy + hh - hw, hw)


class Grid:
    """The board as a 2-D array of G mm squares, indexed [row (y), column (x)]."""

    def __init__(s, b):
        bb = b.GetBoardEdgesBoundingBox()
        s.x0, s.y0 = MM(bb.GetLeft()) - 0.2, MM(bb.GetTop()) - 0.2
        s.x1, s.y1 = MM(bb.GetRight()) + 0.2, MM(bb.GetBottom()) + 0.2
        s.nx, s.ny = int((s.x1 - s.x0) / G) + 1, int((s.y1 - s.y0) / G) + 1
        s.xs = s.x0 + np.arange(s.nx) * G
        s.ys = s.y0 + np.arange(s.ny) * G
        s.edge = (MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom()))

    def blank(s):
        return np.zeros((s.ny, s.nx), bool)

    def capsule(s, m, x1, y1, x2, y2, r):
        """Set True in m every point within r mm of the segment (x1,y1)-(x2,y2)."""
        i0, i1 = max(0, int((min(x1, x2) - r - s.x0) / G)), min(s.nx - 1, int((max(x1, x2) + r - s.x0) / G) + 1)
        j0, j1 = max(0, int((min(y1, y2) - r - s.y0) / G)), min(s.ny - 1, int((max(y1, y2) + r - s.y0) / G) + 1)
        if i0 > i1 or j0 > j1:
            return
        X, Y = np.meshgrid(s.xs[i0:i1 + 1], s.ys[j0:j1 + 1])
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        t = np.clip(((X - x1) * dx + (Y - y1) * dy) / L2, 0, 1) if L2 > 0 else 0
        m[j0:j1 + 1, i0:i1 + 1] |= np.hypot(X - (x1 + t * dx), Y - (y1 + t * dy)) <= r

    def polyset(s, ps):
        """Even-odd scanline raster of a SHAPE_POLY_SET (holes come out empty)."""
        E = []
        for i in range(ps.OutlineCount()):
            for ch in [ps.COutline(i)] + [ps.CHole(i, h) for h in range(ps.HoleCount(i))]:
                P = [(MM(p.x), MM(p.y)) for p in ch.CPoints()]
                E += [(P[k][0], P[k][1], P[(k + 1) % len(P)][0], P[(k + 1) % len(P)][1]) for k in range(len(P))]
        m = s.blank()
        if not E:
            return m
        E = np.array(E)
        ya, yb = E[:, 1], E[:, 3]
        for j, y in enumerate(s.ys):
            sel = ((ya <= y) & (yb > y)) | ((yb <= y) & (ya > y))
            if not sel.any():
                continue
            e = E[sel]
            x = np.sort(e[:, 0] + (y - e[:, 1]) * (e[:, 2] - e[:, 0]) / (e[:, 3] - e[:, 1]))
            for xa, xb in zip(x[0::2], x[1::2]):
                i0, i1 = int(math.ceil((xa - s.x0) / G)), int(math.floor((xb - s.x0) / G))
                if i1 >= i0:
                    m[j, max(0, i0):min(s.nx, i1 + 1)] = True
        return m
