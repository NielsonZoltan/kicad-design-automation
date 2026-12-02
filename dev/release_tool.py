"""Release one tool: bump its version in tools.toml, add a changelog/<tool>.md entry from the commits that touched
<tool>.py since its last tag, commit, and tag <tool>-vX.Y.Z (annotated). --gh also makes the GitHub release.

  python dev/release_tool.py impedance minor            # 0.1.0 -> 0.2.0
  python dev/release_tool.py impedance patch --dry-run  # show the entry, change nothing
  python dev/release_tool.py impedance patch --gh       # + gh release create (after git push --follow-tags)

Refuses on a dirty tree, an unknown tool, or no commits touching the tool since its last tag.
"""
import argparse, datetime, re, subprocess, sys, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*a):
    return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, check=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("tool")
    ap.add_argument("part", choices=["major", "minor", "patch"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--gh", action="store_true", help="push the tag and create the GitHub release")
    a = ap.parse_args()

    man_path = ROOT / "tools.toml"
    man = tomllib.loads(man_path.read_text(encoding="utf-8"))["tools"]
    if a.tool not in man:
        sys.exit(f"unknown tool {a.tool!r} (see tools.toml)")
    if git("status", "--porcelain") and not a.dry_run:
        sys.exit("working tree not clean: commit first")

    old = man[a.tool]["version"]
    x, y, z = map(int, old.split("."))
    new = {"major": f"{x + 1}.0.0", "minor": f"{x}.{y + 1}.0", "patch": f"{x}.{y}.{z + 1}"}[a.part]
    tags = git("tag", "--list", f"{a.tool}-v*", "--sort=-v:refname").splitlines()
    since = tags[0] if tags else None
    rng = [f"{since}..HEAD"] if since else []
    log = git("log", "--no-merges", "--format=%h %s", *rng, "--", f"{a.tool}.py")
    if not log:
        sys.exit(f"no commits touch {a.tool}.py since {since or 'the start'}: nothing to release")

    date = datetime.date.today().isoformat()
    entry = f"## {new} ({date})\n\n" + "\n".join(f"- {l}" for l in log.splitlines()) + "\n\n"
    print(entry)
    if a.dry_run:
        return

    cl = ROOT / "changelog" / f"{a.tool}.md"
    head = f"# {a.tool} changelog\n\n"
    body = cl.read_text(encoding="utf-8").removeprefix(head) if cl.exists() else ""
    cl.write_text(head + entry + body, encoding="utf-8", newline="\n")

    text = man_path.read_text(encoding="utf-8")
    sec = re.search(rf"(?ms)^\[tools\.{re.escape(a.tool)}\]\n.*?(?=^\[|\Z)", text)
    new_sec = sec.group(0).replace(f'version = "{old}"', f'version = "{new}"', 1)
    if new_sec == sec.group(0):
        sys.exit(f"could not find version = \"{old}\" in [tools.{a.tool}]")
    man_path.write_text(text[:sec.start()] + new_sec + text[sec.end():], encoding="utf-8", newline="\n")

    tag = f"{a.tool}-v{new}"
    git("add", str(cl), str(man_path))
    git("commit", "-q", "-m", f"release({a.tool}): v{new}")
    git("tag", "-a", tag, "-m", f"{a.tool} v{new}\n\n{log}")
    print(f"tagged {tag}")
    if a.gh:
        git("push", "--follow-tags")
        subprocess.run(["gh", "release", "create", tag, "--title", f"{a.tool} v{new}", "--notes", entry],
                       cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
