"""Release outputs for one board, gated on clean checks, named after the git tag.

    python tools/release.py --board hardware/<BOARD> [--tag <board>-rev1] [--draft] [--out DIR]

Gates (any failure stops the release unless --draft):
  - the board folder has no uncommitted changes, and HEAD carries the tag (create it first:
    git tag -a <board>-rev1 -m "..."); --draft skips both and names the folder draft-<hash>
  - ERC: 0 errors (kicad-cli sch erc --severity-error)
  - DRC: 0 errors, 0 unconnected, 0 schematic-parity issues of any severity (zones refilled in memory, board not saved)
Outputs in hardware/<BOARD>/outputs/<tag>/ (gitignored; copy the folder to the shared drive under the same name):
  fab/        Gerbers (every copper, mask, paste, silk layer + Edge.Cuts) and Excellon drill (PTH/NPTH split, map)
  <name>_<tag>_fab.zip   the fab/ folder zipped, ready to upload
  <name>_<tag>_bom.csv   grouped BOM with Manufacturer/MPN, DNP excluded
  <name>_<tag>_pos.csv   placement (CPL), mm, both sides, DNP excluded
  <name>_<tag>_schematic.pdf, <name>_<tag>.step, erc.json, drc.json
  MANIFEST.md  tag, commit, KiCad version, gate results, SHA-256 of every file

Fab-house specifics (column names for the BOM/CPL, layer naming) differ: adapt `bom_fields` / pos columns in
[release] of board.toml, or post-process; don't hand-edit the outputs. Keys ([release], all optional):
  bom_fields = "Reference,Value,Footprint,Manufacturer,MPN,${QUANTITY},${DNP}"
  bom_group_by = "Value,Footprint,MPN"
  step = true
  extra_layers = ["User.Comments"]   # more layers plotted to fab/ (e.g. a fab-notes / stack-up table layer)
Board stamp: the release passes text variables to ERC, DRC and every plot, so silkscreen text like
  "${RELEASE_TAG}  ${GIT_HASH}  ${RELEASE_DATE}" shows the real tag, commit and date without editing the board (the
  hash would be stale the moment the edit was committed). Give the three a placeholder value in the project's
  text variables (Schematic / Board Setup > Text Variables) so the editors and DRC resolve them between releases.
"""
import datetime, hashlib, json, re, shutil, subprocess, sys, zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hwboard import load, KICAD_CLI  # noqa: E402

LAYER_RX = re.compile(r'^\s*\(\d+\s+"([^"]+)"\s+(signal|power|mixed|jumper|user)', re.M)
FAB_LAYERS = ("F.Paste", "B.Paste", "F.Silkscreen", "B.Silkscreen", "F.Mask", "B.Mask", "Edge.Cuts")


def cli(*args, check=True):
    r = subprocess.run([str(KICAD_CLI), *map(str, args)], capture_output=True, text=True)
    if check and r.returncode:
        sys.exit(f"kicad-cli {' '.join(map(str, args[:3]))} failed ({r.returncode}):\n{r.stdout}{r.stderr}")
    return r


def git(*args, cwd):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


def main():
    board, args = load()
    draft = "--draft" in args
    rel = board.cfg.get("release", {})
    repo = board.dir
    code, top = git("rev-parse", "--show-toplevel", cwd=repo)
    if code:
        sys.exit("not in a git repo: releases come from committed, tagged designs")
    _, commit = git("rev-parse", "--short", "HEAD", cwd=repo)
    _, dirty = git("status", "--porcelain", "--", str(board.dir), cwd=repo)
    tag = args[args.index("--tag") + 1] if "--tag" in args else git("describe", "--tags", "--exact-match", cwd=repo)[1]
    problems = []
    if dirty:
        problems.append(f"uncommitted changes in {board.dir}:\n{dirty}")
    if not tag:
        problems.append("HEAD has no tag (git tag -a <board>-rev1 -m ...)")
    else:
        code, tagged = git("rev-parse", "--short", f"{tag}^{{commit}}", cwd=repo)
        if code or tagged != commit:
            problems.append(f"tag {tag} is not on HEAD ({commit})")
    if problems and not draft:
        sys.exit("release stopped:\n- " + "\n- ".join(problems) + "\n(--draft to export anyway, unnamed)")
    outputs = Path(args[args.index("--out") + 1]) if "--out" in args else board.project / "outputs"
    out = outputs / f".checking-{commit}"            # renamed once the gates decide the release name
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    # text variables for the board stamp (see docstring); the name is provisional until the gates pass
    stamp = {"RELEASE_TAG": tag if (tag and not problems) else f"draft-{commit}", "GIT_HASH": commit,
             "RELEASE_DATE": datetime.date.today().isoformat()}
    dvars = [a for k, v in stamp.items() for a in ("-D", f"{k}={v}")]

    # gates
    gates = []
    cli("sch", "erc", "--format", "json", "--severity-error", *dvars, "-o", out / "erc.json", board.sch)
    erc = json.loads((out / "erc.json").read_text(encoding="utf-8"))
    n_erc = sum(len(s.get("violations", [])) for s in erc.get("sheets", []))
    gates.append(("ERC errors", n_erc))
    # --severity-all: KiCad reports schematic-parity problems (missing footprint, net conflict) as warnings, so an
    # error-only run passed a board missing parts (found 2026-11-30 on Board-M-STM32N6, F8 not yet done). DRC still
    # gates on errors only; parity and unconnected gate on everything.
    cli("pcb", "drc", "--format", "json", "--severity-all", "--schematic-parity", "--refill-zones", *dvars,
        "-o", out / "drc.json", board.pcb)
    drc = json.loads((out / "drc.json").read_text(encoding="utf-8"))
    gates += [("DRC errors", sum(v.get("severity") == "error" for v in drc.get("violations", []))),
              ("Unconnected", len(drc.get("unconnected_items", []))),
              ("Schematic parity", len(drc.get("schematic_parity", [])))]
    failed = [g for g in gates if g[1]]
    if failed and not draft:
        bad = outputs / f"FAILED-{commit}"
        shutil.rmtree(bad, ignore_errors=True)
        out.rename(bad)
        sys.exit(f"release stopped, gates failed: {failed}. Reports in {bad}")
    name = tag if (tag and not problems and not failed) else f"draft-{commit}"
    final = outputs / name
    if final.exists():
        shutil.rmtree(out)
        sys.exit(f"{final} exists: a release is never overwritten (delete it yourself if it was a draft)")
    out = out.rename(final)
    stem = f"{board.name.replace(' ', '_')}_{name}"

    # outputs
    pcb_text = board.pcb.read_text(encoding="utf-8")
    copper = [n for n, kind in LAYER_RX.findall(pcb_text) if n.endswith(".Cu")]
    fab = out / "fab"
    fab.mkdir()
    layers = copper + list(FAB_LAYERS) + list(rel.get("extra_layers", []))
    cli("pcb", "export", "gerbers", "-o", fab, "-l", ",".join(layers),
        "--check-zones", "--subtract-soldermask", *dvars, board.pcb)
    cli("pcb", "export", "drill", "-o", f"{fab}/", "--excellon-separate-th", "--generate-map",
        "--map-format", "gerberx2", board.pcb)
    cli("pcb", "export", "pos", "-o", out / f"{stem}_pos.csv", "--format", "csv", "--units", "mm",
        "--side", "both", "--exclude-dnp", board.pcb)
    cli("sch", "export", "bom", "-o", out / f"{stem}_bom.csv", "--exclude-dnp",
        "--fields", rel.get("bom_fields", "Reference,Value,Footprint,Manufacturer,MPN,${QUANTITY},${DNP}"),
        "--group-by", rel.get("bom_group_by", "Value,Footprint,MPN"), board.sch)
    cli("sch", "export", "pdf", *dvars, "-o", out / f"{stem}_schematic.pdf", board.sch)
    if rel.get("step", True):
        r = cli("pcb", "export", "step", "-o", out / f"{stem}.step", "--subst-models", board.pcb, check=False)
        if r.returncode:
            print(f"(STEP export failed, continuing: {r.stderr.strip()[:200]})")
    with zipfile.ZipFile(out / f"{stem}_fab.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(fab.iterdir()):
            z.write(f, f.name)

    # manifest
    version = cli("version").stdout.strip()
    files = sorted(p for p in out.rglob("*") if p.is_file())
    lines = [f"# {board.name} release {name}", "",
             f"- Commit: `{commit}`" + ("" if name == tag else
                 f" (DRAFT: {'; '.join([p.splitlines()[0] for p in problems] + [f'{g}: {n}' for g, n in failed])})"),
             f"- KiCad: {version}", f"- Copper layers: {', '.join(copper)}", "", "| Gate | Count |", "|---|---|"]
    lines += [f"| {g} | {n} |" for g, n in gates]
    lines += ["", "| File | SHA-256 |", "|---|---|"]
    lines += [f"| {p.relative_to(out).as_posix()} | `{hashlib.sha256(p.read_bytes()).hexdigest()[:16]}` |" for p in files]
    (out / "MANIFEST.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{'' if name == tag else 'DRAFT '}release {name}: {len(files)} files in {out}")
    for g, n in gates:
        print(f"  {g}: {n}")
    print("next: check the Gerbers in a viewer, copy the folder to the shared drive, commit the order CSV")


if __name__ == "__main__":
    main()
