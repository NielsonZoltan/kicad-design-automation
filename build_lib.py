"""Build the project's symbol/footprint library (<lib>/symbols/<lib_name>.kicad_sym, <lib>/footprints/<lib_name>.pretty)
from the raw vendor downloads (Ultra Librarian, SnapMagic) in <lib>/vendor/.

The pattern: vendor files are input, not truth. They stay in lib/vendor exactly as downloaded; every fix (pin electrical
types and names, paste on an exposed pad, loose pad copper folded into the pad, solid zone connection, 3D model) is made
here, in the tables below, each with its reason and source. After a fresh download, rerun and the fixes come back. Never
edit the output library by hand: fix the table and rebuild.

    python tools/build_lib.py --board hardware/<BOARD>

board.toml [paths]: lib (library folder, default <repo>/lib), lib_name (nickname, default PROJ; also the sym-lib-table
and fp-lib-table name). Hand-made footprints may live in <lib_name>.pretty directly; this script only (re)writes the files
it builds, and rewrites the whole .kicad_sym.

Table entries below are EXAMPLES from the Series-M series (2026-10/11), left as comments to copy from. Replace them with the
project's parts.

Generalized from Series-Infra tools/build_nz_lib.py (cf05a56): paths and the library name come from board.toml, the 3D model
path is computed from the project folder to the library, and the Series-M part tables became commented examples.
"""
import csv, os, re
from pathlib import Path
from hwboard import load

board, _ = load()
VENDOR = board.lib / "vendor"
SYM_OUT = board.lib_sym
FP_OUT = board.lib_pretty
LIB = board.lib_name
# 3D models are copied to <lib>/3dmodels/ and referenced relative to the KiCad project folder, so the repo can move.
MODEL_PATH = "${KIPRJMOD}/" + os.path.relpath(board.lib / "3dmodels", board.project).replace("\\", "/") + "/"

# =============================================== PART TABLES ===============================================
# Every entry says why. Cite the datasheet (document number, section) for every pin or land-pattern fix.

# Footprints: (vendor folder, vendor footprint file stem, library name, add paste to these pads)
FOOTPRINTS = [
    # EXAMPLE (Board-M-F28386D MCU). Nominal density is closest to TI's PTP0176F example land pattern (1.45 x 0.3 mm pads,
    # 8.07 x 7.33 mm EP). Vendor EPAD has no F.Paste layer; TI specifies an 8.07 x 7.33 mm stencil opening at 0.125 mm.
    # ("ul_F28386DPTPS", "LQFP_6DPTPS_TEX", "TI_PTP0176F_HLQFP-176_24x24mm_P0.5mm_EP8.07x7.33mm", ["EPAD"]),
    # EXAMPLE (SnapMagic download: file at the folder root, pads numbered "01".."20"; license: no redistribution).
    # ("snap_FTR-110-51-L-D-06", "SAMTEC_FTR-110-51-L-D-06", "Samtec_FTR-110-51-L-D-06_2x10_P1.27x2.54mm_SMD_Pin6Removed", []),
    # EXAMPLE (TI DSE0006A WSON-6, used by two supervisors with different pinouts: one footprint, two symbols).
    # ("ul_TPS389001DSER", "DSE0006A", "TI_DSE0006A_WSON-6_1.5x1.5mm_P0.5mm", []),
]

# 3D models: library footprint -> (vendor folder, STEP file). The STEP is copied to <lib>/3dmodels/.
MODELS = {
    # EXAMPLE: "TI_DSE0006A_WSON-6_1.5x1.5mm_P0.5mm": ("ul_TPS3703A6330DSER", "DSE0006A.stp"),
}

# Pads joined to copper pours solid (no thermal spokes): exposed pads that carry heat into the GND pour.
SOLID_ZONE = {
    # EXAMPLE (Board-M-F28386D rev 1 had this hand-edited into the output footprint; it belongs here):
    # "TI_PTP0176F_HLQFP-176_24x24mm_P0.5mm_EP8.07x7.33mm": ["EPAD"],
}

# Pads whose land pattern the vendor drew as a rect pad plus loose fp_poly copper (no net, so DRC reports a short and a
# mask bridge on every placed part). The F.Cu polygon becomes part of the pad (custom shape, rect anchor); the matching
# F.Mask / F.Paste polygons are dropped because the pad now carries them.
PAD_TABS = {
    # EXAMPLE (DSE0006A: pin 1's chamfered tab, TI land pattern; found at the first placement, 2026-11-10):
    # "TI_DSE0006A_WSON-6_1.5x1.5mm_P0.5mm": "1",
}

# Symbols: (source folder, vendor symbol name, library symbol name, footprint folder, pin edits)
# pin edits: {number: (new_type or None, new_name or None)}. The footprint folder must be in FOOTPRINTS.
PARTS = [
    # EXAMPLE (Board-M-F28386D MCU):
    # ("ul_F28386DPTPS", "F28386DPTPS", "F28386DPTPS", "ul_F28386DPTPS", {
    #     # Vendor typed the grounds power_out: two power outputs on one net is an ERC error.
    #     "34": ("power_in", None), "52": ("power_in", None),
    #     # VSSOSC must NOT join board ground with an external crystal (SPRSP14E Table 6-4): local reference, passive.
    #     "122": ("passive", None),
    #     # Exposed pad is VSS (SPRSP14E pin 177); give it the name so it joins GND.
    #     "EPAD": ("power_in", "VSS"),
    #     # Reference inputs driven by an op-amp buffer, not a supply: input, not power_in (else ERC wants a power output).
    #     "35": ("input", None), "37": ("input", None),
    # }),
    # EXAMPLE (vendor pins checked against the datasheet, no change needed: say so):
    # ("ul_TPS389001DSER", "TPS389001DSER", "TPS389001DSER", "ul_TPS389001DSER", {}),
]

# Hand-made symbols for parts with no vendor download (simple box symbols).
# (name, value, footprint, datasheet, [(number, name, type, side)])  side: L, R or B (bottom)
HANDMADE = [
    # EXAMPLE: TPS7A26 datasheet SBVS290B, Section 5: DRV package, fixed-voltage pinout.
    # ("TPS7A26_Fixed_DRV", "TPS7A2633DRV", "Package_SON:WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm",
    #  "https://www.ti.com/lit/gpn/tps7a26",
    #  [("6", "IN", "power_in", "L"), ("4", "EN", "input", "L"),
    #   ("1", "OUT", "power_out", "R"), ("3", "PG", "open_collector", "R"), ("2", "NC", "no_connect", "R"),
    #   ("5", "GND", "power_in", "B"), ("7", "EP", "passive", "B")]),
    # EXAMPLE: a footprint from this library: f"{LIB}:TI_DSE0006A_WSON-6_1.5x1.5mm_P0.5mm"
]

# Main-IC symbols generated from a datasheet pin list, for parts whose vendor symbol is wrong or missing.
# CSV columns: pin, name, type (I, O, I/O, power, ground, NC), group.
# (name, value, footprint, datasheet, pin list CSV, [(unit title, [groups])])
PINLIST = [
    # EXAMPLE (Board-M-TMS570LS3137): pin list from SPNS162C Tables 4-1..4-20. Generated rather than taken from the vendor
    # download: its pin numbers and names were right, but it typed every signal bidirectional, so ERC would see nothing.
    # ("TMS5703137DPGEQQ1", "TMS5703137DPGEQQ1", f"{LIB}:TI_PGE0144A_LQFP-144_20x20mm_P0.5mm",
    #  "https://www.ti.com/lit/ds/symlink/tms570ls3137.pdf",
    #  board.lib / "mcu" / "tms570ls3137" / "TMS570LS3137_PGE144_pinlist_SPNS162.csv",
    #  [("Power, clock, reset, debug", ["CORE", "IO", "FLASH_PUMP", "ADC_SUPPLY", "ADC_REF", "GND", "OSC", "RESET",
    #                                   "ERROR", "JTAG", "TEST", "FLTP"]),
    #   ("Signals", ["GPIO_IO", "ADC"])]),
]
# PINLIST electrical type by group, then by the CSV type column (CSV_TYPE below). Pin-specific overrides by name.
GROUP_TYPE = {
    # EXAMPLE: "CORE": "power_in", "IO": "power_in", "GND": "power_in", "ADC": "input", "FLTP": "no_connect",
    #          "ADC_REF": "input",   # reference driven by a passive link or a buffer, not a supply
}
NAME_TYPE = {
    # EXAMPLE: "nRST": "bidirectional", "nERROR": "output",
}


def datasheet_for(dst):
    """Datasheet URL for a renamed vendor symbol (dst != vendor name), or None to keep the vendor's."""
    # AGENT: TI-only rule (orderable suffix stripped, ti.com/lit/gpn link). Return None or extend for other vendors.
    return f'https://www.ti.com/lit/gpn/{re.sub(r"(DR|DWVR|DENR|PWR|DBVR)$", "", dst).lower()}'
# ============================================= END PART TABLES =============================================

FP = {lib_folder: name for lib_folder, _, name, _ in FOOTPRINTS}
CSV_TYPE = {"I": "input", "O": "output", "I/O": "bidirectional"}


def handmade_symbol(name, value, footprint, datasheet, pins):
    font = "(effects (font (size 1.27 1.27)))"
    hidden = "(effects (font (size 1.27 1.27)) hide)"
    rows = max(sum(1 for p in pins if p[3] == s) for s in "LR")
    top = 2.54 * ((rows + 1) // 2) + 2.54
    bottom = -2.54 * (rows // 2) - 2.54
    width = 10.16
    out = [f'  (symbol "{name}" (in_bom yes) (on_board yes)',
           f'    (property "Reference" "U" (at 0 {top + 1.27:.2f} 0) {font})',
           f'    (property "Value" "{value}" (at 0 {bottom - 6.35:.2f} 0) {font})',
           f'    (property "Footprint" "{footprint}" (at 0 0 0) {hidden})',
           f'    (property "Datasheet" "{datasheet}" (at 0 0 0) {hidden})',
           f'    (property "ki_keywords" "{value}" (at 0 0 0) {hidden})',
           f'    (symbol "{name}_0_1" (rectangle (start {-width:.2f} {top:.2f}) (end {width:.2f} {bottom:.2f}) '
           f'(stroke (width 0.254) (type default)) (fill (type background))))',
           f'    (symbol "{name}_1_1"']
    counters = {"L": 0, "R": 0, "B": 0}
    nb = sum(1 for p in pins if p[3] == "B")
    for number, pname, ptype, side in pins:
        i = counters[side]
        counters[side] += 1
        if side == "L":
            at = f"{-width - 2.54:.2f} {top - 2.54 * (i + 1):.2f} 0"
        elif side == "R":
            at = f"{width + 2.54:.2f} {top - 2.54 * (i + 1):.2f} 180"
        else:
            at = f"{(i - (nb - 1) / 2) * 2.54:.2f} {bottom - 2.54:.2f} 90"
        out.append(f'      (pin {ptype} line (at {at}) (length 2.54) (name "{pname}" {font}) (number "{number}" {font}))')
    out += ["    )", "  )"]
    return "\n".join(out) + "\n"


PIN_RE = re.compile(
    r'\(pin (\w+) (\w+)( [^\n]*\n\s*)\(name "([^"]*)"([^\n]*\n\s*)\(number "([^"]*)"')


def vendor_symbol(folder, name):
    text = next((VENDOR / folder / "KiCADv6").glob("*.kicad_sym")).read_text(encoding="utf-8")
    start = text.index(f'  (symbol "{name}"')
    end = text.rstrip().rindex(")")  # closing paren of kicad_symbol_lib
    return text[start:end].rstrip() + "\n"


def set_prop(block, prop, value):
    return re.sub(rf'(\(property "{prop}" )"[^"]*"', rf'\1"{value}"', block, count=1)


def build_symbol(folder, src, dst, fp_folder, edits):
    block = vendor_symbol(folder, src)
    block = block.replace(f'"{src}"', f'"{dst}"').replace(f'"{src}_', f'"{dst}_')
    fp = FP[fp_folder]
    block = set_prop(block, "Value", dst)
    block = set_prop(block, "Footprint", f"{LIB}:{fp}")
    block = set_prop(block, "ki_keywords", dst)
    block = set_prop(block, "ki_fp_filters", fp)
    url = datasheet_for(dst) if dst != src else None
    if url:
        block = re.sub(r'(\(property "Datasheet" )"[^"]*"', rf'\1"{url}"', block, count=1)
    done = set()

    def fix(m):
        etype, shape, mid, name, mid2, num = m.groups()
        if num in edits:
            new_type, new_name = edits[num]
            etype = new_type or etype
            name = new_name or name
            done.add(num)
        return f'(pin {etype} {shape}{mid}(name "{name}"{mid2}(number "{num}"'

    block = PIN_RE.sub(fix, block)
    missing = set(edits) - done
    assert not missing, f"{dst}: pins not found {missing}"
    return block


def merge_pad_tab(text, pad, name):
    """PAD_TABS: fold the F.Cu fp_poly touching `pad` into the pad (custom shape); drop its F.Mask/F.Paste twins."""
    m = re.search(rf'\(pad "{pad}" smd rect \(at ([-\d.]+) ([-\d.]+)\) \(size ([\d.]+) ([\d.]+)\) (\(layers [^)]*\))\)', text)
    assert m, f"{name}: pad {pad} not found as an smd rect"
    px, py, w, h = (float(v) for v in m.groups()[:4])
    polys = list(re.finditer(r'\n  \(fp_poly \(pts(.*?)\) \(layer "(F\.Cu|F\.Mask|F\.Paste)"\) \(width 0\) \(fill solid\)\)', text, re.S))
    near = lambda pts: any(abs(x - px) <= w / 2 + 0.1 and abs(y - py) <= h / 2 + 0.1 for x, y in pts)
    tab, drop = None, []
    for p in polys:
        pts = [(float(x), float(y)) for x, y in re.findall(r"\(xy ([-\d.]+) ([-\d.]+)\)", p.group(1))]
        if near(pts):
            drop.append(p.group(0))
            if p.group(2) == "F.Cu":
                tab = pts
    assert tab, f"{name}: no F.Cu polygon touches pad {pad}"
    for d in drop:
        text = text.replace(d, "", 1)
    prim = " ".join(f"(xy {round(x - px, 6)} {round(y - py, 6)})" for x, y in tab)
    return text.replace(m.group(0), f'(pad "{pad}" smd custom (at {px} {py}) (size {w} {h}) {m.group(5)} '
                                    f'(options (clearance outline) (anchor rect)) '
                                    f'(primitives (gr_poly (pts {prim}) (width 0) (fill yes))))', 1)


def build_footprint(folder, stem, name, paste_pads):
    src = VENDOR / folder / f"{stem}.kicad_mod"          # SnapMagic layout: file at the folder root
    if not src.exists():
        src = VENDOR / folder / "KiCADv6" / "footprints.pretty" / f"{stem}.kicad_mod"   # Ultra Librarian layout
    text = src.read_text(encoding="utf-8")
    text = text.replace(f'(footprint "{stem}"', f'(footprint "{name}"', 1).replace(f"(footprint {stem} ", f'(footprint "{name}" ', 1)
    text = text.replace(f"(fp_text value {stem} ", f'(fp_text value "{name}" ', 1)
    # SnapMagic numbers pads "01".."20"; KiCad symbols use "1".."20".
    text = re.sub(r'\(pad 0(\d) ', r'(pad \1 ', text)
    for pad in paste_pads:
        text, n = re.subn(rf'(\(pad "{pad}" smd [^\n]*\(layers "F\.Cu") "F\.Mask"\)',
                          r'\1 "F.Paste" "F.Mask")', text)
        assert n == 1, f"{name}: pad {pad} not patched"
    for pad in SOLID_ZONE.get(name, []):
        text, n = re.subn(rf'(\(pad "{pad}" smd [^\n]*\(layers [^)]*\))\)', r'\1 (zone_connect 2))', text)
        assert n == 1, f"{name}: pad {pad} zone_connect not patched"
    if name in PAD_TABS:
        text = merge_pad_tab(text, PAD_TABS[name], name)
    if name in MODELS:
        folder, step = MODELS[name]
        dst = FP_OUT.parents[1] / "3dmodels" / (Path(step).stem + ".step")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((VENDOR / folder / step).read_bytes())
        text = text.rstrip().rstrip(")").rstrip() + (
            f'\n  (model "{MODEL_PATH}{dst.name}"\n    (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))\n)\n')
    (FP_OUT / f"{name}.kicad_mod").write_text(text, encoding="utf-8", newline="\n")


def pinlist_symbol(name, value, footprint, datasheet, csv_path, units):
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    grouped = {r["group"] for r in rows}
    covered = {g for _, gs in units for g in gs}
    assert grouped <= covered, f"{name}: groups not in any unit: {grouped - covered}"
    font = "(effects (font (size 1.27 1.27)))"
    hidden = "(effects (font (size 1.27 1.27)) hide)"
    width = 22.86
    out = [f'  (symbol "{name}" (in_bom yes) (on_board yes)',
           f'    (property "Reference" "U" (at 0 2.54 0) {font})',
           f'    (property "Value" "{value}" (at 0 0 0) {font})',
           f'    (property "Footprint" "{footprint}" (at 0 0 0) {hidden})',
           f'    (property "Datasheet" "{datasheet}" (at 0 0 0) {hidden})',
           f'    (property "ki_keywords" "{value}" (at 0 0 0) {hidden})',
           f'    (property "ki_fp_filters" "{footprint.split(":")[-1]}" (at 0 0 0) {hidden})']
    for u, (title, groups) in enumerate(units, start=1):
        # pins in group order, then pin number; first half on the left, rest on the right
        pins = sorted((r for r in rows if r["group"] in groups), key=lambda r: (groups.index(r["group"]), int(r["pin"])))
        left = (len(pins) + 1) // 2
        top = 2.54 * (left + 1)
        out.append(f'    (symbol "{name}_{u}_1" (rectangle (start {-width:.2f} {top:.2f}) (end {width:.2f} {-2.54:.2f}) '
                   f'(stroke (width 0.254) (type default)) (fill (type background))) '
                   f'(text "{title}" (at 0 {top - 1.27:.2f} 0) {font})')
        for i, r in enumerate(pins):
            ptype = NAME_TYPE.get(r["name"]) or GROUP_TYPE.get(r["group"]) or CSV_TYPE.get(r["type"], "passive")
            row = i if i < left else i - left
            y = top - 2.54 * (row + 2) + 2.54
            at = f"{-width - 2.54:.2f} {y:.2f} 0" if i < left else f"{width + 2.54:.2f} {y:.2f} 180"
            out.append(f'      (pin {ptype} line (at {at}) (length 2.54) (name "{r["name"]}" {font}) (number "{r["pin"]}" {font}))')
        out.append("    )")
    out.append("  )")
    return "\n".join(out) + "\n"


def main():
    FP_OUT.mkdir(parents=True, exist_ok=True)
    SYM_OUT.parent.mkdir(parents=True, exist_ok=True)
    for args in FOOTPRINTS:
        build_footprint(*args)
    body = ("".join(build_symbol(*p) for p in PARTS) + "".join(handmade_symbol(*h) for h in HANDMADE)
            + "".join(pinlist_symbol(*p) for p in PINLIST))
    SYM_OUT.write_text(f"(kicad_symbol_lib (version 20211014) (generator {LIB.lower()}_build_lib)\n" + body + ")\n",
                       encoding="utf-8", newline="\n")
    print(f"{len(PARTS) + len(HANDMADE) + len(PINLIST)} symbols -> {SYM_OUT}")
    print(f"{len(FOOTPRINTS)} footprints -> {FP_OUT}")


if __name__ == "__main__":
    main()
