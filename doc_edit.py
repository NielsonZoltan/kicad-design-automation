"""Apply text edits to a doc from a TOML spec: exact, all-or-nothing, line-ending safe.

WHAT IT DOES
  Why: scope-doc and plaintext updates were done with throwaway Python in shell heredocs; quoting and backslashes broke
  three times in one session (2026-11-16: lost regex backreferences, control characters written into a script, a
  wrong anchor). TOML literal strings ('''...''') take text verbatim, no escaping at all.
  So: write the edits into a small .toml "spec" file, and this tool applies them to the doc exactly as written.

HOW TO RUN (from the project root)
  python tools/doc_edit.py <spec.toml> [--dry-run]
  --dry-run  print the diff (the lines that would change), write nothing

SPEC FORMAT (example)
    file = "hardware/<BOARD>/docs/<BOARD> - Scope and Decisions.md"   # relative to the spec's folder or absolute

    [[edit]]                      # replace: `old` must occur exactly `count` times (default 1)
    old = '''| MN-07 | ... | **Proposed** |'''
    new = '''| MN-07 | ... | **Approved** (Landon 2026-11-16) |'''

    [[edit]]                      # replace a whole markdown table row, found by its first cell
    row = "MN-12"                 # the line starting "| MN-12 |" (or "| **MN-12** |")
    new = '''| MN-12 | ... |'''

    [[edit]]                      # insert after the line containing `after` (exactly one match)
    after = "| 0.12 | 2026-11-16 |"
    text = '''| 0.13 | 2026-11-17 | ... |'''

    [[edit]]
    before = "## Revision log"    # insert before the line containing `before`
    text = '''## 11. New section ...'''

PSEUDOCODE
  1. Read the spec; find the doc (relative to the spec's folder if it exists there, else to the current folder).
  2. Read the doc and note its line ending (CRLF if it has any, else LF).
  3. Apply every edit in order to an in-memory copy (old/new, row/new, after/text, before/text);
     any edit whose anchor isn't found exactly as expected stops everything.
  4. --dry-run: print the diff. Otherwise write the doc and print how many lines changed.

RULES
  Every edit is checked before anything is written; if one fails, the file is untouched and the failing edit is named.
  Line endings: the file's own (LF or CRLF) are kept; spec text is normalised to them.

Copied from Series-Infra tools/doc_edit.py (7e154ee) and generalized for the template (2026-11-24).
"""
import argparse, difflib, pathlib, sys, tomllib


# -----------------------------------------------------------------------------------------------------------------
# Step 3: apply the edits (in memory only; raises ValueError on the first edit that doesn't fit)
# -----------------------------------------------------------------------------------------------------------------
def apply(text, edits, nl):
    """Return text with every edit applied. nl is the doc's line ending ("\\n" or "\\r\\n")."""
    for i, e in enumerate(edits, 1):
        # spec text -> the doc's line ending
        # QOL: unknown keys (a typo like `nwe`) are ignored or hit the generic error; list the allowed keys per edit
        norm = lambda s: s.replace("\r\n", "\n").replace("\n", nl)

        if "old" in e:
            # Exact replace; the count check stops a too-short `old` from hitting the wrong place
            old, new, n = norm(e["old"]), norm(e["new"]), e.get("count", 1)
            found = text.count(old)
            if found != n:
                raise ValueError(f"edit {i}: 'old' found {found}x, expected {n}: {old[:80]!r}")
            text = text.replace(old, new)

        elif "row" in e:
            # Whole table row, found by its first cell (plain or **bold**)
            lines = text.split(nl)
            hits = [k for k, l in enumerate(lines)
                    if l.startswith(f"| {e['row']} |") or l.startswith(f"| **{e['row']}** |")]
            if len(hits) != 1:
                raise ValueError(f"edit {i}: row {e['row']!r} found {len(hits)}x, expected 1")
            lines[hits[0]] = norm(e["new"]).rstrip(nl)
            text = nl.join(lines)

        elif "after" in e or "before" in e:
            # Insert new lines after / before the one line containing the anchor text
            # TODO: an edit with both `after` and `before` silently uses `after`; reject it as ambiguous
            key = e.get("after") or e.get("before")
            lines = text.split(nl)
            hits = [k for k, l in enumerate(lines) if key in l]
            if len(hits) != 1:
                raise ValueError(f"edit {i}: anchor {key!r} found {len(hits)}x, expected 1")
            k = hits[0] + (1 if "after" in e else 0)
            lines[k:k] = norm(e["text"]).rstrip(nl).split(nl)
            text = nl.join(lines)

        else:
            raise ValueError(f"edit {i}: needs old/new, row/new, after/text or before/text")
    return text


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-4
# -----------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("spec")
    ap.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")
    a = ap.parse_args()

    # Step 1: spec, and the doc it names
    spec_path = pathlib.Path(a.spec)
    spec = tomllib.loads(spec_path.read_text(encoding="utf-8"))
    path = pathlib.Path(spec["file"])
    if not path.is_absolute():
        path = (spec_path.parent / path) if (spec_path.parent / path).exists() else pathlib.Path.cwd() / path

    # Step 2: read as bytes (so Python doesn't convert CRLF) and detect the line ending
    raw = path.read_bytes().decode("utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"

    # Step 3: all edits or none
    try:
        new = apply(raw, spec.get("edit", []), nl)
    except ValueError as e:
        sys.exit(f"{path.name}: {e} (nothing written)")

    # Step 4: show or write
    diff = list(difflib.unified_diff(raw.splitlines(), new.splitlines(), path.name, path.name, lineterm="", n=0))
    if a.dry_run:
        print("\n".join(diff) or "no change")
        return
    path.write_bytes(new.encode("utf-8"))
    # changed lines = diff lines starting with + or -, minus the two file-name header lines (+++ / ---)
    print(f"{path.name}: {len(spec.get('edit', []))} edits applied, {sum(1 for d in diff if d[:1] in '+-' and d[:3] not in ('+++', '---'))} lines changed")


if __name__ == "__main__":
    main()
