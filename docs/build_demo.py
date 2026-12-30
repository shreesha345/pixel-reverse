"""Draw the demo video (original artwork, free to reuse).  python docs/build_demo.py out/late-noodles.mp4"""
import math
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, SHOT = 960, 540, 30, 60
S = 2  # draw at double size, then shrink, for smooth edges


def font(px):
    return ImageFont.truetype("ariblk.ttf", px * S)


def shot(t):
    n, k = divmod(t, SHOT)
    u = k / SHOT
    im = Image.new("RGB", (W * S, H * S), ["#17324d", "#f2b632", "#c8402f"][n])
    d = ImageDraw.Draw(im)

    def disc(x, y, r, c):
        d.ellipse([(x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S], fill=c)

    def box(x0, y0, x1, y1, c, r=0):
        d.rounded_rectangle([x0 * S, y0 * S, x1 * S, y1 * S], r * S, fill=c)

    def text(x, y, s, px, c):
        d.text((x * S, y * S), s, font=font(px), fill=c)
    if n == 0:  # night street, moon rising
        disc(770, 210 - 60 * u, 70, "#f6e7c1")
        for x, h in ((0, 120), (110, 80), (560, 100), (660, 150), (790, 90), (880, 130)):
            box(x, H - h, x + 100, H, "#0d2033")
            for i in range(2):
                box(x + 20 + 35 * i, H - h + 25, x + 38 + 35 * i, H - h + 45, "#f2b632" if (x + i) % 3 else "#28455f")
        text(60, 70, "OPEN LATE", 72, "#ffffff")
        text(64, 190, "UNTIL THE POT IS EMPTY", 28, "#f2b632")
    elif n == 1:  # bowl with steam, text slides in
        for i in range(3):
            pts = [((690 + 55 * i + 12 * math.sin(y / 22 + 5 * u + i)) * S, y * S) for y in range(110, 250, 4)]
            d.line(pts, fill="#fbe3a4", width=12 * S, joint="curve")
        d.pieslice([600 * S, 130 * S, 900 * S, 450 * S], 0, 180, fill="#c8402f")
        box(590, 280, 910, 304, "#17324d", 12)
        box(690, 440, 810, 462, "#17324d", 6)
        text(50 + 90 * u, 190, "FRESH", 80, "#17324d")
        text(50 + 90 * u, 290, "NOODLES", 80, "#17324d")
    else:  # clock
        disc(730, 270, 165, "#f6e7c1")
        for i in range(12):
            a = i * math.pi / 6
            disc(730 + 135 * math.sin(a), 270 - 135 * math.cos(a), 7, "#17324d")
        for a, r, w in ((-math.pi / 2, 75, 16), (u * math.pi / 3, 115, 10)):
            d.line([730 * S, 270 * S, (730 + r * math.sin(a)) * S, (270 - r * math.cos(a)) * S], fill="#17324d", width=w * S)
        text(60, 170, "SEE YOU", 76, "#ffffff")
        text(60, 275, "AT NINE", 76, "#ffffff")
    return im.resize((W, H), Image.LANCZOS)


out = sys.argv[1]
p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                      "-vf", "scale=out_color_matrix=smpte170m", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
for t in range(3 * SHOT):
    p.stdin.write(shot(t).tobytes())
p.stdin.close()
sys.exit(p.wait())
