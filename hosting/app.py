"""The hosted MCP server: results only. It never hands out the skill, the checks or how they work.

Settings, all environment variables:
  PIXEL_REVERSE_KEY      the API key callers must send
  PIXEL_REVERSE_OPEN     1 to let anyone in without a key, with tighter limits. With neither, the server stays locked
  PIXEL_REVERSE_REVERSE  1 to offer reversing too. Needs about 3 GB of memory and minutes per video, so not on Vercel
  PIXEL_REVERSE_URL      the public address, used in download links
"""
import asyncio
import contextlib
import contextvars
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from urllib.parse import urljoin, urlsplit

HERE = Path(__file__).resolve().parent
SCRIPTS = next(p for p in (HERE / "scripts", HERE.parent / "skills/pixel-reverse/scripts") if p.is_dir())
sys.path.insert(0, str(SCRIPTS))

import anyio  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402

import media  # noqa: E402
import score  # noqa: E402

REVERSING = os.environ.get("PIXEL_REVERSE_REVERSE") == "1"
OPEN = os.environ.get("PIXEL_REVERSE_OPEN") == "1"
URL = os.environ.get("PIXEL_REVERSE_URL", "http://localhost:7860").rstrip("/")
MAX_BYTES, MAX_FRAMES, MAX_PIXELS = 100 << 20, 1800, 1920 * 1088
SCORE_SECONDS, REVERSE_SECONDS, KEEP_SECONDS, MAX_JOBS = 240, 3600, 24 * 3600, 5
if OPEN:
    MAX_FRAMES, SCORE_SECONDS = 900, 60
PER_VISITOR, PER_SERVER = 5, 30  # videos an hour on an open server. Counted in memory, so each copy of the server counts alone
visitor, used = contextvars.ContextVar("visitor", default=""), {}


def take_turn():
    """On an open server nobody may use it all up."""
    if not OPEN:
        return
    now, who = time.time(), visitor.get()
    for name in list(used):
        used[name] = [t for t in used[name] if now - t < 3600]
        if not used[name]:
            del used[name]
    if len(used.get(who, [])) >= PER_VISITOR or sum(map(len, used.values())) >= PER_SERVER:
        raise ToolError("The free limit for this hour is used up. Try again later, or run your own: github.com/shreesha345/pixel-reverse")
    used.setdefault(who, []).append(now)


# ---------- ffmpeg, where the host has none ----------

def probe_av(path):
    """media.probe() without ffprobe."""
    import av
    names = {1: "bt709", 4: "fcc", 5: "smpte170m", 6: "smpte170m", 7: "smpte240m", 9: "bt2020", 10: "bt2020"}
    with av.open(str(path)) as f:
        if not f.streams.video:
            raise ValueError("no video stream")
        v = f.streams.video[0]
        c, a = v.codec_context, f.streams.audio[0] if f.streams.audio else None
        first = next(f.decode(v))
        f.seek(0)
        w, h = (first.height, first.width) if first.rotation % 180 else (first.width, first.height)
        return {"width": w, "height": h, "fps": Fraction(v.base_rate), "avg_fps": v.average_rate, "pix_fmt": c.pix_fmt, "codec": c.name,
                "frames": sum(1 for p in f.demux(v) if p.size), "matrix": names.get(int(c.colorspace), "bt709" if max(w, h) >= 1280 else "smpte170m"),
                "full_range": int(c.color_range) == 2 or c.pix_fmt.startswith("yuvj"), "transfer": "unknown",
                "audio": {"rate": a.rate, "channels": a.channels} if a else None}


def find_ffmpeg():
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    import imageio_ffmpeg
    folder = Path(tempfile.mkdtemp(prefix="ffmpeg-"))
    (folder / "ffmpeg").symlink_to(imageio_ffmpeg.get_ffmpeg_exe())
    os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
    media.probe = probe_av


# ---------- fetching videos from strangers' links ----------

def allowed(ip):
    return ipaddress.ip_address(ip).is_global and not ipaddress.ip_address(ip).is_multicast


class Pinned(http.client.HTTPSConnection):
    """Connects to the address that was checked, so the name cannot point somewhere else a moment later."""

    def __init__(self, host, ip):
        super().__init__(host, 443, timeout=20, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        self.sock = self._context.wrap_socket(socket.create_connection((self.ip, 443), self.timeout), server_hostname=self.host)


def fetch(url, to):
    """Download one public https video file. Private addresses, other protocols and playlists are refused."""
    stop = time.monotonic() + 60
    for _ in range(5):
        u = urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.port not in (None, 443) or u.username or u.password:
            raise ToolError("Give a plain https:// link to a video file.")
        try:
            ips = {i[4][0] for i in socket.getaddrinfo(u.hostname, 443, socket.AF_INET, socket.SOCK_STREAM)}
        except (OSError, UnicodeError):
            ips = set()
        if not ips or not all(map(allowed, ips)):
            raise ToolError("That address cannot be used.")
        con = Pinned(u.hostname, min(ips))
        try:
            con.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"User-Agent": "pixel-reverse"})
            r = con.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(url, r.getheader("Location", ""))
                continue
            if r.status != 200:
                raise ToolError(f"The link answered {r.status}.")
            size = 0
            with open(to, "wb") as f:
                while part := r.read(1 << 16):
                    if not size and not (part[4:8] == b"ftyp" or part[:4] == b"\x1aE\xdf\xa3"):
                        raise ToolError("That link is not an MP4, MOV, MKV or WebM file. Link to the file itself, not to a page.")
                    size += len(part)
                    if size > MAX_BYTES or time.monotonic() > stop:
                        raise ToolError(f"The video is over {MAX_BYTES >> 20} MB or too slow to download.")
                    f.write(part)
            if size:
                return to
            raise ToolError("The link is empty.")
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise ToolError("That link could not be downloaded.") from e
        finally:
            con.close()
    raise ToolError("That link redirects too often.")


def fits(path):
    info = media.probe(path)
    if info["width"] * info["height"] > MAX_PIXELS or info["frames"] > MAX_FRAMES:
        raise ToolError(f"The limit here is 1080p and {MAX_FRAMES} frames.")


# ---------- the tools ----------

server = FastMCP("pixel-reverse", instructions=(
    "Scores how closely a rebuilt video looks like the original, 0 to 100 for every frame. The work is done only when passed is true: every single "
    "frame must reach pass_mark. Fix the frames listed in frames_below, render again and score again. "
    + ("start_reverse turns a video into an editable project; ask reverse_status for the result. " if REVERSING else "")
    + "Only use videos the person made or has the right to edit."))
one_at_a_time = anyio.CapacityLimiter(1)


def score_files(original_url, rebuilt_url):
    with tempfile.TemporaryDirectory(prefix="score-") as tmp:
        a, b = fetch(original_url, Path(tmp) / "a"), fetch(rebuilt_url, Path(tmp) / "b")
        try:
            fits(a)
            fits(b)
            return score.compare(a, b, SCORE_SECONDS)[0]
        except TimeoutError as e:
            raise ToolError("This video takes too long to score here. Use a shorter part.") from e
        except ToolError:
            raise
        except Exception as e:  # what went wrong inside stays inside
            print(f"score failed: {type(e).__name__}: {e}", file=sys.stderr)
            raise ToolError("One of the videos could not be read.") from e


@server.tool()
async def score_video(original_url: str, rebuilt_url: str) -> dict:
    """Score a rebuilt video against the original, frame by frame. Both are https links to video files, up to 1080p and about 30 seconds."""
    take_turn()
    return await anyio.to_thread.run_sync(score_files, original_url, rebuilt_url, limiter=one_at_a_time)


jobs, line, tasks = {}, asyncio.Lock(), set()
RESULTS = Path(tempfile.gettempdir()) / "pixel-reverse-results"


def tidy():
    for name, job in list(jobs.items()):
        if time.time() - job["at"] > KEEP_SECONDS:
            (RESULTS / f"{name}.zip").unlink(missing_ok=True)
            del jobs[name]


def reverse_file(name, url):
    with tempfile.TemporaryDirectory(prefix="reverse-", ignore_cleanup_errors=True) as tmp:
        video, out = fetch(url, Path(tmp) / "video.mp4"), Path(tmp) / "project"
        fits(video)
        env = {**os.environ, "PIXEL_REVERSE_INSIDE": "1", "PYTHONUTF8": "1"}
        env.pop("CHAINGUARD_BASE_REVISION", None)  # this video belongs to no pull request
        p = subprocess.run([sys.executable, str(SCRIPTS / "run.py"), str(video), "-o", str(out)], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", timeout=REVERSE_SECONDS, env=env)
        if not (out / "report.json").is_file():
            print(p.stderr[-2000:], file=sys.stderr)
            raise ToolError("This video could not be reversed.")
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        (out / "report.json").unlink()  # it names folders on this server
        RESULTS.mkdir(exist_ok=True)
        shutil.make_archive(str(RESULTS / name), "zip", out)
        return {"passed": report["passed"], "errors": [f"{e['code']}: {e['problem']}" for e in report["errors"]], "frames": report["frames"],
                "shots": report["shots"], "text": report["text"], "download": f"{URL}/files/{name}.zip"}


async def work(name, url):
    async with line:
        jobs[name]["status"] = "working"
        try:
            jobs[name].update(status="done", result=await anyio.to_thread.run_sync(reverse_file, name, url))
        except Exception as e:
            jobs[name].update(status="failed", error=str(e) if isinstance(e, ToolError) else "This video could not be reversed.")
            print(f"reverse failed: {type(e).__name__}: {e}", file=sys.stderr)


if REVERSING:
    @server.tool()
    async def start_reverse(video_url: str) -> dict:
        """Start turning a video into an editable project. Takes minutes: ask reverse_status with the job name. Needs an https link to a video file."""
        take_turn()
        tidy()
        if sum(j["status"] in ("waiting", "working") for j in jobs.values()) >= MAX_JOBS:
            raise ToolError("The server is busy. Try again later.")
        name = secrets.token_urlsafe(24)
        jobs[name] = {"status": "waiting", "at": time.time()}
        task = asyncio.create_task(work(name, video_url))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return {"job": name, "status": "waiting"}

    @server.tool()
    def reverse_status(job: str) -> dict:
        """Where a job is. When done: whether it passed, and a download link that works for 24 hours."""
        if job not in jobs:
            raise ToolError("No such job.")
        return {k: v for k, v in jobs[job].items() if k != "at"}


# ---------- the web server ----------

async def reply(send, status, body, kind=b"application/json"):
    body = body if isinstance(body, bytes) else json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", kind), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def ready():
    """Can this host really read videos? Tested once, on two tiny videos made on the spot."""
    if not hasattr(ready, "answer"):
        with contextlib.suppress(Exception), tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.mp4", Path(tmp) / "b.mp4"
            for f, colour in ((a, "red"), (b, "blue")):
                media.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:s=64x64:r=10:d=0.5", "-pix_fmt", "yuv420p", str(f)])
            ready.answer = score.compare(a, a)[0]["passed"] and not score.compare(a, b)[0]["passed"]
    return getattr(ready, "answer", False)


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            await send({"type": message["type"] + ".complete"})
            if message["type"] == "lifespan.shutdown":
                return
    if scope["type"] != "http":
        return
    path, key = scope["path"].rstrip("/"), os.environ.get("PIXEL_REVERSE_KEY", "")
    if path == "/health":
        ok = await anyio.to_thread.run_sync(ready, limiter=one_at_a_time)
        return await reply(send, 200 if ok else 500, {"ready": ok, "locked": not (key or OPEN)})
    if path == "":
        return await reply(send, 200, {"name": "pixel-reverse", "mcp": "/mcp", "website": "https://shreesha345.github.io/pixel-reverse/"})
    if path.startswith("/files/") and REVERSING:  # the long random name is the permission
        name = path[7:].removesuffix(".zip")
        file = RESULTS / f"{name}.zip"
        if jobs.get(name, {}).get("status") == "done" and file.is_file():
            await send({"type": "http.response.start", "status": 200, "headers": [
                (b"content-type", b"application/zip"), (b"content-length", str(file.stat().st_size).encode())]})
            with open(file, "rb") as f:
                while part := f.read(1 << 20):
                    await send({"type": "http.response.body", "body": part, "more_body": True})
            return await send({"type": "http.response.body", "body": b""})
    if path != "/mcp":
        return await reply(send, 404, {"error": "not found"})
    if not (key or OPEN):
        return await reply(send, 503, {"error": "This server is locked until its owner sets PIXEL_REVERSE_KEY or PIXEL_REVERSE_OPEN."})
    headers = dict(scope["headers"])
    # Vercel writes x-real-ip itself. Elsewhere a caller could make it up, so only the connection counts.
    visitor.set(headers.get(b"x-real-ip", b"").decode("latin-1") if os.environ.get("VERCEL") else (scope.get("client") or [""])[0])
    sent = headers.get(b"authorization", b"")
    if not OPEN and not hmac.compare_digest(sent, f"Bearer {key}".encode()):
        return await reply(send, 401, {"error": "Send your API key as: Authorization: Bearer <key>"})
    # A fresh manager per request needs no startup hook, so this also works on hosts without one.
    manager = StreamableHTTPSessionManager(app=server._mcp_server, json_response=True, stateless=True)
    async with manager.run():
        await manager.handle_request(scope, receive, send)


find_ffmpeg()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", 7860)), log_level="warning")
