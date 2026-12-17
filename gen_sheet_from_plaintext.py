"""Write one KiCad schematic sheet straight from a plaintext-schematic doc (parts table + netlist block).

WHAT IT DOES
  The plaintext schematic doc lists each sheet's parts (a markdown table) and connections (a ```netlist block).
  This tool turns one sheet's section of the doc into a KiCad .kicad_sch file, so the drawn schematic matches the
  doc by construction instead of by hand.

HOW TO RUN (from the project root)
  python tools/gen_sheet_from_plaintext.py [--board hardware/<BOARD>] <plaintext doc .md> <sheet number(s)> <project root .kicad_sch> <sheet .kicad_sch>
  The target sheet must already be a sub-sheet of the root (it's looked up there by file name).
  Close the schematic in KiCad first; commit before; afterwards netlist_diff.py, ERC and a render.

Sheet numbers: one section ("2") or several drawn onto one sheet ("2,5": main IC + edge pads, 2026-10-28).
Symbols already in the target sheet keep their UUIDs (matched by reference and unit), so the PCB's footprint links
survive a regenerate.

Why this exists: the KiCad MCP's batch tools time out at 30 s on big sheets, and on timeout the server restarts its
worker mid-write, which emptied a sheet file (2026-10-27). This script writes the whole sheet in one go, the same way
every run, and the result is checked like any other: `tools/netlist_diff.py`, ERC, and a render.

What it draws (a "label schematic", the same style the MCP produced):
- every part from the sheet's parts table, packed on a grid (multi-unit parts: one placement per unit);
- a global label on every connected pin, named by the netlist (global labels join across sheets by name);
- a no-connect flag on every pin in the sheet's `NC:` list.
Library symbols are copied into the sheet's lib_symbols cache, with KiCad's `extends` (derived symbols) flattened.
The sheet's existing paper size is kept; the file is overwritten.

  Symbol libraries: "<lib_name>:" symbols come from the board's project library ([paths] lib, lib_name) when --board
  is given; other nicknames from the sym-lib-table next to the root schematic (${KIPRJMOD} resolved), then KiCad's
  stock libraries. Parts whose footprint contains a [bom] board_only string (e.g. "Castellated") are drawn with
  in_bom no.
  (A symbol library is the file of part drawings; "lib_symbols cache" is the copy of each drawing saved inside the
   schematic, so the sheet opens the same on any machine.)

PSEUDOCODE
  1. Find the target sheet in the root (its UUID gives the symbols' instance path); keep the old paper size.
  2. Read the doc section(s): parts (ranges like R501–R522 expanded), pin -> net map, NC list.
  3. Remember the old symbols' UUIDs by (reference, unit); read optional *_mpn.csv part numbers next to the doc.
  4. Copy each library symbol (flattening `extends`); one placement per (part, unit).
  5. Order placements by the optional ```layout boxes; shelf-pack them in rows across the page, leaving room for
     the labels each side; a new box starts a new row and gets a dashed frame and a title.
  6. For each placement: the symbol (fields, pins, instance), then a no-connect or a global label on each pin.
  7. Check every netlist / NC pin landed on a placed symbol; write the file with a title block; print a summary.

Generalized from Series-Infra tools/gen_sheet_from_plaintext.py (cf05a56; synced to 7e154ee: ```layout boxes,
Reference/Value beside the body). Series-M read the NZ library from Series-Infra and marked "NZ:Castellated*" footprints
in_bom no; both now come from board.toml. Generator name nz_gen_sheet -> hw_gen_sheet.
"""
import re, sys, uuid, copy
from collections import defaultdict
from pathlib import Path
from hwboard import STOCK_SYM as STOCK, load, assert_closed

# symbol placement grid, mm (100 mil); pins land on KiCad's 1.27 mm grid
GRID = 2.54


# ---------------- s-expressions (atoms keep their quotes, so text round-trips) ----------------
# QOL: parse/dump/uq also exist in flatten_sheets.py (different dump layout); share one module
def parse(text):
    # split into "(", ")", quoted strings and bare words, then nest by brackets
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
    return stack[0]


# nested lists -> KiCad-style text: flat nodes on one line, children indented with tabs
def dump(node, indent=0):
    if not isinstance(node, list):
        return node
    if all(not isinstance(c, list) for c in node):
        return "(" + " ".join(node) + ")"
    pad = "\t" * (indent + 1)
    head = [c for c in node if not isinstance(c, list)]
    out = "(" + " ".join(head)
    for c in node:
        if isinstance(c, list):
            out += "\n" + pad + dump(c, indent + 1)
    return out + "\n" + "\t" * indent + ")"


# small helpers: quote, unquote, new quoted UUID, number without trailing zeros
q = lambda s: '"' + s.replace('"', '\\"') + '"'
uq = lambda s: s[1:-1] if s.startswith('"') else s
uid = lambda: q(str(uuid.uuid4()))
fmt = lambda v: f"{round(v, 4):g}"


# ---------------- library symbols ----------------
# library name -> {symbol name: parsed symbol}; each library file is parsed once
_libs = {}
LIB_PATHS = {}           # nickname -> .kicad_sym: the project's sym-lib-table, then the board's library (main())
BOARD_ONLY = ()          # [bom] board_only: footprint substrings drawn with in_bom no


def project_libs(root_sch):
    """Nickname -> path from the sym-lib-table next to the root schematic (${KIPRJMOD} only)."""
    table = Path(root_sch).resolve().parent / "sym-lib-table"
    if not table.exists():
        return {}
    out = {}
    for name, uri in re.findall(r'\(lib \(name "([^"]+)"\).*?\(uri "([^"]+)"\)', table.read_text(encoding="utf-8")):
        if "${" in uri.replace("${KIPRJMOD}", ""):
            continue                                   # other variables: leave to the stock fallback
        out[name] = Path(uri.replace("${KIPRJMOD}", str(table.parent)))
    return out


# the project library (--board) or the root's sym-lib-table, anything else from KiCad's stock libraries
def lib_symbols(lib):
    if lib not in _libs:
        path = LIB_PATHS.get(lib) or STOCK / f"{lib}.kicad_sym"
        top = parse(path.read_text(encoding="utf-8"))[0]
        _libs[lib] = {uq(c[1]): c for c in top if isinstance(c, list) and c and c[0] == "symbol"}
    return _libs[lib]


# Step 4 helper: a derived symbol ("extends" another) is merged with its base: the base's drawing and pins,
# renamed to this symbol, with the derived symbol's fields overriding the base's
def flattened(lib, name):
    sym = copy.deepcopy(lib_symbols(lib)[name])
    ext = next((c for c in sym if isinstance(c, list) and c[0] == "extends"), None)
    if not ext:
        return sym
    base = flattened(lib, uq(ext[1]))
    bname = uq(base[1])
    out = [c for c in base if not (isinstance(c, list) and c[0] == "property")]
    out[1] = q(name)
    for c in out:
        if isinstance(c, list) and c[0] == "symbol":
            c[1] = q(uq(c[1]).replace(bname, name, 1))
    props = [c for c in base if isinstance(c, list) and c[0] == "property"]
    for p in (c for c in sym if isinstance(c, list) and c[0] == "property"):
        props = [x for x in props if x[1] != p[1]] + [p]
    return out[:2] + props + out[2:]


def pins_of(sym):
    """{unit: [(number, x, y, angle)]}; unit 0 = pins shared by all units."""
    name = uq(sym[1]).split(":", 1)[-1]          # cache entries are "Lib:Name"; unit sub-symbols are "Name_U_S"
    units = defaultdict(list)
    for c in sym:
        if isinstance(c, list) and c[0] == "symbol":
            m = re.fullmatch(re.escape(name) + r"_(\d+)_(\d+)", uq(c[1]))
            unit = int(m.group(1))
            for p in c:
                if isinstance(p, list) and p[0] == "pin":
                    at = next(x for x in p if isinstance(x, list) and x[0] == "at")
                    num = next(x for x in p if isinstance(x, list) and x[0] == "number")
                    units[unit].append((uq(num[1]), float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0))
    return units


# extent of a unit's pin positions (xmin, xmax, ymin, ymax); (0, 0, 0, 0) with no pins
def bbox(points):
    xs, ys = [p[1] for p in points] or [0], [p[2] for p in points] or [0]
    return min(xs), max(xs), min(ys), max(ys)


# ---------------- plaintext doc ----------------
# Step 2: the section "## <sheet>. ..." up to the next "## N." heading
def read_sheet(doc, sheet):
    text = Path(doc).read_text(encoding="utf-8")
    sec = re.search(rf"^## {sheet}\. .*?(?=^## \d+\. |\Z)", text, re.M | re.S).group(0)
    pinmap, nc = defaultdict(dict), []
    name = None
    # every netlist block in the section (a sheet may split its netlist, e.g. a block per circuit), as netlist_diff reads them
    # TODO: same ```netlist parser as netlist_diff.py / restore_refs.py / nc_to_labels.py; share one
    for line in "".join(re.findall(r"```netlist\n(.*?)```", sec, re.S)).splitlines():
        m = re.match(r"^(\S[^:]*):\s*(.*)$", line)
        if m and not line.startswith(" "):
            name, rest = m.group(1).strip(), m.group(2)
        else:
            rest = line
        for p in rest.split():
            ref, pin = p.rsplit(".", 1)
            (nc.append((ref, pin)) if name == "NC" else pinmap[ref].__setitem__(pin, name))
    parts = []
    for refs, val, sym, fp in re.findall(r"^\| (.+?) \| (.+?) \| `(.+?)` \| `(.*?)` \|", sec, re.M):
        m = re.match(r"([A-Z]+)(\d+)–[A-Z]+(\d+)", refs)
        names = ([f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)] if m
                 else [r.strip() for r in re.sub(r"\(.*?\)", "", refs).split(",")])
        val = re.sub(r"\*\*|`", "", val)
        parts += [(r, val, sym, fp) for r in names]
    return parts, pinmap, nc


# Step 5 input
def read_layout(doc, sheet):
    """Optional ```layout block in a section: one box per line, "Title: REF REF R501–R522 ...".
    Each box starts on a new row, its parts packed inside, framed and titled. Parts in no box follow, unframed.
    (Board-M-STM32N6, 2026-11-16: Landon wants rails and circuits in boxes; a regenerate keeps the grouping.)"""
    text = Path(doc).read_text(encoding="utf-8")
    sec = re.search(rf"^## {sheet}\. .*?(?=^## \d+\. |\Z)", text, re.M | re.S).group(0)
    boxes = []
    for line in "".join(re.findall(r"```layout\n(.*?)```", sec, re.S)).splitlines():
        if ":" not in line:
            continue
        title, refs = line.split(":", 1)
        names = []
        for tok in refs.split():
            m = re.match(r"([A-Z#]+)(\d+)[–-][A-Z#]*(\d+)$", tok)
            names += [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)] if m else [tok]
        boxes.append((title.strip(), names))
    return boxes


# ---------------- sheet writer ----------------
def main():
    # Step 1: where this sheet sits in the hierarchy
    # QOL: no argparse, so too few arguments gives a ValueError instead of a usage line
    global BOARD_ONLY
    args = sys.argv[1:]
    board = None
    if "--board" in args:
        board, args = load(args)
    doc, sheet, root_sch, out_sch = args[:4]
    LIB_PATHS.update(project_libs(root_sch))
    if board:
        LIB_PATHS[board.lib_name] = board.lib_sym
        BOARD_ONLY = tuple(board.cfg.get("bom", {}).get("board_only", []))
    root = parse(Path(root_sch).read_text(encoding="utf-8"))[0]
    root_uuid = uq(next(c for c in root if isinstance(c, list) and c[0] == "uuid")[1])
    sheet_uuid = None
    for c in root:
        if isinstance(c, list) and c[0] == "sheet":
            f = next(p for p in c if isinstance(p, list) and p[0] == "property" and uq(p[1]) == "Sheetfile")
            if uq(f[2]) == Path(out_sch).name:
                sheet_uuid = uq(next(p for p in c if isinstance(p, list) and p[0] == "uuid")[1])
    assert sheet_uuid, f"{Path(out_sch).name} is not a sheet of {root_sch}"
    # symbols on this sheet are addressed as /<root uuid>/<sheet uuid>
    inst_path = f"/{root_uuid}/{sheet_uuid}"
    old = Path(out_sch).read_text(encoding="utf-8") if Path(out_sch).exists() else ""
    paper = (re.search(r'\(paper "([^"]+)"\)', old) or [None, "A3"])[1]
    # landscape page width in mm; rows wrap before the right edge
    page_w = {"A4": 297, "A3": 420, "A2": 594, "A1": 841}.get(paper, 420)

    # Step 2: all requested sections merged
    parts, pinmap, nc = [], defaultdict(dict), []
    for s in sheet.split(","):
        p_, m_, n_ = read_sheet(doc, s)
        parts += p_
        nc += n_
        for r, pins in m_.items():
            pinmap[r].update(pins)
    # Step 3
    # existing symbol UUIDs by (reference, unit): the PCB links footprints to them
    keep_uuid = {}
    for c in (parse(old)[0] if old else []):
        if isinstance(c, list) and c[0] == "symbol" and any(isinstance(x, list) and x[0] == "lib_id" for x in c):
            u_ = next((x[1] for x in c if isinstance(x, list) and x[0] == "uuid"), None)
            unit_ = next((x[1] for x in c if isinstance(x, list) and x[0] == "unit"), "1")
            refs = re.findall(r'\(reference "([^"]+)"\)', dump(next((x for x in c if isinstance(x, list) and x[0] == "instances"), [])))
            if u_ and refs:
                keep_uuid[(refs[0], int(unit_))] = u_
    # Optional part numbers: a *_mpn.csv next to the doc (ref_regex, manufacturer, mpn, ...); first match wins.
    mpn_rows = []
    for f in Path(doc).parent.glob("*_mpn.csv"):
        # QOL: import inside the loop; harmless, but belongs at the top of the file
        import csv
        mpn_rows += list(csv.DictReader(f.open(encoding="utf-8")))
    # OPTIMIZE: mpn_of() is called twice per part and scans every row each time; look it up once
    mpn_of = lambda ref: next(((r["manufacturer"], r["mpn"]) for r in mpn_rows if re.search(r["ref_regex"], ref)), None)
    cache, items = {}, []
    # Step 4
    # placements: one per (part, unit)
    placements = []
    for ref, val, sym, fp in parts:
        lib, name = sym.split(":", 1)
        if sym not in cache:
            flat = flattened(lib, name)
            flat[1] = q(sym)
            cache[sym] = flat
        units = pins_of(cache[sym])
        real = sorted(u for u in units if u > 0) or [1]
        for u in real:
            placements.append((ref, val, sym, fp, u, units.get(0, []) + units.get(u, [])))

    # Step 5
    # optional boxes (read_layout): placements grouped in box order, doc order kept inside a box
    boxes = []
    for s in sheet.split(","):
        boxes += read_layout(doc, s)
    box_of = {}
    for i, (_, refs) in enumerate(boxes):
        for r in refs:
            box_of.setdefault(r, i)
    placements.sort(key=lambda p: box_of.get(p[0], len(boxes)))
    cur_box, box_xy = None, None      # box_xy = [x0, y0, x_max, y_max] of the open box

    # draw the frame (2.54 mm outside its parts, dashed) and the title of the box just finished
    def close_box():
        if cur_box is None or cur_box >= len(boxes):
            return
        bx0, by0, bx1, by1 = box_xy
        items.append(f'(rectangle (start {fmt(bx0 - 2.54)} {fmt(by0 - 2.54)}) (end {fmt(bx1 + 2.54)} {fmt(by1 + 2.54)}) '
                     f'(stroke (width 0.254) (type dash)) (fill (type none)) (uuid {uid()}))')
        items.append(f'(text {q(boxes[cur_box][0])} (exclude_from_sim no) (at {fmt(bx0 - 2.54)} {fmt(by0 - 3.81)} 0) '
                     f'(effects (font (size 2 2) bold) (justify left bottom)) (uuid {uid()}))')

    # shelf packing, labels need room on the left/right of each symbol
    x, y, row_h = 25.4, 25.4, 0
    nc_set = set(nc)

    def label_room(pins, ref, angles):
        """Space a global label needs beyond its pin: ~0.85 mm per character at 1.27 mm text, plus the flag."""
        lens = [len(pinmap.get(ref, {}).get(p[0], "")) for p in pins if p[3] in angles]
        return max(lens, default=0) * 0.85 + 4

    for ref, val, sym, fp, unit, pins in placements:
        x0, x1, y0, y1 = bbox(pins)
        left, right = label_room(pins, ref, (0.0,)), label_room(pins, ref, (180.0,))
        right = max(right, max(len(val), len(ref)) * 0.85 + 3)      # Reference/Value text sits to the right
        up, down = label_room(pins, ref, (270.0,)), label_room(pins, ref, (90.0,))
        w, h = (x1 - x0) + left + right + 8, (y1 - y0) + up + down + 8
        grp = box_of.get(ref, len(boxes))
        if boxes and grp != cur_box:          # a new box starts on a fresh row, with room for its title
            close_box()
            x, y, row_h = 25.4, y + row_h + (10 if cur_box is not None else 5), 0
            cur_box, box_xy = grp, [x, y, x, y]
        # row full (20 mm right margin): start the next row
        if x + w > page_w - 20:
            x, y, row_h = 25.4, y + row_h, 0
        if boxes:
            box_xy[2], box_xy[3] = max(box_xy[2], x + w), max(box_xy[3], y + h)
        # symbol origin snapped to the grid, so every pin is on the grid
        X = round((x - x0 + left + 4) / GRID) * GRID
        Y = round((y + y1 + up + 4) / GRID) * GRID
        x += w
        row_h = max(row_h, h)
        lib_name = cache[sym][1]
        # Step 6: one symbol field (property) at an offset from the symbol origin
        fld = lambda k, v, dx, dy, hide=False: (
            f'(property {q(k)} {q(v)} (at {fmt(X + dx)} {fmt(Y + dy)} 0)' + (" (hide yes)" if hide else "") +
            ' (effects (font (size 1.27 1.27)) (justify left)))')
        in_bom = "no" if any(s in fp for s in BOARD_ONLY) else "yes"   # board copper ([bom] board_only, e.g. castellations), not a bought part
        lines = [f'(symbol (lib_id {lib_name}) (at {fmt(X)} {fmt(Y)} 0) (unit {unit}) (exclude_from_sim no) (in_bom {in_bom})'
                 f' (on_board yes) (dnp no) (uuid {keep_uuid.get((ref, unit)) or uid()})',
                 # Reference / Value beside the body, stacked about its centre, as KiCad's Autoplace Fields (O) does
                 # (Landon 2026-11-17), not at the pin ends. x1 is the right-most pin end (0 for a vertical 2-pin part).
                 fld("Reference", ref, max(x1, 0) + 2.54, -(y0 + y1) / 2 - 1.27),
                 fld("Value", val, max(x1, 0) + 2.54, -(y0 + y1) / 2 + 1.27),
                 fld("Footprint", fp, 0, 0, True),
                 fld("Datasheet", "", 0, 0, True)]
        if mpn_of(ref):
            lines += [fld("Manufacturer", mpn_of(ref)[0], 0, 0, True), fld("MPN", mpn_of(ref)[1], 0, 0, True)]
        lines += [f"(pin {q(p[0])} (uuid {uid()}))" for p in pins]
        lines.append(f'(instances (project {q(Path(root_sch).stem)} (path {q(inst_path)} (reference {q(ref)}) (unit {unit}))))')
        items.append(" ".join(lines) + ")")
        # a label or no-connect at each pin end (library y is up, sheet y is down, hence Y - py)
        for num, px, py, ang in pins:
            sx, sy = X + px, Y - py
            if (ref, num) in nc_set:
                items.append(f"(no_connect (at {fmt(sx)} {fmt(sy)}) (uuid {uid()}))")
                continue
            net = pinmap.get(ref, {}).get(num)
            if not net:
                continue
            # pin angle points into the body; the label points the other way, away from it
            la = (ang + 180) % 360
            just = "left" if la in (0, 90) else "right"
            items.append(f'(global_label {q(net)} (shape passive) (at {fmt(sx)} {fmt(sy)} {fmt(la)}) '
                         f'(effects (font (size 1.27 1.27)) (justify {just})) (uuid {uid()}))')
        y_end = y + row_h
    close_box()

    # Step 7
    # sanity: every netlist pin got a label
    placed = {(r, p[0]) for r, _, _, _, _, ps in placements for p in ps}
    missing = [f"{r}.{p}" for r, pins in pinmap.items() for p in pins if (r, p) not in placed]
    missing += [f"{r}.{p}" for r, p in nc if (r, p) not in placed]
    assert not missing, f"pins in the netlist but not on any placed symbol: {missing}"

    # Title block: the root's title + this sheet's heading from the doc (e.g. "Control Board: MCU (2xx)")
    tb = next((c for c in root if isinstance(c, list) and c[0] == "title_block"), None)
    title = next((uq(x[1]) for x in (tb or []) if isinstance(x, list) and x[0] == "title"), "")
    heading = " + ".join(re.search(rf"^## {s}\. (.+)$", Path(doc).read_text(encoding="utf-8"), re.M).group(1)
                         for s in sheet.split(","))
    keep = [dump(x) for x in (tb or []) if isinstance(x, list) and x[0] in ("rev", "comment")]
    head = (f'(kicad_sch (version 20260101) (generator "hw_gen_sheet") (generator_version "10.0") '
            f'(uuid {uid()}) (paper {q(paper)}) (title_block (title {q((title + ": " if title else "") + heading)}) '
            f'(comment 4 "Generated from the plaintext schematic by tools/gen_sheet_from_plaintext.py") ' + " ".join(keep) + ")")
    body = "\n".join([head, "(lib_symbols"] + [dump(s, 1) for s in cache.values()] + [")"] + items +
                     ['(sheet_instances (path "/" (page "1")))', ")"])
    # TODO: no ~*.lck check before overwriting the sheet (KiCad open on it would clobber this, or be clobbered)
    assert_closed(out_sch)          # refuse while KiCad has the project open
    # Reference / Value at the body's top left for box symbols (2026-12-17; fields_top_left.py);
    # two-pin parts keep the beside-the-body placement above
    import fields_top_left
    from flatten_sheets import parse as _parse, dump as _dump
    _root = _parse(body)
    fields_top_left.place_fields(_root)
    Path(out_sch).write_text(_dump(_root) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(placements)} placements, {sum(1 for i in items if i.startswith('(global_label'))} labels, "
          f"{len(nc)} no-connects -> {out_sch} ({paper}, rows to y={y_end:.0f} mm); "
          f"{sum(1 for r, _, _, _, u, _ in placements if (r, u) in keep_uuid)} symbols kept their UUIDs")


if __name__ == "__main__":
    main()
