# Agent rules for this repo

## What this is
- Public (GPL-3.0-or-later) Python CLI tools that automate and verify KiCad PCB design; the tools behind ai-hardware-design-template. Details: README.md, per-tool status in TOOLS.md.
- Owner who approves changes: <!-- TODO -->
- CUI: none. Public repo: see "Never in a public tool" in CONTRIBUTING.md.

## Where things are
- `<tool>.py` at the root: one file per tool. Shared helpers: `hwboard.py`, `hwpcb.py`, `pcb_grid.py`, `route_geom.py`.
- `tools.toml`: manifest (group, version, uses, requires). `dev/`: manifest check, catalog, release tool, redact test.
- `pnp_stand/`: submodule (LumenPnP-PCB-Stand-and-Discrete-Tray-Generator); change it in its own repo.
- Generated, never edit by hand: the README catalog between `CATALOG:START/END` (`python dev/catalog.py`); `changelog/<tool>.md` (`dev/release_tool.py`; the folder appears with the first release).

## How to build, run and check
- Check before every push (CI runs the same): `python -m compileall -q .`, `python dev/check_manifest.py`, `python dev/catalog.py --check`, `python dev/test_redact.py`, `python impedance.py --selftest`.
- Tools that import `pcbnew` run with KiCad's bundled Python; CI cannot run them, so regression-test on a reference board (CONTRIBUTING.md).
- Tool versions: KiCad 10, Python 3.11+ (CI: 3.12, numpy 2.1.3, scipy 1.14.1).

## Rules
- Commit before every editing batch. Commit messages start with the tool name (`proximity_check: ...`); update its TOOLS.md row in the same commit.
- Behaviour change: old vs new on the same reference board, outputs compared; say which board and args. Comment-only edit: `python same_code.py . <rev> <tool>.py` must say SAME.
- New tool: add `[tools.<name>]` to tools.toml, mark it experimental until checked against a known answer, then refresh the catalog.
- Board settings come from `board.toml` via `hwboard.py`: no hard-coded board paths, refs or nets. Per-board assumptions carry `# AGENT:`.
- Tools never import a tool from another group (except shared helpers and `check_all`).
- Never commit credentials, private repo URLs, cloud-drive paths, non-public customer/product names, vendor CAD or datasheet text. From a private project: publish through `redact.py apply --log <private.toml>` (`check` = dry run) and run `redact.py scan --log <private.toml>` before every push.
- KiCad-file writers refuse while KiCad has the project open (`assert_closed`): close KiCad, don't set `HW_IGNORE_LOCK`.
- Distributor API keys come from the DigiKey `.env` (`DIGIKEY_ENV_FILE`; also `MOUSER_API_KEY`, `NEXAR_*`, `ELEMENT14_*`): never print them. Shared caches: `DIGIKEY_PARAMS_CACHE`, `DATASHEET_TEXT_CACHE`.
- Say what's verified and what isn't.
