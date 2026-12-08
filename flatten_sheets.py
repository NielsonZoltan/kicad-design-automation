"""Flatten a hierarchical schematic onto its root sheet, one framed, titled box per former sub-sheet.

WHAT IT DOES
  A hierarchical schematic is split over several files: the root (top) sheet holds "sheet symbols", boxes that each
  stand for a sub-sheet file. Flattening puts everything back onto the one root sheet. Each former sub-sheet becomes
  a block on the root with a rectangle around it and its old sheet name as a title.

  Each sub-sheet's contents (symbols, wires, junctions, labels, no-connects, texts, graphics) move rigidly onto the
  root on the 1.27 mm grid, so a hand arrangement survives. Symbols keep their UUIDs and references; their instance
  paths change from /<root>/<sheet> to /<root>, so the PCB's footprint links and annotations carry over. Global labels
  keep joining by name. The sheet symbols are removed from the root, the sub-sheet files are deleted, and the project
  file's sheet list is trimmed to the root.
  (UUID = the unique ID KiCad gives every object; the PCB finds its footprint's symbol through it.)

HOW TO RUN (from the project root)
  python tools/flatten_sheets.py --board hardware/<BOARD> [--paper A1] [--cols 3] [--dry-run]
  --paper    A2/A1/A0, or auto (default): the smallest that fits (else a user size)
  --cols     blocks per row on the root (default 3)
  --dry-run  print what would happen, write nothing
  Close the schematic in KiCad first; commit before and after.
  Check afterwards: tools/netlist_diff.py and ERC (connectivity must not move).

PSEUDOCODE
  1. Read the root sheet; list its sub-sheets (name, file, sheet UUID).
  2. For each sub-sheet: collect its symbol drawings (lib_symbols) and its movable items; drop the colour legend
     (from tools/color_labels.py); rewrite instance paths /<root>/<sheet> -> /<root>; measure its bounding box.
  3. Lay the blocks out in rows of --cols, each shifted by a grid-snapped offset; draw a frame and title per block.
  4. Add one colour legend below the blocks (if the sheets had one); pick the paper size.
  5. Build the new root: kept root items, paper, merged lib_symbols, the blocks, a one-page sheet_instances.
  6. Unless --dry-run: write the root, delete the sub-sheet files, trim the .kicad_pro sheet list.

History: first done by hand-run script on Board-M-TMS570LS3137 (2026-11-09, commit eda7c56); a tool since Board-M-STM32N6.

Copied from Series-Infra tools/flatten_sheets.py (7e154ee) and generalized for the template (2026-11-24).
"""
import argparse, json, re
from pathlib import Path
from hwboard import load, assert_closed

GRID = 1.27                     # KiCad's schematic grid, mm (50 mil); pins must stay on it
# every coordinate in the file: (at x y ...), (xy x y), (start x y), (end x y), (center ...), (mid ...)
COORD = re.compile(r"\((at|xy|start|end|center|mid) (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)")


# -----------------------------------------------------------------------------------------------------------------
# S-expression helpers (KiCad files are nested "(name value (child ...))" lists); also used by other tools
# -----------------------------------------------------------------------------------------------------------------
def parse(text):
    """KiCad file text -> nested Python lists of tokens (strings keep their quotes)."""
    tokens = re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+', text)
    stack = [[]]
    for t in tokens:
        if t == "(":
            stack.append([])
        elif t == ")":
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(t)
    return stack[0][0]


def dump(node):
    """Nested lists -> one-line S-expression text (the inverse of parse)."""
    return node if not isinstance(node, list) else "(" + " ".join(dump(c) for c in node) + ")"


uq = lambda s: s[1:-1] if s.startswith('"') else s     # unquote: '"abc"' -> 'abc'
# the colour legend written by tools/color_labels.py (found by its first words)
LEGEND = re.compile(r'\(text "(LABEL COLOURS|RED: |BLUE: |MAGENTA: |GREEN: )')
LEGEND_LINES = [("LABEL COLOURS", "0 0 0 1", 2),
                ("RED: external, on an edge pad (leaves the board). Keep the label.", "132 0 0 1", 1.27),
                ("BLUE: between sheets, once on this sheet. Keep the label.", "0 90 220 1", 1.27),
                ("MAGENTA: between sheets, repeated on this sheet. Wire the copies together, keep one label.", "200 0 200 1", 1.27),
                ("GREEN: only on this sheet. Replace with wires, delete the label.", "0 160 0 1", 1.27)]
PAPER = {"A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}     # width, height in mm (landscape)
# item kinds that are moved from the sub-sheets onto the root
MOVABLE = {"symbol", "wire", "junction", "label", "global_label", "hierarchical_label", "no_connect", "text",
           "text_box", "rectangle", "polyline", "circle", "arc", "bus", "bus_entry", "image", "netclass_flag"}


def bbox(texts):
    """(xmin, ymin, xmax, ymax) over every coordinate in the given item texts."""
    xs, ys = [], []
    for t in texts:
        for m in COORD.finditer(t):
            xs.append(float(m.group(2)))
            ys.append(float(m.group(3)))
    return min(xs), min(ys), max(xs), max(ys)


def shift(text, dx, dy):
    """Move every coordinate in an item's text by (dx, dy) mm."""
    return COORD.sub(lambda m: f"({m.group(1)} {round(float(m.group(2)) + dx, 4):g} {round(float(m.group(3)) + dy, 4):g}", text)


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-6
# -----------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--paper", default="auto", help="A2/A1/A0, or auto: the smallest that fits (else a user size)")
    ap.add_argument("--cols", type=int, default=3, help="blocks per row on the root")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    # Step 1: root sheet and its sub-sheets
    board, _ = load(["--board", a.board])
    root_path = board.sch
    root = parse(root_path.read_text(encoding="utf-8"))
    root_uuid = uq(next(c for c in root if isinstance(c, list) and c[0] == "uuid")[1])
    sheets = []
    for c in root:
        if isinstance(c, list) and c[0] == "sheet":
            props = {uq(p[1]): uq(p[2]) for p in c if isinstance(p, list) and p[0] == "property"}
            suid = uq(next(p for p in c if isinstance(p, list) and p[0] == "uuid")[1])
            sheets.append((props["Sheetname"], root_path.parent / props["Sheetfile"], suid))
    assert sheets, "no sub-sheets: already flat?"

    # Step 2: collect each sub-sheet's items
    lib_syms, blocks = {}, []
    for name, path, suid in sheets:
        sub = parse(path.read_text(encoding="utf-8"))
        for c in sub:
            if isinstance(c, list) and c[0] == "lib_symbols":
                for s in c[1:]:
                    lib_syms.setdefault(s[1], s)        # first copy of each symbol drawing wins
        items = [dump(c) for c in sub if isinstance(c, list) and c[0] in MOVABLE]
        # tools/color_labels.py legends: one per former sheet; keep a single copy, added once below
        items = [t for t in items if not LEGEND.match(t)]
        # symbol instances now live on the root, not root/sub-sheet
        items = [t.replace(f'(path "/{root_uuid}/{suid}"', f'(path "/{root_uuid}"') for t in items]
        blocks.append((name, items, bbox(items)))

    # Step 3:
    # rows of blocks, each placed rigidly; offsets snapped to the grid so pins stay on it
    out_items, x, y, row_h, col = [], 30.48, 30.48, 0.0, 0
    snap = lambda v: round(v / GRID) * GRID
    for name, items, (x0, y0, x1, y1) in blocks:
        if col == a.cols:                               # row full: start a new row below the tallest block
            x, y, row_h, col = 30.48, y + row_h + 20.32, 0.0, 0
        dx, dy = snap(x - x0), snap(y - y0)
        out_items += [shift(t, dx, dy) for t in items]
        # frame 7.62 mm outside the block, with the old sheet name as a bold title above it
        bx0, by0, bx1, by1 = x0 + dx - 7.62, y0 + dy - 7.62, x1 + dx + 7.62, y1 + dy + 7.62
        # QOL: __import__("uuid") inline (three times) instead of a normal import at the top
        out_items.append(f'(rectangle (start {bx0:g} {by0:g}) (end {bx1:g} {by1:g}) (stroke (width 0.3) (type default)) '
                         f'(fill (type none)) (uuid "{__import__("uuid").uuid4()}"))')
        out_items.append(f'(text "{name}" (exclude_from_sim no) (at {bx0:g} {by0 - 1.27:g} 0) '
                         f'(effects (font (size 3 3) bold) (justify left bottom)) (uuid "{__import__("uuid").uuid4()}"))')
        x, row_h, col = bx1 + 20.32, max(row_h, by1 - by0), col + 1

    # Step 4:
    # one colour legend below the blocks (if the sheets had one)
    lx, ly = 30.48, y + row_h + 15.24
    # OPTIMIZE: re-reads and re-parses every sub-sheet just to find a legend; remember it from step 2
    if any(LEGEND.match(dump(c)) for _, p, _ in sheets for c in parse(p.read_text(encoding="utf-8"))
           if isinstance(c, list) and c[0] == "text"):
        for i, (txt, col_, size) in enumerate(LEGEND_LINES):
            out_items.append(f'(text "{txt}" (exclude_from_sim no) (at {lx:g} {ly + i * 3.81:g} 0) (effects (font (size {size} {size}) '
                             f'(color {col_})) (justify left bottom)) (uuid "{__import__("uuid").uuid4()}"))')
        ly += len(LEGEND_LINES) * 3.81
    # paper: content size + 30 mm margin; smallest A-size that fits, else a "User" size
    need_w, need_h = max(bbox(out_items)[2], 0) + 30, ly + 30
    if a.paper == "auto":
        a.paper = next((p for p in ("A2", "A1", "A0") if PAPER[p][0] >= need_w and PAPER[p][1] >= need_h), None)
    paper = f'"{a.paper}"' if a.paper else f'"User" {round(need_w)} {round(need_h)}'

    # Step 5: the new root file, item by item (old sheet symbols, lib_symbols, paper, sheet_instances replaced)
    keep = [dump(c) for c in root if isinstance(c, list) and c[0] not in ("sheet", "lib_symbols", "paper", "sheet_instances")]
    head = [dump(c) for c in root if not isinstance(c, list)]
    body = ["(" + " ".join(head)] + [k for k in keep] + [f'(paper {paper})', "(lib_symbols " + " ".join(dump(s) for s in lib_syms.values()) + ")"]
    body += out_items + ['(sheet_instances (path "/" (page "1")))', ")"]
    print(f"{len(blocks)} sheets -> {root_path.name} (paper {paper}): " + ", ".join(f"{n} ({len(i)} items)" for n, i, _ in blocks))
    if a.dry_run:
        return

    # Step 6: write the root, delete the sub-sheet files, trim the project's sheet list (.kicad_pro is JSON)
    # TODO: no ~*.lck check before writing and deleting sheet files
    assert_closed(root_path)          # refuse while KiCad has the project open
    root_path.write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
    for _, path, _ in sheets:
        path.unlink()
    pro = board.pro
    if pro.exists():
        d = json.loads(pro.read_text(encoding="utf-8"))
        if isinstance(d.get("sheets"), list):
            d["sheets"] = [s for s in d["sheets"] if isinstance(s, list) and s and s[0] == root_uuid]
        pro.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    print("done: run tools/netlist_diff.py and ERC")


if __name__ == "__main__":
    main()
