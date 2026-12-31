"""Strict checks for reversed videos. Deny by default, like a compiler.

  python checks.py <project or repo folder> [--only pixel-match]

Every finding is an error; there are no warnings. Anything unknown, missing or
impossible to check fails. The same code runs in the MCP server and in
Chainguard Checks, so a local pass means the same thing as a pass on the PR.
"""
import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from html.parser import HTMLParser
from pathlib import Path

import numpy as np

import media
import score
import timeline
import verify

CODES = {
    "E0001": ("project.json is missing, malformed, or has missing or unknown fields", "Do not edit project.json by hand. Reverse the video again into a new folder."),
    "E0002": ("a file the project needs is missing", "Restore the file, or reverse the video again."),
    "E0003": ("a path points outside the project", "Keep every file inside the project folder."),
    "E0004": ("the original video is not the one that was reversed", "Put the original back. Never change the original to make a check pass."),
    "E0101": ("the timeline cannot be played", "Reverse the video again, and make edits in a copy of timeline.xml."),
    "E0102": ("pixels differ from the original", "Look at the first bad frame. A layer is missing, moved, disabled or changed."),
    "E0103": ("size, frame rate or length differs from the original", "Match the original exactly, with NTSC rates kept as fractions."),
    "E0104": ("the sound is missing, extra, out of sync or changed", "Use the original audio, from frame 0 to the end."),
    "E0201": ("text can still be read after its layer is hidden", "Reverse again with a smaller --sample or a lower --min-score."),
    "E0202": ("a text layer is empty, or is really a slab of footage", "Reverse again. A text layer must hold letters on transparency."),
    "E0203": ("the timeline's text layers and project.json disagree", "Every text needs exactly one TEXT and one CLEAN clip with the same timing."),
    "E0301": ("the HyperFrames page does not match project.json", "Every shot and text must appear once, with the same words and timing."),
    "E0302": ("the HyperFrames clean video does not match the clean layers", "Export the HyperFrames project again."),
    "E0401": ("the project loads something from an unapproved address", "Save the file inside the project and use a relative path."),
    "E0402": ("the project contains what looks like a secret", "Remove it, then revoke it: it may already be public."),
    "E0403": ("the project contains a file that does not belong", "Remove it, or keep it outside the project folder."),
    "E0501": ("a frame of the rebuilt video does not look enough like the original", "Look at the frames named here. Fix the rebuild, never the pass mark or the original."),
    "E0502": ("the rebuilt video is a copy of the original", "Render the rebuilt video from your own project."),
    "E0900": ("a check could not finish, which counts as a failure", "Fix the cause shown. A check that did not run is never a pass."),
}
FIELDS = {"source": str, "source_sha256": str, "width": int, "height": int, "fps": str, "frames": int, "cuts": list, "text": list}
TEXT_FIELDS = {"text": str, "start": int, "end": int, "box": list, "rgb": list, "lane": int, "weight": int, "ink": list, "path": list, "layer": str, "clean": str}
REBUILD_FIELDS = {"original": str, "rebuilt": str, "original_sha256": str}
GSAP = "https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"
MAX_CLEAN_ERROR = 3.0  # mean channel error, out of 255, that H.264 may add to clean.mp4
SECRETS = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_\w{40,}"
                     r"|\bsk-[A-Za-z0-9_-]{20,}|\bAIza[\w-]{35}|\bxox[abprs]-[\w-]{10,}"
                     r"|(?i:api[_-]?key|secret|passwd|password|token)[\"']?\s*[:=]\s*[\"'][^\"'\s]{8,}")


class Bad(Exception):
    def __init__(self, code, message, file="project.json"):
        super().__init__(message)
        self.code, self.file = code, file


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(f.read()).hexdigest()


def inside(root, rel):
    if not isinstance(rel, str) or Path(rel).is_absolute() or not (root / rel).resolve().is_relative_to(root.resolve()):
        raise Bad("E0003", f"{rel!r} is outside the project")
    if not (root / rel).is_file():
        raise Bad("E0002", f"{rel} does not exist", rel)
    return root / rel


def _shape(data, fields, where):
    if not isinstance(data, dict):
        raise Bad("E0001", f"{where} is not an object")
    if data.keys() != fields.keys():
        raise Bad("E0001", f"{where}: missing {sorted(fields.keys() - data.keys())}, unknown {sorted(data.keys() - fields.keys())}")
    for k, kind in fields.items():
        if type(data[k]) is not kind:
            raise Bad("E0001", f"{where}.{k} must be {kind.__name__}, got {type(data[k]).__name__}")


def _path_ok(path):
    """Keyframes [frame, x, y] or [frame, x, y, size], in order, all of one kind, with a believable size."""
    if not all(isinstance(k, list) and len(k) == len(path[0]) in (3, 4) and all(type(v) in (int, float) for v in k) for k in path):
        return False
    return all(a[0] < b[0] for a, b in zip(path, path[1:])) and all(0 < k[3] < 20 for k in path if len(k) == 4)


def load(root):
    """Read project.json and trust nothing in it."""
    try:
        p = json.loads((root / "project.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Bad("E0001", f"cannot read project.json: {e}") from e
    _shape(p, FIELDS, "project")
    try:
        ok_fps = Fraction(p["fps"]) > 0
    except (ValueError, ZeroDivisionError):
        ok_fps = False
    ends = p["cuts"] + [p["frames"]]
    if not (ok_fps and p["width"] > 0 and p["height"] > 0 and all(type(c) is int for c in ends) and ends[0] == 0
            and all(a < b for a, b in zip(ends, ends[1:]))):
        raise Bad("E0001", "size, fps, frames or cuts make no sense")
    for n, t in enumerate(p["text"]):
        _shape(t, TEXT_FIELDS, f"text[{n}]")
        if not (t["text"].strip() and 0 <= t["start"] < t["end"] <= p["frames"] and t["lane"] >= 0
                and len(t["ink"]) == 4 and len(t["rgb"]) == 3 and t["path"] and _path_ok(t["path"])):
            raise Bad("E0001", f"text[{n}] has impossible values")
        inside(root, t["layer"])
        inside(root, t["clean"])
    inside(root, p["source"])
    for f in ("timeline.xml", "timeline-live-text.xml", "captions.srt", "hyperframes/index.html", "hyperframes/assets/clean.mp4"):
        inside(root, f)
    return p


def not_swapped(root, manifest, key, now, file):
    """On a pull request, the original must be the one the base branch has."""
    base = os.environ.get("CHAINGUARD_BASE_REVISION")
    if base:
        def git(*args):
            return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(root), *args], capture_output=True, stdin=subprocess.DEVNULL)
        if git("cat-file", "-e", f"{base}^{{commit}}").returncode:
            raise Bad("E0900", f"base commit {base} is not available, so the original cannot be compared with it")
        old = git("show", f"{base}:./{manifest}")
        if old.returncode == 0 and json.loads(old.stdout).get(key) != now:
            yield Bad("E0004", "this change replaces the original with a different video", file)


# ---------- the checks: each yields Bad for every problem it finds ----------

def original(root, scores):
    """The original is the video that was reversed, and this change did not swap it."""
    p = load(root)
    if sha256(root / p["source"]) != p["source_sha256"]:
        yield Bad("E0004", "its contents changed after it was reversed", p["source"])
    yield from not_swapped(root, "project.json", "source_sha256", p["source_sha256"], p["source"])


def pixel_match(root, scores):
    """The timeline rebuilds the original: every pixel, frame and sound sample."""
    p = load(root)
    try:
        result = verify.compare(root / p["source"], root / "timeline.xml")
        scores.update(result.get("score", {}))
        tl = timeline.read(root / "timeline.xml")
    except (ValueError, RuntimeError, OSError, AttributeError, KeyError, TypeError, SyntaxError) as e:
        yield Bad("E0101", f"{type(e).__name__}: {e}", "timeline.xml")
        return
    for problem in result["problems"]:
        code, message = problem.split(": ", 1)
        yield Bad(code, message, "timeline.xml")
    clips = sorted((c["name"], c["start"], c["end"], c["file"].name, c["enabled"]) for tr in tl["video"][1:] for c in tr)
    want = sorted((f"{kind}: {t['text']}", t["start"], t["end"], Path(t[key]).name, True)
                  for t in p["text"] for kind, key in (("TEXT", "layer"), ("CLEAN", "clean")))
    if clips != want or [c["start"] for c in tl["video"][0]] != p["cuts"]:
        odd = [c[0] for c in clips if c not in want] + [w[0] for w in want if w not in clips]
        yield Bad("E0203", f"does not line up: {', '.join(odd[:4]) or 'shots'}", "timeline.xml")


def clean_edit(root, scores):
    """Hiding the text really removes it, and the text layers really hold text."""
    p = load(root)

    def layer(t):
        info, most = media.probe(root / t["layer"]), 0
        if info["pix_fmt"] not in ("argb", "rgba", "bgra"):
            return Bad("E0202", f"{t['text']!r} has no transparency", t["layer"])
        x0, y0, x1, y1 = t["ink"]
        keys = [k if len(k) == 4 else [*k, 1] for k in t["path"]]
        for n, f in enumerate(media.load_layer(root / t["layer"], info)):
            solid = int(np.count_nonzero(media.unpack(f, info["width"], info["height"])[..., 3] > 200))
            most = max(most, solid)
            # Text that zooms covers more, but only as much as its size at this frame says.
            size = np.interp(t["start"] + n, [k[0] for k in keys], [k[3] for k in keys])
            area = max(1, (x1 - x0) * (y1 - y0) * size ** 2)
            if solid > 1.1 * area:
                return Bad("E0202", f"{t['text']!r} covers {solid} pixels of a {area:.0f} pixel text area at frame {t['start'] + n}", t["layer"])
        return Bad("E0202", f"{t['text']!r} covers {most} pixels", t["layer"]) if most < 8 else None
    with ThreadPoolExecutor(4) as pool:
        yield from filter(None, pool.map(layer, p["text"]))
    from reverse import Readers
    readers, reads = Readers(), {}
    look = {f for s, e in zip(p["cuts"], p["cuts"][1:] + [p["frames"]]) for f in (s, (s + e) // 2, e - 1)}
    look |= {f for t in p["text"] for f in (t["start"], (t["start"] + t["end"]) // 2, t["end"] - 1)}
    look |= set(range(0, p["frames"], max(1, round(float(Fraction(p["fps"])) / 4))))
    clean = root / "hyperframes/assets/clean.mp4"
    info = media.probe(clean)
    if (info["width"], info["height"], info["fps"]) != (p["width"], p["height"], Fraction(p["fps"])):
        yield Bad("E0302", "wrong size or frame rate", "hyperframes/assets/clean.mp4")
        return
    web, seen, worst, n = media.read_frames(clean, info), {}, (0, 0), 0
    for n, frame in enumerate(verify.composite(timeline.read(root / "timeline.xml"), skip=["TEXT: "]), 1):
        other = next(web, None)
        if other is None:
            break
        worst = max(worst, (float(np.abs(frame.astype(np.int16) - other).mean()), n - 1))
        if n - 1 in look:
            reads[n - 1] = readers.submit(frame, .6)
    for at, job in reads.items():
        for found in job.result():
            seen.setdefault(found["text"], at)
    readers.pool.shutdown()
    if n != p["frames"] or next(web, None) is not None or worst[0] > MAX_CLEAN_ERROR:
        yield Bad("E0302", f"frame count is off, or frame {worst[1]} is {worst[0]:.2f}/255 away (limit {MAX_CLEAN_ERROR})", "hyperframes/assets/clean.mp4")
    for text, frame in seen.items():
        lifted = any(difflib.SequenceMatcher(None, text, t["text"]).ratio() >= .5 for t in p["text"])
        yield Bad("E0201", f"{text!r} is still readable at frame {frame}" + ("" if lifted else " and was never lifted out"), "timeline.xml")


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.words, self.cur = [], {}, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if tag == "span" and "data-var-text" in a:
            self.cur = a["data-var-text"]
            self.words[self.cur] = ""

    def handle_data(self, data):
        if self.cur:
            self.words[self.cur] += data

    def handle_endtag(self, tag):
        if tag == "span":
            self.cur = None


def hyperframes_page(root, scores):
    """The HyperFrames page holds the same shots, words and timing."""
    from hyperframes import seconds
    p, page = load(root), _Page()
    page.feed((root / "hyperframes/index.html").read_text(encoding="utf-8"))
    fps = Fraction(p["fps"])

    def span(s, e):
        return seconds(s, fps), seconds(e - s, fps)
    timed = [(t, a) for t, a in page.tags if "data-start" in a]
    roots = [(a.get("data-width"), a.get("data-height"), a.get("data-fps"), a.get("data-duration")) for _, a in timed if "data-composition-id" in a]
    shots = [(a["data-start"], a.get("data-duration"), a.get("data-media-start"), a.get("src")) for t, a in timed if t == "video"]
    text = [(a["data-start"], a.get("data-duration")) for t, a in timed if "text" in (a.get("class") or "").split()]
    sound = [(a["data-start"], a.get("data-duration"), a.get("src")) for t, a in timed if t == "audio"]
    ends = p["cuts"] + [p["frames"]]
    full = seconds(p["frames"], fps)
    for name, got, want in (
            ("canvas", roots, [(str(p["width"]), str(p["height"]), p["fps"], full)]),
            ("shots", shots, [(*span(s, e), seconds(s, fps), "assets/clean.mp4") for s, e in zip(ends, ends[1:])]),
            ("text timing", text, [span(t["start"], t["end"]) for t in p["text"]]),
            ("words", list(page.words.values()), [t["text"] for t in p["text"]]),
            ("sound", sound, [("0", full, "assets/clean.mp4")] if media.probe(root / p["source"])["audio"] else [])):
        if got != want:
            yield Bad("E0301", f"{name}: expected {want}, found {got}", "hyperframes/index.html")


def safe(root, scores):
    """No secrets, no unapproved addresses, no stray files."""
    p = load(root)
    allowed = {"project.json", "report.json", "timeline.xml", "timeline-live-text.xml", "captions.srt", "hyperframes/index.html",
               "hyperframes/assets/clean.mp4", p["source"], *(t[k] for t in p["text"] for k in ("layer", "clean"))}
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root).as_posix()
        if f.is_symlink():
            yield Bad("E0003", "symbolic links are not allowed", rel)
        elif f.is_file() and rel not in allowed:
            yield Bad("E0403", "unknown file", rel)
        elif f.is_file() and f.suffix in (".json", ".xml", ".srt", ".html"):
            text = f.read_text(encoding="utf-8")
            if SECRETS.search(text):
                yield Bad("E0402", "looks like a password, key or token", rel)
            for url in re.findall(r"(?:\b[a-z][a-z0-9+.-]*:)?//[^\s\"'<>`)]+", text, re.I) if f.suffix in (".html", ".xml") else []:
                if url != GSAP and not (f.suffix == ".xml" and url.startswith("file://localhost/")):
                    yield Bad("E0401", url[:120], rel)


def rebuilt_score(root, scores):
    """A video an agent rebuilt with any tool: every frame is scored against the original and must reach the pass mark."""
    try:
        p = json.loads((root / "rebuild.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Bad("E0001", f"cannot read rebuild.json: {e}", "rebuild.json") from e
    _shape(p, REBUILD_FIELDS, "rebuild")
    original, rebuilt = inside(root, p["original"]), inside(root, p["rebuilt"])
    if sha256(original) != p["original_sha256"]:
        yield Bad("E0004", "its contents changed after it was first scored", p["original"])
    yield from not_swapped(root, "rebuild.json", "original_sha256", p["original_sha256"], p["original"])
    result, _ = score.compare(original, rebuilt)
    scores.update(result)
    for problem in result["problems"]:
        yield Bad("E0103", problem, p["rebuilt"])
    if result["frames"] and result["average"] == 100:
        yield Bad("E0502", "every pixel of every frame is identical", p["rebuilt"])
    for r in [] if result["problems"] else result["frames_below"][:20]:
        where = f"frame {r['first']}" if r["first"] == r["last"] else f"frames {r['first']} to {r['last']}"
        yield Bad("E0501", f"{where}: scored {r['lowest']}, the pass mark is {score.PASS_MARK}", p["rebuilt"])


CHECKS = {"original": original, "pixel-match": pixel_match, "clean-edit": clean_edit, "hyperframes": hyperframes_page, "safe": safe, "score": rebuilt_score}


def find_projects(root):
    """Project folders under root. A folder with only half a project still counts, so it fails instead of hiding."""
    root, found = Path(root).resolve(), set()
    for name in ("project.json", "timeline-live-text.xml", "rebuild.json"):
        for f in [root / name, *root.rglob(name)]:
            parts = f.relative_to(root).parts
            if not f.is_file() or any(p in ("node_modules", ".git", ".venv", ".pixel-reverse") for p in parts):
                continue
            if name == "project.json" and not (f.parent / "timeline.xml").exists():
                # Other tools use project.json too. Only ours has a source_sha256.
                if '"source_sha256"' not in f.read_text(encoding="utf-8", errors="replace"):
                    continue
            if name == "rebuild.json" and '"original_sha256"' not in f.read_text(encoding="utf-8", errors="replace"):
                continue
            found.add(f.parent)
    return sorted(found)


def check_project(root, only=None, scores=None):
    """Run the checks. Returns a list of errors; empty means everything passed. Fills `scores` with the frame scores."""
    root, errors, scores = Path(root).resolve(), [], {} if scores is None else scores
    rebuilt = (root / "rebuild.json").is_file()
    reversed_ = not rebuilt or (root / "project.json").is_file()
    names = list(only or [n for n in CHECKS if (rebuilt if n == "score" else reversed_)])
    for name in names:
        if name not in CHECKS:
            raise ValueError(f"unknown check {name!r}. Known checks: {', '.join(CHECKS)}")

    def run(name):
        try:
            return list(CHECKS[name](root, scores))
        except Bad as e:
            return [e]
        except Exception as e:  # a crash must never look like a pass
            return [Bad("E0900", f"{type(e).__name__}: {e}")]
    with ThreadPoolExecutor(len(names)) as pool:
        for name, found in zip(names, pool.map(run, names)):
            for e in found:
                errors.append({"check": name, "code": e.code, "problem": CODES[e.code][0], "detail": str(e), "file": e.file, "help": CODES[e.code][1]})
    return errors


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--only", action="append", choices=CHECKS)
    a = ap.parse_args()
    if not a.folder.is_dir():
        sys.exit(f"error: {a.folder} is not a folder")
    projects, total, base = find_projects(a.folder), 0, a.folder.resolve()
    if not projects:
        print("No reversed videos here. Nothing to check.")
        return 0
    table = ["| Video | Result | Lowest frame | Average | Frames |", "|---|---|---|---|---|"]
    for root in projects:
        rel, scores = root.relative_to(base).as_posix(), {}
        errors = check_project(root, a.only, scores)
        if scores.get("frames"):
            print(f"{rel}: {scores['frames']} frames compared, lowest score {scores['score']} (frame {scores['lowest_frame']}), average {scores['average']}")
            table.append(f"| {rel.replace('|', ' ')} | {'failed' if errors else 'passed'} | {scores['score']} | {scores['average']} | {scores['frames']} |")
        total += len(errors)
        print(f"{rel}: {'ok' if not errors else f'{len(errors)} error(s)'}")
        for e in errors:
            where = e["file"] if rel == "." else f"{rel}/{e['file']}"
            print(f"\nerror[{e['code']}]: {e['problem']}\n  --> {where}\n   |  {e['detail']}\n   = help: {e['help']}\n")
            detail = e["detail"].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error file={where},title={e['code']} {e['check']}::{e['problem']}: {detail}")
    if len(table) > 2:
        print("\n".join(["::sandbox-summary::", "### Frame scores, 0 to 100", "", *table, "", "Reversed projects must also match every pixel. "
                         f"Rebuilt videos need {score.PASS_MARK} on every frame.", "::end-sandbox-summary::"]))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
