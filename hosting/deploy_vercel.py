"""Put the scoring server on your own Vercel account:  python hosting/deploy_vercel.py [name] [--open]

It copies only the files the server needs. With --open anyone can use it without a key, with
tighter limits. Otherwise it stays locked until you set PIXEL_REVERSE_KEY in the project's settings on vercel.com and run this again. Reversing is too heavy for Vercel, use Docker for that."""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPEN = "--open" in sys.argv
NAME = next((a for a in sys.argv[1:] if a != "--open"), "pixel-reverse")

tmp = tempfile.mkdtemp(prefix="pixel-reverse-deploy-")
try:
    site = Path(tmp) / NAME
    (site / "scripts").mkdir(parents=True)
    for f in ("app.py", "requirements.txt"):
        shutil.copy(HERE / f, site / f)
    for f in ("media.py", "score.py"):
        shutil.copy(HERE.parent / "skills/pixel-reverse/scripts" / f, site / "scripts" / f)
    (site / ".python-version").write_text("3.12\n")
    (site / "vercel.json").write_text(json.dumps({"functions": {"app.py": {"maxDuration": 300, "memory": 2048}}}))
    vercel = shutil.which("vercel") or sys.exit("Install the Vercel command first: npm i -g vercel")
    subprocess.run([vercel, "link", "--yes", "--project", NAME], cwd=site, check=True)
    sys.exit(subprocess.call([vercel, "deploy", "--prod", "--yes", *(["--env", "PIXEL_REVERSE_OPEN=1"] if OPEN else [])], cwd=site))
finally:  # Windows may hold the folder for a moment after the deploy, and it has a short-lived token in it
    for _ in range(20):
        shutil.rmtree(tmp, ignore_errors=True)
        if not Path(tmp).exists():
            break
        time.sleep(.5)
