"""Label every edge pad (castellation) with its net name on B.SilkS (or the layer [pcb.edge_labels] names).

WHAT IT DOES
  The module's pins are castellations (half-cut plated holes along the board edge). Without labels, finding "which
  pad is ADC A0?" on the bench means counting pads against a drawing. This script prints each pad's (shortened) net
  name in the bottom silkscreen (B.SilkS, the white printed ink) next to the pad, plus a title and a legend.

HOW TO RUN (from the board repo root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/edge_labels.py --board B [--pcb F]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/edge_labels.py --board hardware/<board>
  --pcb F    work on F instead of the board.toml's .kicad_pcb (settings still from board.toml)
  --out G    save the result to G instead of in place (F is not written)
  --dry-run  place the labels in memory, print them (ref.pad net -> label), save nothing

BOARD.TOML (any KiCad project with edge pads; loader = hwboard)
  [pcb] edge_refs = ["J1", "J2", "J3", "J4"]   # footprints whose pads get labels; 4 refs = Left, Bottom, Right, Top
                                               # (left/right rows win the corners). Fallback: [edge] refs.
  [pcb.edge_labels]
    rules = [['GPIO(\\d+)', 'IO\\1']]          # regex on the whole net name -> replacement (first match wins)
    title = "BOARD rev 1"                      # optional, inside the top row
    legend = ["IO = GPIO"]                     # optional lines inside the bottom row
    text_size = 1.0, thickness = 0.15, gap = 0.25, edge_dist = 2.0, layer = "B.SilkS"   # optional, these defaults
  [pcb.edge_labels.names]                      # optional exact names, checked first: NET_NAME = "LBL"

RULES
  Each label sits just inboard of its pad and reads along the pin, perpendicular to the edge. Names are shortened so 1.0 mm
  text (JLCPCB's minimum) fits the 1.27 mm pitch, by the [pcb.edge_labels] rules (rev 1: GPIO77 -> IO77, ADCINA0 -> A0,
  ADCIN14 -> AI14, nXRS -> RST); a legend goes inside the bottom row and the board name inside the top row. Near the corners the top/bottom labels would cross the side rows' labels, so those few are left off and listed.
  Everything goes in one group (EDGE_LABELS) so it moves or deletes as one. Rerunning replaces the group. Keep the PCB
  editor closed while it runs.
  (Bottom-side text is mirrored so it reads correctly when the board is turned over.)

PSEUDOCODE
  1. Load the board; delete an old EDGE_LABELS group and its texts; make a new group.
  2. For each castellation row (left and right first, so they win the corners):
       merge each pin's pads into one box (a castellation pin is several pads: top, bottom, hole)
       find which edge the pin is on (within 2 mm); place the shortened name GAP mm inboard of the pad,
       reading away from the edge
       skip it (and list it) if it would cross another row's label
  3. Title inside the top row; legend lines inside the bottom row.
  4. Save (in place, or --out; nothing with --dry-run); print the count and the skipped labels.

STILL Board-M-SPECIFIC
  Only the defaults: 1.0 mm text for 1.27 mm pitch (JLCPCB minimum), the 4-row Left-Bottom-Right-Top order (Series-M edge
  map), and edge pads within edge_dist of the board outline's bounding box (rectangular boards).
"""
import re
import sys
from pathlib import Path
import pcbnew
from hwboard import load, assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, args = load(sys.argv[1:])
cfg = board.section("pcb")
# --pcb F overrides which board file to work on; the settings still come from board.toml
PCB = Path(args[args.index("--pcb") + 1]).resolve() if "--pcb" in args else board.pcb
OUT = Path(args[args.index("--out") + 1]).resolve() if "--out" in args else PCB
DRY = "--dry-run" in args
EL = cfg["edge_labels"]
REFS = list(cfg.get("edge_refs") or board.cfg.get("edge", {})["refs"])
# 4 rows = Left, Bottom, Right, Top (Series-M edge map order): left and right first so they win the corners
ORDER = [REFS[0], REFS[2], REFS[1], REFS[3]] if len(REFS) == 4 else REFS
# AGENT: defaults = Board-M-F28386D rev 1: text height, stroke, clearance past the pad's inner edge, "on that edge" distance
TXT, TH, GAP = EL.get("text_size", 1.0), EL.get("thickness", 0.15), EL.get("gap", 0.25)
EDGE = EL.get("edge_dist", 2.0)
LAYER = EL.get("layer", "B.SilkS")
mm, MM = pcbnew.FromMM, pcbnew.ToMM     # mm -> KiCad internal units (nm), and back
# AGENT: 1.0 mm text (JLCPCB minimum) assumes 1.27 mm pad pitch. A pad counts as on a side if it's within 2 mm of
#   that edge. The shortening rules, title and legend come from [pcb.edge_labels]: write new ones for each MCU's pin
#   names (e.g. TMS570 N2HET1_08 -> H1.8) and keep labels to about 4 characters.
# QOL: warn when a shortened label is longer than ~4 characters (it will overlap its neighbours at 1.27 mm pitch).

# ---------------------------------------------------------------------------------------------------------------
# Step 1: replace the EDGE_LABELS group
# ---------------------------------------------------------------------------------------------------------------
b = pcbnew.LoadBoard(str(PCB))
for g in list(b.Groups()):
    if g.GetName() == "EDGE_LABELS":
        items = list(g.GetItems())
        g.RemoveAll()
        b.Remove(g)                                  # ungroup first, or pcbnew can crash on the next read
        for it in items:
            b.Delete(it)
grp = pcbnew.PCB_GROUP(b)
grp.SetName("EDGE_LABELS")
b.Add(grp)
bb = b.GetBoardEdgesBoundingBox()
X0, Y0, X1, Y1 = MM(bb.GetX()), MM(bb.GetY()), MM(bb.GetRight()), MM(bb.GetBottom())


def text(s, x, y, ang, inward=None, anchor=None, row=None, side=None):
    """Place mirrored bottom text; with `inward` (unit vector), slide it so its edge-side end sits at `anchor`."""
    t = pcbnew.PCB_TEXT(b)
    t.SetText(s)
    t.SetLayer(b.GetLayerID(LAYER))
    t.SetMirrored(LAYER.startswith("B."))         # bottom text reads correctly when the board is turned over
    t.SetTextSize(pcbnew.VECTOR2I(mm(TXT), mm(TXT)))
    t.SetTextThickness(mm(TH))
    t.SetTextAngleDegrees(ang)
    t.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
    if inward:
        # move the text along the pin so its edge-side end lands exactly at anchor
        r = t.GetBoundingBox()
        dx, dy = inward
        if dx:
            edge = MM(r.GetX()) if dx > 0 else MM(r.GetRight())
            t.Move(pcbnew.VECTOR2I(mm(anchor - edge), 0))
        else:
            edge = MM(r.GetY()) if dy > 0 else MM(r.GetBottom())
            t.Move(pcbnew.VECTOR2I(0, mm(anchor - edge)))
        if any(hit(box_of(t), o) for r_, o, _ in placed if r_ != row):   # corner: crosses a side row's labels
            return None
    placed.append((row, box_of(t), side))
    b.Add(t)
    grp.AddItem(t)
    return t


# shortening rules from board.toml: [(regex, replacement)]
RULES = [(re.compile(a), b) for a, b in EL.get("rules", [])]


def short(net):
    """Exact names first, then the first regex rule that matches the whole name; otherwise the net name as is."""
    if net in EL.get("names", {}):
        return EL["names"][net]
    for rx, sub in RULES:
        if rx.fullmatch(net):
            return rx.sub(sub, net)
    return net


placed = []    # (row ref, text box, edge L/R/T/B) of every label placed so far, for the corner-crossing check
# text box grown by 0.1 mm all round
box_of = lambda t: (MM(t.GetBoundingBox().GetX()) - 0.1, MM(t.GetBoundingBox().GetY()) - 0.1,
                    MM(t.GetBoundingBox().GetRight()) + 0.1, MM(t.GetBoundingBox().GetBottom()) + 0.1)
# do two boxes overlap?
hit = lambda a, c: not (a[2] <= c[0] or c[2] <= a[0] or a[3] <= c[1] or c[3] <= a[1])


# ---------------------------------------------------------------------------------------------------------------
# Step 2: one label per castellation pin
# ---------------------------------------------------------------------------------------------------------------
n, skipped, report = 0, [], []
for ref in ORDER:                                                   # left/right rows first; they win the corners
    f = b.FindFootprintByReference(ref)
    if f is None:
        sys.exit(f"{PCB}: no footprint {ref} (from [pcb] edge_refs)")
    pins = {}
    for p in f.Pads():                                              # a pin is several pads; take its innermost edge
        r = p.GetBoundingBox()
        box = (MM(r.GetX()), MM(r.GetY()), MM(r.GetRight()), MM(r.GetBottom()))
        k = p.GetNumber()
        o = pins.get(k, (box, p.GetNetname()))[0]
        pins[k] = ((min(o[0], box[0]), min(o[1], box[1]), max(o[2], box[2]), max(o[3], box[3])), p.GetNetname())
    for k, (box, net) in pins.items():
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        # which edge: d = direction into the board, anchor = where the label starts, ang = text angle
        if abs(cx - X0) < EDGE:
            d, anchor, ang, side = (1, 0), box[2] + GAP, 0, "L"     # left edge: read rightward
        elif abs(cx - X1) < EDGE:
            d, anchor, ang, side = (-1, 0), box[0] - GAP, 0, "R"
        elif abs(cy - Y0) < EDGE:
            d, anchor, ang, side = (0, 1), box[3] + GAP, 90, "T"    # top edge: read downward
        else:
            d, anchor, ang, side = (0, -1), box[1] - GAP, 90, "B"
        # QOL: a pad farther than EDGE from every edge is labelled as if on the bottom edge (as rev 1); could warn
        if text(short(net), cx, cy, ang, d, anchor, ref, side):
            n += 1
            report.append(f"{ref}.{k} {net} -> {short(net)}")
        else:
            skipped.append(f"{ref}.{k} {net}")

# ---------------------------------------------------------------------------------------------------------------
# Step 3: title and legend
# ---------------------------------------------------------------------------------------------------------------
# inner ends of the top and bottom rows (the board edge when that side has no labels)
top = max([o[3] for r_, o, sd in placed if sd == "T"] or [Y0])
bottom = min([o[1] for r_, o, sd in placed if sd == "B"] or [Y1])
legend = EL.get("legend", [])
if EL.get("title"):
    text(EL["title"], (X0 + X1) / 2, top + 0.4 + TXT / 2, 0)
for i, line in enumerate(legend):                                  # last line nearest the bottom row
    text(line, (X0 + X1) / 2, bottom - 0.4 - TXT / 2 - (len(legend) - 1 - i) * TXT * 1.6, 0)

# ---------------------------------------------------------------------------------------------------------------
# Step 4: save and report
# ---------------------------------------------------------------------------------------------------------------
if DRY:
    print("\n".join(report))
else:
    assert_closed(OUT)          # refuse while KiCad has the project open
    b.Save(str(OUT))
print(f"{n} castellation labels on {LAYER}, group EDGE_LABELS{' (dry run, not saved)' if DRY else ''}; "
      f"left off at the corners: {', '.join(skipped)}")
