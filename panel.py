"""Build a 1x1 production panel: the board inside a routed frame, so edge features (castellations) get cut on internal
routed edges and the frame carries tooling holes (stencil jig) and fiducials.

WHAT IT DOES
  A fab and an assembly line handle boards in "panels": the board sits inside a frame of scrap PCB, joined by small
  tabs that are snapped off after assembly. A board with castellations (half-cut plated holes on its edge, as on a
  Series-M module) or other edge features can only be made if that edge is milled ("routed") inside the panel, so it
  needs a frame even when it is built one at a time. This script draws that frame around a copy of the board.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/panel.py --board B [--pcb F]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/panel.py --board hardware/<BOARD>

  Reads the board's .kicad_pcb (never changes it) and writes <project>/panel/<name>_panel.kicad_pcb (+ .kicad_pro and
  .kicad_dru and fp-lib-table copied, so the same rules and libraries apply). Rerun after any board change. Sizes
  below come from [pcb.panel].

    frame      FRAME mm wide all round, CHANNEL mm routed gap between frame and board (router bit width)
    tabs       one diagonal bar per corner, TAB mm wide. It meets each board edge for TAB/sqrt2 mm (+ the router's inside-
               corner radius), clear of the first edge feature (Series-M rev 1: castellation half-hole 2.67 mm from the corner)
    mouse bites  BITES x BITE_D mm NPTH holes across each bar on the chamfer line where the bar meets the board: snapping
               leaves a small corner chamfer, nothing proud of the board outline
    keep-out   copper-free triangle (all layers) at each board corner, so the snap line exposes no GND pour
    tooling    TOOL_D mm NPTH holes in the four frame corners (stencil jig nubs are 1.57 mm)
    fiducials  three Fiducial_1mm_Mask2mm on the frame rails, asymmetric. The board's own FID* are left out of the panel
               (they sit on the snap lines); the board file keeps them

  board.toml: [pcb.panel] frame, channel, tab, bites, bite_d, bite_out, keepout, tool_d, fid_offset. Keep [pcb.stitch]
  tab_zone >= keepout + tab so tools/stitch.py leaves the tab corners free.

TERMS
  NPTH: non-plated through hole (a bare drilled hole, no copper).
  mouse bites: a row of small holes across a tab, so it snaps cleanly like a perforated stamp.
  fiducial: a small round copper target the pick-and-place camera uses to find the board's exact position;
      asymmetric placement means the panel can't be loaded rotated by mistake.
  tooling hole: a hole that drops onto a pin of the stencil jig to line the panel up.

PSEUDOCODE
  1. (second pass, --fill: refill zones in a fresh process and stop)
  2. Copy the board + project + rules (+ fp-lib-table) into <project>/panel/; fix the library path one folder deeper.
  3. Read the board outline from Edge.Cuts; delete it, the board's own FID* parts, and GND vias in the tab corners.
  4. Draw the frame outline and the four routed channels (ends trimmed by the corner bars).
  5. Each corner: mouse-bite holes on the chamfer line + a copper keep-out triangle.
  6. Tooling holes in the frame corners; three fiducials on the rails (asymmetric).
  7. Save; run the --fill pass; print the panel size.

Generalized from Series-Infra tools/panel.py (cf05a56; docstring and comments synced to 7e154ee).
"""
import math, shutil, subprocess, sys
import pcbnew
from hwboard import STOCK_FP, assert_closed
from hwpcb import setup

# ---------------------------------------------------------------------------------------------------------------
# Settings ([pcb.panel] in board.toml)
# ---------------------------------------------------------------------------------------------------------------
board, cfg, SRC, args = setup()
OUT = SRC.parent / "panel" / f"{SRC.stem}_panel.kicad_pcb"
FID_LIB = STOCK_FP / "Fiducial.pretty"
P = cfg["panel"]
FRAME, CHANNEL, TAB, BITES, BITE_D, BITE_OUT, KEEPOUT, TOOL_D = (P[k] for k in (
    "frame", "channel", "tab", "bites", "bite_d", "bite_out", "keepout", "tool_d"))
FID_IN = P["fid_offset"]                     # rail fiducials sit this far along the rail from the frame corner
mm, MM = pcbnew.FromMM, pcbnew.ToMM          # mm -> KiCad internal units (nm), and back
# AGENT: a 1 x 1 panel with fixed tooling-hole and rail-fiducial positions (fid_offset along the rail). On a much
#   smaller board, check that the rail fiducials don't land on the tooling holes (they sit fid_offset from the frame
#   corner, tooling holes at frame/2). It also writes <project>/panel/ next to the board. Rectangular board assumed
#   (tabs at the four corners of the Edge.Cuts bounding box); a board with notches or a non-rectangular outline needs
#   its own tab positions. Every ref starting with FID is dropped from the panel copy.
# TODO: check the rail-fiducial vs tooling-hole overlap in code (exit with a message) instead of only in this note.
V = lambda x, y: pcbnew.VECTOR2I(mm(x), mm(y))    # (x mm, y mm) -> KiCad point

# ---------------------------------------------------------------------------------------------------------------
# Step 1: second pass (fresh process): fill the zones and stop
# ---------------------------------------------------------------------------------------------------------------
if "--fill" in args:                    # second pass in a fresh process (pcbnew's iterators misbehave after deletes)
    b = pcbnew.LoadBoard(str(OUT))
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    assert_closed(OUT)          # refuse while KiCad has the project open
    b.Save(str(OUT))
    sys.exit()

# ---------------------------------------------------------------------------------------------------------------
# Step 2: copy board, project, rules and library table into panel/
# ---------------------------------------------------------------------------------------------------------------
# QOL: no lock-file check; if the panel is open in KiCad the copy is overwritten under it (check ~*.lck first).
OUT.parent.mkdir(exist_ok=True)
shutil.copyfile(SRC, OUT)
for ext in (".kicad_pro", ".kicad_dru"):
    if SRC.with_suffix(ext).exists():
        shutil.copyfile(SRC.with_suffix(ext), OUT.with_suffix(ext))
if (SRC.parent / "fp-lib-table").exists():    # same project libraries, one folder deeper
    (OUT.parent / "fp-lib-table").write_text(
        (SRC.parent / "fp-lib-table").read_text().replace("${KIPRJMOD}", "${KIPRJMOD}/.."), encoding="utf-8")
b = pcbnew.LoadBoard(str(OUT))

# ---------------------------------------------------------------------------------------------------------------
# Step 3: board outline; remove what doesn't belong in the panel
# ---------------------------------------------------------------------------------------------------------------
# board outline from its Edge.Cuts segments (not the bounding box, which includes the line width)
# TODO: duplicate of hwpcb.outline(); use that helper.
edges = [d for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]
xs = [MM(p.x) for d in edges for p in (d.GetStart(), d.GetEnd())]
ys = [MM(p.y) for d in edges for p in (d.GetStart(), d.GetEnd())]
X0, Y0, X1, Y1 = min(xs), min(ys), max(xs), max(ys)
# the outline is redrawn below as routed channels, so delete the original
for d in edges:
    b.Delete(d)
# the board's own fiducials sit on the snap lines: leave them out of the panel
for f in [f for f in b.GetFootprints() if f.GetReference().startswith("FID")]:
    b.Delete(f)
# in_tab: point within the corner keep-out triangle (+0.5 mm), measured as x + y distance from a corner
in_tab = lambda p: any(abs(MM(p.x) - cx) + abs(MM(p.y) - cy) < KEEPOUT + 0.5 for cx in (X0, X1) for cy in (Y0, Y1))
dropped = [t for t in b.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == "GND" and in_tab(t.GetPosition())]
for t in dropped:                           # stitching vias the board may still have in a tab corner (stitch now avoids them)
    b.Delete(t)


# ---- drawing helpers ----
def seg(p, q, layer=pcbnew.Edge_Cuts):
    """One 0.1 mm line from p to q (default on Edge.Cuts, i.e. a cut line)."""
    s = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(V(*p))
    s.SetEnd(V(*q))
    s.SetLayer(layer)
    s.SetWidth(mm(0.1))
    b.Add(s)


def poly(pts):
    """Closed outline through pts."""
    for p, q in zip(pts, pts[1:] + pts[:1]):
        seg(p, q)


def hole_fp(ref, value, pos, holes, d):
    """Board-only footprint of NPTH holes (positions absolute)."""
    # board-only + excluded from BOM and position files: the assembler never sees it as a part
    f = pcbnew.FOOTPRINT(b)
    f.SetReference(ref)
    f.SetValue(value)
    f.SetPosition(V(*pos))
    f.SetAttributes(pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
    f.Reference().SetVisible(False)
    f.Value().SetVisible(False)
    for i, (hx, hy) in enumerate(holes):
        p = pcbnew.PAD(f)
        p.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
        p.SetShape(pcbnew.F_Cu, pcbnew.PAD_SHAPE_CIRCLE)
        p.SetSize(pcbnew.F_Cu, V(d, d))
        p.SetDrillSize(V(d, d))
        p.SetLayerSet(p.UnplatedHoleMask())
        p.SetNumber("")
        f.Add(p)
        p.SetPosition(V(hx, hy))
    b.Add(f)


# ---------------------------------------------------------------------------------------------------------------
# Step 4: frame and routed channels
# ---------------------------------------------------------------------------------------------------------------
# frame outline
F0, F1, G0, G1 = X0 - CHANNEL - FRAME, X1 + CHANNEL + FRAME, Y0 - CHANNEL - FRAME, Y1 + CHANNEL + FRAME
poly([(F0, G0), (F1, G0), (F1, G1), (F0, G1)])

# channels: one cut-out per side, ends trimmed by the corner bars; a = how far a bar meets the board edge from the corner
a = TAB / 2 * math.sqrt(2)                                          # bar half-width TAB/2 at 45 deg
c = CHANNEL
poly([(X0 + a, Y0), (X1 - a, Y0), (X1 - a + c, Y0 - c), (X0 + a - c, Y0 - c)])          # top
poly([(X0 + a, Y1), (X1 - a, Y1), (X1 - a + c, Y1 + c), (X0 + a - c, Y1 + c)])          # bottom
poly([(X0, Y0 + a), (X0, Y1 - a), (X0 - c, Y1 - a + c), (X0 - c, Y0 + a - c)])          # left
poly([(X1, Y0 + a), (X1, Y1 - a), (X1 + c, Y1 - a + c), (X1 + c, Y0 + a - c)])          # right
# TODO: assert a (+ router corner radius) stays clear of the first edge feature (e.g. a castellation half-hole); today that is a manual check.

# ---------------------------------------------------------------------------------------------------------------
# Step 5: corners: mouse bites + copper keep-out
# ---------------------------------------------------------------------------------------------------------------
# corners: mouse bites on the chamfer line, copper keep-out on the board side
corners = [((X0, Y0), (1, 1)), ((X1, Y0), (-1, 1)), ((X0, Y1), (1, -1)), ((X1, Y1), (-1, -1))]   # (corner, inward sign)
pitch = BITE_D + 0.25                       # hole-to-hole spacing: 0.25 mm of material between bites
for n, ((cx, cy), (sx, sy)) in enumerate(corners, 1):
    # chamfer line joins (cx + sx*a, cy) and (cx, cy + sy*a); bites sit on it, nudged BITE_OUT toward the frame
    mx, my = cx + sx * a / 2 - sx * BITE_OUT / math.sqrt(2), cy + sy * a / 2 - sy * BITE_OUT / math.sqrt(2)
    ux, uy = sx / math.sqrt(2), -sy / math.sqrt(2)                 # along the chamfer line
    k = (BITES - 1) / 2                                            # centre the row of holes on (mx, my)
    hole_fp(f"MB{n}", "MouseBite", (mx, my), [(mx + (i - k) * pitch * ux, my + (i - k) * pitch * uy) for i in range(BITES)], BITE_D)
    # rule area (keep-out) on all copper layers: no tracks, vias or pour in the corner triangle
    z = pcbnew.ZONE(b)
    z.SetIsRuleArea(True)
    z.SetLayerSet(pcbnew.LSET.AllCuMask())
    z.SetDoNotAllowTracks(True)
    z.SetDoNotAllowVias(True)
    z.SetDoNotAllowZoneFills(True)
    z.SetDoNotAllowPads(False)
    z.SetDoNotAllowFootprints(False)
    z.SetZoneName(f"TAB_KEEPOUT_{n}")
    z.Outline().NewOutline()
    for p in ((cx, cy), (cx + sx * KEEPOUT, cy), (cx, cy + sy * KEEPOUT)):
        z.Outline().Append(mm(p[0]), mm(p[1]))
    b.Add(z)

# ---------------------------------------------------------------------------------------------------------------
# Step 6: tooling holes and rail fiducials
# ---------------------------------------------------------------------------------------------------------------
# tooling holes in the frame corners, fiducials on the rails (asymmetric: left-top, right-top, left-bottom)
r = FRAME / 2
for n, (x, y) in enumerate([(F0 + r, G0 + r), (F1 - r, G0 + r), (F0 + r, G1 - r), (F1 - r, G1 - r)], 1):
    hole_fp(f"TH{n}", f"Tooling_{TOOL_D}mm", (x, y), [(x, y)], TOOL_D)
for n, (x, y) in enumerate([(F0 + r, G0 + FID_IN), (F1 - r, G0 + FID_IN), (F0 + r, G1 - FID_IN)], 1):
    f = pcbnew.FootprintLoad(str(FID_LIB), "Fiducial_1mm_Mask2mm")
    f.SetReference(f"FIDP{n}")
    f.SetPosition(V(x, y))
    f.Reference().SetVisible(False)
    f.SetAttributes(pcbnew.FP_SMD | pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
    b.Add(f)

# ---------------------------------------------------------------------------------------------------------------
# Step 7: save, fill in a fresh process, report
# ---------------------------------------------------------------------------------------------------------------
assert_closed(OUT)          # refuse while KiCad has the project open
b.Save(str(OUT))
subprocess.run([sys.executable, __file__, "--fill"] + sys.argv[1:], check=True)
print(f"panel {F1 - F0:.1f} x {G1 - G0:.1f} mm -> {OUT}; tabs meet each edge for {a:.2f} mm from the corner; "
      f"dropped {len(dropped)} GND via(s) in tab corners")
