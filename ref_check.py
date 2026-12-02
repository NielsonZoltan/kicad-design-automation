"""Reference-plane check: do the fast nets have solid plane fill on their reference layer, over the trace and a margin
either side? Read-only (zones filled in memory); safe while KiCad has the board open.

WHAT IT DOES
  A fast signal's return current flows in the plane right under (or over) its trace. Where that plane is cut (a via
  field, a track on the plane layer), the return current detours and the line radiates / picks up more. For every
  track of the named nets on a signal layer, this samples the trace every 0.1 mm and checks that the reference layer
  has fill of the plane net at the trace centre and `side` mm either side. Prints, per signal layer, the % of length
  without solid reference and the longest uncovered stretches (net, layer, near x/y).

HOW TO RUN (board repo root, KiCad's Python)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/ref_check.py --board hardware/<board> [pcb] [--nets XSPI ETH_]
  Settings from board.toml [pcb.ref_check]: nets (name prefixes), pairs { signal layer = reference layer } using
  L1..Ln (top = L1), side (mm, default 0.2), net (plane net, default GND). --nets overrides the prefixes.

PSEUDOCODE
  1. Fill zones; collect the plane net's fill per reference layer.
  2. Each track of a named net on a signal layer in pairs: step along it; a sample is covered when the centre and
     both side points are inside the fill; sum covered / uncovered length; record uncovered runs.
  3. Print per layer + the 15 longest uncovered stretches.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/ref_check.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard): same numbers on that board.
"""
import argparse, math, sys
from pathlib import Path
import pcbnew

sys.path.insert(0, str(Path(__file__).parent))


def main():
    from hwboard import load as load_board
    board, args = load_board()
    cfg = board.cfg.get("pcb", {}).get("ref_check", {})
    ap = argparse.ArgumentParser()
    ap.add_argument("pcb", nargs="?", default=str(board.pcb))
    ap.add_argument("--nets", nargs="*")
    a = ap.parse_args(args)
    pref = tuple(a.nets or cfg.get("nets", []))
    if not pref or not cfg.get("pairs"):
        sys.exit("need board.toml [pcb.ref_check] nets = [...] and pairs = { L2 = \"L1\", ... }")
    b = pcbnew.LoadBoard(a.pcb)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    gnd = b.GetNetcodeFromNetname(cfg.get("net", "GND"))
    cu = list(b.GetEnabledLayers().CuStack())
    lid = {f"L{i}": l for i, l in enumerate(cu, 1)}
    ref_of = {lid[s]: lid[r] for s, r in cfg["pairs"].items()}
    polys = {}
    for z in b.Zones():
        if z.GetNetCode() != gnd:
            continue
        for l in set(ref_of.values()):
            if z.IsOnLayer(l):
                polys.setdefault(l, []).append(z.GetFilledPolysList(l))

    def covered(l, x, y):
        p = pcbnew.VECTOR2I(int(x), int(y))
        return any(s.Contains(p) for s in polys.get(l, []))

    STEP, SIDE = pcbnew.FromMM(0.1), pcbnew.FromMM(float(cfg.get("side", 0.2)))
    tot, bad, gaps = {}, {}, []
    for t in b.GetTracks():
        if t.GetClass() != "PCB_TRACK" or not t.GetNetname().lstrip("/").startswith(pref) or t.GetLayer() not in ref_of:
            continue
        rl = ref_of[t.GetLayer()]; s, e = t.GetStart(), t.GetEnd()
        dx, dy = e.x - s.x, e.y - s.y; ln = math.hypot(dx, dy)
        if ln == 0:
            continue
        nx, ny = -dy / ln, dx / ln
        n = max(1, int(ln // STEP)); run = 0
        key = b.GetLayerName(t.GetLayer())
        for i in range(n + 1):
            x, y = s.x + dx * i / n, s.y + dy * i / n
            ok = all(covered(rl, x + nx * o, y + ny * o) for o in (-SIDE, 0, SIDE))
            tot[key] = tot.get(key, 0) + ln / n / 1e6 if i < n else tot.get(key, 0)
            if not ok:
                if i < n:
                    bad[key] = bad.get(key, 0) + ln / n / 1e6
                run += 1
            elif run:
                gaps.append((run * ln / n / 1e6, t.GetNetname(), key, pcbnew.ToMM(int(x)), pcbnew.ToMM(int(y)))); run = 0
        if run:
            gaps.append((run * ln / n / 1e6, t.GetNetname(), key, pcbnew.ToMM(int(e.x)), pcbnew.ToMM(int(e.y))))
    for k in tot:
        print(f"{k}: {tot[k]:.1f} mm of {pref} tracks, {bad.get(k, 0):.1f} mm ({100 * bad.get(k, 0) / tot[k]:.0f} %) "
              f"without solid {cfg.get('net', 'GND')} over +-{float(cfg.get('side', 0.2)):g} mm on the reference layer")
    gaps.sort(reverse=True)
    print("longest uncovered stretches (mm, net, layer, near x, y):")
    for g in gaps[:15]:
        print(f"  {g[0]:.1f}  {g[1]}  {g[2]}  ({g[3]:.2f}, {g[4]:.2f})")


if __name__ == "__main__":
    main()
