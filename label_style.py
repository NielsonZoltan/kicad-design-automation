"""Final schematic label style: colour global labels by net group, shape them by direction, and (re)write a colour key.

WHAT IT DOES
  Every global label on the sheet gets the font colour of its net group and a shape (arrow) that says which way the
  signal goes, AS SEEN FROM THE BLOCK THE LABEL SITS IN. Only label graphics change (shape and font colour); the
  connection point stays, so the netlist is unchanged. Re-runnable: it overwrites whatever shape / colour a label had.
  This is the FINAL pass, run once the sheet's arrangement is done; a working colour scheme used while rearranging
  (keep / wire colours) is overwritten by it.

HOW TO USE (KiCad closed; commit first)
  python tools/label_style.py --board hardware/<BOARD> [sheet.kicad_sch] [--dry] [--legend [X Y]]
    sheet     default: the board's root schematic
    --dry     report only, write nothing
    --legend  (re)write the colour key. With X Y (mm): one column there, a title, one line per group in its colour,
              three arrow lines. Without X Y: only the words of the key already on the sheet; its lines stay where you
              put them. The key's texts carry uuids starting 1abe1000, so a rerun never adds a second key.

CONVENTION (colours approved by Landon 2026-12-04 on FTDI-UART; arrow rule by Landon 2026-12-29, it replaces
"as seen from the main chip")
  Colour by net group:  power (194,0,0) red, ground (72,72,72) grey, usb (132,0,132) purple, uart (0,0,194) blue,
                        eeprom_clock (0,128,0) green, led_ctrl (194,97,0) orange (LEDs / reset).
  Arrow = as seen from the block (dashed box) the label sits in. Picture a wire from the label to the main chip: the
  arrow follows the signal along it.
    input          the signal comes into this block
    output         it leaves this block
    bidirectional  both ways, on every copy of the label
    passive        no arrow: power, ground, or no clear direction
  So a net the main chip drives is an output at the chip and an input everywhere else, and the other way round.
  A label whose net matches no group keeps its colour and is listed as "no group".

CONFIG (board.toml)
  [schematic.labels]
  from_ref = "U201"                 # the main chip (default [board] main_ref)
  # nets on the main chip, named by the direction AT THE CHIP; every other copy gets the opposite
  input = ["RXD", "CTS", "RESET"]   # exact net names
  output = ["TXD", "DTR"]
  bidirectional = ["USB_DP", "USB_DN"]          # any net, on the main chip or not
  [schematic.labels.source]         # nets that don't reach the main chip: the part(s) the signal comes from
  TX_BUF = ["U301"]                 # labels in U301's block are outputs, all others inputs
  [schematic.labels.exceptions]     # single labels, "NET@REF" = the label wired to a pin of REF; wins over the above
  "TX_BUF@C301" = "passive"
  [[schematic.labels.groups]]       # one per group, in key order
  name = "power"                    # a convention name above gives its colour; or color = [r, g, b]
  nets = ['VBUS.*', '\\+5V']        # full-match regexes (TOML literal strings: '...')
  key = "Power: VBUS, +5V"          # the key line (default: the name)
  Anything not listed is passive.

BLOCKS
  A block is a dashed rectangle drawn on the sheet; the smallest one around a label or a part counts. Where no box is
  drawn, only the labels wired to the part itself belong to it. Works on one sheet at a time (no sub-sheets).

REPORT (read it: the tool can't know a direction nobody wrote down)
  listed but not on the sheet, listed as a main-chip net but not wired to it, and the passive nets that join two or
  more blocks (each should be power, ground or a net without a clear direction).

PSEUDOCODE
  1. Parse the sheet: pin positions, wires, dashed boxes. For each label: the pins on its wire, and its block.
  2. For each (global_label "NAME" ...): group = first group with a net regex that full-matches NAME.
     shape = its exception, else bidirectional, else from the chip lists or the source table (see CONFIG).
  3. Replace its (shape ...); in its first (effects (font (size ..)) drop any (color ..) and add the group's colour.
  4. --legend: rewrite the key.

Generalized from the FTDI-UART board's tools/label_style.py (2026-12-04): per-board lists moved to board.toml;
refuses to write while KiCad holds a lock file in the sheet's folder.
"""
import argparse, re, sys
from pathlib import Path
from flatten_sheets import parse, uq
from gen_sheet_from_plaintext import pins_of
from hwboard import assert_closed
from nc_to_labels import child, place

sys.path.insert(0, str(Path(__file__).parent))

PALETTE = {"power": (194, 0, 0), "ground": (72, 72, 72), "usb": (132, 0, 132), "uart": (0, 0, 194),
           "eeprom_clock": (0, 128, 0), "led_ctrl": (194, 97, 0)}
SHAPES = ("input", "output", "bidirectional")
OPPOSITE = {"input": "output", "output": "input"}
LEGEND_UUID = "1abe1000"
ARROW_TEXT = ["Arrow = as seen from the block the label sits in:", "in / out of the block, or both ways (bidirectional)",
              "No arrow = power, ground, or no clear direction"]


# -----------------------------------------------------------------------------------------------------------------
# Step 1: which pins and which block each label belongs to
# -----------------------------------------------------------------------------------------------------------------
def geometry(t):
    """uuid of each global label -> (refs of the parts on its wire, block); ref -> blocks its units sit in."""
    root = parse(t)
    items = lambda kind: [c for c in root if isinstance(c, list) and c[0] == kind]
    xy = lambda n: (round(float(n[1]), 2), round(float(n[2]), 2))
    boxes = []
    for r in items("rectangle"):
        if child(child(r, "stroke"), "type")[1] == "dash":
            (x0, y0), (x1, y1) = xy(child(r, "start")), xy(child(r, "end"))
            boxes.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))

    def block(p):
        around = [b for b in boxes if b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3]]
        return min(around, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=None)

    libs = {uq(s[1]): pins_of(s) for s in child(root, "lib_symbols")[1:]}
    pins, home = [], {}                                     # [(ref, point)], ref -> {block}
    for c in items("symbol"):
        ref = next(uq(p[2]) for p in c if isinstance(p, list) and p[0] == "property" and uq(p[1]) == "Reference")
        if ref.startswith("#"):
            continue                                        # power symbols / PWR_FLAG
        at, unit, mir = child(c, "at"), child(c, "unit"), child(c, "mirror")
        home.setdefault(ref, set()).add(block(xy(at)))
        units = libs[uq((child(c, "lib_name") or child(c, "lib_id"))[1])]
        for num, px, py, ang in units.get(0, []) + units.get(int(unit[1]) if unit else 1, []):
            x, y, _ = place(px, py, ang, float(at[1]), float(at[2]), float(at[3]), mir[1] if mir else None)
            pins.append((ref, (x, y)))
    labels = [(uq(child(c, "uuid")[1]), xy(child(c, "at"))) for c in items("global_label")]

    # wires: union-find over wire ends, plus every pin, label and junction dot that lies on a wire
    up = {}

    def top(p):
        up.setdefault(p, p)
        while up[p] != p:
            p = up[p]
        return p

    dots = {p for _, p in pins} | {p for _, p in labels} | {xy(child(j, "at")) for j in items("junction")}
    for w in items("wire"):
        pts = [xy(p) for p in child(w, "pts")[1:]]
        for a, b in zip(pts, pts[1:]):
            up[top(a)] = top(b)
            for p in dots:
                if min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1]) \
                        and abs((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) < 1e-6:
                    up[top(p)] = top(a)
    on = {}
    for ref, p in pins:
        on.setdefault(top(p), set()).add(ref)
    return {u: (on.get(top(p), set()), block(p)) for u, p in labels}, home


def text_block(s, x, y, col=None, size=1.27, bold=False, n=0):
    colour = "\n\t\t\t\t(color %d %d %d 1)" % col if col else ""
    b = "\n\t\t\t\t(bold yes)" if bold else ""
    return ('\t(text "%s"\n\t\t(exclude_from_sim no)\n\t\t(at %.2f %.2f 0)\n\t\t(effects\n\t\t\t(font\n\t\t\t\t(size %s %s)%s%s\n'
            '\t\t\t)\n\t\t\t(justify left bottom)\n\t\t)\n\t\t(uuid "%s-0000-4000-8000-%012d")\n\t)\n'
            % (s, x, y, size, size, b, colour, LEGEND_UUID, n))


KEY_TEXT = r'\t\(text "[^"]*"\r?\n(?:\t\t.*\r?\n)*?\t\t\(uuid "%s-%s"\)\r?\n\t\)\r?\n'


def eol(block, t):
    """KiCad on Windows saves CRLF: match the file."""
    return block.replace("\n", "\r\n") if "\r\n" in t else block


def legend(t, x, y, groups):
    """Drop any old key (uuid prefix LEGEND_UUID) and insert a new one before (sheet_instances."""
    t = re.sub(KEY_TEXT % (LEGEND_UUID, '[^"]*'), "", t)
    out = [text_block("Label key", x, y, size=1.5, bold=True, n=0)]
    for i, g in enumerate(groups, 1):
        out.append(text_block(g["key"], x, y + 2.54 * i, g["color"], n=i))
    for j, s in enumerate(ARROW_TEXT):
        out.append(text_block(s, x, y + 2.54 * (len(groups) + 1.5 + j), n=99 + j))
    i = t.rindex("\t(sheet_instances")
    return t[:i] + eol("".join(out), t) + t[i:]


def legend_words(t, groups):
    """New words for the key already on the sheet, line by line; positions stay. The third arrow line (new 2026-12-29)
    goes below the second if the sheet doesn't have it yet."""
    find = lambda n: re.search(KEY_TEXT % (LEGEND_UUID, "0000-4000-8000-%012d" % n), t)
    at = lambda n: [float(v) for v in re.search(r"\(at (\S+) (\S+)", find(n).group(0)).groups()]
    if find(99) and find(100) and not find(101):
        (_, y0), (x, y), i = at(99), at(100), find(100).end()
        t = t[:i] + eol(text_block("", x, 2 * y - y0, n=101), t) + t[i:]
    for n, words in [(i, g["key"]) for i, g in enumerate(groups, 1)] + [(99 + j, s) for j, s in enumerate(ARROW_TEXT)]:
        m = find(n)
        if not m:
            sys.exit(f"--legend without X Y: key line {n} ({words!r}) isn't on the sheet, give X Y to write the key anew")
        t = t[:m.start()] + re.sub(r'"[^"]*"', lambda _: '"%s"' % words, m.group(0), count=1) + t[m.end():]
    return t


def load_cfg(board):
    c = board.cfg.get("schematic", {}).get("labels")
    if not c or not c.get("groups"):
        sys.exit(f"{board.file}: need [schematic.labels] with [[schematic.labels.groups]] (see label_style.py)")
    groups = []
    for g in c["groups"]:
        col = tuple(g["color"]) if "color" in g else PALETTE.get(g["name"])
        if col is None:
            sys.exit(f"group {g['name']!r}: not a convention name ({', '.join(PALETTE)}): give color = [r, g, b]")
        groups.append({"name": g["name"], "color": col, "nets": g["nets"], "key": g.get("key", g["name"])})
    direction = {s: set(c.get(s, [])) for s in SHAPES}
    direction["source"] = {n: {r} if isinstance(r, str) else set(r) for n, r in c.get("source", {}).items()}
    direction["exceptions"] = c.get("exceptions", {})
    twice = [n for n in set().union(*(direction[s] for s in SHAPES), direction["source"])
             if sum(n in direction[k] for k in (*SHAPES, "source")) > 1]
    if twice:
        sys.exit(f"{board.file}: listed in more than one direction: {sorted(twice)}")
    bad = [k for k, v in direction["exceptions"].items() if "@" not in k or v not in (*SHAPES, "passive")]
    if bad:
        sys.exit(f"{board.file}: exceptions need \"NET@REF\" = input / output / bidirectional / passive: {bad}")
    return groups, direction, c.get("from_ref", board.main_ref)


def shape_of(name, refs, block, d, home, chip):
    """Step 2: the label's shape as seen from its block."""
    for r in sorted(refs):
        if f"{name}@{r}" in d["exceptions"]:
            return d["exceptions"][f"{name}@{r}"]
    # a part's own labels, and the other labels in the box it is drawn in
    at = lambda parts: bool(refs & parts) or (block is not None and any(block in home.get(p, ()) for p in parts))
    if name in d["bidirectional"]:
        return "bidirectional"
    for s in ("input", "output"):
        if name in d[s]:
            return s if at({chip}) else OPPOSITE[s]
    if name in d["source"]:
        return "output" if at(d["source"][name]) else "input"
    return "passive"


def style(t, groups, d, chip):
    where, home = geometry(t)
    out, pos, n, unknown, seen = [], 0, 0, set(), {}
    for m in re.finditer(r'\(global_label "((?:[^"\\]|\\.)*)"', t):
        s, name = m.start(), m.group(1)
        g = next((g for g in groups if any(re.fullmatch(p, name) for p in g["nets"])), None)
        col = g["color"] if g else None
        if g is None:
            unknown.add(name)
        sm = re.compile(r"\(shape [a-z_]+\)").search(t, s)
        em = re.compile(r"\(effects\s*\(font\s*\(size ([\d.]+) ([\d.]+)\)(\s*\(color [\d.]+ [\d.]+ [\d.]+ [\d.]+\))?").search(t, s)
        um = re.compile(r'\(uuid "([^"]+)"\)').search(t, s)
        assert sm and em and um and sm.start() < em.start(), name
        refs, block = where[um.group(1)]
        shape = shape_of(name, refs, block, d, home, chip)
        seen.setdefault(name, []).append((shape, refs, block, g["name"] if g else None))
        out.append(t[pos:sm.start()])
        out.append("(shape %s)" % shape)
        out.append(t[sm.end():em.start()])
        f = t.index("(font", em.start())
        ind = t[f + 5:t.index("(size", em.start())]
        eff = "(effects%s(font%s(size %s %s)" % (t[em.start() + 8:f], ind, em.group(1), em.group(2))
        if col:
            eff += "%s(color %d %d %d 1)" % (ind, *col)
        out.append(eff)
        pos = em.end()
        n += 1
    out.append(t[pos:])
    return "".join(out), n, unknown, seen


def report(seen, unknown, n, d, chip):
    print("labels styled:", n, "| no group (left uncoloured):", sorted(unknown) or "none")
    count = {}
    for ls in seen.values():
        for shape, *_ in ls:
            count[shape] = count.get(shape, 0) + 1
    print("shapes:", ", ".join(f"{count.get(s, 0)} {s}" for s in (*SHAPES, "passive")))
    listed = set().union(*(d[s] for s in SHAPES), d["source"])
    print("listed, not on the sheet:", sorted(listed - set(seen)) or "none")
    print(f"listed as a {chip} net, not wired to it:",
          sorted(x for x in d["input"] | d["output"] if x in seen and not any(chip in l[1] for l in seen[x])) or "none")
    print("source part not on the net:",
          sorted(x for x, r in d["source"].items() if x in seen and not r & set().union(*(l[1] for l in seen[x]))) or "none")
    print("exceptions that match no label:",
          sorted(k for k in d["exceptions"] if not any(k.split("@", 1)[1] in l[1] for l in seen.get(k.split("@", 1)[0], []))) or "none")
    joins = {}
    for name, ls in seen.items():
        if len({l[2] for l in ls}) > 1 and any(l[0] == "passive" for l in ls):
            joins.setdefault(ls[0][3] or "no group", []).append(name)
    print("passive nets that join blocks (should be power, ground or no clear direction):")
    for g, names in joins.items():
        print(f"  {g}: {' '.join(sorted(names))}")


def main():
    from hwboard import load
    board, args = load()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sheet", nargs="?", default=str(board.sch))
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--legend", nargs="*", type=float, metavar=("X", "Y"))
    a = ap.parse_args(args)
    if a.legend is not None and len(a.legend) not in (0, 2):
        ap.error("--legend takes X Y, or nothing")
    groups, d, chip = load_cfg(board)
    path = Path(a.sheet)
    t = path.read_text(encoding="utf-8", newline="")
    new, n, unknown, seen = style(t, groups, d, chip)
    if a.legend:
        new = legend(new, *a.legend, groups)
    elif a.legend is not None:
        new = legend_words(new, groups)
    report(seen, unknown, n, d, chip)
    if a.dry:
        return
    locks = sorted(p.name for p in path.parent.glob("~*.lck"))
    if locks:
        sys.exit(f"KiCad has this project open ({', '.join(locks)}): close it, then rerun. Nothing written.")
    assert_closed(path)          # refuse while KiCad has the project open
    path.write_text(new, encoding="utf-8", newline="")


if __name__ == "__main__":
    main()
