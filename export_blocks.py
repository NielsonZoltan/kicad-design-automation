"""Export a board's block sheets into a KiCad design block library, with metadata, for reuse on other boards.

WHAT IT DOES
  A KiCad design block library is a folder <LIB>.kicad_blocks holding one folder per block, <name>.kicad_block, with
  <name>.kicad_sch (the circuit) and <name>.json ({"description", "keywords", "fields": {...}}). In the schematic
  editor's Design Blocks panel a block is placed as a hierarchical sheet whose pins you wire to the new board's nets.
  This tool copies every leaf sheet of a board made by split_sheets.py (a sheet with no sheets inside it) into such a
  library: symbol instance data of the source project is removed, the embedded symbol drawings stay (so the block
  opens without the source board's symbol library), and the metadata records where it came from:
    Source (repo, board, sheet file), Commit, Maturity, Pins (the sheet's hierarchical labels), Parts
    (ref value MPN), Footprint libraries (nicknames the new board must also have).
  Sheets that contain other sheets are skipped (a block is one sheet) and listed.

HOW TO RUN (from the project root)
  python tools/export_blocks.py --board hardware/<BOARD> --lib <path>/<LIB>.kicad_blocks [--maturity proto]
                                [--prefix gw] [--sheets sheets] [--dry-run]
  --maturity  proto (designed, not built) / bench (built, works on the bench) / proven (shipped)
  --prefix    short source tag put in front of each block name (gw-power-3v3_buck)
  Re-running overwrites the board's own blocks and leaves the others.

PSEUDOCODE
  1. List <board>/<sheets>/*.kicad_sch; skip those holding (sheet ...) nodes.
  2. Per sheet: block name = prefix + file stem ("__" -> "-"); read title, hierarchical labels, symbols.
  3. Strip each symbol's (instances ...); write <lib>/<name>.kicad_block/<name>.kicad_sch + <name>.json.

New 2026-12-21 (reference board: the leaf sheets of a split_sheets board exported to a private block library).
"""
import argparse, json, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hwboard import load


def strip_instances(text):
    """Remove every '(instances ...)' block (balanced parentheses) from a schematic's text."""
    out, i = [], 0
    while True:
        j = text.find("(instances", i)
        if j < 0:
            out.append(text[i:]); break
        out.append(text[i:j])
        depth, k = 0, j
        while True:
            c = text[k]
            if c == '"':
                k = text.index('"', k + 1)
                while text[k - 1] == "\\":
                    k = text.index('"', k + 1)
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        i = k + 1
        while i < len(text) and text[i] in " \t\r\n" and text[i] != "\n":
            i += 1
        if i < len(text) and text[i] == "\n":
            i += 1
    return re.sub(r"\n[ \t]*\n", "\n", "".join(out))


def props(sym):
    return dict(re.findall(r'\(property "([^"]+)" "((?:[^"\\]|\\.)*)"', sym))


def symbols(text):
    """Yield the text of each placed symbol (top-level '(symbol' with a lib_id)."""
    for m in re.finditer(r'\n\t\(symbol\n(?:\t\t\(lib_name .*\n)?\t\t\(lib_id "([^"]+)"', text):
        start = m.start() + 1
        end = text.find("\n\t)\n", start)
        yield m.group(1), text[start:end]


def main():
    board, rest = load()
    ap = argparse.ArgumentParser()
    ap.add_argument("--lib", required=True)
    ap.add_argument("--maturity", default="proto", choices=["proto", "bench", "proven"])
    ap.add_argument("--prefix", default="")
    ap.add_argument("--from-flat", action="store_true", help="Record the flat board as source for temporary splits")
    ap.add_argument("--sheets", default="sheets")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(rest)
    lib = Path(a.lib)
    src = board.project / a.sheets
    repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=board.project, capture_output=True,
                               text=True).stdout.strip())
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=board.project, capture_output=True,
                            text=True).stdout.strip()
    maturity = {"proto": "proto (designed, not built)", "bench": "bench (built, works on the bench)",
                "proven": "proven (shipped)"}[a.maturity]
    done, skipped = [], []
    for f in sorted(src.glob("*.kicad_sch")):
        text = f.read_text(encoding="utf-8")
        if re.search(r"^\t\(sheet\n", text, re.M):
            skipped.append(f.name); continue
        name = (a.prefix + "-" if a.prefix else "") + f.stem.replace("__", "-")
        title = re.search(r'\(title "((?:[^"\\]|\\.)*)"\)', text)
        title = title.group(1) if title else f.stem
        pins = sorted(set(re.findall(r'\(hierarchical_label "((?:[^"\\]|\\.)*)"', text)))
        parts, fplibs = [], set()
        for lib_id, s in symbols(text):
            p = props(s)
            ref = p.get("Reference", "?")
            if ref.startswith("#"):
                continue
            mpn = p.get("MPN", "")
            parts.append(f"{ref} {p.get('Value', '')}" + (f" {mpn}" if mpn and mpn != p.get("Value") else ""))
            if ":" in p.get("Footprint", ""):
                fplibs.add(p["Footprint"].split(":")[0])
        origin = f"{Path(board.sch).name} -> {f.name}" if a.from_flat else f"{a.sheets}/{f.name}"
        meta = {"description": title,
                "keywords": " ".join(sorted(set(re.findall(r"[a-z0-9+]+", (f.stem + " " + title).lower())))),
                "fields": {"Source": f"{repo.name} {board.project.relative_to(repo).as_posix()}/{origin}",
                           "Commit": commit, "Maturity": maturity, "Pins": ", ".join(pins),
                           "Parts": "; ".join(parts), "Footprint libraries": ", ".join(sorted(fplibs))}}
        done.append((name, len(pins), len(parts)))
        if a.dry_run:
            continue
        d = lib / f"{name}.kicad_block"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{name}.kicad_sch").write_text(strip_instances(text), encoding="utf-8")
        (d / f"{name}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    for n, p, k in done:
        print(f"{n}: {p} pins, {k} parts")
    print(f"{len(done)} blocks {'(dry run)' if a.dry_run else 'written to ' + str(lib)}; "
          f"skipped (contain sheets): {', '.join(skipped) or 'none'}")


if __name__ == "__main__":
    main()
