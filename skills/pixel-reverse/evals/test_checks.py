"""Strict evals for the checks themselves: every error code must be caught, and nothing else reported.

  python run.py --evals
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_reverse as made  # noqa: E402  (also puts the skill's scripts on the path)

import checks  # noqa: E402
import media  # noqa: E402
import reverse  # noqa: E402

WORK = made.WORK.with_name("work_checks")
RUN = made.ROOT / "scripts" / "run.py"


def setUpModule():
    made.fresh(WORK)
    made.WORK = WORK
    import hyperframes
    for name in ("flat", "fast"):
        made.make(name)
        hyperframes.export(WORK / name)


def edit(path, change):
    before = path.read_text(encoding="utf-8")
    after = change(before)
    assert after != before, "the eval changed nothing"
    path.write_text(after, encoding="utf-8")


def edit_json(root, change):
    def go(s):
        d = json.loads(s)
        change(d)
        return json.dumps(d)
    edit(root / "project.json", go)


def rewrite_layer(path, change):
    info = media.probe(path)
    frames = [change(f.copy(), n) for n, f in enumerate(media.read_frames(path, info, True))]
    w = media.LayerWriter(path, info["width"], info["height"], info["fps"])
    for f in frames:
        w.write(f)
    w.close()


def one_level(f, n):
    """The smallest possible damage: one pixel, one channel, one step, in one frame."""
    if n == 7:
        y, x = np.argwhere(f[..., 3] == 255)[0]
        f[y, x, 1] += 1 if f[y, x, 1] < 255 else -1
    return f


def slab(f, n):
    f[100:260, 40:600] = 200, 60, 40, 255
    return f


def git_swap(root):
    """A pull request that swaps in a different original, with matching paperwork."""
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(root), *a], check=True, capture_output=True)
    git("init", "-q")
    git("add", "project.json")
    git("commit", "-qm", "base")
    base = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with open(root / "media/flat.mp4", "ab") as f:
        f.write(b"\0" * 8)
    edit_json(root, lambda d: d.update(source_sha256=checks.sha256(root / "media/flat.mp4")))
    os.environ["CHAINGUARD_BASE_REVISION"] = base


def rebuilt(root, change=lambda f, n: f, frames=60, copy=False):
    """Turn the project into a rebuilt video: the same pictures drawn by "someone else", encoded with normal losses."""
    video = root.with_name(root.name + "-original.mp4")
    shutil.move(root / "media/flat.mp4", video)
    shutil.rmtree(root)
    root.mkdir()
    shutil.move(video, root / "original.mp4")
    info = media.probe(root / "original.mp4")
    if copy:
        shutil.copy(root / "original.mp4", root / "rebuilt.mp4")
    else:
        out = [change(f.copy(), n) for n, f in enumerate(media.read_frames(root / "original.mp4", info))][:frames]
        h, w = out[0].shape[:2]
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(info["fps"]), "-i", "-", "-vf",
                        "scale=out_color_matrix=smpte170m", "-colorspace", "smpte170m", "-crf", "20", "-pix_fmt", "yuv420p", str(root / "rebuilt.mp4")],
                       input=b"".join(f.tobytes() for f in out), check=True)
    (root / "rebuild.json").write_text(json.dumps({"original": "original.mp4", "rebuilt": "rebuilt.mp4", "original_sha256": checks.sha256(root / "original.mp4")}))


def small_word(f, n):
    return made.words(f, "oops", (380, 260), (128, 128, 128)) if n == 31 else f


X, H = "timeline.xml", "hyperframes/index.html"
# (what is broken, check to run, how to break it, the exact codes that must be reported)
BROKEN = [
    ("manifest missing", "safe", lambda r: (r / "project.json").unlink(), {"E0001"}),
    ("manifest has an unknown field", "safe", lambda r: edit_json(r, lambda d: d.update(note="hi")), {"E0001"}),
    ("manifest field has the wrong type", "safe", lambda r: edit_json(r, lambda d: d.update(frames="60")), {"E0001"}),
    ("true is not a number", "safe", lambda r: edit_json(r, lambda d: d.update(frames=True)), {"E0001"}),
    ("text claims an impossible size", "safe", lambda r: edit_json(r, lambda d: d["text"][0].update(path=[[0, 0, 0, 900]])), {"E0001"}),
    ("cuts out of order", "safe", lambda r: edit_json(r, lambda d: d.update(cuts=[0, 40, 20])), {"E0001"}),
    ("layer file missing", "safe", lambda r: (r / "media/text001.mov").unlink(), {"E0002"}),
    ("path climbs out of the project", "safe", lambda r: edit_json(r, lambda d: d.update(source="../../secret.mp4")), {"E0003"}),
    ("original edited", "original", lambda r: (r / "media/flat.mp4").write_bytes((r / "media/flat.mp4").read_bytes() + b"\0"), {"E0004"}),
    ("original swapped in a pull request", "original", git_swap, {"E0004"}),
    ("base commit unavailable", "original", lambda r: os.environ.update(CHAINGUARD_BASE_REVISION="0" * 40), {"E0900"}),
    ("timeline is not XML", "pixel-match", lambda r: edit(r / X, lambda s: s[:900]), {"E0101"}),
    ("clip runs past its media", "pixel-match", lambda r: edit(r / X, lambda s: s.replace("<in>40</in>", "<in>45</in>", 1)), {"E0101"}),
    ("one pixel off by one level in one frame", "pixel-match", lambda r: rewrite_layer(r / "media/text001.mov", one_level), {"E0102"}),
    ("shot one frame late", "pixel-match", lambda r: edit(r / X, lambda s: s.replace("<in>0</in>", "<in>1</in>", 1)), {"E0102"}),
    ("NTSC rate instead of 30", "pixel-match", lambda r: edit(r / X, lambda s: s.replace("<ntsc>FALSE", "<ntsc>TRUE")), {"E0103"}),
    ("timeline too short", "pixel-match", lambda r: edit(r / X, lambda s: s.replace("<duration>60<", "<duration>59<", 1)), {"E0103", "E0104"}),
    ("sound one frame late", "pixel-match", lambda r: edit(r / X, lambda s: s[:s.index("<audio>\n        <track>")] + s[s.index("<audio>\n        <track>"):].replace("<start>0<", "<start>1<", 1)), {"E0104"}),
    ("text layer renamed", "pixel-match", lambda r: edit(r / X, lambda s: s.replace("TEXT: THE END", "TEXT: THE FIN")), {"E0203"}),
    ("clean patch does not cover the text", "clean-edit", lambda r: rewrite_layer(r / "media/text001-clean.mov", lambda f, n: f * 0), {"E0201", "E0302"}),
    ("text layer is empty", "clean-edit", lambda r: rewrite_layer(r / "media/text001.mov", lambda f, n: f * 0), {"E0202"}),
    ("text layer is a slab of footage", "clean-edit", lambda r: rewrite_layer(r / "media/text001.mov", slab), {"E0202"}),
    ("clean video still has the text", "clean-edit", lambda r: shutil.copy(r / "media/flat.mp4", r / "hyperframes/assets/clean.mp4"), {"E0302"}),
    ("words changed on the page", "hyperframes", lambda r: edit(r / H, lambda s: s.replace(">THE END<", ">THE FIN<")), {"E0301"}),
    ("text removed from the page", "hyperframes", lambda r: edit(r / H, lambda s: re.sub(r'<div id="text-2".*?</div>', "", s)), {"E0301"}),
    ("shot retimed on the page", "hyperframes", lambda r: edit(r / H, lambda s: s.replace('data-media-start="0"', 'data-media-start="0.1"')), {"E0301"}),
    ("tracking script on the page", "safe", lambda r: edit(r / H, lambda s: s.replace("</body>", '<script src="//evil.example/x.js"></script></body>')), {"E0401"}),
    ("another library version", "safe", lambda r: edit(r / H, lambda s: s.replace("gsap@3.14.2", "gsap@latest")), {"E0401"}),
    ("key pasted into the captions", "safe", lambda r: edit(r / "captions.srt", lambda s: s + "ghp_" + "a1" * 20), {"E0402"}),
    ("rebuilt video has one wrong word in one frame", "score", lambda r: rebuilt(r, small_word), {"E0501"}),
    ("rebuilt video moved by three pixels", "score", lambda r: rebuilt(r, lambda f, n: np.roll(f, 3, 1)), {"E0501"}),
    ("rebuilt video has the wrong colours", "score", lambda r: rebuilt(r, lambda f, n: f[..., ::-1].copy()), {"E0501"}),
    ("rebuilt video is one frame short", "score", lambda r: rebuilt(r, frames=59), {"E0103"}),
    ("rebuilt video has another size", "score", lambda r: rebuilt(r, lambda f, n: f[:-2].copy()), {"E0103"}),
    ("rebuilt video is the original again", "score", lambda r: rebuilt(r, copy=True), {"E0502"}),
    ("original of a rebuild edited", "score", lambda r: (rebuilt(r), (r / "original.mp4").write_bytes((r / "original.mp4").read_bytes() + b"\0")), {"E0004"}),
    ("rebuild manifest names its own pass mark", "score", lambda r: (rebuilt(r), edit(r / "rebuild.json", lambda s: s.replace("{", '{"pass_mark": 1, ', 1))), {"E0001"}),
    ("stray program", "safe", lambda r: (r / "media/setup.exe").write_bytes(b"MZ"), {"E0403"}),
]


class Strict(unittest.TestCase):
    def copy(self, name):
        root = WORK / re.sub(r"\W+", "-", name)
        shutil.copytree(WORK / "flat", root)
        self.addCleanup(os.environ.pop, "CHAINGUARD_BASE_REVISION", None)
        return root

    def test_good_project_has_no_errors(self):
        self.assertEqual(checks.check_project(WORK / "flat"), [])

    def test_fast_video_is_reversed_whole(self):
        """Cuts hidden in motion, words fading in, touching lines and two colours: right, and with no errors."""
        p = json.loads((WORK / "fast/project.json").read_text(encoding="utf-8"))
        self.assertEqual(p["cuts"], [0, 24, 48])
        self.assertEqual([t["text"] for t in p["text"]], ["it is about speed", "explain", "HALF RED", "the last", "words"])
        self.assertEqual(checks.check_project(WORK / "fast"), [])

    def test_reversed_project_scores_100(self):
        scores = {}
        checks.check_project(WORK / "flat", ["pixel-match"], scores)
        self.assertEqual((scores["score"], scores["average"], scores["frames"]), (100, 100, 60))

    def test_good_rebuild_passes(self):
        """Normal compression is not a mistake. The score is on the pull request, and on the command line."""
        root = self.copy("rebuild good")
        rebuilt(root)
        self.assertEqual(checks.check_project(root), [])
        r = subprocess.run([sys.executable, str(RUN.with_name("checks.py")), str(root)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("::sandbox-summary::", r.stdout)
        env = {**os.environ, "PIXEL_REVERSE_INSIDE": "1", "PIXEL_REVERSE_HOME": str(WORK / "home")}
        r = subprocess.run([sys.executable, str(RUN), "--score", str(root / "original.mp4"), str(root / "rebuilt.mp4"), "-o", str(WORK / "kept")], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        said = json.loads(r.stdout)
        self.assertGreaterEqual(said["score"], checks.score.PASS_MARK)
        self.assertTrue(Path(said["picture"]).is_file())
        self.assertEqual(checks.check_project(WORK / "kept"), [])

    def test_pass_mark_only_goes_up(self):
        self.assertGreaterEqual(checks.score.PASS_MARK, 94)

    def test_moved_project_still_passes(self):
        """A clone on another machine has different absolute paths."""
        root = self.copy("moved")
        edit(root / X, lambda s: s.replace("/work_checks/flat/", "/nowhere/"))
        self.assertEqual(checks.check_project(root), [])

    def test_repo_without_videos_passes_quietly(self):
        empty = WORK / "empty"
        empty.mkdir()
        (empty / "project.json").write_text('{"name": "someone else\'s file"}')
        r = subprocess.run([sys.executable, str(RUN.with_name("checks.py")), str(empty)], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "No reversed videos here. Nothing to check."))

    def test_deleting_the_manifest_does_not_hide_a_project(self):
        root = self.copy("hidden")
        (root / "project.json").unlink()
        self.assertEqual(checks.find_projects(root), [root])

    def test_command_line_fails_with_a_location(self):
        root = self.copy("cli")
        (root / "media/setup.exe").write_bytes(b"MZ")
        r = subprocess.run([sys.executable, str(RUN.with_name("checks.py")), str(root), "--only", "safe"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[E0403]", r.stdout)
        self.assertIn("::error file=media/setup.exe,", r.stdout)

    def test_layers_are_exact_on_random_pictures(self):
        """The core promise, on 300 pictures nobody chose."""
        rng, split_count = np.random.default_rng(1), 0
        for n in range(300):
            h, w = rng.integers(12, 60), rng.integers(12, 90)
            roi = rng.integers(0, 256, (h, w, 3)).astype(np.uint8) if n % 3 == 0 else np.full((h, w, 3), rng.integers(0, 256, 3), np.uint8)
            y, x = rng.integers(3, h - 6), rng.integers(3, w - 6)
            roi[y:y + 5, x:x + 5] = rng.integers(0, 256, 3)
            patch, layer = reverse.split(roi)
            if patch is not None:
                split_count += 1
                self.assertTrue(np.array_equal(media.over(media.over(roi, patch), layer), roi), f"picture {n}")
        self.assertGreater(split_count, 150)

    def test_mcp_server(self):
        """A real client over stdio: good passes, broken fails, nothing-to-check is not a pass."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        root = self.copy("mcp")
        (root / "media/setup.exe").write_bytes(b"MZ")

        async def go():
            env = {**os.environ, "PIXEL_REVERSE_INSIDE": "1"}
            async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(RUN), "--mcp"], env=env)) as (i, o):
                async with ClientSession(i, o) as s:
                    await s.initialize()
                    names = {t.name for t in (await s.list_tools()).tools}
                    self.assertEqual(names, {"list_skills", "get_skill", "reverse_video", "check_project", "run_check", "run_evals", "explain_errors", "score_video", "chainguard_check"})

                    async def call(tool, **args):
                        r = await s.call_tool(tool, args)
                        return r.isError, r.content[0].text
                    self.assertIn("pixel-reverse", (await call("list_skills"))[1])
                    self.assertEqual((await call("get_skill", name="pixel-reverse"))[1], (RUN.parent.parent / "SKILL.md").read_text(encoding="utf-8"))
                    self.assertTrue((await call("get_skill", name="../../.ssh"))[0])
                    self.assertTrue((await call("get_skill", name="pixel-reverse", file="../../../README.md"))[0])
                    err, good = await call("check_project", folder=str(WORK / "flat"))
                    self.assertFalse(err)
                    self.assertTrue(json.loads(good)["passed"])
                    bad = json.loads((await call("run_check", folder=str(root), check="safe"))[1])
                    self.assertEqual((bad["passed"], [e["code"] for e in bad["errors"]]), (False, ["E0403"]))
                    none = json.loads((await call("check_project", folder=str(RUN.parent)))[1])
                    self.assertFalse(none["passed"])
                    self.assertTrue((await call("run_check", folder=str(root), check="nope"))[0])
        asyncio.run(go())

    def test_every_broken_project_is_caught(self):
        """Each one must report exactly the expected codes, and together they must cover every code."""
        caught = set()
        with ProcessPoolExecutor(max(1, min(6, (os.cpu_count() or 2) // 2))) as pool:
            for (name, _, _, want), got in zip(BROKEN, pool.map(run_broken, range(len(BROKEN)))):
                with self.subTest(name):
                    self.assertEqual(got, want)
                caught |= got
        self.assertEqual(caught, set(checks.CODES), "every error code needs an eval that triggers it")


def run_broken(n):
    name, check, break_it, _ = BROKEN[n]
    os.environ.pop("CHAINGUARD_BASE_REVISION", None)
    root = WORK / re.sub(r"\W+", "-", name)
    shutil.copytree(WORK / "flat", root)
    break_it(root)
    return {e["code"] for e in checks.check_project(root, [check])}


if __name__ == "__main__":
    unittest.main(verbosity=2)
