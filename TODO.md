# Template to-do

Generic tools from the projects that are not ported yet (README: "When a project improves a generic tool, bring the
change back here"). Each needs its settings loader switched to `hwboard`, then a row in `tools/README.md`.

| Tool | What it does | Blocker |
|---|---|---|
| `fetch_datasheet.py` | Datasheet PDF -> cited text cache; `--store` into the shared datasheet store | Overlaps `pdf2md.py`; pick one master |
| `cubemx_pinlist.py` | STM32CubeMX pin XML -> pin-list CSV for the symbol generator | Needs `build_lib.py` ball-name sort (BGA "A1") ported with it |
| `fatten.py` / `fatten_map.py` (Board-M-STM32N6 `layout_study/`) | Power-track widening with push-and-shove on a copy, gated on DRC and proximity | Depend on board-local helpers (obstacles, widen, power widths); generalize in Series-Infra first |
| `gen_shield.py` | Two-piece shield frame + cover footprints | Hard-coded 3D model path; needs `--model-path`. Cover is better as a BOM-only symbol |
