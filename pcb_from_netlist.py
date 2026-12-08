"""Start a board from its schematic: the headless "Update PCB from Schematic" plus the fixed placements.

WHAT IT DOES
  In the KiCad GUI you would press "Update PCB from Schematic" to bring every part and connection into the PCB, then
  drag the parts out by hand. This script does that without the GUI ("headless"), and also puts the parts whose
  position is fixed by the design (edge / castellation rows if the board has them, the main IC, its decoupling caps)
  where they belong. Each footprint is linked to its schematic symbol (KIID path), so KiCad's schematic parity check
  and "Update PCB from Schematic" recognise it.
  Decoupling cap: a small capacitor right at an IC power pin that supplies the fast current spikes locally.

HOW TO RUN (from the project root, KiCad's Python, PCB editor closed)
    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/pcb_from_netlist.py --board B [--pcb F] [--size W H | --side MM] [--layers N]
  e.g. "C:/Program Files/KiCad/10.0/bin/python.exe" tools/pcb_from_netlist.py --board hardware/<BOARD>
  --size W H   board outline in mm (default: [pcb] size)
  --side MM    square board side length (default: [pcb] side, else from the castellation row length)
  --layers N   copper layer count (default: [pcb] layers, else 4)
  --pcb F      write another .kicad_pcb with the same board.toml settings

PSEUDOCODE (board file only; the schematic is never touched)
  1. Exports the schematic netlist with kicad-cli, loads every footprint from its library, and assigns nets to pads.
  2. Draws a rectangular outline, [pcb] size = [w, h] (or side = s for a square; --size / --side override), top-left
     corner at [pcb] origin (default [100, 100]).
     Castellated boards only (edge rows in [pcb] edge_refs or [edge] refs, in the order Left, Bottom, Right, Top):
     places the rows so the outer holes sit on the edge (pad 1 counterclockwise from pin 1's corner, matching the main
     IC's pin order) and locks them. Without a size, the board is then square: the longest row x 1.27 mm +
     [pcb] corner_allowance (default 2.54 mm) at each end (Series-M: 36 pads -> 50.8 mm).
  3. Puts the main IC ([board] main_ref) in the centre at rotation 0 (pin 1 top-left).
  4. Decoupling first (Landon): one cap per main-IC power pin, just outside the IC's courtyard, pointing radially, pad 1
     toward its pin. [pcb.decoupling] rails maps each rail to its caps; pins in ascending order take the caps in
     reference order (skip_pins: supply-net pins that get no cap). Caps of adjacent pins are packed side by side along
     the edge, then re-centred on their pins. The pin geometry is read from the IC footprint, so any square QFP works.
       for each side of the IC: sort its caps along the side; give each a slot as close to its pin as the
       previous cap allows (greedy packing); then shift each run of touching caps so on average they sit on their pins
     No [pcb.decoupling] (or a BGA main IC, whose ball names aren't numbers): this step places nothing.
  5. Parks every other part (fixed parts too, unless they're castellation rows) in rows off the board's right edge,
     for the hand placement of connectors / mounting holes and then tools/place.py.
  6. Save; re-apply [pcb] copper_edge_clearance to the .kicad_pro (pcbnew's save resets it).
  No tracks, vias or zones: tools/place.py --clear starts from a clean board anyway. Rerunning overwrites the board, so
  commit before and after. Keep the PCB editor closed while it runs. Design rules are not written here: the board's
  .kicad_pro (made by tools/new_board.py, rules set in Board Setup from the scope) keeps them (Series-Infra writes its
  series rules at this step, design_rules.apply_pro).

board.toml: [pcb] size or side, origin, layers, edge_refs (castellated only), corner_allowance, copper_edge_clearance;
[pcb.decoupling] rails, skip_pins (optional); [paths] lib, lib_name (the project footprint library; others come from
KiCad's stock).

Generalized from Series-Infra tools/pcb_from_netlist.py (cf05a56; synced to 7e154ee: symbol links, optional decoupling
step for BGA ICs).
"""
import subprocess, sys, tempfile, xml.etree.ElementTree as ET
from pathlib import Path
import pcbnew
from hwboard import KICAD_CLI, STOCK_FP, assert_closed
from hwpcb import setup, opt, expand_refs, keep_edge_setting, board_size

# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
board, cfg, PCB, args = setup()
LAYERS = opt(args, "--layers", cfg.get("layers", 4), int)
X0, Y0 = cfg.get("origin", [100.0, 100.0])          # board top-left corner (mm)
MAIN = board.main_ref
mm, MM = pcbnew.FromMM, pcbnew.ToMM      # mm -> KiCad internal units (nm), and back
# castellation rows (Left, Bottom, Right, Top). Only castellated boards have them; other fixed parts are placed by hand.
EDGE_ROWS = list(cfg.get("edge_refs") or board.cfg.get("edge", {}).get("refs", []))
PITCH, CORNER = 1.27, cfg.get("corner_allowance", 2.54)   # castellation pitch; corner allowance per corner (mm)
# copper-to-edge: castellations need 0 board-wide (the .kicad_dru rule puts the real clearance back elsewhere)
EDGE_CLR = cfg.get("copper_edge_clearance", 0.0 if EDGE_ROWS else None)
# AGENT: assumptions a new board must check:
#   - The main IC is a square QFP with its numbered pins split evenly over 4 sides, pin 1 at the top of the left side,
#     counterclockwise (side_of() below). A BGA or a non-square package needs a different side_of() and cap placement.
#   - Caps go on pad 1 toward the IC using rot = {L 180, R 0, T 90, B 270}. That's right for KiCad's stock C_0402 /
#     C_0805 (pad 1 at -x). Check it for a different cap footprint.
#   - Design rules (0.127 mm, 0.5/0.25 vias) are JLCPCB-class. route_inner.py sets the net classes later.
#   - Footprints come from [paths] lib_name (the project library) or KiCad's stock libraries by nickname; any other
#     library in the project's fp-lib-table isn't looked up (add it to load_fp()).
#   - Symbol fields (MPN, ...) and the "exclude from BOM" attribute are NOT copied from the netlist, so DRC
#     --schematic-parity lists them (Board-M-F28: J501-J504 BOM flag, MPN fields, J401 pin-6 no-pad conflict).
#     Run KiCad's Update PCB from Schematic once to sync them, or add the copy here (FOOTPRINT.SetField exists).
#   - Parts other than the castellation rows, the main IC and its pin caps are parked off-board for place.py; place
#     connectors and mounting holes ([pcb] fixed_refs) by hand before running place.py.
# TODO: copy symbol fields (MPN, ...) and the exclude-from-BOM flag from the netlist so --schematic-parity is clean.
# QOL: no ~*.lck lock-file check before overwriting the board; refuse to run while KiCad has it open.


# ---------------------------------------------------------------------------------------------------------------
# Step 1 helpers: netlist and footprints
# ---------------------------------------------------------------------------------------------------------------
def netlist():
    """Schematic netlist via kicad-cli -> (comps {ref: (value, footprint id, KIID path)}, nets {name: [(ref, pin)]})."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "n.xml"
        subprocess.run([str(KICAD_CLI), "sch", "export", "netlist", "--format", "kicadxml", "-o", str(out), str(board.sch)],
                       check=True, capture_output=True)
        root = ET.parse(out).getroot()
    # symbol link (KIID path = sheet path + symbol UUID): without it KiCad's Update PCB from Schematic can't match the
    # footprints and adds a second full set (Board-M-STM32N6-VFBGA178, 2026-11-18)
    comps = {c.get("ref"): (c.findtext("value"), c.findtext("footprint"),
                            c.find("sheetpath").get("tstamps") + c.findtext("tstamps"))
             for c in root.iter("comp")}
    nets = {n.get("name"): [(x.get("ref"), x.get("pin")) for x in n.iter("node")] for n in root.iter("net")}
    return comps, nets


def load_fp(fpid):
    """Load footprint "Lib:Name": the project library ([paths] lib_name) or KiCad's stock libraries."""
    lib, name = fpid.split(":", 1)
    path = board.lib_pretty if lib == board.lib_name else STOCK_FP / f"{lib}.pretty"
    fp = pcbnew.FootprintLoad(str(path), name)
    assert fp, f"footprint not found: {fpid}"
    fp.SetFPID(pcbnew.LIB_ID(lib, name))
    return fp


def place(fp, x, y, rot=0.0):
    """Put fp at (x, y) mm, rotation rot degrees."""
    fp.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
    fp.SetOrientationDegrees(rot)


def crt(fp):
    """Front courtyard box (l, t, r, b) in mm; bounding box if the footprint has no courtyard."""
    c = fp.GetCourtyard(pcbnew.F_CrtYd)
    bb = c.BBox() if not c.IsEmpty() else fp.GetBoundingBox(False)
    return MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())


def outline_size(fps):
    """(w, h): --size / --side, else [pcb] size / side, else (castellated) the longest row + corner allowances."""
    if "--size" in args:
        i = args.index("--size")
        return float(args[i + 1]), float(args[i + 2])
    if "--side" in args:
        s = opt(args, "--side", None, float)
        return s, s
    sz = board_size(cfg)
    if sz:
        return sz
    if EDGE_ROWS:
        longest = max(len({p.GetNumber() for p in fps[r].Pads()}) for r in EDGE_ROWS)
        s = round(longest * PITCH + 2 * CORNER, 3)
        return s, s
    sys.exit("no board size: set [pcb] size = [w, h] (or side), or pass --size W H")


def main():
    # ---------------------------------------------------------------------------------------------------------------
    # Step 1: new board, board minima, footprints, nets
    # ---------------------------------------------------------------------------------------------------------------
    comps, nets = netlist()
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(LAYERS)
    ds = b.GetDesignSettings()
    # JLCPCB-class standard rules (check against the chosen fab); tools/route_inner.py sets the net classes
    ds.m_TrackMinWidth, ds.m_MinClearance = mm(0.127), mm(0.127)
    ds.m_ViasMinSize, ds.m_MinThroughDrill = mm(0.5), mm(0.25)
    if EDGE_CLR is not None:
        # Castellated boards: board-wide copper-to-edge 0 so the half-holes can sit on the edge; the board's .kicad_dru
        # puts the normal 0.5 mm back on everything else (a custom rule can raise this limit but not lower it).
        ds.m_CopperEdgeClearance = mm(EDGE_CLR)

    fps = {}
    for ref, (val, fpid, kpath) in sorted(comps.items()):
        if not fpid:
            print(f"  {ref}: no footprint in the schematic, skipped")
            continue
        fp = load_fp(fpid)
        fp.SetReference(ref)
        fp.SetValue(val)
        # link the footprint to its schematic symbol (see netlist())
        fp.SetPath(pcbnew.KIID_PATH(kpath))
        fp.SetSheetname("/")
        fp.SetSheetfile(board.sch.name)
        b.Add(fp)
        fps[ref] = fp
    # one NETINFO_ITEM per net; connect each listed (ref, pin) pad to it
    for name, nodes in nets.items():
        ni = pcbnew.NETINFO_ITEM(b, name)
        b.Add(ni)
        for ref, pin in nodes:
            for pad in fps[ref].Pads() if ref in fps else ():
                if pad.GetNumber() == pin:
                    pad.SetNet(ni)

    # ---------------------------------------------------------------------------------------------------------------
    # Step 2: outline and castellation rows
    # ---------------------------------------------------------------------------------------------------------------
    # --- outline: rectangle from [pcb] size (castellated boards: sized by the longest row unless the board fixes it)
    W, H = outline_size(fps)
    CX, CY = X0 + W / 2, Y0 + H / 2
    corners = [(X0, Y0), (X0 + W, Y0), (X0 + W, Y0 + H), (X0, Y0 + H)]
    for (xa, ya), (xb, yb) in zip(corners, corners[1:] + corners[:1]):
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(pcbnew.VECTOR2I(mm(xa), mm(ya)))
        s.SetEnd(pcbnew.VECTOR2I(mm(xb), mm(yb)))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(0.1))
        b.Add(s)

    # --- castellations (if any): Left (rot 90), Bottom (180), Right (270), Top (0)
    # AGENT: Series-M castellation footprints (NZ:Castellated_*, pad row along local x, holes on the footprint's y = 0 line).
    rows = EDGE_ROWS
    for r, (x, y, rot) in zip(rows, [(X0, CY, 90), (CX, Y0 + H, 180), (X0 + W, CY, 270), (CX, Y0, 0)]):
        place(fps[r], x, y, rot); fps[r].SetLocked(True)

    # ---------------------------------------------------------------------------------------------------------------
    # Step 3: main IC
    # ---------------------------------------------------------------------------------------------------------------
    # --- main IC at the centre, pin 1 top-left (matches the edge order on a castellated board)
    mcu = fps[MAIN]
    place(mcu, CX, CY, 0)
    pad_xy = {p.GetNumber(): (MM(p.GetPosition().x), MM(p.GetPosition().y)) for p in mcu.Pads() if p.GetNumber().isdigit()}
    per_side = max(len(pad_xy) // 4, 1)   # BGA balls ("A1") aren't digits: pad_xy is empty, no decoupling step
    mcu_half = max(abs(v - c) for v, c in zip(crt(mcu), (CX, CY, CX, CY)))     # courtyard half-width

    # ---------------------------------------------------------------------------------------------------------------
    # Step 4: decoupling caps at their pins
    # ---------------------------------------------------------------------------------------------------------------
    # --- decoupling: pins in ascending order get the rail's caps in ref order
    side_of = lambda n: ("L", "B", "R", "T")[(int(n) - 1) // per_side]      # pin number -> IC side (CCW from pin 1)
    normal = {"L": (-1, 0), "R": (1, 0), "T": (0, -1), "B": (0, 1)}        # outward direction of each side
    rot = {"L": 180, "R": 0, "T": 90, "B": 270}   # puts pad 1 (local -x) toward the IC; KiCad rotation is CCW on screen
    # No [pcb.decoupling]: e.g. BGA ICs (Board-M-STM32N6) put their caps on the bottom under the ball field, by hand / place.py.
    dec = cfg.get("decoupling", {})
    skip = set(dec.get("skip_pins", []))
    # cap_map: (cap ref, IC pin, rail net), pins ascending matched with caps in ref order
    cap_map = []
    for net, spec in dec.get("rails", {}).items():
        caps = expand_refs(spec)
        pins = sorted(int(pin) for ref, pin in nets[net] if ref == MAIN and pin.isdigit() and pin not in skip)
        assert len(pins) == len(caps), f"{net}: {len(pins)} {MAIN} pins {pins} but {len(caps)} caps {caps}"
        cap_map += list(zip(caps, pins, [net] * len(pins)))
    by_side = {}
    for cap, pin, net in cap_map:
        by_side.setdefault(side_of(pin), []).append((cap, pin, net))
    report = []
    for sd, items in by_side.items():
        nx, ny = normal[sd]
        # lat_of: a pin's position ALONG its side (y on left/right sides, x on top/bottom)
        lat_of = lambda pin: pad_xy[str(pin)][1] if sd in "LR" else pad_xy[str(pin)][0]
        items.sort(key=lambda t: lat_of(t[1]))
        # each cap's courtyard at its final rotation: width along the side (slot) and half-depth toward the IC
        size = {}
        for cap, _, _ in items:
            place(fps[cap], 0, 0, rot[sd])
            l, t, r, bt = crt(fps[cap])
            size[cap] = ((bt - t) if sd in "LR" else (r - l)) + 0.15, ((r - l) if sd in "LR" else (bt - t)) / 2
        # greedy slot packing, then re-centre each touching cluster on its pins
        # slot = [position along the side, width, cap, pin, net]
        slots, prev_end = [], -1e9
        for cap, pin, net in items:
            w = size[cap][0]
            want = lat_of(pin)
            at = max(want, prev_end + w / 2)             # at its pin, or right after the previous cap if that's in the way
            slots.append([at, w, cap, pin, net])
            prev_end = at + w / 2
        # clusters k..m = runs of slots that touch; shift each run by its average offset from its pins,
        # but never back into the previous run
        k = 0
        while k < len(slots):
            m = k
            while m + 1 < len(slots) and slots[m + 1][0] - slots[m + 1][1] / 2 <= slots[m][0] + slots[m][1] / 2 + 1e-6:
                m += 1
            shift = sum(lat_of(sl[3]) - sl[0] for sl in slots[k:m + 1]) / (m - k + 1)
            lo = slots[k - 1][0] + slots[k - 1][1] / 2 + slots[k][1] / 2 if k else -1e9
            shift = max(shift, lo - slots[k][0])
            for sl in slots[k:m + 1]:
                sl[0] += shift
            k = m + 1
        # place each cap just outside the IC courtyard, at its slot
        for at, w, cap, pin, net in slots:
            r_c = mcu_half + size[cap][1] + 0.05                       # courtyard just clear of the IC's
            cx, cy = (CX + nx * r_c, at) if sd in "LR" else (at, CY + ny * r_c)
            place(fps[cap], cx, cy, rot[sd])
            report.append((cap, pin, net, sd, round(at - lat_of(pin), 2)))

    # ---------------------------------------------------------------------------------------------------------------
    # Step 5: park the rest
    # ---------------------------------------------------------------------------------------------------------------
    # --- everything else: parked off the board's right edge for the hand placement of fixed parts and tools/place.py
    placed = set(rows) | {MAIN} | {c for c, _, _ in cap_map}
    parked = sorted(r for r in fps if r not in placed)
    for i, r in enumerate(parked):
        # 6 per row, 6 mm apart; rows 5 mm apart; starting 8 mm right of the board
        place(fps[r], X0 + W + 8 + (i % 6) * 6, Y0 + (i // 6) * 5, 0)

    # ---------------------------------------------------------------------------------------------------------------
    # Step 6: save, then project rules
    # ---------------------------------------------------------------------------------------------------------------
    assert_closed(PCB)          # refuse while KiCad has the project open
    b.Save(str(PCB))
    pro = PCB.with_suffix(".kicad_pro")
    if EDGE_CLR is not None:
        if pro.exists():
            keep_edge_setting(pro, value=EDGE_CLR)
        else:
            print(f"  no {pro.name}: open the board in KiCad once, then set copper-to-edge to {EDGE_CLR} mm")
    print(f"board {W} x {H} mm, {LAYERS} layers, {len(fps)} footprints, {len(nets)} nets -> {PCB}")
    print(f"decoupling: {len(report)} caps at their pins (largest offset from pin "
          f"{max((abs(r[4]) for r in report), default=0):.2f} mm); {len(parked)} parts parked off-board for tools/place.py")


if __name__ == "__main__":
    main()
