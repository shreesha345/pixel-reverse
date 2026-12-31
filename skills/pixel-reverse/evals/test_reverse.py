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


BIG, SMALL = ImageFont.load_default(size=76), ImageFont.load_default(size=44)


def fast(t, w, h):
    """What broke the tool on a real reel: a camera that never stops, so cuts hide in the motion, words that
    fade in one by one, two lines that touch, and a word in two colours. Cuts at 24 and 48."""
    n, k = divmod(t, 24)
    noise = cv2.GaussianBlur(np.random.default_rng(n).integers(0, 256, (h, w + 300, 3)).astype(np.uint8), (0, 0), 11)
    noise = cv2.normalize(noise, None, 10, 150, cv2.NORM_MINMAX)
    im = Image.fromarray(noise[:, 9 * k:9 * k + w].copy()).convert("RGBA")

    def put(text, xy, font, at=0, fill=(255, 255, 255)):
        over = Image.new("RGBA", im.size, (*fill, 0))
        ImageDraw.Draw(over).text(xy, text, font=font, fill=(*fill, round(255 * min(1, max(0, (k - at + 1) / 4)))))
        im.alpha_composite(over)
    if n == 0:
        put("it is", (120, 100), SMALL)
        put("about", (212, 100), SMALL, 4)
        put("speed", (340, 100), SMALL, 8)
        put("explain", (130, 126), BIG, 10)
    elif n == 1:
        put("HALF", (120, 130), BIG, -4)
        put("RED", (330, 130), BIG, -4, (230, 20, 20))
    else:
        put("the last", (150 + 4 * k, 110), SMALL, -4)
        put("words", (150 + 4 * k, 140), BIG, 3)
    return np.array(im.convert("RGB"))


CASES = {  # name: (draw, frames, fps, size, audio)
    "flat": (flat, 60, "30", (640, 360), True),
    "moving": (moving, 60, "30000/1001", (640, 360), True),
    "notext": (notext, 30, "25", (360, 640), False),
    "fast": (fast, 72, "30", (640, 360), False),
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


def fresh(folder):
    """Empty the work folder. Git makes its files read-only, and Windows does not delete those."""
    for path in folder.rglob("*"):
        path.chmod(0o777)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)


def setUpModule():
    global P
    fresh(WORK)
    with ThreadPoolExecutor(3) as ex:
        P = {n: (src, out / "timeline.xml") for n, src, out in ex.map(make, ("flat", "moving", "notext"))}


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

    def test_quality_at_other_sizes(self):
        """Small and large text come off as cleanly as the size the tool was tuned on."""
        for z, limits in ((.65, (.4, .4, .4, 2.5, 1.8, 1.8)), (3, (.4, .4, .4, 1.6, 1.3, 1))):
            for (kind, limit) in zip(QUALITY, limits):
                with self.subTest(f"{kind} at {z}"):
                    img, truth = (cv2.resize(v, None, fx=z, fy=z, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_CUBIC) for v in still(kind))
                    img = cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])[1], cv2.IMREAD_COLOR)
                    box = np.s_[int(110 * z):int(220 * z), int(60 * z):int(560 * z)]
                    clean = media.over(img[box], reverse.split(img[box])[0])
                    self.assertLess(np.abs(clean.astype(np.float32) - truth[box]).mean(), limit)

    def test_two_coloured_text_keeps_a_real_colour(self):
        red, blue = (255, 0, 0), (0, 0, 255)
        self.assertIn(tuple(reverse.main_colour(np.array([red] * 5 + [blue] * 5, np.uint8)).astype(int)), (red, blue))

    def test_one_phrase_is_one_layer(self):
        """Words that fade in, misreadings and a missed read must not break a phrase into pieces."""
        def read(text, x1, score=.95):
            return {"text": text, "score": score, "box": [100, 200, x1, 260]}
        reads = {0: [], 5: [read("it's", 160)], 10: [read("it'snot", 240)], 15: [], 20: [read("it's not about", 420)],
                 25: [read("i'ts nct abput", 418, .8)], 30: [read("it's not about", 421)], 35: [read("it's not about", 420)],
                 40: [read("new shot", 300)]}
        got = [(it["best"]["text"], it["start"], it["end"]) for it in reverse.track_text(reads, [0, 40], 45)]
        self.assertEqual(got, [("it's not about", 1, 40), ("new shot", 40, 45)])

    def test_leftover_belongs_to_the_text_of_its_size(self):
        """A label inside the box of a huge word must be blamed on the label, or it is never lifted."""
        huge, label = ({"start": 0, "end": 9, "path": [(0, box)]} for box in ([0, 500, 700, 900], [80, 560, 200, 590]))
        self.assertIs(reverse.whose([90, 565, 190, 585], [huge, label], 4), label)
        self.assertIs(reverse.whose([20, 520, 650, 880], [huge, label], 4), huge)
        self.assertIsNone(reverse.whose([90, 10, 190, 40], [huge, label], 4))

    def test_soft_shadow_comes_off_at_the_second_try(self):
        """A shadow keeps text readable after the letters are gone. Lifting harder must take it and spare the backdrop."""
        y, x = np.mgrid[0:110, 0:460]
        truth = np.dstack([210 * np.exp(-((x - 230) / 170.) ** 2) + 12, 60 * np.exp(-((x - 230) / 170.) ** 2) + 8, 0 * x + 10]).astype(np.uint8)
        dark = cv2.GaussianBlur(words(np.zeros_like(truth), "Who's there", (40, 18), (255,) * 3), (0, 0), 5)[..., :1] / 255
        img = words((truth * (1 - .6 * dark)).astype(np.uint8), "Who's there", (40, 18), (255,) * 3)
        left = [np.abs(media.over(img, reverse.split(img, level)[0]).astype(float) - truth).mean() for level in (0, 1)]
        self.assertGreater(left[0], 2 * left[1])
        self.assertLess(left[1], 4)

    def test_word_still_fading_in_is_lifted_too(self):
        """White words next to a grey one: the grey is also the colour of their soft edges, which must not hide them."""
        img = np.zeros((120, 520, 3), np.uint8)
        for text, x, grey in (("it's about", 20, 255), ("how", 330, 217)):
            img = words(img, text, (x, 22), (grey,) * 3)
        self.assertLess(media.over(img, reverse.split(img)[0]).max(), 40)

    def test_one_wild_reading_is_ignored(self):
        """A blurred frame can be read as text as big as the screen. Real growth must still be followed."""
        def item(heights):
            reads = {t: [{"text": "the skills", "score": .9, "box": [100, 200, 500, 200 + y]}] for t, y in enumerate(heights)}
            return [p[1][3] - 200 for p in reverse.track_text(reads, [0], len(heights))[0]["path"]]
        self.assertEqual(item([100, 104, 840, 108, 110]), [100, 104, 106, 108, 110])
        self.assertEqual(item([40, 60, 90, 130, 190]), [40, 60, 90, 130, 190])
        # The same when the blurred frame was only half read.
        reads = {t: [{"text": text, "score": .9, "box": [100, 200, 500, 200 + y]}]
                 for t, (text, y) in enumerate([("the skills", 100), ("the skil", 840), ("the skills", 110)])}
        self.assertEqual(reverse.track_text(reads, [0], 3)[0]["path"][1][1], [100, 200, 500, 305])

    def test_spaces_need_support(self):
        """Seen on Chainguard's machine only: one reading of "ex plai n" won over all the right ones."""
        def best(*texts):
            return reverse.best_reading([{"text": t, "score": .9, "box": [0, 0, 9, 9]} for t in texts])["text"]
        self.assertEqual(best("explain", "ex plai n", "explain", "explain"), "explain")
        self.assertEqual(best("gettinggood", "getting good", "gettinggood", "getting good"), "getting good")

    def test_different_captions_stay_apart(self):
        def read(text):
            return [{"text": text, "score": .95, "box": [100, 200, 400, 260]}]
        got = reverse.track_text({0: read("First we cook"), 5: read("First we cook"), 10: read("Then you eat"), 15: read("Then you eat")}, [0], 20)
        self.assertEqual([it["best"]["text"] for it in got], ["First we cook", "Then you eat"])

    def test_motion_is_not_a_cut(self):
        """A camera sweeping over one picture has no cuts, however fast it goes."""
        wide = cv2.normalize(cv2.GaussianBlur(np.random.default_rng(3).integers(0, 256, (96, 700, 3)).astype(np.uint8), (0, 0), 6), None, 0, 255, cv2.NORM_MINMAX)
        speed = np.cumsum([0] + [2] * 15 + [9] * 15 + [2] * 15)
        self.assertEqual(reverse.find_cuts([wide[:, x:x + 96].copy() for x in speed]), [0])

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
    elif kind == "over an object":  # the letters cross a dark shape on a light wall; the shape must survive
        img = np.full((h, w, 3), (215, 210, 208), np.uint8)
        cv2.circle(img, (300, 190), 95, (45, 42, 44), -1, cv2.LINE_AA)
        cv2.circle(img, (270, 170), 40, (95, 90, 92), -1, cv2.LINE_AA)
    elif kind == "crowded box":  # nearly nothing but text and shapes to guess the backdrop from
        img = np.dstack([np.tile(np.linspace(a, b, w), (h, 1)) for a, b in ((30, 200), (90, 60), (160, 40))]).astype(np.uint8)
        cv2.rectangle(img, (0, 100), (640, 135), (240, 240, 235), -1)
        cv2.rectangle(img, (0, 200), (640, 230), (15, 15, 20), -1)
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
QUALITY = {"plain": (.4, .9), "outline": (.4, .9), "two colours": (.4, 1.1), "busy": (2.3, 31),
           "over an object": (1.5, 95), "crowded box": (1.4, 5)}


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
