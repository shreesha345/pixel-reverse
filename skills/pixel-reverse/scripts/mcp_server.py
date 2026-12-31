"""MCP server: gives an agent the skills, the tools, the strict checks and the evals.

Start it with:  python run.py --mcp
"""
import contextlib
import json
import re
import subprocess
import sys
from pathlib import Path

import anyio
from mcp.server.fastmcp import FastMCP

import chainguard
import checks
import score

server = FastMCP("pixel-reverse", instructions=(
    "Read get_skill('pixel-reverse') first. Reverse a video with reverse_video, then call check_project on the folder it returns. The checks are strict: "
    "the work is done only when passed is true. Fix the project, never the checks or the original video. "
    "When the project is committed and pushed, call chainguard_check: Chainguard's own machines give the final verdict, and only that counts as proven."))


def report(folder, only):
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise ValueError(f"not a folder: {folder}")
    with contextlib.redirect_stdout(sys.stderr):  # stdout belongs to the protocol
        projects = checks.find_projects(root)
        scores = {str(p): {} for p in projects}
        found = {p: checks.check_project(p, only, s) for p, s in scores.items()}
    # Asked to check something, found nothing: that is not a pass.
    return {"passed": bool(found) and not any(found.values()), "projects_checked": len(found), "scores": {p: s for p, s in scores.items() if s},
            "checks_run": only or list(checks.CHECKS), "errors": [{"project": p, **e} for p, es in found.items() for e in es],
            **({} if found else {"note": "No reversed video found in that folder."})}


def skills():
    """This skill, plus the official HyperFrames skills installed next to it or in the usual places."""
    mine = Path(__file__).resolve().parent.parent
    found = {"pixel-reverse": mine}
    for home in (mine.parent, Path.home() / ".claude/skills", Path.home() / ".agents/skills"):
        for name in ("hyperframes", "hyperframes-cli", "hyperframes-registry", "media-use"):
            if (home / name / "SKILL.md").is_file():
                found.setdefault(name, home / name)
    return found


@server.tool()
def list_skills() -> dict:
    """List the skills this server can hand over: pixel-reverse and any installed HyperFrames skills."""
    out = {}
    for name, folder in skills().items():
        about = re.search(r"^description:\s*(.+)$", (folder / "SKILL.md").read_text(encoding="utf-8"), re.M)
        out[name] = {"description": about[1] if about else "", "files": sorted(
            f.relative_to(folder).as_posix() for f in folder.rglob("*.md"))}
    return out


@server.tool()
def get_skill(name: str, file: str = "SKILL.md") -> str:
    """Read a skill's instructions, or one of the Markdown files that list_skills shows for it."""
    folder = skills().get(name)
    if folder is None:
        raise ValueError(f"unknown skill {name!r}. Known skills: {', '.join(skills())}")
    path = (folder / file).resolve()
    if path.suffix != ".md" or not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise ValueError(f"{name} has no file {file!r}")
    return path.read_text(encoding="utf-8")


@server.resource("skill://pixel-reverse/SKILL.md", mime_type="text/markdown")
def skill_file() -> str:
    """The pixel-reverse skill."""
    return get_skill("pixel-reverse")


@server.prompt()
def reverse(video: str) -> str:
    """Reverse a video link or file into an editable project."""
    return f"Follow this skill to reverse this video: {video}\n\n{get_skill('pixel-reverse')}"


def run_py(*args):
    return subprocess.run([sys.executable, str(Path(__file__).with_name("run.py")), *args], capture_output=True, text=True,
                          encoding="utf-8", stdin=subprocess.DEVNULL)


@server.tool()
async def reverse_video(video: str, out: str = "") -> dict:
    """Turn a video link or file into an editable timeline and a HyperFrames project. Can take minutes.

    Only use videos the person made or has the right to edit. `out` is an optional new folder."""
    if video.startswith("-") or out.startswith("-"):
        raise ValueError("video and out must not start with '-'")
    p = await anyio.to_thread.run_sync(lambda: run_py(video, *(["-o", out] if out else [])))
    start = p.stdout.find("\n{")
    if start < 0:
        raise RuntimeError((p.stderr or p.stdout)[-1500:])
    return json.loads(p.stdout[start:])


@server.tool()
async def check_project(folder: str) -> dict:
    """Run every strict check on a reversed video, or on all of them in a repo. Same checks as on the pull request."""
    return await anyio.to_thread.run_sync(report, folder, None)


@server.tool()
async def run_check(folder: str, check: str) -> dict:
    """Run one check: original, pixel-match, clean-edit, hyperframes, safe or score. Finish with check_project."""
    if check not in checks.CHECKS:
        raise ValueError(f"unknown check {check!r}. Known checks: {', '.join(checks.CHECKS)}")
    return await anyio.to_thread.run_sync(report, folder, [check])


@server.tool()
async def score_video(original: str, rebuilt: str, out: str = "") -> dict:
    """Score a video you rebuilt with any tool against the original, 0 to 100 for every frame. Done only when passed is true.

    Every single frame must reach the pass mark. `out` is an optional new folder that Chainguard Checks can score again on the pull request."""
    if original.startswith("-") or rebuilt.startswith("-") or out.startswith("-"):
        raise ValueError("paths must not start with '-'")
    p = await anyio.to_thread.run_sync(lambda: run_py("--score", original, rebuilt, *(["-o", out] if out else [])))
    if not p.stdout.startswith("{"):
        raise RuntimeError((p.stderr or p.stdout)[-1500:])
    return json.loads(p.stdout)


@server.tool()
async def chainguard_check(repo: str, check: str = "reversed-videos") -> dict:
    """The final verdict: Chainguard Checks compares every frame on its own machines, which nobody here can change. Takes a minute or more.

    `repo` is a git repository with a .chainguard folder, committed and pushed to GitHub. Never commit or push without asking the person.
    It runs on the person's own Chainguard account."""
    return await anyio.to_thread.run_sync(chainguard.judge, repo, check)


@server.tool()
async def run_evals() -> dict:
    """Test the tool itself: known-good videos must pass and every kind of broken project must be caught. Takes a few minutes."""
    p = await anyio.to_thread.run_sync(lambda: run_py("--evals"))
    return {"passed": p.returncode == 0, "ran": [int(n) for n in re.findall(r"Ran (\d+) tests", p.stdout)],
            "failures": re.findall(r"^(?:FAIL|ERROR): .+$", p.stdout, re.M), **({} if p.returncode == 0 else {"log": p.stdout[-3000:]})}


@server.tool()
def explain_errors() -> dict:
    """List the checks and what every error code means and how to fix it."""
    return {"checks": {n: f.__doc__ for n, f in checks.CHECKS.items()},
            "errors": {c: {"problem": p, "help": h} for c, (p, h) in checks.CODES.items()}, "pass_mark": score.PASS_MARK}


def main():
    server.run()
