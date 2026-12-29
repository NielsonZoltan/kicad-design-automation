# KiCad Design Automation

Python command-line tools that automate and verify **KiCad** PCB design: a pin-for-pin **netlist diff against a plaintext schematic**, schematic sheet generation, **DigiKey parametric part search** and BOM stock/lifecycle checks, scripted **placement and routing** (annealing, fan-out, Freerouting, GND stitching, fiducials, panelization), **post-route crosstalk / proximity checks**, **ground-plane and reference-plane maps**, a **2D field-solver trace impedance** calculator, IPC-2221 **current capacity** checks, and **gated release outputs** (Gerbers, drill, BOM, CPL, STEP). KiCad 10, Python 3.11+. Each tool is one file; take one, a group, or all 49. They are written to be run by engineers and by AI coding agents such as Claude Code.

These are the tools behind [ai-hardware-design-template](https://github.com/NielsonZoltan/ai-hardware-design-template), our phase-gated process for designing hardware with an AI agent. They grew out of real boards (STM32, TMS570 and C2000 boards, 4- and 6-layer, BGA) and are held to the same standard as the boards.

## Which tool do I need?

| I want to… | Tool |
|---|---|
| Prove the KiCad schematic connects exactly what I intended | `netlist_diff.py` (against a plaintext schematic) |
| Generate or resync a schematic sheet from a text netlist | `gen_sheet_from_plaintext.py`, `sync_sheet.py` |
| Find the best in-stock part by my own criteria, not a vendor shortlist | `part_search.py` |
| Check every BOM line for stock, lifecycle and price before ordering | `bom_check.py`, `bom_reels.py` (pick-and-place reel count) |
| Write MPN / manufacturer / datasheet fields into the schematic | `apply_mpn.py` |
| Colour and shape schematic labels by net group and direction (final pass), with a colour key | `label_style.py` |
| Get a first placement and routing on a new board | `pcb_from_netlist.py` → `place.py` → `fixup_placement.py` → `fanout.py` → `route_inner.py` |
| Score a placement against my layout rules | `layout_score.py` |
| Check crosstalk / spacing between analog, PWM and clock nets after routing | `proximity_check.py`, `prox_map.py` |
| Find weak ground-plane islands and missing stitching vias | `weak_map.py`, `stitch.py`, `ring_map.py` |
| Check fast nets have a solid reference plane | `ref_check.py` |
| Calculate trace width for a target impedance (50 Ω, 90 Ω USB diff) | `impedance.py --target` |
| Check power traces and vias carry their current | `current_check.py` |
| Widen power traces (and spread signals) after routing, without breaking DRC or crosstalk rules | `fatten.py` *(experimental)* |
| Generate castellated-hole, shield-can or 0 Ω selector footprints | `gen_castellated.py`, `gen_shield.py`, `gen_selector.py` |
| Run every check and map after a save | `check_all.py` |
| Build release outputs only when ERC/DRC/parity are clean and the board is tagged | `release.py` |
| Pull later template fixes (lessons, checklist items, fab profiles) into a project made from the template | `template_diff.py` |
| Fetch a datasheet (URL or PDF) into a shared, citable text cache and the datasheet store | `fetch_datasheet.py` (`pdf2md.py` for bulk local PDFs) |

## How the tools are held to account

- **What was actually run is written down.** [`TOOLS.md`](TOOLS.md) gives every tool's inputs, outputs, config keys and verification status, including what has *not* been exercised.
- **Regression before a change lands.** When a tool is generalized or synced from a project, the old and new versions run on the same reference board and the outputs are compared byte for byte (reports, written files, PNG maps). A comments-only edit is proven with an AST compare (`same_code.py`).
- **The manifest is checked against the code.** [`tools.toml`](tools.toml) lists each tool's group, version, the local files it needs and its third-party requirements; CI recomputes those from the source and fails on any mismatch.
- **Self-tests against known answers** where the physics allows it: `impedance.py --selftest` against Cohn's exact stripline formula and Hammerstad-Jensen microstrip, in CI.
- **Each tool is versioned on its own,** with its own changelog and tags.

Some provenance notes name a product series that isn't public yet; it appears as codenames (`Series-M`, `Series-Infra`, `Board-M-<MCU>`).

## Using them

**Whole set (recommended for a project):** add this repo as a submodule at `tools/`, so every command reads `python tools/<tool>.py --board hardware/<BOARD>`:

```
git submodule add https://github.com/NielsonZoltan/kicad-design-automation tools
git submodule update --init --recursive
```

**One tool or one group:** copy `<tool>.py` plus the files in its *Needs beside it* column (below) into one folder. Standalone tools are a single file.

**Running:** Python 3.11 or newer. Tools that require `kicad` import `pcbnew`, so run them with KiCad's bundled Python (`"C:\Program Files\KiCad\10.0\bin\python.exe"` on Windows; set `KICAD_DIR` for another install). Board tools read `hardware/<BOARD>/board.toml` (pass `--board`, or set `HW_BOARD`); the keys each tool reads are in [`TOOLS.md`](TOOLS.md), with a commented example in the template's `hardware/BOARD/board.toml`. `HW_PROJECT_ROOT` overrides the project root (default: the folder above this one).

## Versions and changes

- Each tool has its own version in `tools.toml`, its own tags (`<tool>-vX.Y.Z`) and its own `changelog/<tool>.md`. Follow one tool through its GitHub releases or `git log -- <tool>.py`.
- Pin a project to a known state by checking the submodule out at a tag or commit.
- Releases are cut with `python dev/release_tool.py <tool> major|minor|patch`, which writes the changelog entry from the commits that touched that tool.

## Catalog

<!-- CATALOG:START (dev/catalog.py writes this) -->

### Standalone: copy one file, no board config

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`impedance.py`](impedance.py) *(experimental)* | 2D field-solver trace impedance (single / differential, stripline / microstrip, coplanar pour), --target width. Limits: no etch trapezoid or solder mask yet. | – | numpy, scipy | 0.1.0 |
| [`pdf2md.py`](pdf2md.py) | Datasheet PDF to searchable Markdown with one heading per page, so every hit is citable. | – | pymupdf | 0.1.0 |
| [`img2silk_svg.py`](img2silk_svg.py) | Logo bitmap to filled silkscreen SVG. | – | numpy, pillow | 0.1.0 |
| [`doc_edit.py`](doc_edit.py) | Exact, all-or-nothing doc edits from a TOML spec (keeps line endings). | – | – | 0.1.0 |
| [`same_code.py`](same_code.py) | Proves an edit changed only comments/docstrings (AST compare against a git rev). | – | – | 0.1.0 |
| [`eln_from_git.py`](eln_from_git.py) *(experimental)* | Lab-notebook skeleton for a day from the git history (repo + submodules). | – | – | 0.1.0 |
| [`redact.py`](redact.py) *(experimental)* | Reversible redaction for publishing: codename map + redacted passages from a private log. | – | – | 0.1.0 |

### Parts: DigiKey search and BOM check (API credentials)

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`part_search.py`](part_search.py) | Parametric DigiKey search from TOML must/prefer criteria: price at build qty, stock, lifecycle. Needs: DigiKey API credentials (env or .env file). | – | – | 0.1.0 |
| [`fetch_datasheet.py`](fetch_datasheet.py) | Datasheet URL or PDF to a citable text cache (page markers, md5 header) plus an optional copy into the datasheet store. Needs: pdftotext (Poppler) on PATH, or PyMuPDF. | – | pymupdf | 0.1.0 |
| [`bom_check.py`](bom_check.py) | BOM vs DigiKey: stock for N boards, lifecycle, price, package vs footprint; DigiKey list upload. Needs: DigiKey API credentials (env or .env file). | `part_search` | – | 0.1.0 |

### Schematic: plaintext schematic as the connectivity source of truth

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`netlist_diff.py`](netlist_diff.py) | KiCad netlist vs the plaintext schematic, pin for pin (splits, shorts, strays). | `hwboard` | – | 0.1.0 |
| [`label_style.py`](label_style.py) | Final label pass: global labels coloured by net group, shaped by direction from the main chip, plus a colour key. | `hwboard` | – | 0.1.0 |
| [`gen_sheet_from_plaintext.py`](gen_sheet_from_plaintext.py) | Writes a whole KiCad sheet from a plaintext-schematic section. | `fields_top_left`, `flatten_sheets`, `hwboard` | – | 0.1.0 |
| [`sync_sheet.py`](sync_sheet.py) | Brings a hand-arranged sheet in line with its plaintext (symbol swap, pins, values, DNP). | `fields_top_left`, `flatten_sheets`, `gen_sheet_from_plaintext`, `hwboard`, `nc_to_labels` | – | 0.1.0 |
| [`fields_top_left.py`](fields_top_left.py) | Puts box symbols' Reference / Value at the body's top left (rotated / mirrored ones listed for a person). | `flatten_sheets`, `nc_to_labels` | – | 0.1.0 |
| [`nc_to_labels.py`](nc_to_labels.py) | Newly netted pins that show as no-connect get a label. | `flatten_sheets`, `gen_sheet_from_plaintext`, `hwboard` | – | 0.1.0 |
| [`restore_refs.py`](restore_refs.py) | Restores reference designators after a copy-paste re-annotation. | `hwboard` | – | 0.1.0 |
| [`flatten_sheets.py`](flatten_sheets.py) | Hierarchical sheets onto one page as framed boxes (same UUIDs and refs). | `hwboard` | – | 0.1.0 |
| [`split_sheets.py`](split_sheets.py) *(experimental)* | One page of titled boxes into nested hierarchical sheets; nets leaving a box become sheet pins (reusable blocks). | `hwboard` | – | 0.1.0 |
| [`relink_pcb.py`](relink_pcb.py) *(experimental)* | After split_sheets: PCB footprints re-linked to the new sheet paths, local nets renamed, placements kept. | `hwboard` | kicad | 0.1.0 |
| [`export_blocks.py`](export_blocks.py) *(experimental)* | Leaf sheets of a board into a KiCad design block library with source, maturity, pins and parts metadata. | `hwboard` | – | 0.1.0 |
| [`export_monk.py`](export_monk.py) *(experimental)* | Flat MONK schematics into block library sheets through split_sheets and export_blocks, on temporary copies, nets compared before and after. | `export_blocks`, `split_sheets` | – | 0.1.0 |
| [`color_labels.py`](color_labels.py) | Colours net labels by where the net goes and adds the legend. | `hwboard` | – | 0.1.0 |
| [`apply_mpn.py`](apply_mpn.py) | Writes Manufacturer / MPN / extra fields / datasheet links into the schematic from the MPN CSV. | `hwboard` | – | 0.1.0 |
| [`bom_reels.py`](bom_reels.py) | Counts pick-and-place reels; flags one value in several footprints. | `hwboard` | – | 0.1.0 |
| [`build_lib.py`](build_lib.py) | Project library from untouched vendor downloads, every fix in a table with its reason. | `hwboard` | – | 0.1.0 |

### Footprint generators: castellations, shields, selector jumpers

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`gen_castellated.py`](gen_castellated.py) | Castellated edge footprint: N positions, half-cut plated hole + inner hole, any pitch / spacing / drill / pad. | – | – | 0.1.0 |
| [`gen_shield.py`](gen_shield.py) | Board-level shield footprints: no-paste GND ring for a frame (+ 3D model) and a fab-only cover outline. Limits: land width is a suggestion when the maker gives no land drawing. | – | – | 0.1.0 |
| [`gen_selector.py`](gen_selector.py) | L-shaped 0-ohm selector footprint: one resistor routes a signal to A or B with no stub. | – | – | 0.1.0 |

### PCB: placement and routing pipeline (KiCad's Python)

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`pcb_from_netlist.py`](pcb_from_netlist.py) | Board from the schematic: footprints, nets, outline, main IC centred, decoupling at its pins. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`place.py`](place.py) | Rough placement by annealing (ratsnest, Layout Guide pairs, groups). | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`fixup_placement.py`](fixup_placement.py) | Priority-ordered placement fix-up of the critical parts. | `hwpcb` | kicad | 0.1.0 |
| [`layout_score.py`](layout_score.py) | Pad-to-pad release-checklist distances: pass count and every miss. | `hwpcb` | kicad | 0.1.0 |
| [`fanout.py`](fanout.py) | Same-net joins, vias per connection, GND stitching per pad, BGA dog-bones. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`route_inner.py`](route_inner.py) *(experimental)* | Freerouting on the inner layers (DSN out, SES back, pours refilled). Limits: Freerouting run and SES import not verified end to end. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`stitch.py`](stitch.py) | Extra GND vias between pours wherever one fits. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`fiducials.py`](fiducials.py) | Three fiducials, each nearest its corner where it clears copper. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`panel.py`](panel.py) | 1 x 1 panel: frame, tabs with mouse bites, tooling holes, rail fiducials. | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`panel_multi.py`](panel_multi.py) | Panel of different boards: framed row, or frameless stack joined by edge tabs; mouse bites, one stencil. | `hwboard` | kicad | 0.1.0 |
| [`current_check.py`](current_check.py) | Power-track current capacity (IPC-2221B), DC solve per net, IR drop, via capacity. Needs: fab profiles from <project>/fab/ or --inner-oz/--outer-oz. | `hwboard`, `hwpcb` | kicad, numpy | 0.1.0 |
| [`sync_footprints.py`](sync_footprints.py) | Swaps PCB footprints to the schematic's in place (position, nets, links kept). | `hwboard`, `hwpcb` | kicad | 0.1.0 |
| [`edge_labels.py`](edge_labels.py) | Net-name silkscreen labels for castellated / edge pads, corners resolved, legend optional. | `hwboard` | kicad | 0.1.0 |

### Post-route checks, maps and copper widening (KiCad's Python)

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`check_all.py`](check_all.py) | Every check and map in one command after a save, in parallel. | `current_check`, `hwboard`, `layout_score`, `netlist_diff`, `prox_map`, `proximity_check`, `ref_check`, `ring_map`, `weak_map` | – | 0.1.0 |
| [`proximity_check.py`](proximity_check.py) | Post-route crosstalk study: victim / aggressor groups, layer modes, coupled length. | `hwboard` | kicad, numpy | 0.1.0 |
| [`prox_map.py`](prox_map.py) | Picture of the proximity hits per copper layer + lookup table. | `hwboard`, `pcb_grid`, `proximity_check` | kicad, pillow | 0.1.0 |
| [`weak_map.py`](weak_map.py) | Plane-fill map: well stitched / far from a via / weak islands, by severity. | `hwboard`, `pcb_grid` | kicad, numpy, pillow | 0.1.0 |
| [`ref_check.py`](ref_check.py) | Fast-net length with solid plane on its reference layer, longest uncovered stretches. | `hwboard` | kicad | 0.1.0 |
| [`ring_map.py`](ring_map.py) *(experimental)* | Shield-ring stitching map: existing vias, where new ones fit, suggested vias. | – | kicad, pillow | 0.1.0 |
| [`fatten.py`](fatten.py) *(experimental)* | Widens power copper (and optionally spreads + widens signals) on a copy, push-and-shove, gated on DRC + proximity + plane islands with put-back. Limits: --mode all output not yet reviewed by a person; --tighten is a stub. | `hwboard`, `proximity_check`, `ref_check`, `route_geom`, `weak_map` | kicad | 0.1.0 |
| [`fatten_map.py`](fatten_map.py) *(experimental)* | Picture of fatten.py's changes per copper layer (widened, narrowed, moved, spread, keep-outs). | `hwboard`, `route_geom` | kicad, pillow | 0.1.0 |

### Project: new board, gated release, bring-up sheet

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`new_board.py`](new_board.py) | New board folder from the template skeleton: fresh KiCad project, lib tables, docs. Needs: needs the ai-hardware-design-template layout (hardware/BOARD, docs/templates). | `hwboard` | – | 0.1.0 |
| [`template_diff.py`](template_diff.py) | Template changes since this project was made from it: which files are safe to take, which need a merge. Needs: a project made from ai-hardware-design-template (or any template repo, --url). | – | – | 0.1.0 |
| [`release.py`](release.py) | Gated, tag-named release outputs (Gerbers, drill, BOM, CPL, PDF, STEP, manifest). | `hwboard` | – | 0.1.0 |
| [`bringup_sheet.py`](bringup_sheet.py) | Printable bring-up checklist with every edge pad / ADC pad to probe. | `hwboard` | – | 0.1.0 |

### Shared helpers (copied along with the tools that use them)

| Tool | What it does | Needs beside it | Requires | Version |
|---|---|---|---|---|
| [`hwboard.py`](hwboard.py) | Reads board.toml (paths, settings) for every board tool; KiCad install paths. | – | – | 0.1.0 |
| [`hwpcb.py`](hwpcb.py) | Shared PCB helpers: outline, fixed refs, net-name matching, design-rule numbers from the board. | `hwboard` | kicad | 0.1.0 |
| [`pcb_grid.py`](pcb_grid.py) | Board raster, in-memory zone fill, plane tie points, copper layer names (for the maps). | – | kicad, numpy | 0.1.0 |
| [`route_geom.py`](route_geom.py) *(experimental)* | Library for post-route copper tools: obstacle index, board-rule clearances, DRC runner and violation diff, keep-out regions. | `hwboard` | kicad | 0.1.0 |

<!-- CATALOG:END -->

Not here on purpose: tools specific to one product series (MCU edge-pad maps and a series design-rule set). Planned ports are in [`TODO.md`](TODO.md). The LumenPnP board-stand and cut-tape tray generator (browser tool) is its own repo, [LumenPnP-PCB-Stand-and-Discrete-Tray-Generator](https://github.com/NielsonZoltan/LumenPnP-PCB-Stand-and-Discrete-Tray-Generator), included here as a submodule at `pnp_stand/`.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md): the regression rule, commit format, and what never goes in a public tool.

## License

Copyright (C) 2026 Nielson Zoltan. [GNU General Public License v3.0 or later](LICENSE) (GPL-3.0-or-later): you may use, change and share these tools, and anything you distribute that is built from them must be released under the GPL too. Versions published before 2026-12-07 were MIT.
