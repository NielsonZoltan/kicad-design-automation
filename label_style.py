"""Final schematic label style: colour global labels by net group, shape them by direction, and (re)write a colour key.

WHAT IT DOES
  Every global label on the sheet gets the font colour of its net group and a shape that says which way the signal
  goes, seen from the board's main chip. Only label graphics change (shape and font colour); the connection point
  stays, so the netlist is unchanged. Re-runnable: it overwrites whatever shape / colour a label had.
  This is the FINAL pass, run once the sheet's arrangement is done; a working colour scheme used while rearranging
  (keep / wire colours) is overwritten by it.

HOW TO USE (KiCad closed; commit first)
  python tools/label_style.py --board hardware/<BOARD> [sheet.kicad_sch] [--dry] [--legend X Y]
    sheet     default: the board's root schematic
    --dry     report only, write nothing
    --legend  (re)write the colour key at X, Y mm: a title, one line per group in its colour, two shape lines. Its
              texts carry uuids starting 1abe1000, so a rerun replaces the old key instead of adding a second one.

CONVENTION (approved by Landon 2026-12-04 on FTDI-UART)
  Colour by net group:  power (194,0,0) red, ground (72,72,72) grey, usb (132,0,132) purple, uart (0,0,194) blue,
                        eeprom_clock (0,128,0) green, led_ctrl (194,97,0) orange (LEDs / reset).
  Shape = direction seen from the main chip:  input (into the chip), output (out of it), bidirectional (both ways),
                        passive (power, ground and anything without a direction).
  A label whose net matches no group keeps its colour and is listed as "no group".

CONFIG (board.toml)
  [schematic.labels]
  from_ref = "U201"                 # whose point of view the shapes take (default [board] main_ref)
  input = ["RXD", "CTS", "RESET"]   # exact net names; anything not listed is passive
  output = ["TXD", "DTR"]
  bidirectional = ["USB_DP", "USB_DN"]
  [[schematic.labels.groups]]       # one per group, in key order
  name = "power"                    # a convention name above gives its colour; or color = [r, g, b]
  nets = ['VBUS.*', '\\+5V']        # full-match regexes (TOML literal strings: '...')
  key = "Power: VBUS, +5V"          # the key line (default: the name)

PSEUDOCODE
  1. For each (global_label "NAME" ...): group = first group with a net regex that full-matches NAME.
  2. Replace its (shape ...) with the direction's shape; in its first (effects (font (size ..)) drop any (color ..)
     and add the group's colour.
  3. --legend: delete texts with the key's uuid prefix, insert the new key before (sheet_instances.

Generalized from the FTDI-UART board's tools/label_style.py (2026-12-04): per-board lists moved to board.toml;
refuses to write while KiCad holds a lock file in the sheet's folder. Same bytes on FTDI-UART.
"""
import argparse, re, sys
from pathlib import Path
from hwboard import assert_closed

sys.path.insert(0, str(Path(__file__).parent))

PALETTE = {"power": (194, 0, 0), "ground": (72, 72, 72), "usb": (132, 0, 132), "uart": (0, 0, 194),
           "eeprom_clock": (0, 128, 0), "led_ctrl": (194, 97, 0)}
SHAPES = ("input", "output", "bidirectional")
LEGEND_UUID = "1abe1000"


def text_block(s, x, y, col=None, size=1.27, bold=False, n=0):
    colour = "\n\t\t\t\t(color %d %d %d 1)" % col if col else ""
    b = "\n\t\t\t\t(bold yes)" if bold else ""
    return ('\t(text "%s"\n\t\t(exclude_from_sim no)\n\t\t(at %.2f %.2f 0)\n\t\t(effects\n\t\t\t(font\n\t\t\t\t(size %s %s)%s%s\n'
            '\t\t\t)\n\t\t\t(justify left bottom)\n\t\t)\n\t\t(uuid "%s-0000-4000-8000-%012d")\n\t)\n'
            % (s, x, y, size, size, b, colour, LEGEND_UUID, n))


def legend(t, x, y, groups, from_ref):
    """Drop any old key (uuid prefix LEGEND_UUID) and insert a new one before (sheet_instances."""
    t = re.sub(r'\t\(text "[^"]*"\n(?:\t\t.*\n)*?\t\t\(uuid "%s-[^"]*"\)\n\t\)\n' % LEGEND_UUID, "", t)
    out = [text_block("Label key", x, y, size=1.5, bold=True, n=0)]
    for i, g in enumerate(groups, 1):
        out.append(text_block(g["key"], x, y + 2.54 * i, g["color"], n=i))
    shape_text = [f"Shape = direction seen from {from_ref}:", "input, output, bidirectional; passive = power / none"]
    for j, s in enumerate(shape_text):
        out.append(text_block(s, x, y + 2.54 * (len(groups) + 1.5 + j), n=99 + j))
    i = t.rindex("\t(sheet_instances")
    return t[:i] + "".join(out) + t[i:]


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
    shape = {s: set(c.get(s, [])) for s in SHAPES}
    return groups, shape, c.get("from_ref", board.main_ref)


def style(t, groups, shape):
    out, pos, n, unknown = [], 0, 0, set()
    for m in re.finditer(r'\(global_label "((?:[^"\\]|\\.)*)"', t):
        s, name = m.start(), m.group(1)
        g = next((g for g in groups if any(re.fullmatch(p, name) for p in g["nets"])), None)
        col = g["color"] if g else None
        if g is None:
            unknown.add(name)
        sm = re.compile(r"\(shape [a-z_]+\)").search(t, s)
        em = re.compile(r"\(effects\s*\(font\s*\(size ([\d.]+) ([\d.]+)\)(\s*\(color [\d.]+ [\d.]+ [\d.]+ [\d.]+\))?").search(t, s)
        assert sm and em and sm.start() < em.start(), name
        out.append(t[pos:sm.start()])
        out.append("(shape %s)" % next((k for k in SHAPES if name in shape[k]), "passive"))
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
    return "".join(out), n, unknown


def main():
    from hwboard import load
    board, args = load()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sheet", nargs="?", default=str(board.sch))
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--legend", nargs=2, type=float, metavar=("X", "Y"))
    a = ap.parse_args(args)
    groups, shape, from_ref = load_cfg(board)
    path = Path(a.sheet)
    t = path.read_text(encoding="utf-8", newline="")
    new, n, unknown = style(t, groups, shape)
    if a.legend:
        new = legend(new, *a.legend, groups, from_ref)
    print("labels styled:", n, "| no group (left uncoloured):", sorted(unknown) or "none")
    if a.dry:
        return
    locks = sorted(p.name for p in path.parent.glob("~*.lck"))
    if locks:
        sys.exit(f"KiCad has this project open ({', '.join(locks)}): close it, then rerun. Nothing written.")
    assert_closed(path)          # refuse while KiCad has the project open
    path.write_text(new, encoding="utf-8", newline="")


if __name__ == "__main__":
    main()
