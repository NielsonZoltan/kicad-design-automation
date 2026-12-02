"""Track current capacity per power net (IPC-2221B), DC IR drop along the worst path, via count: a markdown report.

WHAT IT DOES
  A power track that is too narrow for its current heats up and drops voltage. This script takes the current each power
  net carries (board.toml [pcb.currents]) and, for every track and arc on that net, works out how much current the
  track may carry for the allowed temperature rise, with the copper thickness of its layer (outer / inner). It lists
  the worst segments (width, layer, length, where), the minimum width the net needs, a rough DC voltage drop along the
  highest-resistance path, and how many vias the net has against what one via can carry. --suggest prints only the
  minimum widths (no board needed beyond board.toml).

  Formula (IPC-2221B, 2012, Section 6.2 / Figure 6-4 curve fit, the "IPC-2221 formula"):
      I = k * dT^0.44 * A^0.725        I in A, dT = temperature rise in C, A = cross-section in mil^2
      k = 0.048 outer layers, 0.024 inner layers
  IPC-2152 (2009) replaced those charts: it found inner tracks are NOT worse than outer ones (the 2221 inner curve is
  very conservative) and that planes nearby cool a track a lot. This tool does not implement IPC-2152's charts; the
  report adds a column "2152-ish" that uses the outer k for inner tracks too. That column is a suggestion (Claude,
  2026-11-24, from IPC-2152's stated finding, not from its charts): treat the 2221B column as the pass/fail.

  Copper: thickness = oz * 35 um (1 oz/ft^2 = 34.8 um). Resistivity 1.72e-8 ohm*m at 20 C, tempco 0.00393 /C,
  evaluated at ambient + dT. Via: barrel = a tube of the drill diameter with `--plating` um wall (default 20 um,
  suggestion: JLCPCB's hole-wall copper isn't in the fab profile), capacity from the same IPC-2221B outer formula on
  the barrel cross-section; the report also shows the rule of thumb "1 A per 0.3 mm drill" (scaled by drill, a
  suggestion, not from a standard).

HOW TO RUN (from the project root, KiCad's Python)
    "C:/Program Files/KiCad/10.0/bin/python.exe" tools/current_check.py --board hardware/<BOARD> [options]
  options:
    --pcb F            check another .kicad_pcb (a copy) with the same board.toml
    --outer-oz X       outer finished copper, oz   (default: fab profile, else 1)
    --inner-oz X       inner copper, oz            (default: fab profile, else 0.5 = JLCPCB 6-layer default)
    --dt C             allowed temperature rise, C (default 10)
    --ambient C        ambient for the resistance, C (default 25)
    --plating UM       via barrel copper, um (default 20)
    --top N            worst segments listed per net (default 5)
    --suggest          only the minimum width per net (outer and inner) for the current / rise / copper
    --out F.md         write the report there (default: print it)
  Read-only: never changes a board. Exit code = number of nets with a failing segment (2221B), capped at 125.

board.toml:

    [pcb.currents]               # net -> current it carries (A); "/NAME" local-label nets match "NAME"
    VDDCORE = { amps = 1.2, from = "L201", to = "U201", note = "DS14791 Table 35: 1102 mA max" }
    VIN = { amps = 0.7, note = "estimate" }
    # from / to (refs, optional): the IR drop is the worst path from any pad of `from` to the farthest pad of `to` on
    # the net. Without them: the highest-resistance pad-to-pad path on the net (an upper bound).

    [fab]
    profile = "jlcpcb-6layer"    # fab/<profile>.toml (repo root) for the copper weights; Series-Infra's [pcb] fab also read

  Segment current: with from / to, a DC solve of the net's copper (tracks and via barrels as resistors, source pads at
  0 V, each sink pad drawing its share) gives each segment's real DC share; without them every segment is assumed to
  carry the net's FULL current (conservative). The report shows both pass/fail counts. Decoupling-cap stubs carry
  ripple, not DC, so they show ~0 A. Zone (pour) copper is not evaluated: a segment lying inside a filled zone of its own net on its layer is
  skipped (the pour carries the current), and the report lists the net's zones.

PSEUDOCODE
  1. Read board.toml ([pcb.currents], fab profile copper weights), apply the CLI overrides.
  2. --suggest: for each net, minimum width outer / inner from the inverted formula; print and stop.
  3. Load the board; for each listed net collect its tracks, arcs, vias, pads, zones (match "NAME" and "/NAME").
  4. For each segment: thickness from its layer, allowed current (2221B and 2152-ish), margin vs its current (step 5
     solve, else the full net current); keep the worst ones and the failing length.
  5. Build the net's copper graph (track pieces = resistors split at T-junctions; vias = resistors between layers;
     pads = nodes; copper overlapping a pad joins it). With from/to: solve node voltages (source 0 V, sinks draw their
     share) -> segment and via currents, IR drop to the worst sink. Without: worst pad-to-pad path x full current.
  6. Vias: count and drill sizes, per-via capacity, vias needed at a layer change carrying the full current.
  7. Write the markdown report; exit code = nets with a failing segment.

New 2026-11-24 (Board-M-STM32N6-VFBGA178, power-width review).

Copied from Series-Infra tools/current_check.py (7e154ee) and generalized for the template (2026-11-24): fab profile from board.toml [fab] profile, files in <repo>/fab/.
"""
import argparse, heapq, math, re, sys, tomllib
from collections import defaultdict
from pathlib import Path
from hwboard import ROOT                 # repo root: fab profiles in <repo>/fab/
from hwpcb import setup, bare

# Physical constants (sources in the docstring)
OZ_UM = 35.0              # um of copper per oz/ft^2 (34.8 rounded, as fabs quote it)
RHO20 = 1.72e-8           # ohm*m, annealed copper at 20 C
ALPHA = 0.00393           # 1/C, copper resistance tempco
K_OUT, K_IN = 0.048, 0.024   # IPC-2221B constants (A in mil^2)
MIL = 0.0254              # mm per mil
RULE_A, RULE_DRILL = 1.0, 0.3   # suggestion: "1 A per 0.3 mm drill via" rule of thumb, scaled by drill


def allowed(area_mil2, dt, k):
    """IPC-2221B: current (A) for a cross-section (mil^2) and rise dT (C)."""
    return k * dt ** 0.44 * area_mil2 ** 0.725


def min_width_mm(amps, dt, k, t_um):
    """Inverse of allowed(): narrowest track (mm) carrying `amps` at rise dt with copper t_um thick."""
    area = (amps / (k * dt ** 0.44)) ** (1 / 0.725)          # mil^2
    return area / (t_um / 1000 / MIL) * MIL                    # width in mil -> mm


# ---------------------------------------------------------------------------------------------------------------
# Step 1: settings (board.toml, fab profile, CLI)
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, rest = setup()
ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
ap.add_argument("--pcb")                       # already used by setup(); declared so argparse accepts it
ap.add_argument("--outer-oz", type=float)
ap.add_argument("--inner-oz", type=float)
ap.add_argument("--dt", type=float, default=10.0)
ap.add_argument("--ambient", type=float, default=25.0)
ap.add_argument("--plating", type=float, default=20.0)   # AGENT: via wall copper, um; not in the fab profile (suggestion)
ap.add_argument("--top", type=int, default=5)
ap.add_argument("--suggest", action="store_true")
ap.add_argument("--out")
A = ap.parse_args(rest)

CUR = cfg.get("currents")
if not CUR:
    sys.exit("no [pcb.currents] in board.toml: one row per power net, e.g. VIN = { amps = 0.7, note = \"estimate\" }")


def fab_copper():
    """(outer_oz, inner_oz, source) from the fab profile: [copper] outer_oz / inner_oz if present, else the
    '1 oz outer / 0.5 oz inner' text of [profile] build, else JLCPCB's default 1 / 0.5."""
    # AGENT: the fab profile is board.toml [fab] profile (the template's board.toml), else [pcb] fab (Series-Infra's key),
    #   else fab/jlcpcb-<layers>layer.toml
    name = (board.cfg.get("fab", {}).get("profile") if isinstance(board.cfg.get("fab"), dict) else None)         or cfg.get("fab") or f"jlcpcb-{cfg.get('layers', 4)}layer"
    f = ROOT / "fab" / f"{name}.toml"
    if f.is_file():
        d = tomllib.loads(f.read_text(encoding="utf-8"))
        cu = d.get("copper", {})
        if "outer_oz" in cu and "inner_oz" in cu:
            return float(cu["outer_oz"]), float(cu["inner_oz"]), f"{f.name} [copper]"
        m = re.search(r"([\d.]+)\s*oz outer\s*/\s*([\d.]+)\s*oz inner", d.get("profile", {}).get("build", ""))
        if m:
            return float(m.group(1)), float(m.group(2)), f"{f.name} [profile] build"
    # TODO: read copper thickness from the board's own stack-up (setup > stackup) when the board defines one
    return 1.0, 0.5, "default (JLCPCB 6-layer: 1 oz outer finished, 0.5 oz inner)"


OUT_OZ, IN_OZ, CU_SRC = fab_copper()
if A.outer_oz is not None or A.inner_oz is not None:
    CU_SRC = "command line" + ("" if A.outer_oz is not None and A.inner_oz is not None else f" + {CU_SRC}")
OUT_OZ = A.outer_oz if A.outer_oz is not None else OUT_OZ
IN_OZ = A.inner_oz if A.inner_oz is not None else IN_OZ
T_OUT, T_IN = OUT_OZ * OZ_UM, IN_OZ * OZ_UM                    # um
DT = A.dt
RHO = RHO20 * (1 + ALPHA * (A.ambient + DT - 20))              # at the copper's working temperature
L = []                                                          # report lines
L.append(f"# Current check: {board.name}\n")
L.append(f"Board file: `{PCB.name}`  ")
L.append(f"Copper: outer {OUT_OZ:g} oz ({T_OUT:.1f} um), inner {IN_OZ:g} oz ({T_IN:.1f} um) — from {CU_SRC}  ")
L.append(f"Allowed rise dT = {DT:g} C, ambient {A.ambient:g} C (copper resistance at {A.ambient + DT:g} C: "
         f"rho = {RHO:.3e} ohm*m)  ")
L.append("Formula: IPC-2221B I = k * dT^0.44 * A^0.725 (A in mil^2; k = 0.048 outer, 0.024 inner). "
         "'2152-ish' = outer k on inner layers too (suggestion, see the tool docstring). "
         "Segment current: DC network solve where the net has from/to, else the full net current.\n")


def amps_of(row):
    return float(row["amps"] if isinstance(row, dict) else row)


# ---------------------------------------------------------------------------------------------------------------
# Step 2: --suggest: minimum widths only
# ---------------------------------------------------------------------------------------------------------------
if A.suggest:
    L.append("| net | amps | min width outer (mm) | min width inner 2221B (mm) | inner 2152-ish (mm) | note |")
    L.append("|---|---:|---:|---:|---:|---|")
    for net, row in CUR.items():
        a = amps_of(row)
        note = row.get("note", "") if isinstance(row, dict) else ""
        L.append(f"| {net} | {a:g} | {min_width_mm(a, DT, K_OUT, T_OUT):.3f} | {min_width_mm(a, DT, K_IN, T_IN):.3f} | "
                 f"{min_width_mm(a, DT, K_OUT, T_IN):.3f} | {note} |")
    text = "\n".join(L) + "\n"
    Path(A.out).write_text(text, encoding="utf-8", newline="\n") if A.out else print(text)
    sys.exit(0)

# ---------------------------------------------------------------------------------------------------------------
# Step 3: the board and each net's copper
# ---------------------------------------------------------------------------------------------------------------
import pcbnew
M = pcbnew.ToMM
b = pcbnew.LoadBoard(str(PCB))
OUTER = {pcbnew.F_Cu, pcbnew.B_Cu}
CU_LAYERS = [l for l in b.GetEnabledLayers().CuStack()]       # top to bottom
LNAME = lambda l: pcbnew.BOARD.GetStandardLayerName(l)
THICK_MM = M(b.GetDesignSettings().GetBoardThickness())
# AGENT: no stack-up on the board -> copper layers assumed evenly spaced through the board for the via barrel length
GAP_MM = THICK_MM / max(1, len(CU_LAYERS) - 1)
by_net = defaultdict(lambda: {"tracks": [], "vias": [], "pads": [], "zones": []})
for t in b.GetTracks():
    key = "vias" if t.GetClass() == "PCB_VIA" else "tracks"
    by_net[bare(t.GetNetname())][key].append(t)
for p in b.GetPads():
    by_net[bare(p.GetNetname())]["pads"].append(p)
for z in b.Zones():
    if not z.GetIsRuleArea():
        by_net[bare(z.GetNetname())]["zones"].append(z)
all_pads = list(b.GetPads())


def where(x, y):
    """Location text: coordinates (mm, KiCad page) + the nearest pad's footprint."""
    p = min(all_pads, key=lambda q: (M(q.GetPosition().x) - x) ** 2 + (M(q.GetPosition().y) - y) ** 2)
    return f"({x:.2f}, {y:.2f}) near {p.GetParentFootprint().GetReference()}.{p.GetNumber()}"


def in_pour(net, t, layer):
    """True if the segment's midpoint lies in a filled zone of its own net on its layer (the pour carries it)."""
    mid = t.GetMid() if t.GetClass() == "PCB_ARC" else (t.GetStart() + t.GetEnd()) / 2
    return any(z.IsOnLayer(layer) and z.HitTestFilledArea(layer, pcbnew.VECTOR2I(int(mid.x), int(mid.y)))
               for z in by_net[net]["zones"])



# ---------------------------------------------------------------------------------------------------------------
# Step 5 helpers: the net's copper as a resistor network, solved for the DC currents
# ---------------------------------------------------------------------------------------------------------------
class UF:
    """Union-find: points that touch become one node."""
    def __init__(self):
        self.p = {}

    def f(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def u(self, a, c):
        self.p[self.f(a)] = self.f(c)


def network(d):
    """Resistor network of one net -> (edges [(node, node, ohm, tag)], {pad index: node}).

    tag = ("seg", i) for a piece of track i, ("via", j) for a barrel section of via j. Each straight track is split
    wherever another track end, a via or a pad touches its middle (T-junctions), so no connection is lost."""
    uf, edges = UF(), []
    pads, vias, tracks = d["pads"], d["vias"], d["tracks"]
    seg_pts = []
    for t in tracks:
        lay, s, e = t.GetLayer(), t.GetStart(), t.GetEnd()
        seg_pts.append([(0.0, ("pt", lay, s.x, s.y)), (1.0, ("pt", lay, e.x, e.y))])
    ends = [(k[1], k[2], k[3]) for pts in seg_pts for _, k in pts]
    via_xy = [(v.GetPosition().x, v.GetPosition().y, v) for v in vias]
    # OPTIMIZE: all-pairs matching (ends x tracks, pads x tracks); fine for one net (hundreds of items)
    for i, t in enumerate(tracks):
        if t.GetClass() == "PCB_ARC":
            continue                                   # arcs join at their ends only
        lay, s, e = t.GetLayer(), t.GetStart(), t.GetEnd()
        dx, dy = e.x - s.x, e.y - s.y
        ll = dx * dx + dy * dy
        if not ll:
            continue
        cands = [(x, y) for l2, x, y in ends if l2 == lay] + [(x, y) for x, y, v in via_xy if v.IsOnLayer(lay)]
        for x, y in cands:
            u = ((x - s.x) * dx + (y - s.y) * dy) / ll
            if 0.001 < u < 0.999 and math.hypot(s.x + u * dx - x, s.y + u * dy - y) <= t.GetWidth() / 2:
                seg_pts[i].append((u, ("pt", lay, x, y)))
        for p in pads:                                 # track running across a pad's middle
            if not p.IsOnLayer(lay):
                continue
            c = p.GetPosition()
            u = ((c.x - s.x) * dx + (c.y - s.y) * dy) / ll
            px, py = int(s.x + u * dx), int(s.y + u * dy)
            if 0.001 < u < 0.999 and p.HitTest(pcbnew.VECTOR2I(px, py)):
                seg_pts[i].append((u, ("pt", lay, px, py)))
    for i, t in enumerate(tracks):
        lay = t.GetLayer()
        w_m, t_m = M(t.GetWidth()) / 1000, (T_OUT if lay in OUTER else T_IN) * 1e-6
        length = M(t.GetLength()) / 1000
        pts = sorted(seg_pts[i], key=lambda q: q[0])
        for (u0, k0), (u1, k1) in zip(pts, pts[1:]):
            edges.append((k0, k1, max(RHO * length * (u1 - u0) / (w_m * t_m), 1e-9), ("seg", i)))
    half = defaultdict(int)                            # point -> half-width of the widest track ending there
    for i, pts in enumerate(seg_pts):
        for _, k in pts:
            half[k] = max(half[k], tracks[i].GetWidth() // 2)
    keys = set(half)
    for k in keys:
        uf.f(k)
    for i, p in enumerate(pads):                       # track copper overlapping a pad joins the pad's node
        uf.f(("pad", i))                               # (an end can stop short of the pad by up to half its width)
        for k in keys:
            if p.IsOnLayer(k[1]) and p.HitTest(pcbnew.VECTOR2I(k[2], k[3]), int(half[k])):
                uf.u(k, ("pad", i))
    r_gap = lambda v: RHO * GAP_MM / 1000 / (math.pi * M(v.GetDrill()) / 1000 * A.plating * 1e-6)
    for j, v in enumerate(vias):
        pos, r = v.GetPosition(), v.GetWidth(pcbnew.F_Cu) / 2
        lays = [l for l in CU_LAYERS if v.IsOnLayer(l)]
        for l0, l1 in zip(lays, lays[1:]):
            edges.append((("via", j, l0), ("via", j, l1), r_gap(v) * (CU_LAYERS.index(l1) - CU_LAYERS.index(l0)),
                          ("via", j)))
        for l in lays:
            uf.f(("via", j, l))
            for k in keys:
                if k[1] == l and math.hypot(k[2] - pos.x, k[3] - pos.y) <= r + half[k]:
                    uf.u(k, ("via", j, l))
            for i, p in enumerate(pads):               # via in pad
                if p.IsOnLayer(l) and p.HitTest(pos):
                    uf.u(("via", j, l), ("pad", i))
    out = [(uf.f(a), uf.f(c), ohm, tag) for a, c, ohm, tag in edges]
    return [e for e in out if e[0] != e[1]], {i: uf.f(("pad", i)) for i in range(len(pads))}


def pick(pads, spec):
    """Pad indices for "REF" (all its pads on the net) or "REF.PAD"."""
    ref, _, num = spec.partition(".")
    return [i for i, p in enumerate(pads)
            if p.GetParentFootprint().GetReference() == ref and (not num or p.GetNumber() == num)]


def reach(edges, pad_node, srcs):
    """Nodes joined by copper to the source pads."""
    adj = defaultdict(list)
    for a, c, _, _ in edges:
        adj[a].append(c)
        adj[c].append(a)
    seen = {pad_node[i] for i in srcs}
    stack = list(seen)
    while stack:
        for m in adj[stack.pop()]:
            if m not in seen:
                seen.add(m)
                stack.append(m)
    return seen


def sinks_of(row, pads, amps, ok=lambda i: True):
    """{pad index: amps drawn} from the row's `to`: a ref / "REF.PAD", a list (equal shares) or {spec: amps}.
    A spec's share goes to its pads that pass ok() (reached by track), or to all of them if none does."""
    to = row.get("to")
    if not to:
        return {}
    if isinstance(to, str):
        to = [to]
    shares = to if isinstance(to, dict) else {s: amps / len(to) for s in to}
    out = defaultdict(float)
    for spec, a in shares.items():
        idx = pick(pads, spec)
        idx = [i for i in idx if ok(i)] or idx         # e.g. a castellation's B.Cu twin pad that only the hole joins
        for i in idx:
            out[i] += a / len(idx)
    return out


def solve(edges, pad_node, srcs, sinks):
    """DC solve: source pads at 0 V, each sink pad draws its current. Returns ({tag: max |I|}, {pad: V}, unreached)."""
    import numpy as np
    adj = defaultdict(list)
    for a, c, ohm, _ in edges:
        adj[a].append(c)
        adj[c].append(a)
    ground = {pad_node[i] for i in srcs}
    seen, stack = set(ground), list(ground)
    while stack:                                       # only the copper joined to the source takes part
        for m in adj[stack.pop()]:
            if m not in seen:
                seen.add(m)
                stack.append(m)
    unreached = [i for i in sinks if pad_node[i] not in seen]
    free = sorted((n for n in seen if n not in ground), key=str)
    ix = {n: k for k, n in enumerate(free)}
    G, rhs = np.zeros((len(free), len(free))), np.zeros(len(free))
    for a, c, ohm, _ in edges:
        if a not in seen:
            continue
        g = 1 / ohm
        for x, y in ((a, c), (c, a)):
            if x in ix:
                G[ix[x], ix[x]] += g
                if y in ix:
                    G[ix[x], ix[y]] -= g
    for i, amp in sinks.items():
        if pad_node[i] in ix:
            rhs[ix[pad_node[i]]] -= amp
    # OPTIMIZE: dense solve; switch to scipy.sparse if a net ever has thousands of nodes
    V = np.linalg.lstsq(G, rhs, rcond=None)[0] if len(free) else np.zeros(0)
    volt = lambda n: 0.0 if n in ground else float(V[ix[n]]) if n in ix else float("nan")
    cur = defaultdict(float)
    for a, c, ohm, tag in edges:
        if a in seen:
            cur[tag] = max(cur[tag], abs(volt(a) - volt(c)) / ohm)
    return cur, {i: volt(pad_node[i]) for i in sinks}, unreached


def diameter(edges, pad_node, pads):
    """Highest-resistance shortest path between any two pads: (ohm, pad a, pad b). Upper bound when no `to` is given."""
    adj = defaultdict(list)
    for a, c, ohm, _ in edges:
        adj[a].append((c, ohm))
        adj[c].append((a, ohm))
    best = None
    for i in range(len(pads)):
        dist, h = {}, [(0.0, pad_node[i])]
        while h:
            dd, n = heapq.heappop(h)
            if n in dist:
                continue
            dist[n] = dd
            for m, ohm in adj[n]:
                if m not in dist:
                    heapq.heappush(h, (dd + ohm, m))
        for k in range(len(pads)):
            if k != i and pad_node[k] in dist and (best is None or dist[pad_node[k]] > best[0]):
                best = (dist[pad_node[k]], i, k)
    return best


# ---------------------------------------------------------------------------------------------------------------
# Step 4 + 5 + 6: per net (segments, network, vias)
# ---------------------------------------------------------------------------------------------------------------
pname = lambda p: f"{p.GetParentFootprint().GetReference()}.{p.GetNumber()}"
summary, details, n_fail = [], [], 0
summary.append("| net | amps | worst segment: layer, width, carries | allowed 2221B / 2152-ish | fails 2221B (segments, mm) "
               "| at full current | min width outer / inner (mm) | vias: max I / one via | IR drop |")
summary.append("|---|---:|---|---|---|---|---|---|---|")
for net, row in CUR.items():
    amps = amps_of(row)
    row = row if isinstance(row, dict) else {"amps": amps}
    d = by_net.get(bare(net))
    if not d or not (d["tracks"] or d["pads"]):
        summary.append(f"| {net} | {amps:g} | not on the board | | | | | | |")
        continue
    pads = d["pads"]
    edges, pad_node = network(d)
    src = [i for s in ([row["from"]] if isinstance(row.get("from"), str) else row.get("from", [])) for i in pick(pads, s)]
    seen = reach(edges, pad_node, src) if src else set()
    sinks = sinks_of(row, pads, amps, lambda i: pad_node[i] in seen)
    solved = bool(src and sinks)
    cur, vsink, unreached = solve(edges, pad_node, src, sinks) if solved else ({}, {}, [])
    # ---- Step 4: every segment against its current ----
    segs, skipped = [], 0
    for i, t in enumerate(d["tracks"]):
        lay = t.GetLayer()
        if in_pour(bare(net), t, lay):
            skipped += 1
            continue
        w = M(t.GetWidth())
        th = T_OUT if lay in OUTER else T_IN
        area = (w / MIL) * (th / 1000 / MIL)                      # mil^2
        mid = t.GetMid() if t.GetClass() == "PCB_ARC" else (t.GetStart() + t.GetEnd()) / 2
        segs.append(dict(lay=lay, w=w, len=M(t.GetLength()), a21=allowed(area, DT, K_OUT if lay in OUTER else K_IN),
                         a52=allowed(area, DT, K_OUT), x=M(int(mid.x)), y=M(int(mid.y)), arc=t.GetClass() == "PCB_ARC",
                         i=cur.get(("seg", i), 0.0) if solved else amps))
    segs.sort(key=lambda s: -s["i"] / s["a21"])
    fail = [s for s in segs if s["a21"] < s["i"]]
    fail52 = [s for s in segs if s["a52"] < s["i"]]
    fail_full = [s for s in segs if s["a21"] < amps]
    n_fail += bool(fail)
    # ---- Step 6: vias ----
    drills = sorted({round(M(v.GetDrill()), 3) for v in d["vias"]})
    dmin = min(drills) if drills else None
    per_via = allowed(math.pi * (dmin / MIL) * (A.plating / 1000 / MIL), DT, K_OUT) if dmin else None
    rule = RULE_A * dmin / RULE_DRILL if dmin else None
    vmax = max((cur.get(("via", j), 0.0) for j in range(len(d["vias"]))), default=0.0)
    # ---- Step 5: IR drop ----
    if solved:
        ok = {i: v for i, v in vsink.items() if v == v}
        worst_pad = max(ok, key=lambda i: abs(ok[i])) if ok else None
        ir = f"{abs(ok[worst_pad]) * 1000:.1f} mV (to {pname(pads[worst_pad])}, solved)" if ok else "no path"
    else:
        dia = diameter(edges, pad_node, pads)
        ir = (f"<= {amps * dia[0] * 1000:.1f} mV ({pname(pads[dia[1]])} -> {pname(pads[dia[2]])}, full I on one path)"
              if dia else "no path")
    w = segs[0] if segs else None
    mw = f"{min_width_mm(amps, DT, K_OUT, T_OUT):.2f} / {min_width_mm(amps, DT, K_IN, T_IN):.2f}"
    vtxt = (f"{len(d['vias'])} vias, {vmax:.2f} A max / {per_via:.2f} A" if solved else
            f"{len(d['vias'])} vias / {per_via:.2f} A each") if d["vias"] else "none"
    summary.append(
        f"| {net} | {amps:g} | " + (f"{LNAME(w['lay'])} {w['w']:.2f} mm, {w['i']:.2f} A | {w['a21']:.2f} / {w['a52']:.2f} A | "
                                    if w else "none (pads / pour only) | | ")
        + (f"**FAIL** {len(fail)}, {sum(s['len'] for s in fail):.1f}" if fail else "ok")
        + f" | {len(fail_full)} fail | {mw} | {vtxt} | {ir} |")
    # ---- detail section ----
    details.append(f"\n## {net} — {amps:g} A\n")
    if row.get("note"):
        details.append(f"Current: {row['note']}  ")
    details.append("Segment currents: " + (f"DC network solve, source {row['from']} at 0 V, sinks {row['to']}"
                                            if solved else "full net current in every segment (no from/to in board.toml)") + "  ")
    details.append(f"{len(segs)} segments evaluated" + (f", {skipped} inside a pour of the net (skipped)" if skipped else "")
                   + f"; failing 2221B: {len(fail)} ({sum(s['len'] for s in fail):.1f} mm); 2152-ish: {len(fail52)} "
                   f"({sum(s['len'] for s in fail52):.1f} mm); 2221B at the full {amps:g} A: {len(fail_full)} "
                   f"({sum(s['len'] for s in fail_full):.1f} mm)  ")
    widths = defaultdict(float)
    for s in segs:
        widths[(LNAME(s["lay"]), round(s["w"], 3))] += s["len"]
    details.append("Width use: " + ", ".join(f"{l} {w_:g} mm x {ln:.1f} mm" for (l, w_), ln in sorted(widths.items())) + "  ")
    details.append(f"Minimum width for the full {amps:g} A, dT {DT:g} C: outer {min_width_mm(amps, DT, K_OUT, T_OUT):.3f} mm, "
                   f"inner {min_width_mm(amps, DT, K_IN, T_IN):.3f} mm (2221B) / "
                   f"{min_width_mm(amps, DT, K_OUT, T_IN):.3f} mm (2152-ish)  ")
    zs = d["zones"]
    details.append("Zones on the net: " + (", ".join(f"{LNAME(z.GetFirstLayer())}{' (filled)' if z.IsFilled() else ''}"
                                                     for z in zs) + " — zone copper not evaluated" if zs else "none") + "  ")
    if d["vias"]:
        details.append(f"Vias: {len(d['vias'])}, drills {drills} mm; one {dmin} mm via ~{per_via:.2f} A "
                       f"(2221B outer formula on the barrel, {A.plating:g} um wall) / {rule:.2f} A (1 A per 0.3 mm rule, "
                       f"suggestion); a layer change carrying the full {amps:g} A needs >= {math.ceil(amps / per_via)} "
                       f"({math.ceil(amps / rule)} by the rule)" + (f"; busiest via carries {vmax:.2f} A (solved)" if solved else "") + "  ")
    details.append(f"IR drop: {ir}" + ("" if solved else " — upper bound") + "  ")
    if unreached:
        details.append(f"Note: no track path from {row['from']} to {', '.join(sorted({pname(pads[i]) for i in unreached}))} "
                       "(fed through a zone, or not routed): their current is left out  ")
    if segs:
        details.append(f"\n| # | layer | width mm | length mm | carries | allowed 2221B | 2152-ish | location |")
        details.append("|---:|---|---:|---:|---:|---:|---:|---|")
        for k, s in enumerate(segs[:A.top], 1):
            flag = " **<**" if s["a21"] < s["i"] else ""
            details.append(f"| {k} | {LNAME(s['lay'])}{' arc' if s['arc'] else ''} | {s['w']:.3f} | {s['len']:.2f} | "
                           f"{s['i']:.2f} A | {s['a21']:.2f} A{flag} | {s['a52']:.2f} A | {where(s['x'], s['y'])} |")

# ---------------------------------------------------------------------------------------------------------------
# Step 7: the report
# ---------------------------------------------------------------------------------------------------------------
L.append("## Summary\n")
L += summary
L.append("\n'carries': DC current in the segment from the network solve when the net has from/to in board.toml, else "
         "the full net current. 'at full current': segments failing 2221B if each carried the whole net current. "
         "Vias: busiest via's current vs one via's capacity (2221B on the barrel). IR drop: solved = source to the worst "
         "sink pad; '<=' = full current along the highest-resistance pad-to-pad path. Decoupling-cap branches carry "
         "ripple (AC), not DC, so they show ~0 A here.")
L += details
text = "\n".join(L) + "\n"
# QOL: --out overwrites without asking; add a dated default name under hardware/<BOARD>/outputs/ if this gets used often
Path(A.out).write_text(text, encoding="utf-8", newline="\n") if A.out else print(text)
sys.exit(min(n_fail, 125))
