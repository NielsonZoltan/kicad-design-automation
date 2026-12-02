"""Check tools.toml against the code: every tool listed once, `uses` = the local files it imports or runs,
`requires` covers its third-party imports, groups known, versions semver. Exit 1 on any mismatch.

  python dev/check_manifest.py           # check
  python dev/check_manifest.py --print   # computed uses / requires per tool (to fill in a new entry)
"""
import ast, re, sys, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STD = set(sys.stdlib_module_names)
PIP = {"PIL": "pillow", "pymupdf": "pymupdf", "fitz": "pymupdf", "numpy": "numpy", "scipy": "scipy",
       "pcbnew": "kicad", "requests": "requests"}
GROUPS = {"common", "standalone", "parts", "schematic", "footprints", "pcb", "checks", "project"}


def scan(path, mods):
    s = path.read_text(encoding="utf-8")
    imp = set()
    for n in ast.walk(ast.parse(s)):
        if isinstance(n, ast.Import):
            imp |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            imp.add(n.module.split(".")[0])
    runs = set(re.findall(r'"([a-z_0-9]+)\.py"', s)) & mods
    uses = sorted(((imp & mods) | runs) - {path.stem})
    ext = sorted({PIP.get(i, i) for i in imp - mods - STD})
    return uses, ext


def main():
    mods = {p.stem for p in ROOT.glob("*.py")}
    man = tomllib.loads((ROOT / "tools.toml").read_text(encoding="utf-8"))["tools"]
    bad = []
    for name in sorted(mods | set(man)):
        if name not in mods:
            bad.append(f"{name}: in tools.toml but no {name}.py"); continue
        uses, ext = scan(ROOT / f"{name}.py", mods)
        if "--print" in sys.argv:
            print(f"{name:26} uses={uses} requires={ext}"); continue
        t = man.get(name)
        if t is None:
            bad.append(f"{name}.py not in tools.toml"); continue
        if t.get("group") not in GROUPS:
            bad.append(f"{name}: group {t.get('group')!r} not one of {sorted(GROUPS)}")
        if not re.fullmatch(r"\d+\.\d+\.\d+", t.get("version", "")):
            bad.append(f"{name}: version {t.get('version')!r} is not X.Y.Z")
        if sorted(t.get("uses", [])) != uses:
            bad.append(f"{name}: uses {sorted(t.get('uses', []))} but the code uses {uses}")
        missing = set(ext) - set(t.get("requires", []))
        if missing:
            bad.append(f"{name}: requires is missing {sorted(missing)}")
    for b in bad:
        print("MISMATCH:", b)
    if "--print" not in sys.argv:
        print(f"tools.toml: {len(man)} tools, {len(bad)} mismatches")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
