"""Widen copper where the board has room, on a COPY: power tracks (push and shove), and optionally spread + widen signals.

WHAT IT DOES
  Mode "power" (default; generalized from Board-M-STM32N6-VFBGA178 layout_study/fatten.py):
    0. Impedance nets ([pcb.fatten] imp): every segment wider than its target width is narrowed to it.
    1. Power nets that carry current ([pcb.currents], highest current first, then longest; switch nodes ([pcb.fatten]
       skip) excluded: more copper there = more radiated noise): each segment grows in `step` (0.025 mm) steps up to a
       cap while it clears every other-net item on its layer (route_geom obstacle model) and the reference keep-outs.
         cap = `max` (0.8 mm); a segment ending on a pad: the pad's smaller side; on a ball of `ball_ref`: ball_stub_max.
    2. Push and shove, for segments still under the cap: what blocks the next width step; if every blocker is a
       movable other-net via or track (not locked, not impedance / fast / power), try to move it:
         via   : to a spot 0.05-0.35 mm away (8 directions, away from the power track); its tracks' ends follow.
                 Plane-net (GND) stitching vias may move too, except on a shield ring ([pcb.fatten] rings + ring_margin)
         track : shift sideways by just enough; each end slides along its single same-net neighbour so every corner
                 keeps its angle; an end on a via takes the via along; an end on a pad can't move -> no
       a move is kept only if all moved copper clears everything; then widen.
    3. Reference keep-outs: other-net copper may not newly appear within ref_keep (0.45 mm) of a `fast` line on the
       layers ref_pairs names as its return path (e.g. L2 -> L1, L3). Existing copper is left as is.
  Mode "all" (power, then signals; new 2026-12-02):
    4. Spread: signal segments (not power / plane / fast / impedance / switch node / locked) are centred between their
       neighbours by an iterative relaxation: per segment, the free shift along its normal on each side before it
       hits other-net copper (`room`, measured with the real moved geometry: ends sliding along their neighbours,
       counted up to spread_room); shift by half the imbalance (at most spread_cap per step) if the move clears.
       Each pass handles the most one-sided segments first (outside-in: a trace with open space on one side moves
       first and makes room for the next one in); passes repeat (Gauss-Seidel: every move updates the map at once)
       until a pass moves less than spread_stop mm in total or spread_passes. The fixed point is "every movable
       segment equally spaced between its obstacles" = Allegro's Spread Between Voids, reached by local moves.
    5. Widen signals toward their net-class width (.kicad_pro) or --signal-width, `step` at a time, longest first,
       pad / ball caps as power, keeping the reference keep-outs; then final_passes more centring passes.
    6. --tighten is NOT run: string-pull shortening (tighten) pulls traces back against obstacles, the opposite of
       spreading; run a tighten after, on the result, if wanted (not generalized into infra yet).
  Both modes:
    Frozen items (never moved, widened, narrowed or carried; they still count as obstacles): locked tracks / vias, and
    anything with any part inside a keep-out region, any of:
      (a) a KiCad rule area named "fatten-keepout..." (any case), on its layers;
      (b) [pcb.fatten] keepout_refs = ["U201"]: the footprint's outline (no text) grown by keepout_margin (0.5 mm),
          all layers (BGA escape vias and stubs);
      (c) [pcb.fatten] keepout_rects = [{ x1 = , y1 = , x2 = , y2 = , layers = ["L2"] }] (layers optional = all).
    No change may put new copper into a region either (a widened or moved track stops at its edge). --no-keepout
    ignores (a)-(c) (the regression against the board-local tool, which had none).
    7. Gate: DRC (refilled, parity, all severities), proximity_check and weak_map on the result vs the input; changes
       near a new DRC error, on a net in a new / longer proximity hit or within 1 mm of its victim points, or on the
       layer of a new FIX weak island (plane piece cut off) within sqrt(area) + 1 mm of its centre (x2 .. x8 while
       nothing is that near: a strip island) are put back;
       repeat (`rounds` max).
    8. Report: per power net track resistance before / after (copper 0.035 mm; tracks only); moves; narrowings;
       signals: segments spread / widened, width histogram, edge-to-edge gap histogram (mm of signal track per bin),
       before / after; DRC, proximity, weak islands (weak_map), ref_check before / after. why.json = what still
       blocks each power segment.
  Future (not implemented): today's stages keep the topology fixed (rubber-band realization: a trace keeps the same
  side of every via / pad, only its shape changes). A stage 3 would change topology - pick which side of a via a trace
  passes, or re-route a segment - with simulated annealing or PathFinder-style negotiated congestion, scoring one
  combined cost: resistance weighted by current + a gap penalty (crosstalk, DFM) + a length penalty.
  Prior art for step 4-5: Cadence Allegro "Spread Between Voids" (equal spacing between obstacles); Siemens Xpedition
  Auto Route "Spread" (spreads apart and centres traces between pads; move trapped traces first); Altium Gloss /
  Retrace (shortens / re-traces, does not spread); IBM IC wire spreading + widening patents (US 7,657,859 and
  US 8,230,378: post-route LP trading spacing against width; US 7,380,231: geotopological wire spreading). KiCad:
  KRGloss (github.com/fca1/kicad_krt_gloss, MIT, on KiCadRoutingTools) does gloss (shortening, optional via moves);
  its Centering (rebuild a net through the midpoints of the "gates" between obstacle pairs, octilinear joins chosen
  by dynamic programming over passage lengths) lengthened nets in its own test and was removed in 0.1.4 (commit
  10f4b56e). The relaxation here keeps every corner angle and moves whole segments instead; no code taken from it.

HOW TO RUN (board repo root, KiCad's Python; read-only on the repo board)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/fatten.py --board hardware/<board> [pcb] [-o DIR]
      [--mode power|all] [--signal-width 0.15] [--max 0.8] [--no-push] [--spread-vias] [--no-keepout] [--tighten]
  pcb: input board (default: the board's .kicad_pcb, copied first). Output DIR (default [pcb.fatten] out): base.kicad_pcb
  (input copy), result.kicad_pcb (+ .kicad_pro / .kicad_dru / .kicad_sch from next to the input, else the board's),
  changes.json, report.md, why.json, weak_*/. Then: fatten_map.py --board ... DIR. Copy the result over the board yourself.

BOARD.TOML
  [pcb.fatten]
  imp = [{ nets = '^(ETH_.*)$', width = 0.10 }]     # impedance nets (regex on the bare name) -> exact width
  fast = '^(ETH_.*|USB_D[PN])$'                   # fast lines: never moved / widened; reference keep-outs around them
  skip = '^(SW_.*)$'                              # switch nodes: never widened
  power = '...'                                   # not a signal (default: [pcb.proximity.groups] POWER)
  plane = "GND"; ref_keep = 0.45; ref_pairs = { L2 = ["L1", "L3"] }
  rings = ["SH201"]; ring_margin = 0.8; ball_ref = "U201" (default [board] mcu_ref); ball_stub_max = 0.2
  keepout_refs = ["U201"]; keepout_margin = 0.5; keepout_rects = [{ x1 = 0, y1 = 0, x2 = 1, y2 = 1, layers = ["L2"] }]
  max = 0.8; step = 0.025; rounds = 6; out = "layout_study/fatten_out"
  spread_room = 0.15; spread_cap = 0.05; spread_passes = 10; spread_stop = 0.02; final_passes = 3
  clearance / hole_clearance / edge_clearance / margin: override what route_geom.Rules reads from the project.

PSEUDOCODE
  main: copy input -> base; DRC + proximity (+ weak / ref / stats) on base; loop: child process plan(base, skips)
        -> result; DRC + proximity; blame new findings -> skips; until clean. Report, why.json.
  plan: load; obstacles (keys: track / via uuid) + reference keep-outs; impedance pass; power widen pass; push pass;
        [all] spread passes; signal widen pass; final spread passes; refill; save.
  spread pass: rooms for every movable segment; sort by |room+ - room-| (largest first); for each: recompute rooms,
        d = (room+ - room-) / 2 capped; |d| >= 0.005 -> try_shift_track (ends slide / vias carried if allowed).
"""
import argparse, collections, json, math, re, shutil, subprocess, sys
from pathlib import Path
import pcbnew

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
from hwboard import load          # noqa: E402  (board.toml loader), assert_closed
import route_geom as RG          # noqa: E402
import proximity_check as PX     # noqa: E402

# Improvement points (pick up when they get in your way):
# TODO: a segment with a pad-anchored end never moves (it could pivot about the pad); so pad-to-corner stubs stay put.
# TODO: a track already inside a reference keep-out (or any obstacle) has room 0 and never moves or widens.
# TODO: --tighten: tighten.py is still board-local (Board-M-STM32N6-VFBGA178 layout_study); generalize, then call it here.
# OPTIMIZE: room() steps 0.0125 mm with a full clear() each; an analytic ray-vs-capsule distance would be ~10x faster.
# QOL: blame by DRC item uuid instead of a 0.6 mm radius.

MM, NM = pcbnew.ToMM, pcbnew.FromMM
RHO, T_CU = 1.72e-8, 0.035e-3
bare = RG.bare
KZ = RG.Keepouts()              # keep-out regions of the board being planned (set in plan(); empty = none)


# ---------------------------------------------------------------------------------------------------------------
# Settings from board.toml
# ---------------------------------------------------------------------------------------------------------------
class Cfg:
    def __init__(s, board):
        pc = board.cfg.get("pcb", {})
        f = pc.get("fatten", {})
        s.board = board
        s.f = f
        s.imp = [(i["nets"], float(i["width"])) for i in f.get("imp", [])]
        s.fast = re.compile(f.get("fast", r"^$"))
        s.skip = re.compile(f.get("skip", r"^$"))
        px_power = pc.get("proximity", {}).get("groups", {}).get("POWER", r"^$")
        s.power = re.compile(f.get("power", px_power))
        s.plane = f.get("plane", "GND")
        s.ref_keep = float(f.get("ref_keep", 0.45))
        s.ref_pairs = f.get("ref_pairs", {})
        s.rings = f.get("rings", [])
        s.ring_margin = float(f.get("ring_margin", 0.8))
        s.ball_ref = f.get("ball_ref", board.mcu_ref)
        s.ball_stub_max = float(f.get("ball_stub_max", 0.2))
        s.max = float(f.get("max", 0.8))
        s.step = float(f.get("step", 0.025))
        s.rounds = int(f.get("rounds", 6))
        s.out = board.path(f.get("out", "fatten_out"))
        s.spread_room = float(f.get("spread_room", 0.15))
        s.spread_cap = float(f.get("spread_cap", 0.05))
        s.spread_passes = int(f.get("spread_passes", 10))
        s.spread_stop = float(f.get("spread_stop", 0.02))
        s.final_passes = int(f.get("final_passes", 3))
        s.amps = {bare(k): v["amps"] for k, v in pc.get("currents", {}).items()}

    def is_imp(s, n):
        return any(re.match(p, n) for p, _ in s.imp)

    def is_signal(s, net_name):
        """A net the spread / signal-widen steps may touch."""
        n = bare(net_name)
        return bool(n) and n != s.plane and n not in s.amps and not s.power.match(n) and not s.fast.match(n) \
            and not s.is_imp(n) and not s.skip.match(n)


def rules_for(C, pro):
    return RG.Rules.from_project(pro, overrides=C.f)


# ---------------------------------------------------------------------------------------------------------------
# Obstacle map + topology
# ---------------------------------------------------------------------------------------------------------------
def build(b, C, rules):
    """route_geom obstacles (vias / tracks keyed by uuid) plus reference keep-outs (net -30, clash with all, key 'ref')."""
    O = RG.build_obstacles(b, rules, plane=C.plane)
    lid = {v: k for k, v in RG.layer_names(b).items()}
    ref_of = {lid[s]: tuple(lid[r] for r in rs) for s, rs in C.ref_pairs.items()}
    for t in b.GetTracks():
        if t.GetClass() == "PCB_TRACK" and t.GetLayer() in ref_of and C.fast.match(bare(t.GetNetname())):
            for L in ref_of[t.GetLayer()]:
                O.add(L, -30, MM(t.GetStart().x), MM(t.GetStart().y), MM(t.GetEnd().x), MM(t.GetEnd().y),
                      MM(t.GetWidth()) / 2 + C.ref_keep, key="ref")
    return O


def ends(t):
    return (MM(t.GetStart().x), MM(t.GetStart().y)), (MM(t.GetEnd().x), MM(t.GetEnd().y))


def key(p):
    return (round(p[0], 4), round(p[1], 4))


class Topo:
    """Who touches which point: tracks per (layer, point), vias per point, pads (any layer) hit-test.
    Compare pcbnew items with == / != (same board item), never `is`: every GetTracks() call makes new Python wrappers.
    (The board-local version used `is`, so a track always saw itself as a neighbour and track pushes mostly failed.)"""
    def __init__(s, b):
        s.b = b
        s.at = collections.defaultdict(list)
        s.vias = {}
        for t in b.GetTracks():
            if t.GetClass() == "PCB_VIA":
                s.vias[key((MM(t.GetPosition().x), MM(t.GetPosition().y)))] = t
            elif t.GetClass() == "PCB_TRACK":
                for e in ends(t):
                    s.at[(t.GetLayer(), key(e))].append(t)
        s.pads = [p for f in b.GetFootprints() for p in f.Pads()]
        s.cu, s.ln = RG.copper(b), RG.layer_names(b)

    def pad_at(s, lay, p):
        P = pcbnew.VECTOR2I(NM(p[0]), NM(p[1]))
        return [q for q in s.pads if q.IsOnLayer(lay) and q.HitTest(P)]

    def move_track_end(s, t, old, new):
        lay = t.GetLayer()
        s.at[(lay, key(old))] = [x for x in s.at[(lay, key(old))] if x != t]
        a, bb = ends(t)
        if key(a) == key(old):
            t.SetStart(pcbnew.VECTOR2I(NM(new[0]), NM(new[1])))
        else:
            t.SetEnd(pcbnew.VECTOR2I(NM(new[0]), NM(new[1])))
        s.at[(lay, key(new))].append(t)


def track_entry(O, t, w=None):
    O.drop(t.m_Uuid.AsString())
    (x1, y1), (x2, y2) = ends(t)
    O.add(t.GetLayer(), t.GetNetCode(), x1, y1, x2, y2, (w if w is not None else MM(t.GetWidth())) / 2 + O.rules.clr,
          key=t.m_Uuid.AsString())


def via_entry(O, v, cu):
    O.drop(v.m_Uuid.AsString())
    x, y = MM(v.GetPosition().x), MM(v.GetPosition().y)
    for L in cu:
        if v.IsOnLayer(L):
            O.add(L, v.GetNetCode(), x, y, x, y, MM(v.GetWidth(pcbnew.F_Cu)) / 2 + O.rules.clr, key=v.m_Uuid.AsString())


def frozen(t, cu):
    """Never touched: locked, or any part inside a keep-out region."""
    return t.IsLocked() or (len(KZ) > 0 and KZ.hit_item(t, cu))


def kz_seg(t, a, b_, hw=None):
    """New geometry of track t from a to b_ would touch a keep-out region."""
    return len(KZ) > 0 and KZ.hit(t.GetLayer(), a[0], a[1], b_[0], b_[1], MM(t.GetWidth()) / 2 if hw is None else hw)


def clear_track(O, t, a, b_, hw=None):
    hw = MM(t.GetWidth()) / 2 if hw is None else hw
    return O.clear(t.GetLayer(), t.GetNetCode(), a[0], a[1], b_[0], b_[1], hw)


# ---------------------------------------------------------------------------------------------------------------
# Moves (each returns an undo closure, or None if it can't be done cleanly)
# ---------------------------------------------------------------------------------------------------------------
def move_via_to(O, topo, cu, v, nx_, ny_):
    """Move via v to (nx_, ny_), its tracks' ends following; only if the via and every attached track clear."""
    x0, y0 = MM(v.GetPosition().x), MM(v.GetPosition().y)
    r = MM(v.GetWidth(pcbnew.F_Cu)) / 2
    att = [t for L in cu for t in topo.at.get((L, key((x0, y0))), []) if t.GetNetCode() == v.GetNetCode()]
    if any(t.GetClass() != "PCB_TRACK" for t in att):
        return None
    if len(KZ) and (frozen(v, cu) or any(frozen(t, cu) for t in att)
                    or any(KZ.hit(L, nx_, ny_, nx_, ny_, r) for L in cu if v.IsOnLayer(L))):
        return None
    O.drop(v.m_Uuid.AsString())
    for t in att:
        O.drop(t.m_Uuid.AsString())
    ok = all(O.clear(L, v.GetNetCode(), nx_, ny_, nx_, ny_, r) for L in cu if v.IsOnLayer(L))
    for t in att:
        if not ok:
            break
        a, b_ = ends(t)
        other = b_ if key(a) == key((x0, y0)) else a
        ok = clear_track(O, t, other, (nx_, ny_)) and not kz_seg(t, other, (nx_, ny_))
    if not ok:
        via_entry(O, v, cu)
        for t in att:
            track_entry(O, t)
        return None
    v.SetPosition(pcbnew.VECTOR2I(NM(nx_), NM(ny_)))
    for t in att:
        topo.move_track_end(t, (x0, y0), (nx_, ny_))
        track_entry(O, t)
    via_entry(O, v, cu)
    topo.vias.pop(key((x0, y0)), None)
    topo.vias[key((nx_, ny_))] = v

    def undo():
        v.SetPosition(pcbnew.VECTOR2I(NM(x0), NM(y0)))
        for t in att:
            topo.move_track_end(t, (nx_, ny_), (x0, y0))
            track_entry(O, t)
        via_entry(O, v, cu)
        topo.vias.pop(key((nx_, ny_)), None)
        topo.vias[key((x0, y0))] = v
    return undo


def try_move_via(O, topo, cu, v, away):
    """Move via v to a spot around it (0.05-0.35 mm, directions that get away from the power track, `away` first)."""
    x0, y0 = MM(v.GetPosition().x), MM(v.GetPosition().y)
    ax, ay = away
    dirs = [(ax, ay)] + [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]
    dirs.sort(key=lambda d: -(d[0] * ax + d[1] * ay))
    for d in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35):
        for dx, dy in dirs:
            if dx * ax + dy * ay < 0.3:
                continue
            und = move_via_to(O, topo, cu, v, x0 + dx * d, y0 + dy * d)
            if und:
                return und
    return None


def shift_plan(topo, t, n, need, vias=True, locked_ok=True):
    """Where t's ends go when t shifts `need` mm along unit normal n: [("via", v, E, newE) | ("slide", nb or None,
    E, newE)], or None if an end can't move (pad, branch, arc, nearly parallel or too short neighbour; a via if
    vias=False; locked neighbour / via if locked_ok=False)."""
    lay, net = t.GetLayer(), t.GetNetCode()
    if len(KZ) and frozen(t, topo.cu):
        return None
    steps = []
    for E in ends(t):
        if topo.pad_at(lay, E):
            return None
        nb = [x for x in topo.at.get((lay, key(E)), []) if x != t and x.GetNetCode() == net]
        if key(E) in topo.vias:
            v = topo.vias[key(E)]
            if nb or not vias or (not locked_ok and v.IsLocked()):
                return None                              # via with a same-layer branch (or not allowed): leave it
            steps.append(("via", v, E, (E[0] + n[0] * need, E[1] + n[1] * need)))
            continue
        if len(nb) > 1 or any(x.GetClass() != "PCB_TRACK" for x in nb):
            return None
        if not nb:
            steps.append(("slide", None, E, (E[0] + n[0] * need, E[1] + n[1] * need)))
            continue
        if not locked_ok and nb[0].IsLocked():
            return None
        a, b_ = ends(nb[0])
        F = b_ if key(a) == key(E) else a
        L = math.hypot(F[0] - E[0], F[1] - E[1])
        if L < 1e-6:
            return None
        v = ((F[0] - E[0]) / L, (F[1] - E[1]) / L)
        vn = v[0] * n[0] + v[1] * n[1]
        if abs(vn) < 0.2:
            return None                                  # neighbour nearly parallel: can't slide
        sft = need / vn
        if sft > L - 0.05:
            return None                                  # would eat the neighbour
        if len(KZ) and (frozen(nb[0], topo.cu) or kz_seg(nb[0], F, (E[0] + v[0] * sft, E[1] + v[1] * sft))):
            return None
        steps.append(("slide", nb[0], E, (E[0] + v[0] * sft, E[1] + v[1] * sft)))
    if len(KZ):
        A, B = ends(t)
        for kind, obj, E, Nw in steps:
            if kind == "via" and frozen(obj, topo.cu):
                return None
            A, B = (Nw, B) if key(E) == key(A) else (A, Nw)
        if kz_seg(t, A, B):
            return None
    return steps


def try_shift_track(O, topo, cu, t, n, need, vias=True, locked_ok=True):
    """Shift track t sideways by `need` mm along unit normal n (shift_plan), only if all moved copper clears.
    Returns an undo closure, or None (nothing changed)."""
    steps = shift_plan(topo, t, n, need, vias, locked_ok)
    if steps is None:
        return None
    undos = []

    def fail():
        for u in reversed(undos):
            u()
        return None
    for kind, obj, E, Nw in steps:                       # vias first (they carry t's end with them)
        if kind == "via":
            u = move_via_to(O, topo, cu, obj, *Nw)
            if not u:
                return fail()
            undos.append(u)
    slides = [(obj, E, Nw) for kind, obj, E, Nw in steps if kind == "slide"]
    if slides:
        movers = [t] + [nb for nb, _, _ in slides if nb is not None]
        for m in movers:
            O.drop(m.m_Uuid.AsString())
        newA, newB = ends(t)
        for nb, E, Nw in slides:
            if key(E) == key(newA):
                newA = Nw
            else:
                newB = Nw
        ok = clear_track(O, t, newA, newB)
        for nb, E, Nw in slides:
            if ok and nb is not None:
                a, b_ = ends(nb)
                F = b_ if key(a) == key(E) else a
                ok = clear_track(O, nb, F, Nw)
        if not ok:
            for m in movers:
                track_entry(O, m)
            return fail()
        for nb, E, Nw in slides:
            topo.move_track_end(t, E, Nw)
            if nb is not None:
                topo.move_track_end(nb, E, Nw)
        for m in movers:
            track_entry(O, m)

        def und_slide(slides=slides, movers=movers):
            for nb, E, Nw in slides:
                topo.move_track_end(t, Nw, E)
                if nb is not None:
                    topo.move_track_end(nb, Nw, E)
            for m in movers:
                track_entry(O, m)
        undos.append(und_slide)
    O.drop(t.m_Uuid.AsString())                          # final: t itself must clear where it ended up
    a, b_ = ends(t)
    ok = clear_track(O, t, a, b_)
    track_entry(O, t)
    if not ok:
        return fail()
    return lambda: [u() for u in reversed(undos)]


# ---------------------------------------------------------------------------------------------------------------
# Spreading (mode "all")
# ---------------------------------------------------------------------------------------------------------------
ROOM_STEP = 0.0125


def room(O, topo, t, n, lim, vias):
    """Free shift (mm, multiple of ROOM_STEP, <= lim) of t along unit normal n: stepping out, the last shift at which
    t and every sliding neighbour still clear (same-net copper is ignored by clear(), so t needs no removal)."""
    best, d = 0.0, ROOM_STEP
    hw = MM(t.GetWidth()) / 2
    while d <= lim + 1e-9:
        steps = shift_plan(topo, t, n, d, vias, locked_ok=False)
        if steps is None:
            break
        A, B = ends(t)
        newA, newB = A, B
        ok = True
        for kind, obj, E, Nw in steps:
            if key(E) == key(A):
                newA = Nw
            else:
                newB = Nw
            if kind == "slide" and obj is not None:
                a, b_ = ends(obj)
                F = b_ if key(a) == key(E) else a
                ok = ok and clear_track(O, obj, F, Nw)
            elif kind == "via":
                ok = ok and all(O.clear(L, obj.GetNetCode(), Nw[0], Nw[1], Nw[0], Nw[1], MM(obj.GetWidth(pcbnew.F_Cu)) / 2)
                                for L in topo.cu if obj.IsOnLayer(L))
        ok = ok and O.clear(t.GetLayer(), t.GetNetCode(), newA[0], newA[1], newB[0], newB[1], hw)
        if not ok:
            break
        best = d
        d = round(d + ROOM_STEP, 4)
    return best


def normal(t):
    A, B = ends(t)
    L = math.hypot(B[0] - A[0], B[1] - A[1])
    if L < 1e-6:
        return None
    return (-(B[1] - A[1]) / L, (B[0] - A[0]) / L)


def spread_pass(O, topo, C, segs, log, skip_m, vias):
    """One Gauss-Seidel centring pass over segs; returns total movement (mm)."""
    lim = C.spread_room
    meas = []
    for t in segs:
        n = normal(t)
        if n is None:
            continue
        rp, rm = room(O, topo, t, n, lim, vias), room(O, topo, t, (-n[0], -n[1]), lim, vias)
        if abs(rp - rm) >= 0.01:
            meas.append((-abs(rp - rm), t))
    meas.sort(key=lambda m: m[0])                        # most one-sided first (outside-in)
    total = 0.0
    for _, t in meas:
        u = t.m_Uuid.AsString()
        n = normal(t)
        if n is None:
            continue
        rp, rm = room(O, topo, t, n, lim, vias), room(O, topo, t, (-n[0], -n[1]), lim, vias)
        d = round(max(-C.spread_cap, min(C.spread_cap, (rp - rm) / 2)), 4)
        if abs(d) < 0.005:
            continue
        dirn = n if d > 0 else (-n[0], -n[1])
        before = ends(t)
        att_vias = [topo.vias[key(E)] for E in before if key(E) in topo.vias]
        nbs = [x for E in before for x in topo.at.get((t.GetLayer(), key(E)), []) if x != t and x.GetNetCode() == t.GetNetCode()]
        und = try_shift_track(O, topo, topo.cu, t, dirn, abs(d), vias=vias, locked_ok=False)
        if und is None:
            continue
        total += abs(d)
        A, B = ends(t)
        old = log["spread"].get(u, [None, None, None, [round(v, 4) for e in before for v in e], 0.0])
        log["spread"][u] = [bare(t.GetNetname()), topo.ln[t.GetLayer()], [round(v, 4) for v in (*A, *B)], old[3], round(old[4] + abs(d), 4)]
        for nb in nbs:
            log["spread_nb"][nb.m_Uuid.AsString()] = [bare(nb.GetNetname()), topo.ln[nb.GetLayer()], [round(v, 4) for e in ends(nb) for v in e], u]
        for v in att_vias:
            log["spread_nb"][v.m_Uuid.AsString()] = [bare(v.GetNetname()), "via", [round(MM(v.GetPosition().x), 4), round(MM(v.GetPosition().y), 4)], u]
    return total


# ---------------------------------------------------------------------------------------------------------------
# Plan (child process)
# ---------------------------------------------------------------------------------------------------------------
def plan(src, C, pro, skip_w, skip_m, cap_max, push, mode="power", signal_width=None, spread_vias=False, use_kz=True):
    global KZ
    b = pcbnew.LoadBoard(str(src))
    KZ = RG.keepouts(b, C.f) if use_kz else RG.Keepouts()
    rules = rules_for(C, pro)
    cu = RG.copper(b)
    LN = RG.layer_names(b)
    amps = C.amps
    O = build(b, C, rules)
    topo = Topo(b)
    mcu = next((f for f in b.GetFootprints() if f.GetReference() == C.ball_ref), None)
    balls = list(mcu.Pads()) if mcu else []
    tr = {t.m_Uuid.AsString(): t for t in b.GetTracks()}
    log = dict(narrowed={}, widened={}, moved={})
    # AGENT: shield rings ([pcb.fatten] rings): plane vias within ring_margin of a ring pad stitch the can and stay put
    ring = [p.GetBoundingBox() for f in b.GetFootprints() if f.GetReference() in C.rings for p in f.Pads()]
    rm = C.ring_margin

    def on_ring(v):
        x, y = MM(v.GetPosition().x), MM(v.GetPosition().y)
        return any(MM(bb.GetLeft()) - rm <= x <= MM(bb.GetRight()) + rm and MM(bb.GetTop()) - rm <= y <= MM(bb.GetBottom()) + rm for bb in ring)

    # Step 0: impedance nets narrowed to target
    for t in b.GetTracks():
        if t.GetClass() != "PCB_TRACK":
            continue
        for pat, w in C.imp:
            if re.match(pat, bare(t.GetNetname())) and MM(t.GetWidth()) > w + 1e-6 and not (len(KZ) and frozen(t, cu)):
                log["narrowed"][t.m_Uuid.AsString()] = (bare(t.GetNetname()), LN[t.GetLayer()], MM(t.GetWidth()), w, round(MM(t.GetLength()), 2))
                t.SetWidth(NM(w)); track_entry(O, t)
                break

    def cap_of(t, c):
        for e in ends(t):
            for p in topo.pad_at(t.GetLayer(), e):
                if p in balls:
                    c = min(c, C.ball_stub_max)
                else:
                    bb = p.GetBoundingBox()
                    c = min(c, MM(min(bb.GetWidth(), bb.GetHeight())))
        return round(c, 3)

    cands = [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and not t.IsLocked()
             and bare(t.GetNetname()) in amps and not C.skip.match(bare(t.GetNetname()))
             and t.m_Uuid.AsString() not in skip_w and not (len(KZ) and frozen(t, cu))]
    cands.sort(key=lambda t: (-amps[bare(t.GetNetname())], -MM(t.GetLength())))
    caps = {t.m_Uuid.AsString(): cap_of(t, cap_max) for t in cands}

    def widest(t, upto):
        """Widest width in step increments from the current one up to `upto` that clears; returns it."""
        A, B = ends(t)
        w, best = MM(t.GetWidth()), MM(t.GetWidth())
        O.drop(t.m_Uuid.AsString())
        while w + C.step <= upto + 1e-9:
            w = round(w + C.step, 3)
            if O.clear(t.GetLayer(), t.GetNetCode(), A[0], A[1], B[0], B[1], w / 2) and not kz_seg(t, A, B, w / 2):
                best = w
            else:
                break
        track_entry(O, t, best)
        return best

    def set_w(t, w, slot="widened"):
        u = t.m_Uuid.AsString()
        old = log[slot].get(u, (None, None, MM(t.GetWidth())))[2]
        t.SetWidth(NM(w)); track_entry(O, t)
        log[slot][u] = (bare(t.GetNetname()), LN[t.GetLayer()], old, w, round(MM(t.GetLength()), 2), [round(v, 3) for e in ends(t) for v in e])

    # Step 1: plain widening
    for t in cands:
        w0 = MM(t.GetWidth())
        w = widest(t, caps[t.m_Uuid.AsString()])
        if w > w0 + 1e-6:
            set_w(t, w)

    # Step 2: push and shove
    if push:
        for t in cands:
            u = t.m_Uuid.AsString()
            cap = caps[u]
            if MM(t.GetWidth()) >= cap - 1e-6:
                continue
            A, B = ends(t)
            L = math.hypot(B[0] - A[0], B[1] - A[1])
            if L < 0.2:
                continue
            ux, uy = (B[0] - A[0]) / L, (B[1] - A[1]) / L
            nrm = (-uy, ux)
            best_w, best_undos = MM(t.GetWidth()), []
            for target in [round(MM(t.GetWidth()) + k * C.step, 3) for k in range(int((cap - MM(t.GetWidth())) / C.step + 1e-6), 1, -1)]:
                O.drop(u)
                hits = O.hits(t.GetLayer(), t.GetNetCode(), A[0], A[1], B[0], B[1], target / 2)
                track_entry(O, t)
                owners = {}
                ok = True
                for i in hits:
                    lay, n, a, b_, c_, d, keep, k = O.items[i]
                    if not k or k not in tr or k in skip_m:
                        ok = False; break
                    o = tr[k]
                    nn = bare(o.GetNetname())
                    if frozen(o, cu) or C.fast.match(nn) or C.is_imp(nn) or nn in amps:
                        ok = False; break
                    if nn == C.plane and (o.GetClass() != "PCB_VIA" or on_ring(o)):
                        ok = False; break              # plane net: only stitching vias, and not a shield ring's
                    owners[k] = o
                if not ok or not owners:
                    continue
                O.drop(u)                              # temp obstacle: the power track at the target width
                O.add(t.GetLayer(), t.GetNetCode(), A[0], A[1], B[0], B[1], target / 2 + rules.clr, key=u)
                undos = []
                for k, o in owners.items():
                    if o.GetClass() == "PCB_VIA":
                        x, y = MM(o.GetPosition().x), MM(o.GetPosition().y)
                        s_ = (x - A[0]) * nrm[0] + (y - A[1]) * nrm[1]
                        away = nrm if s_ >= 0 else (-nrm[0], -nrm[1])
                        und = try_move_via(O, topo, cu, o, away)
                    else:
                        (oa, ob) = ends(o)
                        mx, my = (oa[0] + ob[0]) / 2, (oa[1] + ob[1]) / 2
                        s_ = (mx - A[0]) * nrm[0] + (my - A[1]) * nrm[1]
                        ol = math.hypot(ob[0] - oa[0], ob[1] - oa[1])
                        if ol < 1e-6:
                            und = None
                        else:
                            ou = ((ob[0] - oa[0]) / ol, (ob[1] - oa[1]) / ol)
                            on = (-ou[1], ou[0])
                            if on[0] * nrm[0] + on[1] * nrm[1] < 0:
                                on = (-on[0], -on[1])
                            if s_ < 0:
                                on = (-on[0], -on[1])
                            dist = RG.seg_dist(A[0], A[1], B[0], B[1], oa[0], oa[1], ob[0], ob[1])
                            need = target / 2 + MM(o.GetWidth()) / 2 + rules.clr + rules.margin + 0.005 - dist
                            und = try_shift_track(O, topo, cu, o, on, max(need, 0.005)) if need < 0.4 else None
                    if und is None:
                        break
                    undos.append((k, und))
                if len(undos) == len(owners) and O.clear(t.GetLayer(), t.GetNetCode(), A[0], A[1], B[0], B[1], target / 2):
                    best_w, best_undos = target, undos
                    break
                for k, und in reversed(undos):
                    und()
                track_entry(O, t)
            if best_w > MM(t.GetWidth()) + 1e-6:
                set_w(t, best_w)
                for k, _ in best_undos:
                    o = tr[k]
                    if o.GetClass() == "PCB_VIA":
                        pos = [round(MM(o.GetPosition().x), 3), round(MM(o.GetPosition().y), 3)]
                    else:
                        pos = [round(v, 3) for e in ends(o) for v in e]
                    log["moved"][k] = (bare(o.GetNetname()), "via" if o.GetClass() == "PCB_VIA" else LN[o.GetLayer()], pos, u)

    if mode == "all":
        log.update(spread={}, spread_nb={}, swidened={}, passes=[])
        cw = RG.class_width(pro)
        sigs = [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and not t.IsLocked() and t.GetNetCode() > 0
                and C.is_signal(t.GetNetname()) and not frozen(t, cu)]
        movable = [t for t in sigs if t.m_Uuid.AsString() not in skip_m and normal(t) is not None]
        # Step 4: spread
        for p in range(C.spread_passes):
            tot = spread_pass(O, topo, C, movable, log, skip_m, spread_vias)
            log["passes"].append(round(tot, 3))
            RG.log(f"  spread pass {p}: moved {tot:.2f} mm, {len(log['spread'])} segments so far")
            if tot < C.spread_stop:
                break
        # Step 5: widen signals toward class width (or --signal-width), longest first
        for t in sorted(sigs, key=lambda t: -MM(t.GetLength())):
            if t.m_Uuid.AsString() in skip_w:
                continue
            target = signal_width or cw(t.GetNetname()) or 0
            target = cap_of(t, min(target, cap_max))
            w0 = MM(t.GetWidth())
            if target > w0 + 1e-6:
                w = widest(t, target)
                if w > w0 + 1e-6:
                    set_w(t, w, "swidened")
        RG.log(f"  signal widen: {len(log['swidened'])} segments")
        for p in range(C.final_passes):
            tot = spread_pass(O, topo, C, movable, log, skip_m, spread_vias)
            log["passes"].append(round(tot, 3))
            RG.log(f"  final centring pass {p}: moved {tot:.2f} mm")
            if tot < C.spread_stop:
                break
        for u, d in log["swidened"].items():            # ends may have moved since widening
            d[5][:] = [round(v, 3) for e in ends(tr[u]) for v in e]
    return b, log


# ---------------------------------------------------------------------------------------------------------------
# Report helpers (child processes)
# ---------------------------------------------------------------------------------------------------------------
def resistance(path, nets):
    b = pcbnew.LoadBoard(str(path))
    r = collections.defaultdict(float)
    for t in b.GetTracks():
        if t.GetClass() == "PCB_TRACK" and bare(t.GetNetname()) in nets:
            r[bare(t.GetNetname())] += RHO * MM(t.GetLength()) * 1e-3 / (MM(t.GetWidth()) * 1e-3 * T_CU)
    return dict(r)


GAP_BINS = [0.125, 0.15, 0.2, 0.25, 0.3, 0.5]


def stats(path, C, pro):
    """Signal tracks: mm per width, mm per edge-to-edge gap bin (sampled every 0.1 mm against other-net copper on the
    same layer: tracks, vias, pads), segment count."""
    b = pcbnew.LoadBoard(str(path))
    O = build(b, C, rules_for(C, pro))
    widths, gaps, n = collections.Counter(), collections.Counter(), 0
    for t in b.GetTracks():
        if t.GetClass() != "PCB_TRACK" or t.GetNetCode() <= 0 or not C.is_signal(t.GetNetname()):
            continue
        n += 1
        L = MM(t.GetLength())
        widths[f"{MM(t.GetWidth()):.3f}"] += L
        (x1, y1), (x2, y2) = ends(t)
        hw = MM(t.GetWidth()) / 2
        k = max(1, int(L / 0.1))
        for i in range(k):
            f = (i + 0.5) / k
            x, y = x1 + (x2 - x1) * f, y1 + (y2 - y1) * f
            g = O.gap(t.GetLayer(), t.GetNetCode(), x, y, x, y, hw, reach=GAP_BINS[-1])
            lab = next((f"<{e}" for e in GAP_BINS if g < e - 1e-4), f">={GAP_BINS[-1]}")
            gaps[lab] += L / k
    return dict(segments=n, widths={k: round(v, 1) for k, v in sorted(widths.items())},
                gaps={k: round(gaps.get(k, 0), 1) for k in [f"<{e}" for e in GAP_BINS] + [f">={GAP_BINS[-1]}"]})


def why(path, C, pro, cap_max):
    """For each power segment still under its cap: what blocks the next step. {net: {blocker kind: [count, mm]}}."""
    b = pcbnew.LoadBoard(str(path))
    amps = set(C.amps)
    O = build(b, C, rules_for(C, pro))
    topo = Topo(b)
    tr = {t.m_Uuid.AsString(): t for t in b.GetTracks()}
    mcu = next((f for f in b.GetFootprints() if f.GetReference() == C.ball_ref), None)
    balls = list(mcu.Pads()) if mcu else []
    out = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0.0]))
    for t in b.GetTracks():
        n = bare(t.GetNetname())
        if t.GetClass() != "PCB_TRACK" or n not in amps or C.skip.match(n):
            continue
        c = cap_max
        for e in ends(t):
            for p in topo.pad_at(t.GetLayer(), e):
                c = min(c, C.ball_stub_max if p in balls else MM(min(p.GetBoundingBox().GetWidth(), p.GetBoundingBox().GetHeight())))
        w, L = MM(t.GetWidth()), MM(t.GetLength())
        if w >= c - 1e-6:
            out[n]["at cap (pad / ball / max)"][0] += 1; out[n]["at cap (pad / ball / max)"][1] += L
            continue
        A, B = ends(t)
        O.drop(t.m_Uuid.AsString())
        kinds = set()
        for i in O.hits(t.GetLayer(), t.GetNetCode(), A[0], A[1], B[0], B[1], w / 2 + C.step):
            lay, net, *_r, keep, k = O.items[i]
            if k == "ref":
                kinds.add("fast-line reference keep-out")
            elif k and k in tr:
                o = tr[k]
                on = bare(o.GetNetname())
                kinds.add(f"{'via' if o.GetClass() == 'PCB_VIA' else 'track'} of {C.plane if on == C.plane else 'power' if on in amps else 'signal'}")
            elif net == -9:
                kinds.add("board edge")
            elif net <= -10:
                kinds.add("zone / keep-out")
            else:
                kinds.add("pad")
        track_entry(O, t)
        for kd in kinds or {"?"}:
            out[n][kd][0] += 1; out[n][kd][1] += L
    return {n: {k: [v[0], round(v[1], 1)] for k, v in d.items()} for n, d in out.items()}


def prox_pts(p):
    """proximity_check hits: {(rule, victim, aggressor): (coupled mm, [(x, y), ...] victim points)}."""
    caps, bga = PX.load(p)
    return {(r[0], str(h["victim"]), str(h["aggressor"])): (h["coupled"], [(q[0], q[1]) for q in h["pts"]])
            for r in PX.RULES for h in PX.run_rule(r, caps, bga)}


def child(a, C):
    pro = Path(a.pro)
    if a.child == "plan":
        b, log = plan(Path(a.inp), C, pro, set(json.loads(Path(a.skip_w).read_text())), set(json.loads(Path(a.skip_m).read_text())),
                      a.max, not a.no_push, a.mode, a.signal_width, a.spread_vias, not a.no_keepout)
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())          # refill, so the result opens / checks with current pours
        assert_closed(a.out)          # refuse while KiCad has the project open
        b.Save(a.out)
        Path(a.out + ".json").write_text(json.dumps(log), encoding="utf-8")
    elif a.child == "why":
        Path(a.out).write_text(json.dumps(why(Path(a.inp), C, pro, a.max)), encoding="utf-8")
    elif a.child == "res":
        Path(a.out).write_text(json.dumps(resistance(Path(a.inp), set(C.amps))), encoding="utf-8")
    elif a.child == "stats":
        Path(a.out).write_text(json.dumps(stats(Path(a.inp), C, pro)), encoding="utf-8")


# ---------------------------------------------------------------------------------------------------------------
# Main: copy, gate loop, report
# ---------------------------------------------------------------------------------------------------------------
def kpy(board, *args):
    return subprocess.run([sys.executable, __file__, "--board", str(board.file), *map(str, args)])


def weak_rows(board, pcb, od):
    """weak_map islands on pcb (pictures in od): [(severity, layer, area mm2, x, y)]."""
    r = subprocess.run([sys.executable, str(TOOLS / "weak_map.py"), "--board", str(board.file), str(pcb), "-o", str(od)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return [(m[0], m[1], float(m[2]), float(m[3]), float(m[4])) for m in
            re.findall(r"^\| \d+ \| (FIX|CHECK) \| (L\d+) \| ([\d.]+) \| \d+ \| ([\d.]+), ([\d.]+) \|", r.stdout, re.M)]


def weak(rows):
    sev = collections.Counter(r[0] for r in rows)
    return f"{sev['FIX']} FIX / {sev['CHECK']} CHECK"


def refc(board, pcb):
    if "ref_check" not in board.cfg.get("pcb", {}):
        return ["(no [pcb.ref_check])"]
    r = subprocess.run([sys.executable, str(TOOLS / "ref_check.py"), "--board", str(board.file), str(pcb)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return [l.strip() for l in r.stdout.splitlines() if re.search(r"%\) without", l)]


def blame(log, bad, skip_w, skip_m, conn):
    """Changes to put back: widenings / moves that bad(net, seg, layer) flags (a moved blocker also blames the power
    segment it made room for; a spread neighbour / via blames its mover). conn: connectivity got worse -> all moves."""
    bad_w = {u for u, d in log["widened"].items() if bad(d[0], d[5], d[1])}
    bad_w |= {u for u, d in log.get("swidened", {}).items() if bad(d[0], d[5], d[1])}
    bad_m = set()
    for u, (net, kind, pos, by) in log["moved"].items():
        if bad(net, pos if len(pos) == 4 else pos * 2, kind):
            bad_m.add(u); bad_w.add(by)
    for u, d in log.get("spread", {}).items():
        if bad(d[0], d[2], d[1]) or bad(d[0], d[3], d[1]):
            bad_m.add(u)
    for u, (net, kind, pos, by) in log.get("spread_nb", {}).items():
        if bad(net, pos if len(pos) == 4 else pos * 2, kind):
            bad_m.add(by)
    if conn:
        bad_m |= set(log["moved"]) | set(log.get("spread", {}))   # connectivity: distrust all moves
    return bad_w - skip_w, bad_m - skip_m


def main():
    board, args = load()
    C = Cfg(board)
    ap = argparse.ArgumentParser()
    ap.add_argument("pcb", nargs="?", default=str(board.pcb))
    ap.add_argument("-o", "--outdir", default=str(C.out))
    ap.add_argument("--mode", choices=["power", "all"], default="power")
    ap.add_argument("--signal-width", type=float, help="signal target width (default: each net's class width)")
    ap.add_argument("--max", type=float, default=C.max)
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--spread-vias", action="store_true", help="spreading may carry a segment's end via along")
    ap.add_argument("--no-keepout", action="store_true", help="ignore keep-out regions (regression vs the board-local tool)")
    ap.add_argument("--tighten", action="store_true", help="not available yet (see docstring)")
    ap.add_argument("--child"); ap.add_argument("--inp"); ap.add_argument("--out"); ap.add_argument("--pro")
    ap.add_argument("--skip-w"); ap.add_argument("--skip-m")
    a = ap.parse_args(args)
    PX.setup(board)
    if a.child:
        return child(a, C)
    if a.tighten:
        raise SystemExit("--tighten: tighten.py is not in Series-Infra yet; run the board's tighten on result.kicad_pcb")

    src = Path(a.pcb).resolve()
    od = Path(a.outdir).resolve(); od.mkdir(parents=True, exist_ok=True)
    base, res = od / "base.kicad_pcb", od / "result.kicad_pcb"
    if board.pcb.resolve() in (base, res):
        raise SystemExit("output folder is the board's own folder: refusing (never write the repo board)")
    base.write_bytes(src.read_bytes())
    for p in (base, res):                               # project / rules / schematic next to the copies (DRC needs them)
        for ext in (".kicad_pro", ".kicad_dru", ".kicad_sch"):
            s = src.with_suffix(ext) if src.with_suffix(ext).exists() else board.pcb.with_suffix(ext)
            if s.exists():
                shutil.copy(s, p.with_suffix(ext))
    pro = base.with_suffix(".kicad_pro")
    RG.log(f"rules: {rules_for(C, pro)}; mode {a.mode}")
    d0 = RG.drc(base)
    p0 = prox_pts(base)
    w0 = weak_rows(board, base, od / "weak_base")
    RG.log(f"input: weak islands {weak(w0)}")
    RG.log(f"input: {len(d0['violations'])} DRC errors, {len(d0.get('unconnected_items', []))} unconnected, parity {len(d0.get('schematic_parity', []))}, proximity {len(p0)}")
    skip_w, skip_m = set(), set()
    common = ["--pro", pro, "--max", a.max, "--mode", a.mode] + (["--no-push"] if a.no_push else []) \
        + (["--signal-width", a.signal_width] if a.signal_width else []) + (["--spread-vias"] if a.spread_vias else []) \
        + (["--no-keepout"] if a.no_keepout else [])
    rounds = C.rounds if a.mode == "power" else max(C.rounds, 10)
    for rnd in range(rounds):
        (od / "skip_w.json").write_text(json.dumps(sorted(skip_w))); (od / "skip_m.json").write_text(json.dumps(sorted(skip_m)))
        r = kpy(board, "--child", "plan", "--inp", base, "--out", res, "--skip-w", od / "skip_w.json", "--skip-m", od / "skip_m.json", *common)
        if r.returncode:
            raise SystemExit("plan failed")
        log = json.loads(Path(str(res) + ".json").read_text(encoding="utf-8"))
        d1 = RG.drc(res)
        newv = RG.new_violations(d0["violations"], d1["violations"])
        p1 = prox_pts(res)
        newp = [k for k, (c, _) in p1.items() if k not in p0 or c > p0[k][0] + 0.2]
        # where: the hit's victim points (a change within 1 mm of one is blamed, whatever its net: a widened track
        # can open the plane between two lines on other layers)
        newpts = [q for k in newp for q in p1[k][1]]

        def near_hit(seg, r=1.0):
            return any(RG.seg_pt(x, y, *seg) <= r for x, y in newpts)
        # new FIX weak islands (plane pieces a change cut off): blame changes on that layer (or vias) near the centre
        w1 = weak_rows(board, res, od / "weak_result")
        newisl = [(l, x, y, math.sqrt(ar) + 1.0) for sv, l, ar, x, y in w1 if sv == "FIX" and not any(
            s0_ == "FIX" and l0 == l and math.hypot(x0 - x, y0 - y) < 1.0 for s0_, l0, _a, x0, y0 in w0)]

        iscale = [1.0]                       # an island can be a long strip: widen the blame radius if nothing is near

        def near_isl(lay, seg):
            return any((lay in (l, "via")) and RG.seg_pt(x, y, *seg) <= r * iscale[0] for l, x, y, r in newisl)
        unc = len(d1.get("unconnected_items", [])) - len(d0.get("unconnected_items", []))
        par = len(d1.get("schematic_parity", [])) - len(d0.get("schematic_parity", []))
        RG.log(f"round {rnd}: narrowed {len(log['narrowed'])}, widened {len(log['widened'])}, moved {len(log['moved'])}"
               + (f", spread {len(log['spread'])}, signal widened {len(log['swidened'])}" if a.mode == "all" else "")
               + f"; new DRC {len(newv)}, new proximity {len(newp)}, new FIX islands {len(newisl)}, unconnected {unc:+d}, parity {par:+d}")
        if not newv and not newp and not newisl and unc <= 0 and par <= 0:
            break

        def bad(net, seg, lay):
            return any(RG.near(v, seg) for v in newv) or any(net in (k[1], k[2]) for k in newp) or near_hit(seg) \
                or near_isl(lay, seg)
        while True:
            bad_w, bad_m = blame(log, bad, skip_w, skip_m, unc > 0 or par > 0)
            if bad_w or bad_m or not newisl or iscale[0] >= 8:
                break
            iscale[0] *= 2
        if not bad_w and not bad_m:
            for v in newv[:5]:
                print("  unblamed:", v["type"], v["description"][:80], [(i["pos"]["x"], i["pos"]["y"]) for i in v["items"]])
            raise SystemExit(f"new findings not near a change: {newp[:3]} {newisl[:3]}")
        RG.log(f"  putting back {len(bad_w)} widenings, {len(bad_m)} moves")
        skip_w |= bad_w; skip_m |= bad_m
    else:
        raise SystemExit(f"not clean after {rounds} rounds")

    # Report
    for nm, p in (("base", base), ("result", res)):
        kpy(board, "--child", "res", "--inp", p, "--out", od / f"res_{nm}.json", "--pro", pro)
    r0 = json.loads((od / "res_base.json").read_text()); r1 = json.loads((od / "res_result.json").read_text())
    byn = collections.Counter(d[0] for d in log["widened"].values())
    mv = collections.Counter(d[0] for d in log["moved"].values())
    lines = ["# fatten.py result", "", f"Input `{src.name}`; cap {a.max} mm; push {'on' if not a.no_push else 'off'}. "
             "DRC (refilled, parity) and proximity: no new findings vs the input.", "",
             "| Net | Track R before (mOhm) | after | change | segments widened |", "|---|---|---|---|---|"]
    for n in sorted(r0, key=lambda n: -(r0[n] - r1.get(n, r0[n]))):
        lines.append(f"| {n} | {r0[n] * 1e3:.1f} | {r1.get(n, 0) * 1e3:.1f} | {(r1.get(n, 0) - r0[n]) / r0[n] * 100:+.0f} % | {byn.get(n, 0)} |")
    lines += ["", f"Moved to make room: {len(log['moved'])} items ({', '.join(f'{k} {v}' for k, v in mv.most_common())}).",
              f"Impedance narrowings: {len(log['narrowed'])} segments."]
    nar = collections.defaultdict(float)
    for d in log["narrowed"].values():
        nar[(d[0], d[1], d[2], d[3])] += d[4]
    lines += ["", "| Narrowed net | Layer | From | To | mm |", "|---|---|---|---|---|"]
    lines += [f"| {n} | {l} | {f} | {t} | {m:.1f} |" for (n, l, f, t), m in sorted(nar.items())]

    # Extra (after the table the board-local version wrote): gate numbers, islands, reference, signals
    d_res = json.loads(Path(str(res) + ".drc.json").read_text(encoding="utf-8"))
    d_res_err = [v for v in d_res["violations"] if v.get("severity") == "error"]
    kpy(board, "--child", "why", "--inp", res, "--out", od / "why.json", "--max", a.max, "--pro", pro)
    lines += ["", "## Checks, input vs result", "", "| Check | Input | Result |", "|---|---|---|",
              f"| DRC errors (refilled) | {len(d0['violations'])} | {len(d_res_err)} |",
              f"| Unconnected | {len(d0.get('unconnected_items', []))} | {len(d_res.get('unconnected_items', []))} |",
              f"| Schematic parity | {len(d0.get('schematic_parity', []))} | {len(d_res.get('schematic_parity', []))} |",
              f"| Proximity hits | {len(p0)} | {len(p1)} |",
              f"| Weak plane islands (weak_map) | {weak(w0)} | {weak(w1)} |"]
    for l0, l1 in zip(refc(board, base), refc(board, res)):
        pc = lambda l: (re.search(r"\(([\d.]+ %)\) without", l) or re.search("(.*)", l)).group(1)
        lines.append(f"| ref_check {l0.split(':')[0]} (no solid reference) | {pc(l0)} | {pc(l1)} |")
    if a.mode == "all":
        st = {}
        for nm, p in (("base", base), ("result", res)):
            kpy(board, "--child", "stats", "--inp", p, "--out", od / f"stats_{nm}.json", "--pro", pro)
            st[nm] = json.loads((od / f"stats_{nm}.json").read_text())
        sp = log["spread"]
        lines += ["", "## Signals: spread + widen", "",
                  f"Target width: {a.signal_width or 'net-class width (.kicad_pro)'}; spread room {C.spread_room} mm, cap "
                  f"{C.spread_cap} mm / step, vias carried: {'yes' if a.spread_vias else 'no'}. Pass totals (mm): {log['passes']}.",
                  f"Segments moved: {len(sp)} (total shift {sum(d[4] for d in sp.values()):.1f} mm; neighbours / vias "
                  f"adjusted {len(log['spread_nb'])}); segments widened: {len(log['swidened'])} "
                  f"({sum(d[4] for d in log['swidened'].values()):.1f} mm of track). Put back by the gate: {len(skip_m)} moves, {len(skip_w)} widenings.",
                  "", f"Signal tracks ({st['base']['segments']} / {st['result']['segments']} segments), mm per width:", "",
                  "| Width mm | Input mm | Result mm |", "|---|---|---|"]
        for w in sorted(set(st["base"]["widths"]) | set(st["result"]["widths"])):
            lines.append(f"| {w} | {st['base']['widths'].get(w, 0)} | {st['result']['widths'].get(w, 0)} |")
        lines += ["", "Edge-to-edge gap from signal track to the nearest other-net copper on its layer (sampled every 0.1 mm), mm of track:",
                  "", "| Gap mm | Input mm | Result mm |", "|---|---|---|"]
        for g in st["base"]["gaps"]:
            lines.append(f"| {g} | {st['base']['gaps'][g]} | {st['result']['gaps'][g]} |")
    (od / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (od / "changes.json").write_text(json.dumps(log, indent=1), encoding="utf-8")
    print("\n".join(lines))
    print(f"result: {res}")


if __name__ == "__main__":
    main()
