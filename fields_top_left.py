"""Put each box symbol's Reference and Value at the top left of its body (Reference above Value, left-justified).

WHAT IT DOES
  A "box symbol" is one whose library drawing has a rectangle body (ICs, connectors, modules). KiCad's own Autoplace
  Fields puts their Reference / Value at the right middle; the owner prefers them stacked just above the body's top-left
  corner, (2026-12-17). Two-pin parts (R, C, L, D) have no rectangle and are
  left alone. sync_sheet.py and gen_sheet_from_plaintext.py call place_fields() for the symbols they draw, so new parts
  come out this way too.

HOW TO RUN (from a board repo, schematic closed in KiCad)
  python tools/fields_top_left.py <.kicad_sch> [--refs U506,U401] [--dry-run]
  then: kicad-cli sch upgrade --force <.kicad_sch> (re-indents the one-line output), netlist_diff.py (fields only:
  expect diff 0)

PSEUDOCODE
  1. Parse the sheet; for every placed symbol (optionally only --refs), find its unit's rectangle(s) in lib_symbols
     (unit 0 = drawn for every unit, plus the placed unit).
  2. Transform the rectangle corners to the sheet (library y up, sheet y down; rotation / mirror as KiCad draws).
  3. Reference at (left, top - 3.81), Value at (left, top - 1.27), angle 0, justify left; hidden fields untouched.
  4. Write the sheet (unless --dry-run).

RULES / LIMITS
  Rotated (90 / 270) or mirrored symbols are skipped and listed: KiCad stores their field angles relative to the
  symbol, so they need a person (or a later version of this tool). Refuses to write while a ~*.lck exists.
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flatten_sheets import parse, dump, uq  # noqa: E402
from nc_to_labels import child, place       # noqa: E402

REF_DY, VAL_DY = -3.81, -1.27     # mm above the body's top edge (2.54 mm line pitch at 1.27 mm text)


def unit_rects(libsym):
    """{unit: [(x0, y0, x1, y1), ...]} of the rectangles in a lib_symbols entry (library coords, y up); a symbol with
    fewer than 3 pins in all (R, C, L, D: KiCad draws R as a rectangle too) gets {}."""
    if sum(1 for sub in libsym[2:] if isinstance(sub, list) and sub[0] == "symbol"
           for g in sub if isinstance(g, list) and g[0] == "pin") < 3:
        return {}
    out = {}
    for sub in libsym[2:]:
        if not (isinstance(sub, list) and sub[0] == "symbol"):
            continue
        m = re.search(r"_(\d+)_(\d+)$", uq(sub[1]))
        u = int(m.group(1)) if m else 0
        for g in sub:
            if isinstance(g, list) and g[0] == "rectangle":
                s, e = child(g, "start"), child(g, "end")
                out.setdefault(u, []).append((float(s[1]), float(s[2]), float(e[1]), float(e[2])))
    return out


def _prop(sym, key):
    return next((p for p in sym if isinstance(p, list) and p[0] == "property" and uq(p[1]) == key), None)


def _set_field(p, x, y):
    at = child(p, "at")
    at[1:] = [f"{x:g}", f"{y:g}", "0"]
    eff = child(p, "effects")
    if eff is None:
        p.append(parse("(effects (font (size 1.27 1.27)) (justify left))")[0]); return
    j = child(eff, "justify")
    if j is None:
        eff.append(["justify", "left"])
    else:
        j[1:] = ["left"] + [t for t in j[1:] if t in ("top", "bottom")]


def place_fields(root, refs=None):
    """Move Reference / Value of box symbols in a parsed sheet; returns (moved refs, skipped refs with reason)."""
    libsec = child(root, "lib_symbols")
    rects = {uq(s[1]): unit_rects(s) for s in libsec[1:] if isinstance(s, list)}
    moved, skipped = [], []
    for c in root:
        if not (isinstance(c, list) and c[0] == "symbol" and child(c, "lib_id")):
            continue
        rp = _prop(c, "Reference")
        ref = uq(rp[2]) if rp else "?"
        if ref.startswith("#") or (refs and ref not in refs):
            continue
        unit = int(child(c, "unit")[1]) if child(c, "unit") else 1
        ur = rects.get(uq(child(c, "lib_id")[1]), {})
        rs = ur.get(0, []) + ur.get(unit, [])
        if not rs:
            continue
        at, mir = child(c, "at"), child(c, "mirror")
        rot = float(at[3]) if len(at) > 3 else 0.0
        if rot % 360 or mir:
            skipped.append(f"{ref} (rotated {rot:g}{' / mirrored ' + mir[1] if mir else ''})")
            continue
        pts = [place(x, y, 0, float(at[1]), float(at[2]), rot, None)[:2] for r in rs for x, y in ((r[0], r[1]), (r[2], r[3]))]
        left, top = min(p[0] for p in pts), min(p[1] for p in pts)
        _set_field(rp, left, round(top + REF_DY, 2))
        vp = _prop(c, "Value")
        if vp is not None:
            _set_field(vp, left, round(top + VAL_DY, 2))
        moved.append(ref)
    return moved, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sch")
    ap.add_argument("--refs", help="comma list; default every box symbol")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    p = Path(a.sch)
    if list(p.parent.glob(f"~{p.name}*.lck")):
        raise SystemExit(f"{p.name} is open in KiCad (lock file): close it first")
    root = parse(p.read_text(encoding="utf-8"))
    moved, skipped = place_fields(root, set(a.refs.split(",")) if a.refs else None)
    print(f"{len(moved)} symbols: Reference / Value moved to the body's top left")
    if skipped:
        print("skipped (place by hand):", ", ".join(skipped))
    if not a.dry_run:
        p.write_text(dump(root) + "\n", encoding="utf-8", newline="\n")
        print("written: run kicad-cli sch upgrade --force, then netlist_diff.py")


if __name__ == "__main__":
    main()
