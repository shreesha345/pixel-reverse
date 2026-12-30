"""Rebuild the video from timeline.xml alone and compare every pixel with the original.

  python verify.py original.mp4 out/my-video/timeline.xml

Exit 0 only if every frame is identical. Needs numpy and ffmpeg, nothing else.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

import media
import timeline


class Clip:
    """Plays one timeline clip forward."""

    def __init__(self, c):
        self.c, self.gen, self.pos = c, None, 0
        self.info = media.probe(c["file"])
        self.alpha = self.info["pix_fmt"] in ("argb", "rgba", "bgra")

    def frame(self, t):
        want = self.c["in"] + t - self.c["start"]
        if self.gen is None:
            self.gen = media.read_frames(self.c["file"], self.info, self.alpha)
        while True:
            f = next(self.gen, None)
            if f is None:
                raise ValueError(f"{self.c['name']}: media ends before frame {want}")
            self.pos += 1
            if self.pos - 1 == want:
                return f


class Track:
    """One track. Neighbouring clips that continue the same file share a decoder."""

    def __init__(self, clips):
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
                self.cur = Clip(c)
        return self.cur.frame(t)


def composite(tl, skip=()):
    tracks = [Track([c for c in tr if not c["name"].startswith(tuple(skip))] if skip else tr) for tr in tl["video"]]
    for t in range(tl["frames"]):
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
    worst, bad, n = 0, [], 0
    built = composite(tl)
    for n, want in enumerate(media.read_frames(original, info), 1):
        got = next(built, None)
        if got is None:
            continue
        if not np.array_equal(got, want):
            worst = max(worst, int(np.abs(got.astype(int) - want).max()))
            bad.append(n - 1)
    if n != tl["frames"]:
        problems.append(f"E0103: timeline has {tl['frames']} frames, original has {n}")
    if bad:
        problems.append(f"E0102: {len(bad)} frames differ, first at frame {bad[0]}, worst channel error {worst}/255")
    layers = sum(c["name"].startswith("TEXT: ") for tr in tl["video"] for c in tr)
    return {"identical": not problems, "frames": n, "shots": len(tl["video"][0]), "text_layers": layers,
            "different_frames": len(bad), "max_error": worst, "problems": problems}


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
