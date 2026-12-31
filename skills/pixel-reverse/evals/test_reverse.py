"""End-to-end evals on videos made here, so nothing copyrighted is needed.

  python run.py --evals
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent  # the skill folder
WORK = Path(os.environ.get("PIXEL_REVERSE_EVALS", ROOT / "evals")) / "work"
sys.path.insert(0, str(ROOT / "scripts"))
import media  # noqa: E402
import reverse  # noqa: E402
import timeline  # noqa: E402
import verify  # noqa: E402

FONT = ImageFont.load_default(size=64)


def words(img, text, xy, fill):
    im = Image.fromarray(img)
    ImageDraw.Draw(im).text(xy, text, font=FONT, fill=fill)
    return np.array(im)


def flat(t, w, h):
    """Three flat-colour shots, one still title each. Cuts at 20 and 40."""
    n = t // 20
    img = np.full((h, w, 3), [(20, 30, 90), (200, 60, 40), (245, 240, 225)][n], np.uint8)
    return words(img, ["HELLO WORLD", "SECOND SHOT", "THE END"][n], (80, 130), [(255,) * 3, (255, 230, 0), (20,) * 3][n])


def moving(t, w, h):
    """Detailed moving backdrop, sliding text plus a second line. Cut at 30."""
    y, x = np.mgrid[0:h, 0:w]
    s = 0 if t < 30 else 90
    img = np.dstack([90 + 40 * np.sin((x + 4 * t) / 40), 70 + s + 30 * np.cos(y / 30), 120 - s + 30 * np.sin((x + y) / 50)])
    img = words(img.clip(0, 255).astype(np.uint8), "SLIDING TEXT", (30 + 2 * (t % 30), 60), (255,) * 3)
    return words(img, "STILL LINE", (120, 230), (255, 220, 40))


def notext(t, w, h):
    """No text, but steam-like curves that a text reader takes for letters."""
    img = np.dstack([np.full((h, w), 40 + t, np.uint8), np.full((h, w), 90, np.uint8), np.tile(np.arange(w) % 200, (h, 1)).astype(np.uint8)])
    img = np.ascontiguousarray(img)
    for i in range(3):
        y = np.arange(200, 340, 4)
        cv2.polylines(img, [np.column_stack([110 + 55 * i + 12 * np.sin(y / 22 + t / 12 + i), y]).astype(np.int32)], False, (251, 227, 164), 12, cv2.LINE_AA)
    return img


CASES = {  # name: (draw, frames, fps, size, audio)
    "flat": (flat, 60, "30", (640, 360), True),
    "moving": (moving, 60, "30000/1001", (640, 360), True),
    "notext": (notext, 30, "25", (360, 640), False),
}


# Colour names that ffprobe reports but ffmpeg's scaler does not accept.
TAGS = {"notext": ["-colorspace", "bt470bg"], "moving": ["-colorspace", "bt2020nc"]}


def make(name):
    draw, frames, fps, (w, h), audio = CASES[name]
    path = WORK / f"{name}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", fps, "-i", "-"]
    if audio:
        cmd += ["-f", "lavfi", "-t", str(frames / float(media.Fraction(fps))), "-i", "sine=440:r=48000", "-c:a", "aac", "-ac", "2"]
    cmd += ["-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", *TAGS.get(name, []), str(path)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for t in range(frames):
        p.stdin.write(draw(t, w, h).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    out = WORK / name
    r = subprocess.run([sys.executable, str(ROOT / "scripts/reverse.py"), str(path), "-o", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return name, path, out


def setUpModule():
    global P
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    with ThreadPoolExecutor(3) as ex:
        P = {n: (src, out / "timeline.xml") for n, src, out in ex.map(make, CASES)}


def edited(name, change):
    """Copy a timeline with one text edit made to the XML."""
    src, xml = P[name]
    before = xml.read_text(encoding="utf-8")
    after = change(before)
    assert after != before
    path = xml.with_name(f"edited-{abs(hash(after))}.xml")
    path.write_text(after, encoding="utf-8")
    return src, path


class MustPass(unittest.TestCase):
    def test_every_pixel_matches(self):
        for name, (src, xml) in P.items():
            with self.subTest(name):
                r = verify.compare(src, xml)
                self.assertTrue(r["identical"], r)

    def test_cuts_are_found(self):
        for name, want in {"flat": [0, 20, 40], "moving": [0, 30], "notext": [0]}.items():
            with self.subTest(name):
                self.assertEqual([c["start"] for c in timeline.read(P[name][1])["video"][0]], want)

    def test_text_is_named(self):
        def names(n):
            return sorted({c["name"] for tr in timeline.read(P[n][1])["video"] for c in tr if c["name"].startswith("TEXT")})
        self.assertEqual(names("flat"), ["TEXT: HELLO WORLD", "TEXT: SECOND SHOT", "TEXT: THE END"])
        self.assertEqual(names("moving"), ["TEXT: SLIDING TEXT", "TEXT: STILL LINE"])
        self.assertEqual(names("notext"), [])

    def test_deleting_text_layers_leaves_a_clean_picture(self):
        """The edit people will actually make: hide the text and see the backdrop."""
        for name in ("flat", "moving"):
            draw, _, _, (w, h), _ = CASES[name]
            blank = globals()["words"]
            globals()["words"] = lambda img, *_: img
            try:
                truth = [draw(t, w, h) for t in range(60)]
            finally:
                globals()["words"] = blank
            tl = timeline.read(P[name][1])
            for t, got in enumerate(verify.composite(tl, skip=["TEXT: "])):
                worst = cv2.blur(np.abs(got.astype(np.float32) - truth[t]).mean(2), (9, 9)).max()
                self.assertLess(worst, 9, f"{name} frame {t}: text still visible")

    def test_colours_are_the_same_on_every_computer(self):
        """A layer made on one computer must match on another, so this must never depend on the machine."""
        self.assertEqual(colour_fingerprint(), "9d6a433ecd12b1a740d17fa345a080f5092151bbc2a64a5cad1ec66e81341492")
        grey = np.full((4, 4), 128, np.uint8)
        for level, want in ((16, 0), (235, 255), (126, 128)):
            got = media.to_rgb(np.full((4, 4), level, np.uint8), grey, grey, "444", 8, "bt709", False)
            self.assertTrue((got == want).all(), f"{level} became {got[0, 0]}, not {want}")

    def test_quality_never_drops(self):
        for kind, limits in QUALITY.items():
            with self.subTest(kind):
                img, truth = still(kind)
                small = cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])[1], cv2.IMREAD_COLOR)
                roi, want = small[110:220, 60:560], truth[110:220, 60:560]
                patch, layer = reverse.split(roi)
                clean = media.over(roi, patch)
                self.assertTrue(np.array_equal(media.over(clean, layer), roi), "layers do not add up")
                error = np.abs(clean.astype(np.float32) - want).mean(2)
                got = round(float(error.mean()), 2), round(float(cv2.blur(error, (9, 9)).max()), 1)
                self.assertTrue(got[0] <= limits[0] and got[1] <= limits[1], f"{kind}: {got} is worse than {limits}")

    def test_text_layer_is_really_transparent(self):
        for c in (c for tr in timeline.read(P["flat"][1])["video"] for c in tr if c["name"].startswith("TEXT")):
            f = next(media.read_frames(c["file"], media.probe(c["file"]), True))
            solid = (f[..., 3] > 200).mean()
            self.assertGreater(solid, .005)
            self.assertLess(solid, .12)


def still(kind):
    """One picture with text, and the same picture without it."""
    h, w = 360, 640
    if kind == "busy":
        img = cv2.GaussianBlur(np.random.default_rng(5).integers(0, 256, (h, w, 3)).astype(np.uint8), (0, 0), 6)
        img = cv2.normalize(img, None, 20, 170, cv2.NORM_MINMAX)
        cv2.rectangle(img, (300, 0), (420, 360), (150, 60, 40), -1)
        cv2.circle(img, (180, 150), 70, (40, 110, 60), -1)
    else:
        img = np.full((h, w, 3), (60, 130, 110), np.uint8)
    im = Image.fromarray(img)
    d = ImageDraw.Draw(im)
    if kind == "outline":
        d.text((80, 130), "HELLO WORLD", font=FONT, fill=(255, 220, 0), stroke_width=4, stroke_fill=(0, 0, 0))
    elif kind == "two colours":
        d.text((80, 130), "HELLO", font=FONT, fill=(255, 255, 255))
        d.text((315, 130), "WORLD", font=FONT, fill=(200, 30, 30))
    else:
        d.text((80, 130), "HELLO WORLD", font=FONT, fill=(255, 255, 255))
    return np.array(im), img


# kind: (mean error, worst 9x9 patch) allowed in the cleaned picture, out of 255.
# Set just above what the tool reaches today. Lower them when it improves; never raise them.
QUALITY = {"plain": (.4, .9), "outline": (.4, .9), "two colours": (.4, 1.1), "busy": (2.9, 36)}


def colour_fingerprint():
    """Hash of every colour conversion the tool can do, on a fixed picture with odd sizes."""
    digest = hashlib.sha256()
    for layout in ("420", "422", "444"):
        for bits in (8, 10, 12):
            for matrix in media.KR_KB:
                for full in (False, True):
                    h, w = 67, 131
                    ch, cw = (h + 1) // 2 if layout == "420" else h, w if layout == "444" else (w + 1) // 2
                    plane = [((np.arange(a * b, dtype=np.int64) * step) % (1 << bits)).astype(np.uint8 if bits == 8 else np.uint16).reshape(a, b)
                             for a, b, step in ((h, w, 7919), (ch, cw, 104729), (ch, cw, 1299709))]
                    digest.update(media.to_rgb(*plane, layout, bits, matrix, full).tobytes())
    return digest.hexdigest()


class MustFail(unittest.TestCase):
    def check(self, name, change, expect):
        r = verify.compare(*edited(name, change))
        self.assertFalse(r["identical"])
        self.assertIn(expect, " ".join(r["problems"]))

    def test_missing_patch(self):
        self.check("moving", lambda s: re.sub(r"(<name>TEXT: STILL LINE</name>\s*<enabled>)TRUE", r"\1FALSE", s, count=1), "frames differ")

    def test_shot_one_frame_late(self):
        self.check("flat", lambda s: s.replace("<in>20</in>", "<in>21</in>", 1), "frames differ")

    def test_wrong_fps(self):
        self.check("flat", lambda s: s.replace("<timebase>30<", "<timebase>25<"), "fps")

    def test_audio_removed(self):
        self.check("flat", lambda s: s[:s.index("<audio>\n        <track>")] + "<audio />" + s[s.rindex("</audio>") + 8:], "audio")

    def test_original_is_a_different_video(self):
        self.assertFalse(verify.compare(P["moving"][0], P["flat"][1])["identical"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
