# Template to-do

Generic tools from the projects that are not ported yet (README: "When a project improves a generic tool, bring the
change back here"). Each needs its settings loader switched to `hwboard`, then a row in `tools/README.md`.

| Tool | What it does | Blocker |
|---|---|---|
| `fetch_datasheet.py` | Datasheet PDF -> cited text cache; `--store` into the shared datasheet store | Overlaps `pdf2md.py`; pick one master |
| `cubemx_pinlist.py` | STM32CubeMX pin XML -> pin-list CSV for the symbol generator | Needs `build_lib.py` ball-name sort (BGA "A1") ported with it |
