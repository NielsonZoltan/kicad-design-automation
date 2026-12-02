"""redact.py round trip on a throwaway git repo: apply hides names + a block, restore gives the bytes back,
and the safety checks refuse a codename that already exists and a log inside the repo. Exit 0 = pass."""
import subprocess, sys, tempfile
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "redact.py"


def run(*a, cwd):
    return subprocess.run([sys.executable, str(TOOL), *a], cwd=cwd, capture_output=True, text=True)


with tempfile.TemporaryDirectory() as d:
    d = Path(d); repo = d / "repo"; repo.mkdir()
    a = "Built on Acme-Board-7 (Acme rules).\r\nSecret detail: 42 pins on the edge.\r\n"
    b = "tool from Acme-Infra abc123\n"
    (repo / "a.md").write_bytes(a.encode()); (repo / "b.py").write_bytes(b.encode())
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    log = d / "log.toml"
    log.write_text('[names]\n"Acme-Infra" = "Series-Infra"\n"Acme-" = "Proj-"\n"Acme" = "Series"\n\n'
                   '[check]\nforbid = ["(?i)acme"]\n\n[[blocks]]\nid = "R-01"\nfile = "a.md"\nreason = "product detail"\n'
                   "original = '''Secret detail: 42 pins on the edge.'''\n", encoding="utf-8")
    r = run("apply", "--log", str(log), cwd=repo); assert r.returncode == 0, r.stdout + r.stderr
    red = (repo / "a.md").read_bytes().decode()
    assert "acme" not in red.lower() and "[redacted R-01: product detail]" in red and "\r\n" in red, red
    assert (repo / "b.py").read_text() == "tool from Series-Infra abc123\n"
    r = run("restore", "--log", str(log), cwd=repo); assert r.returncode == 0, r.stdout + r.stderr
    assert (repo / "a.md").read_bytes().decode() == a and (repo / "b.py").read_bytes().decode() == b
    (repo / "c.md").write_text("Proj- already used\n"); subprocess.run(["git", "add", "c.md"], cwd=repo, check=True)
    assert run("apply", "--log", str(log), cwd=repo).returncode == 1          # codename already present
    (repo / "c.md").write_text("fine\n")
    r = run("apply", "--log", str(log), cwd=repo); assert r.returncode == 0, r.stdout   # redacted tree again
    (repo / "d.md").write_text("ported from Acme-Board-7\n"); subprocess.run(["git", "add", "d.md"], cwd=repo, check=True)
    assert run("scan", "--log", str(log), cwd=repo).returncode == 1            # scan catches the new file
    r = run("apply", "--log", str(log), "--files", "d.md", cwd=repo); assert r.returncode == 0, r.stdout
    assert (repo / "d.md").read_text() == "ported from Proj-Board-7\n"
    assert run("scan", "--log", str(log), cwd=repo).returncode == 0
    inside = repo / "log.toml"; inside.write_text(log.read_text())
    assert run("check", "--log", str(inside), cwd=repo).returncode != 0         # log inside the repo
print("redact round trip: pass")
