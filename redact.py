"""Reversible redaction for publishing a repo whose sources mention private projects.

A private log (TOML, kept OUTSIDE the published repo) lists:
  [names]     original -> codename, applied as literal text everywhere (longest original first). The map must be
              one-to-one and no codename may already appear in the files, so restore is exact.
  [[blocks]]  id, file, reason, original: one exact passage in one file, replaced by "[redacted <id>: <reason>]".
  [check]     forbid = [regex, ...]: must not match anywhere after apply (e.g. "(?i)secretname").

  python tools/redact.py apply   --log <private.toml> [--repo .]   # blocks first, then names; then the forbid check
  python tools/redact.py restore --log <private.toml> [--repo .]   # names back (longest codename first), then blocks
  python tools/redact.py check   --log <private.toml> [--repo .]   # dry run: what apply would change, and any problem
  python tools/redact.py apply   --log <private.toml> --files a.py b.md   # only these files (a port into a tree
                                                                   # that is already redacted)
  python tools/redact.py scan    --log <private.toml> [--repo .]   # forbid check only (run before every push)

Text files only (tracked by git: `git ls-files`); binary files are skipped. Every file keeps its line endings.
Verify a new log with a round trip on a clean tree: apply, restore, `git diff --exit-code` must be empty.
Exit code: 0 = done / clean, 1 = a problem (nothing written).
"""
import argparse, re, subprocess, sys, tomllib
from pathlib import Path


def tracked_text(repo):
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    files = {}
    for rel in out.decode().split("\0"):
        if not rel:
            continue
        p = repo / rel
        if not p.is_file():
            continue   # submodule (gitlink) or deleted in the working tree
        try:
            files[rel] = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            pass   # binary
    return files


def marker(b):
    return f"[redacted {b['id']}: {b['reason']}]"


def load_log(path):
    log = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    names = log.get("names", {})
    if len(set(names.values())) != len(names):
        sys.exit("names: two originals share a codename (restore would be ambiguous)")
    # A codename inside a longer one (Proj / Proj-era) is fine: restore goes longest first. The round-trip
    # test (apply, restore, git diff empty) is the proof for a given log.
    ids = [b["id"] for b in log.get("blocks", [])]
    if len(set(ids)) != len(ids):
        sys.exit("blocks: duplicate id")
    return log


def scan(files, log, problems):
    for rx in log.get("check", {}).get("forbid", []):
        r = re.compile(rx)
        for rel, s in files.items():
            for ln, line in enumerate(s.splitlines(), 1):
                if r.search(line):
                    problems.append(f"forbid {rx!r}: {rel}:{ln}: {line.strip()[:120]}")


def apply(files, log, problems, only=None):
    names = log.get("names", {})
    for code in names.values():
        for rel, s in files.items():
            if only is not None and rel not in only:
                continue
            if code in s:
                problems.append(f"codename {code!r} already in {rel}: pick another")
    for b in log.get("blocks", []):
        if only is not None and b["file"] not in only:
            continue
        s = files.get(b["file"])
        n = 0 if s is None else s.count(b["original"])
        if n != 1:
            problems.append(f"{b['id']}: original found {n} times in {b['file']} (need exactly 1)")
        else:
            files[b["file"]] = s.replace(b["original"], marker(b))
    for b in log.get("blocks", []):
        for o in names:
            if o in marker(b):
                problems.append(f"{b['id']}: reason contains {o!r}")
    for o in sorted(names, key=len, reverse=True):
        for rel in files:
            if only is None or rel in only:
                files[rel] = files[rel].replace(o, names[o])
    scan(files, log, problems)


def restore(files, log, problems):
    names = log.get("names", {})
    back = {v: k for k, v in names.items()}
    for c in sorted(back, key=len, reverse=True):
        for rel in files:
            files[rel] = files[rel].replace(c, back[c])
    for b in log.get("blocks", []):
        s = files.get(b["file"])
        n = 0 if s is None else s.count(marker(b))
        if n != 1:
            problems.append(f"{b['id']}: marker found {n} times in {b['file']} (need exactly 1)")
        else:
            files[b["file"]] = s.replace(marker(b), b["original"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["apply", "restore", "check", "scan"])
    ap.add_argument("--log", required=True, help="private redaction log (TOML), outside the published repo")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--files", nargs="+", help="apply / check: only these repo-relative paths")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    if Path(a.log).resolve().is_relative_to(repo):
        sys.exit("the log is inside the repo: keep it private, outside the published tree")
    log = load_log(a.log)
    before = tracked_text(repo)
    files = dict(before)
    problems = []
    only = None
    if a.files:
        only = {Path(f).as_posix() for f in a.files}
        missing = only - set(files)
        if missing:
            sys.exit(f"not tracked text files: {sorted(missing)} (git add them first)")
    if a.mode == "restore":
        restore(files, log, problems)
    elif a.mode == "scan":
        scan(files, log, problems)
    else:
        apply(files, log, problems, only)
    changed = [rel for rel in files if files[rel] != before[rel]]
    for p in problems:
        print("PROBLEM:", p)
    print(f"{a.mode}: {len(problems)} problems" if a.mode == "scan" else
          f"{a.mode}: {len(changed)} files would change" if a.mode == "check" or problems else
          f"{a.mode}: {len(changed)} files changed")
    if problems:
        sys.exit(1)
    if a.mode not in ("check", "scan"):
        for rel in changed:
            (repo / rel).write_bytes(files[rel].encode("utf-8"))


if __name__ == "__main__":
    main()
