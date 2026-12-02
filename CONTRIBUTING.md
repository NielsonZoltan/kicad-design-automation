# Contributing

## The regression rule

A change to a tool lands with evidence that it does what it claims and nothing else:

- **Behaviour change:** run the old and the new version on the same reference board (scratch copies) and compare the outputs: reports, written `.kicad_sch` / `.kicad_pcb` files (UUIDs of newly created items normalized), PNG maps byte for byte. Differences must be exactly the intended ones. Say which board and which arguments in the commit message.
- **Comments / docstrings only:** `python same_code.py . <rev> <tool>.py` must say SAME.
- **New tool:** run it on a real board and record what was run (and what wasn't) in its `TOOLS.md` row. Mark it `status = "experimental"` in `tools.toml` until it has been checked against a known answer or an independent tool.
- Update the tool's `TOOLS.md` row in the same commit.

## Mechanics

- Commit messages start with the tool name: `proximity_check: same+adj layer mode`. `dev/release_tool.py` builds each tool's changelog from the commits that touched its file.
- New tool: add `[tools.<name>]` to `tools.toml` (`python dev/check_manifest.py --print` gives `uses` / `requires`), then `python dev/catalog.py` to refresh the README catalog.
- Before pushing: `python dev/check_manifest.py`, `python dev/catalog.py --check`, `python dev/test_redact.py`, `python impedance.py --selftest` (CI runs the same).
- Per-board assumptions left in code carry an `# AGENT:` comment (`grep -n "# AGENT:" *.py`).
- Board settings come from `board.toml` through `hwboard.py`; no hard-coded board paths, refs or nets.
- Tools never import a tool from another group, except the shared helpers (`hwboard`, `hwpcb`, `pcb_grid`) and the orchestrator `check_all`.

## Never in a public tool

- Credentials or API keys (read them from the environment or an `.env` path at run time; never print them).
- Private repository URLs, network or cloud-drive paths, customer or product names that aren't public.
- Vendor CAD files or datasheet text (vendor licences usually forbid redistribution).

If a tool comes from a private project, publish it through `redact.py` with that project's private log, and run `redact.py check` before every push.
