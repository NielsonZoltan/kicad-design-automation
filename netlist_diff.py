"""Check a KiCad schematic's connections against a plaintext schematic doc, pin for pin.

WHAT IT DOES
  A netlist is the list of electrical connections: each net (wire) and the part pins on it, e.g.
  "VDD: U1.4 C5.1 R2.2". The plaintext schematic doc is the source of truth for what should be connected; this tool
  checks that the drawn KiCad schematic really connects exactly that, so drawing mistakes are caught before layout.

HOW TO RUN (from the project root)
  python tools/netlist_diff.py <plaintext doc .md> <root .kicad_sch> [--sheet N ...]
  python tools/netlist_diff.py --board hardware/<BOARD> [--sheet N ...]    # [paths] plaintext + the board's .kicad_sch
  Exit code 0 = no differences.

PSEUDOCODE
  1. Reads every ```netlist block in the doc (format: Section 0.1 of the control-board plaintext doc):
     "NET: REF.PIN REF.PIN ...", continuation lines indented, "NC:" lists pins that must be unconnected.
     --sheet N limits the check to the doc's netlist blocks under headings "## N." (build one sheet at a time);
     pins on other sheets that the KiCad schematic doesn't contain yet are then ignored.
  2. Exports KiCad's netlist with kicad-cli (kicadxml) and compares **connectivity**, not just names:
  3. Checks:
       a. every part the doc names exists in KiCad (always, also with --sheet)
       b. every expected net must be one KiCad net containing exactly those pins (wherever they're drawn):
            pins missing, net split in two, pins of another expected net in it (a short), unlisted pins
       c. no two expected nets may share a KiCad net (a short). Net names are compared too, as a warning.
       d. every NC pin is unconnected
  4. Print warnings and DIFF lines, a summary, and exit 1 if there was any difference.

Generalized from Series-Infra tools/netlist_diff.py (cf05a56; docstring and comments synced to 7e154ee).
"""
import re, subprocess, sys, tempfile, xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

# TODO: the ```netlist block parser is duplicated in restore_refs.py; share one
from hwboard import KICAD_CLI, load


# -----------------------------------------------------------------------------------------------------------------
# Step 1: expected nets from the plaintext doc
# -----------------------------------------------------------------------------------------------------------------
def parse_doc(path, sheets=None):
    """Return ({net name: {REF.PIN, ...}}, {NC pins}) from the doc's ```netlist blocks (only `sheets` if given)."""
    text = Path(path).read_text(encoding="utf-8")
    nets, nc = defaultdict(set), set()
    current_sheet = None
    # One regex finds both "## N." headings (group 1, to know the sheet) and ```netlist blocks (group 2)
    for block_start in re.finditer(r"^## (\d+)\.|^```netlist\n(.*?)^```", text, re.M | re.S):
        if block_start.group(1):
            current_sheet = block_start.group(1)
            continue
        if sheets and current_sheet not in sheets:
            continue
        name = None
        for line in block_start.group(2).splitlines():
            if not line.strip():
                continue
            # "NAME: pins..." starts a net; an indented line continues the previous net
            m = re.match(r"^(\S[^:]*):\s*(.*)$", line)
            if m and not line.startswith(" "):
                name, rest = m.group(1).strip(), m.group(2)
            else:
                rest = line
            pins = rest.split()
            (nc.update(pins) if name == "NC" else nets[name].update(pins))
    return nets, nc


# -----------------------------------------------------------------------------------------------------------------
# Step 2: actual nets from KiCad
# -----------------------------------------------------------------------------------------------------------------
def kicad_nets(sch):
    """Return ({KiCad net name: {REF.PIN, ...}}, {all part refs}) via a kicad-cli netlist export to a temp file."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "net.xml"
        subprocess.run([str(KICAD_CLI), "sch", "export", "netlist", "--format", "kicadxml", "-o", str(out), str(sch)],
                       check=True, capture_output=True)
        root = ET.parse(out).getroot()
    nets = {}
    for net in root.iter("net"):
        # global nets come out as "/NAME": strip the "/" so they match the doc
        nets[net.get("name").lstrip("/")] = {f"{n.get('ref')}.{n.get('pin')}" for n in net.iter("node")}
    refs = {c.get("ref") for c in root.iter("comp")}
    return nets, refs


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-4
# -----------------------------------------------------------------------------------------------------------------
def main():
    # Arguments by hand: any number of "--sheet N"; the first two other arguments are doc and schematic
    args = sys.argv[1:]
    # QOL: no argparse, so a missing argument gives a ValueError instead of a usage line, and there's no --help
    if "--board" in args:                               # doc and schematic from board.toml
        board, args = load(args)
        args = [str(board.path(board.section("paths")["plaintext"])), str(board.sch)] + args
    sheets = [args[i + 1] for i, a in enumerate(args) if a == "--sheet"]
    doc, sch = [a for i, a in enumerate(args) if a != "--sheet" and (i == 0 or args[i - 1] != "--sheet")][:2]

    # Step 1
    exp, nc = parse_doc(doc, sheets or None)
    # "#" references (PWR_FLAG, power symbols) are ERC markers: KiCad leaves them out of the netlist.
    # (ERC = electrical rules check, KiCad's schematic sanity check.)
    exp = {n: {p for p in ps if not p.startswith("#")} for n, ps in exp.items()}

    # Step 2
    got, refs = kicad_nets(sch)
    pin_to_got = {p: n for n, ps in got.items() for p in ps}     # pin -> the KiCad net it is on
    ref_of = lambda p: p.rsplit(".", 1)[0]                       # "U1.4" -> "U1"
    errors, warnings = [], []

    # Step 3a: parts
    # A part the doc expects but KiCad doesn't have is always an error (in --sheet mode too: on 2026-10-27 an
    # emptied sheet file made every pin "not on this sheet" and the check passed silently).
    expected_refs = {ref_of(p) for pins in exp.values() for p in pins} | {ref_of(p) for p in nc}
    for r in sorted(expected_refs - refs):
        errors.append(f"part {r} is in the doc but not in the KiCad schematic")

    # Step 3b/3c: each expected net
    for name, pins in sorted(exp.items()):
        # with --sheet: only pins of parts already in the KiCad schematic
        pins = {p for p in pins if ref_of(p) in refs} if sheets else pins
        if not pins:
            continue
        missing = [p for p in pins if p not in pin_to_got]
        if missing:
            errors.append(f"{name}: pins not connected in KiCad: {' '.join(sorted(missing))}")
        # homes = the KiCad nets this net's pins ended up on (should be exactly one)
        homes = {pin_to_got[p] for p in pins if p in pin_to_got}
        if len(homes) > 1:
            errors.append(f"{name}: split across KiCad nets {sorted(homes)}")
        for h in homes:
            # extra pins on that KiCad net: either another expected net's pins (a short) or unlisted (stray)
            extra = {p for p in got[h] if p not in pins and not (sheets and p not in pin_to_got)}
            # OPTIMIZE: scans every expected net per extra pin; a pin -> expected-net dict built once would be O(1)
            others = {p for p in extra if any(p in ps for n2, ps in exp.items() if n2 != name)}
            if others:
                errors.append(f"{name}: shorted to other nets' pins in KiCad net '{h}': {' '.join(sorted(others))}")
            stray = extra - others
            if stray and not sheets:
                errors.append(f"{name}: KiCad net '{h}' has pins the doc doesn't list: {' '.join(sorted(stray))}")
            # name check (warning only); "Net-(...)" is KiCad's auto-name for an unlabelled net
            if h != name and not h.startswith("Net-(") and len(homes) == 1:
                warnings.append(f"{name}: named '{h}' in KiCad")

    # Step 3d: NC pins must be alone (a net of one pin is unconnected)
    for p in sorted(nc):
        if (not sheets or ref_of(p) in refs) and p in pin_to_got and len(got[pin_to_got[p]]) > 1:
            errors.append(f"NC pin {p} is connected (KiCad net '{pin_to_got[p]}')")

    # Step 4: report
    for w in warnings:
        print("warn:", w)
    for e in errors:
        print("DIFF:", e)
    print(f"{len(exp)} expected nets, {len(got)} KiCad nets, {len(errors)} differences, {len(warnings)} name warnings")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
