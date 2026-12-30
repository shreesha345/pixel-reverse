"""Turn a finished video into an editable timeline whose layers add back up to the original.

  python reverse.py input.mp4 -o out/my-video

V1      the original footage, split at every cut
CLEAN   patches that hide each piece of text
TEXT    each piece of text on its own transparent layer
"""
import argparse
import difflib
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

import media
from timeline import Timeline


# ---------- find cuts and text ----------

def find_cuts(thumbs):
    """Frame numbers where a new shot starts: a jump far above the motion around it."""
    if len(thumbs) < 2:
        return [0]
    d = np.array([np.abs(a.astype(int) - b).mean() for a, b in zip(thumbs[1:], thumbs)])
    cuts = [0]
    for i, v in enumerate(d):
        near = np.concatenate([d[max(0, i - 6):i], d[i + 1:i + 7]])
        if v > 6 and v > 4 * (np.median(near) if len(near) else 0) + 2 and v >= near.max(initial=0) * .8:
            if i + 1 - cuts[-1] >= 2:
                cuts.append(i + 1)
    return cuts


def word_gaps(crop):
    """Column ranges of the words in a one-line crop, split at unusually wide gaps."""
    dist = np.linalg.norm(crop.astype(np.float32) - backdrop_guess(crop), axis=2).clip(0, 255).astype(np.uint8)
    level = max(24, cv2.threshold(dist, 0, 255, cv2.THRESH_OTSU)[0])
    ink = np.flatnonzero((dist > level).any(0))
    if not len(ink):
        return []
    gaps = np.diff(ink) - 1
    letters = gaps[gaps > 0]
    if not len(letters):
        return []
    wide = np.flatnonzero(gaps > max(.15 * crop.shape[0], 2.2 * np.median(letters)))
    return list(zip([ink[0], *ink[wide + 1]], [*ink[wide], ink[-1]]))


def is_text(text, score, min_score):
    """Curves and icons get misread as a few low-scoring characters, so very short text must be a sure reading."""
    letters = sum(c.isalnum() for c in text)
    return letters > 0 and score >= (min_score if letters >= 4 else max(min_score, .93))


def make_ocr(threads=-1):
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR(intra_op_num_threads=threads)

    def respace(img, q, text):
        """The reader often drops spaces. Re-read word by word; keep the result only if the letters agree."""
        pad = .35 * (q[:, 1].max() - q[:, 1].min())  # the backdrop guess needs clear space around the letters
        x0, y0, x1, y1 = [int(v) for v in (*(q.min(0) - pad).clip(0), *(q.max(0) + pad).clip(0))]
        crop = img[y0:y1, x0:x1]
        words = word_gaps(crop) if crop.size else []
        if len(words) < 2:
            return text
        m = max(3, (y1 - y0) // 12)
        parts = []
        for a, b in words:
            read, _ = engine(crop[:, max(0, a - m):b + m + 1][..., ::-1], use_det=False, use_cls=False)
            parts.append(read[0][0].strip() if read else "")
        joined = " ".join(parts)
        return joined if joined.replace(" ", "") == text.replace(" ", "") else text

    def ocr(frame, min_score):
        k = min(1, 1280 / max(frame.shape[:2]))
        small = cv2.resize(frame, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else frame
        found, _ = engine(small[..., ::-1])
        out = []
        for quad, text, score in found or []:
            q = np.array(quad) / k
            if is_text(text, float(score), min_score):
                text = text.strip()
                if " " not in text:
                    text = respace(small, np.array(quad), text)
                out.append({"text": text, "score": float(score),
                            "box": [*q.min(0).tolist(), *q.max(0).tolist()]})
        return out
    return ocr


class Readers:
    """Reads text in several frames at once. Each worker has its own reader; results do not depend on order."""

    def __init__(self):
        cores = os.cpu_count() or 2
        self.n = max(1, min(4, cores // 4))
        self.pool = ThreadPoolExecutor(self.n)
        self.local, self.threads = threading.local(), max(1, cores // (2 * self.n))
        self.waiting = deque()

    def _read(self, frame, min_score):
        if not hasattr(self.local, "ocr"):
            self.local.ocr = make_ocr(self.threads)
        return self.local.ocr(frame, min_score)

    def submit(self, frame, min_score):
        while len(self.waiting) >= 2 * self.n:  # do not pile up whole frames in memory
            self.waiting.popleft().result()
        job = self.pool.submit(self._read, frame, min_score)
        self.waiting.append(job)
        return job


def analyse(src, info, step, min_score):
    readers = Readers()
    thumbs, samples, last, frame, i = [], {}, None, None, -1
    for i, frame in enumerate(media.read_frames(src, info)):
        thumbs.append(cv2.resize(frame, (96, 96), interpolation=cv2.INTER_AREA))
        # Sample on a grid, and also straight after any big jump, so no shot goes unread.
        jump = i and np.abs(thumbs[-1].astype(int) - thumbs[-2]).mean() > 6
        if i % step == 0 or jump:
            samples[i] = readers.submit(frame, min_score)
        last = frame.copy()
    if last is None:
        raise ValueError("no frames could be decoded")
    if i not in samples:
        samples[i] = readers.submit(last, min_score)
    samples = {t: job.result() for t, job in samples.items()}
    readers.pool.shutdown()
    return find_cuts(thumbs), samples, i + 1


def track_text(samples, cuts, total):
    """Join sightings of the same words in one shot into one item with a start, end and path."""
    ends = cuts[1:] + [total]
    items = []
    for s, e in zip(cuts, ends):
        times = [t for t in sorted(samples) if s <= t < e]
        live = []
        for n, t in enumerate(times):
            used = set()
            for det in samples[t]:
                x0, y0, x1, y1 = det["box"]
                best, best_score = None, 0
                for it in live:
                    pt, pb = it["path"][-1]
                    if id(it) in used or pt != (times[n - 1] if n else None):
                        continue
                    same = difflib.SequenceMatcher(None, it["best"]["text"], det["text"]).ratio()
                    gap = np.hypot((pb[0] + pb[2] - x0 - x1) / 2, (pb[1] + pb[3] - y0 - y1) / 2)
                    if same >= .6 and gap < 6 * (y1 - y0) and same > best_score:
                        best, best_score = it, same
                if best is None:
                    best = {"path": [], "best": det, "start": times[n - 1] + 1 if n else s}
                    live.append(best)
                    items.append(best)
                used.add(id(best))
                best["path"].append((t, det["box"]))
                best["end"] = times[n + 1] if n + 1 < len(times) else e
                # Prefer the surest reading, but never swap a spaced reading for the same letters run together.
                old, new = best["best"], det
                if old["text"].replace(" ", "") == new["text"].replace(" ", ""):
                    better = (new["text"].count(" "), new["score"]) > (old["text"].count(" "), old["score"])
                else:
                    better = new["score"] > old["score"]
                if better:
                    best["best"] = new
    return items


def box_at(item, t, w, h):
    ts = [p[0] for p in item["path"]]
    b = [np.interp(t, ts, [p[1][k] for p in item["path"]]) for k in range(4)]
    pad = max(6, .35 * (b[3] - b[1]))
    x0, y0 = max(0, int(b[0] - pad)), max(0, int(b[1] - pad))
    return x0, y0, min(w, int(b[2] + pad) + 1), min(h, int(b[3] + pad) + 1)


# ---------- split text from what is behind it ----------

def backdrop_guess(roi):
    """Smooth guess at the backdrop, blended in from the four edges of the box."""
    f = cv2.GaussianBlur(roi, (0, 0), 3).astype(np.float32)
    h, w = f.shape[:2]
    y = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :, None]
    return ((f[:1] * (1 - y) + f[-1:] * y) + (f[:, :1] * (1 - x) + f[:, -1:] * x)) / 2


def segment(roi, d8, otsu, core):
    """Pixels that belong to the letters, with their outlines and soft edges.

    Letters share a colour, so find the main ink colour and take what stands out right around it. Then add
    letters in a second colour: strong, separate regions that do not run off the edge of the box, as scenery
    does. Chosen by measurement: it beat a plain threshold on detailed backdrops, and GrabCut lost the
    outlines of outlined text."""
    r = max(2, round(roi.shape[0] * .03))

    def grow(m, k):
        return cv2.dilate(m.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))) > 0

    soft = d8 > max(18, .4 * otsu)
    lab = cv2.cvtColor(roi, cv2.COLOR_RGB2LAB).astype(np.float32)
    ink = core & (np.linalg.norm(lab - np.median(lab[core], axis=0), axis=2) < 40)
    near = grow(ink, 2 * r)
    n, regions, stats, _ = cv2.connectedComponentsWithStats((core & ~near).astype(np.uint8), connectivity=8)
    x, y, w, h, area = stats.T
    second = (x > 0) & (y > 0) & (x + w < roi.shape[1]) & (y + h < roi.shape[0]) & (area >= 8)
    second[0] = False
    return grow(soft & (near | grow(second[regions], 2 * r)), r).astype(np.uint8)


def fill(roi, mask):
    """Guess the backdrop behind the letters. Returns (clean picture, mask of what was replaced)."""
    h, w = mask.shape
    r = max(4, round(h * .08))
    wide = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
    y, x = np.nonzero(wide == 0)
    if len(x) >= 200:
        # Plain or gradient backdrop: compression stains the pixels next to letters, which would leave a
        # ghost, so fit a smooth surface to the clean pixels further out.
        def terms(x, y):
            u, v = x / w - .5, y / h - .5
            return np.stack([np.ones_like(u), u, v, u * v, u * u, v * v], axis=-1).astype(np.float32)
        pick = slice(None, None, max(1, len(x) // 3000))
        a, b = terms(x[pick], y[pick]), roi[y[pick], x[pick]].astype(np.float32)
        fit = np.linalg.lstsq(a, b, rcond=None)[0]
        if np.percentile(np.abs(a @ fit - b).max(1), 98) < 5:
            clean, (y, x) = roi.copy(), np.nonzero(wide)
            clean[y, x] = np.rint(terms(x, y) @ fit).clip(0, 255)
            return clean, wide
    return cv2.inpaint(roi, mask, 3, cv2.INPAINT_TELEA), mask


def split(roi):
    """Return (clean, layer): layer over clean equals roi exactly, or (None, None) if there is no text."""
    dist = np.linalg.norm(roi.astype(np.float32) - backdrop_guess(roi), axis=2)
    d8 = np.clip(dist, 0, 255).astype(np.uint8)
    otsu = cv2.threshold(d8, 0, 255, cv2.THRESH_OTSU)[0]
    core = d8 > max(24, otsu)
    if core.sum() < 8:
        return None, None
    mask = segment(roi, d8, otsu, core)
    if mask.all() or not mask.any():
        return None, None
    clean, mask = fill(roi, mask)

    o, b = roi.astype(np.float32), clean.astype(np.float32)
    ink = np.median(o[core], axis=0)
    line = ink - b
    a = np.clip(((o - b) * line).sum(2) / np.maximum((line ** 2).sum(2), 1), 0, 1)
    # Smallest alpha for which a real 0-255 colour can explain the pixel.
    need = np.where(o > b, (o - b) / np.maximum(255 - b, 1), (b - o) / np.maximum(b, 1)).max(2)
    a8 = np.ceil(np.maximum(a, need) * 255).clip(0, 255)
    a8[(roi == clean).all(2)] = 0
    af = np.maximum(a8, 1)[..., None] / 255
    colour = np.rint((o - (1 - af) * b) / af).clip(0, 255)
    layer = np.dstack([colour, a8]).astype(np.uint8)
    layer[a8 == 0] = 0
    # Rounding can leave a pixel off by one. Those become opaque original pixels.
    wrong = (media.over(clean, layer) != roi).any(2)
    layer[wrong] = np.dstack([roi, np.full(roi.shape[:2], 255, np.uint8)])[wrong]
    patch = np.dstack([clean, mask * 255])
    patch[mask == 0] = 0
    return patch, layer


def split_frame(t, frame, items):
    """Lift every item off one frame, top layer first. Returns one result per item."""
    h, w = frame.shape[:2]
    current, out = frame, []
    for it in items:
        x0, y0, x1, y1 = box_at(it, t, w, h)
        roi = current[y0:y1, x0:x1]
        patch, layer = split(roi) if roi.size else (None, None)
        if patch is not None:
            # What this item leaves behind is what the items below it see.
            if current is frame:
                current = frame.copy()
            current[y0:y1, x0:x1] = media.over(roi, patch)
        out.append((it, (x0, y0, x1, y1), patch, layer))
    return t, out


def extract(src, info, items, out):
    """Second pass: write a clean patch and a text layer for every item."""
    canvas = np.zeros((info["height"], info["width"], 4), np.uint8)

    def save(t, results):
        for it, (x0, y0, x1, y1), patch, layer in results:
            if t == it["start"]:
                it["w"] = [media.LayerWriter(out / it[k], info["width"], info["height"], info["fps"])
                           for k in ("clean_file", "text_file")]
                it["ink"], it["seen"] = 0, []
            for wr, img in zip(it["w"], (patch, layer)):
                if img is not None:
                    canvas[y0:y1, x0:x1] = img
                wr.write(canvas)
                canvas[y0:y1, x0:x1] = 0
            if layer is not None:
                solid = layer[..., 3] > 200
                if solid.any():
                    rgb = np.median(layer[solid][:, :3], axis=0)
                    # Letters only: solid pixels in the text colour, without stray specks.
                    ys, xs = np.nonzero(solid & (np.abs(layer[..., :3] - rgb).max(2) < 60))
                    if len(xs):
                        (l, r), (u, d) = np.percentile(xs, (.5, 99.5)), np.percentile(ys, (.5, 99.5))
                        it["seen"].append((t, x0 + l, y0 + u, x0 + r + 1, y0 + d + 1))
                    if solid.sum() > it["ink"]:
                        it["ink"] = int(solid.sum())
                        it["density"] = it["ink"] / max(1, (r - l + 1) * (d - u + 1))
                        it["rgb"] = rgb.astype(int).tolist()
            if t + 1 == it["end"]:
                for wr in it.pop("w"):
                    wr.close()

    # Frames are independent, so split them in parallel and write them in order.
    workers = max(1, min(8, (os.cpu_count() or 2) // 2))
    queue = deque()
    with ThreadPoolExecutor(workers) as pool:
        for t, frame in enumerate(media.read_frames(src, info)):
            now = sorted((it for it in items if it["start"] <= t < it["end"]), key=lambda it: -it["lane"])
            if now:
                queue.append(pool.submit(split_frame, t, frame, now))
            while len(queue) > 2 * workers:
                save(*queue.popleft().result())
        while queue:
            save(*queue.popleft().result())


def motion(it):
    """Resting ink box, and the few keyframes [frame, x, y] that describe how the text moves."""
    if not it.get("seen"):
        return [round(v) for v in it["best"]["box"]], [[it["start"], 0, 0]]
    seen = np.array(it["seen"], float)
    size = np.median(seen[:, 3:] - seen[:, 1:3], axis=0)
    centre = (seen[:, 1:3] + seen[:, 3:]) / 2
    rest = np.median(centre, axis=0)
    pts = np.column_stack([seen[:, 0], centre - rest])
    box = [*(rest - size / 2), *(rest + size / 2)]
    if np.abs(pts[:, 1:]).max() < 2.5:
        return [round(v) for v in box], [[it["start"], 0, 0]]

    def simplify(a, b):
        if b - a < 2:
            return [a]
        f = (pts[a:b + 1, 0] - pts[a, 0]) / (pts[b, 0] - pts[a, 0])
        off = np.abs(pts[a:b + 1, 1:] - (pts[a, 1:] + f[:, None] * (pts[b, 1:] - pts[a, 1:]))).max(1)
        k = a + int(off.argmax())
        return [a] if off.max() < 2.5 else simplify(a, k) + simplify(k, b)

    keep = simplify(0, len(pts) - 1) + [len(pts) - 1]
    return [round(v) for v in box], [[int(pts[k, 0]), round(pts[k, 1], 1), round(pts[k, 2], 1)] for k in keep]


# ---------- output ----------

def assign_lanes(items):
    """Items on screen together need separate tracks; others can share."""
    free = []
    for it in sorted(items, key=lambda it: it["start"]):
        lane = next((n for n, end in enumerate(free) if end <= it["start"]), len(free))
        if lane == len(free):
            free.append(0)
        free[lane] = it["end"]
        it["lane"] = lane
    return len(free)


def srt_time(frame, fps):
    ms = round(frame / fps * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def build(src, info, cuts, items, lanes, out, live):
    tl = Timeline(src.stem + (" (live text)" if live else ""), info)
    v1 = tl.track()
    for n, (s, e) in enumerate(zip(cuts, cuts[1:] + [info["frames"]]), 1):
        tl.clip(v1, f"Shot {n}", src, s, e, s, info["frames"], audio=info["audio"])
    # In each lane the clean patch sits directly under its text.
    for lane in range(lanes):
        mine = [it for it in items if it["lane"] == lane]
        clean, text = tl.track(), tl.track()
        for it in mine:
            label = it["best"]["text"]
            tl.clip(clean, f"CLEAN: {label}", out / it["clean_file"], it["start"], it["end"], alpha=True)
            if live:
                x0, y0, x1, y1 = it["best"]["box"]
                tl.text(text, label, it["start"], it["end"], round((y1 - y0) * .8),
                        it.get("rgb", [255, 255, 255]), ((x0 + x1) / 2, (y0 + y1) / 2))
            else:
                tl.clip(text, f"TEXT: {label}", out / it["text_file"], it["start"], it["end"], alpha=True)
    if info["audio"]:
        for ch in range(1, min(2, info["audio"]["channels"]) + 1):
            tl.clip(tl.track("audio"), "Original audio", src, 0, info["frames"], 0, info["frames"],
                    audio=info["audio"], audio_channel=ch)
    tl.write(out / ("timeline-live-text.xml" if live else "timeline.xml"))


def reverse(video, out, sample=.2, min_score=.6):
    t0 = time.time()
    info = media.probe(video)
    if info["avg_fps"] and abs(info["avg_fps"] / info["fps"] - 1) > .001:
        raise ValueError(f"variable frame rate video ({float(info['avg_fps']):.3f} average, "
                         f"{float(info['fps']):.3f} nominal). run.py converts these for you.")
    if info["transfer"] in ("smpte2084", "arib-std-b67"):
        raise ValueError("HDR video is not supported yet: layers are 8-bit SDR.")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty. Choose a new folder.")
    out = out.resolve()
    (out / "media").mkdir(parents=True, exist_ok=True)
    src = out / "media" / video.name
    shutil.copy2(video, src)

    cuts, samples, info["frames"] = analyse(src, info, max(1, round(sample * float(info["fps"]))), min_score)
    items = track_text(samples, cuts, info["frames"])
    lanes = assign_lanes(items)
    for n, it in enumerate(items, 1):
        it["clean_file"], it["text_file"] = f"media/text{n:03}-clean.mov", f"media/text{n:03}.mov"
    extract(src, info, items, out)
    for live in (False, True):
        build(src, info, cuts, items, lanes, out, live)

    ordered = sorted(items, key=lambda it: it["start"])
    (out / "captions.srt").write_text("\n".join(
        f"{n}\n{srt_time(it['start'], info['fps'])} --> {srt_time(it['end'], info['fps'])}\n{it['best']['text']}\n"
        for n, it in enumerate(ordered, 1)), encoding="utf-8")
    (out / "project.json").write_text(json.dumps({
        "source": f"media/{src.name}", "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
        "width": info["width"], "height": info["height"],
        "fps": str(info["fps"]), "frames": info["frames"], "cuts": cuts,
        "text": [{"text": it["best"]["text"], "start": it["start"], "end": it["end"],
                  "box": [round(v) for v in it["best"]["box"]], "rgb": it.get("rgb"),
                  "lane": it["lane"], "weight": 900 if it.get("density", 0) > .5 else 700 if it.get("density", 0) > .28 else 400,
                  **dict(zip(("ink", "path"), motion(it))),
                  "layer": it["text_file"], "clean": it["clean_file"]} for it in ordered],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{info['frames']} frames, {len(cuts)} shots, {len(items)} text layers in {time.time() - t0:.1f}s -> {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True, help="new or empty folder")
    ap.add_argument("--sample", type=float, default=.2, help="seconds between text reads (default 0.2)")
    ap.add_argument("--min-score", type=float, default=.6, help="ignore text read with less confidence")
    a = ap.parse_args()
    try:
        reverse(a.video, a.out, a.sample, a.min_score)
    except (ValueError, RuntimeError) as e:
        sys.exit(f"Failed: {e}")


if __name__ == "__main__":
    main()
