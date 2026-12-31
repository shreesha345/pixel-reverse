"""Evals for the hosted server: locked without a key, only public https videos, and nothing about how it works leaks out.

  python run.py --evals
"""
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

os.environ.update(PIXEL_REVERSE_REVERSE="1")
os.environ.pop("PIXEL_REVERSE_KEY", None)
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "skills/pixel-reverse/scripts"))
import app  # noqa: E402
import media  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamablehttp_client  # noqa: E402
from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402

NOODLES = HERE.parent / "examples/late-noodles/media/late-noodles.mp4"
KEY = "test-key-for-these-evals"


class Hosted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.url = f"http://127.0.0.1:{s.getsockname()[1]}"
        cls.web = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
        threading.Thread(target=cls.web.run, args=([s],), daemon=True).start()
        while not cls.web.started:
            time.sleep(.05)
        app.URL = cls.url
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        t = Path(cls.tmp.name)
        cls.files = {"https://v.example/original.mp4": t / "a.mp4", "https://v.example/good.mp4": t / "b.mp4", "https://v.example/late.mp4": t / "c.mp4"}
        a, b, c = cls.files.values()
        media.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(NOODLES), "-frames:v", "60", "-an", "-crf", "12", str(a)])
        media.run(["ffmpeg", "-v", "error", "-i", str(a), "-crf", "20", str(b)])
        media.run(["ffmpeg", "-v", "error", "-i", str(a), "-vf", "tpad=start=3:start_mode=clone", "-frames:v", "60", "-crf", "20", str(c)])

    @classmethod
    def tearDownClass(cls):
        cls.web.should_exit = True
        cls.tmp.cleanup()

    def status(self, path, key=None):
        r = urllib.request.Request(self.url + path, data=b"{}" if path == "/mcp" else None, headers={"Authorization": f"Bearer {key}"} if key else {})
        try:
            return urllib.request.urlopen(r).status
        except urllib.error.HTTPError as e:
            return e.code

    def use(self, go, key=KEY):
        """Run go(call) as a real MCP client. Links resolve to local files."""
        async def main():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {key}"} if key else {}) as (i, o, _):
                async with ClientSession(i, o) as s:
                    hello = await s.initialize()

                    async def call(tool, **args):
                        r = await s.call_tool(tool, args)
                        return r.content[0].text if r.isError else json.loads(r.content[0].text)
                    return await go(s, hello, call)
        with mock.patch.dict(os.environ, PIXEL_REVERSE_KEY=KEY), mock.patch.object(app, "fetch", lambda u, to: Path(shutil.copy(self.files[u], to))):
            return asyncio.run(main())

    def test_locked_without_the_right_key(self):
        self.assertEqual(self.status("/mcp"), 503)
        self.assertEqual(self.status("/mcp", "anything"), 503)
        with mock.patch.dict(os.environ, PIXEL_REVERSE_KEY=KEY):
            self.assertEqual(self.status("/mcp"), 401)
            self.assertEqual(self.status("/mcp", KEY + "x"), 401)
            self.assertNotIn(self.status("/mcp", KEY), (401, 503))

    def test_open_server_needs_no_key_but_has_limits(self):
        links = {"original_url": "https://v.example/original.mp4", "rebuilt_url": "https://v.example/good.mp4"}

        async def go(s, hello, call):
            return [await call("score_video", **links) for _ in range(3)]
        app.used.clear()
        self.addCleanup(app.used.clear)
        with mock.patch.object(app, "OPEN", True), mock.patch.object(app, "PER_VISITOR", 2):
            a, b, c = self.use(go, key=None)
            self.assertTrue(a["passed"] and b["passed"])
            self.assertIn("limit for this hour", c)
            self.assertEqual(list(app.used), ["127.0.0.1"])
            # One visitor's limit is not another's, but the server as a whole has one too.
            app.visitor.set("someone else")
            app.take_turn()
            with mock.patch.object(app, "PER_SERVER", 3), self.assertRaises(ToolError):
                app.visitor.set("a third")
                app.take_turn()

    def test_health_really_scores(self):
        self.assertEqual(self.status("/health"), 200)

    def test_only_public_https_links(self):
        """None of these may be opened, whatever they would answer."""
        with mock.patch.object(socket, "create_connection", side_effect=AssertionError("connected")):
            for url in ("http://example.com/a.mp4", "file:///etc/passwd", "ftp://example.com/a.mp4", "https://127.0.0.1/a.mp4", "https://localhost/a.mp4",
                        "https://10.0.0.8/a.mp4", "https://192.168.1.1/a.mp4", "https://169.254.169.254/latest/meta-data", "https://0.0.0.0/", "https://2130706433/",
                        "https://100.64.0.1/", "https://[::1]/", "https://example.com:8443/a.mp4", "https://me:pw@example.com/a.mp4", "-o", ""):
                with self.subTest(url), self.assertRaises(ToolError):
                    app.fetch(url, Path(self.tmp.name) / "x")

    def test_redirects_are_checked_and_pages_refused(self):
        class Fake:
            status, body, place = 302, b"", "https://169.254.169.254/"

            def __init__(self, host, ip):
                pass

            def request(self, *a, **k):
                pass

            def getresponse(self):
                return self

            def getheader(self, *a):
                return self.place

            def read(self, n):
                out, Fake.body = Fake.body[:n], Fake.body[n:]
                return out

            def close(self):
                pass
        real = socket.getaddrinfo
        with mock.patch.object(app, "Pinned", Fake), mock.patch.object(
                socket, "getaddrinfo", lambda h, *a: [(0, 0, 0, "", ("93.184.215.14", 443))] if h == "ok.example" else real(h, *a)):
            with self.assertRaisesRegex(ToolError, "cannot be used"):
                app.fetch("https://ok.example/a", Path(self.tmp.name) / "x")
            Fake.status, Fake.body = 200, b"#EXTM3U\nhttp://169.254.169.254/"
            with self.assertRaisesRegex(ToolError, "not an MP4"):
                app.fetch("https://ok.example/a", Path(self.tmp.name) / "x")
            Fake.body = b"\0\0\0\x20ftypisom" + b"\0" * 5000
            with mock.patch.object(app, "MAX_BYTES", 4000), self.assertRaisesRegex(ToolError, "over"):
                app.fetch("https://ok.example/a", Path(self.tmp.name) / "x")

    def test_scores_and_says_nothing_about_itself(self):
        async def go(s, hello, call):
            tools = await s.list_tools()
            said = hello.model_dump_json() + tools.model_dump_json() + (await s.list_resources()).model_dump_json() + (await s.list_prompts()).model_dump_json()
            good = await call("score_video", original_url="https://v.example/original.mp4", rebuilt_url="https://v.example/good.mp4")
            late = await call("score_video", original_url="https://v.example/original.mp4", rebuilt_url="https://v.example/late.mp4")
            with mock.patch.object(app, "MAX_FRAMES", 30):
                long = await call("score_video", original_url="https://v.example/original.mp4", rebuilt_url="https://v.example/good.mp4")
            self.assertIn("Unknown tool", await call("get_skill", name="pixel-reverse"))
            return {t.name for t in tools.tools}, said + json.dumps([good, late, long]), good, late, long
        names, said, good, late, long = self.use(go)
        self.assertEqual(names, {"score_video", "start_reverse", "reverse_status"})
        self.assertTrue(good["passed"])
        self.assertEqual(good["frames"], 60)
        self.assertFalse(late["passed"])
        self.assertLess(late["score"], late["pass_mark"])
        self.assertIn("limit", long)
        for word in ("SKILL", "skill", "OCR", "OpenCV", "inpaint", "similarity", "ffmpeg", "run.py", str(HERE), self.tmp.name):
            self.assertNotIn(word, said)

    def test_reverse_gives_a_project_and_no_paths(self):
        async def go(s, hello, call):
            job = (await call("start_reverse", video_url="https://v.example/original.mp4"))["job"]
            for _ in range(600):
                r = await call("reverse_status", job=job)
                if r["status"] in ("done", "failed"):
                    return r
                await asyncio.sleep(.5)
        with mock.patch.dict(os.environ, CHAINGUARD_BASE_REVISION="0" * 40):  # as when Chainguard runs this eval
            r = self.use(go)
        self.assertEqual(r["status"], "done", r)
        self.assertTrue(r["result"]["passed"], r)
        self.assertIn("FRESH", " ".join(r["result"]["text"]))
        file, _ = urllib.request.urlretrieve(r["result"]["download"], Path(self.tmp.name) / "p.zip")
        with zipfile.ZipFile(file) as z:
            self.assertIn("timeline.xml", z.namelist())
            self.assertNotIn("report.json", z.namelist())
        self.assertEqual(self.status("/files/guess.zip"), 404)
        self.assertEqual(self.status("/files/../app.zip"), 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
