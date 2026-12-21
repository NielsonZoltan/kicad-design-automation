"""Re-link a PCB to its schematic after split_sheets.py: footprint sheet paths + net renames, placements untouched.

WHAT IT DOES
  split_sheets.py moves symbols into sub-sheets (same UUIDs and references) and turns single-sheet nets into local
  labels, so KiCad's names for them gain the sheet path (SW_1V1 -> /Power/+1V1_FPGA buck/SW_1V1). This updates the
  PCB to match, in place: each footprint's schematic link (path, sheet name, sheet file) and the name of each renamed
  net (tracks, vias and zones keep their net because only its name changes). Also rewrites exact net-class patterns
  in the .kicad_pro and exact net names in board.toml that were renamed.

HOW TO RUN (KiCad's Python, PCB editor closed; after split_sheets.py and kicad-cli sch upgrade)
  "<KiCad>/bin/python.exe" tools/relink_pcb.py --board hardware/<BOARD>
  Then: kicad-cli pcb drc --schematic-parity (parity must stay as before).

PSEUDOCODE
  1. Export the schematic netlist (kicadxml): per reference its sheet path + symbol uuid, per pin its net.
  2. For each footprint: new path = /sheet.../symbol; set sheet name/file.
  3. For each pad: old net name -> netlist's net name for (ref, pad); every old name must map to one new name.
  4. Rename the nets, save the board; patch .kicad_pro netclass_patterns and board.toml quoted names.

New 2026-12-18 (reference board: 298 footprints re-linked after split_sheets, parity unchanged).
"""
import json, re, subprocess, sys, tempfile, xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hwboard import load, assert_closed, KICAD_CLI
import pcbnew


def main():
    board, _ = load()
    assert_closed(board.pcb)
    xml = Path(tempfile.mkdtemp()) / "net.xml"
    subprocess.run([str(KICAD_CLI), "sch", "export", "netlist", "--format", "kicadxml", "-o", str(xml), str(board.sch)],
                   check=True, capture_output=True)
    pin_net, link = {}, {}
    for c in ET.parse(xml).getroot().iter("comp"):
        sp = c.find("sheetpath")
        link[c.get("ref")] = (sp.get("tstamps") + c.find("tstamps").text.split()[0], sp.get("names"),
                              c.find("property[@name='Sheetfile']"))
    for net in ET.parse(xml).getroot().iter("net"):
        for nd in net.iter("node"):
            pin_net[(nd.get("ref"), nd.get("pin"))] = net.get("name")

    b = pcbnew.LoadBoard(str(board.pcb))
    relinked = 0
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        if ref not in link:
            print("not in the schematic (left as is):", ref)
            continue
        path, names, sf = link[ref]
        fp.SetPath(pcbnew.KIID_PATH(path))
        fp.SetSheetname(names.rstrip("/").split("/")[-1] if names != "/" else "")
        if sf is not None:
            fp.SetSheetfile(sf.get("value"))
        relinked += 1

    rename, clash = {}, []
    for fp in b.GetFootprints():
        for pad in fp.Pads():
            old = pad.GetNetname()
            new = pin_net.get((fp.GetReference(), pad.GetNumber()))
            if not old or new is None or old == new:
                continue
            if rename.setdefault(old, new) != new:
                clash.append((old, rename[old], new))
    split = sorted({c[0] for c in clash})
    for old in split:                                 # PCB behind the schematic here: leave for Update PCB
        rename.pop(old, None)
    if split:
        print("PCB nets that the schematic has split since the last PCB update (names left as is):", ", ".join(split))
    nets = b.GetNetsByName()
    for old, new in rename.items():
        if nets.has_key(new):
            raise SystemExit(f"rename target already exists: {old} -> {new}")
        nets[old].SetNetname(new)
    b.BuildListOfNets() if hasattr(b, "BuildListOfNets") else None
    pcbnew.SaveBoard(str(board.pcb), b)
    print(f"{relinked} footprints re-linked, {len(rename)} nets renamed")

    short = {old: new for old, new in rename.items()}
    pro = json.loads(board.pro.read_text(encoding="utf-8"))
    n = 0
    for p in pro.get("net_settings", {}).get("netclass_patterns") or []:
        if p["pattern"] in short:
            p["pattern"] = short[p["pattern"]]; n += 1
    board.pro.write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8")
    lines, k = board.file.read_text(encoding="utf-8").split("\n"), 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue                                # template comments keep their example names
        for old, new in short.items():
            line, c = re.subn(r'"' + re.escape(old) + r'"', json.dumps(new), line); k += c
        lines[i] = line
    board.file.write_text("\n".join(lines), encoding="utf-8")
    (board.project / "outputs" / "relink_renames.json").write_text(json.dumps(rename, indent=1), encoding="utf-8")
    print(f"{n} net-class patterns and {k} board.toml names updated; renames in outputs/relink_renames.json")


if __name__ == "__main__":
    main()
