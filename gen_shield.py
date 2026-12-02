"""Generate board-level shield footprints: the solder ring for a shield frame, and a fab-only outline for its cover.

WHAT IT DOES
  A two-piece shield is a frame (thin steel walls soldered to a copper ring on the board) plus a snap-on cover. This
  writes, into a footprint library folder (default: this repo's lib/footprints/NZ.pretty/, or --lib-dir):
    Shield_Frame_<Maker>_<MPN>_<W>x<H>mm.kicad_mod
        four overlapping copper strips (pad "1", connect it to GND) centred on the frame's wall line, with a solder-mask
        opening and NO paste, so the stencil gets no aperture (the frame is hand-soldered after reflow). Excluded from
        the position file (the pick-and-place skips it) but kept in the BOM. Courtyard = the ring band only (outer and
        inner outline), so the parts inside the frame don't flag as overlaps. F.Fab: wall outline. Optional 3D model.
    Shield_Cover_<Maker>_<MPN>_<W>x<H>mm.kicad_mod   (with --cover)
        F.Fab outline only, no pads: puts the cover on the BOM through its own symbol and shows its size on the fab
        layer. Excluded from the position file; "allow missing courtyard" (a courtyard would overlap every inner part).
        Better for a new project: put the cover on the BOM with a symbol that has no footprint and "on board" off
        (KiCad `(on_board no)`, Symbol Properties > Exclude from board). Then nothing lands on the PCB at all; keep the
        footprint only when the cover outline on F.Fab is wanted.

HOW TO RUN (from a board repo; the tool lives in the Series-Infra submodule)
  python tools/gen_shield.py --maker LeaderTech --mpn SMS-254F --size 26.264 26.264 --wall 0.254 --land 1.0 \
      [--cover SMS-254C 26.87 26.87] [--model LeaderTech_SMS-254F.step --model-z 2.489]
  --size     frame outer dimensions, mm (datasheet)
  --wall     wall (sheet) thickness, mm
  --land     copper ring width, mm, centred on the wall's centre line
  --model    a STEP file name, written as <--model-path><model> in the footprint's (model ...) line;
             --model-z lifts it (mm) when the vendor model's origin is on its top face
  --model-path  folder prefix for --model, as KiCad should resolve it (default SERIESM_MODEL_PATH, the Series-M series layout
             ${KIPRJMOD}/../../infra/lib/3dmodels/; another project passes e.g. "${KIPRJMOD}/3dmodels/")
  --lib-dir  output .pretty folder (default SERIESM_LIB_DIR = this repo's lib/footprints/NZ.pretty; --out is the same)

  Any KiCad project:
  python gen_shield.py --maker ACME --mpn F-100 --size 20 20 --wall 0.2 --land 1.0 --lib-dir my.pretty       --model ACME_F-100.step --model-path '${KIPRJMOD}/3dmodels/'

PSEUDOCODE
  1. Wall centre line = outer size - wall thickness. Ring = that rectangle +- land / 2.
  2. Four SMD rect pads "1" (top, bottom, left, right), overlapping at the corners; layers F.Cu + F.Mask only.
  3. Courtyard: ring outer + 0.25 mm and ring inner - 0.25 mm. Fab: wall outer and inner outline. Silk: corner marks.
  4. Write the frame footprint; with --cover write the cover outline footprint.

RULES / LIMITS
  Land width: use the maker's recommended footprint when the part drawing gives one; else ~wall + 0.35 mm each side
  (Suggested, not verified). GND stitching vias around the ring are a layout step (every 1.5-2 mm), not in the footprint.
  # AGENT: rectangular frames only; notched / L-shaped frames need custom pads.
  Still Board-M-specific: only the two defaults below (SERIESM_LIB_DIR, SERIESM_MODEL_PATH); everything else is generic.
"""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# AGENT: Series-M series defaults (Series-Infra layout: library in lib/footprints/NZ.pretty, 3D models in lib/3dmodels/
# reached from a board project at <repo>/hardware/<board>/ through the infra/ submodule). Override with --lib-dir and
# --model-path in any other project.
SERIESM_LIB_DIR = ROOT / "lib" / "footprints" / "NZ.pretty"
SERIESM_MODEL_PATH = "${KIPRJMOD}/../../infra/lib/3dmodels/"
FP_DIR = SERIESM_LIB_DIR                               # old names, kept for anything importing them
MODEL_PATH = SERIESM_MODEL_PATH
FONT = "(effects (font (size 1 1) (thickness 0.15)))"


def rect_lines(x0, y0, x1, y1, layer, width):
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return [f'  (fp_line (start {a[0]:.4f} {a[1]:.4f}) (end {b[0]:.4f} {b[1]:.4f}) (stroke (width {width}) (type solid)) (layer "{layer}"))'
            for a, b in zip(pts, pts[1:])]


def frame(maker, mpn, w, h, wall, land, model=None, model_z=0.0, model_path=SERIESM_MODEL_PATH):
    name = f"Shield_Frame_{maker}_{mpn}_{w:.2f}x{h:.2f}mm"
    cw, ch = w - wall, h - wall                     # step 1: wall centre line
    out = [f'(footprint "{name}" (version 20240108) (generator "gen_shield")',
           '  (layer "F.Cu")',
           f'  (descr "{maker} {mpn} shield frame {w} x {h} mm, wall {wall} mm; ring {land} mm, mask open, no paste (hand-soldered). gen_shield.py")',
           '  (tags "shield frame can EMI")',
           '  (attr smd exclude_from_pos_files)',
           f'  (fp_text reference "REF**" (at 0 {-h / 2 - 1.5:.3f}) (layer "F.SilkS") {FONT})',
           f'  (fp_text value "{mpn}" (at 0 {h / 2 + 1.5:.3f}) (layer "F.Fab") {FONT})']
    # step 2: four strips, overlapping at the corners (same pad number = one net)
    L = land
    for x, y, sx, sy in [(0, -ch / 2, cw + L, L), (0, ch / 2, cw + L, L), (-cw / 2, 0, L, ch + L), (cw / 2, 0, L, ch + L)]:
        out.append(f'  (pad "1" smd rect (at {x:.4f} {y:.4f}) (size {sx:.4f} {sy:.4f}) (layers "F.Cu" "F.Mask"))')
    # step 3: courtyard band, fab wall outline, silk corners
    ox, oy, ix, iy = (cw + L) / 2 + 0.25, (ch + L) / 2 + 0.25, (cw - L) / 2 - 0.25, (ch - L) / 2 - 0.25
    out += rect_lines(-ox, -oy, ox, oy, "F.CrtYd", 0.05) + rect_lines(-ix, -iy, ix, iy, "F.CrtYd", 0.05)
    out += rect_lines(-w / 2, -h / 2, w / 2, h / 2, "F.Fab", 0.1) + rect_lines(-cw / 2 + wall / 2, -ch / 2 + wall / 2, cw / 2 - wall / 2, ch / 2 - wall / 2, "F.Fab", 0.1)
    s, k = (cw + L) / 2 + 0.3, 1.5
    for sx_, sy_ in [(-1, -1), (1, -1), (1, 1), (-1, 1)]:
        cx, cy = sx_ * s, sy_ * ((ch + L) / 2 + 0.3)
        out.append(f'  (fp_line (start {cx:.4f} {cy:.4f}) (end {cx - sx_ * k:.4f} {cy:.4f}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
        out.append(f'  (fp_line (start {cx:.4f} {cy:.4f}) (end {cx:.4f} {cy - sy_ * k:.4f}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    if model:
        out.append(f'  (model "{model_path}{model}" (offset (xyz 0 0 {model_z})) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))')
    out.append(")")
    return name, "\n".join(out) + "\n"


def cover(maker, mpn, w, h):
    name = f"Shield_Cover_{maker}_{mpn}_{w:.2f}x{h:.2f}mm"
    out = [f'(footprint "{name}" (version 20240108) (generator "gen_shield")',
           '  (layer "F.Cu")',
           f'  (descr "{maker} {mpn} shield cover {w} x {h} mm: BOM line and fab outline only, no copper. gen_shield.py")',
           '  (tags "shield cover can EMI")',
           '  (attr exclude_from_pos_files allow_missing_courtyard)',
           f'  (fp_text reference "REF**" (at 0 {-h / 2 - 2.8:.3f}) (layer "F.Fab") {FONT})',
           f'  (fp_text value "{mpn}" (at 0 {h / 2 + 2.8:.3f}) (layer "F.Fab") {FONT})']
    out += rect_lines(-w / 2, -h / 2, w / 2, h / 2, "F.Fab", 0.1)
    out.append(")")
    return name, "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--maker", required=True)
    ap.add_argument("--mpn", required=True)
    ap.add_argument("--size", nargs=2, type=float, required=True)
    ap.add_argument("--wall", type=float, required=True)
    ap.add_argument("--land", type=float, required=True)
    ap.add_argument("--cover", nargs=3, metavar=("MPN", "W", "H"))
    ap.add_argument("--model")
    ap.add_argument("--model-z", type=float, default=0.0)
    ap.add_argument("--model-path", default=SERIESM_MODEL_PATH,
                    help="prefix written before --model in the (model ...) path (default: Series-M series layout)")
    ap.add_argument("--lib-dir", "--out", dest="out", type=Path, default=SERIESM_LIB_DIR,
                    help="output .pretty folder (default: Series-Infra NZ.pretty)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    jobs = [frame(a.maker, a.mpn, *a.size, a.wall, a.land, a.model, a.model_z, a.model_path)]
    if a.cover:
        jobs.append(cover(a.maker, a.cover[0], float(a.cover[1]), float(a.cover[2])))
    for name, text in jobs:
        (a.out / f"{name}.kicad_mod").write_text(text, encoding="utf-8", newline="\n")
        print("wrote", (a.out / f"{name}.kicad_mod").relative_to(ROOT) if a.out == SERIESM_LIB_DIR else a.out / f"{name}.kicad_mod")


if __name__ == "__main__":
    main()
