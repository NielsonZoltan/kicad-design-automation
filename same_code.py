"""Prove a readability-only edit changed no behaviour.

WHAT IT DOES
  Compares each file at a git revision with the working copy as Python ASTs (the parsed code), with docstrings
  dropped; comments never reach the AST. Adding comments, docstrings or splitting `a; b` onto two lines -> SAME.
  Any change to logic, names, strings or order -> DIFFERENT. A file that doesn't exist at <rev> -> DIFFERENT.

HOW TO RUN
  python tools/same_code.py <repo dir> <rev> <file relative to repo> [...more files]
  e.g. python tools/same_code.py . HEAD tools/place.py tools/fanout.py
  Prints SAME / DIFFERENT per file; exit code 1 if any file differs.

PSEUDOCODE
  for each file:
    old = file text at <rev> (git show), new = working copy
    parse both; strip the docstring from the module and from every function / class body
    SAME if the two AST dumps (no line numbers) are equal

Copied from Series-Infra tools/same_code.py (7e154ee) and generalized for the template (2026-11-24).
"""
import ast, subprocess, sys
from pathlib import Path


def norm(src):
    """AST dump without docstrings or position info."""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
            node.body = body[1:] or [ast.Pass()]      # a docstring-only body becomes `pass`
    return ast.dump(tree, annotate_fields=False, include_attributes=False)


def main():
    repo, rev, files = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
    bad = 0
    for f in files:
        old = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{f}"], capture_output=True, text=True, encoding="utf-8").stdout
        new = (repo / f).read_text(encoding="utf-8")
        try:
            same = bool(old) and norm(old) == norm(new)
        except SyntaxError as e:
            same = False
            print(f"SYNTAX ERROR {f}: {e}")
        print(("SAME      " if same else "DIFFERENT ") + f)
        bad += not same
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
