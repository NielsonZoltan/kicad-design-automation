"""Shared bits for the PCB scripts (run with KiCad's Python): board + [pcb] config, --pcb override, ref rules.

WHAT IT IS
  Not a tool you run: a small library the PCB scripts (place.py, fanout.py, stitch.py, ...) import, so they all read
  the board and its settings the same way and share a few helpers.

HOW TO USE
    from hwpcb import setup
    board, pcb, PCB, args = setup()          # Board, its [pcb] section, the .kicad_pcb to work on, remaining args

  --pcb F works on another board file (a copy, a panel, a scratch run) with the same board.toml settings.
  Always run PCB scripts on a copy or with the PCB editor closed, and commit first.

WHAT'S IN IT
  setup()            load board.toml (via hwboard.load) -> board, [pcb] section, .kicad_pcb path, remaining args
  opt()              read one "--key value" option with a default
  fixed_refs()       refs placement never moves (connectors, edge rows, mounting holes); edge_refs = Series-M-era alias
  matcher()          board.toml ref rule (regex) -> function ref -> True/False
  keep_edge_setting() re-apply [pcb] copper_edge_clearance after pcbnew's save resets it
  board_size()       (w, h) mm from [pcb] size / side
  outline()          Edge.Cuts outline as (X0, Y0, X1, Y1) mm
  expand_refs()      "C201-C210" -> C201..C210
  bare()             "/VLXSMPS" -> "VLXSMPS"
  rules()            copper numbers for scripts: the board's Default net class (+ [pcb.rules] overrides)

[pcb] keys used here:
  fixed_refs        parts placement never moves (connectors, edge rows, mounting holes). `edge_refs` accepted.
  size = [w, h]     board outline in mm (or `side` for a square)
  copper_edge_clearance   if set, re-applied to the .kicad_pro after every scripted save (pcbnew's save resets it)
  [pcb.rules]       optional overrides for rules(): track_width, clearance, via_diameter, via_drill, neck_width,
                    edge_keepout

Generalized from Series-Infra tools/series_pcb.py (2026-11-13; bare() and docstring layout synced 2026-11-24).
rules() stands in for Series-Infra's series design_rules.RULES (MS-08): a project's rules come from its scope and live
in the board's .kicad_pro, so the scripts read them from there instead of hard-coding fab numbers.
"""
import json, re, sys
from pathlib import Path
from hwboard import load


def setup(argv=None):
    """Parse --board (hwboard.load), return (board, [pcb] section, .kicad_pcb path, remaining args)."""
    board, args = load(sys.argv[1:] if argv is None else argv)
    pcb = board.section("pcb")
    # --pcb F overrides which board file to work on; the settings still come from board.toml
    PCB = Path(args[args.index("--pcb") + 1]).resolve() if "--pcb" in args else board.pcb
    return board, pcb, PCB, args


def opt(args, key, default, kind=str):
    """Value after `key` in args, converted with kind; default if the option isn't given."""
    # QOL: a flag given last with no value raises a bare IndexError; argparse would give a clear usage message.
    return kind(args[args.index(key) + 1]) if key in args else default


def fixed_refs(board, pcb):
    """Refs placement must not move. Series-M boards called these edge_refs (castellation rows L, B, R, T)."""
    return list(pcb.get("fixed_refs") or pcb.get("edge_refs") or board.cfg.get("edge", {}).get("refs", []))


edge_refs = fixed_refs   # Series-M-era name


def matcher(pattern):
    """Ref rule from board.toml: a regex the whole reference must match. Empty pattern matches nothing."""
    if not pattern:
        return lambda ref: False
    rx = re.compile(pattern)
    return lambda ref: bool(rx.fullmatch(ref))


def keep_edge_setting(pro, pcb_cfg=None, value=None):
    """pcbnew's save resets the board's copper-to-edge clearance. Re-apply the configured value (castellated boards
    need 0 there, with a .kicad_dru rule putting the real clearance back on everything else)."""
    if value is None:
        value = (pcb_cfg or {}).get("copper_edge_clearance")
    if value is None:
        return
    pro = Path(pro)
    d = json.loads(pro.read_text(encoding="utf-8"))
    d["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = float(value)
    pro.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")


def board_size(cfg):
    """(w, h) in mm from [pcb] size = [w, h] or side = s; None if neither is set."""
    if cfg.get("size"):
        w, h = cfg["size"]
        return float(w), float(h)
    if cfg.get("side"):
        return float(cfg["side"]), float(cfg["side"])
    return None


def outline(b):
    """(X0, Y0, X1, Y1) of the Edge.Cuts segments in mm (not the bounding box, which includes the line width)."""
    import pcbnew      # imported here so this module also loads in plain Python (no KiCad) for the non-PCB helpers
    pts = [p for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts for p in (d.GetStart(), d.GetEnd())]
    xs, ys = [pcbnew.ToMM(p.x) for p in pts], [pcbnew.ToMM(p.y) for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def expand_refs(spec):
    """"C201-C210" or "C201-210" -> C201..C210; lists and single refs pass through."""
    out = []
    for item in ([spec] if isinstance(spec, str) else spec):
        # "C201-C210" or "C201-210": prefix, first number, last number (same prefix both ends)
        m = re.fullmatch(r"([A-Z]+)(\d+)-\1?(\d+)", item)
        out += [f"{m[1]}{n}" for n in range(int(m[2]), int(m[3]) + 1)] if m else [item]
    return out


def bare(net):
    """Net name without the root-sheet prefix a local label adds ("/VLXSMPS" -> "VLXSMPS"), so board.toml can name nets
    the same whether the schematic uses global or local labels (Board-M-STM32N6-VFBGA178, 2026-11-18)."""
    return net[1:] if net.startswith("/") and "/" not in net[1:] else net


# Fallbacks when the board has no .kicad_pro yet (JLCPCB 4-layer standard numbers, the Series-M series values).
# AGENT: check these against your fab profile (fab/*.toml) if a board ever runs a script before its .kicad_pro exists.
RULE_DEFAULTS = {"track_width": 0.15, "clearance": 0.125, "via_diameter": 0.5, "via_drill": 0.25,
                 "neck_width": 0.10,      # fanout.py: escape stub width between fine-pitch pins
                 "edge_keepout": 0.5}     # copper-free band at the board edge for script-placed copper


def rules(pcb_path, pcb_cfg=None):
    """Numbers the PCB scripts place copper with (mm): the board's Default net class from <board>.kicad_pro
    (track_width, clearance, via_diameter, via_drill; set in Board Setup from the project scope), then any
    [pcb.rules] overrides from board.toml; neck_width and edge_keepout are script settings, not KiCad ones.
    Series-Infra takes the same numbers from its series design_rules.toml (RULES["default_class"], RULES["tools"])."""
    r = dict(RULE_DEFAULTS)
    pro = Path(pcb_path).with_suffix(".kicad_pro")
    if pro.exists():
        d = json.loads(pro.read_text(encoding="utf-8"))
        for c in d.get("net_settings", {}).get("classes", []):
            if c.get("name") == "Default":
                r.update({k: float(c[k]) for k in ("track_width", "clearance", "via_diameter", "via_drill") if k in c})
    r.update({k: float(v) for k, v in (pcb_cfg or {}).get("rules", {}).items()})
    return r
