"""Picture of what fatten.py changed, one panel per copper layer, with the keep-out regions.

WHAT IT DOES
  Reads DIR/changes.json and DIR/result.kicad_pcb; draws one panel per copper layer (L1..Ln, 2 wide):
  all copper faint grey; widened power tracks green (darker = more added width); impedance narrowings orange;
  vias / tracks moved to make room for power blue; spread signal segments cyan (neighbours / vias adjusted by a spread:
  light cyan); widened signal segments purple (spread and widened: dark purple); keep-out regions (fatten.py: named
  rule areas, keepout_refs, keepout_rects) as grey hatched outlines. Writes DIR/fatten_map.png.

HOW TO RUN (board repo root, KiCad's Python)
  "C:/Program Files/KiCad/10.0/bin/python.exe" tools/fatten_map.py --board hardware/<board> [DIR]
  DIR defaults to board.toml [pcb.fatten] out.

PSEUDOCODE
  load changes + result board; keep-out regions (route_geom.keepouts); per layer: draw tracks / vias coloured by
  which change list holds their uuid, hatch the regions on that layer, label counts; paste panels; legend; save.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/fatten_map.py (2026-12-02); power-mode colours unchanged.
"""
import json, sys
from pathlib import Path
import pcbnew
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hwboard import load      # noqa: E402
import route_geom as RG       # noqa: E402

MM = pcbnew.ToMM
PX = 14                       # pixels per mm


def main():
    board, args = load()
    f = board.cfg.get("pcb", {}).get("fatten", {})
    OD = Path(args[0]) if args else board.path(f.get("out", "fatten_out"))
    log = json.loads((OD / "changes.json").read_text(encoding="utf-8"))
    b = pcbnew.LoadBoard(str(OD / "result.kicad_pcb"))
    KZ = RG.keepouts(b, f)
    bb = b.GetBoardEdgesBoundingBox()
    x0, y0, x1, y1 = MM(bb.GetLeft()) - 1, MM(bb.GetTop()) - 1, MM(bb.GetRight()) + 1, MM(bb.GetBottom()) + 1
    W, H = int((x1 - x0) * PX), int((y1 - y0) * PX)
    P = lambda x, y: ((x - x0) * PX, (y - y0) * PX)
    try:
        font = ImageFont.truetype("arial.ttf", 22)
    except OSError:
        font = ImageFont.load_default()
    widened, narrowed, moved = log["widened"], set(log["narrowed"]), log["moved"]
    spread, snb, sw = log.get("spread", {}), log.get("spread_nb", {}), log.get("swidened", {})
    panels = []
    for lid, name in RG.layer_names(b).items():
        im = Image.new("RGB", (W, H), "white"); d = ImageDraw.Draw(im)
        d.rectangle([*P(x0 + 1, y0 + 1), *P(x1 - 1, y1 - 1)], outline=(0, 0, 0), width=2)
        for lays, poly, _lab, (bx0, by0, bx1, by1) in KZ.regions:      # keep-outs: grey hatch + outline
            if lays is not None and lid not in lays:
                continue
            hatch = Image.new("RGB", (W, H), "white"); hd = ImageDraw.Draw(hatch)
            k = bx0 - (by1 - by0)
            while k < bx1:
                hd.line([P(k, by1), P(k + (by1 - by0), by0)], fill=(205, 205, 205), width=1)
                k += 0.5
            mask = Image.new("L", (W, H), 0)
            ImageDraw.Draw(mask).polygon([P(*q) for q in poly], fill=255)
            im.paste(hatch, (0, 0), mask)                               # hatch only inside the region
            d.polygon([P(*q) for q in poly], outline=(120, 120, 120))
        for t in b.GetTracks():
            u = t.m_Uuid.AsString()
            if t.GetClass() == "PCB_VIA":
                if not t.IsOnLayer(lid):
                    continue
                x, y = MM(t.GetPosition().x), MM(t.GetPosition().y); r = MM(t.GetWidth(pcbnew.F_Cu)) / 2 * PX
                col = (0, 70, 230) if u in moved else (120, 220, 235) if u in snb else (200, 200, 200)
                d.ellipse([P(x, y)[0] - r, P(x, y)[1] - r, P(x, y)[0] + r, P(x, y)[1] + r], fill=col)
                continue
            if t.GetLayer() != lid:
                continue
            w = max(1, int(MM(t.GetWidth()) * PX))
            if u in widened:
                add = widened[u][3] - widened[u][2]
                col = (0, max(60, 200 - int(add * 400)), 0)
            elif u in narrowed:
                col = (240, 130, 0)
            elif u in sw:
                col = (90, 0, 140) if u in spread else (170, 60, 220)
            elif u in spread:
                col = (0, 170, 200)
            elif u in moved:
                col = (0, 70, 230)
            elif u in snb:
                col = (120, 220, 235)
            else:
                col = (215, 215, 215)
            d.line([P(MM(t.GetStart().x), MM(t.GetStart().y)), P(MM(t.GetEnd().x), MM(t.GetEnd().y))], fill=col, width=w)
        n_w = sum(1 for v in widened.values() if v[1] == name)
        n_n = sum(1 for v in log["narrowed"].values() if v[1] == name)
        txt = f"{name}: widened {n_w}, narrowed {n_n}"
        if spread or sw:
            txt += f", spread {sum(1 for v in spread.values() if v[1] == name)}, signal widened {sum(1 for v in sw.values() if v[1] == name)}"
        d.text((8, 6), txt, fill=(0, 0, 0), font=font)
        panels.append(im)
    rows = (len(panels) + 1) // 2
    sheet = Image.new("RGB", (W * 2, H * rows + 80), "white")
    for i, im in enumerate(panels):
        sheet.paste(im, ((i % 2) * W, (i // 2) * H))
    d = ImageDraw.Draw(sheet)
    d.text((8, H * rows + 8), f"green = widened power (darker = more)   orange = narrowed to impedance width   "
           f"blue = moved for power ({len(moved)})   grey = unchanged", fill=(0, 0, 0), font=font)
    d.text((8, H * rows + 42), f"cyan = spread signal ({len(spread)}; light = neighbour / via adjusted)   purple = widened "
           f"signal ({len(sw)}; dark = also spread)   hatched = keep-out ({len(KZ)})", fill=(0, 0, 0), font=font)
    sheet.save(OD / "fatten_map.png")
    print("wrote", OD / "fatten_map.png")


if __name__ == "__main__":
    main()
