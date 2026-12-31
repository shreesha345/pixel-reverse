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

def unexplained(thumbs):
    """How much of each frame cannot be the frame before it, moved. Motion scores low, a new shot scores high."""
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
    y, x = np.mgrid[:thumbs[0].shape[0], :thumbs[0].shape[1]].astype(np.float32)
    out = []
    for a, b in zip(thumbs, thumbs[1:]):
        if np.array_equal(a, b):
            out.append(0.)
            continue
        f = flow.calc(cv2.cvtColor(b, cv2.COLOR_RGB2GRAY), cv2.cvtColor(a, cv2.COLOR_RGB2GRAY), None)
        moved = cv2.remap(a, x + f[..., 0], y + f[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        out.append(min(np.abs(moved.astype(int) - b).mean(), np.abs(a.astype(int) - b).mean()))
    return np.array(out)


def find_cuts(thumbs):
    """Frame numbers where a new shot starts: a change that motion cannot explain, far above its neighbours."""
    cuts = [0]
    if len(thumbs) < 2:
        return cuts
    d = unexplained(thumbs)
    for i, v in enumerate(d):
        near = np.sort(np.concatenate([d[max(0, i - 5):i], d[i + 1:i + 6]]))
        # The second largest neighbour, so that another cut close by does not hide this one.
        usual = near[-2] if len(near) > 1 else 0
        if v > 5 and v > 1.8 * (usual + 1) and v >= near.max(initial=0) * .8 and i + 1 - cuts[-1] >= 2:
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

    def _read(self, frame, min_score, prepare):
        if not hasattr(self.local, "ocr"):
            self.local.ocr = make_ocr(self.threads)
        return self.local.ocr(prepare(frame) if prepare else frame, min_score)

    def submit(self, frame, min_score, prepare=None):
        """Read one frame, or what prepare(frame) makes of it."""
        while len(self.waiting) >= 2 * self.n:  # do not pile up whole frames in memory
            self.waiting.popleft().result()
        job = self.pool.submit(self._read, frame, min_score, prepare)
        self.waiting.append(job)
        return job


def analyse(src, info, step, min_score, readers):
    thumbs, samples, last, frame, i = [], {}, None, None, -1
    for i, frame in enumerate(media.read_frames(src, info)):
        thumbs.append(cv2.resize(frame, (96, 96), interpolation=cv2.INTER_AREA))
        if i % step == 0:
            samples[i] = readers.submit(frame, min_score)
        last = frame.copy()
    if last is None:
        raise ValueError("no frames could be decoded")
    if i not in samples:
        samples[i] = readers.submit(last, min_score)
    samples = {t: job.result() for t, job in samples.items()}
    cuts, total = find_cuts(thumbs), i + 1
    # Read again at the ends of every shot, and halfway where text appears, disappears or moves fast. Then keep
    # halving where a path curves, so that every position between two readings can be trusted.
    small, more = .02 * info["height"], {f for c in cuts[1:] for f in (c - 1, c)}
    more |= unsettled(track_text(samples, cuts, total), samples, cuts, small)
    for _ in range(5):
        more -= samples.keys()
        if not more:
            break
        jobs = {t: readers.submit(f, min_score) for t, f in media.pick_frames(src, info, more)}
        samples.update({t: job.result() for t, job in jobs.items()})
        more = curved(track_text(samples, cuts, total), small)
    return cuts, samples, total


def curved(items, small):
    """Frames next to a reading that is far off the straight line between its neighbours."""
    out = set()
    for it in items:
        path = it["path"]
        for (a, p), (m, q), (b, r) in zip(path, path[1:], path[2:]):
            f = (m - a) / (b - a)
            if q[3] - q[1] >= small and np.abs(np.array(p) * (1 - f) + np.array(r) * f - q).max() > .2 * (q[3] - q[1]):
                out |= {(a + m) // 2, (m + b) // 2}
    return out


def unsettled(items, samples, cuts, small):
    """Frames worth reading: halfway through every gap over 2 frames in which some text changed. Small print is skipped."""
    times, out = sorted(samples), set()
    before = dict(zip(times[1:], times))
    after = dict(zip(times, times[1:]))

    def half(a, b):
        if a is not None and b is not None and b - a > 2 and not any(a < c <= b for c in cuts):
            out.add((a + b) // 2)
    for it in items:
        path = it["path"]
        if np.median([b[3] - b[1] for _, b in path]) < small:
            continue
        half(before.get(path[0][0]), path[0][0])
        half(path[-1][0], after.get(path[-1][0]))
        for (a, p), (b, q) in zip(path, path[1:]):
            if np.abs(np.subtract(p, q)).max() > .5 * (q[3] - q[1]):
                half(a, b)
    return out


def letters(text):
    return "".join(c for c in text.lower() if c.isalnum())


def shared(a, b):
    """How much of box a lies inside box b, from 0 to 1."""
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h) / max(1, (a[2] - a[0]) * (a[3] - a[1]))


def same_text(it, det, t=None):
    """How sure we are that a new sighting is this item again, or 0. Compares with the sighting nearest to frame t."""
    n = -1 if t is None else min(range(len(it["path"])), key=lambda k: abs(it["path"][k][0] - t))
    old, new = it["path"][n][1], det["box"]
    a, b = letters(it["reads"][n]["text"]), letters(det["text"])
    alike = difflib.SequenceMatcher(None, a, b, autojunk=False)
    h0, h1 = old[3] - old[1], new[3] - new[1]
    gap = np.hypot((old[0] + old[2] - new[0] - new[2]) / 2, (old[1] + old[3] - new[1] - new[3]) / 2)
    overlap = max(shared(old, new), shared(new, old))
    if alike.ratio() >= .6 and gap < 6 * h1:
        return 1 + alike.ratio() + overlap
    # Words that fade in one by one, or are partly hidden: one reading is a piece of the other, in the same place.
    common = sum(m.size for m in alike.get_matching_blocks()) / max(1, min(len(a), len(b)))
    if common >= .7 and overlap >= .5 and .5 < h1 / max(1, h0) < 2:
        return common + overlap
    # A misreading in exactly the same place.
    if alike.ratio() >= .45 and min(shared(old, new), shared(new, old)) >= .7:
        return alike.ratio() + overlap - .5
    return 0


def best_reading(reads):
    """The reading with the most support. Longer ones count for more, as they hold the whole phrase."""
    votes = {}
    for d in reads:
        votes.setdefault(letters(d["text"]), []).append(d)
    most = max(votes.values(), key=lambda v: sum(d["score"] for d in v) * len(letters(v[0]["text"])))
    # The reader often drops spaces and now and then invents one, so a space needs more than a third of the readings.
    def spaces(d):
        words = d["text"].split()
        return {len(letters("".join(words[:n]))) for n in range(1, len(words))}
    split = [spaces(d) for d in most]
    real = {at for at in set().union(*split) if sum(at in s for s in split) > len(most) / 3}
    return max(zip(most, split), key=lambda m: (-len(m[1] ^ real), m[0]["score"]))[0]


def steady(path):
    """Replace a box that is wildly bigger or smaller than two neighbours that agree with each other.

    Blurred frames make the reader report boxes as big as the screen."""
    out = list(path)
    for n in range(1, len(path) - 1):
        (a, p), (t, q), (b, r) = out[n - 1], path[n], path[n + 1]
        before, now, after = (max(1, v[3] - v[1]) for v in (p, q, r))
        if max(before, after) < 1.6 * min(before, after) and not min(before, after) / 2 < now < 2 * max(before, after):
            f = (t - a) / (b - a)
            out[n] = (t, [u + (v - u) * f for u, v in zip(p, r)])
    return out


def complete(it):
    """Where only a piece of the phrase was read, widen the box to where the whole phrase must be."""
    it["path"] = steady([(t, d["box"]) for (t, _), d in zip(it["path"], it["reads"])])
    whole = letters(it["best"]["text"])
    full = [n for n, d in enumerate(it["reads"]) if len(letters(d["text"])) >= .85 * len(whole)]
    if not full or len(full) == len(it["reads"]):
        return
    times = [it["path"][n][0] for n in full]
    for n, d in enumerate(it["reads"]):
        (t, box), piece = it["path"][n], letters(d["text"])
        if n in full:
            continue
        if times[0] < t < times[-1]:
            guess = [np.interp(t, times, [it["path"][k][1][c] for k in full]) for c in range(4)]
        else:
            like = it["path"][min(full, key=lambda k: abs(it["path"][k][0] - t))][1]
            wide = (like[2] - like[0]) * min(1.5, max(.67, (box[3] - box[1]) / max(1, like[3] - like[1])))
            if whole.startswith(piece[:3]):
                guess = [box[0], box[1], box[0] + wide, box[3]]
            elif whole.endswith(piece[-3:]):
                guess = [box[2] - wide, box[1], box[2], box[3]]
            else:
                continue
        it["path"][n] = (t, [min(box[0], guess[0]), min(box[1], guess[1]), max(box[2], guess[2]), max(box[3], guess[3])])


def track_text(samples, cuts, total):
    """Join sightings of the same words in one shot into one item with a start, end and path."""
    items = []
    for s, e in zip(cuts, cuts[1:] + [total]):
        times = [t for t in sorted(samples) if s <= t < e]
        live = []
        for n, t in enumerate(times):
            # Fading or half hidden text can go unread for a moment, so remember it for two reads.
            live = [it for it in live if it["n"] >= n - 3]
            pairs = sorted(((same_text(it, d) - .3 * (n - 1 - it["n"]), i, k) for i, it in enumerate(live)
                            for k, d in enumerate(samples[t])), reverse=True)
            found, taken = {}, set()
            for score, i, k in pairs:
                if score > 0 and i not in taken and k not in found:
                    found[k] = live[i]
                    taken.add(i)
            for k, det in enumerate(samples[t]):
                it = found.get(k)
                if it is None:
                    it = {"path": [], "reads": [], "start": times[n - 1] + 1 if n else s}
                    live.append(it)
                    items.append(it)
                it["path"].append((t, det["box"]))
                it["reads"].append(det)
                it["n"] = n
                it["end"] = times[n + 1] if n + 1 < len(times) else e
    for it in items:
        it["best"] = best_reading(it["reads"])
        complete(it)

    # Drop pieces of a line that a longer-lived item already covers.
    def covered(it, by):
        return (by is not it and by["start"] <= it["start"] and it["end"] <= by["end"]
                and (by["end"] - by["start"], len(by["best"]["text"])) > (it["end"] - it["start"], len(it["best"]["text"]))
                and all(shared(b, box_between(by, t)) >= .8 for t, b in it["path"]))
    # One sighting of something tiny in a longer shot is a misreading. If it is not, the rehearsal finds it.
    def fluke(it):
        (x0, y0, x1, y1) = it["path"][0][1]
        alone = len(it["path"]) == 1 and any(s <= it["start"] and it["end"] < e or s < it["start"] and it["end"] <= e
                                             for s, e in zip(cuts, cuts[1:] + [total]))
        return alone and len(letters(it["best"]["text"])) < 4
    return [it for it in items if not fluke(it) and not any(covered(it, by) for by in items)]


def box_between(item, t):
    ts = [p[0] for p in item["path"]]
    return [np.interp(t, ts, [p[1][k] for p in item["path"]]) for k in range(4)]


def box_at(item, t, w, h):
    b = box_between(item, t)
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


def segment(roi, d8, otsu, core, strong=False):
    """Pixels that belong to the letters, with their outlines and soft edges.

    Letters share a colour, so find the main ink colour and take what stands out right around it. Then add
    letters in a second colour: strong, separate regions that do not run off the edge of the box, as scenery
    does. Chosen by measurement: it beat a plain threshold on detailed backdrops, and GrabCut lost the
    outlines of outlined text."""
    r = max(2, round(roi.shape[0] * .03))

    def grow(m, k):
        return cv2.dilate(m.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))) > 0

    if strong:  # the normal way left readable traces, so take everything that stands out
        return grow(d8 > max(10, .25 * otsu), 2 * r).astype(np.uint8)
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
    r = max(5, round(h * .11))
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
        y, x = np.nonzero(wide)
        guess = terms(x, y) @ fit
        # Far from any clean pixel the surface can shoot off, so it may not leave the range of what was seen.
        if (np.percentile(np.abs(a @ fit - b).max(1), 98) < 5
                and (guess > b.min(0) - 12).all() and (guess < b.max(0) + 12).all()):
            clean = roi.copy()
            clean[y, x] = np.rint(guess).clip(0, 255)
            return clean, wide
    # Blurred or rolling backdrop: the same idea with slow waves, checked on pixels the fit has not seen.
    near = cv2.dilate(mask, ellipse(2))
    y, x = np.nonzero(near == 0)
    if len(x) >= 1000:
        across, down = np.arange(max(4, min(12, round(3 * w / h)))), np.arange(4)

        def waves(x, y):
            a, b = (np.cos(np.pi * (v[:, None] + .5) / n * k) for v, n, k in ((x, w, across), (y, h, down)))
            return (a[:, :, None] * b[:, None, :]).reshape(len(x), -1).astype(np.float32)
        pick = np.random.default_rng(0).permutation(len(x))[:4000]
        a, b = waves(x[pick], y[pick]), roi[y[pick], x[pick]].astype(np.float32)
        used, held = slice(None, None, 2), slice(1, None, 2)
        m = a[used]
        fit = np.linalg.solve(m.T @ m + 1e-4 * len(m) * np.eye(m.shape[1], dtype=np.float32), m.T @ b[used])
        ys, xs = np.nonzero(near)
        guess = waves(xs, ys) @ fit
        # Compression noise alone reads up to 6.5 here, while the true error stays near 1.
        if (np.percentile(np.abs(a[held] @ fit - b[held]).max(1), 98) < 8
                and (guess > b.min(0) - 12).all() and (guess < b.max(0) + 12).all()):
            clean = roi.copy()
            clean[ys, xs] = np.rint(guess).clip(0, 255)
            return clean, near
    # Video stores colour at half the detail of brightness, so letters can stain the colour further out than they
    # change the brightness. Then repair the colour from further away, and keep the brightness as it is.
    near, far = cv2.dilate(mask, ellipse(1)), cv2.dilate(mask, ellipse(4))
    light = cv2.inpaint(roi, mask, 3, cv2.INPAINT_TELEA)
    if far.all():
        return light, mask
    solid = cv2.erode(mask, ellipse(2))
    colour, guess = (cv2.cvtColor(v, cv2.COLOR_RGB2YCrCb)[..., 1:].astype(np.float32) for v in (roi, cv2.inpaint(roi, far, 3, cv2.INPAINT_TELEA)))
    line = np.median(colour[solid > 0 if solid.any() else mask > 0], axis=0) - guess
    lean = ((colour - guess) * line).sum(2) / np.maximum(np.linalg.norm(line, axis=2), 1)
    ring = (near > 0) & (mask == 0)
    if not ring.any() or lean[ring].mean() < 4:  # measured: 6 and up for real stains, under 2.5 without
        return light, mask
    light = cv2.cvtColor(light, cv2.COLOR_RGB2YCrCb)
    light[..., 1:] = cv2.cvtColor(cv2.inpaint(roi, near, 3, cv2.INPAINT_TELEA), cv2.COLOR_RGB2YCrCb)[..., 1:]
    return np.where(near[..., None] > 0, cv2.cvtColor(light, cv2.COLOR_YCrCb2RGB), roi), near


HARDEST = 4


def ellipse(k):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))


def find_strokes(roi, margin=0):
    """Letters are thin strokes in one colour, spread along the line. Objects behind them are not.

    Returns (mask, core) like find_letters, or (None, None) when no colour fits that description well."""
    h, w = roi.shape[:2]
    k = 110 / h if h > 140 else 1
    small = cv2.resize(roi, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC) if k != 1 else roi
    inks, outline = pick_strokes(small)
    if not inks:
        return None, None

    def full(m, spread):
        m = cv2.dilate(m.astype(np.uint8), ellipse(spread))
        return (cv2.resize(m, (w, h), interpolation=cv2.INTER_NEAREST) if k != 1 else m) > 0
    # Which strokes are letters was decided on the small copy. Their exact edges come from the full picture.
    lab = cv2.cvtColor(roi, cv2.COLOR_RGB2LAB).astype(np.float32)
    core = np.zeros((h, w), bool)
    for ink, colour in inks:
        core |= full(ink, 1) & (np.linalg.norm(lab - colour, axis=2) < 24) if k != 1 else ink
    if core.sum() < 8:
        return None, None
    r = max(2, round(h * .03))
    mask = cv2.dilate(core.astype(np.uint8), ellipse(max(2, round(r * .7))))
    if outline is not None:
        mask |= cv2.dilate(full(outline, 0).astype(np.uint8), ellipse(r))
    if margin:  # soft shadows and glows reach further than the letters
        mask = cv2.dilate(mask, ellipse(max(2, round(h * margin))))
    return (None, None) if mask.all() else (mask, core)


def pick_strokes(roi):
    """The letters in a small picture: ([(pixels, colour), ...], outline or None)."""
    h, w = roi.shape[:2]
    tall = h / 1.7  # the box is the text with .35 of its height added on each side
    wide = ellipse(max(2, round(.21 * tall)))
    thin = np.maximum(cv2.morphologyEx(roi, cv2.MORPH_TOPHAT, wide), cv2.morphologyEx(roi, cv2.MORPH_BLACKHAT, wide)).max(2)
    strong = thin > max(24, .4 * cv2.threshold(thin, 0, 255, cv2.THRESH_OTSU)[0])
    if strong.sum() < 8:
        return [], None
    lab = cv2.cvtColor(roi, cv2.COLOR_RGB2LAB).astype(np.float32)
    band = np.zeros((h, w), bool)
    band[round(.12 * h):h - round(.12 * h)] = True

    def of_colour(colour):
        """Pixels of this colour that form letter-sized strokes, and how much this looks like text."""
        apart = np.linalg.norm(lab - colour, axis=2)
        same = apart < 24
        n, parts, stats, _ = cv2.connectedComponentsWithStats(same.astype(np.uint8), connectivity=8)
        x, y, pw, ph, area = stats.T
        hits = np.bincount(parts.ravel(), (strong & same).ravel(), n) / np.maximum(area, 1)
        thick = np.zeros(n)
        np.maximum.at(thick, parts.ravel(), cv2.distanceTransform(same.astype(np.uint8), cv2.DIST_L2, 3).ravel())
        good = (hits > .45) & (area >= 4) & (ph < 1.35 * tall) & (thick < max(3, .2 * tall))
        good[0] = False
        ink = good[parts]
        columns = cv2.dilate((ink & band).any(0).astype(np.uint8)[None], np.ones((1, max(3, round(.5 * tall))), np.uint8)).mean()
        # Letters end sharply. A slice of a gradient fades into the next one.
        body = ink.astype(np.uint8)
        ring = (cv2.dilate(body, ellipse(3)) > 0) & (cv2.dilate(body, ellipse(2)) == 0) & ~same
        sharp = (apart[ring] > 34).mean() if ring.any() else 0
        # Something big behind the text may share its colour, so that counts against it only a little.
        other = same & band & ~ink
        big = (thick >= max(3, .2 * tall))[parts] & other
        rest = other.sum() - .8 * big.sum()
        # Letters have one flat colour. Texture is a mix.
        plain = (apart[ink] < 12).mean() if ink.any() else 0
        pure = plain * sharp ** 2 * ink.sum() / max(1, ink.sum() + rest)
        return ink, columns ** 2 * pure, pure

    # The most common stroke colours, each one distinct from the others.
    pixels, best = lab[strong & band], []
    for _ in range(5):
        if len(pixels) < 8:
            break
        bins = (pixels // 10).astype(np.int64) @ (676, 26, 1)
        top = int(np.bincount(bins).argmax())
        near = pixels[np.abs(pixels - (np.array([top // 676, top // 26 % 26, top % 26]) * 10 + 5)).max(1) < 12]
        colour = np.median(near, axis=0)
        best.append((*of_colour(colour), colour))
        pixels = pixels[np.linalg.norm(pixels - colour, axis=1) > 24]
    best.sort(key=lambda b: -b[1])
    if not best or best[0][1] < .3:
        return [], None
    inks, core = [(best[0][0], best[0][3])], best[0][0].copy()
    # A word in a second colour, or one still fading in, stands where the first colour has no letters.
    # The soft edges of a bright word have the colour of a dimmer one, so one that is clearly letters counts anyway.
    for ink, score, pure, colour in best[1:]:
        taken = cv2.dilate((core & band).any(0).astype(np.uint8)[None], np.ones((1, 5), np.uint8))[0] > 0
        columns = (ink & band).any(0)
        apart = pure > .2 and columns.sum() > .4 * tall and (columns & ~taken).sum() > .6 * columns.sum()
        if apart or pure > .6 and score > .3:
            core |= ink
            inks.append((ink, colour))
    r = max(2, round(h * .03))
    letters_only = core.astype(np.uint8)
    soft = cv2.dilate(letters_only, ellipse(max(2, round(r * .7))))
    # An outline or shadow follows the letters all the way round, in a colour the backdrop does not have there.
    around = cv2.dilate(letters_only, ellipse(2 * r + 1))
    beyond = cv2.inpaint(roi, around, 3, cv2.INPAINT_TELEA)
    differs = np.abs(roi.astype(int) - beyond).max(2) > 26
    ring = (cv2.dilate(soft, ellipse(1)) > 0) & (soft == 0)
    outlined = ring.any() and differs[ring].mean() > .6
    return inks, (around > 0) & differs if outlined else None


def find_letters(roi, strength=0):
    """Return (mask, core) for the text in a box, or (None, None) if there is none."""
    if strength < 2:
        mask, core = find_strokes(roi, .08 * strength)
        if mask is not None:
            return mask, core
    dist = np.linalg.norm(roi.astype(np.float32) - backdrop_guess(roi), axis=2)
    d8 = np.clip(dist, 0, 255).astype(np.uint8)
    otsu = cv2.threshold(d8, 0, 255, cv2.THRESH_OTSU)[0]
    core = d8 > max(24, otsu)
    if core.sum() < 8:
        return None, None
    mask = segment(roi, d8, otsu, core, strength > 2)
    return (None, None) if mask.all() or not mask.any() else (mask, core)


def split(roi, strength=0, others=None, found=None):
    """Return (clean, layer): layer over clean equals roi exactly, or (None, None) if there is no text.

    others marks letters of other texts in this box: they are left alone. strength 0 takes thin strokes of one
    colour, 1 their soft shadow too, 2 what stands out in the main colour, 3 everything that stands out, 4 the whole box."""
    if strength == 0 and found is not None and others is not None and others.any():
        mask, core = found[0].astype(np.uint8), found[1]  # already worked out together with the texts around it
    elif others is not None and others.any() and not others.all():
        mask, core = find_letters(fill(roi, others)[0], strength)
    else:
        others, (mask, core) = None, find_letters(roi, strength)
    if mask is None and strength < HARDEST:
        return None, None
    if strength == HARDEST:
        h, w = roi.shape[:2]
        edge = max(2, h // 12)
        far = np.minimum.outer(np.minimum(np.arange(h), np.arange(h)[::-1]), np.minimum(np.arange(w), np.arange(w)[::-1]))
        blend = np.clip(far / edge, 0, 1)[..., None]
        clean = np.rint(backdrop_guess(roi) * blend + roi * (1 - blend)).clip(0, 255).astype(np.uint8)
        mask = (far > 0).astype(np.uint8)
        core = np.linalg.norm(roi.astype(np.float32) - clean, axis=2) > 24 if core is None else core
        if not core.any():
            return None, None
    elif others is None:
        clean, mask = fill(roi, mask)
    else:
        own = mask
        clean, mask = fill(roi, own | others)
        # Each pixel goes to the nearest letter, so texts that touch share the patch between them.
        away = [cv2.distanceTransform(1 - m, cv2.DIST_L2, 5) for m in (own, others)]
        mask = (mask > 0) & (away[0] <= away[1])
        clean = np.where(mask[..., None], clean, roi)
        mask = mask.astype(np.uint8)
        core = core & (own > 0)
        if not mask.any() or not core.any():
            return None, None

    o, b = roi.astype(np.float32), clean.astype(np.float32)
    ink = np.median(o[core], axis=0)
    line = ink - b
    a = np.clip(((o - b) * line).sum(2) / np.maximum((line ** 2).sum(2), 1), 0, 1)
    if strength > 2:
        # More than letters was replaced here. Only what has the colour of the letters belongs on their layer;
        # the rest gets the least it takes to put the original pixels back.
        a[cv2.dilate((core & (np.linalg.norm(o - ink, axis=2) < 70)).astype(np.uint8), np.ones((3, 3), np.uint8)) == 0] = 0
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


def strength_at(it, t):
    """How strongly to lift this item here: as strongly as its nearest rehearsed frame needed."""
    known = it.get("strength")
    return known[min(known, key=lambda k: (abs(k - t), k))] if known else 0


def reach(frame, box, others):
    """Widen a box to take in letters the reader missed: same colour, same line, right next to the ones it read."""
    x0, y0, x1, y1 = box
    fh, w = frame.shape[:2]
    tall = (y1 - y0) / 1.7  # the box already has .35 of the text height on each side
    if tall < .02 * fh:
        return box
    far = int(1.5 * tall)
    a, b = max(0, x0 - far), min(w, x1 + far)
    for c, d, e, f in others:  # never into another text
        if d < y1 and f > y0:
            a, b = max(a, e) if e <= x0 else a, min(b, c) if c >= x1 else b
    area = frame[y0:y1, a:b]
    k = min(1, 110 / area.shape[0])
    inks, _ = pick_strokes(cv2.resize(area, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else area)
    if not inks:
        return box
    inside = round((x0 - a) * k), round((x1 - a) * k)
    columns = inks[0][0].any(0)
    if columns[inside[0]:inside[1]].mean() < .3:
        return box
    gap, out = max(2, round(.3 * tall * k)), []
    for x, step, stop in ((inside[0], -1, 0), (inside[1], 1, len(columns))):
        edge, blank = x, 0
        while x != stop and blank <= gap:
            x += step
            hit = 0 <= x < len(columns) and columns[x]
            edge, blank = (x, 0) if hit else (edge, blank + 1)
        out.append(edge)
    pad = .35 * tall if out[0] < inside[0] else 0, .35 * tall if out[1] > inside[1] else 0
    return max(0, round(min(x0, a + out[0] / k - pad[0]))), y0, min(w, round(max(x1, a + out[1] / k + pad[1]))), y1


def split_frame(t, frame, items):
    """Lift every item off one frame. Returns one (item, box, patch, layer) per item.

    Every layer puts back exactly what its own patch hides, so items can be hidden one by one."""
    h, w = frame.shape[:2]
    boxes = [box_at(it, t, w, h) for it in items]
    boxes = [reach(frame, b, boxes[:n] + boxes[n + 1:]) if b[2] > b[0] and b[3] > b[1] else b for n, b in enumerate(boxes)]
    rois = [frame[y0:y1, x0:x1] for x0, y0, x1, y1 in boxes]
    near = [[k for k, b in enumerate(boxes) if k != n and shared(a, b) > 0] for n, a in enumerate(boxes)]
    # Which text a pixel belongs to, where boxes overlap: the line whose middle is nearest.
    letters_in, solid_in = {}, {}
    for n in {n for n, others in enumerate(near) if others}:
        x0, y0, x1, y1 = boxes[n]
        mask, core = find_letters(rois[n]) if rois[n].size else (None, None)
        if mask is None:
            continue
        gy, gx = np.mgrid[y0:y1, x0:x1].astype(np.float32)

        def far(k):
            a, b, c, d = box_between(items[k], t)
            return np.maximum(np.abs(gy - (b + d) / 2) / max(1, d - b), np.abs(gx - (a + c) / 2) / max(1, c - a))
        # Decide letter by letter, on the solid parts, as the soft edges of touching lines run together.
        count, parts, stats, _ = cv2.connectedComponentsWithStats(core.astype(np.uint8), connectivity=8)
        size = np.maximum(stats[:, 4], 1)
        away = [far(k) for k in (n, *near[n])]
        own = np.argmin([np.bincount(parts.ravel(), a.ravel(), count) / size for a in away], axis=0) == 0
        own[0] = False
        mine = own[parts]
        # Letters of two lines that run into each other are one shape, taller than a letter. Cut it between the lines.
        joined = stats[:, 3] > 1.3 * min(box_between(items[k], t)[3] - box_between(items[k], t)[1] for k in (n, *near[n]))
        joined[0] = False
        mine = np.where(joined[parts], np.argmin(away, axis=0) == 0, mine) & core
        theirs = core & ~mine
        if not mine.any():
            continue
        if theirs.any():
            to_mine, to_theirs = (cv2.distanceTransform((~m).astype(np.uint8), cv2.DIST_L2, 5) for m in (mine, theirs))
            mask = (mask > 0) & (to_mine <= to_theirs)
        letters_in[n] = mask > 0
        solid_in[n] = mine
    out = []
    for n, it in enumerate(items):
        x0, y0, x1, y1 = boxes[n]
        others = None
        for k in near[n]:
            if k in letters_in:
                a, b, c, d = boxes[k]
                l, u, r, e = max(x0, a), max(y0, b), min(x1, c), min(y1, d)
                others = np.zeros((y1 - y0, x1 - x0), np.uint8) if others is None else others
                others[u - y0:e - y0, l - x0:r - x0] |= letters_in[k][u - b:e - b, l - a:r - a]
        out.append((it, boxes[n], *(split(rois[n], strength_at(it, t), others, (letters_in[n], solid_in[n]) if n in letters_in else None) if rois[n].size else (None, None))))
    return t, out


def on_screen(items, t):
    return sorted((it for it in items if it["start"] <= t < it["end"]), key=lambda it: it.get("lane", 0))


def look_at(items, cuts, total, every=1):
    """The frames that the clean-edit check reads: the start, middle and end of every shot and text, and four a second."""
    spans = [*zip(cuts, cuts[1:] + [total]), *((it["start"], it["end"]) for it in items)]
    return {f for s, e in spans for f in (s, (s + e) // 2, e - 1)} | set(range(0, total, every))


def still_there(src, info, missed, shot):
    """For each missed text (frame, sighting): the frames around it in which that spot does not change."""
    if not missed:
        return []
    cut_out = [[] for _ in missed]
    shots = {shot[at] for at, _ in missed}
    for t, frame in media.pick_frames(src, info, [t for t, s in shot.items() if s in shots], grey=True):
        for n, (at, det) in enumerate(missed):
            if shot[t] == shot[at]:
                x0, y0, x1, y1 = [max(0, int(v)) for v in det["box"]]
                cut_out[n].append(frame[y0:y1 + 1, x0:x1 + 1].copy())
    spans = []
    for (at, _), crops in zip(missed, cut_out):
        s = shot[at][0]
        same = [np.abs(c.astype(int) - crops[at - s]).mean() < 6 for c in crops]
        a = b = at - s
        while a > 0 and same[a - 1]:
            a -= 1
        while b + 1 < len(same) and same[b + 1]:
            b += 1
        spans.append((s + a, s + b + 1))
    return spans


def whose(box, items, t):
    """The text that a leftover belongs to. A small label can lie inside the box of a huge word, so size counts too."""
    def fit(it):
        b = box_between(it, t)
        small, big = sorted((v[2] - v[0]) * (v[3] - v[1]) for v in (box, b))
        return shared(box, b) >= .4, shared(box, b) * small / max(1, big)
    best = max(on_screen(items, t), key=fit, default=None)
    return best if best and fit(best)[0] else None


def harder(it, t):
    it.setdefault("strength", {u: 0 for u in look_at([it], [], 0)})[t] = strength_at(it, t) + 1


def rehearse(src, info, items, cuts, samples, min_score, readers, rounds=16):
    """Lift the text off sample frames and read what is left. Whatever can still be read is lifted harder,
    or lifted as text that was missed. The clean-edit check looks at the same frames afterwards."""
    total, done, ink, every = info["frames"], {}, {}, max(1, round(float(info["fps"]) / 4))
    shot = {t: (s, e) for s, e in zip(cuts, cuts[1:] + [total]) for t in range(s, e)}
    for _ in range(rounds):
        def state(t):
            return tuple((id(it), it["start"], it["end"], strength_at(it, t), *map(round, box_between(it, t))) for it in on_screen(items, t))
        todo = {t for t in look_at(items, cuts, total, every) if done.get(t) != state(t)}
        if not todo:
            break


        def cleaned(t):
            now = on_screen(items, t)

            def prepare(frame):
                out = frame
                for it, (x0, y0, x1, y1), patch, layer in split_frame(t, frame, now)[1]:
                    ink[id(it), t] = 0 if layer is None else int((layer[..., 3] > 200).sum())
                    if patch is not None:
                        out = out.copy() if out is frame else out
                        out[y0:y1, x0:x1] = media.over(out[y0:y1, x0:x1], patch)
                return out
            return prepare
        jobs = {}
        for t, frame in media.pick_frames(src, info, todo):
            done[t] = state(t)
            jobs[t] = readers.submit(frame, min_score, cleaned(t))
        reads = sorted(samples.keys() | done.keys())
        missed = []
        for t, job in sorted(jobs.items()):
            for det in job.result():
                hit = whose(det["box"], items, t)
                if hit and strength_at(hit, t) < HARDEST:
                    harder(hit, t)
                else:
                    missed.append((t, det))
        for (t, det), (s, e) in zip(missed, still_there(src, info, missed, shot)):
            start = min(s, max([shot[t][0], *(u + 1 for u in reads if u < t)]))
            end = max(e, min([shot[t][1], *(u for u in reads if u > t)]))
            # The same words a moment earlier or later are the same text, so close the gap.
            near = max((it for it in items if shot[it["start"]] == shot[t] and it["end"] >= start - every and it["start"] <= end + every),
                       key=lambda it: same_text(it, det, t), default=None)
            near = near if near and same_text(near, det, t) > 0 else None
            if near and near["start"] <= t < near["end"] and strength_at(near, t) < HARDEST:
                harder(near, t)
            if near is None:
                near = {"path": [], "reads": [], "start": start, "end": end}
                items.append(near)
            seen = [(p, d) for p, d in zip(near["path"], near["reads"]) if p[0] != t] + [((t, det["box"]), det)]
            seen.sort(key=lambda s: s[0][0])
            near["path"], near["reads"] = [p for p, _ in seen], [d for _, d in seen]
            near["start"], near["end"] = min(start, near["start"]), max(end, near["end"])
            near["best"] = best_reading(near["reads"])
            complete(near)
        # A layer that would come out empty is lifted harder, and dropped if there is nothing to lift.
        for it in list(items):
            seen = {t: ink[id(it), t] for t in done if (id(it), t) in ink and it["start"] <= t < it["end"]}
            if seen and max(seen.values()) < 8:
                level = max(strength_at(it, t) for t in seen)
                if level < HARDEST:
                    it["strength"] = {t: level + 1 for t in seen}
                else:
                    items.remove(it)
        assign_lanes(items)
    return items


def main_colour(pixels):
    """The text colour. Two-coloured text can have a median that is neither colour, so use the nearest real one."""
    pixels = pixels.astype(float)
    return pixels[np.abs(pixels - np.median(pixels, axis=0)).max(1).argmin()]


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
                    rgb = main_colour(layer[solid][:, :3])
                    # Letters only: solid pixels in the text colour, or where the reader saw text, without stray specks.
                    letter = np.abs(layer[..., :3] - rgb).max(2) < 60
                    a, b, c, d = (max(0, round(v)) for v in np.subtract(box_between(it, t), (x0, y0, x0, y0)))
                    letter[b:d, a:c] = True
                    ys, xs = np.nonzero(solid & letter)
                    (l, r), (u, d) = np.percentile(xs, (.5, 99.5)), np.percentile(ys, (.5, 99.5))
                    it["seen"].append((t, x0 + l, y0 + u, x0 + r + 1, y0 + d + 1))
                    if solid.sum() > it["ink"]:
                        it["ink"] = int(solid.sum())
                        it["density"] = it["ink"] / max(1, (r - l + 1) * (d - u + 1))
                        it["rgb"] = rgb.astype(int).tolist()
            if t + 1 == it["end"]:
                files.extend(writers.submit(wr.close) for wr in it.pop("w"))

    # Frames are independent, so split them in parallel and write them in order.
    workers = max(1, min(8, (os.cpu_count() or 2) // 2))
    queue, files = deque(), []
    with ThreadPoolExecutor(workers) as pool, ThreadPoolExecutor(3) as writers:
        for t, frame in enumerate(media.read_frames(src, info)):
            now = on_screen(items, t)
            if now:
                queue.append(pool.submit(split_frame, t, frame, now))
            while len(queue) > 2 * workers:
                save(*queue.popleft().result())
        while queue:
            save(*queue.popleft().result())
        for job in files:
            job.result()


def motion(it):
    """Resting ink box, and the few keyframes [frame, x, y] that describe how the text moves.

    Text that zooms has a fourth value, its size compared with the resting box."""
    if not it.get("seen"):
        return [round(v) for v in it["best"]["box"]], [[it["start"], 0, 0]]
    seen = np.array(it["seen"], float)
    size = np.median(seen[:, 3:] - seen[:, 1:3], axis=0)
    centre = (seen[:, 1:3] + seen[:, 3:]) / 2
    rest = np.median(centre, axis=0)
    # Zooming changes width and height alike. If only one shrinks, words are still appearing or something is in the way.
    ratio = (seen[:, 3:] - seen[:, 1:3]) / np.maximum(size, 1)
    if len(ratio) > 4:
        ratio = np.array([np.median(ratio[max(0, n - 1):n + 2], axis=0) for n in range(len(ratio))])
    zoom = np.where(ratio[:, 1] > 1, ratio[:, 1], np.minimum(ratio.max(1), 1))
    # Counted in pixels of height, so one tolerance fits position and size. A few pixels of jitter is not a zoom.
    grow = (zoom - 1) * size[1]
    if np.abs(grow).max() < max(4, .15 * size[1]):
        grow[:] = 0
    # The resting width is that of the whole phrase, not of the words shown so far.
    size[0] = max(size[0], np.percentile((seen[:, 3] - seen[:, 1]) / (1 + grow / size[1]), 95))
    # When words appear one by one the left edge stays put, so follow that instead of the drifting middle.
    from_left = seen[:, 1] + size[0] * (1 + grow / size[1]) / 2
    if from_left.std() < centre[:, 0].std():
        centre[:, 0] = from_left
        rest = np.median(centre, axis=0)
    pts = np.column_stack([seen[:, 0], centre - rest, grow])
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
    zoom = [[round(1 + pts[k, 3] / size[1], 3)] if grow.any() else [] for k in keep]
    return [round(v) for v in box], [[int(pts[k, 0]), round(pts[k, 1], 1), round(pts[k, 2], 1), *z] for k, z in zip(keep, zoom)]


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

    readers = Readers()
    cuts, samples, info["frames"] = analyse(src, info, max(1, round(sample * float(info["fps"]))), min_score, readers)
    items = track_text(samples, cuts, info["frames"])
    assign_lanes(items)
    items = rehearse(src, info, items, cuts, samples, min_score, readers)
    readers.pool.shutdown()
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
