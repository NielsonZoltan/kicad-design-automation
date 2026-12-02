"""Greedy fix-up for the Layout Guide's tight pairs: move the listed parts, in priority order, to the free spot that
minimises their pad-to-pad distances to already-fixed partners. Parts in the way that are not critical are evicted and
re-seated at the nearest free spot. Everything else stays put.

WHAT IT DOES
  The annealing placer (place.py) gets the parts into the right regions, but it trades everything off against
  everything, so a decoupling cap can end up 2 mm from its pin. The Layout Guide says some pairs must be tight
  (input cap at the regulator, cap at the main-IC pin, ...). This script walks a priority list of those parts and, one by
  one, puts each at the best free spot next to its partner. "Greedy" = each part takes the best spot available at its
  turn and is never reconsidered; so put the most important parts first in the plan.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/fixup_placement.py --board B [--pcb F] [--out G] [--only REF,REF] [--reseat REF,REF]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/fixup_placement.py --board hardware/<BOARD>

  Reads the board (or --pcb F) and writes --out G (default: overwrites the input). Run after tools/place.py, before the
  hand pass; check the result with tools/layout_score.py. Fixed: the outline (from Edge.Cuts), [pcb] fixed_refs, the
  main group ([pcb] main_group; `mcu_group` accepted) and the [pcb.fixup] anchors. Nothing may sit in the main IC's
  fan-out band ([pcb.place] fanout beyond its courtyard) except band_ok parts.
  --only A,B    only these plan parts move (every other plan part stays exactly where it is, e.g. after rotating the
                main group rigidly)
  --reseat C,D  parts outside the plan that collide, moved to the nearest free spot (no evictions)

board.toml ([pcb.place] via_room / fanout / edge_margin are reused):

    [pcb.fixup]
    tight = 0.1            # mm courtyard margin for the plan's parts (vias go beside, not between); others: via_room
    step = 0.25            # search grid, mm
    r_max = 14.0           # search radius around the partners, mm (per part: r_max in its plan row)
    reseat_r_max = 25.0    # evicted parts: search radius around where they were
    anchors = ["U102", "U101"]          # stay where the placer put them (regulators, connectors, ...)
    band_ok = ["R211"]                  # small parts on one main-IC pin: allowed in the fan-out band like pin caps

    [[pcb.fixup.plan]]     # one row per part, in Layout Guide priority order
    ref = "C104"
    terms = [{ net = "VIN", to = "U102" }, { net = "GND", to = "U102", w = 0.5 }]
    #  { net, to, w = 1 }       nearest pads of `net` on this part and on part `to`
    #  { net, to, pin, w = 1 }  this part's pads of `net` to pad number `pin` of part `to`
    # optional per row: r_max (search radius), tight = false (keep via room: e.g. a pushbutton placed "anywhere free"),
    #   radial = true (a two-pad part at a BGA edge: only orientations pointing at the main IC, so caps pack side by
    #   side along the edge instead of lying along it),
    #   near = [x, y] (board mm; near_w, default 1): pull the part's origin to a chosen free area and search around it

TERMS
  courtyard: the keep-out rectangle around a footprint; here it is "grown" by a margin (via room) so vias fit between.
  fan-out band: the strip around the main IC's pins where its fan-out vias (pin -> inner layer) go.
  evict: a non-critical part sitting on the best spot is "parked" (moved out of the way) and re-seated at the end.

PSEUDOCODE
  1. Read settings; load the board; note the outline, the main IC group and the fixed parts.
  2. Helpers: per (part, rotation) courtyard box + pad offsets (measured by actually rotating the footprint);
     grown rectangle; pads of a net; blockers of a rectangle (other parts, "EDGE", "BAND").
  3. seat(part): on a STEP grid within r_max of the partners (or of a "near" point), at each allowed rotation:
       skip spots off the board edge margin, in the fan-out band, or on a fixed part
       cost = sum of weighted pad-to-pad distances (+ 3.0 per part it would evict)
     take the cheapest spot; mark the blockers there as parked; the part becomes fixed.
  4. Build the plan from [[pcb.fixup.plan]]; check every named part exists; add anchors to the fixed set;
     apply --only / --reseat.
  5. Seat each plan part in priority order (print "NO SPOT" if nothing fits).
  6. Re-seat every parked part at the nearest free spot (no further evictions).
  7. Move the footprints that changed, save, and print the grown-courtyard overlap left.

Generalized from Board-M-TMS570LS3137 hardware/series-m/scripts/fixup_placement.py (f13517a), which read the seed-3
placement and produced that repo's 2026-11-13 board; synced to Series-Infra tools/fixup_placement.py (7e154ee):
radial, near, --only, --reseat, local-label net names.
"""
import math, sys
import pcbnew
from hwpcb import setup, opt, fixed_refs, matcher, outline, bare

# ---------------------------------------------------------------------------------------------------------------
# Step 1: settings, board, fixed parts
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
OUT = opt(args, "--out", str(PCB))
P = cfg.get("place", {})
FX = cfg.get("fixup")
if not FX or not FX.get("plan"):
    sys.exit(f"{board.file}: no [pcb.fixup] plan (one [[pcb.fixup.plan]] row per critical part, in priority order)")

mm, MM = pcbnew.FromMM, pcbnew.ToMM     # mm -> KiCad internal units (nm), and back
ROOM = FX.get("via_room", P.get("via_room", 0.45))   # via room on every courtyard side
TIGHT = FX.get("tight", 0.1)        # parts in the fix-up plan: hard against their partner (vias go beside, not between)
TIGHT_REFS = set()
FANOUT = P.get("fanout", 3.15)      # main-IC fan-out band
EDGE = P.get("edge_margin", 0.5)
STEP = FX.get("step", 0.25)         # search grid, mm
R_MAX = FX.get("r_max", 14.0)       # search radius, mm
RESEAT_R_MAX = FX.get("reseat_r_max", 25.0)
# AGENT: the cost is pad-to-pad distance only (no ratsnest, no rotation preference); parts are tried at 0/90/180/270.
#   Evicted parts are re-seated without further evictions, so a crowded board can end with "NO SPOT" lines: widen the
#   board, or loosen tight/r_max. The outline is the Edge.Cuts bounding box (rectangular boards).
# QOL: --out defaults to overwriting the input board; consider requiring --out or --in-place explicitly.
# QOL: unknown refs in --only / --reseat are ignored silently; report them like the plan's missing parts.

b = pcbnew.LoadBoard(str(PCB))
F = {f.GetReference(): f for f in b.GetFootprints()}
X0, Y0, X1, Y1 = outline(b)
MAIN = board.main_ref
# Never moved: [pcb] fixed_refs (connectors, castellation rows; Series-M-era edge_refs accepted)
EDGE_REFS = set(fixed_refs(board, cfg))
_in_group = matcher(cfg.get("main_group", cfg.get("mcu_group", MAIN)))
MCU_GROUP = {r for r in F if _in_group(r)}

# ---------------------------------------------------------------------------------------------------------------
# Step 2: geometry helpers
# ---------------------------------------------------------------------------------------------------------------
# ---- geometry per (ref, rot): courtyard box and pad offsets relative to the footprint origin
geo = {}


def shape(ref, rot):
    """(courtyard box, {net: [(dx, dy, pad number)]}) of part ref at rotation rot, relative to its origin (cached).
    Measured by temporarily moving the footprint to (0, 0) at that rotation, then putting it back."""
    if (ref, rot) not in geo:
        f = F[ref]
        p0, r0 = f.GetPosition(), f.GetOrientationDegrees()
        f.SetPosition(pcbnew.VECTOR2I(0, 0))
        f.SetOrientationDegrees(rot)
        c = f.GetCourtyard(pcbnew.F_CrtYd)
        bb = c.BBox() if not c.IsEmpty() else f.GetBoundingBox(False)
        box = (MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom()))
        pads = {}
        for p in f.Pads():
            pads.setdefault(bare(p.GetNetname()), []).append((MM(p.GetPosition().x), MM(p.GetPosition().y), p.GetNumber()))
        f.SetPosition(p0)
        f.SetOrientationDegrees(r0)
        geo[(ref, rot)] = (box, pads)
    return geo[(ref, rot)]


# Working positions: ref -> (x mm, y mm, rotation deg). Footprints are only moved at the end (step 7).
state = {r: (MM(f.GetPosition().x), MM(f.GetPosition().y), round(f.GetOrientationDegrees()) % 360) for r, f in F.items()}


def rect(ref, x=None, y=None, rot=None):
    """Grown courtyard of ref at (x, y, rot) (default: its current state). Margin: 0 for edge/fixed refs,
    TIGHT for plan parts, ROOM (via room) for everything else."""
    sx, sy, sr = state[ref]
    x, y, rot = (sx if x is None else x), (sy if y is None else y), (sr if rot is None else rot)
    (l, t, r, bt), _ = shape(ref, rot)
    room = 0 if ref in EDGE_REFS else (TIGHT if ref in TIGHT_REFS else ROOM)
    return (x + l - room, y + t - room, x + r + room, y + bt + room)


def pads_at(ref, net, x=None, y=None, rot=None):
    """Board positions of ref's pads on net, at (x, y, rot) (default: its current state)."""
    sx, sy, sr = state[ref]
    x, y, rot = (sx if x is None else x), (sy if y is None else y), (sr if rot is None else rot)
    return [(x + px, y + py) for px, py, _ in shape(ref, rot)[1].get(net, [])]


def pad_num(ref, num):
    """Board position of pad number num of ref (None if it has no such pad)."""
    x, y, rot = state[ref]
    for net, lst in shape(ref, rot)[1].items():
        for px, py, n in lst:
            if n == num:
                return (x + px, y + py)


# Overlap area of two rectangles (l, t, r, b), mm^2
ov = lambda a, c: max(0, min(a[2], c[2]) - max(a[0], c[0])) * max(0, min(a[3], c[3]) - max(a[1], c[1]))
# Fan-out band around the main IC: its grown courtyard + FANOUT, less the via room already counted in the rect
mcu = rect(MAIN)
band = (mcu[0] - FANOUT + ROOM, mcu[1] - FANOUT + ROOM, mcu[2] + FANOUT - ROOM, mcu[3] + FANOUT - ROOM)


def blockers(ref, r, others=None, band_ok=False):
    """Parts whose (grown) courtyard overlaps rect r, plus 'BAND'/'EDGE' pseudo-blockers."""
    if others is None:
        others = {o: rect(o) for o in state if o != ref and o not in parked}
    out = []
    # outside the board edge margin
    if r[0] < X0 + EDGE or r[1] < Y0 + EDGE or r[2] > X1 - EDGE or r[3] > Y1 - EDGE:
        out.append("EDGE")
    # in the main IC's fan-out band (allowed only for the main group and band_ok parts)
    if ref not in MCU_GROUP and not band_ok and ov(r, band) > 0:
        out.append("BAND")
    # other parts (quick box test first, then the exact overlap)
    for o, ro in others.items():
        if ro[0] < r[2] and r[0] < ro[2] and ro[1] < r[3] and r[1] < ro[3] and ov(r, ro) > 1e-6:
            out.append(o)
    return out


parked = set()                        # evicted parts waiting to be re-seated (ignored as blockers meanwhile)
fixed = set(MCU_GROUP) | EDGE_REFS    # parts that may not be evicted


# ---------------------------------------------------------------------------------------------------------------
# Step 3: cost and seat (search for the best free spot for one part)
# ---------------------------------------------------------------------------------------------------------------
def cost(ref, terms, x, y, rot):
    """Weighted sum of pad-to-pad distances (mm) for ref placed at (x, y, rot)."""
    c = 0.0
    for kind, a, b_, w in terms:
        if kind == "net":            # (net, partner ref): nearest pads of that net
            mine, theirs = pads_at(ref, a, x, y, rot), pads_at(b_, a)
            c += w * min(math.dist(p, q) for p in mine for q in theirs)
            # TODO: min() fails with a bare ValueError if either part has no pad on `net`; check the plan's nets up front.
        elif kind == "near":         # ("near", None, (x, y), w): footprint origin to a chosen point
            c += w * math.hypot(x - b_[0], y - b_[1])
        else:                        # ("pin", my pad net, (partner ref, partner pad number))
            mine = pads_at(ref, a, x, y, rot)
            c += w * min(math.dist(p, pad_num(*b_)) for p in mine)
    return c


def seat(ref, terms, rots=(0, 90, 180, 270), evict=True, centre=None, band_ok=False, r_max=R_MAX, radial=False):
    """Move ref (in state) to the cheapest allowed spot within r_max of centre. Returns (cost, x, y, rot, evicted)
    or None if no spot fits. With no terms the cost is the distance from where it was (= nearest free spot)."""
    x0, y0, _ = state[ref]
    if centre is None:   # search around the partners
        near = [b_ for kind, a, b_, w in terms if kind == "near"]
        pts = near or [q for kind, a, b_, w in terms for q in (pads_at(b_, a) if kind == "net" else [pad_num(*b_)])]
        centre = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    best = None
    others = {o: rect(o) for o in state if o != ref and o not in parked}
    # Scan a square grid of STEP mm, keeping only points inside the r_max circle
    # OPTIMIZE: ~10,000 spots x 4 rotations x every other part per seat; prefilter `others` to those within r_max + part size.
    n = int(r_max / STEP)
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            x, y = round(centre[0] + i * STEP, 3), round(centre[1] + j * STEP, 3)
            if math.hypot(x - centre[0], y - centre[1]) > r_max:
                continue
            rr = rots
            if radial:   # two-pad part pointing at the main IC: pads along x (0/180) beside it, along y above/below
                mx, my = state[MAIN][0], state[MAIN][1]
                rr = (0, 180) if abs(x - mx) > abs(y - my) else (90, 270)
            for rot in rr:
                bl = blockers(ref, rect(ref, x, y, rot), others, band_ok)
                # never off the edge, in the band, or on top of a fixed part
                if "EDGE" in bl or "BAND" in bl or any(o in fixed for o in bl):
                    continue
                if bl and not evict:
                    continue
                # each eviction costs 3.0 (so a free spot slightly farther away wins over pushing a part out)
                c = (cost(ref, terms, x, y, rot) if terms else math.hypot(x - x0, y - y0)) + 3.0 * len(bl)
                if best is None or c < best[0]:
                    best = (c, x, y, rot, bl)
    if best is None:
        return None
    # Take the spot: park whatever was there, and fix this part so later parts can't evict it
    _, x, y, rot, bl = best
    state[ref] = (x, y, rot)
    for o in bl:
        parked.add(o)
    fixed.add(ref)
    return best


def terms_of(row):
    """board.toml terms -> ("net", net, partner, w) | ("pin", my net, (partner, pad number), w)"""
    out = [("near", None, tuple(row["near"]), row.get("near_w", 1.0))] if "near" in row else []
    for t in row.get("terms", []):
        w = t.get("w", 1)
        out.append(("pin", t["net"], (t["to"], str(t["pin"])), w) if "pin" in t else ("net", t["net"], t["to"], w))
    return out


# ---------------------------------------------------------------------------------------------------------------
# Step 4: the plan
# ---------------------------------------------------------------------------------------------------------------
# (ref, cost terms) in Layout Guide priority order, from [[pcb.fixup.plan]]
PLAN = [(row["ref"], terms_of(row)) for row in FX["plan"]]
missing = [r for r, _ in PLAN if r not in F] + [r for r in FX.get("anchors", []) if r not in F]
if missing:
    sys.exit(f"[pcb.fixup] names parts that aren't on the board: {missing}")
# anchors that stay where the placer put them (e.g. regulators, supervisors, debug header)
fixed |= set(FX.get("anchors", []))

BAND_OK = set(FX.get("band_ok", []))      # 0402s on one main-IC pin: allowed in the cap ring like pin caps
WIDE = {row["ref"]: row["r_max"] for row in FX["plan"] if "r_max" in row}
RADIAL = {row["ref"] for row in FX["plan"] if row.get("radial")}
TIGHT_REFS |= {row["ref"] for row in FX["plan"] if row.get("tight", True)}
# --only A,B: only these plan parts move (every other plan part stays exactly where it is, e.g. after rotating the main
# group rigidly); --reseat C,D: parts outside the plan that collide, moved to the nearest free spot (no evictions)
ONLY = set(opt(args, "--only", "", str).split(",")) - {""}
if ONLY:
    fixed |= {r for r, _ in PLAN if r not in ONLY}
    PLAN = [(r, t) for r, t in PLAN if r in ONLY]
for r in set(opt(args, "--reseat", "", str).split(",")) - {""}:
    if r in F:
        parked.add(r)

# ---------------------------------------------------------------------------------------------------------------
# Step 5: seat each plan part, in priority order
# ---------------------------------------------------------------------------------------------------------------
for ref, terms in PLAN:
    fixed.discard(ref)
    parked.discard(ref)
    res = seat(ref, terms, band_ok=ref in BAND_OK, r_max=WIDE.get(ref, R_MAX), radial=ref in RADIAL)
    if res is None:
        fixed.add(ref)
        print(f"{ref:6} NO SPOT, left where it was")
        continue
    c, x, y, rot, bl = res
    print(f"{ref:6} -> ({x:.2f}, {y:.2f}) rot {rot:3}  cost {c:5.2f}  evicted {bl}")

# ---------------------------------------------------------------------------------------------------------------
# Step 6: re-seat evicted parts
# ---------------------------------------------------------------------------------------------------------------
# re-seat evicted parts at the nearest free spot (no further evictions)
for ref in sorted(parked):
    parked.discard(ref)
    res = seat(ref, [], evict=False, centre=state[ref][:2], r_max=RESEAT_R_MAX)
    if res is None:
        print(f"  {ref}: NO SPOT to re-seat")
        continue
    c, x, y, rot, bl = res
    print(f"  re-seated {ref:6} -> ({x:.2f}, {y:.2f}) rot {rot}")

# ---------------------------------------------------------------------------------------------------------------
# Step 7: apply to the footprints that moved, save, report leftover overlap (main group vs itself not counted)
# ---------------------------------------------------------------------------------------------------------------
for ref, (x, y, rot) in state.items():
    f = F[ref]
    if (round(MM(f.GetPosition().x), 3), round(MM(f.GetPosition().y), 3), round(f.GetOrientationDegrees()) % 360) != (round(x, 3), round(y, 3), rot):
        f.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
        f.SetOrientationDegrees(rot)
b.Save(OUT)
tot = sum(ov(rect(a), rect(c)) for a in state for c in state if a < c and not (a in MCU_GROUP and c in MCU_GROUP))
print(f"saved {OUT}; grown-courtyard overlap left {tot:.2f} mm^2")
