"""Writes the tool catalog in README.md (between the CATALOG markers) from tools.toml. --check: exit 1 if stale."""
import sys, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORDER = [("standalone", "Standalone: copy one file, no board config"),
         ("parts", "Parts: DigiKey search and BOM check (API credentials)"),
         ("schematic", "Schematic: plaintext schematic as the connectivity source of truth"),
         ("footprints", "Footprint generators: castellations, shields, selector jumpers"),
         ("pcb", "PCB: placement and routing pipeline (KiCad's Python)"),
         ("checks", "Post-route checks, maps and copper widening (KiCad's Python)"),
         ("project", "Project: new board, gated release, bring-up sheet"),
         ("common", "Shared helpers (copied along with the tools that use them)")]
A, B = "<!-- CATALOG:START (dev/catalog.py writes this) -->", "<!-- CATALOG:END -->"


def catalog():
    man = tomllib.loads((ROOT / "tools.toml").read_text(encoding="utf-8"))["tools"]
    out = []
    for g, title in ORDER:
        out += [f"### {title}", "", "| Tool | What it does | Needs beside it | Requires | Version |", "|---|---|---|---|---|"]
        for n, t in man.items():
            if t["group"] != g:
                continue
            exp = " *(experimental)*" if t["status"] == "experimental" else ""
            note = (f" Needs: {t['needs']}." if t.get("needs") else "") + (f" Limits: {t['limits']}." if t.get("limits") else "")
            uses = ", ".join(f"`{u}`" for u in t["uses"]) or "–"
            req = ", ".join(t["requires"]) or "–"
            out.append(f"| [`{n}.py`]({n}.py){exp} | {t['summary']}.{note} | {uses} | {req} | {t['version']} |")
        out.append("")
    return "\n".join(out)


def main():
    p = ROOT / "README.md"
    s = p.read_text(encoding="utf-8")
    i, j = s.index(A) + len(A), s.index(B)
    new = s[:i] + "\n\n" + catalog() + "\n" + s[j:]
    if "--check" in sys.argv:
        if new != s:
            sys.exit("README.md catalog is stale: run python dev/catalog.py")
        print("README catalog up to date")
    else:
        p.write_text(new, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
