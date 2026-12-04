# To-do

## Ports not done yet

Generic tools from the projects that are not ported yet (README: "When a project improves a generic tool, bring the
change back here"). Each needs its settings loader switched to `hwboard`, then a row in `tools/README.md`.

| Tool | What it does | Blocker |
|---|---|---|
| `fetch_datasheet.py` | Datasheet PDF -> cited text cache; `--store` into the shared datasheet store | Overlaps `pdf2md.py`; pick one master |
| `cubemx_pinlist.py` | STM32CubeMX pin XML -> pin-list CSV for the symbol generator | Needs `build_lib.py` ball-name sort (BGA "A1") ported with it |

## Series-Infra switch (after the Board-M-STM32N6-VFBGA178 rev 1 release)

- [ ] Series-Infra takes this repo as a nested submodule; `series_board` wraps `hwboard`; its generic copies go.
- [ ] Footprint generators get neutral defaults (library folder, generator tag `gen_castellated` instead of
      `nz_gen_seriesm_edge`). Not before the switch: it would change the series' regenerated footprints.
- [ ] Series-Infra's own `new_board` / `fanout` still default to 0.20 / 0.25 mm via holes (JLCPCB surcharge); this
      repo moved to >= 0.30 in 91ccb57. Fixed by the switch, or earlier on that side.
- [ ] Projects seeded by hand before the template was a GitHub template (from template c192ba7): bump `tools/` to
      445c37c or later, then `python tools/template_diff.py init --commit c192ba7`.

## Getting the repos found (2026-12-02 suggestions)

- [ ] Social preview image (1280×640) for this repo and the template; upload in Settings → Social preview (no API).
- [ ] Pin both repos on the NielsonZoltan org page.
- [ ] Announcement posts, drafted by the agent, posted by a person: awesome-kicad PR; KiCad forum (Scripting or
      Show and tell); Hackaday.io / Hackaday tips line; r/KiCad and r/PrintedCircuitBoard; Claude Code community
      (template).
- [ ] Optional: public org profile README (a public `.github` repo); the current profile is members-only.
