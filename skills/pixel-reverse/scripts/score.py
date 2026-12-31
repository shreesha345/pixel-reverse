"""Score how closely a rebuilt video looks like the original: 0 to 100 for every single frame.

  python run.py --score original.mp4 rebuilt.mp4

The lowest frame decides, so one bad moment cannot hide behind a good average. Sound is not scored.
"""
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

import media

PASS_MARK = 94.0  # every frame must reach this. It may go up, never down
LONG_SIDE = 960   # larger frames are compared at this size
TILES = 16        # the picture is judged in tiles, this many along the long side
GRAIN = 120.0     # how much compression noise is forgiven


def frame_score(a, b):
    """0 to 100 for two RGB frames of one size. Half is the whole picture, half its worst tiles."""
    if np.array_equal(a, b):
        return 100.0
    h, w = a.shape[:2]
    scale = LONG_SIDE / max(h, w)
    if scale < 1:
        size = round(w * scale), round(h * scale)
        a, b = (cv2.resize(x, size, interpolation=cv2.INTER_AREA) for x in (a, b))
    a, b = a.astype(np.float32), b.astype(np.float32)

    def blur(x):
        return cv2.blur(x, (9, 9))

    def detail(x):
        """Brightness in full, colour as coarse as video files keep it. Otherwise every normal encode looks damaged."""
        y = x @ np.float32([.299, .587, .114])
        c = cv2.blur(x - y[..., None], (5, 5))
        return np.dstack([y, c[..., 0], c[..., 2]])
    da, db = detail(a), detail(b)
    ma, mb = blur(da), blur(db)
    va, vb, both = blur(da * da) - ma * ma, blur(db * db) - mb * mb, blur(da * db) - ma * mb
    # Shapes: structural similarity, with a floor that forgives compression grain.
    shape = (2 * both + GRAIN) / (np.maximum(va, 0) + np.maximum(vb, 0) + GRAIN)
    # Colours: how far the local average moved. 80 of 255 levels is a different colour.
    colour = 1 - np.minimum(np.abs(blur(a) - blur(b)).max(2) / 80, 1)
    like = np.clip(shape.min(2), 0, 1) * colour
    tile = max(8, round(max(like.shape) / TILES))
    rows, cols = max(1, round(like.shape[0] / tile)), max(1, round(like.shape[1] / tile))
    tiles = np.sort(cv2.resize(like, (cols, rows), interpolation=cv2.INTER_AREA).ravel())
    return round(float(50 * tiles.mean() + 50 * tiles[:2].mean()), 2)



def summary(scores):
    """The numbers people and agents read, from one score per frame."""
    below = []
    for n, s in enumerate(scores):
        if s < PASS_MARK:
            if below and below[-1]["last"] == n - 1:
                below[-1].update(last=n, lowest=min(below[-1]["lowest"], s))
            else:
                below.append({"first": n, "last": n, "lowest": s})
    lowest = min(scores, default=0.0)
    return {"score": lowest, "average": round(sum(scores) / max(1, len(scores)), 2), "lowest_frame": scores.index(lowest) if scores else 0,
            "pass_mark": PASS_MARK, "frames": len(scores), "frames_below": below}


def compare(original, rebuilt, seconds=None):
    """Score every frame. Returns (result, worst pair of frames). `seconds` is the longest it may take."""
    a, b = media.probe(original), media.probe(rebuilt)
    problems = [f"{k} is {b[k]}, original is {a[k]}" for k in ("width", "height", "fps") if a[k] != b[k]]
    if problems:
        return {"passed": False, "problems": problems, **summary([])}, None
    scores, worst, waiting, stop = [], (101.0, None), deque(), time.monotonic() + (seconds or 1e9)
    left, right = media.read_frames(original, a), media.read_frames(rebuilt, b)

    def take():
        nonlocal worst
        job, pair = waiting.popleft()
        scores.append(job.result())
        if scores[-1] < worst[0]:
            worst = scores[-1], pair
    with ThreadPoolExecutor(media.WORKERS) as pool:
        while True:
            x, y = next(left, None), next(right, None)
            if x is None or y is None:
                break
            waiting.append((pool.submit(frame_score, x, y), (x, y)))
            if len(waiting) > media.WORKERS:
                take()
            if time.monotonic() > stop:
                raise TimeoutError("this video is too long to score here")
        while waiting:
            take()
    # A frame that only one of the two videos has is a frame that does not match at all.
    extra = (x is not None) + sum(1 for _ in left) + (y is not None) + sum(1 for _ in right)
    if extra:
        problems.append(f"the videos differ in length by {extra} frames")
        scores += [0.0] * extra
    result = summary(scores)
    return {"passed": bool(scores) and not problems and result["score"] >= PASS_MARK, "problems": problems, **result}, worst[1]


def side_by_side(pair, path):
    """Original, rebuilt and where they differ, as one picture."""
    from PIL import Image
    x, y = pair
    gap = np.full((x.shape[0], 12, 3), 128, np.uint8)
    apart = np.minimum(np.abs(x.astype(np.int16) - y) * 3, 255).astype(np.uint8)
    Image.fromarray(np.hstack([x, gap, y, gap, apart])).save(path)
