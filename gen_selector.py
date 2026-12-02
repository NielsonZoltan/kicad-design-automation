"""Generate an L-shaped 0 Ohm selector footprint: one chip resistor bridges common -> A or common -> B, never both.

WHAT IT DOES
  A signal that must go to one of two places (e.g. JTAG to a debug header OR to the edge pads, Board-M-STM32N6 MN-49) must
  not split into a T: the unused branch would be a stub. Two separate 0 Ohm resistors work but allow fitting both by
  mistake. This footprint enforces one-or-the-other: three pads in an L,
      pad 2 = common (square, at the corner), pad 1 = option A (to the right), pad 3 = option B (below),
  sized for one chip resistor. Placed horizontally it joins 2-1, rotated 90 degrees it joins 2-3. The two positions
  share pad 2 and overlap, so only one part fits. The unused branch is left with only its own pad: no stub.
  Origin = centre of option A, rotation 0 = option A, so the position file places the default (A); option B is a
  by-hand rotate and re-solder. Use with KiCad's Jumper:Jumper_3_Bridged12 symbol (pin 2 = common; drawn 1-2 bridged).

HOW TO RUN (from a board repo; the tool lives in the Series-Infra submodule)
  python tools/gen_selector.py [--size 0402] [--lib-dir <folder.pretty>]
  -> <lib-dir>/Select_L_0R_<size>.kicad_mod   (default lib-dir SERIESM_LIB_DIR = this repo's lib/footprints/NZ.pretty;
     --out is the same option). Any KiCad project: python gen_selector.py --size 0603 --lib-dir my.pretty

PSEUDOCODE
  1. Chip land from the size table (pad length along the part, pad width across, centre pitch) = KiCad's standard
     R_<size> land, so the paste / pad sizes match the rest of the board.
  2. Common pad: square (width x width) at (0, 0) shifted so option A's centre is the origin; pad A at +pitch along x;
     pad B at +pitch along y from the common pad.
  3. Paste on all three (the PnP places A; for B the resistor is moved by hand, the paste on pad 3 is harmless:
     no part, no bridge, it just leaves a small solder bump).
     # QOL: a variant without paste on pad 3 if that bump matters.
  Still Board-M-specific: only the default output folder (SERIESM_LIB_DIR); the footprint itself is generic.
  4. Courtyard around both positions; F.Fab outlines of both positions (A solid, B dashed); silk "A" / "B" marks.
"""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# AGENT: Series-M series default output library (Series-Infra lib/footprints/NZ.pretty); --lib-dir in any other project
SERIESM_LIB_DIR = ROOT / "lib" / "footprints" / "NZ.pretty"
FP_DIR = SERIESM_LIB_DIR                               # old name, kept for anything importing it
# size: (pad length along the part, pad width across, pad centre pitch, body L, body W) mm; KiCad R_0402 / R_0603 lands
SIZES = {"0402": (0.54, 0.64, 1.02, 1.0, 0.5), "0603": (0.8, 0.95, 1.65, 1.6, 0.8)}
FONT = "(effects (font (size 0.5 0.5) (thickness 0.08)))"


def build(size):
    pl, pw, pitch, bl, bw = SIZES[size]
    name = f"Select_L_0R_{size}"
    cx, cy = -pitch / 2, 0.0          # common pad centre (origin = centre of option A)
    ax, ay = pitch / 2, 0.0           # option A
    bx, by = cx, pitch                # option B (below the common pad)
    out = [f'(footprint "{name}" (version 20240108) (generator "gen_selector")',
           '  (layer "F.Cu")',
           f'  (descr "L-shaped {size} 0 Ohm selector: one resistor joins pad 2 (common) to pad 1 (A, rotation 0) or pad 3 (B, rotated 90). gen_selector.py")',
           '  (tags "jumper selector 0R option")',
           '  (attr smd)',
           f'  (fp_text reference "REF**" (at 0 -1.0) (layer "F.SilkS") {FONT})',
           f'  (fp_text value "{name}" (at 0 {pitch + 1.0:.3f}) (layer "F.Fab") {FONT})',
           f'  (pad "2" smd rect (at {cx:.4f} {cy:.4f}) (size {pw:.4f} {pw:.4f}) (layers "F.Cu" "F.Paste" "F.Mask"))',
           f'  (pad "1" smd roundrect (at {ax:.4f} {ay:.4f}) (size {pl:.4f} {pw:.4f}) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))',
           f'  (pad "3" smd roundrect (at {bx:.4f} {by:.4f}) (size {pw:.4f} {pl:.4f}) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))']
    def rect(x0, y0, x1, y1, layer, w, dash=False):
        t = "dash" if dash else "solid"
        return f'  (fp_rect (start {x0:.4f} {y0:.4f}) (end {x1:.4f} {y1:.4f}) (stroke (width {w}) (type {t})) (fill none) (layer "{layer}"))'
    out.append(rect(-bl / 2, -bw / 2, bl / 2, bw / 2, "F.Fab", 0.1))                                  # option A body
    out.append(rect(cx - bw / 2, cy + pitch / 2 - bl / 2, cx + bw / 2, cy + pitch / 2 + bl / 2, "F.Fab", 0.1, True))  # option B body
    m = 0.25
    x0, x1 = cx - pw / 2 - m, ax + pl / 2 + m
    y0, y1 = -pw / 2 - m, by + pl / 2 + m
    out.append(f'  (fp_poly (pts (xy {x0:.4f} {y0:.4f}) (xy {x1:.4f} {y0:.4f}) (xy {x1:.4f} {pw / 2 + m:.4f}) (xy {cx + pw / 2 + m:.4f} {pw / 2 + m:.4f}) '
               f'(xy {cx + pw / 2 + m:.4f} {y1:.4f}) (xy {x0:.4f} {y1:.4f})) (stroke (width 0.05) (type solid)) (fill none) (layer "F.CrtYd"))')
    out.append(f'  (fp_text user "A" (at {ax + pl / 2 + 0.45:.3f} 0) (layer "F.SilkS") {FONT})')
    out.append(f'  (fp_text user "B" (at {bx:.3f} {by + pl / 2 + 0.45:.3f}) (layer "F.SilkS") {FONT})')
    out.append(")")
    return name, "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--size", default="0402", choices=sorted(SIZES))
    ap.add_argument("--lib-dir", "--out", dest="out", type=Path, default=SERIESM_LIB_DIR,
                    help="output .pretty folder (default: Series-Infra NZ.pretty)")
    a = ap.parse_args()
    name, text = build(a.size)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"{name}.kicad_mod").write_text(text, encoding="utf-8", newline="\n")
    print("wrote", a.out / f"{name}.kicad_mod")


if __name__ == "__main__":
    main()
