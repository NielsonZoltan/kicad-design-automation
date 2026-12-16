"""Board config for the project tools: every per-board fact a script needs comes from a board.toml.

WHAT IT DOES
  The tools in this folder are shared by several board repos. Nothing board-specific is written into them; instead
  each board has a small board.toml file (TOML = a simple "key = value" settings format) with its names, the
  main IC reference and where its KiCad files live. This module finds that file and hands the scripts a Board object.

HOW TO USE (it is imported, not run)
    from hwboard import load
    board, args = load(sys.argv[1:])        # takes --board <folder | board.toml> out of args

  A tool using it is run from the project root as, e.g.:
    python tools/<tool>.py --board hardware/<BOARD>

  --board accepts a folder (from the repo root: --board hardware/<BOARD>) or a board.toml path. Without it: the
  HW_BOARD environment variable, then a board.toml in the current folder.

PSEUDOCODE
  1. load(): take --board X out of the arguments (else HW_BOARD, else ./board.toml).
  2. find(): turn X into a board.toml path (try X, then X/board.toml).
  3. Board(): read the TOML and work out the KiCad file paths (.kicad_sch / .kicad_pcb / .kicad_pro) and docs folder.

RULES
  Paths in board.toml are relative to the board.toml file, so a board config can point at a KiCad project or
  library that lives in another repo.
  [board] keys: name, kicad_name, main_ref (the main IC, default U1; `mcu_ref` accepted). [paths] keys: project (.),
  docs (docs), lib (the project library folder, default <repo>/lib), lib_name (symbol/footprint library nickname,
  default "PROJ"), lib_sym / lib_pretty (override <lib>/symbols/<lib_name>.kicad_sym and
  <lib>/footprints/<lib_name>.pretty). Scripts that need more read their own section and say which keys they expect.
  Run with KiCad's Python (3.11+, has tomllib) or any Python >= 3.11.

Generalized from Series-Infra tools/series_board.py (2026-11-13; docstring layout synced 2026-11-24).
"""
import os, sys, tomllib
from pathlib import Path

# -----------------------------------------------------------------------------------------------------------------
# Fixed locations: this repo and the local KiCad install
# -----------------------------------------------------------------------------------------------------------------
# Project root: the folder that holds tools/ (this repo as a submodule at <project>/tools), or HW_PROJECT_ROOT.
ROOT = Path(os.environ.get("HW_PROJECT_ROOT") or Path(__file__).resolve().parents[1])
KICAD = Path(os.environ.get("KICAD_DIR", r"C:\Program Files\KiCad\10.0"))   # override with KICAD_DIR
KICAD_BIN = KICAD / "bin"
KICAD_CLI = KICAD_BIN / ("kicad-cli.exe" if os.name == "nt" else "kicad-cli")   # KiCad's command-line tool
KICAD_PY = KICAD_BIN / ("python.exe" if os.name == "nt" else "python3")
STOCK_SYM = KICAD / "share" / "kicad" / "symbols"       # libraries that ship with KiCad
STOCK_FP = KICAD / "share" / "kicad" / "footprints"


# -----------------------------------------------------------------------------------------------------------------
# Step 3: one board's settings
# -----------------------------------------------------------------------------------------------------------------
class Board:
    """Everything a tool needs to know about one board, read from its board.toml."""

    def __init__(self, toml_path):
        self.file = Path(toml_path).resolve()
        self.dir = self.file.parent
        self.cfg = tomllib.loads(self.file.read_text(encoding="utf-8"))
        b = self.cfg["board"]
        p = self.cfg.get("paths", {})
        self.name = b["name"]                                   # silkscreen, title blocks, outputs
        self.kicad_name = b["kicad_name"]                       # KiCad project file stem
        self.main_ref = b.get("main_ref", b.get("mcu_ref", "U1"))   # schematic reference of the main IC
        self.mcu_ref = self.main_ref                            # Series-M-era name
        self.part = b.get("part", b.get("mcu", ""))             # orderable main part, optional
        self.project = self.path(p.get("project", "."))
        # The KiCad files: schematic, PCB layout, project settings
        self.sch = self.project / f"{self.kicad_name}.kicad_sch"
        self.pcb = self.project / f"{self.kicad_name}.kicad_pcb"
        self.pro = self.project / f"{self.kicad_name}.kicad_pro"
        self.dru = self.project / f"{self.kicad_name}.kicad_dru"
        self.docs = self.path(p.get("docs", "docs"))
        self.lib = self.path(p["lib"]) if "lib" in p else ROOT / "lib"
        self.lib_name = p.get("lib_name", "PROJ")
        # lib_sym / lib_pretty override the template layout (<lib>/symbols, <lib>/footprints) for repos whose
        # library sits elsewhere, e.g. lib/<name>.kicad_sym + lib/<name>.pretty side by side
        self.lib_sym = (self.path(p["lib_sym"]) if "lib_sym" in p
                        else self.lib / "symbols" / f"{self.lib_name}.kicad_sym")
        self.lib_pretty = (self.path(p["lib_pretty"]) if "lib_pretty" in p
                           else self.lib / "footprints" / f"{self.lib_name}.pretty")

    def path(self, rel):
        """A path from board.toml, resolved against the board.toml's folder."""
        return (self.dir / rel).resolve()

    def section(self, name):
        """A script's own [section] of board.toml (dotted names like "pcb.currents" allowed); stops with a clear
        message if the board doesn't have it."""
        node = self.cfg
        for part in name.split("."):
            if part not in node:
                sys.exit(f"{self.file}: no [{name}] section (this script needs it)")
            node = node[part]
        return node

    def __repr__(self):
        return f"<Board {self.name} at {self.dir}>"


# -----------------------------------------------------------------------------------------------------------------
# Step 2: turn the --board value into a board.toml path
# -----------------------------------------------------------------------------------------------------------------
def find(spec):
    """board.toml for spec (a toml path or a folder that has one); exits with a hint if none."""
    p = Path(spec)
    for cand in (p, p / "board.toml"):
        if cand.is_file() and cand.suffix == ".toml":
            return cand
    sys.exit(f"no board.toml at '{spec}' (pass the board folder, e.g. --board hardware/<BOARD>)")


# -----------------------------------------------------------------------------------------------------------------
# Step 1: which board? (--board, then HW_BOARD, then ./board.toml)
# -----------------------------------------------------------------------------------------------------------------
def load(args=None):
    """Return (Board, remaining args). Takes --board X out of args; falls back to HW_BOARD, then ./board.toml."""
    args = list(sys.argv[1:] if args is None else args)
    if "--board" in args:
        i = args.index("--board")
        # QOL: "--board" as the last argument raises a bare IndexError; a clear message would help
        spec = args[i + 1]
        del args[i:i + 2]                           # remove it so the tool's own argparse never sees it
    elif os.environ.get("HW_BOARD"):
        spec = os.environ["HW_BOARD"]
    elif Path("board.toml").is_file():
        spec = "board.toml"
    else:
        sys.exit("which board? pass --board <folder or board.toml>, set HW_BOARD, or run from a folder with a board.toml")
    return Board(find(spec)), args


def assert_closed(path):
    """Refuse to write a KiCad file while KiCad has its project open.

    KiCad keeps a ~<file>.lck next to every file it has open. If a tool writes the file anyway, KiCad's next save
    silently overwrites the tool's changes (happened 2026-12-07). Set HW_IGNORE_LOCK=1 to override.
    """
    import os
    p = Path(path).resolve()
    locks = sorted(p.parent.glob("~*.lck"))
    if locks and not os.environ.get("HW_IGNORE_LOCK"):
        raise SystemExit(f"refusing to write {p.name}: KiCad has this project open ({', '.join(l.name for l in locks)}). "
                         "Save and close KiCad first (HW_IGNORE_LOCK=1 overrides).")
