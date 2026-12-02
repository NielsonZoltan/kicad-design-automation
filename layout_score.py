"""Release-checklist distances (Layout Guide "Checks before release"), pad to pad in mm, for one or more boards: prints
the pass count and every miss. Compare placement seeds by this score, and re-run it after every hand pass.

WHAT IT DOES
  The Layout Guide lists distances that must hold before release ("input cap within 3 mm of the regulator",
  "crystal at least 10 mm from the switch node", ...). Checking those by eye is slow and easy to get wrong.
  This script measures each one on the board, pad centre to pad centre, and lists every miss. Use it to compare
  several placement runs, and after every hand edit, so layout quality is measured rather than claimed.

HOW TO RUN (from the project root, KiCad's Python)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/layout_score.py --board B [--pcb F] [more.kicad_pcb ...]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/layout_score.py --board hardware/<BOARD>

  Scores the board's .kicad_pcb (or --pcb F), plus any further .kicad_pcb files given (e.g. several placement seeds).
  Read-only: never changes a board. Exit code = number of misses on the first board.

board.toml, one row per check ([[pcb.checks]]):

    [[pcb.checks]]                 # distance: nearest pads of `net` on part a and part b must be <= max_mm
    name = "C106-U103 VIN"         #   (`net` may be a list: every net must pass, e.g. ["VIN", "GND"] for a hot loop)
    a = "C106"
    b = "U103"
    net = "VIN"
    max_mm = 3

    [[pcb.checks]]                 # one each: every cap in `caps` at its OWN pad of `net` on b (one pad per cap,
    name = "VDDCORE 1uF per ball"  #   assigned to minimise the worst distance); max_mm is added to each pad's depth
    caps = ["C232", "C233"]        #   under b's body when `depth = true` (a BGA ball 5 mm in can't have a top-side
    b = "U201"                     #   cap closer than 5 mm), so the limit is "max_mm beyond the body edge"
    net = "VDDCORE"
    max_mm = 2
    depth = true

    [[pcb.checks]]                 # keep apart: footprint centres of a and b (or nearest pads of `net`, if given)
    name = "SW-Y201"               #   a miss if closer than min_mm
    a = "L101"
    b = "Y201"
    min_mm = 10

Net names must match the current netlist (wired nets get auto names like Net-(U102-SW)): recheck after schematic edits.
Distances are pad centre to pad centre (not copper edge to edge). Checks that aren't a distance (DRC, own GND via per
cap, nothing analog under SW) stay manual rows in the Layout Guide.

PSEUDOCODE
  1. Read the [[pcb.checks]] rows; list the boards to score (the board, plus extra .kicad_pcb arguments).
  2. For each board, for each row:
       "caps" row (one each): give every cap its own pad of `net` on part b (the assignment with the smallest
           worst-case distance); miss if any cap is farther than max_mm (+ the pad's depth under b's body if depth)
       "max_mm" row: for each net, nearest pad pair on a and b; miss if farther than max_mm
       otherwise (keep apart): centre distance (or nearest pads of `net`); miss if closer than min_mm
  3. Print "pass/total" and every miss per board; exit code = misses on the first board (capped at 125).

Generalized from Board-M-TMS570LS3137 hardware/series-m/scripts/layout_score.py (f13517a); synced back from Series-Infra
tools/layout_score.py (7e154ee), which was ported from this file and added list nets, the one-each rows
(2026-11-18, Board-M-STM32N6-VFBGA178) and local-label net names.
"""
import itertools, math, sys
from pathlib import Path
import pcbnew
from hwpcb import setup, bare

# ---------------------------------------------------------------------------------------------------------------
# Step 1: the checks and the boards to score
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
M = pcbnew.ToMM          # KiCad internal units (nm) -> mm
ROWS = cfg.get("checks", [])
if not ROWS:
    sys.exit(f"no [[pcb.checks]] rows in board.toml (one per release-checklist distance in the Layout Guide)")
# extra boards: every .kicad_pcb argument that isn't the value of --pcb
extra = [a for i, a in enumerate(args) if a.endswith(".kicad_pcb") and not (i and args[i - 1] == "--pcb")]
paths = [PCB] + [Path(a) for a in extra]
# QOL: a missing extra .kicad_pcb path fails inside pcbnew.LoadBoard; check the paths exist and say which one is missing.
dist = lambda a, c: math.hypot(a[0] - c[0], a[1] - c[1])


def depth(f, xy):
    """How far a pad sits inside its footprint's body (courtyard bbox), mm; 0 at or outside the edge."""
    c = f.GetCourtyard(pcbnew.F_CrtYd)
    bb = c.BBox() if not c.IsEmpty() else f.GetBoundingBox(False)
    l, t, r, b = M(bb.GetLeft()), M(bb.GetTop()), M(bb.GetRight()), M(bb.GetBottom())
    return max(0.0, min(xy[0] - l, r - xy[0], xy[1] - t, b - xy[1]))


def one_each(caps, pads_of_cap, balls):
    """Assign each cap a distinct ball, minimising the worst (distance - allowance). Returns [(cap, ball, d, slack)].

    balls = [((x, y), allowance)]. Tries every combination of each cap's 4 nearest balls (no ball used twice) and keeps
    the one whose worst cap is best. Returns None if there are more caps than balls."""
    best = None
    if len(caps) > len(balls):
        return None
    # small sets: exact over permutations of candidate balls (each cap's 4 nearest keeps it tiny)
    near = {c: sorted(balls, key=lambda bl: min(dist(p, bl[0]) - bl[1] for p in pads_of_cap[c]))[:4] for c in caps}
    for combo in itertools.product(*(near[c] for c in caps)):
        if len({id(x) for x in combo}) < len(combo):
            continue                                   # a ball used twice: not allowed
        rows = [(c, bl, min(dist(p, bl[0]) for p in pads_of_cap[c])) for c, bl in zip(caps, combo)]
        worst = max(d - bl[1] for _, bl, d in rows)
        if best is None or worst < best[0]:
            best = (worst, rows)
    if best is None:                                   # nearest-4 sets collided: greedy fallback
        used, rows = set(), []
        for c in caps:
            bl = min((x for x in balls if id(x) not in used), key=lambda x: min(dist(p, x[0]) for p in pads_of_cap[c]) - x[1])
            used.add(id(bl))
            rows.append((c, bl, min(dist(p, bl[0]) for p in pads_of_cap[c])))
        best = (None, rows)
    return best[1]


# ---------------------------------------------------------------------------------------------------------------
# Step 2: score one board
# ---------------------------------------------------------------------------------------------------------------
def score(path):
    """Run every check on one board; print the result; return the number of misses."""
    b = pcbnew.LoadBoard(str(path))
    F = {f.GetReference(): f for f in b.GetFootprints()}
    # np(ref, net): positions of ref's pads on net ([] if the part isn't on the board)
    np = lambda r, n: [(M(p.GetPosition().x), M(p.GetPosition().y)) for p in F[r].Pads() if bare(p.GetNetname()) == n] if r in F else []
    fails, checks, apart = [], 0, []
    for row in ROWS:
        name = row["name"]
        if "caps" in row:
            # ---- one-each row: every cap at its own pad of net on b ----
            checks += 1
            bf = F.get(row["b"])
            balls = [(xy, depth(bf, xy) if row.get("depth") else 0.0) for xy in np(row["b"], row["net"])] if bf else []
            pc = {c: np(c, row["net"]) for c in row["caps"]}
            missing = [c for c, v in pc.items() if not v]
            if missing or not balls:
                fails.append(f"{name}: no {row['net']} pads on {missing or row['b']}")
                continue
            res = one_each(row["caps"], pc, balls)
            if res is None:
                fails.append(f"{name}: {len(row['caps'])} caps but only {len(balls)} {row['net']} pads")
                continue
            bad = [f"{c} {d:.1f}>{row['max_mm'] + al:.1f}" for c, (xy, al), d in res if d > row["max_mm"] + al]
            if bad:
                fails.append(f"{name}: {', '.join(bad)}")
        elif "max_mm" in row:
            # ---- distance row: nearest pads of each net on a and b within max_mm ----
            checks += 1
            nets = row["net"] if isinstance(row["net"], list) else [row["net"]]
            bad = []
            for n in nets:
                ds = [dist(x, y) for x in np(row["a"], n) for y in np(row["b"], n)]
                if not ds:
                    bad.append(f"no {n} pads on {row['a']} and {row['b']}")
                elif min(ds) > row["max_mm"]:
                    bad.append(f"{n} {min(ds):.1f}>{row['max_mm']:g}")
            if bad:
                fails.append(f"{name}: {', '.join(bad)}")
        else:
            # ---- keep-apart row: report the distance; a miss if closer than min_mm ----
            a, c = row["a"], row["b"]
            if "net" in row:
                ds = [dist(x, y) for x in np(a, row["net"]) for y in np(c, row["net"])]
                v = min(ds) if ds else None
            elif a in F and c in F:
                pa, pc_ = F[a].GetPosition(), F[c].GetPosition()
                v = M(math.hypot(pa.x - pc_.x, pa.y - pc_.y))
            else:
                v = None
            if v is None:
                fails.append(f"{name}: {a} or {c} not found")
                continue
            apart.append(f"{name} {v:.0f} mm")
            if v < row.get("min_mm", 0):
                fails.append(f"{name} {v:.1f}<{row['min_mm']:g} (keep apart)")

    # ---- Step 3: report (keep-apart misses are listed but not counted as failed checks) ----
    # TODO: the exit code counts keep-apart misses (len(fails)) but the "pass" line doesn't; pick one definition of a miss.
    miss = sum(1 for f in fails if "(keep apart)" not in f)
    print(f"{Path(path).name}: {checks - miss}/{checks} pass, {len(fails)} misses" + (f"; {', '.join(apart)}" if apart else ""))
    for f in fails:
        print("   ", f)
    return len(fails)


if __name__ == "__main__":
    n = [score(p) for p in paths]
    sys.exit(min(n[0], 125))         # exit codes above 125 have special meanings in shells
