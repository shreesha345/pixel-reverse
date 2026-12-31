"""Write a HyperFrames project: the video without its text, plus every text as live, animated HTML."""
import html
import json
import subprocess
from fractions import Fraction
from pathlib import Path

import media
import timeline
import verify


def seconds(frame, fps):
    """Frame time cut to 6 decimals, never rounded up into the next frame."""
    us = Fraction(frame) / fps * 1_000_000
    return f"{int(us) / 1_000_000:g}" if us < 10_000_000 else f"{int(us) / 1_000_000:.6f}".rstrip("0").rstrip(".")


def write_clean_video(out, source, target):
    """The footage with every CLEAN patch applied and no TEXT layer on top, plus the original sound."""
    tl, info = timeline.read(out / "timeline.xml"), media.probe(source)
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{tl['width']}x{tl['height']}",
         "-r", str(tl["fps"]), "-i", "-", "-i", str(source), "-map", "0:v", "-map", "1:a:0?",
         "-vf", f"scale=out_color_matrix={info['matrix']}:flags=bicubic+accurate_rnd+full_chroma_int",
         "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-colorspace", {"bt2020": "bt2020nc"}.get(info["matrix"], info["matrix"]),
         "-c:a", "aac", "-b:a", "256k", str(target)], stdin=subprocess.PIPE)
    for frame in verify.composite(tl, skip=["TEXT: "]):
        p.stdin.write(memoryview(frame).cast("B"))
    p.stdin.close()
    if p.wait():
        raise RuntimeError("could not write the clean video")


def font_fit(text, ink_height):
    """Font size, and a vertical nudge, so the letters are as tall as they were (Inter metrics, in em)."""
    top = .727 if any(c.isupper() or c.isdigit() or c in "bdfhklt!?" for c in text) else .546
    low = .2 if any(c in "gjpqy" for c in text) else 0
    return ink_height / (top + low), (top - low) / 2 - .364


def export(out):
    out = Path(out)
    p = json.loads((out / "project.json").read_text(encoding="utf-8"))
    fps, w, h = Fraction(p["fps"]), p["width"], p["height"]
    dest = out / "hyperframes"
    (dest / "assets").mkdir(parents=True)
    source = out / p["source"]
    write_clean_video(out, source, dest / "assets" / "clean.mp4")
    length = seconds(p["frames"], fps)

    body, tweens, variables = [], [], []
    for n, (s, e) in enumerate(zip(p["cuts"], p["cuts"][1:] + [p["frames"]]), 1):
        body.append(f'<video id="shot-{n}" class="clip" src="assets/clean.mp4" muted playsinline data-start="{seconds(s, fps)}" '
                    f'data-duration="{seconds(e - s, fps)}" data-media-start="{seconds(s, fps)}" data-track-index="0"></video>')
    for n, t in enumerate(p["text"], 1):
        x0, y0, x1, y1 = t["ink"]
        size, nudge = font_fit(t["text"], y1 - y0)
        colour = "#" + "".join(f"{c:02x}" for c in t["rgb"] or [255, 255, 255])
        variables += [{"id": f"text{n}", "type": "string", "label": f"Text {n}", "default": t["text"]},
                      {"id": f"color{n}", "type": "color", "label": f"Text {n} colour", "default": colour}]
        words = html.escape(t["text"])
        body.append(
            f'<div id="text-{n}" class="clip text" data-start="{seconds(t["start"], fps)}" '
            f'data-duration="{seconds(t["end"] - t["start"], fps)}" data-track-index="{t["lane"] + 1}" '
            f'style="left:{x0}px;top:{y0}px;width:{x1 - x0}px;height:{y1 - y0}px;font-size:{size:.1f}px;font-weight:{t["weight"]};color:var(--color{n})">'
            f'<span id="text-{n}-copy" data-var-text="text{n}" data-fit="{words}" style="margin-top:{2 * nudge * size:.1f}px">{words}</span></div>')
        keys = t["path"]
        if len(keys) > 1:
            def place(k):
                return f"x: {k[1]}, y: {k[2]}" + (f", scale: {k[3]}" if len(k) > 3 else "")
            tweens.append(f'tl.set("#text-{n}-copy", {{ {place(keys[0])} }}, {seconds(t["start"], fps)});')
            for a, b in zip(keys, keys[1:]):
                tweens.append(f'tl.to("#text-{n}-copy", {{ {place(b)}, duration: {seconds(b[0] - a[0], fps)}, ease: "none" }}, '
                              f'{seconds(a[0], fps)});')
    if media.probe(source)["audio"]:
        body.append(f'<audio id="sound" src="assets/clean.mp4" data-start="0" data-duration="{length}" '
                    f'data-track-index="90"></audio>')

    page = f"""<!doctype html>
<html lang="en" data-composition-variables='{html.escape(json.dumps(variables, ensure_ascii=False), quote=True)}'>
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={w}, height={h}" />
    <title>{html.escape(Path(p["source"]).stem)}</title>
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
    <style>
      body {{ margin: 0; background: #000; font-family: Inter, system-ui, sans-serif; }}
      #root {{ position: relative; width: 100%; height: 100%; overflow: hidden; }}
      video {{ position: absolute; inset: 0; width: 100%; height: 100%; }}
      .text {{ position: absolute; z-index: 1; display: flex; align-items: center; justify-content: center;
               line-height: 1; white-space: nowrap; }}
      .text span {{ display: block; flex: none; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-width="{w}" data-height="{h}" data-fps="{fps}" data-duration="{length}">
      {(chr(10) + "      ").join(body)}
    </div>
    <script>
      document.fonts.ready.then(() => {{
        // Space the original words to their original width. Words you change keep normal spacing.
        for (const el of document.querySelectorAll("[data-fit]")) {{
          const words = el.dataset.fit;
          if (el.textContent !== words || words.length < 2) continue;
          const gap = (el.parentElement.offsetWidth - el.offsetWidth) / (words.length - 1);
          const most = parseFloat(getComputedStyle(el).fontSize) * 0.12;
          el.style.letterSpacing = Math.max(-most / 2, Math.min(most, gap)) + "px";
          el.style.marginRight = -parseFloat(el.style.letterSpacing) + "px";
        }}
        const tl = gsap.timeline({{ paused: true }});
        {(chr(10) + "        ").join(tweens)}
        window.__timelines["main"] = tl;
      }});
    </script>
  </body>
</html>
"""
    (dest / "index.html").write_text(page, encoding="utf-8")
    return dest
