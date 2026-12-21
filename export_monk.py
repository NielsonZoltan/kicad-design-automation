"""Extract MONK blocks from flat schematics without changing the board projects.
Run from HW-Tools with MONK and NZ-Blocks as siblings. Requires KiCad 10.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import split_sheets as ss

cli = os.environ.get("KICAD_CLI", "C:/Program Files/KiCad/10.0/bin/kicad-cli.exe")
titles = {
    "MONK-F28386D": {(417.83,135.89): "Power Conditioning", (238.76,266.7): "Castellated Edge IO",
                     (234.95,134.62): "Debug (JTAG + ESD)", (17.78,92.71): "Microcontroller and OSC",
                     (22.86,26.67): "Power Bus"},
    "MONK-STM32N6-VFBGA178": {(119.38,59.69): "+3V3 Decoupling", (62.23,207.01): "+3V3 LDO",
                              (43.18,293.37): "+1V8_SMPS buck"},
}


def run(*args):
    p = subprocess.run(args, capture_output=True)
    if p.returncode:
        raise RuntimeError((p.stdout + p.stderr)[-800:])
    return p.stdout.decode()


def nets(f):
    xml = f.with_suffix(".xml")
    run(cli, "sch", "export", "netlist", "--format", "kicadxml", "-o", xml, f)
    root = ET.parse(xml)
    return {tuple(sorted((n.get("ref"), n.get("pin")) for n in net.findall("node")))
            for net in root.findall("./nets/net")}


def destination(board):
    active = {"MONK-F28386D", "MONK-iMXRT1176", "MONK-STM32N6-VFBGA178"}
    return Path("../NZ-Blocks") / ("NZ.kicad_blocks" if board in active else "pending-review")


def extract(src, folder, whole_mcu=False):
    f = folder / src.name
    shutil.copy(src, f)
    shutil.copy(src.with_suffix(".kicad_pro"), folder)
    before = nets(f)
    if src.stem == "MONK-iMXRT1176":
        # Two decorative separators straddle box edges.
        doc = ss.parse(f.read_text(encoding="utf8"))
        for line in ss.ga(doc, "polyline"):
            if ss.g(line, "pts")[1][1:] in (["429.26","168.91"], ["520.7","31.75"]):
                doc.remove(line)
        f.write_text(ss.dump(doc), encoding="utf8")
    if src.stem.endswith("178"):
        doc = ss.parse(f.read_text(encoding="utf8"))
        for rect in map(ss.Rect, ss.ga(doc, "rectangle")):
            # VIN wires cross the inner power boxes. Keep the whole supply together.
            power_child = rect.x1 < 144 and rect.y0 > 201
            mcu_child = rect.y1 < 189 and rect.x0 > 100
            if power_child or (whole_mcu and mcu_child):
                doc.remove(rect.node)
        f.write_text(ss.dump(doc), encoding="utf8")
    root, files, *_ = ss.build(f, "sheets", 1.6, f.stem, titles.get(f.stem))
    sheets = folder / "sheets"
    sheets.mkdir()
    f.write_text(ss.dump(root), encoding="utf8")
    for rect, doc in files:
        (sheets / rect.file).write_text(ss.dump(doc), encoding="utf8")
    assert len(list(sheets.iterdir())) == len(files)
    run(cli, "sch", "upgrade", "--force", f)
    after = nets(f)
    if not before or before != after:
        raise ValueError(f"{src.stem}: {len(before-after)} nets changed")
    print(src.stem, len(before), "nets verified")
    if whole_mcu:
        single = folder / "combined"
        single.mkdir()
        shutil.copy(sheets / "mcu.kicad_sch", single)
        sheets = single
    print(run(sys.executable, "export_blocks.py", "--board", src.parent,
              "--sheets", sheets, "--from-flat", "--prefix", src.stem.lower(),
              "--lib", destination(src.stem)).splitlines()[-1])


if __name__ == "__main__":
    for src in Path("../MONK").resolve().glob("MONK-*/hardware/monk/*.kicad_sch"):
        with tempfile.TemporaryDirectory() as tmp:
            extract(src, Path(tmp))
        if src.stem.endswith("178"):
            with tempfile.TemporaryDirectory() as tmp:
                extract(src, Path(tmp), whole_mcu=True)
