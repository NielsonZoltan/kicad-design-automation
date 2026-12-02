"""Draft an ELN entry skeleton for one day from the git history (this repo + its submodules).

WHAT IT DOES
  Collects every commit made on the given date (local time) in the repo and, by default, its submodules, and prints a
  Markdown ELN skeleton following the ELN README template: "What was done" (one numbered line per commit, by time
  across repos; the engineer's checkpoint commits marked as hand edits), decision IDs mentioned that day (MN-12, MS-08, O-05,
  ...), the commit bodies that look like measurements (DRC / ERC / netlist / proximity / ...) under "Measured
  (from commit messages, check before keeping)", and the "Commits" list. It is a skeleton: a person (or Claude, with
  the conversation) writes the prose, moves facts to Measured vs Suggested, fills Next, and reviews it.

HOW TO RUN (repo root, any Python 3)
  python tools/eln_from_git.py 2026-12-01                      # print to stdout
  python tools/eln_from_git.py 2026-12-01 --board "Board-M-STM32N6" --topic "rev 1 layout" -o hardware/series-m/docs/ELN
  python tools/eln_from_git.py --list 2026-11-20               # commit counts per day since that date
  Options: --no-submodules, --author NAME (filter), -o DIR (writes "<date> - <board> <topic>.md", never overwrites)

PSEUDOCODE
  1. repos = this repo + each submodule path from `git submodule status` (unless --no-submodules).
  2. For each: git log --since "<date> 00:00" --until "<date> 23:59:59" --reverse, subject + body + short hash.
  3. Sort all by time. Classify: subject containing "checkpoint" -> hand edit; regex IDs ([A-Z]{1,3}-\\d+[a-z]?).
  4. Body lines matching CHECK_RX -> Measured candidates. Fill the template; print or write.
# AGENT: CHECK_RX and the checkpoint rule follow this team's commit style (see each repo's CLAUDE.md).
"""
import argparse, collections, re, subprocess, sys
from pathlib import Path

CHECK_RX = re.compile(r"\b(DRC|ERC|netlist|proximity|ref_check|islands?|layout_score|score|current|design_rules|"
                      r"Track R|IR drop|Tested|Regression|measured)\b", re.I)
ID_RX = re.compile(r"\b(?:MN|MS|MC|MT|O|CR|P)-\d+[a-z]?\b")
SEP = "\x1e"


def git(repo, *a):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


def repos(root, subs):
    out = [("", root)]
    if subs:
        for l in git(root, "submodule", "status").splitlines():
            p = l.split()[1]
            out.append((p, root / p))
    return out


def commits(repo, date, author):
    a = ["log", "--since", f"{date} 00:00", "--until", f"{date} 23:59:59", "--reverse", f"--format=%h%x1f%ad%x1f%s%x1f%b{SEP}",
         "--date=format:%H:%M"]
    if author:
        a.append(f"--author={author}")
    res = []
    for rec in git(repo, *a).split(SEP):
        rec = rec.strip()
        if rec:
            h, t, s, b = (rec.split("\x1f") + [""] * 4)[:4]
            b = "\n".join(l for l in b.splitlines() if not l.startswith("Co-Authored-By"))
            res.append((h, t, s, b.strip()))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("date", help="YYYY-MM-DD (with --list: start date)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--board", default="<Board>")
    ap.add_argument("--topic", default="<topic>")
    ap.add_argument("--author")
    ap.add_argument("--no-submodules", action="store_true")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip() or ".")
    if a.list:
        c = collections.Counter(git(root, "log", f"--since={a.date}", "--format=%ad", "--date=short").split())
        for d in sorted(c):
            print(d, c[d])
        return
    rows, ids, meas, hashes = [], set(), [], []
    allc = sorted(((t, name, h, s, b) for name, repo in repos(root, not a.no_submodules)
                   for h, t, s, b in commits(repo, a.date, a.author)), key=lambda c: c[0])
    for t, name, h, s, b in allc:
            tag = f"{name}@" if name else ""
            hand = "checkpoint" in s.lower()
            rows.append(f"{t} {'**Hand edit:** ' if hand else ''}{s} (`{tag}{h}`)")
            ids.update(ID_RX.findall(s + " " + b))
            meas += [f"- {l.strip()} (`{tag}{h}`)" for l in b.splitlines() if CHECK_RX.search(l)]
            hashes.append(f"`{tag}{h}` {s}")
    if not rows:
        sys.exit(f"no commits on {a.date}")
    md = [f"# ELN {a.date}: {a.board}, {a.topic}", "",
          "**Author:** <Name> (drafted with Claude Code from the git history)", "**Reviewed:** (draft)",
          f"**Board:** {a.board}", "**Goal:** <what the day set out to finish>", "",
          "## What was done", *[f"{i}. {r}" for i, r in enumerate(rows, 1)], "",
          "## Decisions touched", ", ".join(sorted(ids)) or "-", "",
          "## Measured (from commit messages: check, then move into the table)",
          "| Test | Setting | Expected | Measured | Result |", "|---|---|---|---|---|", "", *(meas or ["-"]), "",
          "## Problems and how they were resolved", "-", "", "## Suggested (name, not verified)", "-", "",
          "## Next", "1.", "", "## Commits", *hashes, ""]
    text = "\n".join(md)
    if a.out:
        p = Path(a.out) / f"{a.date} - {a.board} {a.topic}.md"
        if p.exists():
            sys.exit(f"{p} exists: not overwriting")
        p.write_text(text, encoding="utf-8", newline="\n")
        print("wrote", p)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
