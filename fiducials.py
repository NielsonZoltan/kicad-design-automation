"""Place three top-side fiducials (Fiducial_1mm_Mask2mm) for assembly, one toward each corner in [pcb.fiducials] corners
(Series-M rev 1: every corner except the top-left, which carries the pin-1 arrow).

WHAT IT DOES
  A fiducial is a small round copper dot (here 1 mm, with a 2 mm solder-mask opening around it) that the
  pick-and-place machine's camera finds to learn exactly where the board is. Three fiducials, not in a line, let the
  pick-and-place machine correct offset, rotation and stretch. This script finds a free spot near each chosen corner
  and drops a fiducial there.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/fiducials.py --board B [--pcb F]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/fiducials.py --board hardware/<BOARD>

RULES
  Each goes to the spot nearest its corner (if a part fills the corner, e.g. rev 1's J401 at the bottom-right, it lands
  further in) where the 1 mm dot keeps its 0.6 mm pad clearance to all F.Cu copper (so the GND pour stays outside
  the 2 mm mask opening) and its courtyard clears every other part. GND_STITCH vias are ignored: rerun
  tools/stitch.py afterwards to clear them away. Board-only footprints FID1-FID3, left out of the BOM and the
  position file. Rerunning replaces them. Keep the PCB editor closed.

PSEUDOCODE
  1. Load the board. If FID* parts exist: delete them, save, re-run in a fresh process.
  2. Collect F.Cu copper (tracks, vias except GND_STITCH ones, pads), the board outline, and the front courtyards.
  3. For each corner in [pcb.fiducials] corners: try spots on a 0.1 mm grid up to 25 mm in, nearest the corner first;
     take the first spot where the dot clears copper, the edge and every courtyard.
  4. Add FID1..FID3 there (board-only, no BOM / position-file entry); save; print where they went.

board.toml: [pcb.fiducials] corners (default ["TR", "BL", "BR"]).

Generalized from Series-Infra tools/fiducials.py (cf05a56; docstring and comments synced to 7e154ee).
"""
import subprocess, sys
import pcbnew
from hwboard import STOCK_FP
from hwpcb import setup

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
LIB = STOCK_FP / "Fiducial.pretty"
CORNERS = cfg.get("fiducials", {}).get("corners", ["TR", "BL", "BR"])         # e.g. ["TR", "BL", "BR"]: FID1, FID2, FID3 in that order
# footprint name; dot radius, mask-opening radius, pad clearance, courtyard radius, edge clearance, margin (all mm)
NAME, DOT, MASK, PAD_CLR, CRT, EDGE, MARGIN = "Fiducial_1mm_Mask2mm", 0.5, 1.0, 0.6, 1.25, 0.5, 0.05
mm, MM = pcbnew.FromMM, pcbnew.ToMM           # mm -> KiCad internal units (nm), and back
# AGENT: the search for a free spot stops 25 mm from each corner (250 x 0.1 mm steps). That's half of the 50.8 mm
#   F28 board, so it's fine for anything up to ~50 mm. The fiducial footprint and clearances are KiCad stock / JLCPCB.
#   Every ref starting with FID is treated as a fiducial and replaced on rerun: don't use FID for anything else.
#   Rectangular outline assumed (corners from the Edge.Cuts bounding box).

# ---------------------------------------------------------------------------------------------------------------
# Step 1: remove old fiducials (then restart in a clean process)
# ---------------------------------------------------------------------------------------------------------------
b = pcbnew.LoadBoard(str(PCB))
# QOL: startswith("FID") would also delete any other part whose ref starts with FID; match FID1-FID3 exactly.
old = [f for f in b.GetFootprints() if f.GetReference().startswith("FID")]
if old:                                     # after deletes pcbnew's iterators come back untyped, so save and restart clean
    for f in old:
        b.Delete(f)
    b.Save(str(PCB))
    sys.exit(subprocess.run([sys.executable, __file__] + sys.argv[1:]).returncode)
# positions of the GND_STITCH vias (ignored as obstacles: stitch.py is rerun afterwards)
stitch_pos = {(i.GetPosition().x, i.GetPosition().y) for g in b.Groups() if g.GetName() == "GND_STITCH" for i in g.GetItems()}

# ---------------------------------------------------------------------------------------------------------------
# Step 2: obstacles
# ---------------------------------------------------------------------------------------------------------------
copper = []
for t in b.GetTracks():
    if t.IsOnLayer(pcbnew.F_Cu) and not (t.GetClass() == "PCB_VIA" and (t.GetPosition().x, t.GetPosition().y) in stitch_pos):
        copper.append(t.GetEffectiveShape(pcbnew.F_Cu))
for f in b.GetFootprints():
    for p in f.Pads():
        if p.IsOnLayer(pcbnew.F_Cu):
            copper.append(p.GetEffectiveShape(pcbnew.F_Cu))
outline = [d.GetEffectiveShape(pcbnew.Edge_Cuts) for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]
courtyards = [f.GetCourtyard(pcbnew.F_CrtYd) for f in b.GetFootprints()]
courtyards = [c for c in courtyards if c.OutlineCount()]

bb = b.GetBoardEdgesBoundingBox()
X0, Y0, X1, Y1 = MM(bb.GetX()), MM(bb.GetY()), MM(bb.GetRight()), MM(bb.GetBottom())


def clear(x, y):
    """True if a fiducial at (x, y) mm keeps every clearance (copper, board edge, other courtyards)."""
    c = pcbnew.VECTOR2I(mm(x), mm(y))
    dot = pcbnew.SHAPE_CIRCLE(c, mm(DOT))
    # OPTIMIZE: tests every copper shape for every candidate spot; a spatial bucket (as in stitch.py) would be much faster.
    if any(s.Collide(dot, mm(PAD_CLR + MARGIN)) for s in copper):
        return False
    if any(s.Collide(dot, mm(EDGE + MARGIN)) or s.Collide(pcbnew.SHAPE_CIRCLE(c, mm(MASK)), mm(MARGIN)) for s in outline):
        return False                                                # copper 0.5 mm off the edge, mask opening on board
    yard = pcbnew.SHAPE_CIRCLE(c, mm(CRT))
    return not any(cy.Collide(yard, 0) for cy in courtyards)


# ---------------------------------------------------------------------------------------------------------------
# Steps 3-4: nearest free spot per corner, add the footprint
# ---------------------------------------------------------------------------------------------------------------
placed = []
# corner name -> (corner x, corner y, inward x sign, inward y sign)
corner = {"TL": (X0, Y0, 1, 1), "TR": (X1, Y0, -1, 1), "BL": (X0, Y1, 1, -1), "BR": (X1, Y1, -1, -1)}
for n, (cx, cy, sx, sy) in enumerate((corner[c] for c in CORNERS), 1):
    # every offset on a 0.1 mm grid up to 25 mm in, sorted nearest-to-the-corner first
    # OPTIMIZE: this 62,500-spot list is rebuilt and re-sorted for every corner; build it once before the loop.
    spots = sorted(((i * 0.1, j * 0.1) for i in range(0, 250) for j in range(0, 250)),
                   key=lambda d: d[0] ** 2 + d[1] ** 2)
    for dx, dy in spots:
        x, y = cx + sx * dx, cy + sy * dy
        if clear(x, y):
            break
    else:
        print(f"FID{n}: no spot within 25 mm of the corner")
        continue
    f = pcbnew.FootprintLoad(str(LIB), NAME)
    f.SetReference(f"FID{n}")
    f.SetValue(NAME)
    f.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
    # board-only + excluded from BOM and position file: it is copper, not a part to buy or place
    f.SetAttributes(pcbnew.FP_SMD | pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
    f.Reference().SetVisible(False)
    b.Add(f)
    placed.append(f"FID{n} at ({x:.2f}, {y:.2f}), {dx:.1f}/{dy:.1f} mm in from the corner")
b.Save(str(PCB))
print("\n".join(placed))
