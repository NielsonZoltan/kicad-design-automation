"""Inner-layer routing with Freerouting: In1.Cu and In2.Cu only (F.Cu and B.Cu are GND pours).

WHAT IT DOES
  Freerouting is a free autorouter (a Java program) that draws the traces for you. KiCad talks to it through two
  files: a DSN file (the board and what must be connected, "Specctra" format) goes out, and a SES file (the routed
  "session": tracks and vias) comes back. This script prepares the board so Freerouting only routes the two inner
  layers, runs it, and brings the result back in.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/route_inner.py --board B [--pcb F] [--passes N] [--cap-width MM]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/route_inner.py --board hardware/<BOARD>
  --passes N       Freerouting passes (default 100)
  --cap-width MM   route power nets at most this wide (widen them by hand afterwards)
  --pcb F          work on another .kicad_pcb with the same board.toml settings

PSEUDOCODE
  Run after placement and tools/fanout.py. Steps:
    1. Project rules: net classes for the power nets ([pcb.netclasses]) are written into the .kicad_pro, each a copy
       of the board's own Default class (set in Board Setup from the scope) with its own track width.
    2. Lock everything already on the board, set the GND pours aside, and fence F.Cu and B.Cu off with "no tracks" rule
       areas (vias allowed). (Making them power layers instead hides the SMD pads and Freerouting then routes nothing.)
    3. Export DSN, keep only the plated-through pins ([pcb] through_refs, default fixed_refs: castellations, THT
       connectors) in each net so Freerouting joins the fan-out VIAS (each SMD pad is already wired to its via on
       F.Cu), drop GND's pins (the pours connect it), run Freerouting, import the SES.
    4. Remove the rule areas, put the GND pours back and fill them.
  Keep the PCB editor closed while it runs. Treat the result as a rough start for the hand routing.

  board.toml: [pcb] fixed_refs, through_refs (optional), copper_edge_clearance (optional; castellated boards: 0);
  [pcb.netclasses]. Freerouting: FREEROUTING_JAR / FREEROUTING_JAVA env vars, else ~/.kicad-mcp (KiCad MCP install).

TERMS
  rule area (keep-out): a zone that forbids tracks / vias / pour in an area instead of adding copper.
  netclass: a named group of nets sharing a track width and clearance (here: the power nets, wider).

Generalized from Series-Infra tools/route_inner.py (cf05a56; synced to 7e154ee: set_rules() no longer writes fixed
JLCPCB numbers; Series-Infra takes them from its series design_rules.toml, here the board's Default class is kept).
"""
import json, os, re, subprocess
from pathlib import Path
import pcbnew
from hwpcb import setup, opt, fixed_refs
from hwboard import assert_closed

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
PASSES = opt(args, "--passes", "100")
CAP_W = opt(args, "--cap-width", None, float)   # route power narrower, widen by hand
THREADS = str(max(1, (os.cpu_count() or 2) - 1))   # used by the optimizer stage
PRO = PCB.with_suffix(".kicad_pro")
OUT = PCB.parent / "freeroute"                  # DSN / SES files go here
FR = Path.home() / ".kicad-mcp"
JAR = Path(os.environ.get("FREEROUTING_JAR", FR / "freerouting.jar"))
# QOL: next() raises a bare StopIteration if the bundled Java isn't there; print where Freerouting is expected instead.
JAVA = Path(os.environ["FREEROUTING_JAVA"]) if "FREEROUTING_JAVA" in os.environ else next((FR / "jre25").glob("*/bin/" + ("java.exe" if os.name == "nt" else "java")))
mm, MM = pcbnew.FromMM, pcbnew.ToMM             # mm -> KiCad internal units (nm), and back
# AGENT: still hard-coded here: the default Freerouting install (~/.kicad-mcp/jre25 + freerouting.jar, see the KiCad MCP doc);
#   (set_rules() keeps the board's own Default class and minima, from Board Setup); and the assumption
#   that F.Cu and B.Cu are GND pours and only In1/In2 route (GND / sig / sig / GND). Change set_rules() and the
#   keep-out layers for another stack-up. Ported, not regression-tested against rev 1.

CLASSES = {name: (c["width"], c["nets"]) for name, c in cfg["netclasses"].items()}   # name: (track width mm, nets)
THROUGH = cfg.get("through_refs", fixed_refs(board, cfg))                         # plated-through parts
EDGE_PINS = tuple(f"{r}-" for r in THROUGH)                                       # DSN pin names: "J501-12"
CASTELLATED = bool(cfg.get("edge_refs") or board.cfg.get("edge", {}).get("refs"))
EDGE_CLR = cfg.get("copper_edge_clearance", 0.0 if CASTELLATED else None)       # None: leave the board's value


# ---------------------------------------------------------------------------------------------------------------
# Step 1: project rules
# ---------------------------------------------------------------------------------------------------------------
def set_rules():
    """This board's net classes ([pcb.netclasses], each a copy of the board's Default class with its own width) into
    the .kicad_pro; CAP_W caps power widths for routing. The Default class and the board minima are left as set in
    Board Setup (Series-Infra writes its series rules here, design_rules.apply_pro)."""
    d = json.loads(PRO.read_text(encoding="utf-8"))
    r = d["board"]["design_settings"]["rules"]
    if EDGE_CLR is not None:              # castellations: 0, and the .kicad_dru rule restores 0.5 mm elsewhere
        r["min_copper_edge_clearance"] = float(EDGE_CLR)
    ns = d.setdefault("net_settings", {})
    default = next(c for c in ns["classes"] if c["name"] == "Default")
    ns["classes"] = [default]
    for name, (w, _) in CLASSES.items():
        c = dict(default); c.update({"name": name, "track_width": min(w, CAP_W) if CAP_W else w, "priority": 0})
        ns["classes"].append(c)
    ns["netclass_patterns"] = [{"netclass": name, "pattern": n} for name, (_, nets) in CLASSES.items() for n in nets]
    PRO.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------------------------------------------
# Step 2 helper: a "no tracks" rule area over the whole board on one layer
# ---------------------------------------------------------------------------------------------------------------
def keepout(b, layer):
    z = pcbnew.ZONE(b)
    z.SetIsRuleArea(True)
    z.SetLayer(layer)
    # forbid tracks only: vias, pads, pours and footprints stay allowed
    z.SetDoNotAllowTracks(True)
    z.SetDoNotAllowVias(False)
    z.SetDoNotAllowPads(False)
    z.SetDoNotAllowZoneFills(False)
    z.SetDoNotAllowFootprints(False)
    bb = b.GetBoardEdgesBoundingBox()
    z.Outline().NewOutline()
    for x, y in ((bb.GetLeft(), bb.GetTop()), (bb.GetRight(), bb.GetTop()), (bb.GetRight(), bb.GetBottom()), (bb.GetLeft(), bb.GetBottom())):
        z.Outline().Append(x, y)
    z.SetZoneName(f"ROUTE_KEEPOUT_{b.GetLayerName(layer)}")
    b.Add(z)


# ---------------------------------------------------------------------------------------------------------------
# Step 3 helper: trim the DSN net pin lists
# ---------------------------------------------------------------------------------------------------------------
def vias_only(dsn):
    """Route via to via: drop every SMD pad from the nets (the fan-out already joined each to its via). Keep the
    through_refs pins (castellations: plated through to In1/In2). GND keeps none: the pours connect it."""
    text = dsn.read_text(encoding="utf-8")
    out, pos = [], 0
    # each "(net NAME (pins A-1 B-2 ...)" block: rewrite only the pin list (group 2), copy everything between
    for m in re.finditer(r"\(net (\S+)\s*\(pins([^()]*)\)", text):
        net, pins = m.group(1).strip('"'), m.group(2).split()
        keep = [] if net == "GND" else [p for p in pins if p.startswith(EDGE_PINS)]
        out += [text[pos:m.start(2)], " " + " ".join(keep)]
        pos = m.end(2)
    out.append(text[pos:])
    dsn.write_text("".join(out), encoding="utf-8")


def main():
    # ---- Step 1 ----
    set_rules()

    # ---- Step 2: lock existing copper, set pours aside, fence off F.Cu / B.Cu ----
    b = pcbnew.LoadBoard(str(PCB))
    for t in b.GetTracks():
        t.SetLocked(True)                   # Freerouting must not move the fan-out
    for layer in (pcbnew.F_Cu, pcbnew.In1_Cu, pcbnew.In2_Cu, pcbnew.B_Cu):   # (In1 was a plane in the old stack-up)
        b.SetLayerType(layer, pcbnew.LT_SIGNAL)
    # set the GND pours aside and fence F.Cu/B.Cu off with "no tracks" areas (vias allowed)
    # (remember each pour's layer, net, outline and settings so it can be rebuilt in step 4)
    # QOL: only outline 0 is saved, so a pour with holes or several outlines comes back simplified.
    pours = []
    for z in [b.GetArea(i) for i in range(b.GetAreaCount())]:
        if not z.GetIsRuleArea():
            ol = z.Outline().COutline(0)
            pours.append((z.GetLayer(), z.GetNetname(), [(ol.CPoint(i).x, ol.CPoint(i).y) for i in range(ol.PointCount())],
                          z.GetLocalClearance(), z.GetMinThickness(), z.GetThermalReliefGap(), z.GetThermalReliefSpokeWidth(),
                          z.GetZoneName()))
            b.Delete(z)
    keepout(b, pcbnew.F_Cu)
    keepout(b, pcbnew.B_Cu)

    # ---- Step 3: DSN out, Freerouting, SES in ----
    OUT.mkdir(exist_ok=True)
    dsn, ses = OUT / f"{PCB.stem}.dsn", OUT / f"{PCB.stem}.ses"
    print("DSN export:", pcbnew.ExportSpecctraDSN(b, str(dsn)))
    vias_only(dsn)
    # -de in, -do out, -mp max passes, -mt optimizer threads; no window
    r = subprocess.run([str(JAVA), "-jar", str(JAR), "-de", str(dsn), "-do", str(ses), "-mp", PASSES,
                        "-mt", THREADS, "--gui.enabled=false"], capture_output=True, text=True)
    # print only the progress / error lines (last 3000 characters)
    # QOL: a failed Freerouting run (r.returncode != 0, no SES) isn't caught before the import; check and stop early.
    print(chr(10).join(l for l in (r.stdout + r.stderr).splitlines()
                       if any(k in l for k in ("pass #", "stage completed", "ERROR", "Exception")))[-3000:])
    print("SES import:", pcbnew.ImportSpecctraSES(b, str(ses)))

    # ---- Step 4: remove the fences, rebuild the pours, fill, save ----
    for z in [b.GetArea(i) for i in range(b.GetAreaCount())]:
        if z.GetIsRuleArea() and z.GetZoneName().startswith("ROUTE_KEEPOUT"):
            b.Delete(z)
    for layer, net, pts, clr, minw, gap, spoke, name in pours:
        z = pcbnew.ZONE(b)
        z.SetLayer(layer)
        z.SetNet(b.FindNet(net))
        z.Outline().NewOutline()
        for x, y in pts:
            z.Outline().Append(x, y)
        z.SetLocalClearance(clr)
        z.SetMinThickness(minw)
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
        z.SetThermalReliefGap(gap)
        z.SetThermalReliefSpokeWidth(spoke)
        z.SetZoneName(name)
        b.Add(z)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))
    print("saved", PCB)


if __name__ == "__main__":
    main()
