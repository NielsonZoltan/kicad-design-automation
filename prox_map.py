"""Picture of the proximity hits (proximity_check.py rules from board.toml [pcb.proximity]) per copper layer. Read-only.

WHAT IT DOES
  proximity_check.py lists line pairs that run too close (victim / aggressor, rule, coupled length, gap) as a table.
  This draws them: for every hit, the stretch of the VICTIM line that is inside the rule's gap is painted in the
  rule's colour on the victim's layer, and the hit's number sits at its closest point. Same scale, orientation
  (KiCad top view) and 2-wide layout as weak_map.py, so the two pictures line up and sit beside KiCad.

HOW TO RUN (board repo root, KiCad's Python; read-only, safe while KiCad has the board open)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/prox_map.py --board hardware/<board> [pcb] [-o out_dir]
  Default pcb: the board's .kicad_pcb. Default out_dir: maps/ next to it. Writes prox_map.png + prox_hits.md.

PSEUDOCODE
  1. Load the board, run every proximity rule (proximity_check.RULES); each hit carries its coupled sample points.
  2. Per copper layer L1..Ln: draw the board outline, all copper on that layer in light grey (tracks, vias, pads).
  3. Number the hits (longest coupling first, as in the report). For each hit: paint its victim samples on their
     layer in the rule colour, and put the number at the closest point on the victim's layer.
     A hit lives on its "home" layer (where most of its coupled samples are); via samples are drawn there too.
  4. Paste the panels 2 wide, legend underneath; write prox_hits.md (number, rule, victim, aggressor,
     coupled mm, gap mm, x/y, layers) so a number on the picture can be looked up.

COLOURS: by rule order in board.toml: red, magenta, orange, gold, blue, cyan, purple, green, then repeats darker.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/prox_map.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard): same picture on that board.
"""
import argparse, sys
from pathlib import Path
import pcbnew
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
import proximity_check as PX  # noqa: E402
import pcb_grid as GS         # noqa: E402  (grid = same board bounds and origin as weak_map.py)

# Improvement points (pick up when they get in your way):
# QOL: --rules P5,P6 filter and --min-coupled to declutter; a per-rule picture option.
# TODO: also draw the aggressor's stretch (today only the victim side is painted; the aggressor is the grey line next to it).

MM = pcbnew.ToMM
PXMM = 12   # pixels per mm, same as weak_map.py
PALETTE = [(220, 30, 30), (210, 0, 180), (255, 140, 0), (215, 170, 0), (30, 90, 230), (0, 170, 200), (130, 60, 200), (20, 160, 60)]
BG, BOARD_C, CU = (255, 255, 255), (248, 248, 245), (200, 200, 205)


def main():
    from hwboard import load as load_board
    board, args = load_board()
    ap = argparse.ArgumentParser(); ap.add_argument("board", nargs="?", default=str(board.pcb)); ap.add_argument("-o", "--out")
    a = ap.parse_args(args)
    out = Path(a.out) if a.out else Path(a.board).parent / "maps"
    PX.setup(board)
    RULE_COL = {r[0]: tuple(int(c * (0.7 if i >= len(PALETTE) else 1)) for c in PALETTE[i % len(PALETTE)]) for i, r in enumerate(PX.RULES)}
    out.mkdir(parents=True, exist_ok=True)

    # Step 1: hits (with their coupled sample points)
    caps, bga = PX.load(a.board)
    LAYERS = list(PX.ORDER)
    hits = []
    for r in PX.RULES:
        for h in PX.run_rule(r, caps, bga):
            h["rule"] = r[0]; hits.append(h)
    hits.sort(key=lambda h: (-h["coupled"], h["gap"]))

    b = pcbnew.LoadBoard(a.board); grid = GS.Grid(b)
    l, t, r_, bt = grid.edge
    def P(x, y): return ((x - grid.x0) * PXMM, (y - grid.y0) * PXMM)
    W, H = int((grid.x1 - grid.x0) * PXMM), int((grid.y1 - grid.y0) * PXMM)
    font = ImageFont.load_default(size=15); big = ImageFont.load_default(size=22)

    # Step 2: one panel per layer with that layer's copper in grey
    panels = {}
    for name in LAYERS:
        im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
        d.rectangle([P(l, t), P(r_, bt)], fill=BOARD_C, outline=(0, 0, 0), width=2)
        for n, lay, x1, y1, x2, y2, rad, kind, ref in caps:
            if lay not in (name, "*"): continue
            if kind == "pad" or x1 == x2 and y1 == y2:
                (cx1, cy1), (cx2, cy2) = P(x1, y1), P(x2, y2); rr = rad * PXMM
                d.line([cx1, cy1, cx2, cy2], fill=CU, width=max(1, int(2 * rr)))
                d.ellipse([cx1 - rr, cy1 - rr, cx1 + rr, cy1 + rr], fill=CU); d.ellipse([cx2 - rr, cy2 - rr, cx2 + rr, cy2 + rr], fill=CU)
            else:
                d.line([*P(x1, y1), *P(x2, y2)], fill=CU, width=max(1, int(2 * rad * PXMM)))
        panels[name] = (im, d)

    # Step 3: paint each hit's victim stretch in its rule colour, number at the closest point
    labels = []
    for k, h in enumerate(hits, 1):
        col = RULE_COL[h["rule"]]
        # the hit's home layer = the layer holding most of its coupled samples (via samples '*' only if nothing else)
        count = {}
        for x, y, lay in h["pts"]:
            if lay in panels: count[lay] = count.get(lay, 0) + 1
        home = max(count, key=count.get) if count else (h["layers"].split("/")[0].strip() if h["layers"] else "L1")
        if home not in panels: home = "L1"
        for x, y, lay in h["pts"]:
            name = lay if lay in panels else home          # via samples go on the home layer only
            cx, cy = P(x, y); panels[name][1].ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=col)
        # number next to the coupled sample closest to the reported closest point, on the home layer
        on_home = [(x, y) for x, y, lay in h["pts"] if lay == home] or [tuple(h["at"])]
        ax, ay = h["at"]; lx, ly = min(on_home, key=lambda q: (q[0] - ax) ** 2 + (q[1] - ay) ** 2)
        labels.append((home, k, (lx, ly), col))
    for name, k, (x, y), col in labels:   # numbers last, on top of everything
        cx, cy = P(x, y)
        panels[name][1].text((cx + 6, cy - 6), str(k), fill=(255, 255, 255), font=font, anchor="lm", stroke_width=3, stroke_fill=col)
    for name in LAYERS:
        n = sum(1 for lab in labels if lab[0] == name)
        panels[name][1].text((8, 6), f"{name}  {n} hit{'s' if n != 1 else ''}", fill=(0, 0, 0), font=big)

    # Step 4: 2 wide x 3 high sheet + legend, and the lookup table
    nrow = (len(LAYERS) + 1) // 2
    sheet = Image.new("RGB", (W * 2, H * nrow + 70), BG)
    for i, name in enumerate(LAYERS):
        sheet.paste(panels[name][0], ((i % 2) * W, (i // 2) * H))
    d = ImageDraw.Draw(sheet); x = 8
    for rid, col in RULE_COL.items():
        d.rectangle([x, H * nrow + 12, x + 18, H * nrow + 30], fill=col); d.text((x + 24, H * nrow + 21), rid, fill=(0, 0, 0), font=big, anchor="lm"); x += 80
    d.text((8, H * nrow + 44), f"{len(hits)} hits. Coloured = the victim line's stretch inside the rule gap; number at its closest point. "
           "Grey = other copper on the layer.", fill=(0, 0, 0), font=font)
    sheet.save(out / "prox_map.png")
    titles = {r[0]: r[1] for r in PX.RULES}
    md = [f"# Proximity hits: {Path(a.board).name}", "", "Numbers match `prox_map.png`. Longest coupling first.", "",
          "| # | Rule | Victim | Aggressor | Coupled mm | Gap mm | At (x, y) | Layers (victim/aggr) |", "|---|---|---|---|---|---|---|---|"]
    md += [f"| {k} | {h['rule']} {titles[h['rule']]} | {h['victim']} | {h['aggressor']} | {h['coupled']} | {h['gap']} | "
           f"{h['at'][0]}, {h['at'][1]} | {h['layers']} |" for k, h in enumerate(hits, 1)]
    (out / "prox_hits.md").write_text("\n".join(md), encoding="utf-8")
    print(f"{len(hits)} hits; wrote {out / 'prox_map.png'}")


if __name__ == "__main__":
    main()
