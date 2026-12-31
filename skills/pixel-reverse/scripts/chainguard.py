"""Ask Chainguard Checks to judge a repository now, on its own machines, without a pull request.

It uses the person's own Chainguard account, through the chainctl command they signed in to.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ERROR = re.compile(r"^error\[(E\d{4})\]: (.+)\n  --> (.+)\n   \|  (.+)\n   = help: (.+)$", re.M)
SCORE = re.compile(r"^(.+): (\d+) frames compared, lowest score ([\d.]+) \(frame (\d+)\), average ([\d.]+)$", re.M)


def chainctl():
    found = os.environ.get("CHAINCTL") or shutil.which("chainctl")
    for f in (Path.home() / "chainctl.exe", Path.home() / "chainctl"):
        found = found or (str(f) if f.is_file() else None)
    if not found:
        raise ValueError("chainctl is not installed. See https://edu.chainguard.dev/chainguard/chainctl-usage/how-to-install-chainctl/")
    return found


def run(*cmd, cwd=None, timeout=60):
    try:
        return subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{Path(cmd[0]).name} took too long, so nothing was decided.") from e


def ready(repo):
    """Chainguard reads the commit from GitHub, so anything not committed and pushed would be left out without a word."""
    def git(*args):
        return run("git", *args, cwd=repo)
    if git("rev-parse", "--git-dir").returncode:
        raise ValueError(f"{repo} is not a git repository.")
    top = Path(git("rev-parse", "--show-toplevel").stdout.strip())
    if not (top / ".chainguard").is_dir():
        raise ValueError("This repository has no .chainguard folder. Copy template/chainguard from github.com/shreesha345/pixel-reverse into it.")
    if git("status", "--porcelain").stdout.strip():
        raise ValueError("There are changes that are not committed. Chainguard would not see them. Ask the person, then commit and push.")
    if not git("branch", "-r", "--contains", "HEAD").stdout.strip():
        raise ValueError("This commit is not pushed to GitHub yet. Ask the person, then push it.")
    return top


def judge(repo, check="reversed-videos"):
    """Run one check on Chainguard's machines and wait for the verdict."""
    if not re.fullmatch(r"[A-Za-z0-9][\w-]*", check):
        raise ValueError(f"{check!r} is not a check name.")
    top, ctl = ready(Path(repo).expanduser()), chainctl()
    if run(ctl, "auth", "status").returncode:
        raise ValueError("chainctl is not signed in. The person has to run: chainctl auth login")
    p = run(ctl, "checks", "run", ".", "--check", check, "--watch", "--output", "json", cwd=top, timeout=1800)
    try:
        said = json.loads(p.stdout)
        name, outcome, ran = said["run"], said["outcome"], [c for c in said["checks"] if c["check"] == check]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"Chainguard gave no verdict: {p.stderr.strip()[-800:]}") from e
    log = run(ctl, "checks", "logs", name, "--check", check, "--tail", "400", cwd=top).stdout.replace("\r\n", "\n")
    scores = [{"video": v, "frames": int(n), "score": float(low), "lowest_frame": int(at), "average": float(mean)} for v, n, low, at, mean in SCORE.findall(log)]
    errors = [dict(zip(("code", "problem", "file", "detail", "help"), e)) for e in ERROR.findall(log)]
    empty = "No reversed videos here" in log
    passed = p.returncode == 0 and outcome == "PASSED" and bool(ran) and all(c["outcome"] == "PASSED" for c in ran) and not errors and not empty
    note = "There is no reversed or rebuilt video in this commit, so nothing was proven." if empty else \
        None if passed or errors else "It failed without one of our error codes. The end of the log: " + log[-1500:]
    return {"passed": passed, "judge": "Chainguard Checks", "check": check, "commit": said.get("revision"), "scores": scores, "errors": errors,
            "run": name, **({"note": note} if note else {})}
