"""Routing geometry library for the PCB post-route tools (fatten.py, ...): obstacle map, distances, DRC runner, net classes.

WHAT IT DOES
  Shared pieces every "move / widen copper on a copy, then prove it is still clean" tool needs:
    - Obstacles: every copper item of a board as a capsule (a line segment with a radius: a track's outline; a via or a
      round pad is a capsule with both ends at one point = a disc) per copper layer, with a grid index so a clearance
      test only looks at nearby items. keep = the item's radius + the clearance the rules ask for around it.
      clear(): does a track of half-width hw on a layer keep clear of every OTHER-net item? hits(): which items block it.
      Items carry a key (track / via uuid, or a tag: "pad", "hole", "edge", "zone", "ref") so one can be swapped out.
    - build_obstacles(): the map for a board: tracks, vias, pad outlines (exact polygon edges), PTH holes, board edge,
      rule areas and copper zones of nets other than the plane net (the plane's own pour moves out of the way on refill).
    - Rules: copper clearance, hole clearance, edge clearance, margin; read from the .kicad_pro (net-class clearances,
      board minima) and the .kicad_dru (largest hole_clearance / edge_clearance constraint), each overridable.
    - drc(): kicad-cli DRC (zones refilled, all severities, optional schematic parity) keeping only errors; sig() = a
      violation's signature (type + item descriptions without numbers) to compare before / after; near() = a violation
      within r mm of a segment; new_violations() = errors after that were not there before (shorts compared by item).
    - classes() / class_width(): net-class track widths from a .kicad_pro (first matching pattern, else Default).
    - Keepouts / keepouts(): regions a tool must not change (named rule areas, grown footprint outlines, rects).
    - copper(), layer_names(): the board's copper stack, named L1 (top) .. Ln (bottom) for any layer count.

HOW TO USE (library; KiCad's Python)
    import route_geom as RG
    rules = RG.Rules.from_project(board.pro, overrides=board.cfg["pcb"].get("fatten", {}))
    O = RG.build_obstacles(b, rules, plane="GND")
    O.clear(layer, netcode, x1, y1, x2, y2, half_width)      # mm
    d = RG.drc(path_to_copy)                                 # never on the repo board while KiCad has it open

PSEUDOCODE
  Obstacles.add: store (layer, net, x1, y1, x2, y2, keep, key); register in every 0.5 mm grid square its box touches.
  Obstacles.clear: for each square the new track's box touches, each item once: other net and
                   seg_dist < hw + keep + margin -> False.  hits: the same, collecting the ids.
  build_obstacles: tracks + vias (keyed by uuid, in board order), then pads (outline edges with keep = clearance, a
                   centre point, PTH hole with keep = drill/2 + hole clearance), board edge (keep = edge clearance),
                   rule areas (keep 0) and other-net zones (keep = clearance).
  Rules.from_project: clearance = largest net-class clearance; hole / edge = max(board minimum, largest .kicad_dru
                   constraint of that type); then the overrides.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/tighten.py + widen.py + power_widths.py (2026-12-02). Same
obstacle order as the board-local fatten.py (its result reproduces on that board; see tools/README.md).
# TODO: .kicad_dru parsing takes the largest hole / edge constraint regardless of its condition (conservative).
# TODO: arcs are treated as straight start-end segments.
# OPTIMIZE: Obstacles is pure Python; a numpy batch for clear() would speed up the spreading passes.
"""
import collections, fnmatch, json, math, re, subprocess, time
from pathlib import Path
import pcbnew

MM, NM = pcbnew.ToMM, pcbnew.FromMM     # KiCad internal units (nm) <-> mm
CELL = 0.5                              # mm: grid square of the obstacle index


def log(*a):
    """print with a time stamp, flushed at once (progress shows while the slow DRC runs)."""
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)


def bare(n):
    """Net name without one leading '/' (local labels are '/NAME' in KiCad)."""
    return n[1:] if n.startswith("/") else n


# ---------------------------------------------------------------------------------------------------------------
# Copper stack
# ---------------------------------------------------------------------------------------------------------------
def copper(b):
    """KiCad layer ids of the board's copper layers, top to bottom."""
    return list(b.GetEnabledLayers().CuStack())


def layer_names(b):
    """{layer id: 'L1'..'Ln'} (top = L1)."""
    return {l: f"L{i}" for i, l in enumerate(copper(b), 1)}


# ---------------------------------------------------------------------------------------------------------------
# Distances
# ---------------------------------------------------------------------------------------------------------------
def seg_pt(px, py, x1, y1, x2, y2):
    """Shortest distance (mm) from point (px, py) to segment (x1, y1)-(x2, y2)."""
    vx, vy = x2 - x1, y2 - y1
    L = vx * vx + vy * vy
    t = 0 if L == 0 else max(0, min(1, ((px - x1) * vx + (py - y1) * vy) / L))
    return math.hypot(px - x1 - t * vx, py - y1 - t * vy)


def seg_dist(ax, ay, bx, by, cx, cy, dx, dy):
    """Shortest distance between segments AB and CD (0 if they cross)."""
    def pt(px, py, x1, y1, x2, y2):
        vx, vy = x2 - x1, y2 - y1
        L = vx * vx + vy * vy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / L))
        return math.hypot(px - x1 - t * vx, py - y1 - t * vy)

    def ccw(px, py, qx, qy, rx, ry): return (qx - px) * (ry - py) - (qy - py) * (rx - px)
    d1, d2 = ccw(ax, ay, bx, by, cx, cy), ccw(ax, ay, bx, by, dx, dy)
    d3, d4 = ccw(cx, cy, dx, dy, ax, ay), ccw(cx, cy, dx, dy, bx, by)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 and d2 and d3 and d4:
        return 0.0
    return min(pt(ax, ay, cx, cy, dx, dy), pt(bx, by, cx, cy, dx, dy), pt(cx, cy, ax, ay, bx, by), pt(dx, dy, ax, ay, bx, by))


# ---------------------------------------------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------------------------------------------
class Rules:
    """Clearances (mm) the obstacle model enforces. margin = our extra on top of every clearance."""
    def __init__(s, clearance=0.125, hole=0.3, edge=0.5, margin=0.01):
        s.clr, s.hole, s.edge, s.margin = clearance, hole, edge, margin

    @classmethod
    def from_project(cls, pro, overrides=None):
        """From a .kicad_pro (+ the .kicad_dru next to it); overrides = dict with clearance / hole_clearance /
        edge_clearance / margin keys (e.g. board.toml [pcb.fatten])."""
        pro = Path(pro)
        d = json.loads(pro.read_text(encoding="utf-8"))
        ns = d.get("net_settings", {})
        clr = max([c.get("clearance", 0) or 0 for c in ns.get("classes", [])] or [0.125])
        r = d.get("board", {}).get("design_settings", {}).get("rules", {})
        hole, edge = r.get("min_hole_clearance", 0.0), r.get("min_copper_edge_clearance", 0.0)
        dru = pro.with_suffix(".kicad_dru")
        if dru.exists():
            txt = dru.read_text(encoding="utf-8")
            def biggest(kind):
                return max([float(v) for v in re.findall(r"\(constraint\s+" + kind + r"\s+\(min\s+([\d.]+)mm\)", txt)] or [0.0])
            hole, edge = max(hole, biggest("hole_clearance")), max(edge, biggest("edge_clearance"))
        o = overrides or {}
        return cls(o.get("clearance", clr), o.get("hole_clearance", hole), o.get("edge_clearance", edge), o.get("margin", 0.01))

    def __repr__(s):
        return f"Rules(clearance {s.clr}, hole {s.hole}, edge {s.edge}, margin {s.margin})"


# ---------------------------------------------------------------------------------------------------------------
# Obstacle map
# ---------------------------------------------------------------------------------------------------------------
class Obstacles:
    """Per-layer capsules (x1, y1, x2, y2, keep) with a grid index; keep = item radius + required clearance.
    Net numbers: real net code, or a made-up negative one that clashes with every real net:
    -1-n = an unconnected pad, -9 = board edge, -10-netcode = zone / keep-out outline, -30 = reference keep-out."""
    def __init__(s, rules=None):
        s.rules = rules or Rules()
        s.items = {}                                  # id -> (layer, net, x1, y1, x2, y2, keep, key)
        s.grid = collections.defaultdict(set)         # (layer, i, j) -> ids
        s.bykey = collections.defaultdict(list)       # key -> ids (a via has one per layer)
        s.n = 0

    def add(s, lay, net, x1, y1, x2, y2, keep, key=None):
        i = s.n
        s.n += 1
        s.items[i] = (lay, net, x1, y1, x2, y2, keep, key)
        for c in s._cells(lay, x1, y1, x2, y2, keep):
            s.grid[c].add(i)
        if key:
            s.bykey[key].append(i)
        return i

    def remove(s, i):
        lay, net, x1, y1, x2, y2, keep, key = s.items.pop(i)
        for c in s._cells(lay, x1, y1, x2, y2, keep):
            s.grid[c].discard(i)

    def drop(s, key):
        """Remove every item with this key (a track, or a via on all its layers)."""
        for i in s.bykey.pop(key, []):
            if i in s.items:
                s.remove(i)

    def _cells(s, lay, x1, y1, x2, y2, r):
        i0, i1 = int(math.floor((min(x1, x2) - r) / CELL)), int(math.floor((max(x1, x2) + r) / CELL))
        j0, j1 = int(math.floor((min(y1, y2) - r) / CELL)), int(math.floor((max(y1, y2) + r) / CELL))
        return [(lay, i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]

    def clear(s, lay, net, x1, y1, x2, y2, hw):
        """True if a track of half-width hw from (x1, y1) to (x2, y2) on lay keeps clear of every OTHER-net item."""
        seen, m = set(), s.rules.margin
        for c in s._cells(lay, x1, y1, x2, y2, hw):
            for i in s.grid.get(c, ()):
                if i in seen:
                    continue
                seen.add(i)
                _, n, a, b, c_, d, keep, _k = s.items[i]
                if n == net:
                    continue
                if seg_dist(x1, y1, x2, y2, a, b, c_, d) < hw + keep + m:
                    return False
        return True

    def hits(s, lay, net, x1, y1, x2, y2, hw):
        """Ids of other-net items a track of half-width hw would violate."""
        out, seen, m = [], set(), s.rules.margin
        for c in s._cells(lay, x1, y1, x2, y2, hw):
            for i in s.grid.get(c, ()):
                if i in seen:
                    continue
                seen.add(i)
                _, n, a, b, c_, d, keep, k = s.items[i]
                if n == net:
                    continue
                if seg_dist(x1, y1, x2, y2, a, b, c_, d) < hw + keep + m:
                    out.append(i)
        return out

    def gap(s, lay, net, x1, y1, x2, y2, hw, reach=0.5, kinds=None):
        """Edge-to-edge distance (mm) from a track of half-width hw to the nearest other-net COPPER item (tracks, vias,
        pads; not holes / edge / zones / keep-outs), capped at reach."""
        best, seen, clr = reach, set(), s.rules.clr
        for c in s._cells(lay, x1, y1, x2, y2, hw + reach):
            for i in s.grid.get(c, ()):
                if i in seen:
                    continue
                seen.add(i)
                _, n, a, b, c_, d, keep, k = s.items[i]
                if n == net or k in ("hole", "edge", "zone", "ref", "padc"):
                    continue
                g = seg_dist(x1, y1, x2, y2, a, b, c_, d) - hw - (keep - clr)
                if g < best:
                    best = g
        return max(best, 0.0)


def build_obstacles(b, rules, plane="GND", cu=None):
    """Obstacle map of board b (keys: track / via uuid; tags for the rest). Order: tracks and vias as the board lists
    them, then pads, board edge, zones (the order fixes the ids; fatten.py's regression relies on it)."""
    O = Obstacles(rules)
    cu = cu or copper(b)
    C = rules.clr
    for t in b.GetTracks():
        n, u = t.GetNetCode(), t.m_Uuid.AsString()
        if t.GetClass() == "PCB_VIA":
            x, y = MM(t.GetPosition().x), MM(t.GetPosition().y)
            for L in cu:
                if t.IsOnLayer(L):
                    O.add(L, n, x, y, x, y, MM(t.GetWidth(pcbnew.F_Cu)) / 2 + C, key=u)
        else:
            O.add(t.GetLayer(), n, MM(t.GetStart().x), MM(t.GetStart().y), MM(t.GetEnd().x), MM(t.GetEnd().y),
                  MM(t.GetWidth()) / 2 + C, key=u)
    for f in b.GetFootprints():
        for p in f.Pads():
            n = p.GetNetCode() if p.GetNetCode() > 0 else -1 - len(O.items)   # unconnected pads: their own net
            for L in cu:
                if not p.IsOnLayer(L):
                    continue
                try:
                    ps = p.GetEffectivePolygon(L, pcbnew.ERROR_INSIDE)
                except Exception:
                    ps = None
                pts = []
                if ps is not None and ps.OutlineCount():
                    pts = [(MM(q.x), MM(q.y)) for q in ps.COutline(0).CPoints()]
                if len(pts) < 3:
                    bb = p.GetBoundingBox()
                    l, tp, r, bt = MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())
                    pts = [(l, tp), (r, tp), (r, bt), (l, bt)]
                for k in range(len(pts)):
                    (xa, ya), (xb, yb) = pts[k], pts[(k + 1) % len(pts)]
                    O.add(L, n, xa, ya, xb, yb, C, key="pad")
                cx, cy = sum(q[0] for q in pts) / len(pts), sum(q[1] for q in pts) / len(pts)
                O.add(L, n, cx, cy, cx, cy, 0.0, key="padc")   # a line through the middle can't slip between edges
                if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and p.GetDrillSize().x > 0:
                    hx, hy = MM(p.GetPosition().x), MM(p.GetPosition().y)
                    O.add(L, n, hx, hy, hx, hy, MM(p.GetDrillSize().x) / 2 + rules.hole, key="hole")
    ps = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(ps, False)
    for i in range(ps.OutlineCount()):
        for ch in [ps.COutline(i)] + [ps.CHole(i, h) for h in range(ps.HoleCount(i))]:
            P = [(MM(q.x), MM(q.y)) for q in ch.CPoints()]
            for k in range(len(P)):
                for L in cu:
                    O.add(L, -9, *P[k], *P[(k + 1) % len(P)], rules.edge, key="edge")
    for z in b.Zones():
        if not (z.GetIsRuleArea() or (z.GetNetname() and z.GetNetname() != plane)):
            continue
        o = z.Outline()
        for i in range(o.OutlineCount()):
            P = [(MM(q.x), MM(q.y)) for q in o.COutline(i).CPoints()]
            for L in cu:
                if z.IsOnLayer(L):
                    for k in range(len(P)):
                        O.add(L, -10 - z.GetNetCode(), *P[k], *P[(k + 1) % len(P)], C if not z.GetIsRuleArea() else 0.0, key="zone")
    return O


# ---------------------------------------------------------------------------------------------------------------
# DRC
# ---------------------------------------------------------------------------------------------------------------
def drc(p, parity=True, kicad_cli=None):
    """kicad-cli DRC with zone refill (+ schematic parity), all severities asked for, only errors kept in "violations"
    (--severity-error silently drops some, e.g. starved_thermal in KiCad 10). Writes <p>.drc.json next to p."""
    if kicad_cli is None:
        from hwboard import KICAD_CLI as kicad_cli
    j = Path(str(p) + ".drc.json")
    subprocess.run([str(kicad_cli), "pcb", "drc", "--format", "json", "--severity-all", "--refill-zones"]
                   + (["--schematic-parity"] if parity else []) + ["-o", str(j), str(p)], capture_output=True)
    d = json.loads(j.read_text(encoding="utf-8"))
    d["violations"] = [v for v in d["violations"] if v.get("severity") == "error"]
    return d


def sig(v):
    """Signature of a DRC violation: type + item descriptions with distances removed (matches before / after)."""
    return (v["type"], tuple(sorted(re.sub(r"[\d.]+ mm", "", i["description"]) for i in v["items"])))


def near(v, seg, r=0.6):
    """True if any item of DRC violation v sits within r mm of segment seg = (x1, y1, x2, y2)."""
    x1, y1, x2, y2 = seg
    return any(i.get("pos") and seg_pt(i["pos"]["x"], i["pos"]["y"], x1, y1, x2, y2) <= r for i in v["items"])


# ---------------------------------------------------------------------------------------------------------------
# Net classes
# ---------------------------------------------------------------------------------------------------------------
def classes(pro):
    """[(net-name pattern, class name, track width mm)] from a .kicad_pro; first matching pattern wins."""
    ns = json.load(open(pro, encoding="utf-8"))["net_settings"]
    w = {c["name"]: c.get("track_width") for c in ns["classes"]}
    return [(p["pattern"], p["netclass"], w[p["netclass"]]) for p in ns.get("netclass_patterns", [])]


def class_width(pro):
    """Function net name -> its net-class track width (Default class if no pattern matches)."""
    ns = json.load(open(pro, encoding="utf-8"))["net_settings"]
    dflt = next((c.get("track_width") for c in ns["classes"] if c["name"] == "Default"), None)
    pats = classes(pro)
    return lambda n: next((w for p, _c, w in pats if fnmatch.fnmatchcase(n, p)), dflt)


# ---------------------------------------------------------------------------------------------------------------
# Keep-out regions (areas a post-route tool must not change)
# ---------------------------------------------------------------------------------------------------------------
def _inside(px, py, P):
    """Point in polygon P (ray casting)."""
    c = False
    for k in range(len(P)):
        (x1, y1), (x2, y2) = P[k], P[k - 1]
        if (y1 > py) != (y2 > py) and px < (x2 - x1) * (py - y1) / (y2 - y1) + x1:
            c = not c
    return c


class Keepouts:
    """Regions [(layer ids or None = all, polygon [(x, y)], label)]. hit(): does copper (a capsule) touch one?"""
    def __init__(s, regions=()):
        s.regions = []
        for lays, P, lab in regions:
            xs, ys = [p[0] for p in P], [p[1] for p in P]
            s.regions.append((lays, P, lab, (min(xs), min(ys), max(xs), max(ys))))

    def __len__(s):
        return len(s.regions)

    def hit(s, lay, x1, y1, x2, y2, hw=0.0):
        """True if a capsule on layer lay (lay None = any layer) has any part inside a region."""
        for lays, P, _l, (bx0, by0, bx1, by1) in s.regions:
            if lays is not None and lay is not None and lay not in lays:
                continue
            if max(x1, x2) + hw < bx0 or min(x1, x2) - hw > bx1 or max(y1, y2) + hw < by0 or min(y1, y2) - hw > by1:
                continue
            if _inside(x1, y1, P) or _inside(x2, y2, P):
                return True
            if any(seg_dist(x1, y1, x2, y2, *P[k], *P[k - 1]) <= hw for k in range(len(P))):
                return True
        return False

    def hit_item(s, t, cu):
        """Track / via t (pcbnew) touches a region on any of its layers."""
        if t.GetClass() == "PCB_VIA":
            x, y, r = MM(t.GetPosition().x), MM(t.GetPosition().y), MM(t.GetWidth(pcbnew.F_Cu)) / 2
            return any(s.hit(L, x, y, x, y, r) for L in cu if t.IsOnLayer(L))
        return s.hit(t.GetLayer(), MM(t.GetStart().x), MM(t.GetStart().y), MM(t.GetEnd().x), MM(t.GetEnd().y), MM(t.GetWidth()) / 2)


def keepouts(b, cfg, prefix="fatten-keepout"):
    """Keep-out regions of board b: (a) rule areas named prefix* (any case), on their copper layers; (b) cfg
    keepout_refs: those footprints' outline (no text) grown by keepout_margin (0.5 mm), all layers; (c) cfg
    keepout_rects = [{x1, y1, x2, y2, layers = ["L2"]}] (layers optional = all). cfg = a dict like [pcb.fatten]."""
    cu = copper(b)
    lid = {v: k for k, v in layer_names(b).items()}
    reg = []
    for z in b.Zones():
        if z.GetIsRuleArea() and z.GetZoneName().lower().startswith(prefix):
            o = z.Outline()
            lays = {L for L in cu if z.IsOnLayer(L)}
            for i in range(o.OutlineCount()):
                reg.append((lays, [(MM(q.x), MM(q.y)) for q in o.COutline(i).CPoints()], f"rule area {z.GetZoneName()}"))
    m = float(cfg.get("keepout_margin", 0.5))
    refs = set(cfg.get("keepout_refs", []))
    for f in b.GetFootprints():
        if f.GetReference() in refs:
            bb = f.GetBoundingBox(False)
            l, t, r, bt = MM(bb.GetLeft()) - m, MM(bb.GetTop()) - m, MM(bb.GetRight()) + m, MM(bb.GetBottom()) + m
            reg.append((None, [(l, t), (r, t), (r, bt), (l, bt)], f"{f.GetReference()} + {m} mm"))
    for q in cfg.get("keepout_rects", []):
        l, r = sorted((q["x1"], q["x2"])); t, bt = sorted((q["y1"], q["y2"]))
        lays = {lid[n] for n in q["layers"]} if q.get("layers") else None
        reg.append((lays, [(l, t), (r, t), (r, bt), (l, bt)], f"rect {q.get('layers', 'all')}"))
    return Keepouts(reg)


def new_violations(before, after):
    """DRC errors in `after` that `before` doesn't have (by sig(), with counts). shorting_items are compared by item:
    KiCad pairs the items of one short cluster arbitrarily (the pairing differs between runs of the same board), so a
    short is new only if one of its items (description without numbers) is in no short of `before`."""
    left = collections.Counter(sig(v) for v in before if v["type"] != "shorting_items")
    shorted = {re.sub(r"[\d.]+ mm", "", i["description"]) for v in before if v["type"] == "shorting_items" for i in v["items"]}
    out = []
    for v in after:
        if v["type"] == "shorting_items":
            if any(re.sub(r"[\d.]+ mm", "", i["description"]) not in shorted for i in v["items"]):
                out.append(v)
        elif left[sig(v)] > 0:
            left[sig(v)] -= 1
        else:
            out.append(v)
    return out
