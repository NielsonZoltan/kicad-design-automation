# Project tools

Every board tool reads its settings from `hardware/<BOARD>/board.toml` through `hwboard.py`: pass `--board hardware/<BOARD>`, set `HW_BOARD`, or run from the board folder. Run with KiCad's Python (`"C:\Program Files\KiCad\10.0\bin\python.exe"`) or any Python >= 3.11.

## Schematic, BOM and library tools

Generalized from Series-Infra `tools/` (cf05a56), synced to Series-Infra `tools/` (7e154ee) on 2026-11-24 by a 3-way merge
(base cf05a56, Series-Infra HEAD, this copy; the generalizations kept). "Verified identical" means: the Series-M original and
this tool were run on scratch copies of the same board (Board-M-TMS570LS3137; bring-up sheet also Board-M-F28386D) and the
reports and written files were byte-compared (random UUIDs of newly created items normalized). "Same code" means the
2026-11-24 sync changed only docstrings and comments, proven with `same_code.py . <rev> <file>` (AST compare), so the
earlier verification still holds. Per-board assumptions left in code: `grep -n "# AGENT:" tools/*.py`.

| Tool | What it does | In → out | board.toml keys | Status |
|---|---|---|---|---|
| `netlist_diff.py` | KiCad netlist vs. the plaintext doc, pin for pin (splits, shorts, strays, NC pins); `--sheet N` for one section. Exit 0 = no differences | .md + .kicad_sch → report, exit code | `[paths] plaintext` (only with `--board`; else positional args) | verified identical (clean doc, `--sheet 2`, and a doc with 4 planted errors); 2026-11-24 sync: same code |
| `gen_sheet_from_plaintext.py` | Writes a whole KiCad sheet from a plaintext-doc section: parts packed on a grid, a global label per connected pin, NC flags; keeps existing symbol UUIDs | .md + root .kicad_sch → sheet .kicad_sch | `[paths] lib, lib_name` (project symbols), `[bom] board_only` (drawn `in_bom no`); without `--board`, libraries from the project's `sym-lib-table` | 2026-11-24 sync (```layout boxes, Reference/Value beside the body): verified identical to Series-Infra 7e154ee on TMS570 sheets 1,4 and 2,5 (with `--board`, `[bom] board_only`) except the generator name (`hw_gen_sheet`) |
| `restore_refs.py` | Restores reference designators after a copy-paste re-annotation, matching value + nets; `S=D` forces a pair; `--write` | .md + .kicad_sch → .kicad_sch | `[paths] plaintext` (only with `--board`) | verified identical (3 planted renames, `--write`); 2026-11-24 sync: same code |
| `apply_mpn.py` | Writes Manufacturer / MPN (and carried-back footprint fixes) into the schematic from the MPN CSV; lists parts without a row | MPN .csv → .kicad_sch | `[mpn] csv, footprint_fixes, skip_refs` (default `["H"]`; add connector/castellation refs) | verified identical; 2026-11-24 sync: same code |
| `bom_reels.py` | Counts pick-and-place reels (value + footprint), flags one value in several footprints and close passive values | plaintext .md(s) → report (Markdown) | `[paths] plaintext` (default doc), `[bom] board_only` (footprint substrings not counted, e.g. `"Castellated"`) | verified identical; 2026-11-24 sync: same code |
| `color_labels.py` | Colours net labels RED external / BLUE between sheets / MAGENTA repeated / GREEN local, adds the legend; single-sheet projects with boxes: colours by outer box (RED/BLUE keep, GREEN wire + delete, PINK/PURPLE wire + keep one); connectivity unchanged | .kicad_sch → .kicad_sch (or `--out DIR`) | `[labels] external_nets`, `external_csv`, `external_col` (default `net`), `not_external` | 2026-11-24 sync: single-sheet mode verified identical to Series-Infra 7e154ee on TMS570 (sheet + report); multi-sheet mode same as before except the RED legend wording ("leaves the board" instead of "on an edge pad"), not re-run |
| `bringup_sheet.py` | Printable bring-up checklist (HTML, letter): steps from a CSV; with `[edge]`, every edge pad to probe and the ADC pads | steps .csv (+ pad .csv) → .html | `[bringup] steps, out, power, gpio_nets, adc_nets, expect, adc_*, toggle*, plan`; `[edge] refs, sides, pad_csv` (optional) | verified identical on F28386D (steps + 96 GPIO + 20 ADC) and TMS570; no-`[edge]` board ran once; 2026-11-24 sync: same code |
| `build_lib.py` | Builds the project library from untouched vendor downloads in `<lib>/vendor`: pin types/names, exposed-pad paste, loose pad copper folded into the pad, solid zone connection, 3D models, hand-made and pin-list symbols; every fix in a table with its reason | `lib/vendor` (+ pin-list CSV) → `lib/symbols/<lib_name>.kicad_sym`, `lib/footprints/<lib_name>.pretty`, `lib/3dmodels` | `[paths] lib, lib_name` | engine verified identical (Series-M tables pasted in, outputs deleted first, rebuilt = committed Series-M NZ library); shipped tables are commented examples (ran once: empty library) |
| `img2silk_svg.py` | Traces a logo bitmap into a filled silkscreen SVG (File > Import > Graphics) | image → .svg | none | verified identical (dark ink; blue ink with `--crop --up 3`); 2026-11-24 sync: same code |

Added 2026-11-24 from Series-Infra `tools/` (7e154ee). "Same output as Series-Infra" = the Series-Infra tool and this copy ran
on the same scratch input and the outputs were byte-compared.

| Tool | What it does | In → out | board.toml keys | Status |
|---|---|---|---|---|
| `part_search.py` | Parametric DigiKey search from a TOML criteria file: must/prefer rules, price at build qty, stock, lifecycle; `--params` caches parameter names (`lib/digikey_params/`); `--all` runs a folder → `SUMMARY.md`; `--have` / `series_have.csv` ranks carry-over parts first. Credentials: `DIGIKEY_CLIENT_ID/SECRET` from the environment, else the .env at `DIGIKEY_ENV_FILE` / `--env` (never printed) | criteria .toml → results .md/.csv | none | ported (only the credentials path changed); `--help` run, no DigiKey search run here (Series-Infra ran it 2026-11-24) |
| `bom_check.py` | Board MPN list (one row per distinct part) vs DigiKey: stock for N boards, lifecycle, price at qty, package words vs footprint name; fills `ref_regex`/`manufacturer`/`mpn` for `apply_mpn.py` (the row's manufacturer wins when several makers share an MPN, Series-Infra 09873ed); `--digikey-list OUT --dnp ... [--attrition-by FP=PCT]` writes the DigiKey list upload. Imports `part_search.py` from this folder (`--tools DIR`) | `<board>_mpn.csv` → `<board>_mpn_checked.csv` + `.digikey.json` | none | `--digikey-list`: same output as Series-Infra on the Board-M-STM32N6-VFBGA178 checked BOM (default and `--attrition-by`); the DigiKey lookup mode not run here (same code as Series-Infra apart from `--tools`) |
| `doc_edit.py` | Doc edits from a TOML spec (replace, table row, insert before/after): text verbatim, all-or-nothing, keeps CRLF/LF | spec .toml → edited doc | none | same output as Series-Infra (CRLF doc, replace + row + after) |
| `flatten_sheets.py` | Moves every sub-sheet onto the root as a framed, titled box (same UUIDs/references, instance paths to /root), one legend, paper sized to fit; deletes the sub-sheet files. Rebuild or re-link the PCB afterwards | hierarchical → one sheet | `[board]` | same output as Series-Infra (root + one generated sub-sheet) |
| `nc_to_labels.py` | Pins the plaintext newly gives a net but the sheet shows as NC get a global label in place of the flag; self-checks its pin maths first | plaintext + `.kicad_sch` → same sheet | none (paths) | `--dry-run` same as Series-Infra on Board-M-STM32N6-VFBGA178 (nothing to change) |
| `sync_sheet.py` | Brings a hand-arranged sheet in line with its plaintext: symbol swap (`--swap REF=Lib:Name --symlib`), parts the doc dropped removed, every pin synced (label / no-connect), Value + Footprint from the parts table | plaintext + `.kicad_sch` → same sheet | none (paths) | `--dry-run` same as Series-Infra on Board-M-STM32N6-VFBGA178 (nothing to change); `--swap` not run here |
| `same_code.py` | Proves a comments/docstrings-only edit left the code unchanged (AST compare vs a git rev) | .py files → SAME / DIFFERENT | none | used for this sync (9 tools SAME, 2 DIFFERENT as expected) |

`current_check.py` and `sync_footprints.py` (PCB) are in the PCB section. `cubemx_pinlist.py` (STM32 pin list) was not
ported: `build_lib.py` here still sorts pins as numbers, so BGA balls ("A1") from it would fail (Series-Infra's
`build_nz_lib.py` gained a ball sort in af2e43c; port both together). `fetch_datasheet.py` was not ported: it overlaps
`pdf2md.py` (decide which one is the master). `design_rules.py` was not ported: it applies the Series-M series rule set
(MS-08, `templates/module/`); here each project's rules come from its scope and live in the board's `.kicad_pro` /
`.kicad_dru` (the PCB tools read them through `hwpcb.rules()`).

Not ported: `gen_edge.py` and `edge_labels.py` (castellation pad maps / silk labels; Series-M-module specific),
`build_nz_lib.py` (here `build_lib.py`), `series_board.py` / `series_pcb.py` (here `hwboard.py` / `hwpcb.py`).

## PCB tools

Run with KiCad's Python (`"C:\Program Files\KiCad\10.0\bin\python.exe" tools/<tool>.py --board hardware/<BOARD>`), on a
committed board with the PCB editor closed; `--pcb F` works on a copy with the same board.toml settings. Shared helpers:
`hwpcb.py` (`setup`, `fixed_refs`, `matcher`, `outline`, `board_size`, `keep_edge_setting`, `expand_refs`, `bare`,
`rules`). Generalized from Series-Infra `tools/` (cf05a56) and, for `fixup_placement.py` / `layout_score.py`, from
Board-M-TMS570LS3137 `hardware/series-m/scripts/` (f13517a); synced to Series-Infra `tools/` (7e154ee) on 2026-11-24.

Copper numbers (Default-class clearance, track width, via size; neck width and edge keep-out) come from
`hwpcb.rules()`: the board's Default net class in its `.kicad_pro` (set in Board Setup from the scope), then any
`[pcb.rules]` overrides. Series-Infra takes the same numbers from its series `design_rules.toml` (MS-08); before the sync
these tools hard-coded the JLCPCB 4-layer values (0.125 / 0.15 / 0.5 / 0.25). Net names in board.toml match with or
without the root-sheet `/` a local label adds (`hwpcb.bare`). The main IC is `[board] main_ref`; "fixed refs" are
`[pcb] fixed_refs` (Series-M's castellation `edge_refs` / `[edge] refs` are still read). Per-board assumptions left in code:
`grep -n "# AGENT:" tools/*.py`.

"Verified identical on TMS570" means: the original script and this one ran on identical scratch copies of the
Board-M-TMS570LS3137 board with the same board.toml and arguments, and pcbnew compared every footprint (ref, value, FPID,
position, rotation, layer, lock, attributes, pad nets), track, via, zone (outline, layers, net, filled area), Edge.Cuts
drawing, group and the design settings, UUIDs ignored; the printed reports matched too. "2026-11-24 sync: same on
TMS570" means the same check between this repo's previous tool (5b06158) and the synced one, on scratch copies of the
committed Board-M-TMS570LS3137 board (`[paths] lib` pointed at its infra library).

| Tool | What it does | In → out | board.toml keys | Status |
|---|---|---|---|---|
| `pcb_from_netlist.py` | Board from the schematic: netlist (kicad-cli) → footprints + nets, each footprint linked to its symbol (KIID path), rectangular outline, main IC centred, decoupling caps at their pins (skipped without `[pcb.decoupling]` or for a BGA); castellation rows on the edges only if the board has edge rows; everything else parked off-board | .kicad_sch → .kicad_pcb | `[pcb] size`/`side`, `origin`, `layers`, `edge_refs` (castellated), `corner_allowance`, `copper_edge_clearance`; `[pcb.decoupling] rails, skip_pins`; `[paths] lib, lib_name` | verified identical on TMS570 (46 mm, 84 footprints, 21 caps at pins; .kicad_pro too). Non-castellated path (size 50 × 46, no edge rows) ran once. 2026-11-24 sync: same on TMS570 except the intended symbol links (84 footprints now carry their KIID path + sheet); `.kicad_pro` same; DRC schematic-parity counts unchanged. BGA path not run |
| `place.py` | `--clear` (tracks/vias/zones removed, GND pours, fixed parts locked); `--place` (annealing: ratsnest + Layout Guide pairs + function groups, main group rigid). Rough regions only | .kicad_pcb in place | `[pcb] gnd_pours, main_group` (`mcu_group`), `fixed_refs`; `[pcb.place] via_room, fanout, edge_margin, net_weights, prefix_weights, pairs, groups, group_weight, pin_span` | verified identical on TMS570 (`--clear --place --seed 3 --moves 4000`, same cost/overlaps); 2026-11-24 sync: same on TMS570 (board + report) |
| `fixup_placement.py` | Priority-ordered fix-up: each critical part to the free spot nearest its partners' pads; non-critical parts in the way evicted and re-seated; `--only A,B` moves just those plan parts, `--reseat C,D` moves colliding non-plan parts to the nearest free spot | .kicad_pcb → `--out` (default in place) | `[pcb.fixup] plan (ref, terms, r_max, tight, radial, near / near_w), anchors, band_ok, tight, step, r_max, reseat_r_max`; `[pcb.place] via_room, fanout, edge_margin`; outline from Edge.Cuts | verified identical on TMS570 (seed-3 board in; output also equals the committed 2026-11-13 board, 19/30). 2026-11-24 sync (now Series-Infra's version, generalized): same on TMS570 (seed-3 board from the place run in, 25/30 out); `radial`, `near`, `--only`, `--reseat` not exercised (TMS570 plan has none) |
| `layout_score.py` | Release-checklist distances pad to pad (Layout Guide "Checks before release"): pass count + every miss; keep-apart rows; one-each rows (each cap at its own pad of a rail, `depth` for BGA balls); `net` may be a list. Read-only; extra .kicad_pcb args score several seeds; exit code = misses on the first board | .kicad_pcb(s) → report | `[[pcb.checks]] name, a, b, net, max_mm` / `min_mm`; `caps, b, net, max_mm, depth` | verified identical on TMS570: committed board 19/30 (same 11 misses), seed-3 board 9/30. 2026-11-24 sync (now Series-Infra's version): same pass counts and misses as the previous tool on TMS570 (committed 19/30, fixed-up 25/30, seed-3 13/30 with today's board.toml); report lines now name the net; one-each rows not exercised |
| `fanout.py` | F.Cu joins between close same-net pads, a via for every connection, GND stitching via per GND pad, EP via grid; BGA main IC: a dog-bone per netted ball first | .kicad_pcb in place | `[pcb] fixed_refs`, `through_refs`; `[pcb.netclasses]`; `[pcb.fanout] bga_via, bga_drill, centre_gap`; `[pcb.rules]` | verified identical on TMS570 (49 joins, 280 vias, same misses). 2026-11-24 sync: same on TMS570 (fixed-up board: 44 joins, 288 vias, board + report); BGA path not run |
| `route_inner.py` | Freerouting on In1/In2 (F/B are GND pours): via-to-via DSN, SES back, pours refilled. Writes the `[pcb.netclasses]` classes (copies of the board's own Default class); no longer overwrites the Default class or the board minima | .kicad_pcb in place | `[pcb] through_refs`, `copper_edge_clearance`; `[pcb.netclasses]` | partly verified on TMS570: same .kicad_pro rules and identical via-to-via DSN (path aside); the Freerouting run (`--passes 3`) didn't finish in 25 min for either, so the SES import and the final board are untested. 2026-11-24 sync: same `.kicad_pro` and DSN on TMS570 (its Default class already had those numbers); Freerouting not run |
| `stitch.py` | Extra GND vias between the F/B pours wherever one fits (group GND_STITCH, rerun replaces) | .kicad_pcb in place | `[pcb] fixed_refs`; `[pcb.stitch] pitch, tab_zone`; `[pcb.rules]` | verified identical on TMS570 (470 vias; 468 after fiducials). 2026-11-24 sync: same on TMS570 (fanned-out board: 462 vias) |
| `impedance.py` | Trace impedance from the cross-section: 2D field solver (finite volumes, non-uniform grid), single-ended / differential, stripline / microstrip, optional ground pour beside the trace (`--cpw`); `--target` finds the width. Prints two grid sizes (convergence) | stack-up numbers → Z0 / Zdiff | none (CLI) | new 2026-12-01: `--selftest` vs Cohn stripline 54.29 / 54.46 Ω and Hammerstad-Jensen microstrip 53.06 / 53.30 Ω; no etch trapezoid, no solder mask (TODO) |
| `eln_from_git.py` | ELN skeleton for one day from the git history (repo + submodules, by time): what was done, checkpoint commits marked as hand edits, decision IDs, measurement-like lines from commit bodies, commit list; `--list` = commits per day; `-o` writes `<date> - <board> <topic>.md`, never overwrites | git log | none (CLI) | new 2026-12-02 (from Series-Infra cc99bea): run on Board-M-STM32N6-VFBGA178 2026-11-30 / 12-01; skeleton only, a person writes the entry |
| `ring_map.py` | Shield ring stitching map: GND vias on a shield-frame ring (e.g. Series-Infra `gen_shield.py`), spots where a new via clears other-net copper on every layer, greedy suggested vias, stretches still > `--target` from a via -> `maps/ring_map.png` + `ring_vias.md`. Read-only | .kicad_pcb → PNG + .md | none (CLI: board, `--ref`, `--net`, `--land`, `--target`, `--via`, `--clr`) | copied from Series-Infra 2026-12-01; same table and PNG as the board copy on that board (55 vias, 4 suggested) |
| `check_all.py` | **Every check and map in one command** after a save, in parallel: DRC (refill, parity, all severities), ERC, netlist diff, proximity, ref_check, current, layout_score, weak_map, ring_map (each `[checks] rings`), prox_map; one line each; `--maps` = maps only | board → maps folder + `reports/` | `[checks] plaintext, maps, rings, current_args` (+ the sections the tools read) | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); `--maps` ran on a Board-M-STM32N6-VFBGA178 copy (prox 69 hits, ring_map, weak_map); full run not done here |
| `proximity_check.py` | Post-route crosstalk study (never DRC rules): victim / aggressor net groups, layer mode (any / same / same+adj / `L2>L3`), gap, coupled length, BGA area, plane-fill shielding, exempt pairs | .kicad_pcb → markdown report | `[pcb.proximity] bga_ref, shield_net, groups, [[rules]]` | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); report byte-identical to Series-Infra's on a Board-M-STM32N6-VFBGA178 copy (69 hits) |
| `prox_map.py` | Picture of the proximity hits per copper layer (victim stretch in the rule colour, numbered) + lookup table | .kicad_pcb → `prox_map.png`, `prox_hits.md` | `[pcb.proximity]` | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); PNG + table byte-identical to Series-Infra's on the same copy |
| `weak_map.py` | Plane fill per layer: well stitched / far from a via / weak islands (0–1 ties), severity FIX / CHECK / LEAVE + numbered table | .kicad_pcb → `weak_map.png`, `weak_islands.md` | none (CLI `--net GND --radius --fix-area`) | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); PNG + table byte-identical to Series-Infra's on the same copy |
| `ref_check.py` | % of fast-net length with solid plane fill on its reference layer (trace ± side), longest uncovered stretches | .kicad_pcb → printout | `[pcb.ref_check] nets, pairs, side, net` | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); output identical to Series-Infra's on the same copy |
| `pcb_grid.py` | Library for the maps: copper layer names L1..Ln, 0.1 mm board raster (capsule / polygon painters), in-memory zone fill, plane tie points | – | – | copied 2026-12-02 from Series-Infra 997485c (generalized there from Board-M-STM32N6-VFBGA178 `layout_study/`); exercised through the maps above |
| `fiducials.py` | Three fiducials, each nearest its corner where it clears copper and courtyards | .kicad_pcb in place | `[pcb.fiducials] corners` | verified identical on TMS570; 2026-11-24 sync: same code |
| `panel.py` | 1 × 1 panel: routed frame, corner tabs with mouse bites, copper keep-outs, tooling holes, rail fiducials | .kicad_pcb → `panel/<name>_panel.kicad_pcb` (+ .kicad_pro/.kicad_dru/fp-lib-table) | `[pcb.panel] frame, channel, tab, bites, bite_d, bite_out, keepout, tool_d, fid_offset` | verified identical on TMS570 (60 × 60 mm); 2026-11-24 sync: same code |
| `current_check.py` | Power-track current capacity (IPC-2221B, per-layer copper weight from the fab profile or `--inner-oz`/`--outer-oz`), DC solve of each net's copper for real segment currents, IR drop to the farthest pad, via capacity; `--suggest` = minimum widths. Read-only; exit code = nets with a failing segment | `[pcb.currents]` + .kicad_pcb → markdown report | `[pcb.currents]`; `[fab] profile` (else `[pcb] fab`, else `jlcpcb-<layers>layer`), files in `fab/` | added 2026-11-24: same report as Series-Infra 7e154ee on a Board-M-STM32N6-VFBGA178 copy (6-layer, 7 nets, full and `--suggest`); `[fab] profile` switch ran once. Currents are the board's estimates; IPC-2152 column is a suggestion (see docstring) |
| `sync_footprints.py` | Swaps PCB footprints to the schematic's in place (position, nets, schematic link kept); re-links footprints that lost their symbol link | .kicad_sch + .kicad_pcb → .kicad_pcb | none | added 2026-11-24: `--dry-run` same as Series-Infra on a TMS570 board from `pcb_from_netlist.py`; a real swap not run here |

### Pipeline (Phase 3)

1. `pcb_from_netlist.py` → place connectors / mounting holes by hand (`fixed_refs`)
2. `place.py --clear --place` (several seeds/sizes in parallel on scratch copies, `--pcb`)
3. `fixup_placement.py` (critical parts in Layout Guide priority order)
4. `layout_score.py` (compare seeds by this, not by the annealer's cost)
5. Engineer's hand pass → `layout_score.py` again
6. `fanout.py` → `route_inner.py` (or route In1/In2 by hand) → hand cleanup
7. `stitch.py` → `fiducials.py` → `stitch.py` again (clears vias near the fiducials)
8. DRC: `kicad-cli pcb drc --refill-zones --schematic-parity` → 0 / 0 / 0 (`check_all.py` runs it with every other check and map after each save)
9. `panel.py` (if panelled)

Not ported: `gen_edge.py`, `edge_labels.py` (castellation-only), `design_rules.py` (Series-M series rules, see above).
Pipeline additions from Series-Infra: `current_check.py` before routing power (CHECKLIST), `sync_footprints.py` after a
footprint change in the schematic.

## Project tools

| Tool | What it does | Status |
|---|---|---|
| `new_board.py` | New board folder from `hardware/BOARD`: fresh KiCad project (new root UUID), lib tables, docs from the templates; kicad-cli check | tested on scratch copies |
| `release.py` | Gated, tag-named release outputs (Gerbers/drill zip, BOM, CPL, PDF, STEP, MANIFEST) | tested on a TMS570 scratch clone (gates + draft) |
| `pdf2md.py` | Datasheet PDF → searchable Markdown, one `## p. N` heading per page so a grep hit gives the page to cite. Output goes to a gitignored folder (`docs/datasheets/md/`, vendor copyright). Needs PyMuPDF. Project repos run it from their template clone, wherever it is: `python -I <template>/tools/pdf2md.py docs/datasheets/md <pdf>` | in use on the STM32N6 repos (master copy here since 2026-11-23) |
