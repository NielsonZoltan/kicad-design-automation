"""What changed in the project template since this project was made from it, and take what you want.

A project made with GitHub's "Use this template" is a copy: later fixes to the template (a new LEARNINGS lesson, a
CHECKLIST item, a fab profile) don't reach it. This fetches the template into refs/template/main of the project's own
repo and compares it with the template commit the project started from (recorded in template.toml).

  python tools/template_diff.py init                  # find the start commit (template tree == this repo's first
                                                      # commit's tree), write template.toml; commit that file
  python tools/template_diff.py init --commit <sha>   # a project not made by "Use this template": name it
  python tools/template_diff.py                       # template commits since the start, each changed file marked
                                                      #   take  = you haven't changed it: safe to copy as is
                                                      #   merge = you changed it too: see --show
                                                      #   new / deleted = added / removed in the template
  python tools/template_diff.py --show FILE           # the template's diff for FILE since the start
  python tools/template_diff.py --take                # copy every "take" and "new" file (never touches a "merge")
  python tools/template_diff.py --done                # after merging: move the start to the template's current commit

template.toml:  url = "<template repo>"   commit = "<template sha the project matches>"
The tools/ submodule is left out: bump it with git as usual. Exit code 0 = up to date or done, 1 = changes pending.
"""
import argparse, os, subprocess, sys, tomllib
from pathlib import Path

DEFAULT_URL = "https://github.com/NielsonZoltan/ai-hardware-design-template"
REF = "refs/template/main"
SKIP = {"tools", "template.toml"}


def git(*a, check=True):
    r = subprocess.run(["git", *a], capture_output=True, text=True)
    if check and r.returncode:
        sys.exit(f"git {' '.join(a)}: {r.stderr.strip()}")
    return r.stdout.strip()


def fetch(url):
    git("fetch", "-q", "--no-tags", url, f"+refs/heads/main:{REF}")


def blob(rev, path):
    return git("rev-parse", "-q", "--verify", f"{rev}:{path}", check=False) or None


def write_cfg(path, url, commit):
    path.write_text(f'url = "{url}"\ncommit = "{commit}"\n', encoding="utf-8", newline="\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", nargs="?", choices=["init"])
    ap.add_argument("--url", default=None, help=f"template repo (default {DEFAULT_URL})")
    ap.add_argument("--commit", help="init: the template commit this project started from")
    ap.add_argument("--show", metavar="FILE")
    ap.add_argument("--take", action="store_true")
    ap.add_argument("--done", action="store_true")
    a = ap.parse_args()
    root = Path(git("rev-parse", "--show-toplevel"))
    cfg_path = root / "template.toml"
    os.chdir(root)

    if a.mode == "init":
        url = a.url or DEFAULT_URL
        fetch(url)
        commit = a.commit
        if not commit:
            first = git("rev-list", "--max-parents=0", "HEAD").split()[-1]
            tree = git("rev-parse", f"{first}^{{tree}}")
            hits = [l.split()[0] for l in git("log", "--format=%H %T", REF).splitlines() if l.split()[1] == tree]
            if not hits:
                sys.exit("no template commit has this repo's first tree (not made by 'Use this template'?): "
                         "pass --commit <template sha>")
            commit = hits[0]
        commit = git("rev-parse", "--verify", f"{commit}^{{commit}}")
        write_cfg(cfg_path, url, commit)
        print(f"template.toml: {url} @ {commit[:7]} (commit this file)")
        return

    if not cfg_path.exists():
        sys.exit("no template.toml: run `python tools/template_diff.py init` first")
    cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    url = a.url or cfg["url"]
    base = cfg["commit"]
    fetch(url)
    head = git("rev-parse", REF)

    if a.show:
        print(git("diff", base, REF, "--", a.show) or f"{a.show}: no template change since {base[:7]}")
        return
    if a.done:
        write_cfg(cfg_path, cfg["url"], head)
        print(f"template.toml: start moved {base[:7]} -> {head[:7]} (commit this file)")
        return

    log = git("log", "--format=%h %ad %s", "--date=short", f"{base}..{REF}")
    if not log:
        print(f"up to date with the template ({head[:7]})")
        return
    print(f"template commits since {base[:7]}:\n" + "\n".join("  " + l for l in log.splitlines()) + "\n")
    rows = []
    for line in git("diff", "--name-status", "--no-renames", base, REF).splitlines():
        st, path = line.split("\t", 1)
        if path.split("/")[0] in SKIP:
            continue
        b, t, mine = blob(base, path), blob(REF, path), blob("HEAD", path)
        if st == "D":
            kind = "deleted" if mine else "deleted (gone here too)"
        elif b is None:
            kind = "new" if mine is None else ("same" if mine == t else "merge")
        else:
            kind = "same" if mine == t else ("take" if mine == b else "merge")
        rows.append((kind, path))
    for kind, path in rows:
        print(f"  {kind:8} {path}")
    if a.take:
        took = [p for k, p in rows if k in ("take", "new")]
        for p in took:
            git("checkout", REF, "--", p)
        print(f"\ntook {len(took)} files (staged). Merge the rest by hand (--show FILE), then --done.")
        return
    pending = [r for r in rows if r[0] not in ("same", "deleted (gone here too)")]
    print("\n--take copies the take/new files; --show FILE for a merge; --done when finished.")
    sys.exit(1 if pending else 0)


if __name__ == "__main__":
    main()
