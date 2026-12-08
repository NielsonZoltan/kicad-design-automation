"""Stitch the F.Cu and B.Cu GND pours together with extra GND vias wherever one fits.

WHAT IT DOES
  F.Cu and B.Cu are both GND pours (copper fills). A "stitching via" is a via whose only job is to tie GND on one
  layer to GND on another. Many of them, spread evenly, keep the two pours at the same potential everywhere, give
  return currents a short path, and stop pieces of pour from acting as small antennas. This script drops one
  wherever a via fits, at least --pitch apart.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/stitch.py --board B [--pcb F] [--pitch MM] [--remove]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/stitch.py --board hardware/<BOARD>
  --pitch MM   minimum spacing between GND vias (default: board.toml [pcb.stitch] pitch)
  --remove     only delete the GND_STITCH group
  --pcb F      work on another .kicad_pcb with the same board.toml settings

RULES (a spot on the 0.25 mm grid takes a Default-class via, e.g. 0.5/0.25, when it is:)
  - clear of every pad, every via, and every non-GND track on all four layers by the net-class clearance (or the
    item's own, if larger) + MARGIN,
  - outside every part's courtyard except the main IC's (tented vias under a QFP body are fine) and the fixed parts'
    ([pcb] fixed_refs: castellation rows, whose pads are the only limit), 0.5 mm from the edge,
  - out of the four corner triangles where the panel's tabs break off ([pcb.stitch] tab_zone),
  - at least --pitch (default 1.5 mm) from any other GND via, old or new.
  New vias go in a group GND_STITCH; rerunning replaces it (--remove just deletes it). Refills the pours. Keep the PCB editor closed.
  Run after routing, and again after tools/fiducials.py (which ignores these vias).
  (courtyard = a part's keep-out outline; tented via = a via covered by solder mask, so it is safe under a part body)

  board.toml: [pcb] fixed_refs; [pcb.stitch] pitch, tab_zone (0 if the board isn't panelled with corner tabs);
  via size, clearance and edge keep-out from hwpcb.rules() (the board's Default net class, [pcb.rules] overrides).

PSEUDOCODE
  1. Load the board. If a GND_STITCH group exists: delete it and its vias, save, and re-run this script in a fresh
     process (or stop, with --remove).
  2. Collect obstacles into 2 mm buckets (so each spot only checks nearby items): every via, every non-GND track,
     every pad on each copper layer, each with its clearance. Note existing GND vias, the board outline, and the
     courtyards of every part except the main IC and the fixed parts.
  3. Walk the 0.25 mm grid in raster order (row by row); at each spot apply the rules above; if it passes, add a
     through via to group GND_STITCH and count it as an existing GND via for the pitch rule.
  4. Refill the zones, save, print how many were added.

Generalized from Series-Infra tools/stitch.py (cf05a56; synced to 7e154ee: via size / clearance / edge keep-out from
the board's rules instead of hard-coded).
"""
import subprocess, sys
import pcbnew
from hwpcb import setup, opt, fixed_refs, rules
from hwboard import assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
ST = cfg.get("stitch", {})
PITCH = opt(args, "--pitch", ST.get("pitch", 1.5), float)
R = rules(PCB, cfg)               # the board's Default net class + [pcb.rules] (Series-Infra: series rules, MS-08)
# via diameter, drill, clearance (mm, board rules); MARGIN extra clearance; EDGE keep-out from the board edge;
# STEP grid step; BUCKET size of the obstacle buckets
VIA, DRILL, CLR, MARGIN, EDGE, STEP, BUCKET = R["via_diameter"], R["via_drill"], R["clearance"], 0.05, R["edge_keepout"], 0.25, 2.0
TAB_ZONE = ST.get("tab_zone", 0.0)   # x + y from each corner: the panel's tab, mouse bites and copper keep-out (tools/panel.py)
FIXED_REFS = fixed_refs(board, cfg)
mm, MM = pcbnew.FromMM, pcbnew.ToMM     # mm -> KiCad internal units (nm), and back
# AGENT: via size and clearance come from the board's rules (hwpcb.rules); the grid step is tuned for 0.5 mm vias.
#   tab_zone in board.toml must match panel.py's corner keep-out (panel keepout + tab). Assumes a 4-layer board
#   (LAYERS below) and treats fixed_refs like the castellation rows (courtyard ignored, pads still kept clear): a
#   connector whose body must stay via-free needs its courtyard back (drop it from body_ok).
LAYERS = (pcbnew.F_Cu, pcbnew.In1_Cu, pcbnew.In2_Cu, pcbnew.B_Cu)
# TODO: LAYERS assumes a 4-layer board; build it from b.GetCopperLayerCount() so 6-layer boards are checked on every layer.
# TODO: tab_zone is set by hand to match panel.py; derive it from [pcb.panel] keepout + tab so the two can't drift.

# ---------------------------------------------------------------------------------------------------------------
# Step 1: remove an earlier GND_STITCH group (then restart in a clean process)
# ---------------------------------------------------------------------------------------------------------------
b = pcbnew.LoadBoard(str(PCB))
old = [g for g in b.Groups() if g.GetName() == "GND_STITCH"]
if old:                                     # after deletes pcbnew's iterators come back untyped, so save and restart clean
    for g in old:
        items = list(g.GetItems())
        g.RemoveAll()
        b.Remove(g)
        for it in items:
            b.Delete(it)
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))
    if "--remove" in args:
        print("GND_STITCH removed; refill the pours (B) in the PCB editor")
        sys.exit()
    sys.exit(subprocess.run([sys.executable, __file__] + sys.argv[1:]).returncode)
if "--remove" in args:
    print("no GND_STITCH group")
    sys.exit()
gnd = b.FindNet("GND")

# ---------------------------------------------------------------------------------------------------------------
# Step 2: obstacles
# ---------------------------------------------------------------------------------------------------------------
# obstacles, bucketed by bounding box: (shape, layer); vias/pads use their per-layer shapes
buckets = {}
def add(item, layer):
    """File item's copper shape on layer (with its clearance) into every bucket its bounding box touches (+1 around)."""
    own = item.GetLocalClearance() if hasattr(item, "GetLocalClearance") else None   # e.g. fiducials: 0.6 mm
    shape = (item.GetEffectiveShape(layer), max(CLR, MM(own) if own else 0))
    bb = item.GetBoundingBox()
    for i in range(int(MM(bb.GetX()) // BUCKET) - 1, int(MM(bb.GetRight()) // BUCKET) + 2):
        for j in range(int(MM(bb.GetY()) // BUCKET) - 1, int(MM(bb.GetBottom()) // BUCKET) + 2):
            buckets.setdefault((i, j), []).append(shape)

# Vias (all nets) and non-GND tracks; remember where the GND vias already are (pitch rule)
gnd_vias = []
for t in b.GetTracks():
    if t.GetClass() == "PCB_VIA":
        add(t, pcbnew.F_Cu)                                         # through vias: same copper on every layer
        if t.GetNetCode() == gnd.GetNetCode():
            gnd_vias.append((MM(t.GetPosition().x), MM(t.GetPosition().y)))
    elif t.GetNetCode() != gnd.GetNetCode():
        add(t, t.GetLayer())
# Every pad on every copper layer it has (GND pads too: a via must not land in a pad)
for f in b.GetFootprints():
    for p in f.Pads():
        for l in LAYERS:
            if p.IsOnLayer(l):
                add(p, l)
outline = [d.GetEffectiveShape(pcbnew.Edge_Cuts) for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]
body_ok = lambda f: f.GetReference() == board.main_ref or f.GetReference() in FIXED_REFS   # QFP body / edge rows: pads are the only limit
courtyards = [f.GetCourtyard(l) for f in b.GetFootprints() if not body_ok(f) for l in (pcbnew.F_CrtYd, pcbnew.B_CrtYd)]

# ---------------------------------------------------------------------------------------------------------------
# Step 3: walk the grid and add a via wherever every rule passes
# ---------------------------------------------------------------------------------------------------------------
edge = b.GetBoardEdgesBoundingBox()
X0, Y0, X1, Y1 = MM(edge.GetX()), MM(edge.GetY()), MM(edge.GetRight()), MM(edge.GetBottom())
R = VIA / 2 + EDGE                          # via centre stays this far inside the board's bounding box
grp = pcbnew.PCB_GROUP(b)
grp.SetName("GND_STITCH")
b.Add(grp)
added = 0
y = Y0 + R
while y <= Y1 - R:
    x = X0 + R
    while x <= X1 - R:
        # pitch rule first (cheapest check)
        # OPTIMIZE: checks every GND via at every grid spot (grows as vias are added); bucket gnd_vias like the obstacles.
        if all((x - gx) ** 2 + (y - gy) ** 2 >= PITCH ** 2 for gx, gy in gnd_vias):
            c = pcbnew.VECTOR2I(mm(x), mm(y))
            # not under a part, not in a panel-tab corner
            ok = not any(cy.Contains(c) for cy in courtyards if cy.OutlineCount())
            ok = ok and all(abs(x - cx) + abs(y - cy_) >= TAB_ZONE for cx in (X0, X1) for cy_ in (Y0, Y1))   # panel tabs
            if ok:
                # copper clearance: a via-sized circle must not come within clearance + MARGIN of any obstacle
                probe = pcbnew.SHAPE_CIRCLE(c, mm(VIA / 2))
                ok = not any(s.Collide(probe, mm(clr + MARGIN)) for s, clr in buckets.get((int(x // BUCKET), int(y // BUCKET)), []))
                ok = ok and not any(s.Collide(probe, mm(EDGE + MARGIN)) for s in outline)   # corners and notches
            if ok:
                v = pcbnew.PCB_VIA(b)
                v.SetViaType(pcbnew.VIATYPE_THROUGH)
                v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
                v.SetPosition(c)
                v.SetWidth(mm(VIA))
                v.SetDrill(mm(DRILL))
                v.SetNet(gnd)
                b.Add(v)
                grp.AddItem(v)
                gnd_vias.append((x, y))
                added += 1
        x += STEP
    y += STEP

# ---------------------------------------------------------------------------------------------------------------
# Step 4: refill the pours and save
# ---------------------------------------------------------------------------------------------------------------
pcbnew.ZONE_FILLER(b).Fill(b.Zones())
assert_closed(PCB)          # refuse while KiCad has the project open
b.Save(str(PCB))
print(f"{added} GND stitching vias added (pitch {PITCH} mm), group GND_STITCH")
