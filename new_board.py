"""Create a new board folder from the skeleton in hardware/BOARD, with a fresh KiCad project.

    python tools/new_board.py <folder> --name "<Board name>" [--kicad-name <stem>] [--prefix XX] [--paper A3]
           [--company "<Company>"] [--lib-name PROJ]

What it does (from the repo root):
  1. Copies hardware/BOARD to hardware/<folder> (refuses if it exists).
  2. Renames board.kicad_dru and BOARD_mpn.csv; fills board.toml, the lib tables and the board README.
  3. Copies the doc templates (docs/templates) into hardware/<folder>/docs as "<Board name> - <Doc>.md".
  4. Writes a NEW KiCad project: .kicad_sch with a fresh root UUID and title block, and a minimal .kicad_pro whose
     top_level_sheets/sheets name that UUID, with the pre-defined track/via sizes. Never copy another board's .kicad_pro: it carries the other board's
     root-sheet UUID and KiCad re-points every symbol instance at it on save (Board-M-TMS570, 2026-11-02).
  5. Creates an empty project library (lib/symbols/<lib>.kicad_sym, lib/footprints/<lib>.pretty) if missing.
  6. Checks the result with kicad-cli (ERC + netlist export).
The .kicad_pcb comes later from tools/pcb_from_netlist.py, or File > New in pcbnew.
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys, tempfile, uuid
from pathlib import Path

ROOT = Path(os.environ.get("HW_PROJECT_ROOT") or Path(__file__).resolve().parents[1])   # same rule as hwboard.ROOT
sys.path.insert(0, str(Path(__file__).parent))
from hwboard import KICAD_CLI  # noqa: E402

SCH_VERSION = "20260306"     # KiCad 10.0 eeschema file format
# Pre-defined sizes for every new project (same set as Series-Infra design_rules.toml [predefined], Landon 2026-11-18; holes 2026-12-02):
#   0.10 fine-pitch / BGA neck, 0.15 default signal, 0.25 analog, 0.3 3V3, 0.5 core/buck, 0.6 VIN, 0.8-2.0 power trunks;
#   vias 0.45/0.30 BGA dog-bone, 0.50/0.30 default, 0.60/0.30 power, 0.80/0.40 high current / stitching. Every hole
#   >= 0.30: at JLCPCB any smaller via hole adds the via fee + Kelvin test + plugging (quote form, 2026-12-02).
PREDEFINED_TRACKS = [0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.60, 0.80, 1.00, 1.50, 2.00]
PREDEFINED_VIAS = [(0.45, 0.30), (0.50, 0.30), (0.60, 0.30), (0.80, 0.40)]
SYMLIB_VERSION = "20211014"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", help="folder name under hardware/, e.g. ctrl")
    ap.add_argument("--name", required=True, help='board name for docs and title block, e.g. "Motor Ctrl"')
    ap.add_argument("--kicad-name", help="KiCad file stem (default: folder)")
    ap.add_argument("--prefix", default="XX", help="decision ID prefix for this board")
    ap.add_argument("--paper", default="A3")
    ap.add_argument("--company", default="")
    ap.add_argument("--lib-name", default="PROJ", help="project library nickname")
    ap.add_argument("--no-check", action="store_true", help="skip the kicad-cli check")
    a = ap.parse_args()

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", a.folder):
        sys.exit("folder: letters, digits, _ . - only")
    stem = a.kicad_name or a.folder
    src, dst = ROOT / "hardware" / "BOARD", ROOT / "hardware" / a.folder
    if not src.is_dir():
        sys.exit(f"skeleton missing: {src}")
    if dst.exists():
        sys.exit(f"{dst} exists; pick another folder name")

    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    (dst / "board.kicad_dru").rename(dst / f"{stem}.kicad_dru")
    mpn = f"{stem}_mpn.csv"
    (dst / "docs" / "BOARD_mpn.csv").rename(dst / "docs" / mpn)

    def fill(path, extra=()):
        t = path.read_text(encoding="utf-8")
        for k, v in (("<BOARD>", a.name), ("<board>", stem), ("XX-", f"{a.prefix}-"), *extra):
            t = t.replace(k, v)
        path.write_text(t, encoding="utf-8", newline="\n")

    toml = dst / "board.toml"
    t = toml.read_text(encoding="utf-8")
    t = re.sub(r'^name = ".*?"', f'name = "{a.name}"', t, count=1, flags=re.M)
    t = re.sub(r'^kicad_name = ".*?"', f'kicad_name = "{stem}"', t, count=1, flags=re.M)
    t = re.sub(r'^decision_prefix = ".*?"', f'decision_prefix = "{a.prefix}"', t, count=1, flags=re.M)
    t = t.replace("hardware/<BOARD>", f"hardware/{a.folder}").replace("<BOARD>", a.name).replace("<board>", stem)
    if a.lib_name != "PROJ" and "lib_name" not in t:
        t = t.replace("[paths]\n", f'[paths]\nlib_name = "{a.lib_name}"\n', 1)
    toml.write_text(t, encoding="utf-8", newline="\n")
    for f in ("sym-lib-table", "fp-lib-table"):
        fill(dst / f, [('"PROJ"', f'"{a.lib_name}"'), ("PROJ.", f"{a.lib_name}.")])
    fill(dst / "README.md")

    # doc templates
    for doc in sorted((ROOT / "docs" / "templates").glob("*.md")):
        if doc.stem == "Handoff README":
            continue                                   # per process/machine folder, not per board
        out = dst / "docs" / f"{a.name} - {doc.name}"
        shutil.copyfile(doc, out)
        fill(out)

    # fresh KiCad project
    root_uuid = str(uuid.uuid4())
    today = datetime.date.today().isoformat()
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    sch = f"""(kicad_sch
\t(version {SCH_VERSION})
\t(generator "eeschema")
\t(generator_version "10.0")
\t(uuid "{root_uuid}")
\t(paper "{a.paper}")
\t(title_block
\t\t(title "{esc(a.name)}")
\t\t(date "{today}")
\t\t(rev "0.1")
\t\t(company "{esc(a.company)}")
\t)
\t(lib_symbols)
\t(sheet_instances
\t\t(path "/"
\t\t\t(page "1")
\t\t)
\t)
\t(embedded_fonts no)
)
"""
    (dst / f"{stem}.kicad_sch").write_text(sch, encoding="utf-8", newline="\n")
    pro = {
        "meta": {"filename": f"{stem}.kicad_pro", "version": 3},
        # Board Setup > Pre-defined Sizes (toolbar dropdowns; W / Shift+W cycle track widths while routing). KiCad keeps a
        # 0 entry first ("use the net class"). Values buildable at JLCPCB without surcharge; edit to the board's fab.
        "board": {"design_settings": {
            "track_widths": [0.0] + PREDEFINED_TRACKS,
            "via_dimensions": [{"diameter": 0.0, "drill": 0.0}] + [{"diameter": d, "drill": h} for d, h in PREDEFINED_VIAS],
            "diff_pair_dimensions": [{"gap": 0.0, "via_gap": 0.0, "width": 0.0}],
        }},
        "schematic": {"top_level_sheets": [{"filename": f"{stem}.kicad_sch", "name": stem, "uuid": root_uuid}]},
        "sheets": [[root_uuid, stem]],
    }
    (dst / f"{stem}.kicad_pro").write_text(json.dumps(pro, indent=2) + "\n", encoding="utf-8", newline="\n")

    # empty project library
    sym = ROOT / "lib" / "symbols" / f"{a.lib_name}.kicad_sym"
    pretty = ROOT / "lib" / "footprints" / f"{a.lib_name}.pretty"
    if not sym.exists():
        sym.parent.mkdir(parents=True, exist_ok=True)
        sym.write_text(f"(kicad_symbol_lib (version {SYMLIB_VERSION}) (generator hw_new_board)\n)\n",
                       encoding="utf-8", newline="\n")
    pretty.mkdir(parents=True, exist_ok=True)
    (ROOT / "lib" / "vendor").mkdir(parents=True, exist_ok=True)

    print(f"created {dst.relative_to(ROOT)}  (root sheet {root_uuid})")
    if not a.no_check:
        check(dst / f"{stem}.kicad_sch")
    print("next: open the project in KiCad, fill board.toml and the scope doc (CHECKLIST.md Phase 1), commit")


def check(sch):
    if not Path(KICAD_CLI).exists():
        print(f"(kicad-cli not found at {KICAD_CLI}; skipped the check)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        for args in (["sch", "erc", "--exit-code-violations", "-o", f"{tmp}/erc.rpt"],
                     ["sch", "export", "netlist", "-o", f"{tmp}/net.xml"]):
            r = subprocess.run([str(KICAD_CLI), *args, str(sch)], capture_output=True, text=True)
            if r.returncode:
                sys.exit(f"kicad-cli {' '.join(args[:2])} failed ({r.returncode}):\n{r.stdout}{r.stderr}")
    print("kicad-cli: ERC clean, netlist exports")


if __name__ == "__main__":
    main()
