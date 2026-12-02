"""Picture of the GND fill per layer: where it is weak. Read-only on the board (fills a copy in memory).

WHAT IT DOES
  After zone fill, the GND copper on each layer is cut into pieces ("islands") by the tracks. A piece is only as good as
  its ties to the GND net (GND vias / GND pads): fill far from any via, or an island with 0-1 ties, is barely grounded
  and can act as a small antenna. This script draws one picture panel per copper layer to show where that is.
  Per copper layer, one panel:
    grey   = GND fill within RADIUS of a GND via / GND through-hole pad (well stitched)
    peach  = GND fill farther than RADIUS from any (poorly stitched)
    weak islands (a fill piece tied down by 0-1 GND vias / pads), coloured by what to do about them (severity()):
      red    = FIX:   floating (0 ties) and >= 1 mm², or 1 tie and >= --fix-area mm² (an antenna worth a via)
      purple = CHECK: 1 tie, 1 mm² to --fix-area (add a via if one fits easily, else accept)
      pink   = LEAVE: slivers under 1 mm² (unnumbered)
    dark   = other copper on the layer (tracks, pads), black dots = GND vias
  Writes weak_map.png + weak_islands.md (number, layer, area, centre x/y for KiCad's Go to).

HOW TO RUN (board repo root, KiCad's Python; read-only, safe while KiCad has the board open)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/weak_map.py --board hardware/<board> [pcb] [-o out_dir]
      [--net GND] [--radius 3.0] [--fix-area 3.0]
  pcb          : board file (default: the board's .kicad_pcb)
  -o / --out   : output folder (default: maps/ next to the board)
  --net GND    : the plane net
  --radius 3.0 : mm from a tie that still counts as "well stitched"
  --fix-area 3.0 : mm², a 1-tie island this big or bigger is FIX (red), smaller is CHECK (purple)

PSEUDOCODE
  1. Load the board, build the 0.1 mm grid (pcb_grid.Grid), fill all zones in memory, list every tie point.
  2. For each copper layer L1..Ln (raster_layer):
       paint the GND fill; for each fill island count its ties (GND vias / PTH pads, plus GND SMD pads on this layer)
         0-1 ties -> weak: record its mask, area, ties and centre; severity() gives FIX / CHECK / LEAVE
       paint the "covered" area: a disc of RADIUS around every tie
       paint other-net copper (tracks, vias, pads) on this layer
  3. Colour a panel image from those masks (weak islands in their severity colour), draw the board edge, GND via
     dots, and number the weak islands >= 1 mm²
     (largest first, numbers count up across all layers).
  4. Paste the panels into one sheet (2 wide, for a split screen next to KiCad) with a legend; save weak_map.png.
  5. Write weak_islands.md (table of the numbered islands) and print it.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/weak_map.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard): same table and picture on that board.
"""
import argparse, math, sys
from pathlib import Path
import numpy as np
import pcbnew
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
import pcb_grid as GS  # noqa: E402  (grid raster, zone fill, tie points, copper layer names)

# Improvement points (pick up when they get in your way):
# QOL: island numbers change between runs (sorted by area); key them by layer + centre so a fix list stays valid.
# TODO: mark the copper that cuts each weak island off (the cheapest track to nudge).
# QOL: --layers and a per-layer PNG option for close-ups.

MM, NM = pcbnew.ToMM, pcbnew.FromMM   # KiCad internal units (nm) <-> mm
PX = 12  # pixels per mm (grid is 0.1 mm -> downsampled by nearest)
# Colours (R, G, B) for each kind of area in the picture
COL = dict(bg=(255, 255, 255), board=(245, 245, 240), good=(180, 190, 205), far=(255, 215, 170),
           FIX=(220, 30, 30), CHECK=(140, 70, 210), LEAVE=(245, 170, 185),
           cu=(70, 70, 80), via=(0, 0, 0), edge=(0, 0, 0))


def severity(i, fix_area):
    """FIX / CHECK / LEAVE for one weak island (dict with area mm², ties). Suggested (Claude) thresholds: a floating piece
    is an antenna whatever its size; a 1-tie piece matters once it is big enough to carry return current or pick up."""
    if i["area"] < 1.0:
        return "LEAVE"
    if i["ties"] == 0 or i["area"] >= fix_area:
        return "FIX"
    return "CHECK"


# ---------------------------------------------------------------------------------------------------------------
# Step 2: masks for one layer
# ---------------------------------------------------------------------------------------------------------------
def raster_layer(b, grid, lid, gnd, pts, radius):
    """Masks (True/False per 0.1 mm grid point) for layer lid:
    fill = GND fill, weak = weak islands, cov = within radius of a tie, cu = other-net copper; plus the weak-island list."""
    fill = grid.blank()
    weak = grid.blank()
    islands = []
    # ties on this layer = the through ones (pts) + GND surface-mount pads that sit on this layer
    lpts = pts + [(MM(p.GetPosition().x), MM(p.GetPosition().y)) for f in b.GetFootprints() for p in f.Pads()
                  if p.GetNetCode() == gnd and p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD and p.IsOnLayer(lid)]

    # GND fill, island by island
    for z in b.Zones():
        if z.GetNetCode() != gnd or not z.IsOnLayer(lid):
            continue
        ps = z.GetFilledPolysList(lid)
        for i in range(ps.OutlineCount()):                    # each outline = one island
            # rasterise this island (outline minus its holes) onto the grid
            one = pcbnew.SHAPE_POLY_SET()
            one.AddOutline(ps.COutline(i))
            for h in range(ps.HoleCount(i)):
                one.AddHole(ps.CHole(i, h), 0)
            m = grid.polyset(one)
            fill |= m
            # count the ties inside the island's outline
            ch = ps.COutline(i)
            n = sum(1 for x, y in lpts if ch.PointInside(pcbnew.VECTOR2I(NM(x), NM(y))))
            if n <= 1 and m.any():
                weak |= m
                jj, ii = np.nonzero(m)
                islands.append(dict(area=round(m.sum() * GS.G * GS.G, 1), x=round(float(grid.xs[ii].mean()), 2),
                                    y=round(float(grid.ys[jj].mean()), 2), ties=n, m=m))

    # "covered" = within radius of a tie (capsule with equal ends = a disc)
    cov = grid.blank()
    for x, y in pts:
        grid.capsule(cov, x, y, x, y, radius)

    # other-net copper on this layer (capsule = a line segment with a radius, i.e. a track's copper outline)
    cu = grid.blank()
    for t in b.GetTracks():
        if t.GetNetCode() == gnd:
            continue
        if t.GetClass() == "PCB_VIA":
            if t.IsOnLayer(lid):
                x, y = MM(t.GetPosition().x), MM(t.GetPosition().y)
                grid.capsule(cu, x, y, x, y, MM(t.GetWidth(pcbnew.F_Cu)) / 2)
        elif t.GetLayer() == lid:
            grid.capsule(cu, MM(t.GetStart().x), MM(t.GetStart().y), MM(t.GetEnd().x), MM(t.GetEnd().y), MM(t.GetWidth()) / 2)
    for f in b.GetFootprints():
        for p in f.Pads():
            if p.GetNetCode() == gnd or not p.IsOnLayer(lid):
                continue
            # pad approximated as a capsule over its bounding box (long axis = the capsule's line)
            bb = p.GetBoundingBox()
            l, tp, r, bt = MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())
            cx, cy, hw, hh = (l + r) / 2, (tp + bt) / 2, (r - l) / 2, (bt - tp) / 2
            if hw > hh:
                grid.capsule(cu, cx - hw + hh, cy, cx + hw - hh, cy, hh)
            else:
                grid.capsule(cu, cx, cy - hh + hw, cx, cy + hh - hw, hw)
    return fill, weak, cov, cu, islands


# ---------------------------------------------------------------------------------------------------------------
# Main: steps 1-5
# ---------------------------------------------------------------------------------------------------------------
def main():
    from hwboard import load as load_board
    board, args = load_board()
    ap = argparse.ArgumentParser()
    ap.add_argument("board", nargs="?", default=str(board.pcb))
    ap.add_argument("-o", "--out")
    ap.add_argument("--net", default="GND")
    ap.add_argument("--radius", type=float, default=3.0)
    ap.add_argument("--fix-area", type=float, default=3.0)
    a = ap.parse_args(args)
    out = Path(a.out) if a.out else Path(a.board).parent / "maps"
    out.mkdir(parents=True, exist_ok=True)

    # Step 1: load, grid, fill zones (in memory only; the board file is never saved), GND tie points
    b = pcbnew.LoadBoard(a.board)
    grid = GS.Grid(b)
    GS.fill(b)
    gnd = b.FindNet(a.net).GetNetCode()
    pts = GS.gnd_points(b, gnd)                               # every GND via / GND through-hole pad
    l, t, r, bt = grid.edge                                   # board edge: left, top, right, bottom (mm)
    font = ImageFont.load_default(size=14) if hasattr(ImageFont, "load_default") else None
    big = ImageFont.load_default(size=22)
    panels, rows, k = [], [], 0                               # k = running island number across layers

    for lid, name in GS.copper_layers(b):
        # Step 2: masks for this layer
        fill, weak, cov, cu, isl = raster_layer(b, grid, lid, gnd, pts, a.radius)

        # Step 3: colour the panel; later colours paint over earlier ones (other copper ends on top)
        img = np.zeros((grid.ny, grid.nx, 3), np.uint8)
        img[:] = COL["bg"]
        X, Y = np.meshgrid(grid.xs, grid.ys)
        inside = (X >= l) & (X <= r) & (Y >= t) & (Y <= bt)
        img[inside] = COL["board"]
        img[fill & cov] = COL["good"]
        img[fill & ~cov] = COL["far"]
        for i in isl:
            i["sev"] = severity(i, a.fix_area)
            img[i.pop("m")] = COL[i["sev"]]
        img[cu] = COL["cu"]
        im = Image.fromarray(img).resize((int(grid.nx * GS.G * PX), int(grid.ny * GS.G * PX)), Image.NEAREST)
        d = ImageDraw.Draw(im)

        def P(x, y): return ((x - grid.x0) * PX, (y - grid.y0) * PX)   # board mm -> picture pixels

        d.rectangle([P(l, t), P(r, bt)], outline=COL["edge"], width=2)
        for x, y in pts:
            cx, cy = P(x, y)
            d.ellipse([cx - 2.5, cy - 2.5, cx + 2.5, cy + 2.5], fill=COL["via"])
        # number the weak islands, largest first; slivers under 1 mm² are left unnumbered
        for i in sorted(isl, key=lambda s: -s["area"]):
            if i["area"] < 1.0:
                continue
            k += 1
            i["n"] = k
            rows.append((k, name, i))
            cx, cy = P(i["x"], i["y"])
            d.text((cx, cy), str(k), fill=(255, 255, 255), font=font, anchor="mm", stroke_width=2, stroke_fill=COL[i["sev"]])
        d.text((8, 6), f"{name}  weak {sum(i['area'] for i in isl):.0f} mm2  far>{a.radius:g}mm {(fill & ~cov).sum() * GS.G**2:.0f} mm2",
               fill=(0, 0, 0), font=big)
        panels.append(im)

    # Step 4: one sheet, 2 panels wide (tall: sits beside KiCad in a split screen), legend underneath.
    # Order: L1 L2 / L3 L4 / ...
    w, h = panels[0].size
    nrow = (len(panels) + 1) // 2
    sheet = Image.new("RGB", (w * 2, h * nrow + 70), COL["bg"])
    for i, im in enumerate(panels):
        sheet.paste(im, ((i % 2) * w, (i // 2) * h))
    d = ImageDraw.Draw(sheet)
    d.text((8, h * nrow + 8), "weak island (0-1 ties): red = FIX (floating, or 1 tie and >= %g mm2)   purple = CHECK (1 tie, 1-%g mm2)   pink = LEAVE (< 1 mm2)"
           % (a.fix_area, a.fix_area), fill=(0, 0, 0), font=big)
    d.text((8, h * nrow + 38), "grey = stitched fill   peach = fill > %g mm from a %s via   dark = other copper   dots = %s vias" % (a.radius, a.net, a.net),
           fill=(0, 0, 0), font=big)
    sheet.save(out / "weak_map.png")

    # Step 5: island table
    md = [f"# Weak {a.net} islands", "", f"Board `{Path(a.board).name}`. Numbers match `weak_map.png`. Islands under 1 mm² not numbered.", "",
          f"Severity: FIX = floating (0 ties) or 1 tie and >= {a.fix_area:g} mm²; CHECK = 1 tie, smaller. FIX first.", "",
          "| # | Severity | Layer | Area mm² | Ties | Centre (x, y) |", "|---|---|---|---|---|---|"]
    order = {"FIX": 0, "CHECK": 1, "LEAVE": 2}
    md += [f"| {n} | {i['sev']} | {lay} | {i['area']} | {i['ties']} | {i['x']}, {i['y']} |"
           for n, lay, i in sorted(rows, key=lambda r: (order[r[2]['sev']], r[0]))]
    (out / "weak_islands.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    print(f"wrote {out / 'weak_map.png'}")


if __name__ == "__main__":
    main()
