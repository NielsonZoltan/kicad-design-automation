"""Run every check and map on a board's saved PCB + schematic and print a short summary. Read-only (safe with KiCad open).

WHAT IT DOES
  Runs, in parallel: DRC (zones refilled in memory, schematic parity, all severities), ERC, netlist diff vs the
  plaintext schematic, proximity_check, ref_check, current_check, layout_score, weak_map, ring_map (per shield frame),
  prox_map. Maps go to the maps folder, reports to maps/reports/. Prints one line or block per check.
  A check whose board.toml section is missing is skipped (said so in the summary).

HOW TO RUN (board repo root; any Python 3: it calls KiCad's Python and kicad-cli itself)
  python tools/check_all.py --board hardware/<board>           # everything
  python tools/check_all.py --board hardware/<board> --maps    # only the maps (weak, ring, prox), ~1 min

BOARD.TOML
  [checks]
  plaintext = "docs/<name> - Plaintext Schematic.md"   # netlist_diff source of truth (relative to board.toml)
  maps = "layout_study/maps"                            # output folder (default "maps")
  rings = ["SH201"]                                     # shield frame refs for ring_map.py (none: skipped)
  current_args = ["--inner-oz", "1"]                    # extra current_check.py arguments
  proximity / ref_check / weak_map need [pcb.proximity] / [pcb.ref_check] (weak_map needs nothing).

PSEUDOCODE
  1. Load board.toml; build the job list (skip jobs whose config is missing); start each as a subprocess.
  2. Wait for all; summarise DRC / ERC JSON by severity + type (errors listed with positions); grep each other tool's
     headline; print.
Generalized from Board-M-STM32N6-VFBGA178 layout_study/check_all.py (2026-12-02); copied from Series-Infra 997485c (series_board -> hwboard).
# KiCad paths from hwboard (KICAD_DIR override; .exe names on Windows only).
"""
import collections, json, re, subprocess, sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
from hwboard import load as load_board, KICAD_PY, KICAD_CLI   # noqa: E402

KPY = str(KICAD_PY)


def summarise(path, groups):
    d = json.loads(path.read_text(encoding="utf-8"))
    lines = []
    for g in groups:
        v = d.get(g, []) if g != "sheets" else [x for s in d["sheets"] for x in s["violations"]]
        c = collections.Counter((x["severity"], x["type"]) for x in v)
        lines.append(f"  {g}: {len(v)}  " + ", ".join(f"{s} {t} {n}" for (s, t), n in sorted(c.items())))
        for x in v:
            if x["severity"] == "error" or g in ("unconnected_items", "schematic_parity") or x["type"] == "via_dangling":
                lines.append("    " + x["type"] + ": " + "; ".join(f"{i['description'][:50]} @({i['pos']['x']:.2f},{i['pos']['y']:.2f})" for i in x["items"]))
    return lines


def main():
    board, args = load_board()
    maps_only = "--maps" in args
    ck = board.cfg.get("checks", {})
    pcb = board.cfg.get("pcb", {})
    MAPS = board.path(ck.get("maps", "maps"))
    REP = MAPS / "reports"
    REP.mkdir(parents=True, exist_ok=True)
    BRD, SCH, BD = str(board.pcb), str(board.sch), ["--board", str(board.dir)]
    jobs, skipped = {}, []
    jobs["drc"] = [str(KICAD_CLI), "pcb", "drc", "--refill-zones", "--schematic-parity", "--severity-all", "--format", "json", "-o", str(REP / "drc.json"), BRD]
    jobs["erc"] = [str(KICAD_CLI), "sch", "erc", "--severity-all", "--format", "json", "-o", str(REP / "erc.json"), SCH]
    if ck.get("plaintext"):
        jobs["netlist"] = [sys.executable, str(TOOLS / "netlist_diff.py"), str(board.path(ck["plaintext"])), SCH]
    else:
        skipped.append("netlist (no [checks] plaintext)")
    if "proximity" in pcb:
        jobs["proximity"] = [KPY, str(TOOLS / "proximity_check.py"), *BD, BRD, "-o", str(REP / "proximity.md")]
        jobs["proxmap"] = [KPY, str(TOOLS / "prox_map.py"), *BD, BRD, "-o", str(MAPS)]
    else:
        skipped.append("proximity / prox_map (no [pcb.proximity])")
    if "ref_check" in pcb:
        jobs["ref"] = [KPY, str(TOOLS / "ref_check.py"), *BD, BRD]
    else:
        skipped.append("ref_check (no [pcb.ref_check])")
    jobs["current"] = [KPY, str(TOOLS / "current_check.py"), *BD, *ck.get("current_args", [])]
    jobs["score"] = [KPY, str(TOOLS / "layout_score.py"), *BD]
    jobs["weak"] = [KPY, str(TOOLS / "weak_map.py"), *BD, BRD, "-o", str(MAPS)]
    for ref in ck.get("rings", []):
        jobs[f"ring_{ref}"] = [KPY, str(TOOLS / "ring_map.py"), BRD, "--ref", ref, "-o", str(MAPS)]
    if maps_only:
        jobs = {k: c for k, c in jobs.items() if k in ("weak", "proxmap") or k.startswith("ring_")}
    cwd = board.dir
    procs = {k: subprocess.Popen(c, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
             for k, c in jobs.items()}
    out = {k: p.communicate()[0] for k, p in procs.items()}
    for k, t in out.items():
        (REP / f"{k}.txt").write_text(t, encoding="utf-8")

    def grab(k, pat):
        if k not in out:
            return ["(skipped)"]
        return [l.strip() for l in out[k].splitlines() if re.search(pat, l)] or [f"(no summary line; see {REP / (k + '.txt')})"]

    if not maps_only:
        print("DRC"); print("\n".join(summarise(REP / "drc.json", ["violations", "unconnected_items", "schematic_parity"])))
        print("ERC (positions in KiCad's 100 mm units: x 2.07 = 207 mm)"); print("\n".join(summarise(REP / "erc.json", ["sheets"])))
        print("netlist diff:", grab("netlist", r"differences")[-1])
        if "proximity" in out:
            p = REP / "proximity.md"
            print("proximity:", p.read_text(encoding="utf-8").split("**")[1] if p.exists() else "failed")
        print("ref_check:"); [print("  " + l) for l in grab("ref", r"%\) without")]
        print("layout_score:", grab("score", r"/\d+ pass")[0])
        fails = grab("current", r"2152-ish: [1-9]")
        print("current (2152-style):", "all pass" if fails[0].startswith("(no") else f"{len(fails)} nets fail, see reports/current.txt")
    for k in out:
        if k.startswith("ring_"):
            print(f"ring_map {k[5:]}:", grab(k, r"vias on the ring")[0])
    print("prox_map:", grab("proxmap", r"hits")[0])
    sev = collections.Counter(re.findall(r"^\| \d+ \| (FIX|CHECK) ", out.get("weak", ""), re.M))
    print(f"weak_map: {sev['FIX']} FIX, {sev['CHECK']} CHECK; FIX list:")
    [print("  " + l) for l in out.get("weak", "").splitlines() if re.match(r"^\| \d+ \| FIX ", l)]
    for s in skipped:
        print("skipped:", s)
    print("maps:", *sorted(str(p) for p in MAPS.glob("*.png")), sep="\n  ")


if __name__ == "__main__":
    main()
