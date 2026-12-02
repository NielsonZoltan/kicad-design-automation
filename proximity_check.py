"""Line-proximity (crosstalk) check on a routed board, rules from the board's board.toml [pcb.proximity].

WHAT IT DOES
  Finds places where a sensitive net runs too close to a noisy one ("crosstalk": a fast-changing signal couples into
  a neighbour through the field between them; the closer and the longer they run side by side, the worse).
  Each rule: victim nets, aggressor nets, which layers count (same / adjacent / any = one above the other counts too /
  "L2>L3" = victim on L2 with an aggressor track directly under it on L3), a gap limit (edge to edge, mm) and a minimum
  coupled length (mm of victim copper closer than the limit). Output: a markdown report, one table per rule, with the
  total line "**N hits over M rules.**" (other tools grep it). Read-only: safe while KiCad has the board open.
  Proximity is a post-route study, never DRC rules (series rule, MS-08): route, run this, fix or accept and log.

HOW TO RUN (board repo root, KiCad's Python)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/proximity_check.py --board hardware/<board> [pcb] [-o report.md]
  pcb defaults to the board's .kicad_pcb. Library use: PX.setup(board) once, then PX.load(pcb) / PX.run_rule(r, caps, bga).

BOARD.TOML
  [pcb.proximity]
  bga_ref = "U201"                     # area (outline + 0.3 mm) ignored by rules with skip_bga (default [board] mcu_ref)
  shield_net = "GND"                   # fill of this net on a layer in between shields an 'any'-layer pair
  [pcb.proximity.groups]               # regexes on the bare net name; "!NAME" = every net NOT matching group NAME
  SW = '^(VLXSMPS|SNUB)$'
  SIGNAL = "!POWER"
  [[pcb.proximity.rules]]              # victims / aggressors: group names, "A|B" = either group
  id = "P1"; title = "Analog near a switch node"; victims = "ANALOG"; aggressors = "SW"; layers = "any"
  gap = 1.0; min = 0.0; skip_bga = false; exempt = [["BOOT1", "VLXSMPS"]]; source = "Guide 4 (S)"

PSEUDOCODE
  1. setup(): groups -> regexes, rules -> tuples; layer names L1..Ln from the board's copper stack, adjacency from it.
  2. load(): every track / via / pad as a capsule (a segment with a radius); BGA area; shield-net fill per layer.
  3. run_rule(): sample victim tracks every 0.1 mm; per victim layer, aggressor capsules the rule counts; gap = distance
     to the capsule minus the victim half-width; "La>Lb" drops crossings > 30 deg; 'any' drops a pair with shield fill
     on a layer in between; coupled length per aggressor net; a hit = coupled >= min.
  4. Report, longest coupling first.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/proximity_check.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard): same 69 hits on that board.
# TODO: shielding checks the fill at the victim's sample point only; a sliver there counts as a shield.
# OPTIMIZE: run_rule() is O(victim samples x aggressor capsules); a grid index would cut it.
"""
import argparse, collections, math, re, sys
from pathlib import Path
import numpy as np
import pcbnew

sys.path.insert(0, str(Path(__file__).parent))
M = pcbnew.ToMM

# Set by setup() / load(); kept module-level so importers (tighten.py, prox_map.py) can read them
RULES, GROUPS = [], {}
LN, ORDER, ADJ = {}, [], {}            # layer id -> "Lk", stack order, adjacency
POWER = ""                             # the POWER group regex (importers use it to skip power nets)
BGA_REF, SHIELD = "U201", "GND"
GND_FILL, _KEEP = {}, []


def bare(n):
    return n.lstrip("/")


def _group(expr):
    """'A|B' of group names -> one regex; a raw regex (starting with '^') passes through."""
    if expr.startswith("^"):
        return expr
    return "|".join(GROUPS[g.strip()] for g in expr.split("|"))


def setup(board):
    """Read [pcb.proximity] of a hwboard.Board (or a plain dict with that section)."""
    global POWER, BGA_REF, SHIELD
    cfg = board.cfg if hasattr(board, "cfg") else board
    px = cfg.get("pcb", {}).get("proximity")
    if not px:
        sys.exit("board.toml has no [pcb.proximity] (groups + rules); see tools/proximity_check.py")
    BGA_REF = px.get("bga_ref", cfg.get("board", {}).get("mcu_ref", "U201"))
    SHIELD = px.get("shield_net", "GND")
    GROUPS.clear()
    raw = px["groups"]
    for k, v in raw.items():
        if not v.startswith("!"):
            GROUPS[k] = v
    for k, v in raw.items():
        if v.startswith("!"):
            src = GROUPS[v[1:]]
            GROUPS[k] = r"^(?!" + src[1:-1] + r"$).+"
    POWER = GROUPS.get("POWER", r"^$")
    # layer names before any load(): KiCad's ids for an n-layer stack (load() re-reads them from the board)
    nl = int(cfg.get("pcb", {}).get("layers", 2))
    ids = [pcbnew.F_Cu] + [getattr(pcbnew, f"In{k}_Cu") for k in range(1, nl - 1)] + [pcbnew.B_Cu]
    LN.clear(); LN.update({lid: f"L{i}" for i, lid in enumerate(ids, 1)})
    ORDER[:] = [LN[l] for l in ids]
    ADJ.clear(); ADJ.update({n_: {ORDER[j] for j in (i - 1, i + 1) if 0 <= j < len(ORDER)} for i, n_ in enumerate(ORDER)})
    RULES[:] = [(r["id"], r["title"], _group(r["victims"]), _group(r["aggressors"]), r["layers"], float(r["gap"]),
                 float(r.get("min", 0.0)), bool(r.get("skip_bga", False)), tuple(tuple(e) for e in r.get("exempt", [])),
                 r.get("source", "")) for r in px["rules"]]
    return RULES


def _layers(b):
    LN.clear()
    ids = list(b.GetEnabledLayers().CuStack())
    for i, lid in enumerate(ids, 1):
        LN[lid] = f"L{i}"
    ORDER[:] = [LN[l] for l in ids]
    ADJ.clear()
    for i, n in enumerate(ORDER):
        ADJ[n] = {ORDER[j] for j in (i - 1, i + 1) if 0 <= j < len(ORDER)}


def between_mask(vl, al):
    if vl not in ORDER or al not in ORDER:
        return 0
    i, j = sorted((ORDER.index(vl), ORDER.index(al)))
    return sum(1 << k for k in range(i + 1, j))


def shield_bits(P):
    out = np.zeros(len(P), dtype=np.int64)
    for k, lay in enumerate(ORDER):
        ps = GND_FILL.get(lay)
        if ps is None:
            continue
        for i, (x, y) in enumerate(P):
            if ps.Contains(pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))):
                out[i] |= 1 << k
    return out


def load(path):
    """(caps, bga): every track / via / pad as (net, layer or '*', x1, y1, x2, y2, r, kind, ref); bga = BGA_REF + 0.3 mm."""
    b = pcbnew.LoadBoard(str(path))
    _layers(b)
    top, bot = ORDER[0], ORDER[-1]
    caps = []
    for t in b.GetTracks():
        n = bare(t.GetNetname())
        if t.GetClass() == "PCB_VIA":
            x, y = M(t.GetPosition().x), M(t.GetPosition().y)
            caps.append((n, "*", x, y, x, y, M(t.GetWidth(pcbnew.F_Cu)) / 2, "via", ""))
        else:
            caps.append((n, LN.get(t.GetLayer(), "?"), M(t.GetStart().x), M(t.GetStart().y), M(t.GetEnd().x), M(t.GetEnd().y),
                         M(t.GetWidth()) / 2, "seg", ""))
    for f in b.GetFootprints():
        for p in f.Pads():
            n = bare(p.GetNetname())
            if not n:
                continue
            bb = p.GetBoundingBox()
            l, tp, r, bt = M(bb.GetLeft()), M(bb.GetTop()), M(bb.GetRight()), M(bb.GetBottom())
            cx, cy, hw, hh = (l + r) / 2, (tp + bt) / 2, (r - l) / 2, (bt - tp) / 2
            seg = (cx - hw + hh, cy, cx + hw - hh, cy, hh) if hw > hh else (cx, cy - hh + hw, cx, cy + hh - hw, hw)
            lay = "*" if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH else (top if p.IsOnLayer(pcbnew.F_Cu) else bot)
            caps.append((n, lay, *seg, "pad", f.GetReference() + "." + p.GetNumber()))
    u = next((f for f in b.GetFootprints() if f.GetReference() == BGA_REF), None)
    if u is None:
        bga = (0, 0, -1, -1)
    else:
        bb = u.GetBoundingBox(False)
        bga = (M(bb.GetLeft()) - 0.3, M(bb.GetTop()) - 0.3, M(bb.GetRight()) + 0.3, M(bb.GetBottom()) + 0.3)
    b.BuildConnectivity()
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    GND_FILL.clear()
    _KEEP[:] = [b]
    for z in b.Zones():
        if bare(z.GetNetname()) != SHIELD:
            continue
        for lid, name in LN.items():
            if z.IsOnLayer(lid):
                GND_FILL.setdefault(name, pcbnew.SHAPE_POLY_SET()).Append(z.GetFilledPolysList(lid))
    return caps, bga


def samples(caps, step=0.1):
    out = []
    for n, lay, x1, y1, x2, y2, r, kind, ref in caps:
        if kind == "pad":
            continue
        L = math.hypot(x2 - x1, y2 - y1)
        k = max(1, int(L / step))
        dx, dy = ((x2 - x1) / L, (y2 - y1) / L) if L > 0 else (0.0, 0.0)
        for i in range(k):
            t = (i + 0.5) / k
            out.append((x1 + t * (x2 - x1), y1 + t * (y2 - y1), r, lay, dx, dy, L / k if L > 0 else 0.0))
    return out


def dist_pts_caps(P, C):
    ax, ay, bx, by, r = C.T
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    L2[L2 == 0] = 1e-12
    px, py = P[:, :1], P[:, 1:2]
    t = np.clip(((px - ax) * dx + (py - ay) * dy) / L2, 0, 1)
    return np.hypot(px - (ax + t * dx), py - (ay + t * dy)) - r


def _under(mode):
    """'L2>L3' -> ('L2', 'L3'); other modes -> None."""
    m = re.fullmatch(r"(L\d+)>(L\d+)", mode)
    return m.groups() if m else None


def layer_ok(mode, vl, al):
    u = _under(mode)
    if u:
        return vl == u[0] and al == u[1]
    if vl == "*" or al == "*":
        return True
    if mode == "any":
        return True
    if mode == "same":
        return vl == al
    if mode == "same+adj":
        return vl == al or al in ADJ.get(vl, ())
    return False


def run_rule(rule, caps, bga):
    """Hits for one rule: [dict(victim, aggressor, coupled, gap, at, layers, pts)]."""
    rid, title, vic, agg, mode, gap, minlen, skip_bga, exempt, src = rule
    rv, ra = re.compile(vic), re.compile(agg)
    under = _under(mode)
    vnets = sorted({c[0] for c in caps if rv.match(c[0]) and c[7] != "pad"})
    hits = []
    for vn in vnets:
        S = samples([c for c in caps if c[0] == vn])
        if not S:
            continue
        by_layer = collections.defaultdict(list)
        for s in S:
            by_layer[s[3]].append(s)
        acc = collections.defaultdict(lambda: [0.0, 9e9, None, collections.Counter(), []])
        for vl, ss in by_layer.items():
            A = [c for c in caps if c[0] != vn and ra.match(c[0]) and layer_ok(mode, vl, c[1])
                 and not any({vn, c[0]} == set(e) for e in exempt)]
            if under:
                A = [c for c in A if c[7] == "seg"]
            if not A:
                continue
            P = np.array([(s[0], s[1]) for s in ss])
            R = np.array([s[2] for s in ss])
            W = np.array([s[6] for s in ss])
            D = np.array([(s[4], s[5]) for s in ss])
            C = np.array([c[2:7] for c in A])
            names = np.array([c[0] for c in A])
            alay = [c[1] for c in A]
            for i0 in range(0, len(P), 2000):
                G = dist_pts_caps(P[i0:i0 + 2000], C) - R[i0:i0 + 2000, None]
                if under:
                    adx, ady = (C[:, 2] - C[:, 0]), (C[:, 3] - C[:, 1])
                    al_ = np.hypot(adx, ady)
                    al_[al_ == 0] = 1
                    cos = np.abs(D[i0:i0 + 2000, :1] * (adx / al_) + D[i0:i0 + 2000, 1:2] * (ady / al_))
                    G = np.where(cos < 0.866, 9e9, G)
                close = G < gap
                if mode == "any" and GND_FILL and close.any():
                    BM = np.array([between_mask(vl, l_) for l_ in alay], dtype=np.int64)
                    if BM.any():
                        Sb = shield_bits(P[i0:i0 + 2000])
                        close &= (Sb[:, None] & BM[None, :]) == 0
                if not close.any():
                    continue
                for j in np.unique(np.nonzero(close)[1]):
                    for r_ in np.nonzero(close[:, j])[0]:
                        x, y = P[i0 + r_]
                        if skip_bga and bga[0] <= x <= bga[2] and bga[1] <= y <= bga[3]:
                            continue
                        a = acc[names[j]]
                        g = float(G[r_, j])
                        if g < a[1]:
                            a[1], a[2] = g, (round(float(x), 2), round(float(y), 2))
                        a[3][f"{vl}/{alay[j]}"] += 1
                for an in set(names[np.unique(np.nonzero(close)[1])]):
                    m = close[:, names == an].any(axis=1)
                    if skip_bga:
                        xy = P[i0:i0 + 2000]
                        m &= ~((xy[:, 0] >= bga[0]) & (xy[:, 0] <= bga[2]) & (xy[:, 1] >= bga[1]) & (xy[:, 1] <= bga[3]))
                    acc[an][0] += float(W[i0:i0 + 2000][m].sum())
                    acc[an][4] += [(round(float(x), 2), round(float(y), 2), vl) for x, y in P[i0:i0 + 2000][m]]
        for an, (ln, g, xy, lays, pts) in acc.items():
            if xy is None:
                continue
            if ln >= minlen or minlen == 0:
                hits.append(dict(victim=vn, aggressor=an, coupled=round(ln, 1), gap=round(max(g, 0), 3), at=xy,
                                 layers=" ".join(sorted(k for k in lays)), pts=pts))
    return sorted(hits, key=lambda h: (-h["coupled"], h["gap"]))


def report(pcb, caps, bga):
    out = [f"# Proximity check: {Path(pcb).name}", "",
           "Gap = edge to edge (mm), coupled = mm of victim copper inside the gap limit (BGA escape area excluded where noted). "
           "`at` = board coordinates of the closest point (KiCad: View > Center on, or hover).", ""]
    total = 0
    for rule in RULES:
        rid, title, vic, agg, mode, gap, minlen, skip_bga, exempt, src = rule
        hits = run_rule(rule, caps, bga)
        total += len(hits)
        out += [f"## {rid}. {title}: {len(hits)} {'hit' if len(hits) == 1 else 'hits'}", "",
                f"Layers: {mode}; gap < {gap} mm" + (f", coupled >= {minlen} mm" if minlen else "") +
                ("; BGA area ignored" if skip_bga else "") + f". Source: {src}.", ""]
        if hits:
            out += ["| Victim | Aggressor | Coupled mm | Min gap mm | At (x, y) | Layers (victim/aggr) |", "|---|---|---|---|---|---|"]
            out += [f"| {h['victim']} | {h['aggressor']} | {h['coupled']} | {h['gap']} | {h['at'][0]}, {h['at'][1]} | {h['layers']} |" for h in hits]
            out.append("")
    out.insert(4, f"**{total} hits over {len(RULES)} rules.**\n")
    return "\n".join(out)


def main():
    from hwboard import load as load_board
    board, args = load_board()
    ap = argparse.ArgumentParser()
    ap.add_argument("pcb", nargs="?", default=str(board.pcb))
    ap.add_argument("-o", "--out")
    a = ap.parse_args(args)
    setup(board)
    caps, bga = load(a.pcb)
    txt = report(a.pcb, caps, bga)
    if a.out:
        Path(a.out).write_text(txt, encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
