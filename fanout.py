"""Fan-out for a GND / sig / sig / GND stackup: short F.Cu joins, then a via for every connection.

WHAT IT DOES
  "Fan-out" = getting every pad's signal off the top layer and down to the inner layers where it can be routed.
  On this stackup F.Cu and B.Cu are GND pours, so the top layer may only carry very short stubs; real routing
  happens on In1/In2. This script adds those stubs and vias automatically, after placement and before inner routing.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/fanout.py --board B [--pcb F] [--via D] [--power-first]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/fanout.py --board hardware/<BOARD>
  --via D          via diameter, mm (default: the board's Default-class via; the drill keeps its annular ring)
  --power-first    give power-net groups their vias before the main-IC signal pins
  --pcb F          work on another .kicad_pcb with the same board.toml settings
  --debug NET      print every via candidate tried for NET and why it was rejected

  Run after placement (tools/place.py, tools/fixup_placement.py, the hand pass). F.Cu and B.Cu are GND pours, so F.Cu
  only carries short stubs:
    1. Top joins: same-net pads on different parts within JOIN mm are joined on F.Cu (straight, else an L), shortest
       first, if the track clears everything else. That's how each cap meets its main-IC pin, and how the buck hot
       loop, the LDO caps, the ESD caps and the oscillator chain stay on the surface (the Layout Guide's block rules).
    2. Vias: every group of pads joined on top that still has to reach the rest of its net gets a via, from a short
       stub. Pads of [pcb] through_refs (default: fixed_refs, e.g. castellations) need none: they're plated through to
       In1/In2. Every GND pad gets its own stitching via into the B.Cu pour (the F.Cu pour takes it directly). Main-IC
       pins fan in under the body. The exposed pad gets a via grid.
    3. In1/In2 are left for tools/route_inner.py (everything here is locked first).
  BGA main IC (pad names like "A1"): step 0 gives EVERY netted ball, GND included, a dog-bone first: a NECK_W stub to a
  through via in the diagonal gap pointing away from the package centre (each ball owns one gap, so the vias never
  collide). Via [pcb.fanout] bga_via / bga_drill (default 0.45 / 0.3, the smallest JLCPCB hole without a surcharge: at 0.8 mm pitch that leaves 0.14 mm to the next
  ball and one 0.1 mm track between vias). [pcb.fanout] centre_gap nets dog-bone toward the package centre-line gap
  instead. Caps at a BGA then get their own via instead of a top join to the ball (a join would cross the dog-bones),
  and the GND pour under the body doesn't have to hold the GND balls together.
  Track widths are the Layout Guide's (Section 1 net classes): the [pcb.netclasses] widths. Prints anything it couldn't
  place.

  board.toml: [pcb] fixed_refs, through_refs (optional); [pcb.netclasses]; [pcb.fanout] bga_via, bga_drill,
  centre_gap (BGA only); clearance, via size, signal width, neck width and edge keep-out from hwpcb.rules() (the
  board's Default net class, [pcb.rules] overrides).

TERMS
  dog-bone fan-out: on a BGA (ball grid array) each ball gets a short stub ("neck") to a via placed in the gap between
      four balls; seen from above, ball + neck + via looks like a dog bone.
  stitching via: a via whose only job is to tie GND copper on one layer to GND copper on another.
  exposed pad (EPAD): the big metal pad under a QFP's body, usually GND; a grid of vias sinks its heat and current.
  through_refs: parts whose pads already reach every layer (castellations: half-cut plated holes on a module's edge;
      THT connectors).
  netclass: a named group of nets sharing a track width / clearance ([pcb.netclasses]).
  Kruskal: build connections shortest-first, skipping any that would join two pads already connected
      (union-find = the parent[] / find() bookkeeping that tracks "already connected").

PSEUDOCODE
  0. Load the board; index all F.Cu pads + courtyards. If the main IC is a BGA: dog-bone every netted ball.
  1. Top joins: list same-net pad pairs on different parts within JOIN mm (with the main-IC rules: radial only, caps
     at the IC join only their own pin); shortest first, join on F.Cu (straight, then L-shapes) where it clears.
  2. Vias: group the top-joined pads per net; every group that isn't the whole net and has no through_refs pad needs
     one via. Main-IC signal pins go first (they need their lanes). Try candidate spots:
       main-IC pins: fan IN under the body, straight out at increasing depth, then small sideways jogs
       other pads: rings of spots around the pad at increasing distance and angle
     a spot must be inside the board edge margin, outside other parts' courtyards, clear of other-net copper,
     and the stub to it must clear too.
  3. GND: every GND pad gets a stitching via (the main-IC exposed pad gets an EPAD_GRID x EPAD_GRID grid).
  4. Save; print counts and anything that found no spot.

Generalized from Series-Infra tools/fanout.py (cf05a56; synced to 7e154ee: BGA dog-bones, [pcb.fanout] centre_gap,
local-label net names, rules from the board instead of hard-coded numbers).
"""
import math
import pcbnew
from hwpcb import setup, opt, fixed_refs, bare, rules
from hwboard import assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings: board rules, board.toml, command line
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
mm, MM = pcbnew.FromMM, pcbnew.ToMM     # mm -> KiCad internal units (nm), and back
MAIN = board.main_ref
# parts whose pads are plated through to the inner layers, so they need no fan-out via (castellations, THT connectors)
THROUGH = cfg.get("through_refs", fixed_refs(board, cfg))
# AGENT: through_refs defaults to fixed_refs. An SMD connector in fixed_refs does need vias: list only the plated-through
#   parts in [pcb] through_refs then.

R = rules(PCB, cfg)                # the board's Default net class + [pcb.rules] (Series-Infra: series rules, MS-08)
CLR = R["clearance"]               # copper clearance, mm
VIA_D = opt(args, "--via", R["via_diameter"], float)     # mm
VIA_HOLE = round(VIA_D - (R["via_diameter"] - R["via_drill"]), 2)   # keeps the board's annular ring
POWER_FIRST = "--power-first" in args
JOIN = 3.0                         # mm: same-net pads closer than this are joined on F.Cu
WIDTH = {bare(n): c["width"] for c in cfg["netclasses"].values() for n in c["nets"]}   # "/NAME" or "NAME"
SIG_W = R["track_width"]
NECK_W = R["neck_width"]           # main-IC escape stubs: 0.5 mm pitch with a cap at the next pin leaves no room for 0.15
EPAD_GRID = 5
# AGENT: board-specific assumptions still in this file (tuned on Board-M-F28386D rev 1, 176-pin HLQFP main IC):
#   - CLR / VIA_D / SIG_W come from the board's Default net class; NECK_W ([pcb.rules] neck_width, default 0.1 mm)
#     assumes 0.5 mm pin pitch with a cap at the next pin. Change it for another pitch.
#   - EPAD_GRID 5 x 5 vias, and "a GND pad wider than 3 mm on the main IC is the exposed pad": fine for a QFP with an EP,
#     but a part with no EP (e.g. the TMS570 PGE LQFP-144) simply gets no grid. Check that's what you want.
#   - near_main() uses a 4.5 mm margin around the main IC courtyard, and joins at the IC allow 0.8 mm of lateral
#     offset; fan-in vias try 14 rows at 0.5 mm. Re-tune them if a smaller IC leaves less room under its body.
EDGE_CLR = R["edge_keepout"]       # vias stay this far inside the board edge, mm ([pcb.rules] edge_keepout, default 0.5)
# TODO: the 4.5 mm near_main margin, 0.8 mm lateral limit and 14 fan-in rows (see AGENT note) should be [pcb.fanout] options.
# QOL: there's no ~*.lck check before saving.
DEBUG = opt(args, "--debug", None)


# --- geometry -------------------------------------------------------------------------------------------------------
def seg_pt(ax, ay, bx, by, px, py):
    """Distance from point (px, py) to segment a-b (project onto the segment, clamp to its ends)."""
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(ax + t * dx - px, ay + t * dy - py)

def seg_seg(a, b):
    """Distance between two segments (0 if they cross)."""
    (ax, ay, bx, by), (cx, cy, dx, dy) = a, b
    def ccw(p, q, r):
        # sign tells which side of line p-q the point r is on
        return (r[1] - p[1]) * (q[0] - p[0]) - (q[1] - p[1]) * (r[0] - p[0])
    A, B, C, D = (ax, ay), (bx, by), (cx, cy), (dx, dy)
    if ccw(A, B, C) * ccw(A, B, D) < 0 and ccw(C, D, A) * ccw(C, D, B) < 0:
        return 0.0
    return min(seg_pt(ax, ay, bx, by, cx, cy), seg_pt(ax, ay, bx, by, dx, dy),
               seg_pt(cx, cy, dx, dy, ax, ay), seg_pt(cx, cy, dx, dy, bx, by))

def rect_seg(r, s):
    """Distance from an axis-aligned rect (l, t, r, b) to a segment."""
    l, t, rr, bt = r
    ax, ay, bx, by = s
    if l <= ax <= rr and t <= ay <= bt or l <= bx <= rr and t <= by <= bt:
        return 0.0
    edges = [(l, t, rr, t), (rr, t, rr, bt), (rr, bt, l, bt), (l, bt, l, t)]
    return min(seg_seg(s, e) for e in edges)


class Copper:
    """Everything already on F.Cu (pads, tracks) and every via, with a coarse grid index.

    The index splits the board into 1 mm cells and remembers which items touch each cell, so a clearance check
    only looks at nearby items instead of the whole board."""
    def __init__(self):
        self.items, self.grid = [], {}

    def _cells(self, l, t, r, b):
        """Every 1 mm cell (i, j) that the box (l, t, r, b) touches."""
        for i in range(int(math.floor(l)), int(math.floor(r)) + 1):
            for j in range(int(math.floor(t)), int(math.floor(b)) + 1):
                yield i, j

    def add(self, kind, net, geom, extent):
        """Record an item: kind "pad" (rect), "trk" (x1, y1, x2, y2, width) or "via" (x, y, diameter)."""
        k = len(self.items)
        self.items.append((kind, net, geom))
        for c in self._cells(*extent):
            self.grid.setdefault(c, []).append(k)

    def near(self, l, t, r, b):
        """Items in or within one cell of the box (each once)."""
        seen = set()
        for c in self._cells(l - 1, t - 1, r + 1, b + 1):
            for k in self.grid.get(c, ()):
                if k not in seen:
                    seen.add(k)
                    yield self.items[k]

    def clear_seg(self, s, w, net, top=True):
        """True if a track segment of width w on net clears all other-net copper on F.Cu (and vias)."""
        l, r = min(s[0], s[2]) - w, max(s[0], s[2]) + w
        t, b = min(s[1], s[3]) - w, max(s[1], s[3]) + w
        for kind, n, g in self.near(l, t, r, b):
            if n == net:
                continue
            if kind == "pad" and rect_seg(g, s) < w / 2 + CLR:
                if net == DEBUG:
                    print("      seg blocked by pad", n, [round(v, 2) for v in g], round(rect_seg(g, s), 3))
                return False
            if kind == "trk" and seg_seg(g[:4], s) < (g[4] + w) / 2 + CLR:
                if net == DEBUG:
                    print("      seg blocked by trk", n, [round(v, 2) for v in g])
                return False
            if kind == "via" and seg_pt(*s, g[0], g[1]) < (g[2] + w) / 2 + CLR:
                return False
        return True

    def clear_via(self, x, y, d, net):
        """True if a via of diameter d at (x, y) on net clears other-net copper, other vias, and sits in no pad."""
        for kind, n, g in self.near(x - d, y - d, x + d, y + d):
            if kind == "via":
                gap = math.hypot(x - g[0], y - g[1]) - (d + g[2]) / 2
                if gap < (CLR if n != net else 0.2):        # same-net vias: keep holes apart too
                    return False
            elif n != net:
                if kind == "pad" and rect_seg(g, (x, y, x, y)) < d / 2 + CLR:
                    return False
                if kind == "trk" and seg_pt(*g[:4], x, y) < (g[4] + d) / 2 + CLR:
                    return False
            elif kind == "pad" and rect_seg(g, (x, y, x, y)) < d / 2 + 0.05:
                return False                                 # no via in a pad (no via-in-pad on this board)
        return True


def main():
    # ---------------------------------------------------------------------------------------------------------------
    # Step 0: load the board, set the via minimums, index pads and courtyards
    # ---------------------------------------------------------------------------------------------------------------
    b = pcbnew.LoadBoard(str(PCB))
    ds = b.GetDesignSettings()
    ds.m_MinThroughDrill = mm(VIA_HOLE)
    ds.m_ViasMinSize = mm(VIA_D)
    bb = b.GetBoardEdgesBoundingBox()
    BL, BT, BR, BB = (MM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom()))
    cu = Copper()
    pads, crt = [], []
    for f in b.GetFootprints():
        r = f.GetReference()
        c = f.GetCourtyard(pcbnew.F_CrtYd)
        cb = c.BBox() if not c.IsEmpty() else f.GetBoundingBox(False)
        crt.append((r, (MM(cb.GetLeft()), MM(cb.GetTop()), MM(cb.GetRight()), MM(cb.GetBottom()))))
        for p in f.Pads():
            if not p.IsOnLayer(pcbnew.F_Cu):
                continue
            pb = p.GetBoundingBox()
            rect = (MM(pb.GetLeft()), MM(pb.GetTop()), MM(pb.GetRight()), MM(pb.GetBottom()))
            n = p.GetNetname()
            cu.add("pad", n, rect, rect)
            pads.append(dict(ref=r, num=p.GetNumber(), net=n, x=MM(p.GetPosition().x), y=MM(p.GetPosition().y),
                             rect=rect, fp=f, pad=p, pth=r in THROUGH))   # through_refs: plated through
    u = b.FindFootprintByReference(MAIN)
    UX, UY = MM(u.GetPosition().x), MM(u.GetPosition().y)
    ucrt = dict(crt)[MAIN]

    def add_track(s, w, net):
        """Add a locked F.Cu track segment s = (x1, y1, x2, y2), width w, and index it."""
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(mm(s[0]), mm(s[1])))
        t.SetEnd(pcbnew.VECTOR2I(mm(s[2]), mm(s[3])))
        t.SetWidth(mm(w))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(b.FindNet(net))
        t.SetLocked(True)
        b.Add(t)
        cu.add("trk", net, (*s, w), (min(s[0], s[2]) - w, min(s[1], s[3]) - w, max(s[0], s[2]) + w, max(s[1], s[3]) + w))

    def add_via(x, y, net):
        """Add a locked through via (VIA_D / VIA_HOLE) and index it."""
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
        v.SetWidth(mm(VIA_D))
        v.SetDrill(mm(VIA_HOLE))
        v.SetNet(b.FindNet(net))
        v.SetLocked(True)
        b.Add(v)
        cu.add("via", net, (x, y, VIA_D), (x - VIA_D, y - VIA_D, x + VIA_D, y + VIA_D))

    # track width for a net: its netclass width, else the default signal width
    width = lambda n: WIDTH.get(bare(n), SIG_W)

    # 0. BGA dog-bones (before anything else: the pattern is fixed by the ball grid)
    balls = [p for p in pads if p["ref"] == MAIN]
    BGA = bool(balls) and not any(p["num"].isdigit() for p in balls)     # BGA ball names are letter+number ("A1")
    bga_nets, nbone = set(), 0
    if BGA:
        fo = cfg.get("fanout", {})
        bv, bd = fo.get("bga_via", 0.45), fo.get("bga_drill", 0.3)
        # nets whose dog-bone goes into the centre-line gap (only valid for the two rows next to the centre line): e.g.
        # Board-M-STM32N6 VLXSMPS (row G), which keeps its vias > 1 mm from VDDA18PMU (E1) for the analog-vs-SW rule
        CENTRE_GAP = {bare(x) for x in fo.get("centre_gap", [])}
        # ball pitch = smallest spacing between distinct ball x positions
        xs = sorted({round(p["x"], 3) for p in balls})
        pitch = min(b_ - a_ for a_, b_ in zip(xs, xs[1:]))
        for p in balls:
            n = p["net"]
            if not n or n.startswith("unconnected"):
                continue
            # via half a pitch diagonally, away from the package centre
            vx = p["x"] + (pitch / 2 if p["x"] >= UX else -pitch / 2)
            vy = p["y"] + (pitch / 2 if p["y"] >= UY else -pitch / 2)
            if bare(n) in CENTRE_GAP:          # into the unused gap on the package centre line instead
                vy = p["y"] + (pitch / 2 if p["y"] < UY else -pitch / 2)
            add_track((p["x"], p["y"], vx, vy), NECK_W, n)
            v = pcbnew.PCB_VIA(b)
            v.SetPosition(pcbnew.VECTOR2I(mm(vx), mm(vy)))
            v.SetWidth(mm(bv))
            v.SetDrill(mm(bd))
            v.SetNet(b.FindNet(n))
            v.SetLocked(True)
            b.Add(v)
            cu.add("via", n, (vx, vy, bv), (vx - bv, vy - bv, vx + bv, vy + bv))
            bga_nets.add(n)
            nbone += 1
        # the BGA via may be smaller than the board's Default via: lower the board minimums so DRC accepts it
        ds.m_MinThroughDrill = mm(min(bd, VIA_HOLE))
        ds.m_ViasMinSize = mm(min(bv, VIA_D))
        print(f"BGA {MAIN}: {nbone} dog-bones ({bv}/{bd} via, pitch {pitch:.2f} mm)")

    # ---------------------------------------------------------------------------------------------------------------
    # Step 1: top joins (Kruskal over close same-net pad pairs, shortest first)
    # ---------------------------------------------------------------------------------------------------------------
    # 1. top joins (Kruskal over close same-net pad pairs, shortest first)
    parent = list(range(len(pads)))      # union-find: pads with the same root are already joined on top
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def near_main(p):
        # within 4.5 mm of the main IC courtyard (the pin caps and the fan-out band)
        return (ucrt[0] - 4.5 < p["x"] < ucrt[2] + 4.5 and ucrt[1] - 4.5 < p["y"] < ucrt[3] + 4.5)

    # Candidate pairs: same net, different parts, not both through_refs parts, no cap-to-cap joins at the main IC
    cand = []
    # OPTIMIZE: all-pairs pad loop (O(n^2)); grouping pads by net first would only compare pads that can match.
    for i, a in enumerate(pads):
        if not a["net"] or a["net"] == "GND" or a["net"].startswith("unconnected") or (BGA and a["ref"] == MAIN):
            continue
        for j in range(i + 1, len(pads)):
            c = pads[j]
            if BGA and c["ref"] == MAIN:
                continue                                   # balls already have their dog-bone
            if c["net"] == a["net"] and c["ref"] != a["ref"] and not (a["pth"] and c["pth"]) \
                    and not (near_main(a) and near_main(c) and MAIN not in (a["ref"], c["ref"])):
                # (caps at the main IC join only their own pin: cap-to-cap tracks would wall off the fan-out band)
                d = math.hypot(a["x"] - c["x"], a["y"] - c["y"])
                if MAIN in (a["ref"], c["ref"]) and a["ref"] != c["ref"]:
                    m, o = (a, c) if a["ref"] == MAIN else (c, a)
                    dx, dy = m["x"] - UX, m["y"] - UY
                    lateral = abs(o["y"] - m["y"]) if abs(dx) > abs(dy) else abs(o["x"] - m["x"])
                    if lateral > 0.8:
                        continue                       # only radial joins at the main IC: sideways ones cross the lanes
                if d <= JOIN:
                    cand.append((d, i, j))
    # Shortest first; skip pairs already connected; try straight, then the two L-shapes
    joins = 0
    for d, i, j in sorted(cand):
        if find(i) == find(j):
            continue
        a, c = pads[i], pads[j]
        n = a["net"]
        # width: netclass width, but no wider than the smaller pad, and never below the signal width
        w = min(width(n), min(a["rect"][2] - a["rect"][0], a["rect"][3] - a["rect"][1],
                              c["rect"][2] - c["rect"][0], c["rect"][3] - c["rect"][1]))
        w = max(w, SIG_W)
        routes = [[(a["x"], a["y"], c["x"], c["y"])],
                  [(a["x"], a["y"], c["x"], a["y"]), (c["x"], a["y"], c["x"], c["y"])],
                  [(a["x"], a["y"], a["x"], c["y"]), (a["x"], c["y"], c["x"], c["y"])]]
        if MAIN in (a["ref"], c["ref"]):                    # at the main IC: straight, or out from the pin then over
            m, o = (a, c) if a["ref"] == MAIN else (c, a)
            if abs(m["x"] - UX) > abs(m["y"] - UY):
                routes = [routes[0], [(m["x"], m["y"], o["x"], m["y"]), (o["x"], m["y"], o["x"], o["y"])]]
            else:
                routes = [routes[0], [(m["x"], m["y"], m["x"], o["y"]), (m["x"], o["y"], o["x"], o["y"])]]
        elif near_main(a) or near_main(c):
            routes = routes[:1]
        for route in routes:
            if all(cu.clear_seg(s, w, n) for s in route):
                for s in route:
                    if s[0] != s[2] or s[1] != s[3]:
                        add_track(s, w, n)
                parent[find(i)] = find(j)
                joins += 1
                break

    # ---------------------------------------------------------------------------------------------------------------
    # Step 2: vias for every top-joined group that still has to reach the rest of its net
    # ---------------------------------------------------------------------------------------------------------------
    # 2. vias. Groups of top-joined pads per net; a group needs a via unless it's the whole net or holds a through_refs pad
    groups = {}
    for i, p in enumerate(pads):
        if p["net"] and not p["net"].startswith("unconnected") and p["net"] != "GND" and not (BGA and p["ref"] == MAIN):
            groups.setdefault(find(i), []).append(i)
    per_net = {}
    for g in groups.values():
        per_net.setdefault(pads[g[0]]["net"], []).append(g)

    def outward(p):
        """Unit direction to search for a via from pad p."""
        if p["ref"] == MAIN or near_main(p):                 # pins and the caps at them: radially away from the main IC
            dx, dy = p["x"] - UX, p["y"] - UY
            return (math.copysign(1, dx), 0) if abs(dx) > abs(dy) else (0, math.copysign(1, dy))
        # other parts: from the footprint centre out through this pad (straight up if the pad is at the centre)
        f = p["fp"].GetPosition()
        dx, dy = p["x"] - MM(f.x), p["y"] - MM(f.y)
        L = math.hypot(dx, dy)
        return (dx / L, dy / L) if L > 0.05 else (0, -1)

    def inside_other_courtyard(x, y, own):
        """True if a via at (x, y) would sit under another part's body."""
        r = VIA_D / 2
        for ref, (l, t, rr, bt) in crt:
            if ref == own:
                continue                                   # (the main IC's own pins fan in under its body)
            if ref in THROUGH:
                continue                                   # through_refs pads are checked as copper
            m = 0 if ref == MAIN else 0.25            # courtyard minus its margin ~ the part's body
            if l + m - r < x < rr - m + r and t + m - r < y < bt - m + r:
                return True
        return False

    def try_via(p, net, w):
        """Find a via spot for pad p on net (stub width w); place stub + via at the first spot that passes. True if placed."""
        if p["ref"] == MAIN:
            w = min(w, NECK_W) if bare(net) not in WIDTH else min(w, 0.25)
        ox, oy = outward(p)
        hx, hy = (p["rect"][2] - p["rect"][0]) / 2, (p["rect"][3] - p["rect"][1]) / 2
        bend = None
        if p["ref"] == MAIN:               # fan IN: from the pad's inner end, under the body, toward the exposed pad
            ox, oy = -ox, -oy
            tip = abs(ox) * hx + abs(oy) * hy
            sx, sy = p["x"] + ox * (tip - 0.1), p["y"] + oy * (tip - 0.1)
            lat = (-oy, ox)                                # sideways direction (along the pin row)
            base = tip + CLR + 0.05                        # pad centre -> first via row (past the pad's inner end)
            cands = []
            # straight out at every depth first (that staggers neighbours: short, long, short...), then jog sideways
            for k in (0, 1, -1, 2, -2):                   # jogs of more than 1 mm wall off the next pins' lanes
                for row in range(14):
                    dist = base + VIA_D / 2 + row * 0.5
                    off = k * 0.5
                    vx, vy = p["x"] + ox * dist + lat[0] * off, p["y"] + oy * dist + lat[1] * off
                    # a jogged via needs a bend point: go straight in first, then across
                    bd = tip + w / 2 + CLR + 0.05 if k else None
                    cands.append((vx, vy, None if bd is None else (p["x"] + ox * max(bd, dist - abs(off)) , p["y"] + oy * max(bd, dist - abs(off)))))
        else:
            # other pads: rings at growing distance; on each ring try the outward direction first, then wider angles
            sx, sy = p["x"], p["y"]
            reach = abs(ox) * hx + abs(oy) * hy if (ox, oy) != (0, -1) else max(hx, hy)
            cands = []
            for dist in (0.0, 0.25, 0.5, 0.8, 1.2, 1.7, 2.3):
                for ang in (0, 30, -30, 60, -60, 90, -90, 120, -120, 150, -150, 180):
                    c, s_ = math.cos(math.radians(ang)), math.sin(math.radians(ang))
                    vx, vy = ox * c - oy * s_, ox * s_ + oy * c       # outward direction rotated by ang
                    rr = reach + VIA_D / 2 + CLR + dist
                    cands.append((sx + vx * rr, sy + vy * rr, None))
        dbg = net == DEBUG
        for x, y, bend in cands:
            if dbg:
                print(f"    cand {x:.2f},{y:.2f} bend {bend}: crt={inside_other_courtyard(x, y, p['ref'])} "
                      f"via={cu.clear_via(x, y, VIA_D, net)} "
                      f"seg={[cu.clear_seg(s, w, net) for s in ([(sx, sy, x, y)] if bend is None else [(sx, sy, *bend), (*bend, x, y)])]}")
            # inside the board edge margin
            if not (BL + EDGE_CLR + VIA_D / 2 < x < BR - EDGE_CLR - VIA_D / 2 and BT + EDGE_CLR + VIA_D / 2 < y < BB - EDGE_CLR - VIA_D / 2):
                continue
            if inside_other_courtyard(x, y, p["ref"]):
                continue
            if not cu.clear_via(x, y, VIA_D, net):
                continue
            route = [(sx, sy, x, y)] if bend is None else [(sx, sy, bend[0], bend[1]), (bend[0], bend[1], x, y)]
            if not all(cu.clear_seg(s, w, net) for s in route):
                continue
            for s in route:
                add_track(s, w, net)
            add_via(x, y, net)
            return True
        return False

    # Decide which groups need a via, and in what order
    fails, nvia = [], 0
    todo = []
    for net, gs in per_net.items():
        if len(gs) < 2 and not any(pads[i]["pth"] for g in gs for i in g) and net not in bga_nets:
            continue                                       # whole net joined on top
        for g in gs:
            if any(pads[i]["pth"] for i in g):
                continue                                   # reaches In1/In2 through the through_refs pad
            main_only = all(pads[i]["ref"] == MAIN for i in g)
            # QOL: POWER_FIRST flips the 0/1 sort key with XOR; a named sort key would read more clearly.
            first = min(int(pads[i]["num"]) if pads[i]["num"].isdigit() else 999 for i in g)
            todo.append(((0 if main_only else 1) ^ POWER_FIRST, first, net, g))   # main-IC signal pins take their lanes first
    for _, _, net, g in sorted(todo):
        # pin+cap groups at the main IC fan in from the pin; other groups use whichever pad has room
        order = sorted(g, key=lambda i: (pads[i]["ref"] != MAIN, pads[i]["ref"]))   # main-IC pin first: fan in
        w = min(width(net), 0.3) if bare(net) in WIDTH else SIG_W
        if any(try_via(pads[i], net, w) for i in order):
            nvia += 1
        else:
            fails.append(f"{net} ({', '.join(pads[i]['ref'] + '.' + pads[i]['num'] for i in g)})")

    # ---------------------------------------------------------------------------------------------------------------
    # Step 3: GND stitching vias
    # ---------------------------------------------------------------------------------------------------------------
    # GND: a stitching via at every GND pad (EPAD gets a grid)
    gnd_fail = []
    for p in pads:
        if p["net"] != "GND" or p["pth"] or (BGA and p["ref"] == MAIN):
            continue
        if p["ref"] == MAIN and p["num"] == "EPAD" or (p["ref"] == MAIN and (p["rect"][2] - p["rect"][0]) > 3):
            # exposed pad: an evenly spaced EPAD_GRID x EPAD_GRID grid of vias inside it
            l, t, r, bt = p["rect"]
            for i in range(EPAD_GRID):
                for j in range(EPAD_GRID):
                    x = l + (r - l) * (i + 0.5) / EPAD_GRID
                    y = t + (bt - t) * (j + 0.5) / EPAD_GRID
                    add_via(x, y, "GND")
                    nvia += 1
            continue
        if try_via(p, "GND", 0.3 if p["ref"] != MAIN else 0.2):
            nvia += 1
        else:
            gnd_fail.append(f"{p['ref']}.{p['num']}")

    # ---------------------------------------------------------------------------------------------------------------
    # Step 4: save and report
    # ---------------------------------------------------------------------------------------------------------------
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))
    print(f"fan-out: {joins} top joins, {nvia} vias")
    print(f"  no via found for {len(fails)} groups: {fails}" if fails else "  every group has its via")
    print(f"  GND pads without a stitching via: {gnd_fail}" if gnd_fail else "  every GND pad has a stitching via")


if __name__ == "__main__":
    main()
