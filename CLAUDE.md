# Reverse Any Video: Checkmate hackathon

## Goal
A skill, plus tools and evals, that lets an AI agent rebuild a video as an **editable project** and then edit it.
**Chainguard Checks** runs the evals on every pull request, so an agent's rebuild or edit can only merge if it really matches.

Chainguard does not reverse the video. The agent and our tools do that; Chainguard is the isolated, hard-to-cheat judge.

**Tagline (chosen by the user):** Copy the style of any video and customize it to your needs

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
- Input: just a video link or file. The skill does all setup and work.
- Output: a timeline that is **pixel-identical** to the video and opens in normal editors, plus a HyperFrames project.
- The MCP server provides the skills, the checks and the evals. Chainguard Checks runs the same checks on PRs.
- Evals are strict, like the Rust compiler. They must stay fast, and quality must never drop.
- Free: no payment, no paid HyperFrames features.

## How it works
Everything a user installs is in `skills/pixel-reverse/`:
- `SKILL.md`: instructions for the agent
- `scripts/run.py`: the one command (setup, download, convert, reverse, check, `--mcp`, `--check`, `--evals`). Plain Python until its private environment exists
- `scripts/reverse.py`, in the order it runs:
  - `find_cuts()`: a cut is a change that following the motion cannot explain
  - `track_text()`: joins readings of one phrase into one item. `complete()` widens half-read boxes, `steady()` drops wild ones
  - `rehearse()`: lifts the text off in memory, reads what is left, and lifts that harder. Levels 0 to 4 (`HARDEST`) per item and frame
  - `split_frame()`: shares out the letters where lines touch, then `split()` solves alpha. `find_strokes()` finds the letters, `fill()` guesses the backdrop
  - `media.LAYER_FILES`: at most 3 layer files open at once. Each takes up to 300 MB, so never open one per layer
  - `motion()`: `path` keys are `[frame, x, y]`, or `[frame, x, y, size]` for text that zooms
- `scripts/verify.py`: rebuilds the video from `timeline.xml` and compares every pixel
- `scripts/hyperframes.py`: writes the HyperFrames project
- `scripts/checks.py`: the strict checks and their error codes
- `scripts/score.py`: 0 to 100 per frame for videos rebuilt with other tools (`rebuild.json` marks such a folder). Lowest frame decides, `PASS_MARK` may only go up. Reversed projects must still be pixel-identical
- `scripts/chainguard.py`: the MCP tool `chainguard_check`. Starts a run with `chainctl checks run --watch` on the signed-in account, reads scores and error codes from its log. Took 34 s for `reversed-videos` on 2026-12-31. Never put this in the hosted server: strangers would spend the account's allowance
- `scripts/mcp_server.py`: MCP server. Child processes need `stdin=DEVNULL`, or it hangs on Windows
- `evals/`: tests of the tool itself

`hosting/`: the server for other people. Results only: it must never hand out the skill or how it works (decided by the user, 2026-12-31), and it stays locked without `PIXEL_REVERSE_KEY` or `PIXEL_REVERSE_OPEN=1`.
- Live on the user's Vercel at pixel-reverse.vercel.app, scoring only. That free account also runs client websites and shares 4 CPU hours a month with them, so an open server must keep its limits (900 frames, 60 s, 5 an hour per visitor). The user chose to open it without a key on 2026-12-31: deploy with `python hosting/deploy_vercel.py --open`
- `Dockerfile` also reverses. It was built and tested on 2026-12-31. `hosting/test_app.py` runs with `--evals`

Also: `.chainguard/ci.yaml` (our checks), `template/chainguard/` (for other repos; Checks allows only one `.chainguard` folder per repo), `examples/late-noodles` (a real result), `docs/` (GitHub Pages site; rebuild its assets with `docs/build_page_assets.py`).

Track order: V1 is the original footage split at cuts, then each text lane has a `CLEAN` patch with its `TEXT` layer above it.

Run: `python skills/pixel-reverse/scripts/run.py --evals`
A new error code needs an eval that triggers it. `QUALITY` limits in `test_reverse.py` may only go down.
GrabCut was measured and rejected: it loses the outlines of outlined text.

### Not done
- Lone big shapes are read as letters (a person as "1", a button as "D") and lifted. Ignoring them would loosen the clean-edit check, so that is the user's decision
- Speed: about 45 seconds of work per second of text-heavy video. Reading text is the slow part
- Import test in real Premiere Pro and Resolve (only checked with OpenTimelineIO)
- The "best save" pull request. The repo was connected to Chainguard Checks on 2026-12-31; see why a run failed with `chainctl checks failures`
- Layers for logos, people and shapes; dissolves; HDR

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
