"""Shared ffmpeg I/O. Every frame is 8-bit RGB, decoded the same way everywhere.

ffmpeg's own YUV to RGB conversion gave different pixels on another machine, so to_rgb() does it here in
integer maths. Layers made on one computer must still match on every other one."""
import functools
import json
import os
import re
import subprocess
import tempfile
import threading
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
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
        "full_range": v.get("color_range") == "pc" or v["pix_fmt"].startswith("yuvj"),
        "transfer": v.get("color_transfer", "unknown"),
        "audio": {"rate": int(a["sample_rate"]), "channels": a["channels"]} if a else None,
    }


KR_KB = {"bt709": (.2126, .0722), "smpte170m": (.299, .114), "bt2020": (.2627, .0593),
         "smpte240m": (.212, .087), "fcc": (.3, .11)}
WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))


def planar(info):
    """(ffmpeg pixel format, chroma layout, bits) to read this video in, or None if it is not plain YUV."""
    m = re.fullmatch(r"yuv[aj]?(420|422|444)p(?:(10|12)le)?", info["pix_fmt"])
    if not m or info["matrix"] not in KR_KB:
        return None
    layout, bits = m[1], int(m[2] or 8)
    # Keep the j: asking for plain yuv420p would make ffmpeg squeeze full range video.
    j = "j" if info["pix_fmt"].startswith("yuvj") else ""
    return f"yuv{j}{layout}p" + (f"{bits}le" if bits > 8 else ""), layout, bits


def to_rgb(y, u, v, layout, bits, matrix, full_range):
    """YUV planes to 8-bit RGB with integers only, so the result is the same on every processor.

    Subsampled colour is blended linearly, for samples placed left and vertically centred (the H.264 default)."""
    kr, kb = KR_KB[matrix]
    kg, unit, fix = 1 - kr - kb, 1 << (bits - 8), 1 << 13
    luma, chroma = (255 * unit / (256 * unit - 1),) * 2 if full_range else (255 / 219, 255 / 224)
    cy = round(luma * fix * 8)
    rv, bu = round(2 * (1 - kr) * chroma * fix), round(2 * (1 - kb) * chroma * fix)
    gu, gv = round(2 * (1 - kb) * kb / kg * chroma * fix), round(2 * (1 - kr) * kr / kg * chroma * fix)
    shift = 16 + bits - 8
    h, w = y.shape
    out = np.empty((h, w, 3), np.uint8)
    black, middle = 0 if full_range else 16 * unit, 8 * 128 * unit

    def spread(c, rows):
        """One chroma plane at full size for these rows, times 8."""
        if layout == "420":
            near = rows >> 1
            far = np.clip(near + np.where(rows & 1, 1, -1), 0, c.shape[0] - 1)
            c = c[near].astype(np.int32) * 3 + c[far]
        else:
            c = c[rows].astype(np.int32) * 4
        if layout == "444":
            return c * 2 - middle
        full = np.empty((len(rows), c.shape[1] * 2), np.int32)
        full[:, ::2] = c * 2
        full[:, 1:-1:2] = c[:, :-1] + c[:, 1:]
        full[:, -1] = c[:, -1] * 2
        return full[:, :w] - middle

    for top in range(0, h, 32):  # small strips stay in the processor's cache
        rows = np.arange(top, min(top + 32, h))
        base = (y[top:top + 32].astype(np.int32) - black) * cy + (1 << (shift - 1))
        cu, cv = spread(u, rows), spread(v, rows)
        for n, channel in enumerate((base + cv * rv, base - cu * gu - cv * gv, base + cu * bu)):
            channel >>= shift
            out[top:top + 32, :, n] = np.clip(channel, 0, 255, out=channel)
    return out


def pick_frames(path, info, wanted, grey=False):
    """Yield (number, frame) for the wanted frames only, in order. Much faster than converting them all.

    grey gives just the brightness, which is all it takes to see whether something changed."""
    wanted = set(wanted)
    if not wanted:
        return
    yuv, last = planar(info), max(wanted)
    if yuv is None:
        for t, frame in enumerate(_read(path, info, False)):
            if t in wanted:
                yield t, frame.mean(2).astype(np.uint8) if grey else frame
            if t == last:
                return
        return
    fmt, size, convert = _planes(info, yuv)
    h, w, bits = info["height"], info["width"], yuv[2]

    def luma(buf):
        y = np.frombuffer(buf, np.uint8 if bits == 8 else "<u2", h * w).reshape(h, w)
        return y if bits == 8 else (y >> (bits - 8)).astype(np.uint8)
    for t, buf in enumerate(_raw(path, ["-pix_fmt", fmt], size)):
        if t in wanted:
            yield t, (luma if grey else convert)(buf)
        if t == last:
            return


def read_frames(path, info, alpha=False):
    """Yield frames in order. No frame is dropped or duplicated."""
    yuv = None if alpha else planar(info)
    if yuv is None:
        yield from _read(path, info, alpha)
        return
    fmt, size, convert = _planes(info, yuv)
    waiting = deque()
    with ThreadPoolExecutor(WORKERS) as pool:
        for buf in _raw(path, ["-pix_fmt", fmt], size):
            waiting.append(pool.submit(convert, buf))
            if len(waiting) > WORKERS:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def _planes(info, yuv):
    """(pixel format, bytes per frame, function that turns those bytes into RGB)"""
    fmt, layout, bits = yuv
    h, w = info["height"], info["width"]
    ch, cw = (h + 1) // 2 if layout == "420" else h, w if layout == "444" else (w + 1) // 2

    def convert(buf):
        a = np.frombuffer(buf, np.uint8 if bits == 8 else "<u2")
        y, u, v = np.split(a, [h * w, h * w + ch * cw])
        return to_rgb(y.reshape(h, w), u.reshape(ch, cw), v.reshape(ch, cw), layout, bits, info["matrix"], info["full_range"])
    return fmt, (h * w + 2 * ch * cw) * (1 if bits == 8 else 2), convert


def _read(path, info, alpha):
    ch, fmt = (4, "rgba") if alpha else (3, "rgb24")
    shape, args = (info["height"], info["width"], ch), []
    if info["pix_fmt"].startswith("yuv"):
        args = ["-vf", f"scale=in_color_matrix={info['matrix']}:flags=bicubic+accurate_rnd+full_chroma_int"]
    for buf in _raw(path, [*args, "-pix_fmt", fmt], shape[0] * shape[1] * ch):
        yield np.frombuffer(buf, np.uint8).reshape(shape)


def _raw(path, args, size):
    """Raw frames of `size` bytes each, straight from ffmpeg."""
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", *fps_mode("passthrough"), *args, "-f", "rawvideo", "-"]
    log = tempfile.TemporaryFile()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log)
    finished = False
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                finished = True
                break
            yield buf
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


# A layer needs up to 300 MB of memory while ffmpeg has it open, and dozens can be on screen at once. So only a
# few files are open at any time, and what they hold is kept packed: the area that is not empty, compressed.
LAYER_FILES = threading.BoundedSemaphore(3)


def pack(rgba):
    dots = np.ascontiguousarray(rgba).view(np.uint32)[..., 0]
    rows = np.flatnonzero(dots.any(1))
    if not len(rows):
        return None
    cols = np.flatnonzero(dots[rows[0]:rows[-1] + 1].any(0))
    part = rgba[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    return rows[0], cols[0], part.shape, zlib.compress(part.tobytes(), 1)


def unpack(packed, w, h):
    out = np.zeros((h, w, 4), np.uint8)
    if packed:
        y, x, shape, data = packed
        out[y:y + shape[0], x:x + shape[1]] = np.frombuffer(zlib.decompress(data), np.uint8).reshape(shape)
    return out


def load_layer(path, info):
    """Every frame of a layer, packed."""
    with LAYER_FILES:
        return [pack(f) for f in read_frames(path, info, True)]


class LayerWriter:
    """Lossless QuickTime Animation movie with straight alpha. The file is written on close()."""

    def __init__(self, path, w, h, fps):
        self.path, self.w, self.h, self.fps, self.frames = path, w, h, fps, []

    def write(self, rgba):
        self.frames.append(pack(rgba))

    def close(self):
        with LAYER_FILES:
            p = subprocess.Popen(
                ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{self.w}x{self.h}",
                 "-r", str(self.fps), "-i", "-", "-c:v", "qtrle", "-pix_fmt", "argb", "-g", "15", str(self.path)],
                stdin=subprocess.PIPE)
            for f in self.frames:
                p.stdin.write(memoryview(unpack(f, self.w, self.h)).cast("B"))
            self.frames = []
            p.stdin.close()
            if p.wait():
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
