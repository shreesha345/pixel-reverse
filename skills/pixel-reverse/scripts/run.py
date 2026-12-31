"""One command: give it a video link or file, get a checked, editable timeline.

  python run.py "https://example.com/video.mp4"
  python run.py my-video.mp4 -o reversed/my-video

The first run sets everything up in a private folder (~/.cache/pixel-reverse).
Nothing is installed system-wide. This file itself needs only plain Python.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REQS = [HERE.parent / "requirements.txt", HERE.parent / "requirements-nodeps.txt"]
CACHE = Path(os.environ.get("PIXEL_REVERSE_HOME", Path.home() / ".cache" / "pixel-reverse"))


# ---------- setup (plain Python only) ----------

def env_python():
    """Path to the private Python, creating it on first use or when requirements change."""
    tag = hashlib.sha256(b"".join(r.read_bytes().replace(b"\r\n", b"\n") for r in REQS)).hexdigest()[:12]
    env = CACHE / f"env-{tag}"
    py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ready = env / ".ready"
    if ready.exists() and py.exists():
        return py
    print("First run: setting up (about a minute, one time only)...", file=sys.stderr, flush=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    if uv:
        make = [uv, "venv", "-q", "--clear", "--python", "3.12", str(env)]
        pip = [uv, "pip", "install", "-q", "-p", str(py)]
    elif (3, 10) <= sys.version_info[:2] <= (3, 12):
        make = [sys.executable, "-m", "venv", "--clear", str(env)]
        pip = [str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    else:
        sys.exit("Setup needs either uv (https://docs.astral.sh/uv/) or Python 3.10 to 3.12. "
                 f"This is Python {sys.version.split()[0]}.")
    for cmd in (make, [*pip, "-r", str(REQS[0])], [*pip, "--no-deps", "-r", str(REQS[1])]):
        if subprocess.call(cmd):
            sys.exit("Setup failed: " + " ".join(cmd))
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        if subprocess.call([*pip, "static-ffmpeg==2.13"]):
            sys.exit("Setup failed: could not get ffmpeg. Install it yourself and run this again.")
    ready.touch()
    return py


def ensure_ffmpeg():
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    try:
        from static_ffmpeg import run as fetch
    except ImportError:
        if subprocess.call([shutil.which("uv") or sys.executable, *([] if shutil.which("uv") else ["-m"]), "pip",
                            "install", "-q", *(["-p", sys.executable] if shutil.which("uv") else []), "static-ffmpeg==2.13"]):
            sys.exit("ffmpeg is missing and could not be fetched. Install ffmpeg and run this again.")
        from static_ffmpeg import run as fetch
    print("Fetching a private copy of ffmpeg...", file=sys.stderr, flush=True)
    with contextlib.redirect_stdout(sys.stderr):
        ffmpeg, _ = fetch.get_or_fetch_platform_executables_else_raise()
    os.environ["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + os.environ["PATH"]


HF_SKILLS = ["hyperframes", "hyperframes-cli", "hyperframes-registry", "media-use"]


def hyperframes_skills():
    """Install the official, free HyperFrames skills (Apache-2.0) if this computer does not have them."""
    homes = [HERE.parent.parent, Path.home() / ".claude/skills", Path.home() / ".agents/skills"]
    if any((h / "hyperframes" / "SKILL.md").is_file() for h in homes):
        print("HyperFrames skills: already installed.")
        return
    npx = shutil.which("npx")
    if not npx:
        print("HyperFrames skills: skipped, because Node.js 22.19 or later is not installed. Everything else works without them.")
        return
    print("Installing the official HyperFrames skills from github.com/heygen-com/hyperframes...", flush=True)
    if subprocess.call([npx, "-y", "skills", "add", "heygen-com/hyperframes", "--skill", *HF_SKILLS, "-g", "-y"],
                       stdin=subprocess.DEVNULL):
        print("HyperFrames skills: could not install. Try: npx skills add heygen-com/hyperframes")


# ---------- get the video ready ----------

def download(url, folder):
    print("Downloading...", flush=True)
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--restrict-filenames", "-q", "--no-warnings",
           # H.264 first: editors often cannot open the VP9 and AV1 versions sites prefer.
           "-f", "bv*[vcodec^=avc1]+ba[ext=m4a]/b[vcodec^=avc1]/bv*+ba/b", "--merge-output-format", "mp4/mkv",
           "-o", str(folder / "%(title).60s.%(ext)s")]
    node = shutil.which("node")
    if node:
        cmd += ["--js-runtimes", f"node:{node}"]
    if subprocess.call([*cmd, "--", url]):
        sys.exit("Could not download that link. If it is private or needs a login, download the file yourself "
                 "and give me the file.")
    files = [f for f in folder.iterdir() if f.is_file()]
    if len(files) != 1:
        sys.exit(f"Expected one downloaded video, got {len(files)}.")
    return files[0]


STANDARD_FPS = ["24000/1001", "24", "25", "30000/1001", "30", "50", "60000/1001", "60"]


def prepare(video, folder):
    """Convert only what editors cannot handle. Returns (video to use, reasons it was converted)."""
    import media
    from fractions import Fraction
    info = media.probe(video)
    if info["transfer"] in ("smpte2084", "arib-std-b67"):
        sys.exit("This is an HDR video, which is not supported yet.")
    why, fps = [], info["fps"]
    avg = info["avg_fps"] or fps
    if abs(avg / fps - 1) > .001:
        fps = min((Fraction(f) for f in STANDARD_FPS), key=lambda f: abs(f - avg))
        why.append(f"its frame rate varied (now a steady {float(fps):.2f} fps)")
    if info["codec"] not in ("h264", "hevc", "prores", "mpeg4") or video.suffix.lower() not in (".mp4", ".mov", ".m4v"):
        why.append(f"editors often cannot open {info['codec']} in {video.suffix or 'this file type'}")
    if not why:
        return video, why
    print("Converting to steady H.264...", flush=True)
    out = folder / "converted" / f"{video.stem}.mp4"
    out.parent.mkdir()
    media.run(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2", *media.fps_mode("cfr"), "-r", str(fps),
               "-c:v", "libx264", "-crf", "12", "-preset", "medium", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "256k", str(out)])
    return out, why


def free_folder(base):
    n, folder = 2, base
    while folder.exists():
        folder, n = base.with_name(f"{base.name}-{n}"), n + 1
    return folder


def evals():
    """Run the eval suites side by side in a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="pixel-reverse-evals-", ignore_cleanup_errors=True) as tmp:
        env = {**os.environ, "PIXEL_REVERSE_EVALS": tmp}
        tests = [HERE.parent / "evals/test_reverse.py", HERE.parent / "evals/test_checks.py", HERE.parent / "evals/test_chainguard.py"]
        hosted = HERE.parents[2] / "hosting/test_app.py"  # only in the full repository
        tests += [hosted] if hosted.is_file() else []
        suites = [subprocess.Popen([sys.executable, str(f)], env=env, text=True, encoding="utf-8",
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                  for f in tests]
        with ThreadPoolExecutor() as pool:
            for text in pool.map(lambda p: p.communicate()[0], suites):
                print(text)
        failed = sum(p.returncode != 0 for p in suites)
    print("EVALS FAILED" if failed else "ALL EVALS PASSED")
    return 1 if failed else 0


def score_pair(original, rebuilt, out):
    """Score a rebuilt video, and with `out` keep both videos in a folder that the checks can score again."""
    import checks
    import score
    for f in (original, rebuilt):
        if not f.is_file():
            sys.exit(f"No such file: {f}")
    if out and out.exists():
        sys.exit(f"{out} already exists. Choose a new folder.")
    try:
        result, worst = score.compare(original, rebuilt)
    except (ValueError, RuntimeError) as e:
        sys.exit(f"Failed: {e}")
    if worst:
        CACHE.mkdir(parents=True, exist_ok=True)
        picture = CACHE / "worst-frame.png"
        score.side_by_side(worst, picture)
        result["picture"] = str(picture)  # original, rebuilt, difference
    if out:
        out.mkdir(parents=True)
        names = {"original": f"original{original.suffix.lower()}", "rebuilt": f"rebuilt{rebuilt.suffix.lower()}"}
        shutil.copy(original, out / names["original"])
        shutil.copy(rebuilt, out / names["rebuilt"])
        (out / "rebuild.json").write_text(json.dumps({**names, "original_sha256": checks.sha256(original)}, indent=2), encoding="utf-8")
        result["folder"] = str(out.resolve())
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


def work(a):
    ensure_ffmpeg()
    if a.setup:
        hyperframes_skills()
        print("Ready.")
        return 0
    if a.mcp:
        import mcp_server
        mcp_server.main()
        return 0
    if a.evals:
        return evals()
    if a.chainguard:
        import chainguard
        try:
            verdict = chainguard.judge(a.chainguard)
        except (ValueError, RuntimeError) as e:
            sys.exit(f"Failed: {e}")
        print(json.dumps(verdict, indent=2))
        return 0 if verdict["passed"] else 1
    if a.check:
        import checks
        sys.argv = ["checks.py", a.check]
        return checks.main()
    if a.score:
        return score_pair(*map(Path, a.score), a.out)
    import checks
    import hyperframes
    import reverse
    with tempfile.TemporaryDirectory(prefix="pixel-reverse-") as tmp:
        tmp = Path(tmp)
        if re.match(r"https?://", a.video, re.I):
            (tmp / "download").mkdir()
            video = download(a.video, tmp / "download")
        else:
            video = Path(a.video).expanduser()
            if not video.is_file():
                sys.exit(f"No such file: {video}")
        try:
            video, converted = prepare(video, tmp)
            out = a.out or free_folder(Path("reversed") / (re.sub(r"[^\w-]+", "-", video.stem).strip("-") or "video"))
            print("Finding cuts and text, writing layers...", flush=True)
            reverse.reverse(video, out, a.sample, a.min_score)
            print("Writing the HyperFrames project...", flush=True)
            web = hyperframes.export(out)
            print("Running the strict checks...", flush=True)
            errors = checks.check_project(out)
        except (ValueError, RuntimeError) as e:
            sys.exit(f"Failed: {e}")
    project = json.loads((out / "project.json").read_text(encoding="utf-8"))
    result = {"passed": not errors, "errors": errors, "frames": project["frames"], "shots": len(project["cuts"]),
              "text": [t["text"] for t in project["text"]], "converted": converted, "folder": str(out.resolve()),
              "timeline": str((out / "timeline.xml").resolve()), "hyperframes": str(web.resolve())}
    (out / "report.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", nargs="?", help="video link or file")
    ap.add_argument("-o", "--out", type=Path, help="new folder for the result (default: reversed/<name>)")
    ap.add_argument("--sample", type=float, default=.2, help="seconds between text reads (default 0.2)")
    ap.add_argument("--min-score", type=float, default=.6, help="ignore text read with less confidence")
    ap.add_argument("--setup", action="store_true", help="only set up, do not process a video")
    ap.add_argument("--check", metavar="FOLDER", help="run the strict checks on a project or repo")
    ap.add_argument("--chainguard", metavar="REPO", help="have Chainguard Checks judge a pushed repo on its own machines")
    ap.add_argument("--score", nargs=2, metavar=("ORIGINAL", "REBUILT"), help="score every frame of a video you rebuilt")
    ap.add_argument("--evals", action="store_true", help="run the eval suites that test this tool itself")
    ap.add_argument("--mcp", action="store_true", help="start the MCP server")
    a = ap.parse_args()
    if not (a.video or a.setup or a.check or a.mcp or a.evals or a.score or a.chainguard):
        ap.error("give me a video link or file")
    if os.environ.get("PIXEL_REVERSE_INSIDE") != "1":
        env = {**os.environ, "PIXEL_REVERSE_INSIDE": "1", "PYTHONUTF8": "1"}
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        sys.exit(subprocess.call([str(env_python()), str(Path(__file__).resolve()), *sys.argv[1:]], env=env))
    sys.exit(work(a))


if __name__ == "__main__":
    main()
