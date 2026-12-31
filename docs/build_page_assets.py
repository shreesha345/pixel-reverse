"""Copy the real layers of examples/late-noodles into docs/demo for the web page."""
import json
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills/pixel-reverse/scripts"))
import media  # noqa: E402

src, dst = ROOT / "examples/late-noodles", ROOT / "docs/demo"
dst.mkdir(exist_ok=True)
p = json.loads((src / "project.json").read_text(encoding="utf-8"))
shutil.copy(src / "hyperframes/assets/clean.mp4", dst / "clean.mp4")
texts = []
for n, t in enumerate(p["text"], 1):
    info, mid = media.probe(src / t["layer"]), (t["end"] - t["start"]) // 2
    im = next(Image.fromarray(f.copy()) for k, f in enumerate(media.read_frames(src / t["layer"], info, True)) if k == mid)
    box = im.getbbox()
    im.crop(box).save(dst / f"text-{n}.webp", lossless=True)
    path = t["path"]  # position at the captured frame, so the page can move the layer the way the video did
    at = t["start"] + mid
    a, b = next(((a, b) for a, b in zip(path, path[1:]) if a[0] <= at <= b[0]), (path[0], path[0]))
    f = (at - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0
    texts.append({"text": t["text"], "start": t["start"], "end": t["end"], "lane": t["lane"], "rgb": t["rgb"], "src": f"demo/text-{n}.webp",
                  "box": [box[0] - (a[1] + f * (b[1] - a[1])), box[1] - (a[2] + f * (b[2] - a[2])), box[2] - box[0], box[3] - box[1]], "path": path})
(dst / "demo.json").write_text(json.dumps({k: p[k] for k in ("width", "height", "frames", "cuts")} | {"fps": 30, "text": texts}), encoding="utf-8")
# One frame from each shot for "How it works", and the first one again without its text
for name, video, frames in (("shot", src / "media/late-noodles.mp4", (30, 90, 150)), ("clean", src / "hyperframes/assets/clean.mp4", (30,))):
    for k, f in enumerate(media.read_frames(video, media.probe(video), False)):
        if k in frames:
            Image.fromarray(f[..., :3].copy()).resize((480, 270), Image.LANCZOS).save(dst / f"{name}-{frames.index(k) + 1}.webp", quality=88)
