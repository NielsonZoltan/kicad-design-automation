"""Count pick-and-place reels in a plaintext schematic and flag what could share one (fewest distinct parts).

WHAT IT DOES
  The pick-and-place machine (PnP) loads each different part from its own reel (a tape of parts on a spool). Every
  extra reel costs setup time and feeder slots, so fewer distinct parts = cheaper, faster assembly. This tool counts
  the reels a design needs and points at ones that could be merged.

  Reads every parts table (| Ref | Value | Symbol | Footprint | Note |). A reel is one distinct (value, footprint) pair,
  with values normalised (100nF = 0.1uF, 4k7 = 4.7k; voltage/dielectric words dropped, since one part number covers them).
  DNP parts (note or value says DNP = "do not populate", left empty on the board), "#" refs (PWR_FLAG) and board-only
  parts are not counted. Board-only parts are those whose footprint contains one of board.toml's [bom] board_only
  strings (e.g. ["Castellated", "MountingHole"]): copper on the board, not a bought part.

HOW TO RUN (from the project root)
  python tools/bom_reels.py --board hardware/<BOARD> [plaintext doc .md ...]   # no docs: [paths] plaintext
  python tools/bom_reels.py <plaintext doc .md> [more docs ...]               # no board: nothing is board-only
  Output is a markdown report on stdout.

PSEUDOCODE
  1. For each doc, for each parts-table row (skip DNP, removed, # power symbols, board-only, no footprint):
       count its placements (C201–C210 (×10) = 10, "C104, C105" = 2)
       kind = R / C / L, or * for everything else
       key  = (kind, normalised value, footprint name)  -> one reel
  2. Print the reel table and totals: reels, placements, passive reels.
  3. Flags:
       - the same value in more than one footprint (two reels where one would do);
       - passives of one kind whose values are within 2.5x of each other and could probably be unified (review by hand).

Generalized from Series-Infra tools/bom_reels.py (cf05a56; docstring and comments synced to 7e154ee). Series-M skipped
"Castellated" footprints always; here that is [bom] board_only.
"""
import re, sys
from collections import defaultdict
from pathlib import Path
from hwboard import load

BOARD_ONLY = ()          # [bom] board_only: footprint substrings of parts that are board copper, not bought

# SI prefix letter -> multiplier. "R"/"r" are the decimal-point style (4R7 = 4.7 ohm); "" = no prefix.
MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "R": 1, "r": 1, "k": 1e3, "K": 1e3, "M": 1e6, "": 1}


# -----------------------------------------------------------------------------------------------------------------
# Step 1 helpers: read the parts tables
# -----------------------------------------------------------------------------------------------------------------
def qty(refs):
    """'C201–C210 (×10)' -> 10; 'C104, C105' -> 2; 'R203, R204, R208' -> 3."""
    # An explicit "(×N)" wins
    m = re.search(r"\(×(\d+)\)", refs)
    if m:
        return int(m.group(1))
    # Otherwise count: each comma-separated item is 1, or a range "C201–C210" counts its span
    n = 0
    for part in re.split(r",\s*", refs):
        # TODO: similar ref-range parsing exists in restore_refs.py and sync_sheet.py; share one helper
        r = re.match(r"([A-Z#]+)(\d+)\s*[–-]\s*[A-Z#]*(\d+)", part.strip())
        n += int(r.group(3)) - int(r.group(2)) + 1 if r else 1
    return n


def value_key(kind, value):
    """Normalised value for R/C/L, else the part name."""
    v = value.split("(")[0].strip()                     # drop "(note...)" after the value
    if kind in "RCL":
        # number, optional prefix letter, optional digits after it ("4k7": 4, k, 7 -> 4.7e3)
        m = re.match(r"(\d+(?:\.\d+)?)\s*([pnuµmRrkKM]?)(\d*)", v)
        if m:
            num = float(m.group(1) + ("." + m.group(3) if m.group(3) else ""))
            return float(f"{num * MULT[m.group(2)]:.6g}")  # 6 sig. figs: 100 * 1e-9 != 0.1 * 1e-6 in floating point
    return v.split()[0] if v else v                     # not a passive (or unparsed): first word of the value


def fmt(kind, x):
    """A normalised value back to readable form with a prefix and unit, e.g. 1e-07 -> '100 nF'."""
    if not isinstance(x, float):
        return x
    unit = {"R": "Ω", "C": "F", "L": "H"}[kind]
    for s, f in (("M", 1e6), ("k", 1e3), ("", 1), ("m", 1e-3), ("µ", 1e-6), ("n", 1e-9), ("p", 1e-12)):
        if x >= f * 0.999:                              # 0.999: tolerate float rounding just under a decade
            return f"{x / f:g} {s}{unit}"
    return f"{x:g} {unit}"


def parts(doc):
    """Yield (ref, value, footprint, placements) for every counted row of every parts table in the doc."""
    for line in Path(doc).read_text(encoding="utf-8").splitlines():
        # A table row: split on |; the first cell must look like a reference (C12, #PWR01, ...)
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not re.match(r"#?[A-Z]+\d", cells[0]):
            continue
        ref, value, symbol, fp, note = cells[:5]
        fp = fp.strip("`")
        # Not on a reel: power symbols (#), board-only footprints, no footprint, DNP ("DNP site" alone doesn't count)
        if ref.startswith("#") or any(s in fp for s in BOARD_ONLY) or not fp or "DNP" in (value + note).upper().replace("DNP SITE", ""):
            continue
        # Removed parts (value says removed, or the ref is struck through ~~...~~)
        if "removed" in value.lower() or ref.startswith("~~"):
            continue
        yield ref, value, fp, qty(ref)


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-3
# -----------------------------------------------------------------------------------------------------------------
def main():
    global BOARD_ONLY
    sys.stdout.reconfigure(encoding="utf-8")           # Ω / µ print correctly on a Windows console
    docs = sys.argv[1:]
    if "--board" in docs:
        board, docs = load(docs)
        BOARD_ONLY = tuple(board.cfg.get("bom", {}).get("board_only", []))
        docs = docs or [str(board.path(board.section("paths")["plaintext"]))]

    # Step 1: group every placement into its reel
    reels = defaultdict(lambda: [0, []])          # (kind, value, footprint) -> [placements, refs]
    for doc in docs:
        for ref, value, fp, n in parts(doc):
            kind = re.match(r"#?([A-Z]+)", ref).group(1)
            kind = kind if kind in ("R", "C", "L") else "*"
            # footprint without its library prefix ("Lib:Name" -> "Name")
            key = (kind, value_key(kind, value) if kind != "*" else value.split("(")[0].strip(), fp.split(":")[-1])
            reels[key][0] += n
            reels[key][1].append(ref)

    # Step 2: reel table and totals
    print(f"# Reels in {', '.join(Path(d).name for d in docs)}\n")
    print("| Kind | Value | Footprint | Placements | Refs |\n|---|---|---|---|---|")
    for (kind, v, fp), (n, refs) in sorted(reels.items(), key=lambda kv: (kv[0][0], str(type(kv[0][1])), kv[0][1], kv[0][2])):
        print(f"| {kind} | {fmt(kind, v) if kind in 'RCL' else v} | {fp} | {n} | {', '.join(refs)} |")
    passive = [k for k in reels if k[0] in "RCL"]
    print(f"\n**{len(reels)} reels, {sum(n for n, _ in reels.values())} placements; {len(passive)} passive reels.**\n")

    # Step 3a: same value on more than one footprint
    by_value = defaultdict(list)
    for kind, v, fp in passive:
        by_value[(kind, v)].append(fp)
    same = {k: fps for k, fps in by_value.items() if len(fps) > 1}
    print("## Same value, several footprints (merge onto one)\n")
    for (kind, v), fps in sorted(same.items(), key=str):
        print(f"- {kind} {fmt(kind, v)}: {', '.join(sorted(fps))}")
    if not same:
        print("- none")

    # Step 3b: neighbouring R or C values within 2.5x of each other (a hint only: the circuit decides)
    print("\n## Close values of one kind (could they share a reel? check the circuit)\n")
    hits = 0
    # QOL: the 2.5x ratio is fixed and inductors (L) are skipped; a --ratio option and L would make this complete
    for kind in "RC":
        vals = sorted({v for k, v, _ in passive if k == kind and isinstance(v, float) and v > 0})
        for a, b in zip(vals, vals[1:]):
            if b / a <= 2.5:
                print(f"- {kind}: {fmt(kind, a)} and {fmt(kind, b)}")
                hits += 1
    if not hits:
        print("- none")


if __name__ == "__main__":
    main()
