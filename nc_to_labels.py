"""Give newly netted pins a label on a hand-arranged schematic, without regenerating it.

WHAT IT DOES
  When the plaintext schematic gives a net to a pin that the KiCad sheet still shows as a no-connect (or as a bare,
  unconnected pin), this swaps the no-connect flag for a global label of that net, pointing away from the pin like
  gen_sheet_from_plaintext.py draws them. Nothing else on the sheet moves, so a hand arrangement survives.
    - no-connect flag: the small X on a pin that tells KiCad "left open on purpose"
    - global label: a net-name tag; every global label with the same name anywhere in the design is the same net

  Pin positions come from the sheet's own lib_symbols cache (the copy of each symbol drawing saved inside the
  schematic file) and each symbol's position, rotation and mirror.

HOW TO RUN (from the project root)
  python tools/nc_to_labels.py <plaintext doc .md> <.kicad_sch> [--dry-run]
  Close the schematic in KiCad first; commit before and after.
  Afterwards: tools/color_labels.py, tools/netlist_diff.py and ERC.

PSEUDOCODE
  1. Read the doc's ```netlist blocks: each (ref, pin) -> net, plus the pins that must stay NC.
  2. Parse the sheet; compute every placed pin's sheet position and outward label angle.
  3. Self-check: before it writes, the tool checks its pin maths against every existing global label: each must sit
     exactly on a pin of its net, else it stops (a transform bug would put labels in the wrong place and quietly
     change connectivity).
  4. For each doc-netted pin with no label and no wire on it: queue a global label; remove the no-connect if any.
  5. Report pins the plaintext lists as NC but that have a label on the sheet: only reported (removing parts and
     wires is a judgement call; see the MN-04a one-off).
  6. Unless --dry-run (or nothing to add): write the sheet with the flags removed and the labels inserted.

History: first used for Board-M-STM32N6 MN-14 (2026-11-17).

Copied from Series-Infra tools/nc_to_labels.py (7e154ee) and generalized for the template (2026-11-24).
"""
import argparse, math, re, uuid
from collections import defaultdict
from pathlib import Path
from flatten_sheets import parse, dump, uq
from gen_sheet_from_plaintext import pins_of
from hwboard import assert_closed


# -----------------------------------------------------------------------------------------------------------------
# Step 1: the doc
# -----------------------------------------------------------------------------------------------------------------
def read_doc(path):
    """Every ```netlist block: ({(ref, pin): net}, {(ref, pin)} that must be NC)."""
    net_of, nc, name = {}, set(), None
    for block in re.findall(r"```netlist\n(.*?)```", Path(path).read_text(encoding="utf-8"), re.S):
        for line in block.splitlines():
            # "NAME: pins..." starts a net; an indented line continues the previous one
            m = re.match(r"^(\S[^:]*):\s*(.*)$", line)
            if m and not line.startswith(" "):
                name, rest = m.group(1).strip(), m.group(2)
            else:
                rest = line
            for p in rest.split():
                ref, pin = p.rsplit(".", 1)
                (nc.add((ref, pin)) if name == "NC" else net_of.__setitem__((ref, pin), name))
    return net_of, nc


def child(node, key):
    """First sub-list of a parsed S-expression node whose head is key, e.g. (at x y rot); None if absent."""
    return next((c for c in node if isinstance(c, list) and c[0] == key), None)


# -----------------------------------------------------------------------------------------------------------------
# Step 2: pin position on the sheet
# -----------------------------------------------------------------------------------------------------------------
def place(px, py, ang, X, Y, rot, mirror):
    """Library pin (y up) -> sheet point (y down) and the outward label angle, as KiCad draws the symbol:
    flip y, rotate by rot (counter-clockwise on screen), then mirror (x: about the horizontal axis, y: vertical)."""
    x, y = px, -py
    dx, dy = math.cos(math.radians(ang)), -math.sin(math.radians(ang))   # pin direction, toward the body
    a = math.radians(rot)
    r = lambda u, v: (u * math.cos(a) + v * math.sin(a), -u * math.sin(a) + v * math.cos(a))
    x, y = r(x, y)
    dx, dy = r(dx, dy)
    if mirror == "x":
        y, dy = -y, -dy
    elif mirror == "y":
        x, dx = -x, -dx
    la = round(math.degrees(math.atan2(dy, -dx))) % 360       # label points away from the body
    return round(X + x, 2), round(Y + y, 2), la


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-6
# -----------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("doc")
    ap.add_argument("sch")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    # Step 1
    net_of, nc_doc = read_doc(a.doc)

    # Step 2: parse the sheet; pin lists of every symbol drawing in its lib_symbols cache
    root = parse(Path(a.sch).read_text(encoding="utf-8"))
    libs = {uq(s[1]): pins_of(s) for s in child(root, "lib_symbols")[1:]}

    pins = {}   # (ref, pin) -> (x, y, label angle)
    for c in root:
        if not (isinstance(c, list) and c[0] == "symbol"):
            continue
        ref = next(uq(p[2]) for p in c if isinstance(p, list) and p[0] == "property" and uq(p[1]) == "Reference")
        if ref.startswith("#"):
            continue                                        # power symbols / PWR_FLAG
        at, unit, mir = child(c, "at"), child(c, "unit"), child(c, "mirror")
        X, Y, rot = float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0
        units = libs[uq(child(c, "lib_id")[1])]
        # pins common to all units (unit 0) + the pins of this placed unit
        for num, px, py, ang in units.get(0, []) + units.get(int(unit[1]) if unit else 1, []):
            pins[(ref, num)] = place(px, py, ang, X, Y, rot, mir[1] if mir else None)
    at_pt = defaultdict(list)                               # sheet point -> pins there
    for (ref, num), (x, y, _) in pins.items():
        at_pt[(x, y)].append((ref, num))

    # Step 3:
    # self-check: every existing global label must sit on a pin of its own net (or on a wire end: skipped)
    labels = [(uq(c[1]), round(float(child(c, "at")[1]), 2), round(float(child(c, "at")[2]), 2))
              for c in root if isinstance(c, list) and c[0] == "global_label"]
    on_pin = [(n, x, y) for n, x, y in labels if (x, y) in at_pt]
    bad = [(n, x, y, at_pt[(x, y)]) for n, x, y in on_pin if not any(net_of.get(k) == n for k in at_pt[(x, y)])]
    assert on_pin and not bad, f"pin maths disagree with existing labels ({len(bad)} of {len(on_pin)}): {bad[:5]}"
    print(f"self-check: {len(on_pin)} existing labels sit on a pin of their net")

    # Step 4: what's already at each point (labels, no-connect flags, wire ends)
    labelled = {(x, y) for _, x, y in labels}
    nc_pts = {(round(float(child(c, "at")[1]), 2), round(float(child(c, "at")[2]), 2)): c
              for c in root if isinstance(c, list) and c[0] == "no_connect"}
    wire_pts = {(round(float(p[1]), 2), round(float(p[2]), 2)) for c in root if isinstance(c, list) and c[0] == "wire"
                for p in child(c, "pts")[1:]}
    drop, add, report = set(), [], []
    for key, net in sorted(net_of.items()):
        if key not in pins:
            continue
        x, y, la = pins[key]
        if (x, y) in labelled or ((x, y) in wire_pts and (x, y) not in nc_pts):
            continue                     # already connected by a label or a wire
        if (x, y) in nc_pts:
            drop.add(id(nc_pts[(x, y)]))
        # text justified so it runs away from the pin
        # TODO: this global_label template is duplicated in sync_sheet.py; share one helper
        just = "left" if la in (0, 90) else "right"
        add.append(f'(global_label "{net}" (shape passive) (at {x:g} {y:g} {la}) (fields_autoplaced yes) '
                   f'(effects (font (size 1.27 1.27)) (justify {just})) (uuid "{uuid.uuid4()}"))')
        print(f"  {key[0]}.{key[1]} -> {net}" + ("  (was NC)" if (x, y) in nc_pts else ""))

    # Step 5: NC in the doc but labelled on the sheet: report only
    for key in sorted(nc_doc):
        if key in pins and pins[key][:2] in labelled:
            report.append(f"{key[0]}.{key[1]}")
    if report:
        print("NC in the plaintext but labelled on the sheet (not changed):", " ".join(report))
    print(f"{len(add)} labels to add, {len(drop)} no-connect flags to remove")
    if a.dry_run or not add:
        return

    # Step 6: re-serialise the sheet without the dropped flags; new labels go just before (sheet_instances ...)
    # TODO: no ~*.lck check before writing (the docstring says close KiCad, but nothing enforces it)
    kept = [dump(c) if isinstance(c, list) else c for c in root if not (isinstance(c, list) and id(c) in drop)]
    head = [k for k in kept if not k.startswith("(")]
    body = [k for k in kept if k.startswith("(")]
    i = next(n for n, k in enumerate(body) if k.startswith("(sheet_instances"))
    body[i:i] = add
    assert_closed(a.sch)          # refuse while KiCad has the project open
    Path(a.sch).write_text("(" + " ".join(head) + "\n" + "\n".join(body) + "\n)\n", encoding="utf-8", newline="\n")
    print("written: run color_labels.py, netlist_diff.py and ERC")


if __name__ == "__main__":
    main()
