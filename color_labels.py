"""Colour a sheet's net labels by where the net goes, and add the colour legend (Landon's key, Board-M-F28386D rev 1).

WHAT IT DOES
  A net label is a name tag on a wire; two labels with the same name are connected without a drawn wire (a global
  label connects across sheets, a local label only on its own sheet). Too many labels make a schematic hard to
  follow, so this tool colours every label by where its net goes. The colour tells you whether to keep the label or
  replace it with a wire.

HOW TO RUN (from the project root)
  python tools/color_labels.py --board hardware/<BOARD> <sheet.kicad_sch> [more sheets] [--out DIR]
  --out DIR  write the recoloured sheets there instead of over the originals
  board.toml keys used: [labels] external_nets, external_csv, external_col, not_external (all optional, see below)

Multi-sheet projects:
  RED      external: the net leaves the board (connector, edge pad). Keep the label.
  BLUE     between sheets, once on this sheet. Keep the label.
  MAGENTA  between sheets, repeated on this sheet. Wire the copies together, keep one label.
  GREEN    only on this sheet. Replace with wires, delete the label.

Single-sheet mode (Landon 2026-11-17; automatic when the folder has one .kicad_sch and it has boxes): "between" means
between OUTER boxes (rectangles not inside another; inner sub-circuit boxes don't count), and each colour says what to do:
  RED      leaves the board, one label in this box. Keep.
  BLUE     goes to another box, one label in this box. Keep.
  GREEN    stays inside this box. Wire the copies together, delete the labels.
  PINK     leaves the board, repeated in this box. Wire the copies together, keep one label (it turns red).
  PURPLE   goes to another box, repeated in this box. Wire the copies together, keep one label (it turns blue).
Colours follow the sheet as it is, so a rerun after wiring turns pink/purple into red/blue. Labels outside every box
count as one more box. Box outlines are left alone: outer boxes solid, sub-circuit boxes dashed (Landon).

External nets come from board.toml [labels]: external_nets = [...] and/or external_csv = "docs/<pads>.csv" (relative to
board.toml; column external_col, default "net"), e.g. a connector pin-out or edge pad map, minus not_external = [...]
(names in that list that don't leave THIS board, e.g. a shared pad map's pads that are NC here). "Between sheets"
means a global label of the same name on another .kicad_sch in the project folder. Only colours and the legend change,
never connectivity, so the netlist diff stays as it was. Rerunning recolours and replaces the legend. Close the
schematic in KiCad first.

PSEUDOCODE
  1. Load the board; read the external nets ([labels] external_nets + external_csv, minus not_external).
  2. For each sheet given:
       a. collect global label names on the other .kicad_sch files in its folder ("between sheets")
       b. find every label block on this sheet
       c. single-sheet mode (no other sheets, and the sheet has boxes):
            find which outer box each label is in; colour RED/PINK, BLUE/PURPLE or GREEN as above
          multi-sheet mode:
            colour RED (external), BLUE/MAGENTA (global, on another sheet; once/repeated here) or GREEN
       d. remove any old legend and insert the matching legend
       e. write the sheet (or to --out) and print the nets per colour

Generalized from Series-Infra tools/color_labels.py (cf05a56; synced to 7e154ee: single-sheet box mode, not_edge ->
[labels] not_external). Series-M took the external nets from [edge] pad_csv (castellation pads); here [labels] names them.
The RED legend line says "leaves the board" instead of "on an edge pad".
"""
import csv, re, sys, uuid
from pathlib import Path
from hwboard import load, assert_closed

# KiCad colour strings: "R G B alpha"
COLOUR = {"RED":"132 0 0 1", "BLUE": "0 90 220 1", "MAGENTA": "200 0 200 1", "GREEN": "0 160 0 1",
          "PINK": "235 60 160 1", "PURPLE": "120 40 200 1"}
LEGEND = [("LABEL COLOURS", "0 0 0 1", 2),
          ("RED: external, leaves the board (connector, edge pad). Keep the label.", COLOUR["RED"], 1.27),
          ("BLUE: between sheets, once on this sheet. Keep the label.", COLOUR["BLUE"], 1.27),
          ("MAGENTA: between sheets, repeated on this sheet. Wire the copies together, keep one label.", COLOUR["MAGENTA"], 1.27),
          ("GREEN: only on this sheet. Replace with wires, delete the label.", COLOUR["GREEN"], 1.27)]
FLAT_LEGEND = [("LABEL COLOURS (box = outer box)", "0 0 0 1", 2),
               ("RED: leaves the board, once in this box. Keep the label.", COLOUR["RED"], 1.27),
               ("BLUE: goes to another box, once in this box. Keep the label.", COLOUR["BLUE"], 1.27),
               ("GREEN: stays in this box. Wire the copies together, delete the labels.", COLOUR["GREEN"], 1.27),
               ("PINK: leaves the board, repeated in this box. Wire the copies, keep one label (turns red).", COLOUR["PINK"], 1.27),
               ("PURPLE: goes to another box, repeated in this box. Wire the copies, keep one label (turns blue).", COLOUR["PURPLE"], 1.27)]
# start of a label block: kind (global_label / label) and net name
LABEL = re.compile(r'\((global_label|label) "([^"]+)"')
# a drawn rectangle's corners (the "boxes" of single-sheet mode)
RECT =re.compile(r"\(rectangle\s*\(start ([-\d.]+) ([-\d.]+)\)\s*\(end ([-\d.]+) ([-\d.]+)\)")
# any legend line this tool wrote before (removed on a rerun)
OLD_LEGEND = re.compile(r'\n?\t?\(text "(?:LABEL COLOURS|RED: |BLUE: |MAGENTA: |GREEN: |PINK: |PURPLE: )[^"]*".*?\(uuid "[^"]+"\)\s*\)',
                        re.S)


# -----------------------------------------------------------------------------------------------------------------
# Step 2b helpers: find labels and boxes in the sheet text
# -----------------------------------------------------------------------------------------------------------------
def labels(text):
    """(kind, name, start, end) of every label block, end = index after its closing paren."""
    out = []
    for m in LABEL.finditer(text):
        # walk forward counting brackets (skipping quoted strings) until the label's own ")" closes
        # OPTIMIZE: character-by-character Python walk; slow on big sheets, and run again for every sibling sheet
        d, j = 0, m.start()
        while True:
            c = text[j]
            if c == '"':
                j += 1
                while text[j] != '"' or text[j - 1] == "\\":
                    j += 1
            elif c == "(":
                d += 1
            elif c == ")":
                d -= 1
                if d == 0:
                    break
            j += 1
        out.append((m.group(1), m.group(2), m.start(), j + 1))
    return out


def outer_boxes(text):
    """Top-level rectangles (outside lib_symbols, where symbol bodies are rectangles too) that no other contains."""
    # i..j = the lib_symbols section (bracket-counted), whose rectangles are skipped
    i, j = text.find("(lib_symbols"), -1
    if i >= 0:
        d = 0
        for j in range(i, len(text)):
            d += {"(": 1, ")": -1}.get(text[j], 0)
            if d == 0:
                break
    rs = []
    for m in RECT.finditer(text):
        if i <= m.start() <= j:
            continue
        x0, y0, x1, y1 = map(float, m.groups())
        rs.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    # a is inside b (and not b itself)
    inside = lambda a, b: a != b and b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]
    return [r for r in rs if not any(inside(r, o) for o in rs)]


# -----------------------------------------------------------------------------------------------------------------
# Step 2c/2d helpers: set a label's colour, write the legend
# -----------------------------------------------------------------------------------------------------------------
def recolour(block, colour):
    """Label block with its text colour set: replace an existing (color ...), else add one after the font size."""
    if "(color " in block.split("(property")[0]:          # label's own effects, not its Intersheetrefs property
        head, sep, tail = block.partition("(property")
        return re.sub(r"\(color [\d. ]+\)", f"(color {colour})", head, count=1) + sep + tail
    return re.sub(r"\(font \(size ([\d.]+) ([\d.]+)\)", rf"(font (size \1 \2) (color {colour})", block, count=1) \
        if "(font (size" in block else re.sub(r"(\(font\s*\(size [\d.]+ [\d.]+\))", rf"\1 (color {colour})", block, count=1)


def legend_text(lines, x, y):
    """Legend as (text ...) items, one line every 3.81 mm downward from (x, y)."""
    return "".join(f'\n\t(text "{t}" (exclude_from_sim no) (at {x:g} {round(y + 3.81 * i, 3)} 0) '
                   f'(effects (font (size {sz} {sz}) (color {col})) (justify left bottom)) (uuid "{uuid.uuid4()}"))'
                   for i, (t, col, sz) in enumerate(lines))


def insert_before_instances(text, add):
    """Insert add just before the file's (sheet_instances ...) block, i.e. after the drawn items."""
    i =text.rindex("\n\t(sheet_instances") if "\n\t(sheet_instances" in text else text.rindex("(sheet_instances")
    return text[:i] + add + text[i:]


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-2
# -----------------------------------------------------------------------------------------------------------------
def main():
    # Step 1: board, sheets, external nets
    board, args = load()
    out =Path(args[args.index("--out") + 1]) if "--out" in args else None
    sheets = [Path(a) for a in args if a.endswith(".kicad_sch") and (not out or a != str(out))]
    lc = board.cfg.get("labels", {})
    edge = set(lc.get("external_nets", []))           # nets that leave the board
    if "external_csv" in lc:
        col = lc.get("external_col", "net")
        # QOL: file opened without closing
        edge |= {r[col] for r in csv.DictReader(open(board.path(lc["external_csv"]), encoding="utf-8"))}
    # [labels] not_external: names in a shared pad map that don't leave THIS board (Series-M: the F28's boot pads, NC on
    # the N6), so a same-named local net here isn't coloured as leaving it.
    edge -= set(lc.get("not_external", []))
    if not edge:
        print("note: no external nets ([labels] external_nets / external_csv): nothing will be RED")
    for sheet in sheets:
        # Step 2a: global label names used on the other sheets in this folder
        text = sheet.read_text(encoding="utf-8")
        others = set()
        siblings = [f for f in sheet.parent.glob("*.kicad_sch") if f.resolve() != sheet.resolve()]
        for f in siblings:
            others |= {n for k, n, _, _ in labels(f.read_text(encoding="utf-8")) if k == "global_label"}
        # Step 2b: this sheet's labels; boxes only matter when it's the only sheet
        mine = labels(text)
        boxes = [] if siblings else outer_boxes(text)
        tally, parts, pos = {}, [], 0               # tally: colour -> net names (for the report)
        if boxes:                                  # single-sheet mode
            # Step 2c (single sheet): which outer box is each label in (-1 = outside all, counts as one more box)
            def box_of(block):
                x, y = map(float, re.search(r"\(at ([-\d.]+) ([-\d.]+)", block).groups())
                return next((k for k, (x0, y0, x1, y1) in enumerate(boxes) if x0 <= x <= x1 and y0 <= y <= y1), -1)
            where = [box_of(text[a:b]) for _, _, a, b in mine]
            # per_box: copies of a net in one box; boxes_of: which boxes a net appears in
            per_box, boxes_of = {}, {}
            for (_, n, _, _), bx in zip(mine, where):
                per_box[(n, bx)] = per_box.get((n, bx), 0) + 1
                boxes_of.setdefault(n, set()).add(bx)
            for (k, n, a, b), bx in zip(mine, where):
                many = per_box[(n, bx)] > 1
                c = ("PINK" if many else "RED") if n in edge else \
                    ("PURPLE" if many else "BLUE") if len(boxes_of[n]) > 1 else "GREEN"
                tally.setdefault(c, set()).add(n)
                # rebuild the text: unchanged piece before the label + recoloured label
                parts += [text[pos:a], recolour(text[a:b], COLOUR[c])]
                pos = b
            text = "".join(parts) + text[pos:]
            # Step 2d (single sheet): legend 15.24 mm below the lowest box, at the left edge of the boxes
            text = OLD_LEGEND.sub("", text)
            text = insert_before_instances(text, legend_text(FLAT_LEGEND, min(r[0] for r in boxes),
                                                             max(r[3] for r in boxes) + 15.24))
            mode = f" (single sheet, {len(boxes)} outer boxes)"
        else:
            # Step 2c (multi-sheet): how often each net is labelled on this sheet, then colour each label
            count = {}
            for k, n, _, _ in mine:
                count[n] = count.get(n, 0) + 1
            for k, n, a, b in mine:
                if n in edge:
                    c = "RED"
                elif k == "global_label" and n in others:
                    c = "BLUE" if count[n] == 1 else "MAGENTA"
                else:
                    c = "GREEN"
                tally.setdefault(c, set()).add(n)
                parts += [text[pos:a], recolour(text[a:b], COLOUR[c])]
                pos = b
            text = "".join(parts) + text[pos:]
            # Step 2d (multi-sheet):
            # legend: drop an old one, add at the bottom left of the title block area (as on the hand-drawn sheets)
            text = OLD_LEGEND.sub("", text)
            paper = (re.search(r'\(paper "([^"]+)"\)', text) or [None, "A3"])[1]
            h = {"A4": 210, "A3": 297, "A2": 420, "A1": 594}.get(paper, 297)
            # QOL: legend position (188.976 / 300 mm, 38.1 mm up) fits the title block on A3/A4 only; make it an option
            text = insert_before_instances(text, legend_text(LEGEND, 188.976 if paper in ("A3", "A4") else 300.0, h - 38.1))
            mode = ""
        # Step 2e: write (KiCad's LF line endings) and report
        dst = (out / sheet.name) if out else sheet
        # TODO: no ~*.lck check before writing over the sheet
        assert_closed(dst)          # refuse while KiCad has the project open
        dst.write_text(text, encoding="utf-8", newline="\n")
        print(f"{sheet.name}{mode}: " + "; ".join(f"{c} {len(v)} net(s): {', '.join(sorted(v))}" for c, v in sorted(tally.items())))


if __name__ == "__main__":
    main()
