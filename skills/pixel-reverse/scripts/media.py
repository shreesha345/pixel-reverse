"""Shared ffmpeg I/O. Every frame is 8-bit RGB, decoded the same way everywhere."""
import functools
import json
import subprocess
import tempfile
from fractions import Fraction

import numpy as np


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr.decode(errors='replace')[-800:]}")
    return p.stdout


@functools.cache
def _has_fps_mode():
    return b"-fps_mode" in run(["ffmpeg", "-hide_banner", "-h", "long"])


def fps_mode(mode):
    """ffmpeg 5.1 renamed -vsync to -fps_mode. Support both."""
    return ["-fps_mode" if _has_fps_mode() else "-vsync", mode]


def probe(path):
    data = json.loads(run(["ffprobe", "-v", "error", "-count_packets", "-show_streams",
                           "-show_format", "-of", "json", str(path)]))
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if v is None:
        raise ValueError(f"{path}: no video stream")
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    w, h = v["width"], v["height"]
    rotation = next((int(d["rotation"]) for d in v.get("side_data_list", []) if "rotation" in d), 0)
    if rotation % 180:
        w, h = h, w
    matrix = v.get("color_space", "unknown")
    if matrix in ("unknown", "gbr", "reserved"):
        matrix = "bt709" if max(w, h) >= 1280 else "smpte170m"
    # ffprobe and ffmpeg's scaler use different names for the same matrix.
    matrix = {"bt470bg": "smpte170m", "bt2020nc": "bt2020", "bt2020c": "bt2020"}.get(matrix, matrix)
    return {
        "width": w, "height": h, "fps": Fraction(v["r_frame_rate"]),
        "avg_fps": Fraction(v["avg_frame_rate"]) if v["avg_frame_rate"] != "0/0" else None,
        "frames": int(v.get("nb_read_packets", 0)), "pix_fmt": v["pix_fmt"], "codec": v["codec_name"], "matrix": matrix,
        "transfer": v.get("color_transfer", "unknown"),
        "audio": {"rate": int(a["sample_rate"]), "channels": a["channels"]} if a else None,
    }


def read_frames(path, info, alpha=False):
    """Yield frames in order. No frame is dropped or duplicated."""
    ch, fmt = (4, "rgba") if alpha else (3, "rgb24")
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", *fps_mode("passthrough")]
    if info["pix_fmt"].startswith("yuv"):
        cmd += ["-vf", f"scale=in_color_matrix={info['matrix']}:flags=bicubic+accurate_rnd+full_chroma_int"]
    cmd += ["-pix_fmt", fmt, "-f", "rawvideo", "-"]
    log = tempfile.TemporaryFile()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log)
    shape = (info["height"], info["width"], ch)
    size = shape[0] * shape[1] * ch
    finished = False
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                finished = True
                break
            yield np.frombuffer(buf, np.uint8).reshape(shape)
    finally:
        p.stdout.close()
        if not finished:
            p.kill()
        code = p.wait()
        log.seek(0)
        why = log.read().decode(errors="replace").strip()[-400:]
        log.close()
    if buf or code:
        raise RuntimeError(f"{path}: decoding stopped early (ffmpeg exit {code}): {why}")


class LayerWriter:
    """Lossless QuickTime Animation movie with straight alpha."""

    def __init__(self, path, w, h, fps):
        self.path = path
        self.p = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}",
             "-r", str(fps), "-i", "-", "-c:v", "qtrle", "-pix_fmt", "argb", "-g", "15", str(path)],
            stdin=subprocess.PIPE)

    def write(self, rgba):
        self.p.stdin.write(memoryview(rgba).cast("B"))

    def close(self):
        self.p.stdin.close()
        if self.p.wait():
            raise RuntimeError(f"could not write {self.path}")


def over(base, layer):
    """Standard 8-bit straight-alpha 'over'. Integer maths, rounded to nearest."""
    alpha = layer[..., 3]
    rows = np.flatnonzero(alpha.any(1))
    if not len(rows):
        return base
    # Only the area the layer covers can change.
    y = slice(rows[0], rows[-1] + 1)
    cols = np.flatnonzero(alpha[y].any(0))
    box = y, slice(cols[0], cols[-1] + 1)
    a = layer[box][..., 3:].astype(np.uint32)
    x = layer[box][..., :3].astype(np.uint32) * a + base[box].astype(np.uint32) * (255 - a)
    out = base.copy()
    out[box] = (x + 127) // 255
    return out
