"""Evals for asking Chainguard: only its own clear pass counts, and nothing unpushed is ever judged.

The two verdicts are copied from real runs on this repository. No account or network is needed here.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chainguard  # noqa: E402

GOOD = "setup: ready\nexamples/late-noodles: 180 frames compared, lowest score 100.0 (frame 0), average 100.0\nexamples/late-noodles: ok\n"
BAD = """examples/late-noodles: 1 error(s)

error[E0102]: pixels differ from the original
  --> examples/late-noodles/timeline.xml
   |  180 frames differ, first at frame 0, worst channel error 2/255
   = help: Look at the first bad frame. A layer is missing, moved, disabled or changed.

"""


class AskChainguard(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.repo = self.dir / "repo"
        self.git("init", "-q", "--bare", str(self.dir / "github"), at=self.dir)
        self.git("init", "-q", str(self.repo), at=self.dir)
        (self.repo / ".chainguard").mkdir()
        (self.repo / ".chainguard/ci.yaml").write_text("version: 1\n")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one")
        self.git("remote", "add", "origin", str(self.dir / "github"))
        self.git("push", "-q", "origin", "HEAD:main")
        self.git("fetch", "-q")

    def git(self, *args, at=None):
        subprocess.run(["git", *args], cwd=at or self.repo, check=True, capture_output=True)

    def ask(self, outcome="PASSED", log=GOOD, code=0, signed_in=True, stdout=None, checks=None):
        real, self.calls = chainguard.run, []

        def fake(*cmd, **k):
            if cmd[0] == "git":
                return real(*cmd, **k)
            self.calls.append(cmd[1:])
            out = {"run": "runs/1", "revision": "abc", "outcome": outcome, "checks": [{"check": "reversed-videos", "outcome": outcome}] if checks is None else checks}
            kind = " ".join(cmd[1:3])
            return subprocess.CompletedProcess(cmd, {"auth status": 0 if signed_in else 1, "checks run": code}.get(kind, 0),
                                               {"checks run": json.dumps(out) if stdout is None else stdout, "checks logs": log}.get(kind, ""), "no plan")
        with mock.patch.object(chainguard, "run", fake), mock.patch.object(chainguard, "chainctl", lambda: "chainctl"):
            return chainguard.judge(self.repo)

    def test_real_pass(self):
        r = self.ask()
        self.assertTrue(r["passed"])
        self.assertEqual(r["scores"], [{"video": "examples/late-noodles", "frames": 180, "score": 100, "lowest_frame": 0, "average": 100}])

    def test_real_failure_says_what_to_fix(self):
        r = self.ask("FAILED", BAD, 1)
        self.assertFalse(r["passed"])
        self.assertEqual([(e["code"], e["file"]) for e in r["errors"]], [("E0102", "examples/late-noodles/timeline.xml")])
        self.assertIn("first at frame 0", r["errors"][0]["detail"])

    def test_only_a_clear_pass_counts(self):
        for name, how in {"exit code": {"code": 1}, "outcome": {"outcome": "ERRORED"}, "errors in the log": {"log": BAD}, "check did not run": {"checks": []},
                          "nothing to check": {"log": "No reversed videos here. Nothing to check.\n"}}.items():
            with self.subTest(name):
                self.assertFalse(self.ask(**how)["passed"])
        with self.assertRaisesRegex(RuntimeError, "no verdict"):
            self.ask(stdout="")

    def test_what_chainguard_cannot_see_is_refused(self):
        def refused(why):
            with self.assertRaisesRegex(ValueError, why):
                self.ask()
            self.assertNotIn("run", [c[1] for c in self.calls])
        (self.repo / "new.txt").write_text("x")
        refused("not committed")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "two")
        refused("not pushed")
        shutil.rmtree(self.repo / ".chainguard")
        refused("no .chainguard folder")

    def test_not_signed_in_and_bad_names(self):
        with self.assertRaisesRegex(ValueError, "not signed in"):
            self.ask(signed_in=False)
        for name in ("--token", "a b", ""):
            with self.assertRaises(ValueError):
                chainguard.judge(self.repo, name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
