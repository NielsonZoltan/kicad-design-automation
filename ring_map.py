"""Map of a shield ring's GND stitching: where vias are, where gaps are, and where a new via fits.

WHAT IT DOES
  A shield frame (SH201) sits on a GND ring. Stitching vias tie the ring to the inner GND planes; a gap between them
  is a slot in the shield. But the ring is crossed on the inner layers by every signal leaving the MCU, so a via only
  fits where no other-net copper is near on ANY layer. This script:
    1. finds the ring from the frame footprint's pads (centre line = ring box shrunk by half the land width);
    2. tests spots every 0.25 mm along three lines (ring centre, 0.6 mm inside, 0.6 mm outside) for a 0.5 / 0.25 mm
       via: clear of every non-GND track, via, pad and zone fill by via radius + 0.125 mm (+0.05 margin);
    3. measures, along the ring, the distance to the nearest GND via (existing ones within 1.2 mm of the line);
    4. picks suggested new vias greedily from the free spots: the free spot that covers the longest stretch farther than
       --target mm from any via, until nothing more can be covered;
    5. draws a PNG (ring band, other-net copper faint, GND vias green, suggested vias blue + numbered, stretches still
       > target from a via in red) and writes a Markdown table of the suggested coordinates.

HOW TO RUN (board repo root, KiCad's Python; read-only, safe while KiCad has the board open)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/ring_map.py <board.kicad_pcb> --ref SH201 [--net GND]
      [--land 1.0] [--target 1.0] [--via 0.5 --clr 0.125] [-o DIR]
  --ref     the shield frame footprint (one made by gen_shield.py, or any footprint whose pads form the ring)
  --land    ring copper width, mm (gen_shield --land); --target: max distance along the ring to a via, mm (~1.5-2 mm
            pitch rule: target 1.0 = a via every 2 mm)
  --via / --clr  via diameter and the board's copper clearance, mm
  Output: DIR/ring_map.png, DIR/ring_vias.md (default: maps/ next to the board; keep it gitignored)

RULES / LIMITS
  # AGENT: rectangular rings only (gen_shield's frames). Zone fills are read as saved: refill + save in KiCad first.
  Holes are not checked against other-net pads' drill clearance separately (the pad hit-test covers the copper).
  Copied from Series-Infra tools/ring_map.py (2026-12-01); fix there first.
"""
import argparse, math, sys
from pathlib import Path
import pcbnew
from PIL import Image, ImageDraw, ImageFont

M = 0.05   # extra margin on the clearance, mm


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--ref", required=True)
    ap.add_argument("--net", default="GND")
    ap.add_argument("--via", type=float, default=0.5)
    ap.add_argument("--clr", type=float, default=0.125)
    ap.add_argument("--land", type=float, default=1.0)
    ap.add_argument("--target", type=float, default=1.0, help="max distance along the ring from any point to a GND via (mm)")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()
    VIA, CLR = a.via, a.clr
    a.out = a.out or str(Path(a.board).resolve().parent / "maps")
    b = pcbnew.LoadBoard(a.board); mm, F = pcbnew.ToMM, pcbnew.FromMM
    gnd = b.FindNet(a.net).GetNetCode()
    sh = next(f for f in b.GetFootprints() if f.GetReference() == a.ref)
    boxes = [p.GetBoundingBox() for p in sh.Pads()]
    h = a.land / 2
    L = min(mm(x.GetLeft()) for x in boxes) + h; T = min(mm(x.GetTop()) for x in boxes) + h
    R = max(mm(x.GetRight()) for x in boxes) - h; Bt = max(mm(x.GetBottom()) for x in boxes) - h
    W, H = R - L, Bt - T
    per = 2 * (W + H)

    def pos(s):          # arc length -> (x, y) on the centre line, clockwise from top-left
        s %= per
        if s < W: return L + s, T
        s -= W
        if s < H: return R, T + s
        s -= H
        if s < W: return R - s, Bt
        return L, Bt - (s - W)

    def arc(x, y):       # nearest centre-line point -> (arc length, distance)
        c = [(abs(y - T), min(max(x, L), R) - L) if L - 2 <= x <= R + 2 else (9e9, 0),
             (abs(x - R), W + min(max(y, T), Bt) - T) if T - 2 <= y <= Bt + 2 else (9e9, 0),
             (abs(y - Bt), W + H + R - min(max(x, L), R)) if L - 2 <= x <= R + 2 else (9e9, 0),
             (abs(x - L), 2 * W + H + Bt - min(max(y, T), Bt)) if T - 2 <= y <= Bt + 2 else (9e9, 0)]
        d, s = min(c)
        return s, d

    tracks = [t for t in b.GetTracks() if t.GetNetCode() != gnd]
    pads = [p for f in b.GetFootprints() for p in f.Pads() if p.GetNetCode() != gnd]
    zones = [z for z in b.Zones() if z.GetNetCode() != gnd and not z.GetIsRuleArea()]
    cu = list(b.GetEnabledLayers().CuStack())

    def seg_dist(px, py, ax, ay, bx, by):
        dx, dy = bx - ax, by - ay; l2 = dx * dx + dy * dy
        u = 0 if l2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / l2))
        return math.hypot(px - (ax + u * dx), py - (ay + u * dy))

    def free(x, y):
        for t in tracks:
            if t.Type() == pcbnew.PCB_VIA_T:
                if math.hypot(x - mm(t.GetPosition().x), y - mm(t.GetPosition().y)) < VIA / 2 + mm(t.GetWidth(pcbnew.F_Cu)) / 2 + CLR + M:
                    return False
            else:
                s, e = t.GetStart(), t.GetEnd()
                if seg_dist(x, y, mm(s.x), mm(s.y), mm(e.x), mm(e.y)) < VIA / 2 + mm(t.GetWidth()) / 2 + CLR + M:
                    return False
        P = pcbnew.VECTOR2I(F(x), F(y))
        if any(p.HitTest(P, F(VIA / 2 + CLR + M)) for p in pads):
            return False
        return not any(z.IsOnLayer(l) and z.HitTestFilledArea(l, P, F(VIA / 2 + CLR + M)) for z in zones for l in cu)

    # step 2: candidate spots on three lines
    gv = [(mm(t.GetPosition().x), mm(t.GetPosition().y)) for t in b.GetTracks()
          if t.Type() == pcbnew.PCB_VIA_T and t.GetNetCode() == gnd]
    spots = []
    n = int(per / 0.25)
    for i in range(n):
        x0, y0 = pos(i * 0.25)
        for off in (0.0, -0.6, 0.6):          # centre, inside, outside (normal toward the box centre is "inside")
            cx, cy = (L + R) / 2, (T + Bt) / 2
            if abs(y0 - T) < 1e-6 or abs(y0 - Bt) < 1e-6: x, y = x0, y0 + (off if y0 == T else -off)
            else: x, y = x0 + (off if x0 == L else -off), y0
            if all(math.hypot(x - vx, y - vy) >= 0.9 for vx, vy in gv) and free(x, y):
                spots.append((i * 0.25, x, y))
                break
    # step 3: existing GND vias on the ring
    on = [arc(x, y)[0] for x, y in gv if arc(x, y)[1] <= 1.2]

    def uncovered(vs):
        cov = [min([min(abs(s - v), per - abs(s - v)) for v in vs] or [9e9]) for s in [i * 0.25 for i in range(n)]]
        return [d > a.target for d in cov]

    # step 4: greedy picks
    picks, vs = [], list(on)
    while True:
        bad = uncovered(vs)
        best, gain = None, 0
        for s, x, y in spots:
            if any(math.hypot(x - px, y - py) < 0.9 for _, px, py in picks):
                continue
            g = sum(1 for i, bd in enumerate(bad) if bd and min(abs(i * 0.25 - s), per - abs(i * 0.25 - s)) <= a.target)
            if g > gain: best, gain = (s, x, y), g
        if not best: break
        picks.append(best); vs.append(best[0])
    bad = uncovered(vs)
    bad0 = uncovered(on)

    # step 5: picture
    S, pad = 30, 4
    X0, Y0, X1, Y1 = L - pad, T - pad, R + pad, Bt + pad
    img = Image.new("RGB", (int((X1 - X0) * S), int((Y1 - Y0) * S)), "white"); d = ImageDraw.Draw(img)
    px = lambda x, y: ((x - X0) * S, (y - Y0) * S)
    d.rectangle([*px(L - h, T - h), *px(R + h, Bt + h)], outline=(200, 160, 0), width=int(a.land * S))
    for t in tracks:
        if t.Type() == pcbnew.PCB_VIA_T:
            x, y = mm(t.GetPosition().x), mm(t.GetPosition().y); r = mm(t.GetWidth(pcbnew.F_Cu)) / 2 * S
            d.ellipse([px(x, y)[0] - r, px(x, y)[1] - r, px(x, y)[0] + r, px(x, y)[1] + r], fill=(190, 190, 190))
        else:
            s, e = t.GetStart(), t.GetEnd()
            d.line([px(mm(s.x), mm(s.y)), px(mm(e.x), mm(e.y))], fill=(205, 205, 225), width=max(1, int(mm(t.GetWidth()) * S)))
    for i, bd in enumerate(bad):
        if bd:
            x, y = pos(i * 0.25); d.ellipse([px(x, y)[0] - 4, px(x, y)[1] - 4, px(x, y)[0] + 4, px(x, y)[1] + 4], fill=(220, 30, 30))
    for x, y in gv:
        if X0 <= x <= X1 and Y0 <= y <= Y1:
            r = VIA / 2 * S; d.ellipse([px(x, y)[0] - r, px(x, y)[1] - r, px(x, y)[0] + r, px(x, y)[1] + r], fill=(0, 150, 0))
    try: font = ImageFont.truetype("arial.ttf", 16)
    except OSError: font = ImageFont.load_default()
    for k, (s, x, y) in enumerate(picks, 1):
        r = VIA / 2 * S; c = px(x, y)
        d.ellipse([c[0] - r, c[1] - r, c[0] + r, c[1] + r], outline=(0, 60, 220), width=3)
        d.text((c[0] + r + 2, c[1] - 8), str(k), fill=(0, 60, 220), font=font)
    d.text((8, 6), f"{a.ref} ring: green = GND vias, blue = suggested ({len(picks)}), red = > {a.target} mm from a via after them, grey/blue-grey = other-net copper", fill=(0, 0, 0), font=font)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    img.save(out / "ring_map.png")
    lines = [f"# {a.ref} ring stitching ({Path(a.board).name})", "",
             f"Ring centre line x {L:.2f}-{R:.2f}, y {T:.2f}-{Bt:.2f} mm, perimeter {per:.1f} mm. Via {VIA} mm, net {a.net}.", "",
             f"GND vias within 1.2 mm of the ring: {len(on)}. Ring length farther than {a.target} mm from a via: "
             f"{sum(bad0) * 0.25:.1f} mm before, {sum(bad) * 0.25:.1f} mm after the {len(picks)} suggested vias (the rest has no free spot: "
             "signals crossing on the inner layers).", "",
             "| # | x (mm) | y (mm) |", "|---|---|---|"]
    lines += [f"| {k} | {x:.2f} | {y:.2f} |" for k, (s, x, y) in enumerate(picks, 1)]
    (out / "ring_vias.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(on)} GND vias on the ring; {len(picks)} suggested; uncovered {sum(bad0) * 0.25:.1f} -> {sum(bad) * 0.25:.1f} mm; wrote {out / 'ring_map.png'}")


if __name__ == "__main__":
    main()
