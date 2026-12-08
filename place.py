"""Rough placement for a GND / sig / sig / GND stackup (Mik, 2026-10-28): clear the board and re-place by ratsnest length.

WHAT IT DOES
  The "ratsnest" is the set of thin straight lines KiCad draws between pads that must be connected but are not yet
  routed. Shorter ratsnest = parts that talk to each other sit close together = shorter, easier traces.
  This script moves the parts around automatically to make the ratsnest short, while keeping parts from
  overlapping, keeping room for vias, and keeping the tight pairs from the Layout Guide (hot loop, LDO caps, ...)
  close together. It can also wipe the board first (--clear) so the placement starts from a clean slate.

  Stackup assumed: GND / sig / sig / GND. F.Cu and B.Cu are GND pours; In1/In2 carry signals and power.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/place.py --board hardware/<BOARD> [--clear] [--place] [--seed N] [--moves N] [--pcb F]

  --clear  deletes every track, via and zone, adds GND pours on the [pcb] gnd_pours layers (e.g. F.Cu and B.Cu; In1/In2
           carry signals and power), and locks the fixed parts ([pcb] fixed_refs: connectors, castellation rows).
  --place  moves the parts to shorten the ratsnest, by simulated annealing (see below).
  --seed N    random seed (default 1): same seed + same board = same result.
  --moves N   number of annealing moves (default 150000).
  --pcb F     work on another .kicad_pcb (a copy, a scratch run) with the same board.toml settings.
  Rerunning overwrites the board, so commit before and after. Keep the PCB editor closed while it runs.
  This gives rough regions, not a finished layout: follow it with tools/fixup_placement.py, then tools/layout_score.py.

  board.toml: [pcb] gnd_pours, main_group, fixed_refs; [pcb.place] via_room, fanout, edge_margin, net_weights,
  prefix_weights, pairs, groups, group_weight, pin_span (optional).

TERMS
  simulated annealing: try a random small change (move / rotate / swap one part); always keep it if the cost goes
      down; sometimes keep it even if the cost goes up. "Sometimes" is likely early on (high "temperature" T) and
      rare at the end (low T). That lets the search climb out of bad local arrangements early, then settle.
  courtyard: the keep-out rectangle drawn around a footprint (layer F.CrtYd); two courtyards must not overlap.
  fixed parts: [pcb] fixed_refs (connectors, mounting holes, castellation rows on a castellated module). They never move.
  fan-out vias: the vias right next to the main IC's pins that take each signal down to an inner layer.

PSEUDOCODE
  1. Load the board; print the ratsnest length before.
  2. --clear:
       delete all tracks, vias and zones
       add a GND pour on each [pcb] gnd_pours layer, 0.35 mm inside the board edge
       lock the fixed parts
  3. --place (simulated annealing):
     3a. Group the parts into "units": the main IC + its pin caps ([pcb] main_group; `mcu_group` accepted) are ONE
         rigid unit (translation only, so cap-at-pin placement and the pin-to-edge order are kept); every other
         non-fixed part is its own unit that may move and rotate freely.
     3b. For each unit and each quarter turn, record its pads (net, offset) and keep-out rectangles:
           courtyard grown by VIA_ROOM on every side (room for its vias)
           for the main unit also four FANOUT bands in front of the pin rows (where the fan-out vias go;
           the band moves with the IC)
     3c. Cost of a placement:
           cost = sum over each pad of (net weight x distance to the nearest other pad on its net)
                + Layout Guide pairs ([pcb.place] pairs: hot loop, LDO caps, ESD caps, oscillator, reset cap) at high
                  weight
                + function-group pull (each member toward its group's first part, GROUP_W x centre distance)
                + overlap penalties (with other parts, fixed parts, and the board-edge margin), x lambda
         GND is left out of the ratsnest (every GND pad goes into the F.Cu pour with a via to the B.Cu pour).
     3d. Repeat MOVES times, temperature falling from T0 to T1 and overlap weight lambda rising (so it ends legal):
           pick a unit (the main group 4 % of the time)
           try: rotate it (15 %), swap places with another part (10 %), or nudge it (gaussian step, smaller later)
           keep or undo the change (annealing rule)
     3e. Write positions back on a 0.05 mm grid; report leftover overlaps.
  4. Print the ratsnest length after; save the board.
  Net names are compared without the root-sheet "/" a local label adds (hwpcb.bare), so board.toml names work with
  global or local labels.

Generalized from Series-Infra tools/place.py (cf05a56; synced to 7e154ee).
"""
import math, random
import pcbnew
from hwpcb import setup, opt, fixed_refs, matcher, outline, expand_refs, bare
from hwboard import assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings: command line + board.toml [pcb] / [pcb.place]
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
SEED = opt(args, "--seed", 1, int)
MOVES = opt(args, "--moves", 150000, int)
mm, MM = pcbnew.FromMM, pcbnew.ToMM    # mm -> KiCad internal units (nm), and back
P = cfg["place"]

MAIN = board.main_ref
MAIN_GROUP = matcher(cfg.get("main_group", cfg.get("mcu_group", MAIN)))
FIXED_REFS = fixed_refs(board, cfg)
FIXED = lambda r: r in FIXED_REFS              # connectors / castellation rows: placed by hand or by pcb_from_netlist
VIA_ROOM = P["via_room"]   # mm added to every courtyard side (so 0.9 mm between parts: one via + clearance)
FANOUT = P["fanout"]       # mm beyond the main IC courtyard kept free in front of each pin row, for the fan-out vias
PIN_SPAN = P.get("pin_span")   # mm: half the length of each pin row + 0.25 (default: measured from the main IC's pads)
EDGE_MARGIN = P["edge_margin"]  # parts stay this far inside the board edge (the outline is read from Edge.Cuts)
NET_W = P["net_weights"]
PREFIX_W = P.get("prefix_weights", {})         # e.g. every JTAG_* net
# Layout Guide pairs: (part A, part B, net, weight). Distance between the nearest pads of that net on A and B.
PAIRS = [tuple(p) for p in P.get("pairs", [])]
# AGENT: what a new board has to fill in, in board.toml [pcb] / [pcb.place]:
#   - main_group: the main IC ref plus every pin cap (pcb_from_netlist placed them), but not the bulk caps.
#   - pairs: Layout Guide tight pairs (hot loop, LDO caps, ESD caps, oscillator, reset cap). Auto net names such as
#     "Net-(U102-SW)" change with the schematic: copy them from the board's netlist.
#   - groups: function groups (regulator + its parts, debug header + ESD, oscillator, reset).
#   Built in: the annealing schedule (T0/T1, lambda ramp, step sizes) and the 4 % chance of moving the main group were
#   tuned on the 50.8 mm F28 board. A smaller board may want smaller step sizes.
#   The main IC is assumed square with four pin rows (a fan-out band on each side, pin span measured from its
#   numbered pads). A BGA or two-row part needs different bands: set pin_span / fanout, or change the rects below.
# Function groups ([pcb.place] groups = { name = [anchor, member, ...] }): each member is pulled toward its group's
# first part (weight GROUP_W x centre distance), so a regulator's or the debug header's support parts stay together
# and the group as a whole goes where the ratsnest wants it. Refs may use ranges ("C104-C107").
GROUPS = {name: expand_refs(refs) for name, refs in P.get("groups", {}).items()}
GROUP_W = P.get("group_weight", 2.0)
# TODO: T0/T1, the lambda ramp, step sizes and the 4 % main-group-move chance are tuned for the Series-M 50.8 mm board; read them from [pcb.place].
# QOL: no ~*.lck check: running with the PCB open lets KiCad overwrite the result on its next save.


# ---------------------------------------------------------------------------------------------------------------
# Step 2: --clear: wipe copper, add the GND pours, lock the fixed parts
# ---------------------------------------------------------------------------------------------------------------
def clear(b):
    # Remove every track and via (GetTracks returns both), then every zone (copper pour)
    for t in list(b.GetTracks()):
        b.Delete(t)
    for z in [b.GetArea(i) for i in range(b.GetAreaCount())]:
        b.Delete(z)

    # One GND pour per gnd_pours layer: a rectangle 0.35 mm inside the board edge, thermal-relief pad connections
    # (thin "spokes" to each pad so the pad can still be soldered without the pour soaking up all the heat)
    gnd = b.FindNet("GND")
    bb = b.GetBoardEdgesBoundingBox()
    l, t, r, btm = (MM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom()))
    for layer in (b.GetLayerID(n) for n in cfg["gnd_pours"]):
        z = pcbnew.ZONE(b)
        z.SetLayer(layer)
        z.SetNet(gnd)
        z.Outline().NewOutline()
        for x, y in ((l + 0.35, t + 0.35), (r - 0.35, t + 0.35), (r - 0.35, btm - 0.35), (l + 0.35, btm - 0.35)):
            z.Outline().Append(mm(x), mm(y))
        z.SetLocalClearance(mm(0.2))
        z.SetMinThickness(mm(0.2))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
        z.SetThermalReliefGap(mm(0.3))
        z.SetThermalReliefSpokeWidth(mm(0.3))
        z.SetZoneName(f"GND_{b.GetLayerName(layer)}")
        b.Add(z)

    # Lock the fixed parts (connectors, castellation rows); unlock everything else
    for f in b.GetFootprints():
        f.SetLocked(FIXED(f.GetReference()))
    print(f"clear: tracks, vias and zones removed; GND pours on {' + '.join(cfg['gnd_pours'])}; {', '.join(FIXED_REFS) or 'no parts'} locked")


def rect_of(f):
    """Footprint's front courtyard box in mm (l, t, r, b); falls back to its bounding box if it has no courtyard."""
    # TODO: the same courtyard-box helper exists in fixup_placement, fanout, pcb_from_netlist, layout_score; move it to hwpcb.
    c = f.GetCourtyard(pcbnew.F_CrtYd)
    bb = c.BBox() if not c.IsEmpty() else f.GetBoundingBox(False)
    return MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())


# ---------------------------------------------------------------------------------------------------------------
# Step 3: --place: simulated annealing
# ---------------------------------------------------------------------------------------------------------------
def place(b):
    # ---- Step 3a: units. "MAIN" = the rigid main group; every other movable part is its own unit ----
    fps = {f.GetReference(): f for f in b.GetFootprints()}
    group = [r for r in fps if MAIN_GROUP(r)]
    units = ["MAIN"] + [r for r in fps if not MAIN_GROUP(r) and not FIXED(r)]
    members = {u: (group if u == "MAIN" else [u]) for u in units}

    # ---- Step 3b: shapes ----
    # per unit, per quarter turn: pads (net, dx, dy) and keep-out rects relative to the unit's origin, measured by
    # actually rotating the footprint (so KiCad's rotation convention is used as-is)
    shape, a0s, origin = {}, {}, {}
    for u in units:
        if u == "MAIN":
            # main group: one shape only (no rotation); offsets measured from the main IC's own position
            uo = fps[MAIN].GetPosition()
            ox, oy = MM(uo.x), MM(uo.y)
            pads, rects = [], []
            for r in group:
                f = fps[r]
                pads += [(bare(p.GetNetname()), MM(p.GetPosition().x) - ox, MM(p.GetPosition().y) - oy) for p in f.Pads() if p.GetNetname()]
                # pin caps get VIA_ROOM around their courtyard; the main IC itself doesn't (the FANOUT bands cover it)
                l, t, rr, bt = rect_of(f)
                g = 0 if r == MAIN else VIA_ROOM
                rects.append((l - ox - g, t - oy - g, rr - ox + g, bt - oy + g))
            # Four FANOUT-deep bands in front of the four pin rows (bottom, top, right, left), each PIN_SPAN long
            l, t, rr, bt = rect_of(fps[MAIN])
            h = (rr - l) / 2
            span = PIN_SPAN or max(min(abs(MM(p.GetPosition().x) - ox), abs(MM(p.GetPosition().y) - oy))
                                   for p in fps[MAIN].Pads() if p.GetNumber().isdigit()) + 0.25   # 176-QFP: 10.75 + 0.25
            rects += [(-span, h, span, h + FANOUT), (-span, -h - FANOUT, span, -h),
                      (h, -span, h + FANOUT, span), (-h - FANOUT, -span, -h, span)]
            shape[u] = [(pads, rects)]
            origin[u] = (ox, oy)
            continue
        # Single part: rotate it through 0/90/180/270 deg and record pads + grown courtyard for each, then restore it
        f = fps[u]
        p0, a0 = f.GetPosition(), f.GetOrientationDegrees()
        a0s[u] = a0
        origin[u] = (MM(p0.x), MM(p0.y))
        shape[u] = []
        for k in range(4):
            f.SetOrientationDegrees(a0 + 90 * k)
            px, py = MM(f.GetPosition().x), MM(f.GetPosition().y)
            pads = [(bare(p.GetNetname()), MM(p.GetPosition().x) - px, MM(p.GetPosition().y) - py) for p in f.Pads() if p.GetNetname()]
            l, t, rr, bt = rect_of(f)
            shape[u].append((pads, [(l - px - VIA_ROOM, t - py - VIA_ROOM, rr - px + VIA_ROOM, bt - py + VIA_ROOM)]))
        f.SetOrientationDegrees(a0)
        f.SetPosition(p0)
    # state[u] = [x, y, quarter-turn index]; starts where the part is now
    state = {u: [origin[u][0], origin[u][1], 0] for u in units}

    # Fixed parts (connectors, castellation rows): their pads are ratsnest targets, their courtyards are obstacles
    fixed_pads, obstacles = {}, []
    for r, f in fps.items():
        if FIXED(r):
            for p in f.Pads():
                fixed_pads.setdefault(bare(p.GetNetname()), []).append((MM(p.GetPosition().x), MM(p.GetPosition().y)))
            obstacles.append(rect_of(f))
    bb = b.GetBoardEdgesBoundingBox()
    CX, CY = MM(bb.GetCenter().x), MM(bb.GetCenter().y)
    # Allowed area: the Edge.Cuts outline shrunk by EDGE_MARGIN
    ox0, oy0, ox1, oy1 = outline(b)
    lim = (ox0 + EDGE_MARGIN, oy0 + EDGE_MARGIN, ox1 - EDGE_MARGIN, oy1 - EDGE_MARGIN)

    # ---- Step 3c: cost terms ----
    def weight(net):
        """How much a net's length matters: 0 for GND / unconnected, then prefix weight, then per-net weight, else 1."""
        if net == "GND" or net.startswith("unconnected"):
            return 0.0
        return next((w for p, w in PREFIX_W.items() if net.startswith(p)), None) or NET_W.get(net, 1.0)

    def pads(u):
        """Unit u's pads at its current state: [(net, x, y)]."""
        x, y, k = state[u]
        return [(n, x + dx, y + dy) for n, dx, dy in shape[u][min(k, len(shape[u]) - 1)][0]]

    def boxes(u):
        """Unit u's keep-out rectangles at its current state."""
        x, y, k = state[u]
        return [(x + l, y + t, x + r, y + bt) for l, t, r, bt in shape[u][min(k, len(shape[u]) - 1)][1]]

    def overlap(a, c):
        """Overlap area of two rectangles, mm^2 (0 if they don't touch)."""
        w = min(a[2], c[2]) - max(a[0], c[0])
        h = min(a[3], c[3]) - max(a[1], c[1])
        return w * h if w > 0 and h > 0 else 0.0

    unit_of = {r: u for u in units for r in members[u]}
    nets_of = {u: {n for n, _, _ in shape[u][0][0]} for u in units}
    pad_cache = {}   # unit -> current pads (refreshed after each move, so cost evaluation is fast)

    def net_cost(u):
        """Ratsnest term for unit u: for each pad, weight x distance to the nearest same-net pad on another part."""
        # OPTIMIZE: scans every unit for every pad; a net -> units index would cut this inner loop (it runs 150k x per move).
        s = 0.0
        for n, x, y in pad_cache[u]:
            w = weight(n)
            if not w:
                continue
            best = min((math.hypot(x - px, y - py) for px, py in fixed_pads.get(n, ())), default=1e9)
            for q in units:
                if q != u and n in nets_of[q]:
                    for nn, px, py in pad_cache[q]:
                        if nn == n:
                            best = min(best, math.hypot(x - px, y - py))
            if best < 1e9:
                s += w * best
        return s

    # Layout Guide pairs: which pairs involve each unit (so a move only re-scores its own pairs)
    pair_idx = {}
    for i, (a, c, n, w) in enumerate(PAIRS):
        for r in (a, c):
            if r in unit_of:
                pair_idx.setdefault(unit_of[r], []).append(i)
    fixed_ref_pads = {r: [(bare(p.GetNetname()), MM(p.GetPosition().x), MM(p.GetPosition().y)) for p in fps[r].Pads()] for r in fps if FIXED(r)}

    def ref_pads(r):
        """Current pads of part r (fixed parts from the board, movable ones from the cache)."""
        if r in fixed_ref_pads:
            return fixed_ref_pads[r]
        u = unit_of[r]
        if u == "MAIN":
            return [(n, x, y) for n, x, y in pad_cache[u]]      # main-group pads (the IC's are what pairs name)
        return pad_cache[u]

    def pair_cost(i):
        """Pair term: weight x shortest distance between pads of the pair's net on part A and part B."""
        a, c, n, w = PAIRS[i]
        d = [math.hypot(x1 - x2, y1 - y2) for n1, x1, y1 in ref_pads(a) if n1 == n for n2, x2, y2 in ref_pads(c) if n2 == n]
        return w * min(d) if d else 0.0

    box_cache = {}   # unit -> current keep-out rectangles

    def bad(u):
        """Overlap penalty for unit u: overlap with obstacles and other units, + 20 x distance outside the allowed area."""
        s = 0.0
        for bx in box_cache[u]:
            s += sum(overlap(bx, o) for o in obstacles)
            for q in units:
                if q != u:
                    s += sum(overlap(bx, c) for c in box_cache[q])
            s += 20 * (max(0, lim[0] - bx[0]) + max(0, bx[2] - lim[2]) + max(0, lim[1] - bx[1]) + max(0, bx[3] - lim[3]))
        return s

    # Neighbours: units sharing a non-GND net (moving u changes their net cost too)
    neigh = {u: {q for q in units if q != u and (nets_of[u] & nets_of[q]) - {"GND"}} for u in units}

    def refresh(u):
        pad_cache[u] = pads(u)
        box_cache[u] = boxes(u)
    for u in units:
        refresh(u)

    # Function-group pulls: (member unit, anchor unit) for every member not already in the same unit as its anchor
    pulls = [(unit_of[m], unit_of[refs[0]]) for refs in GROUPS.values() for m in refs[1:]
             if m in unit_of and refs[0] in unit_of and unit_of[m] != unit_of[refs[0]]]
    pull_idx = {}
    for i, (a, c) in enumerate(pulls):
        pull_idx.setdefault(a, []).append(i)
        pull_idx.setdefault(c, []).append(i)

    def pull_cost(i):
        a, c = pulls[i]
        return GROUP_W * math.hypot(state[a][0] - state[c][0], state[a][1] - state[c][1])

    def local(u, lam):
        """Only the cost terms that change when unit u moves (fast); overlap counted x2 (both sides of each overlap)."""
        return (sum(net_cost(q) for q in {u} | neigh[u]) + sum(pair_cost(i) for i in pair_idx.get(u, ()))
                + sum(pull_cost(i) for i in pull_idx.get(u, ()))
                + lam * 2 * bad(u))

    def total(lam):
        """Whole-board cost (for progress printing)."""
        return (sum(net_cost(u) for u in units) + sum(pair_cost(i) for i in range(len(PAIRS)))
                + sum(pull_cost(i) for i in range(len(pulls))) + lam * sum(bad(u) for u in units))

    # ---- Step 3d: the annealing loop ----
    rnd = random.Random(SEED)
    T0, T1 = 3.0, 0.02                               # start / end temperature
    singles = [u for u in units if u != "MAIN"]
    for it in range(MOVES):
        frac = it / MOVES                            # 0 -> 1 through the run
        T = T0 * (T1 / T0) ** frac                   # temperature falls geometrically
        lam = 5 + 400 * frac                         # overlap penalty ramps up so the result ends legal
        u = "MAIN" if rnd.random() < 0.04 else rnd.choice(singles)
        old = list(state[u])
        before = local(u, lam)
        m = rnd.random()
        if u != "MAIN" and m < 0.15:
            # rotate: pick a new quarter turn
            state[u][2] = rnd.randrange(4)
        elif u != "MAIN" and m < 0.25:
            # swap: exchange positions with another single part, then accept/undo both together
            q = rnd.choice(singles)
            if q == u:
                continue
            oq = list(state[q])
            before += local(q, lam)
            state[u][0], state[u][1], state[q][0], state[q][1] = oq[0], oq[1], old[0], old[1]
            refresh(u)
            refresh(q)
            after = local(u, lam) + local(q, lam)
            if after > before and rnd.random() > math.exp((before - after) / T):
                state[u], state[q] = old, oq
                refresh(u)
                refresh(q)
            continue
        else:
            # nudge: random step, big early and small late (the main group takes smaller steps)
            s = (0.1 + 1.5 * (1 - frac)) if u == "MAIN" else (0.3 + 10 * (1 - frac))
            state[u][0] = old[0] + rnd.gauss(0, s)
            state[u][1] = old[1] + rnd.gauss(0, s)
        refresh(u)
        after = local(u, lam)
        # annealing rule: keep improvements; keep a worse result with probability exp(-increase / T), else undo
        if after > before and rnd.random() > math.exp((before - after) / T):
            state[u] = old
            refresh(u)
        if it % 25000 == 0:
            print(f"  move {it}: cost {total(lam):.0f}", flush=True)

    # ---- Step 3e: write back ----
    # write back, on a 0.05 mm grid; the main group moves by one common offset
    gx, gy = state["MAIN"][0] - origin["MAIN"][0], state["MAIN"][1] - origin["MAIN"][1]
    gx, gy = round(gx * 20) / 20, round(gy * 20) / 20
    for r in group:
        f = fps[r]
        f.SetPosition(pcbnew.VECTOR2I(f.GetPosition().x + mm(gx), f.GetPosition().y + mm(gy)))
    for u in singles:
        x, y, k = state[u]
        f = fps[u]
        f.SetOrientationDegrees(a0s[u] + 90 * k)
        f.SetPosition(pcbnew.VECTOR2I(mm(round(x * 20) / 20), mm(round(y * 20) / 20)))
    # Re-score after grid snapping and report any overlap that is left (needs a hand fix)
    state["MAIN"][0], state["MAIN"][1] = origin["MAIN"][0] + gx, origin["MAIN"][1] + gy
    for u in units:
        refresh(u)
    left = {u: round(bad(u), 2) for u in units if bad(u) > 0.01}
    mcu = fps[MAIN].GetPosition()
    print(f"place: main group ({MAIN}) at ({MM(mcu.x) - CX:+.2f}, {MM(mcu.y) - CY:+.2f}) mm from the board centre; "
          f"{len(singles)} parts placed; cost {total(0):.0f}; overlaps (mm^2): {left or 'none'}")


# ---------------------------------------------------------------------------------------------------------------
# Steps 1 and 4: ratsnest length (the before/after score)
# ---------------------------------------------------------------------------------------------------------------
def ratsnest(b):
    """Total ratsnest length (minimum spanning tree per net, GND excluded), mm.

    Minimum spanning tree = the shortest set of straight lines that joins all of a net's pads (what KiCad's
    ratsnest shows). Built with Prim's method: start at one pad, repeatedly add the nearest pad not yet joined.
    """
    # Collect pad positions per net
    nets = {}
    for f in b.GetFootprints():
        for p in f.Pads():
            n = bare(p.GetNetname())
            if n and n != "GND" and not n.startswith("unconnected"):
                nets.setdefault(n, []).append((MM(p.GetPosition().x), MM(p.GetPosition().y)))
    tot = 0.0
    for pts in nets.values():
        pts = list(dict.fromkeys(pts))           # drop duplicate points
        if len(pts) < 2:
            continue
        # d[i] = distance from pad i to the nearest pad already in the tree
        inT, d = {0}, [math.hypot(pts[0][0] - x, pts[0][1] - y) for x, y in pts]
        for _ in range(len(pts) - 1):
            j = min((i for i in range(len(pts)) if i not in inT), key=lambda i: d[i])
            tot += d[j]
            inT.add(j)
            d = [min(d[i], math.hypot(pts[j][0] - pts[i][0], pts[j][1] - pts[i][1])) for i in range(len(pts))]
    return tot


# ---------------------------------------------------------------------------------------------------------------
# Main: steps 1-4
# ---------------------------------------------------------------------------------------------------------------
def main():
    b = pcbnew.LoadBoard(str(PCB))
    print(f"ratsnest before: {ratsnest(b):.0f} mm")
    if "--clear" in args:
        clear(b)
    if "--place" in args:
        place(b)
    print(f"ratsnest after: {ratsnest(b):.0f} mm")
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))


if __name__ == "__main__":
    main()
