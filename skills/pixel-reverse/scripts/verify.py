"""Rebuild the video from timeline.xml alone and compare every pixel with the original.

  python verify.py original.mp4 out/my-video/timeline.xml

Exit 0 only if every frame is identical. Needs numpy, OpenCV and ffmpeg.
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import media
import score
import timeline


ALPHA = ("argb", "rgba", "bgra")
AHEAD = 30  # frames before a layer is needed that loading it starts


class Clip:
    """Plays one timeline clip forward. A layer with alpha comes from `loaded`, packed."""

    def __init__(self, c, loaded):
        self.c, self.gen, self.pos, self.packed = c, None, 0, None
        self.info = media.probe(c["file"])
        if self.info["pix_fmt"] in ALPHA:
            self.packed = loaded(c["file"], self.info)

    def frame(self, t):
        want = self.c["in"] + t - self.c["start"]
        if self.packed is not None:
            self.pos = want + 1
            if want >= len(self.packed):
                raise ValueError(f"{self.c['name']}: media ends before frame {want}")
            return media.unpack(self.packed[want], self.info["width"], self.info["height"])
        if self.gen is None:
            self.gen = media.read_frames(self.c["file"], self.info)
        while True:
            f = next(self.gen, None)
            if f is None:
                raise ValueError(f"{self.c['name']}: media ends before frame {want}")
            self.pos += 1
            if self.pos - 1 == want:
                return f


class Track:
    """One track. Neighbouring clips that continue the same file share a decoder."""

    def __init__(self, clips, loaded):
        self.loaded = loaded
        self.clips = sorted((c for c in clips if c["enabled"]), key=lambda c: c["start"])
        for a, b in zip(self.clips, self.clips[1:]):
            if b["start"] < a["end"]:
                raise ValueError(f"clips overlap on one track: {a['name']} / {b['name']}")
        self.cur = None

    def frame(self, t):
        c = next((c for c in self.clips if c["start"] <= t < c["end"]), None)
        if c is None:
            return None
        if self.cur is None or self.cur.c is not c:
            old = self.cur
            if old and old.c["file"] == c["file"] and old.pos == c["in"] + t - c["start"]:
                old.c = c
            else:
                self.cur = Clip(c, self.loaded)
        return self.cur.frame(t)


def composite(tl, skip=()):
    chosen = [[c for c in tr if not c["name"].startswith(tuple(skip))] if skip else tr for tr in tl["video"]]
    pool, jobs = ThreadPoolExecutor(3), {}

    def load(path):
        info = media.probe(path)
        return media.load_layer(path, info) if info["pix_fmt"] in ALPHA else None

    def loaded(path, info):
        job = jobs.pop(path, None)
        return job.result() if job else media.load_layer(path, info)
    tracks = [Track(tr, loaded) for tr in chosen]
    waiting = sorted((c for tr in chosen for c in tr if c["enabled"]), key=lambda c: -c["start"])
    try:
        yield from _frames(tl, tracks, waiting, lambda path: jobs.setdefault(path, pool.submit(load, path)))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _frames(tl, tracks, waiting, prepare):
    for t in range(tl["frames"]):
        while waiting and waiting[-1]["start"] <= t + AHEAD:
            prepare(waiting.pop()["file"])
        img = np.zeros((tl["height"], tl["width"], 3), np.uint8)
        for tr in tracks:
            f = tr.frame(t)
            if f is None:
                continue
            if f.shape[:2] != img.shape[:2]:
                raise ValueError(f"frame {t}: layer is {f.shape[1]}x{f.shape[0]}, timeline is {tl['width']}x{tl['height']}")
            img = media.over(img, f) if f.shape[2] == 4 else f
        yield img


def compare(original, xml):
    info, tl, problems = media.probe(original), timeline.read(xml), []
    for k in ("width", "height", "fps"):
        if info[k] != tl[k]:
            problems.append(f"E0103: {k} is {tl[k]}, original is {info[k]}")
    if problems:
        return {"identical": False, "problems": problems}
    if bool(info["audio"]) != any(tl["audio"]):
        problems.append("E0104: audio track missing" if info["audio"] else "E0104: audio track that the original does not have")
    for tr in tl["audio"]:
        if not (len(tr) == 1 and tr[0]["enabled"] and tr[0]["start"] == tr[0]["in"] and tr[0]["end"] == tl["frames"]
                and tr[0]["start"] == 0 and media.probe(tr[0]["file"])["audio"] == info["audio"]
                and audio_md5(tr[0]["file"]) == audio_md5(original)):
            problems.append("E0104: audio is not the original, in sync, end to end")
    worst, bad, n, scores = 0, [], 0, []
    built = composite(tl)
    for n, want in enumerate(media.read_frames(original, info), 1):
        got = next(built, None)
        scores.append(100.0 if got is not None and np.array_equal(got, want) else 0.0)
        if got is None:
            continue
        if not scores[-1]:
            scores[-1] = score.frame_score(want, got)
            worst = max(worst, int(np.abs(got.astype(int) - want).max()))
            bad.append(n - 1)
    if n != tl["frames"]:
        problems.append(f"E0103: timeline has {tl['frames']} frames, original has {n}")
    if bad:
        problems.append(f"E0102: {len(bad)} frames differ, first at frame {bad[0]}, worst channel error {worst}/255")
    layers = sum(c["name"].startswith("TEXT: ") for tr in tl["video"] for c in tr)
    return {"identical": not problems, "frames": n, "shots": len(tl["video"][0]), "text_layers": layers,
            "different_frames": len(bad), "max_error": worst, "problems": problems, "score": score.summary(scores)}


def audio_md5(path):
    return media.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "md5", "-"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("original", type=Path)
    ap.add_argument("timeline", type=Path)
    a = ap.parse_args()
    try:
        result = compare(a.original, a.timeline)
    except (ValueError, RuntimeError, OSError) as e:
        result = {"identical": False, "problems": [str(e)]}
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["identical"] else 1)
