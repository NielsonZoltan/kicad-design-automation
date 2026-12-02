"""Write Manufacturer / MPN fields from a board's MPN list ([mpn] csv in board.toml) into its schematic.

WHAT IT DOES
  An MPN (manufacturer part number) is the exact orderable part, e.g. a specific capacitor from a specific maker.
  The board keeps one CSV listing which parts get which MPN; this script copies those values into the schematic so
  the BOM (bill of materials, the shopping list made from the schematic) carries them.

  Each placed symbol whose reference (R12, C301, U201, ...) matches a row's ref_regex gets that row's manufacturer
  and mpn (fields are updated in place, or added as hidden fields after Description). A "ref_regex" is a pattern,
  e.g. ^C3\\d\\d$ for C300..C399. The first matching row wins.

HOW TO RUN (from the project root)
  python tools/apply_mpn.py --board hardware/<BOARD>

  board.toml [mpn]:
    csv              the MPN list (columns ref_regex, manufacturer, mpn, ...), relative to board.toml
    footprint_fixes  { REF = "Lib:Footprint" }: footprint fixes made on the board, carried back (optional)
    fields           optional {Field = "template"}: more hidden fields from the CSV row, e.g. { DigiKey = "{DigiKey PN}",
                     Stock = "{Stock (qty)} @ {Stock checked}", Notes = "{Notes}" }; add them to [release] bom_fields
    datasheets       optional {MPN = "folder/file.pdf"}: Datasheet = datasheet_root + "/" + path
    datasheet_root   default "${NZ_DATASHEETS}" (a KiCad path variable each PC defines in Configure Paths)
    skip_refs        reference prefixes that are board copper, not bought parts, so need no row (default ["H"]:
                     mounting holes; add e.g. edge/castellation connector refs). Refs starting with "#" are always
                     skipped.

PSEUDOCODE
  1. Load the board config, the MPN rows, the optional footprint fixes and skip_refs.
  2. Read the schematic as text and walk through every top-level (symbol ...) block:
       a. if the reference has a footprint fix: set its Footprint field
       b. if a row's ref_regex matches: set Manufacturer and MPN
          else, unless it's a power symbol (#...) or starts with a skip_refs prefix: note it as unmatched
       c. count it if the block changed
  3. Write the schematic back (LF line endings) and print how many changed and which refs had no row.

RULES / LIMITS
  Edits the file as text, so keep the schematic closed while it runs (KiCad would overwrite the change, or the
  change would overwrite yours).

Generalized from Series-Infra tools/apply_mpn.py (cf05a56; docstring synced to 7e154ee). Series-M skipped its [edge] refs
(castellations) implicitly; here they go in skip_refs.
"""
import csv, re
from hwboard import load

# -----------------------------------------------------------------------------------------------------------------
# Step 1: board config and MPN list
# -----------------------------------------------------------------------------------------------------------------
board, _ = load()
cfg = board.section("mpn")
SCH = board.sch
rows = list(csv.DictReader(open(board.path(cfg["csv"]), encoding="utf-8")))
FOOTPRINT = cfg.get("footprint_fixes", {})   # footprint fixes made on the board, carried back
SKIP = tuple(cfg.get("skip_refs", ["H"]))   # board copper (mounting holes, castellations): no part number
FIELDS = cfg.get("fields", {})            # extra hidden fields from CSV columns (Series-Infra 1bce63b, 2026-11-30)
DATASHEETS = cfg.get("datasheets", {})    # MPN -> path inside the shared datasheet store
DS_ROOT = cfg.get("datasheet_root", "${NZ_DATASHEETS}")
COLS = re.compile(r"\{([^{}]+)\}")


def fill(template, row):
    """Template with {Column} replaced by the row's value; None if every referenced column is empty."""
    cols = COLS.findall(template)
    if cols and not any((row.get(c) or "").strip() for c in cols):
        return None
    return COLS.sub(lambda m: (row.get(m.group(1)) or "").strip(), template)


def prop(block, name):
    """Find a symbol field (KiCad calls them properties) by name in one symbol block; group(1) is its value."""
    return re.search(r'\n\t\t\(property "%s" "((?:[^"\\]|\\.)*)"' % re.escape(name), block)


def set_prop(block, name, value):
    """Return the block with field `name` set to `value`; adds the field (hidden) if the symbol lacks it."""
    # Field already there: replace just its value
    m = prop(block, name)
    if m:
        return block[:m.start(1)] + value + block[m.end(1):]
    # Field missing: clone the Description field (keeps KiCad's position/font layout), rename it, insert after it
    d = prop(block, "Description")                       # copy Description's whole field as the template
    end = block.index("\n\t\t)", d.start()) + len("\n\t\t)")
    field = block[d.start():end].replace('"Description" "%s"' % d.group(1), '"%s" "%s"' % (name, value), 1)
    # make sure the new field is hidden on the sheet
    if "(hide yes)" not in field:
        field = field.replace("\n\t\t\t(show_name", "\n\t\t\t(hide yes)\n\t\t\t(show_name", 1)
    return block[:end] + field + block[end:]


# -----------------------------------------------------------------------------------------------------------------
# Step 2: walk every placed symbol in the schematic text
# -----------------------------------------------------------------------------------------------------------------
# TODO: no check for KiCad's ~*.lck lock file and no --dry-run, unlike other tools that write schematics
text = SCH.read_text(encoding="utf-8")
out, pos, changed, unmatched = [], 0, 0, []
# A placed symbol starts with "\n\t(symbol\n" (one tab in) and ends at the next "\n\t)\n"
for m in re.finditer(r"\n\t\(symbol\n", text):
    start = m.start()
    end = text.index("\n\t)\n", start) + len("\n\t)")
    block = text[start:end]
    ref = prop(block, "Reference").group(1)
    new = block

    # Step 2a: footprint fix carried back from the board
    if ref in FOOTPRINT:
        new = set_prop(new, "Footprint", FOOTPRINT[ref])

    # Step 2b: first matching MPN row; otherwise report it (skip power symbols and the skip_refs prefixes)
    # TODO: warn when more than one row matches (first wins silently, so an overlapping regex hides a mistake)
    hits = [r for r in rows if re.match(r["ref_regex"], ref)]
    if hits:
        new = set_prop(set_prop(new, "Manufacturer", hits[0]["manufacturer"]), "MPN", hits[0]["mpn"])
        for name, template in FIELDS.items():
            val = fill(template, hits[0])
            if val is not None:   # KiCad string: escape backslash and quote, one line
                new = set_prop(new, name, val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " "))
        if hits[0]["mpn"] in DATASHEETS:
            new = set_prop(new, "Datasheet", f'{DS_ROOT}/{DATASHEETS[hits[0]["mpn"]]}')
    elif not ref.startswith("#") and not (SKIP and ref.startswith(SKIP)):
        unmatched.append(ref)

    # Step 2c: count changes; stitch the text back together piece by piece
    changed += new != block
    out.append(text[pos:start])
    out.append(new)
    pos = end
out.append(text[pos:])

# -----------------------------------------------------------------------------------------------------------------
# Step 3: write and report
# -----------------------------------------------------------------------------------------------------------------
SCH.write_bytes("".join(out).encode("utf-8"))             # keep KiCad's LF line endings
print(f"{changed} symbols updated; no row for: {', '.join(sorted(unmatched)) or 'none'}")
