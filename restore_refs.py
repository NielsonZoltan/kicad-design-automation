"""Restore reference designators after a copy-paste re-annotated them (KiCad renumbers pasted symbols).

WHAT IT DOES
  A reference designator is a part's name on the schematic and board (R12, C301, U201). When you copy-paste
  symbols, KiCad gives the pasted ones new numbers, so they no longer match the plaintext schematic doc. This tool
  works out which schematic part is which doc part and renames them back.

  Each part in the schematic is matched to the doc's part with the same value and the same nets on its pins.
  Auto-named nets (Net-(...), unconnected-...) and local nets that no longer carry their doc name match anything, so
  hand-wired sheets still match. Parts that are electrically identical (e.g. 24 x 100 nF on +3V3/GND) are
  interchangeable: any assignment among them gives the same netlist, and the PCB keeps each footprint where it is.

HOW TO RUN (from the project root)
  python tools/restore_refs.py <plaintext doc .md> <.kicad_sch> [SCHREF=DOCREF ...] [--write]
  python tools/restore_refs.py --board hardware/<BOARD> [SCHREF=DOCREF ...] [--write]   # [paths] plaintext + .kicad_sch
  SCHREF=DOCREF  force a pair the matcher can't place (value edited, or a part around them missing)
  Without --write it only prints the mapping. Check the result with tools/netlist_diff.py and ERC.

PSEUDOCODE
  1. From the doc: each part's pins -> net (```netlist blocks) and each part's value (parts tables).
  2. From the schematic: export KiCad's netlist with kicad-cli; each part's pins -> net, and its value.
  3. Match: a schematic part "fits" a doc part if value and letter prefix agree and no pin is on a different
     (doc-named) net. Forced pairs first, then the most-constrained schematic parts first (fewest fits);
     each takes its own name if that fits, else the first fitting doc name still free.
  4. Print renames, unmatched schematic parts and unused doc parts.
  5. With --write and nothing unmatched: rename in the schematic text, in two passes (via @@REFn@@ placeholders)
     so swaps (C1<->C2) can't collide.

RULES
  Close the schematic in KiCad before --write (the file is edited as text).

Generalized from Series-Infra tools/restore_refs.py (cf05a56; docstring and comments synced to 7e154ee).
"""
import re, subprocess, sys, tempfile
from collections import defaultdict
from pathlib import Path

from hwboard import KICAD_CLI, load, assert_closed


# -----------------------------------------------------------------------------------------------------------------
# Step 1: what the doc says
# -----------------------------------------------------------------------------------------------------------------
def doc_parts(doc):
    """Return ({ref: {pin: net or None for NC}}, {ref: value}) from the plaintext doc."""
    text = Path(doc).read_text(encoding="utf-8")
    pins, values = defaultdict(dict), {}
    # ```netlist blocks: "NET: REF.PIN ..." (indented lines continue the net; "NC:" = unconnected)
    for block in re.findall(r"```netlist\n(.*?)```", text, re.S):
        name = None
        for line in block.splitlines():
            m = re.match(r"^(\S[^:]*):\s*(.*)$", line)
            if m and not line.startswith(" "):
                name, rest = m.group(1).strip(), m.group(2)
            else:
                rest = line
            for p in rest.split():
                ref, pin = p.rsplit(".", 1)
                if not ref.startswith("#"):              # skip power symbols / PWR_FLAG
                    pins[ref][pin] = None if name == "NC" else name
    # Parts table rows "| refs | value | `symbol` | `footprint` |"; refs can be a range "C201–C210" or a list
    for refs, val in re.findall(r"^\| (.+?) \| (.+?) \| `.+?` \| `.*?` \|", text, re.M):
        m = re.match(r"([A-Z]+)(\d+)–[A-Z]+(\d+)", refs)
        names = ([f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)] if m
                 else [r.strip() for r in re.sub(r"\(.*?\)", "", refs).split(",")])
        for r in names:
            values[r] = re.sub(r"\*\*|`", "", val).strip()   # drop markdown bold / code marks
    return pins, values


# -----------------------------------------------------------------------------------------------------------------
# Step 2: what the schematic has
# -----------------------------------------------------------------------------------------------------------------
def sch_parts(sch):
    """Return ({ref: {pin: net}}, {ref: value}) from a kicad-cli netlist export (S-expression format)."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "n.net"
        subprocess.run([str(KICAD_CLI), "sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), sch],
                       capture_output=True, check=True)
        t = out.read_text(encoding="utf-8")
    values = dict(re.findall(r'\(comp\s*\(ref "([^"]+)"\)\s*\(value "([^"]*)"\)', t))
    pins = defaultdict(dict)
    # each "(net" block: its name, then (ref, pin) nodes
    for blk in t.split("\t\t(net\n")[1:]:
        name = re.search(r'\(name "([^"]*)"\)', blk).group(1).lstrip("/")
        for r, p in re.findall(r'\(ref "([^"]+)"\)\s*\(pin "([^"]+)"\)', blk):
            pins[r][p] = name
    return pins, values


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-5
# -----------------------------------------------------------------------------------------------------------------
def main():
    # Steps 1-2
    argv = sys.argv[1:]
    if "--board" in argv:                               # doc and schematic from board.toml
        board, argv = load(argv)
        argv = [str(board.path(board.section("paths")["plaintext"])), str(board.sch)] + argv
    doc, sch = argv[0], argv[1]
    dpins, dvals = doc_parts(doc)
    spins, svals = sch_parts(sch)
    doc_nets = {n for ps in dpins.values() for n in ps.values() if n}

    # Step 3: can schematic part s be doc part d?
    def fits(s, d):
        # same value and same letter prefix (an R can't become a C)
        if svals.get(s) != dvals.get(d) or re.sub(r"\d", "", s) != re.sub(r"\d", "", d):
            return False
        for pin, dn in dpins[d].items():
            sn = spins[s].get(pin)
            if sn is None or dn is None or sn.startswith(("Net-(", "unconnected-")) or sn not in doc_nets:
                continue                                    # auto/local net or NC: matches anything
            if sn != dn:
                return False
        return True

    # explicit pairs for parts the matcher can't place (value edited, or a part around them missing): --map S=D
    forced = dict(a.split("=", 1) for a in argv[2:] if "=" in a)
    free = set(dpins) - set(forced.values())           # doc names not yet taken
    mapping, unmatched = dict(forced), []
    spins_left = {s: v for s, v in spins.items() if s not in forced}
    # most-constrained schematic parts first
    # OPTIMIZE: fits() runs for every (schematic, doc) pair twice (sort key, then candidates); cache it for big boards
    # QOL: greedy matching can strand a part that a full (bipartite) matching would place; it shows as UNMATCHED
    for s in sorted(spins_left, key=lambda s: sum(1 for d in free if fits(s, d))):
        # prefer keeping its current name (d != s sorts False first), then alphabetical
        cands = sorted((d for d in free if fits(s, d)), key=lambda d: (d != s, d))
        if cands:
            mapping[s] = cands[0]
            free.discard(cands[0])
        else:
            unmatched.append(s)

    # Step 4: report
    changed = {s: d for s, d in mapping.items() if s != d}
    print(f"{len(spins)} parts in the schematic, {len(dpins)} in the doc; {len(changed)} to rename, "
          f"{len(unmatched)} unmatched")
    print("  " + "  ".join(f"{s}->{d}" for s, d in sorted(changed.items())))
    if unmatched:
        print("UNMATCHED (schematic):", unmatched)
    if free:
        print("UNUSED (doc):", sorted(free))

    # Step 5: rename in the file (only if every schematic part found a match)
    # TODO: no ~*.lck check before writing; KiCad open on this sheet would overwrite the renames
    if "--write" in argv and not unmatched:
        p = Path(sch)
        t = p.read_text(encoding="utf-8")
        tmp = {s: f"@@REF{i}@@" for i, s in enumerate(changed)}       # two passes, so swaps can't collide
        # pass 1: old ref -> placeholder, in both the Reference field and the instance (reference ...) entry
        for s, k in tmp.items():
            t, n1 = re.subn(rf'(\(property "Reference" ")({re.escape(s)})(")', rf"\g<1>{k}\g<3>", t)
            t, n2 = re.subn(rf'(\(reference ")({re.escape(s)})(")', rf"\g<1>{k}\g<3>", t)
            assert n1 and n2, (s, n1, n2)
        # pass 2: placeholder -> new ref
        for s, k in tmp.items():
            t = t.replace(k, changed[s])
        assert_closed(p)          # refuse while KiCad has the project open
        p.write_text(t, encoding="utf-8", newline="\n")
        print("written:", sch)


if __name__ == "__main__":
    main()
