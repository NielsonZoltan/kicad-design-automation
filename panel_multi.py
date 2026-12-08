"""Build a panel of DIFFERENT boards in one routed frame, joined by mouse-bite corner tabs (one fab order, one stencil).

WHAT IT DOES
  panel.py frames one board. This puts several boards side by side in a row, each in its own routed channel with the
  same corner tabs, mouse bites and copper keep-outs as panel.py, inside one frame with tooling holes and rail
  fiducials. The fab and stencil see one design; you snap the boards out after assembly.

HOW TO RUN (KiCad's Python, every PCB editor closed)
    "C:/Program Files/KiCad/10.0/bin/python.exe" tools/panel_multi.py --out panel/pair_panel.kicad_pcb \
        --settings hardware/<A>/board.toml \
        --pcb hardware/<A>/<a>.kicad_pcb --stamp "<tag>|<hash>|<date>" \
        --pcb ../other/<b>.kicad_pcb --stamp "<tag>|<hash>|<date>"

  --settings  a board.toml whose [pcb.panel] gives frame, channel, tab, bites, bite_d, bite_out, keepout, tool_d,
              fid_offset (same keys as panel.py); optional gap (mm of frame material between two boards' channels,
              default = frame)
  --pcb       a source board (read, never changed); left to right in the order given, centred on the first board
  --stamp     optional, after a --pcb: values for ${RELEASE_TAG}|${GIT_HASH}|${RELEASE_DATE} in that board's text.
              Each board keeps its own release stamp as literal text (one panel can't hold two values of a variable)
  Writes OUT (+ the first board's .kicad_pro / .kicad_dru, so DRC has rules) and prints each board's offset: the
  pick-and-place job places every board's own position file at that offset.

WHY TWO PASSES
  Copper pours are filled per board, in a copy that sits next to that board's own project file, so each fill uses
  that board's own net classes and clearances (a USB pair class on one board must not be refilled with another
  board's defaults). Pass 1 (one fresh process per board): drop its fiducials and the GND vias in the tab corners,
  add the corner keep-outs, write the stamp, fill. Pass 2: merge the filled copies (nets prefixed per board, so
  nothing joins across boards), delete the board outlines, draw frame / channels / bites / tooling / fiducials.
  The panel is NOT refilled: plot it as saved (kicad-cli plots don't refill unless asked).

TERMS
  mouse bites: a row of small holes across a tab, so it snaps cleanly like a perforated stamp.
  fiducial: a copper target the pick-and-place camera uses to find the panel; asymmetric so it can't load rotated.
  tooling hole: a hole that drops onto a pin of a stencil jig.

# AGENT: boards in one row only; rectangular outlines assumed (tabs at the Edge.Cuts bounding-box corners, as in
#   panel.py). Parts overhanging an edge (e.g. a USB-C mid-mount) must overhang less than `channel`: checked below.
#   All boards must have the same copper layer count; the first board's layer setup and rules are the panel's.
"""
import math, shutil, subprocess, sys, tempfile, tomllib
from pathlib import Path
import pcbnew

mm, MM = pcbnew.FromMM, pcbnew.ToMM
V = lambda x, y: pcbnew.VECTOR2I(mm(x), mm(y))
STOCK_FP = Path("C:/Program Files/KiCad/10.0/share/kicad/footprints")   # fallback; hwboard's path wins
try:
    sys.path.insert(0, str(Path(__file__).parent))
    from hwboard import STOCK_FP  # noqa: F811  (the toolkit's own KiCad library path, if available)
except Exception:
    pass


def dup(x):
    """Copy of a board item (FOOTPRINT.Duplicate takes addToParentGroup; the others take nothing)."""
    try:
        c = x.Duplicate(False)
    except TypeError:
        c = x.Duplicate()
    return c.Cast() if hasattr(c, "Cast") else c


def sexprs(text):
    """Top-level (...) blocks of a .kicad_dru, quotes respected."""
    out, depth, start, q = [], 0, None, False
    for i, ch in enumerate(text):
        if ch == '"' and text[i - 1] != "\\":
            q = not q
        elif not q and ch == "(":
            depth += 1
            start = i if depth == 1 else start
        elif not q and ch == ")":
            depth -= 1
            if depth == 0:
                out.append(text[start:i + 1])
    return out


def scoped_rules(n, pcb):
    """Board n's own rules for the panel's .kicad_dru, limited to its nets (prefixed B<n>/):
    its custom rules (condition AND-ed with the net match) and its board-setup copper-to-edge minimum."""
    import json, re
    scope = f"A.NetName == 'B{n}/*'"
    out = [f"\n# ---- board {n} ({pcb.name}): its own rules, scoped to its nets (panel_multi.py) ----"]
    pro = pcb.with_suffix(".kicad_pro")
    if pro.exists():
        rules = json.loads(pro.read_text(encoding="utf-8")).get("board", {}).get("design_settings", {}).get("rules", {})
        if "min_copper_edge_clearance" in rules:
            out.append(f'(rule "B{n} board setup: copper to edge"\n  (constraint edge_clearance (min {rules["min_copper_edge_clearance"]}mm))\n  (condition "{scope}"))')
    dru = pcb.with_suffix(".kicad_dru")
    for r in sexprs(dru.read_text(encoding="utf-8")) if dru.exists() else []:
        if not r.startswith("(rule"):
            continue
        r = re.sub(r'^\(rule\s+"([^"]*)"', lambda m: f'(rule "B{n} {m[1]}"', r, count=1)
        if "(condition" in r:
            r = re.sub(r'\(condition\s+"((?:[^"\\]|\\.)*)"\)', lambda m: f'(condition "({m[1]}) && {scope}")', r, count=1)
        else:
            r = r[:-1].rstrip() + f'\n  (condition "{scope}"))'
        out.append(r)
    return "\n".join(out) + "\n"


def outline(b):
    """Edge.Cuts bounding box from the segment end points (not the line-width-inflated box)."""
    e = [d for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]
    xs = [MM(p.x) for d in e for p in (d.GetStart(), d.GetEnd())]
    ys = [MM(p.y) for d in e for p in (d.GetStart(), d.GetEnd())]
    return min(xs), min(ys), max(xs), max(ys)


def args_of(argv):
    out, settings, boards = None, None, []
    i = 0
    while i < len(argv):
        k = argv[i]
        if k == "--out":
            out = Path(argv[i + 1]).resolve()
        elif k == "--settings":
            settings = Path(argv[i + 1]).resolve()
        elif k == "--pcb":
            boards.append({"pcb": Path(argv[i + 1]).resolve(), "stamp": None})
        elif k == "--stamp":
            boards[-1]["stamp"] = argv[i + 1].split("|")
        i += 2
    if not (out and settings and len(boards) >= 1):
        sys.exit(__doc__)
    return out, settings, boards


# ---------------------------------------------------------------------------------------------------------------
# Pass 1 (fresh process per board): prepare and fill a copy beside the board's own project
# ---------------------------------------------------------------------------------------------------------------
def prepare(src, dst, P, stamp):
    b = pcbnew.LoadBoard(str(dst))
    X0, Y0, X1, Y1 = outline(b)
    K = P["keepout"]
    for f in [f for f in b.GetFootprints() if f.GetReference().startswith("FID")]:
        b.Delete(f)
    in_tab = lambda p: any(abs(MM(p.x) - cx) + abs(MM(p.y) - cy) < K + 0.5 for cx in (X0, X1) for cy in (Y0, Y1))
    vias = [t for t in b.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == "GND" and in_tab(t.GetPosition())]
    for t in vias:
        b.Delete(t)
    for n, (cx, cy, sx, sy) in enumerate([(X0, Y0, 1, 1), (X1, Y0, -1, 1), (X0, Y1, 1, -1), (X1, Y1, -1, -1)], 1):
        z = pcbnew.ZONE(b)
        z.SetIsRuleArea(True)
        z.SetLayerSet(pcbnew.LSET.AllCuMask())
        z.SetDoNotAllowTracks(True); z.SetDoNotAllowVias(True); z.SetDoNotAllowZoneFills(True)
        z.SetDoNotAllowPads(False); z.SetDoNotAllowFootprints(False)
        z.SetZoneName(f"TAB_KEEPOUT_{n}")
        z.Outline().NewOutline()
        for p in ((cx, cy), (cx + sx * K, cy), (cx, cy + sy * K)):
            z.Outline().Append(mm(p[0]), mm(p[1]))
        b.Add(z)
    if stamp:
        rep = dict(zip(("${RELEASE_TAG}", "${GIT_HASH}", "${RELEASE_DATE}"), stamp))
        texts = [d for d in b.GetDrawings() if isinstance(d, pcbnew.PCB_TEXT)]
        texts += [t for f in b.GetFootprints() for t in f.GraphicalItems() if isinstance(t, pcbnew.PCB_TEXT)]
        for t in texts:
            s = t.GetText()
            for k, v in rep.items():
                s = s.replace(k, v)
            t.SetText(s)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.Save(str(dst))
    # overhang check: a courtyard past the outline must stay inside the routed channel
    worst = 0.0
    for f in b.GetFootprints():
        c = f.GetCourtyard(pcbnew.F_CrtYd)
        bb = c.BBox() if c.OutlineCount() else f.GetBoundingBox(False)
        worst = max(worst, X0 - MM(bb.GetX()), Y0 - MM(bb.GetY()), MM(bb.GetRight()) - X1, MM(bb.GetBottom()) - Y1)
    print(f"  {src.name}: {len(vias)} tab-corner GND via(s) dropped, largest part overhang {max(worst, 0):.2f} mm")
    if worst > P["channel"] - 0.3:
        sys.exit(f"{src.name}: a part overhangs the outline by {worst:.2f} mm, too close to the frame (channel {P['channel']})")


if "--prepare" in sys.argv:
    i = sys.argv.index("--prepare")
    src, dst, settings = map(Path, sys.argv[i + 1:i + 4])
    stamp = sys.argv[i + 4].split("|") if len(sys.argv) > i + 4 and sys.argv[i + 4] else None
    prepare(src, dst, tomllib.loads(settings.read_text(encoding="utf-8"))["pcb"]["panel"], stamp)
    sys.exit()

# ---------------------------------------------------------------------------------------------------------------
# Pass 2: merge and frame
# ---------------------------------------------------------------------------------------------------------------
OUT, SETTINGS, BOARDS = args_of(sys.argv[1:])
P = tomllib.loads(SETTINGS.read_text(encoding="utf-8"))["pcb"]["panel"]
FRAME, CH, TAB, BITES, BITE_D, BITE_OUT, TOOL_D, FID_IN = (P[k] for k in (
    "frame", "channel", "tab", "bites", "bite_d", "bite_out", "tool_d", "fid_offset"))
GAP = P.get("gap", FRAME)
tmp = []
for i, bd in enumerate(BOARDS):
    # the copy sits in the board's own folder (same project name) so it loads that board's rules; removed at the end
    d = Path(tempfile.mkdtemp(prefix="panel_", dir=bd["pcb"].parent))
    dst = d / bd["pcb"].name
    shutil.copyfile(bd["pcb"], dst)
    for ext in (".kicad_pro", ".kicad_dru"):
        if bd["pcb"].with_suffix(ext).exists():
            shutil.copyfile(bd["pcb"].with_suffix(ext), dst.with_suffix(ext))
    subprocess.run([sys.executable, __file__, "--prepare", bd["pcb"], dst, SETTINGS, "|".join(bd["stamp"] or [])], check=True)
    tmp.append(dst)

try:
    b = pcbnew.LoadBoard(str(tmp[0]))
    boxes = [outline(b)]
    offsets = [(0.0, 0.0)]
    cy0 = (boxes[0][1] + boxes[0][3]) / 2
    for n, path in enumerate(tmp[1:], 2):
        s = pcbnew.LoadBoard(str(path))
        X0, Y0, X1, Y1 = outline(s)
        dx = boxes[-1][2] + 2 * CH + GAP - X0
        dy = cy0 - (Y0 + Y1) / 2
        boxes.append((X0 + dx, Y0 + dy, X1 + dx, Y1 + dy))
        offsets.append((dx, dy))
        nets = {}

        def net(name):
            if not name:
                return None
            key = f"B{n}/{name}"
            if key not in nets:
                ni = b.FindNet(key)
                if ni is None:
                    ni = pcbnew.NETINFO_ITEM(b, key)
                    b.Add(ni)
                nets[key] = ni
            return nets[key]

        move = V(dx, dy)
        for f in list(s.GetFootprints()):
            c = dup(f)
            pad_nets = {p.GetNumber() + "@" + str(k): p.GetNetname() for k, p in enumerate(f.Pads())}
            b.Add(c)
            for k, p in enumerate(c.Pads()):
                ni = net(pad_nets[p.GetNumber() + "@" + str(k)])
                if ni is not None:
                    p.SetNet(ni)
            c.Move(move)
        for t in list(s.GetTracks()):
            name = t.GetNetname()
            c = dup(t)
            b.Add(c)
            if net(name) is not None:
                c.SetNet(net(name))
            c.Move(move)
        for z in list(s.Zones()):
            name = z.GetNetname()
            c = dup(z)
            b.Add(c)
            if net(name) is not None:
                c.SetNet(net(name))
            c.Move(move)
        for d in list(s.GetDrawings()):
            if d.GetLayer() == pcbnew.Edge_Cuts:
                continue
            c = dup(d)
            b.Add(c)
            c.Move(move)
    for d in [d for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]:
        b.Delete(d)

    def seg(p, q):
        s_ = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_SEGMENT)
        s_.SetStart(V(*p)); s_.SetEnd(V(*q)); s_.SetLayer(pcbnew.Edge_Cuts); s_.SetWidth(mm(0.1))
        b.Add(s_)

    def poly(pts):
        for p, q in zip(pts, pts[1:] + pts[:1]):
            seg(p, q)

    def hole_fp(ref, value, pos, holes, dia):
        f = pcbnew.FOOTPRINT(b)
        f.SetReference(ref); f.SetValue(value); f.SetPosition(V(*pos))
        f.SetAttributes(pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
        f.Reference().SetVisible(False); f.Value().SetVisible(False)
        for hx, hy in holes:
            p = pcbnew.PAD(f)
            p.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
            p.SetShape(pcbnew.F_Cu, pcbnew.PAD_SHAPE_CIRCLE)
            p.SetSize(pcbnew.F_Cu, V(dia, dia)); p.SetDrillSize(V(dia, dia))
            p.SetLayerSet(p.UnplatedHoleMask()); p.SetNumber("")
            f.Add(p); p.SetPosition(V(hx, hy))
        b.Add(f)

    a, c_ = TAB / 2 * math.sqrt(2), CH
    pitch = BITE_D + 0.25
    nb = 0
    for X0, Y0, X1, Y1 in boxes:
        poly([(X0 + a, Y0), (X1 - a, Y0), (X1 - a + c_, Y0 - c_), (X0 + a - c_, Y0 - c_)])
        poly([(X0 + a, Y1), (X1 - a, Y1), (X1 - a + c_, Y1 + c_), (X0 + a - c_, Y1 + c_)])
        poly([(X0, Y0 + a), (X0, Y1 - a), (X0 - c_, Y1 - a + c_), (X0 - c_, Y0 + a - c_)])
        poly([(X1, Y0 + a), (X1, Y1 - a), (X1 + c_, Y1 - a + c_), (X1 + c_, Y0 + a - c_)])
        for (cx, cy), (sx, sy) in [((X0, Y0), (1, 1)), ((X1, Y0), (-1, 1)), ((X0, Y1), (1, -1)), ((X1, Y1), (-1, -1))]:
            nb += 1
            mx, my = cx + sx * a / 2 - sx * BITE_OUT / math.sqrt(2), cy + sy * a / 2 - sy * BITE_OUT / math.sqrt(2)
            ux, uy = sx / math.sqrt(2), -sy / math.sqrt(2)
            k = (BITES - 1) / 2
            hole_fp(f"MB{nb}", "MouseBite", (mx, my), [(mx + (i - k) * pitch * ux, my + (i - k) * pitch * uy) for i in range(BITES)], BITE_D)
    F0 = min(x[0] for x in boxes) - CH - FRAME; F1 = max(x[2] for x in boxes) + CH + FRAME
    G0 = min(x[1] for x in boxes) - CH - FRAME; G1 = max(x[3] for x in boxes) + CH + FRAME
    poly([(F0, G0), (F1, G0), (F1, G1), (F0, G1)])
    r = FRAME / 2
    for n, (x, y) in enumerate([(F0 + r, G0 + r), (F1 - r, G0 + r), (F0 + r, G1 - r), (F1 - r, G1 - r)], 1):
        hole_fp(f"TH{n}", f"Tooling_{TOOL_D}mm", (x, y), [(x, y)], TOOL_D)
    for n, (x, y) in enumerate([(F0 + r, G0 + FID_IN), (F1 - r, G0 + FID_IN), (F0 + r, G1 - FID_IN)], 1):
        f = pcbnew.FootprintLoad(str(Path(STOCK_FP) / "Fiducial.pretty"), "Fiducial_1mm_Mask2mm")
        f.SetReference(f"FIDP{n}"); f.SetPosition(V(x, y)); f.Reference().SetVisible(False)
        f.SetAttributes(pcbnew.FP_SMD | pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
        b.Add(f)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    b.Save(str(OUT))
    for ext in (".kicad_pro", ".kicad_dru"):
        if BOARDS[0]["pcb"].with_suffix(ext).exists():
            shutil.copyfile(BOARDS[0]["pcb"].with_suffix(ext), OUT.with_suffix(ext))
    # Panel DRC runs on the first board's rules; give every other board its own rules back, scoped to its nets
    # Board-setup minimums are hard floors (custom rules can't go below them): lower the panel's copper-to-edge floor
    # to the loosest board's, then give the first board its own value back as a rule on its (unprefixed) nets.
    import json
    edge = lambda p: (json.loads(p.with_suffix(".kicad_pro").read_text(encoding="utf-8")).get("board", {})
                      .get("design_settings", {}).get("rules", {}).get("min_copper_edge_clearance")
                      if p.with_suffix(".kicad_pro").exists() else None)
    edges = [e for e in (edge(bd["pcb"]) for bd in BOARDS) if e is not None]
    dru = OUT.with_suffix(".kicad_dru")
    text = dru.read_text(encoding="utf-8") if dru.exists() else "(version 1)\n"
    if edges and edge(BOARDS[0]["pcb"]) is not None and min(edges) < edge(BOARDS[0]["pcb"]):
        pj = json.loads(OUT.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        pj["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = min(edges)
        OUT.with_suffix(".kicad_pro").write_text(json.dumps(pj, indent=2), encoding="utf-8")
        text += (f"\n# ---- board 1 ({BOARDS[0]['pcb'].name}): board-setup copper to edge, restored (panel floor lowered "
                 f"to {min(edges)} for the other boards) ----\n(rule \"B1 board setup: copper to edge\"\n"
                 f"  (constraint edge_clearance (min {edge(BOARDS[0]['pcb'])}mm))\n  (condition \"A.NetName != 'B*/*'\"))\n")
    for n, bd in enumerate(BOARDS[1:], 2):
        text += scoped_rules(n, bd["pcb"])
    dru.write_text(text, encoding="utf-8")
finally:
    for t in tmp:
        shutil.rmtree(t.parent, ignore_errors=True)

print(f"panel {F1 - F0:.1f} x {G1 - G0:.1f} mm -> {OUT}")
print(f"origin: top-left frame corner ({F0:.3f}, {G0:.3f}) in the first board's coordinates")
for bd, (dx, dy), box in zip(BOARDS, offsets, boxes):
    print(f"  {bd['pcb'].name}: moved by ({dx:+.3f}, {dy:+.3f}) mm; outline in panel coords from the frame corner "
          f"({box[0] - F0:.3f}, {box[1] - G0:.3f}) to ({box[2] - F0:.3f}, {box[3] - G0:.3f})")
