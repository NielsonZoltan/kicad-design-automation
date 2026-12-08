"""Re-link PCB footprints to their schematic symbols, and swap them to what the schematic now says, in place: same position, rotation, side, reference, value and
pad nets. Use after a footprint-only schematic change (e.g. a value set moving to 0402) so the placement survives;
connectivity changes still go through pcb_from_netlist.py / KiCad's Update PCB.

WHAT IT DOES
  Each PCB footprint carries a hidden link (a "KIID path": sheet UUID + symbol UUID) to its schematic symbol.
  If that link is missing or stale, KiCad's "Update PCB from Schematic" doesn't recognise the part and adds a
  second copy. And when the schematic changes only a footprint (0603 -> 0402), KiCad's update can drop the new
  footprint somewhere else. This script fixes both, keeping every part exactly where it was.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/sync_footprints.py --board B [--pcb F] [--dry-run]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/sync_footprints.py --board hardware/<BOARD> --dry-run
  --dry-run   only list what would be re-linked / swapped; write nothing

  Reads the footprint field of every symbol from kicad-cli's netlist export of the board's schematic. Libraries: the
  project fp-lib-table (${KIPRJMOD}) first, then KiCad's stock footprints. Tracks and vias on a swapped part's pads are
  left in place (run it before fanout.py, or re-run fan-out after). PCB editor closed.
  First used on Board-M-STM32N6-VFBGA178 (2026-11-18, MN-22: 1 uF 0603 -> 0402).

PSEUDOCODE
  1. Export the schematic netlist; per ref note the wanted footprint and every unit's symbol UUID path.
  2. Read the project's footprint-library table (nickname -> folder).
  3. Re-link: each footprint whose link isn't one of its symbol's unit paths gets the first one.
  4. Swap: each footprint whose library:name differs from the schematic's is replaced by the new footprint at the
     same position / rotation / side / lock, with the same reference, value, symbol link and pad nets.
  5. Save (unless --dry-run or nothing changed); print counts.

Copied from Series-Infra tools/sync_footprints.py (7e154ee) and generalized for the template (2026-11-24).
"""
import re, subprocess, sys, tempfile, xml.etree.ElementTree as ET
from pathlib import Path
import pcbnew
from hwpcb import setup
from hwboard import assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
DRY = "--dry-run" in args
# TODO: duplicates hwboard.KICAD_CLI / STOCK_FP (used by pcb_from_netlist.py); import those instead of hard-coding.
KCLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
STOCK = Path(r"C:\Program Files\KiCad\10.0\share\kicad\footprints")

# ---------------------------------------------------------------------------------------------------------------
# Step 1: what the schematic wants
# ---------------------------------------------------------------------------------------------------------------
# QOL: assumes the schematic sits next to the PCB with the same name; board.sch (as in pcb_from_netlist.py) is safer with --pcb.
sch = PCB.with_suffix(".kicad_sch")
with tempfile.TemporaryDirectory() as td:
    out = Path(td) / "n.xml"
    subprocess.run([KCLI, "sch", "export", "netlist", "--format", "kicadxml", "--output", str(out), str(sch)],
                   check=True, capture_output=True)
    comps = list(ET.parse(out).getroot().iter("comp"))
    want = {c.get("ref"): (c.findtext("footprint") or "") for c in comps}      # ref -> "Lib:Name"
    # every unit's UUID (multi-unit symbols list one per unit); a footprint linked to any of them is fine
    units = {c.get("ref"): [c.find("sheetpath").get("tstamps") + u for u in c.findtext("tstamps").split()] for c in comps}
    kpath = {r: u[0] for r, u in units.items()}
# AGENT: for an UNLINKED multi-unit part this picks the first UUID in the netlist; KiCad 10's own Update picked another
#   unit for Board-M-STM32N6 U201 (unit 3). Unverified that any unit matches: check that Update PCB's preview adds no footprint.

# ---------------------------------------------------------------------------------------------------------------
# Step 2: footprint libraries from the project's fp-lib-table
# ---------------------------------------------------------------------------------------------------------------
libs = {}
tbl = PCB.parent / "fp-lib-table"
if tbl.exists():
    # each (lib (name X) ... (uri Y)) entry; ${KIPRJMOD} = the project folder
    for name, uri in re.findall(r'\(lib \(name "?([^")\s]+)"?\).*?\(uri "?([^")\s]+)"?\)', tbl.read_text(encoding="utf-8")):
        libs[name] = Path(uri.replace("${KIPRJMOD}", str(PCB.parent)))


def lib_path(nick):
    """Folder of footprint library `nick`: the project table first, else KiCad's stock library."""
    return libs.get(nick) or STOCK / f"{nick}.pretty"


b = pcbnew.LoadBoard(str(PCB))
n = 0
# ---------------------------------------------------------------------------------------------------------------
# Step 3: symbol links
# ---------------------------------------------------------------------------------------------------------------
# 1. symbol links: a footprint with no (or a stale) link to its symbol makes KiCad's Update PCB add a duplicate
relinked = 0
for f in b.GetFootprints():
    k = kpath.get(f.GetReference())
    if k and f.GetPath().AsString() not in units.get(f.GetReference(), []):
        if not DRY:
            f.SetPath(pcbnew.KIID_PATH(k))
            f.SetSheetname("/")
            f.SetSheetfile(sch.name)
        relinked += 1
print(f"{relinked} footprint(s) {'to re-link' if DRY else 're-linked'} to their schematic symbols")

# ---------------------------------------------------------------------------------------------------------------
# Step 4: swap footprints that changed in the schematic
# ---------------------------------------------------------------------------------------------------------------
for f in list(b.GetFootprints()):
    ref = f.GetReference()
    have = f"{f.GetFPID().GetLibNickname()}:{f.GetFPID().GetLibItemName()}"
    new = want.get(ref)
    if not new or new == have:
        continue
    print(f"{ref}: {have} -> {new}")
    n += 1
    if DRY:
        continue
    nick, name = new.split(":", 1)
    g = pcbnew.FootprintLoad(str(lib_path(nick)), name)
    if g is None:
        sys.exit(f"{ref}: footprint {new} not found in {lib_path(nick)}")
    # copy identity and placement from the old footprint (flip first, so position/rotation apply to the flipped part)
    g.SetFPID(pcbnew.LIB_ID(nick, name))
    g.SetReference(ref)
    g.SetValue(f.GetValue())
    if f.IsFlipped():
        g.Flip(g.GetPosition(), False)
    g.SetPosition(f.GetPosition())
    g.SetOrientation(f.GetOrientation())
    g.SetLocked(f.IsLocked())
    g.SetPath(pcbnew.KIID_PATH(kpath[ref]))   # link to the symbol
    g.SetSheetname("/")
    g.SetSheetfile(sch.name)
    # same net on each pad number (a pad number the new footprint doesn't have is dropped)
    # QOL: pads present on the old footprint but missing on the new one are dropped silently; print them.
    nets = {p.GetNumber(): p.GetNet() for p in f.Pads()}
    for p in g.Pads():
        if p.GetNumber() in nets:
            p.SetNet(nets[p.GetNumber()])
    b.Remove(f)
    b.Add(g)

# ---------------------------------------------------------------------------------------------------------------
# Step 5: save
# ---------------------------------------------------------------------------------------------------------------
if not DRY and (n or relinked):
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))
print(f"{n} footprint(s) {'to swap' if DRY else 'swapped'}")
