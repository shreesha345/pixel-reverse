# Reverse Any Video: Checkmate hackathon

## Goal
A skill, plus tools and evals, that lets an AI agent rebuild a video as an **editable project** and then edit it.
**Chainguard Checks** runs the evals on every pull request, so an agent's rebuild or edit can only merge if it really matches.

Chainguard does not reverse the video. The agent and our tools do that; Chainguard is the isolated, hard-to-cheat judge.

## Hackathon facts (read 2026-12-31, re-check before submitting)
Source: https://www.wemakedevs.org/hackathons/checkmate (`/resources`, `/rules`, `/schedule`)

- Hacking: Jan 28 to Jan 31, 2027. The schedule page says submissions close Jan 31, 11:59 PM IST. No late entries.
- Teams of 1 to 4. Every member signs up for Checks through the hackathon link and registers with their Chainguard Organization UID.
- Building early is allowed. Existing projects need significant changes during the hackathon week, must be declared, and only the new work is judged.
- **The Check must run on Chainguard Checks**, from `.chainguard/` in a public github.com repo.
- One track per project. Ours (proposed): **Keep Your Agent in Check**, a Check that catches coding-agent mistakes, or an agent that uses Checks to fix its own work.
- Coding agents are allowed, but the team must be able to explain everything submitted.

### Submission
- [ ] Public GitHub repo with the Check in `.chainguard/`
- [ ] README: what it does, how to add it to another project, what to change
- [ ] Open source licence (MIT or Apache 2.0)
- [ ] "Best save": one PR where the Check fails on a real problem, then passes after the fix. Weakening the Check or just re-running it does not count
- [ ] Demo video, 3 minutes or less
- [ ] A few lines of feedback on Checks
- [ ] Optional Firedrill side track: needs an app that opens in a browser

### Scoring
Useful to others 30, Easy to reuse 20, Well built 20, Original idea 20, Clear demo 10.
Finalists' Checks are copied into a repo they have never run in. The Check must work after copying one folder and pass quietly when there is no video project to look at.

## Current scope (decided by the user, 2026-12-31)
Input: a finished video. Output: a timeline that plays back **pixel-identical** to it and opens in normal editors (Premiere Pro, DaVinci Resolve).

## How it works
- `skill/SKILL.md`: instructions for the agent
- `skill/scripts/reverse.py`: finds cuts and text, writes the layers and timelines
- `skill/scripts/verify.py`: rebuilds the video from `timeline.xml` and compares every pixel. The judge; keep it independent of `reverse.py`
- `skill/scripts/timeline.py`: writes and reads Final Cut Pro 7 XML
- `skill/scripts/media.py`: ffmpeg I/O and compositing
- `tests/test_reverse.py`: evals on generated videos, both must-pass and must-fail
- `.chainguard/ci.yaml`: runs the evals on Chainguard Checks (not yet validated or run there)

Track order: V1 original footage split at cuts, then for each text lane a `CLEAN` patch with its `TEXT` layer above it.
`split()` solves alpha so that layer over patch equals the original in 8-bit maths. Pixels that rounding cannot hit become opaque originals.
The match is exact because V1 is the original footage. The real value, and the thing to test, is how clean the picture is once a layer is edited.

Run: `.venv/Scripts/python tests/test_reverse.py`
Setup: `uv pip install -r requirements.txt`, then `uv pip install --no-deps rapidocr-onnxruntime==1.4.4`

### Not done
- Import test in real Premiere Pro and Resolve (only checked with OpenTimelineIO)
- Real-world videos; tests so far use generated ones
- Layers for logos, people and shapes; dissolves; variable frame rate; HDR
- A portable Check that other repos can copy, and quiet behaviour when there is no video project

## Chainguard Checks: what matters here
Docs: https://www.chainguard.dev/docs/chainguard/checks/configuration.md (index: https://edu.chainguard.dev/llms.txt)

- Beta, github.com only. Free Starter plan: 30,000 vCPU minutes a month.
- Each check gets a fresh microVM: 2 vCPU, 8 GB RAM, 14 GB disk. `medium` (4 vCPU, 16 GB) is the maximum on Starter. Up to 4 VMs per run.
- Usually **arm64**. No KVM. Do not assume a GPU.
- Only BusyBox and GNU tar are preinstalled. List everything else in `packages`. Seen in Wolfi for arm64: `ffmpeg`, `chromium`, `nodejs-22`, `npm`, `python-3.13`, `py3.13-pillow`, `tesseract`, `gitleaks`.
- **No network by default.** Add hosts under `network.egress`. Keep the compare step offline.
- `/tmp` is in memory; put frames in `/var/tmp`.
- Git LFS files arrive as pointers, so commit small fixtures normally.
- `outputs` pass files between checks: 64 MiB and 10,000 files each. Pass MP4s, not frame dumps.
- `foreach` with a `plans` command runs one check per video project; an empty list runs nothing.
- `::error file=...,line=...::message` annotates the PR; `::sandbox-summary::` adds a Markdown summary.
- `.yaml` only. Use either `.chainguard/ci.yaml` or `.chainguard/ci/`, never both. Stray files (README, `.yml`, scripts) can make the config invalid.
- Helper code can come from a public repo with `inputs.git` pinned to a commit. It is fetched outside the VM, so no egress is needed.

Example (not yet run):

```yaml
version: 1
environment:
  packages: [nodejs-22, ffmpeg, chromium]
checks:
  match:
    cmd: node tools/check-match.mjs
    timeout: 10m
```

### Commands
```
scoop install main/chainctl                  # Windows
chainctl develop init                        # in the repo: sign in and connect it
chainctl checks validate .                   # offline, no account needed
chainctl checks failures .                   # why a PR failed
claude mcp add checks -- chainctl checks mcp # gives Claude Code the results
```

### Optional: Chainguard Agent Skills (beta)
Scans and hardens our own `SKILL.md` and returns a `HARDENING.md` report. An extra, not a replacement for Checks.
`chainctl skills harden ./<skill> --group ORG --wait --timeout 30m`
Needs a skills entitlement and accepted terms. Unconfirmed whether a free Starter org can get one.

## Rules for this repo
- Only use videos we made or have the right to use, especially in this public repo.
- No secrets in the repo.
- Never loosen a threshold or edit an eval to make a rebuild pass. Fix the rebuild.
- Say plainly that V1 reuses the original footage. Do not present it as regenerated from scratch.
- Every eval needs a fixture that must pass and one that must fail.
- The installed `reverse-any-video` skill belongs to HyperFrames and its reverse feature is Pro only. Do not copy its text or depend on it.
- Do not claim "any video" or "in seconds" without measured results. Start with motion graphics, text and UI videos; live footage is much harder to make editable.
