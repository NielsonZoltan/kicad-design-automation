"""Printable bring-up checklist: the bring-up steps, then (boards with an [edge] pad map) every edge pad to probe and the ADC pads.

WHAT IT DOES
  "Bring-up" is the first power-on and test of a newly assembled board. This tool makes a printable checklist so
  each check gets ticked and measured values written down by hand. On a board with edge pads (e.g. a castellated
  module, half-hole pads on the board edge), the edge-pad pages find open solder joints: the test firmware toggles
  every edge GPIO (general-purpose I/O pin) as a square wave, so a probe on each edge pad shows whether the main-IC
  lead and the edge pad are both soldered.

HOW TO RUN (from the project root)
  python tools/bringup_sheet.py --board hardware/<BOARD> [--out file.html]

Open the HTML in a browser and print it (letter, portrait). Pages:
  1. the board's bring-up steps, from a steps CSV (optional; skipped if [bringup] steps is not set);
  2-3. only with an [edge] section (a module with castellations / edge pads): every edge pad, side by side, two sides per
       page, from the pad CSV (columns ref, pos, net, mcu_pin): net, main-IC pin, what to expect with the test
       firmware's "toggle every edge GPIO" mode, a tick box and a note column. GND and ADC pads are greyed;
  4. the ADC pads (touch to GND / to 3V3) and the steps of the [bringup] adc section.

board.toml:
  [edge]      optional: sides, refs, pad_csv (pad CSV in the docs folder; Series-Infra gen_edge.py writes it)
  [bringup]   all optional:
    steps      = "docs/bringup_steps.csv"   columns section,num,check,where,pass,status. status = text for a step already
                                            done (printed ticked, e.g. "OK"); num = "note" makes `check` the section's note
    out        = "docs/bringup_checklist.html"
    adc_order  = ["ADCINA0", ...]           index order of the firmware's ADC result array (default: pad order)
    adc_array  = "test.adcVolts"            the name shown on the ADC page
    toggle     = "..."                      HTML: how to start the "every edge GPIO toggles" mode
    toggle_hz  = "1 kHz"
    expect     = { GPIO73 = "12 MHz (XCLKOUT)" }   per-net override of the Expect column
    power      = { VIN = "5 V", "+3V3_OUT" = "3.3 V" }   power/status pads and their expected level (bold rows)
    gpio_nets  = "^GPIO"                    regex: edge nets that toggle in the test mode (square wave)
    adc_nets   = "^ADCIN"                   regex: edge nets that are ADC inputs (greyed, listed on the ADC page)
    adc_setup  = "..."                      HTML: how to set up the ADC test (jumpers, firmware mode)
    adc_steps  = [["5.0", "VREFHI with jumper", "J502.12", "= +3V3A within a few mV"], ...]
    plan       = "docs/<BOARD> - Bring-up Plan.md"   named in the page header
Cells may hold simple HTML (<b>, <code>): the CSV and board.toml are ours, not user input.

PSEUDOCODE
  1. Load the board config, the optional edge pad CSV and the [bringup] settings.
  2. Page 1: the steps CSV grouped by section (skipped without [bringup] steps).
  3. Pages 2-3 (only with [edge]): edge pad tables, two sides per page; the first page also gets a board diagram and
     the probe set-up.
  4. Page 4 (only with [edge]): ADC pads in the firmware's array order, plus the adc_setup text and adc_steps.
  5. Wrap everything in one HTML file with print CSS and write it.

Generalized from Series-Infra tools/bringup_sheet.py (cf05a56; docstring and comments synced to 7e154ee). Series-M always
had [edge]; here the edge and ADC pages are skipped without it. Series-M's built-in power-pad levels (VIN, +3V3_OUT,
VREFHI, nXRS, ERRORSTS) and the GPIO/ADCIN net prefixes (F28386D names) moved to [bringup] power / gpio_nets / adc_nets.
"""
import csv, html, re, sys
from hwboard import load

# -----------------------------------------------------------------------------------------------------------------
# Step 1: board config, edge pads, settings
# -----------------------------------------------------------------------------------------------------------------
# QOL: no argparse, so --help and unknown options are silently ignored
board, args = load(sys.argv[1:])
edge = board.cfg.get("edge", {})
bu = board.cfg.get("bringup", {})
out = board.path(args[args.index("--out") + 1]) if "--out" in args else board.path(bu.get("out", "docs/bringup_checklist.html"))
# one row per edge pad: ref, pos, net, mcu_pin ("utf-8-sig" also accepts a CSV saved by Excel with a BOM marker)
rows = list(csv.DictReader(open(board.docs / edge["pad_csv"], encoding="utf-8-sig"))) if edge else []
E = html.escape                                    # make text safe to put inside HTML (< > & quoted)
# AGENT: net-name conventions of the main IC: which edge nets toggle in the test mode, which are ADC inputs.
GPIO = re.compile(bu.get("gpio_nets", "^GPIO"))
ADC = re.compile(bu.get("adc_nets", "^ADCIN"))
is_gpio = lambda net: bool(GPIO.match(net))
is_adc = lambda net: bool(ADC.match(net))
toggle, hz = bu.get("toggle", "start the firmware's toggle-every-edge-GPIO mode"), bu.get("toggle_hz", "1 kHz")

# pads count counterclockwise from pad 1's corner (gen_edge.py), so each side runs one way in the top view
RUN = {"Left": "top → bottom", "Bottom": "left → right", "Right": "bottom → top", "Top": "right → left"}
SIDE_OF = dict(zip(edge.get("refs", []), edge.get("sides", [])))   # edge-pad ref -> board side
# default Expect text for power / status nets (a net not listed here and not GPIO/ADC/GND gets a blank)
POWER = bu.get("power", {})          # AGENT: the board's power/status pads and their expected level


EXPECT = bu.get("expect", {})


# -----------------------------------------------------------------------------------------------------------------
# Step 3 helpers: one side's pad table
# -----------------------------------------------------------------------------------------------------------------
def expect(net):
    """(row class, Expect text): sq = toggling GPIO, pwr = power/status, adc = analog (page 4), skip = GND."""
    if net in EXPECT:
        return "pwr", EXPECT[net]
    if is_gpio(net):
        return "sq", hz
    if is_adc(net):
        return "adc", "analog, p.4"
    if net == "GND":
        return "skip", "0 V"
    return ("pwr", POWER[net]) if net in POWER else ("pwr", "")


def side_table(ref):
    """HTML table of every pad on edge row `ref` (e.g. a castellation row); tick boxes only on rows that are probed here."""
    side = SIDE_OF[ref]
    body = []
    for r in (r for r in rows if r["ref"] == ref):
        cls, ex = expect(r["net"])
        box = '<td class="ck">☐</td>' if cls in ("sq", "pwr") else '<td class="ck na">–</td>'
        body.append(f'<tr class="{cls}"><td class="n">{r["pos"]}</td><td class="net">{E(r["net"])}</td>'
                    f'<td class="pin">{E(r["mcu_pin"] or "")}</td><td class="ex">{E(ex)}</td>{box}<td class="note"></td></tr>')
    ng = sum(1 for r in rows if r["ref"] == ref and is_gpio(r["net"]))
    return (f'<div class="side"><h3>{ref} · {side.lower()}, {RUN.get(side, "")} <small>{ng} GPIO</small></h3>'
            f'<table class="pads"><thead><tr><th>#</th><th>Net</th><th>MCU pin</th><th>Expect</th><th>✓</th><th>Note</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


# -----------------------------------------------------------------------------------------------------------------
# Step 2: the steps page (also used for the ADC steps on page 4)
# -----------------------------------------------------------------------------------------------------------------
# header row of every checklist table
H = '<tr><th></th><th>#</th><th>Check</th><th>Where</th><th>Pass</th><th>Measured</th></tr>'


def step(num, what, where, want, status=""):
    """One checklist row; a step with a status is already done and prints ticked and greyed."""
    tick, cls = ("☑", ' class="done"') if status else ("☐", "")
    return (f'<tr{cls}><td class="ck">{tick}</td><td class="sn">{num}</td><td>{what}</td><td>{where}</td><td>{want}</td>'
            f'<td class="w">{status}</td></tr>')


def steps_page():
    """Page 1 HTML, or "" without [bringup] steps."""
    if "steps" not in bu:
        return ""
    # group rows by section (in CSV order); a num = "note" row is the section's intro text
    sections, notes = {}, {}
    for r in csv.DictReader(open(board.path(bu["steps"]), encoding="utf-8-sig")):
        if r["num"] == "note":
            notes[r["section"]] = r["check"]
        else:
            sections.setdefault(r["section"], []).append(r)
            notes.setdefault(r["section"], "")
    parts = []
    for name in notes:
        note = f'<p class="note2">{notes[name]}</p>' if notes[name] else ""
        steps = "".join(step(r["num"], r["check"], r["where"], r["pass"], r.get("status", "")) for r in sections.get(name, []))
        parts.append(f'<h2>{name}</h2>{note}<table>{H}{steps}</table>' if steps else f'<h2>{name}</h2>{note}')
    plan = f'Steps from <b>{E(bu["plan"])}</b>. ' if "plan" in bu else ""
    return (f'<div class="page"><div class="hdr"><h1>{E(board.name)} bring-up checklist</h1><div class="fill">Board # <span></span>'
            f' &nbsp; Date <span></span> &nbsp; By <span></span></div></div><p class="note2">{plan}{bu.get("intro", "")}</p>'
            f'{"".join(parts)}</div>')


# -----------------------------------------------------------------------------------------------------------------
# Step 3: board diagram and the edge pad pages
# -----------------------------------------------------------------------------------------------------------------
def diagram():
    """Small SVG of the board outline (top view): which edge row is on which side, pad 1, counting direction."""
    refs ={s: r for r, s in SIDE_OF.items()}
    lab = lambda s: refs.get(s, "?")
    return f'''<svg class="diag" width="160" height="126" viewBox="0 0 190 150" font-family="Segoe UI, Arial" font-size="9">
<rect x="35" y="15" width="120" height="120" fill="#f5f5f5" stroke="#111"/>
<text x="95" y="10" text-anchor="middle">{lab("Top")} (top) ← 1…n</text>
<text x="95" y="146" text-anchor="middle">{lab("Bottom")} (bottom) 1…n →</text>
<text x="30" y="75" text-anchor="end">{lab("Left")}</text><text x="30" y="86" text-anchor="end">1…n ↓</text>
<text x="160" y="75">{lab("Right")}</text><text x="160" y="86">↑ 1…n</text>
<circle cx="40" cy="20" r="2.5" fill="#c00"/><text x="45" y="28" fill="#c00">{lab("Left")}.1</text>
<rect x="70" y="50" width="45" height="45" fill="none" stroke="#666"/><text x="92" y="76" text-anchor="middle" fill="#666">{E(board.main_ref)}</text>
<text x="95" y="128" text-anchor="middle" fill="#666" font-size="7">top view, as in KiCad</text></svg>'''


# GPIOs that toggle (an EXPECT override means that net does something else, e.g. a clock output)
n_gpio = sum(1 for r in rows if is_gpio(r["net"]) and r["net"] not in EXPECT)
refs = edge.get("refs", [])
# AGENT: the edge-pad page text assumes a module whose castellations go to main-IC pins ("MCU pin" column) and test
# firmware that toggles every edge GPIO; reword it for another kind of board.
pad_pages = []
for k in range(0, len(refs), 2):                   # two sides per page
    pair = "".join(side_table(r) for r in refs[k:k + 2])
    if k == 0:
        # first pad page: diagram + how to probe (scope settings, what a good / open joint looks like)
        pad_pages.append(f'''<div class="page"><div class="hdr"><h1>Edge pads: open-joint probe</h1><div class="fill">Board # <span></span></div></div>
{diagram()}<p class="note2"><b>Set up:</b> {toggle}. Every edge GPIO ({n_gpio} of them) toggles together at {E(hz)}.
Scope: 1 V/div, 500 µs/div, auto trigger, ground clip on any GND pad (grey). Touch each castellation: a <b>0 → 3.3 V square wave</b>
= good joint at both ends (MCU lead and castellation). Flat = open: reflow that MCU pin (column "MCU pin") and its castellation.</p>
<p class="note2"><b>Also on the way past:</b> the power and status pads (bold, with a voltage). Grey rows (GND, ADC) are skipped here; ADC pads
are on page 4. <b>This mode drives every edge GPIO: nothing may be connected to the edge.</b></p>
<div class="cols" style="clear: both">{pair}</div></div>''')
    else:
        pad_pages.append(f'<div class="page"><div class="hdr"><h1>Edge pads (continued)</h1><div class="fill">Board # <span></span>'
                         f' &nbsp; Opens found: <span></span></div></div><div class="cols">{pair}</div></div>')

# -----------------------------------------------------------------------------------------------------------------
# Step 4: ADC page (ADC = analog-to-digital converter inputs), rows in the firmware's result-array order
# -----------------------------------------------------------------------------------------------------------------
adc = [r for r in rows if is_adc(r["net"])]
order = bu.get("adc_order")
if order:
    missing = [r["net"] for r in adc if r["net"] not in order]
    if missing:
        sys.exit(f"[bringup] adc_order lacks {', '.join(missing)}")
    adc.sort(key=lambda r: order.index(r["net"]))
adc_rows = "".join(f'<tr><td>{i}</td><td class="net">{E(r["net"])}</td><td>{r["ref"]}.{r["pos"]}</td><td>{r["mcu_pin"]}</td>'
                   f'<td class="w"></td><td class="w"></td><td class="ck">☐</td></tr>' for i, r in enumerate(adc))
adc_steps = "".join(step(*s) for s in bu.get("adc_steps", []))
adc_page = f'''<div class="page"><div class="hdr"><h1>ADC pads</h1><div class="fill">Board # <span></span></div></div>
{f'<div class="box">{bu["adc_setup"]}</div>' if "adc_setup" in bu else ""}
{f"<table>{H}{adc_steps}</table>" if adc_steps else ""}
<h2>Channels</h2><table><tr><th>{E(bu.get("adc_array", "ADC result"))}[ ]</th><th>Net</th><th>Pad</th><th>MCU pin</th><th>to GND (≈ 0 V)</th>
<th>to 3.3 V (≈ 3.3 V)</th><th>✓</th></tr>{adc_rows}</table>
<h2>Notes</h2><div style="height: 22mm; border: 0.6px solid #888;"></div></div>''' if adc else ""

# -----------------------------------------------------------------------------------------------------------------
# Step 5: page styling (print: letter portrait, 10 mm margins; on screen: grey desk with white pages) and write
# -----------------------------------------------------------------------------------------------------------------
CSS = '''@page { size: letter portrait; margin: 10mm; } * { box-sizing: border-box; }
body { font: 8.8pt/1.25 "Segoe UI", Arial, sans-serif; color: #111; margin: 0; }
.page { page-break-after: always; } .page:last-child { page-break-after: auto; }
h1 { font-size: 14pt; margin: 0 0 1mm; white-space: nowrap; } h2 { font-size: 10.5pt; margin: 2.5mm 0 1mm; border-bottom: 1.5px solid #111; }
h3 { font-size: 10pt; margin: 0 0 1mm; } h3 small { font-weight: normal; color: #555; }
.hdr { display: flex; justify-content: space-between; align-items: baseline; } .fill { font-size: 10pt; }
.fill span { display: inline-block; min-width: 22mm; border-bottom: 1px solid #111; }
table { border-collapse: collapse; width: 100%; } th, td { border: 0.6px solid #888; padding: 0.5mm 1.2mm; vertical-align: top; text-align: left; }
th { background: #e8e8e8; font-size: 8.5pt; } td.ck { width: 6mm; text-align: center; font-size: 11pt; } td.sn { width: 8mm; font-weight: 600; }
td.w { width: 28mm; } .done td { color: #555; } .note2 { font-size: 8.5pt; color: #333; margin: 1mm 0; }
.cols { display: flex; gap: 4mm; } .side { flex: 1; }
table.pads td { padding: 0.1mm 1mm; font-size: 8pt; height: 4.75mm; line-height: 1.1; } table.pads th { padding: 0.3mm 1mm; }
table.pads td.n { width: 6mm; text-align: right; } table.pads td.pin { width: 11mm; text-align: right; color: #555; }
table.pads td.ex { width: 25mm; white-space: nowrap; } table.pads td.note { width: 14mm; } table.pads td.ck { font-size: 10pt; }
tr.skip td, tr.adc td { color: #888; background: #f3f3f3; } tr.pwr td.net, tr.sq td.net { font-weight: 600; } td.na { color: #aaa; }
.diag { float: right; margin: 0 0 2mm 4mm; } .box { border: 1px solid #111; padding: 2mm 3mm; margin: 2mm 0; background: #fafafa; }
@media screen { body { background: #ddd; } .page { background: #fff; width: 216mm; min-height: 279mm; margin: 6mm auto; padding: 10mm; box-shadow: 0 1px 6px #0004; } }'''

doc = (f'<!doctype html><html><head><meta charset="utf-8"><title>{E(board.name)} bring-up checklist</title><style>{CSS}</style></head><body>'
       f'{steps_page()}{"".join(pad_pages)}{adc_page}</body></html>')
out.write_text(doc, encoding="utf-8")
print(f"{out}: {n_gpio} edge GPIO, {len(adc)} ADC pads{', steps from ' + bu['steps'] if 'steps' in bu else ''}")
