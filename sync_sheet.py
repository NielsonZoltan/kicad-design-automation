"""Bring a hand-arranged schematic in line with its plaintext doc, without regenerating it.

WHAT IT DOES
  The plaintext schematic doc is the source of truth for connections; the KiCad sheet was arranged by hand. When the
  doc changes (a part removed, a pin given a net, a different MCU package), regenerating the sheet would throw the
  hand arrangement away. This tool edits only the pins and parts that changed, using global labels (net-name tags
  that connect by name) and no-connect flags (the X marking a pin left open on purpose).

HOW TO RUN (from a board repo; the tool lives in the Series-Infra submodule)
  python tools/sync_sheet.py <plaintext doc .md> <.kicad_sch> [--swap U201=NZ:NewSymbol --symlib lib/symbols/NZ.kicad_sym]
                                   [--dry-run]
  (the original form, from inside infra/: python tools/sync_sheet.py <doc .md> <.kicad_sch> [--swap ... --symlib ...] [--dry-run])
  --swap REF=Lib:Name  repeatable; --symlib is the symbol library file holding the --swap symbols
  --dry-run            print what would change, write nothing

PSEUDOCODE
  0. Read the doc (nets, NC pins, parts table) and the sheet; self-check the pin maths against existing labels.
Steps that touch only what has to change; everything else on the sheet stays where the engineer put it.
1. --swap REF=Lib:Name: give every unit of REF a new library symbol (e.g. a different package of the same MCU), at the
   same position. Labels and no-connect flags on the old pins are removed first; the pins are re-labelled in step 3.
   Value and Footprint follow the doc's parts table.
2. Prune: symbols whose reference is no longer in the doc are removed, with the labels and flags on their pins.
2b. Add (2026-12-07): parts in the doc's parts tables that aren't on the sheet are drawn (every unit, as
   gen_sheet_from_plaintext draws them) into a dashed "NEW PARTS" box right of everything else; step 3 labels their
   pins. Drag them into place and delete the box. --no-add skips it.
3. Sync every pin with the doc: a netted pin gets a global label of its net (replacing a no-connect flag or a label of
   another name); a pin the doc lists as NC gets a no-connect flag (replacing a label). Pins reached by a wire are left
   alone (netlist_diff checks them).
4. Values and footprints follow the doc's parts table; a row marked DNP sets the symbol's do-not-populate flag.
5. Unless --dry-run: write the sheet, new labels / flags inserted before (sheet_instances ...).

RULES
Steps 1 and 2 refuse to remove a wire end: wired pins need a person. The pin maths is checked against the existing
labels first, as in tools/nc_to_labels.py. Afterwards: tools/color_labels.py, tools/netlist_diff.py, ERC.
Close the schematic in KiCad first: the tool refuses to write while a ~*.lck exists (hwboard.assert_closed); commit before and after. First used for Board-M-STM32N6's
VFBGA178 branch (2026-11-17).
"""
import argparse, re, uuid
from collections import defaultdict
from pathlib import Path
from flatten_sheets import parse, dump, uq
import datetime
import gen_sheet_from_plaintext as gen
from gen_sheet_from_plaintext import pins_of
from nc_to_labels import read_doc, child, place
from hwboard import assert_closed
import fields_top_left

# a point rounded to 0.01 mm, so float noise can't stop two coordinates matching
R2 = lambda x, y: (round(float(x), 2), round(float(y), 2))


# ---------------------------------------------------------------------------------------------------------------
# Helpers: symbol fields and the doc's parts table
# ---------------------------------------------------------------------------------------------------------------
# a symbol's (property "key" "value" ...) node, or None
def prop(node, key):
    return next((p for p in node if isinstance(p, list) and p[0] == "property" and uq(p[1]) == key), None)


DNP_REFS = set()   # refs whose doc row is marked DNP (notes start with "DNP" or the value says DNP)


def doc_parts(path):
    """{ref: (value, lib_id, footprint)} from the doc's parts tables (ranges like C201–C217 expanded)."""
    out = {}
    for refs, val, sym, fp, note in re.findall(r"^\| (.+?) \| (.+?) \| `(.+?)` \| `(.*?)` \|([^\n]*)", Path(path).read_text(encoding="utf-8"), re.M):
        # a range "C201–C217" expands to every ref; otherwise a comma list, with "(...)" notes removed
        m = re.match(r"([A-Z#]+)(\d+)–[A-Z#]+(\d+)", refs)
        names = ([f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)] if m
                 else [r.strip() for r in re.sub(r"\(.*?\)", "", refs).split(",")])
        for r in names:
            out[r] = (re.sub(r"\*\*|`", "", val).strip(), sym, fp)
            if re.match(r"\s*\**DNP\b", note) or re.search(r"\bDNP\b", val):
                DNP_REFS.add(r)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Main: steps 0-5
# ---------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("doc")
    ap.add_argument("sch")
    ap.add_argument("--swap", action="append", default=[], help="REF=Lib:Name (repeatable)")
    ap.add_argument("--symlib", help="symbol library file holding the --swap symbols")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-add", action="store_true", help="don't add parts the doc has but the sheet doesn't (step 2b)")
    a = ap.parse_args()
    # Step 0: the doc (nets, NC pins, parts) and the sheet
    net_of, nc_doc = read_doc(a.doc)
    parts = doc_parts(a.doc)
    # every ref the doc still mentions anywhere (a symbol not in here is pruned in step 2)
    doc_refs = {r for r, _ in net_of} | {r for r, _ in nc_doc} | set(parts)
    root = parse(Path(a.sch).read_text(encoding="utf-8"))
    libsec = child(root, "lib_symbols")

    # pin lists of every symbol drawing in the sheet's lib_symbols cache
    def lib_pins():
        return {uq(s[1]): pins_of(s) for s in libsec[1:]}

    # {pin number: (x, y, label angle)} for one placed symbol (its unit's pins + pins shared by all units)
    def symbol_pins(c, libs):
        at, unit, mir = child(c, "at"), child(c, "unit"), child(c, "mirror")
        units = libs[uq(child(c, "lib_id")[1])]
        u = int(unit[1]) if unit else 1
        return {num: place(px, py, ang, float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0, mir[1] if mir else None)
                for num, px, py, ang in units.get(0, []) + units.get(u, [])}

    syms = [c for c in root if isinstance(c, list) and c[0] == "symbol"]
    ref_of = lambda c: uq(prop(c, "Reference")[2])
    libs = lib_pins()

    # self-check of the pin maths on the sheet as it is
    # (same idea as nc_to_labels.py: a label sitting on a pin must carry that pin's doc net, or be pending)
    pin_at = {}
    for c in syms:
        for num, (x, y, _) in symbol_pins(c, libs).items():
            pin_at[(x, y)] = (ref_of(c), num)
    labels = [c for c in root if isinstance(c, list) and c[0] in ("global_label", "label")]
    on_pin = [c for c in labels if R2(*child(c, "at")[1:3]) in pin_at]
    bad = [uq(c[1]) for c in on_pin if net_of.get(pin_at[R2(*child(c, "at")[1:3])]) not in (uq(c[1]), None)
           and pin_at[R2(*child(c, "at")[1:3])] not in nc_doc]
    print(f"self-check: {len(on_pin)} labels on pins; {len(bad)} name changes pending (step 3 handles them)")

    # wire end points: pins touched by a wire are never edited here (a person must decide)
    wire_pts = {R2(p[1], p[2]) for c in root if isinstance(c, list) and c[0] == "wire" for p in child(c, "pts")[1:]}
    drop_pts, drop_ids, log = set(), set(), []

    # 1. swap
    # QOL: --swap without --symlib fails inside Path(None); check the pair up front
    for spec in a.swap:
        ref, new = spec.split("=", 1)
        name = new.split(":", 1)[1]
        # OPTIMIZE: the symbol library is re-read and re-parsed for every --swap; parse it once before the loop
        lib = parse(Path(a.symlib).read_text(encoding="utf-8"))
        sdef = next(s for s in lib[1:] if isinstance(s, list) and s[0] == "symbol" and uq(s[1]) == name)
        if new not in {uq(s[1]) for s in libsec[1:]}:
            # copy the drawing into the sheet's lib_symbols cache under its full "Lib:Name" id
            sdef = parse(dump(sdef))
            sdef[1] = f'"{new}"'
            libsec.append(sdef)
        for c in syms:
            if ref_of(c) != ref:
                continue
            old = symbol_pins(c, libs)
            # TODO: dead line (always an empty list, never used); remove it
            ends = [p for p, *_ in old.values() if False]
            pts = {(x, y) for x, y, _ in old.values()}
            assert not (pts & wire_pts), f"{ref}: wires end on its pins; swap by hand"
            drop_pts |= pts
            child(c, "lib_id")[1] = f'"{new}"'
            # drop the old per-pin entries; step 3 adds fresh ones for the new symbol's pins
            c[:] = [x for x in c if not (isinstance(x, list) and x[0] == "pin")]
            if ref in parts:
                val, _, fp = parts[ref]
                prop(c, "Value")[2] = f'"{val}"'
                prop(c, "Footprint")[2] = f'"{fp}"'
        log.append(f"swapped {ref} -> {new}")
    libs = lib_pins()

    # 2. prune parts the doc no longer has
    for c in syms:
        r = ref_of(c)
        if r.startswith("#") or r in doc_refs:
            continue
        pts = {(x, y) for x, y, _ in symbol_pins(c, libs).values()}
        assert not (pts & wire_pts), f"{r}: wires end on its pins; remove by hand"
        drop_pts |= pts
        drop_ids.add(id(c))
        log.append(f"removed {r} ({uq(prop(c, 'Value')[2])})")
    # remove pruned symbols, and every label / no-connect sitting on a pin of a swapped or pruned part
    root[:] = [c for c in root if not (isinstance(c, list) and (id(c) in drop_ids or
               (c[0] in ("global_label", "label", "no_connect") and R2(*child(c, "at")[1:3]) in drop_pts)))]

    # 2b. add parts the doc has but the sheet doesn't (2026-12-07): each unit is drawn exactly as
    #     gen_sheet_from_plaintext.py draws it, stacked in a dashed "NEW PARTS" box to the right of everything on the
    #     sheet, so nothing the engineer arranged moves. Step 3 then gives their pins labels / no-connects; the engineer
    #     drags them into place. --no-add skips this.
    on_sheet = {ref_of(c) for c in root if isinstance(c, list) and c[0] == "symbol"}
    new_refs = [r for r in parts if not r.startswith("#") and r not in on_sheet]
    if new_refs and not a.no_add:
        gen.LIB_PATHS.update(gen.project_libs(a.sch))
        sheet_uuid = uq(child(root, "uuid")[1])
        project = Path(a.sch).stem
        xs = [float(child(c, "at")[1]) for c in root if isinstance(c, list) and child(c, "at") is not None]
        xs += [float(child(c, "end")[1]) for c in root if isinstance(c, list) and c[0] == "rectangle"]
        X0 = (round((max(xs, default=0) + 30) / 2.54)) * 2.54
        Y, top = 38.1, 38.1
        have = {uq(sd[1]) for sd in libsec[1:]}
        new_nodes = []
        for r in new_refs:
            val, sym, fp = parts[r]
            lib, name = sym.split(":", 1)
            if sym not in have:
                flat = gen.flattened(lib, name)
                flat[1] = f'"{sym}"'
                libsec.append(parse(gen.dump(flat)))
                have.add(sym)
            units = pins_of(next(sd for sd in libsec[1:] if uq(sd[1]) == sym))
            for u in (sorted(k for k in units if k > 0) or [1]):
                pts = units.get(0, []) + units.get(u, [])
                ys = [p[2] for p in pts] or [0]
                Y += max(ys) + 5.08                      # room above the unit
                Ysn = round(Y / 2.54) * 2.54
                dnp = "yes" if r in DNP_REFS else "no"
                fld = lambda k, v, dy, hide=False: (f'(property "{k}" "{v}" (at {X0 + 15.24:g} {Ysn + dy:g} 0)' +
                                                     (' (hide yes)' if hide else '') + ' (effects (font (size 1.27 1.27)) (justify left)))')
                txt = (f'(symbol (lib_id "{sym}") (at {X0:g} {Ysn:g} 0) (unit {u}) (exclude_from_sim no) (in_bom yes) '
                       f'(on_board yes) (dnp {dnp}) (uuid "{uuid.uuid4()}") ' + fld("Reference", r, -1.27) + " " +
                       fld("Value", val, 1.27) + " " + fld("Footprint", fp, 0, True) + " " + fld("Datasheet", "", 0, True) +
                       f' (instances (project "{project}" (path "/{sheet_uuid}" (reference "{r}") (unit {u})))))')
                new_nodes.append(parse(txt)[0] if isinstance(parse(txt)[0], list) and parse(txt)[0][0] == "symbol" else parse(txt))
                Y = Ysn - min(ys) + 5.08                 # room below
                log.append(f"added {r} unit {u} ({val}) in the NEW PARTS box")
        frame = parse(f'(rectangle (start {X0 - 10.16:g} {top - 7.62:g}) (end {X0 + 50.8:g} {Y + 5.08:g}) '
                      f'(stroke (width 0.254) (type dash)) (fill (type none)) (uuid "{uuid.uuid4()}"))')
        title = parse(f'(text "NEW PARTS (sync_sheet {datetime.date.today()}): drag into place, then delete this box" '
                      f'(exclude_from_sim no) (at {X0 - 10.16:g} {top - 8.89:g} 0) (effects (font (size 2 2) bold) '
                      f'(justify left bottom)) (uuid "{uuid.uuid4()}"))')
        first = lambda n: n[0] if (isinstance(n, list) and n and isinstance(n[0], list)) else n
        ins = next(k for k, c in enumerate(root) if isinstance(c, list) and c[0] == "sheet_instances")
        root[ins:ins] = [first(n) for n in new_nodes] + [first(frame), first(title)]
        # Reference / Value at the body's top left for box symbols (2026-12-17; fields_top_left.py)
        fields_top_left.place_fields(root, set(new_refs))
        libs = lib_pins()

    # 3. sync pins with the doc
    syms = [c for c in root if isinstance(c, list) and c[0] == "symbol"]
    # what sits at each point now: labels (any number) and no-connect flags
    lab_at, nc_at = defaultdict(list), {}
    for c in root:
        if isinstance(c, list) and c[0] in ("global_label", "label"):
            lab_at[R2(*child(c, "at")[1:3])].append(c)
        elif isinstance(c, list) and c[0] == "no_connect":
            nc_at[R2(*child(c, "at")[1:3])] = c
    add, rm, n = [], set(), defaultdict(int)
    # pins that touch another part's pin are connected without a wire (e.g. R108 stacked on D102): leave them alone
    pin_hits = defaultdict(int)
    for c in syms:
        if not ref_of(c).startswith("#"):
            for x, y, _ in symbol_pins(c, libs).values():
                pin_hits[(x, y)] += 1
    wire_pts = set(wire_pts) | {pt for pt, k in pin_hits.items() if k > 1}
    for c in syms:
        ref = ref_of(c)
        if ref.startswith("#"):
            continue
        # a swapped symbol has no (pin ...) entries left: KiCad needs one per pin, each with its own uuid
        new_pins = not any(isinstance(x, list) and x[0] == "pin" for x in c)
        for num, (x, y, la) in symbol_pins(c, libs).items():
            if new_pins:
                c.insert(len(c) - 1, ["pin", f'"{num}"', ["uuid", f'"{uuid.uuid4()}"']])
            key, pt = (ref, num), (x, y)
            if pt in wire_pts:
                continue
            labs = lab_at.get(pt, [])
            if key in net_of:
                net = net_of[key]
                # netted pin: already right? else replace whatever is there (other labels, a no-connect) with the net's label
                if any(uq(l[1]) == net for l in labs):
                    continue
                rm |= {id(l) for l in labs} | ({id(nc_at[pt])} if pt in nc_at else set())
                just = "left" if la in (0, 90) else "right"
                # TODO: this global_label template is duplicated in nc_to_labels.py; share one helper
                add.append(f'(global_label "{net}" (shape passive) (at {x:g} {y:g} {la}) (fields_autoplaced yes) '
                           f'(effects (font (size 1.27 1.27)) (justify {just})) (uuid "{uuid.uuid4()}"))')
                n["label"] += 1
                log.append(f"{ref}.{num}: label {net}" + (f" (replaces {', '.join(uq(l[1]) for l in labs)})" if labs else ""))
            elif key in nc_doc:
                # NC pin: already a bare no-connect? else remove its labels and add a flag if missing
                if pt in nc_at and not labs:
                    continue
                rm |= {id(l) for l in labs}
                if pt not in nc_at:
                    add.append(f'(no_connect (at {x:g} {y:g}) (uuid "{uuid.uuid4()}"))')
                n["no-connect"] += 1
    root[:] = [c for c in root if not (isinstance(c, list) and id(c) in rm)]

    # 4. values and footprints from the doc's parts table (a part swapped to another MPN keeps its old value otherwise;
    #    Board-M-STM32N6 D401, 2026-11-17)
    for c in syms:
        ref = ref_of(c)
        if ref not in parts:
            continue
        val, _, fp = parts[ref]
        # the doc's DNP mark sets KiCad's do-not-populate flag (Board-M-STM32N6 R306 shipped in a release BOM without it,
        # 2026-12-02); never cleared here: un-DNP a part by hand
        dn = child(c, "dnp")
        if ref in DNP_REFS and dn is not None and dn[1] != "yes":
            dn[1] = "yes"
            log.append(f"{ref}: dnp yes (doc says DNP)")
        for key, want in (("Value", val), ("Footprint", fp)):
            pr = prop(c, key)
            if pr is not None and want and uq(pr[2]) != want:
                log.append(f"{ref} {key}: {uq(pr[2])} -> {want}")
                pr[2] = '"' + want.replace('"', '\\"') + '"'
    print("\n".join(log))
    print(f"pins: {n['label']} labelled, {n['no-connect']} set to no-connect; {len(rm)} old items removed")
    if a.dry_run:
        return
    # Step 5: re-serialise; new items go just before (sheet_instances ...)
    body = [dump(c) for c in root if isinstance(c, list)]
    head = [c for c in root if not isinstance(c, list)]
    i = next(k for k, b in enumerate(body) if b.startswith("(sheet_instances"))
    body[i:i] = add
    assert_closed(a.sch)          # refuse while KiCad has the project open
    Path(a.sch).write_text("(" + " ".join(head) + "\n" + "\n".join(body) + "\n)\n", encoding="utf-8", newline="\n")
    print("written: run color_labels.py, netlist_diff.py and ERC")


if __name__ == "__main__":
    main()
