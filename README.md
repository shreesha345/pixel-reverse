# pixel-reverse

Give your AI agent a **video link or file**. Get back an **editable project** that matches the original pixel for pixel.

**[Try the demo page](https://shreesha345.github.io/pixel-reverse/)**. Free, MIT licensed, and it runs on your own computer.

## Use it
```
npx skills add shreesha345/pixel-reverse -g
```
Then tell your agent:

> Use the pixel-reverse skill to reverse this video: https://...

The skill sets itself up the first time: a private Python environment, ffmpeg if you don't have it, and the official [HyperFrames](https://github.com/heygen-com/hyperframes) skills. You need Node.js, and either [uv](https://docs.astral.sh/uv/) or Python 3.10 to 3.12.

Without an agent: `python skills/pixel-reverse/scripts/run.py "<link or file>"`

## What you get
| File | What it is |
|---|---|
| `timeline.xml` | Exact timeline in Final Cut Pro 7 XML, a format Premiere Pro and DaVinci Resolve import |
| `timeline-live-text.xml` | Same edit with retypeable text. Not pixel-exact |
| `hyperframes/` | The video without its text, plus every text as live, animated HTML |
| `captions.srt`, `project.json` | Text, timings, colours and cuts as data |

**How it is exact:** the bottom track is your original footage, not a redraw. Each text is lifted onto its own transparent layer, over a clean patch that hides it. The layers are solved so that together they add back up to the same pixels.

## Strict checks
Deny by default, like a compiler. No warnings, every error has a code, a file and a fix, and a check that cannot run is a failure.

| Check | Fails when |
|---|---|
| `original` | The original video was edited or swapped |
| `pixel-match` | Any pixel, frame, or sound sample differs |
| `clean-edit` | Text can still be read once its layer is hidden |
| `hyperframes` | The HTML version has different words, shots or timing |
| `safe` | There are secrets, remote scripts or stray files |

```
python skills/pixel-reverse/scripts/run.py --check .
```

### In your agent, over MCP
One server hands over the skills, the tools, the checks and the evals. It runs on your own computer, so there is nothing to host. These commands work in PowerShell, macOS and Linux shells:
```
npx skills add shreesha345/pixel-reverse -g -a claude-code
python "$HOME/.claude/skills/pixel-reverse/scripts/run.py" --setup
claude mcp add -s user pixel-reverse -- python "$HOME/.claude/skills/pixel-reverse/scripts/run.py" --mcp
```
Restart Claude Code and type `/mcp` to see it. If your computer has no `python` command, use `python3`.

### On pull requests, with Chainguard Checks
Copy [`template/chainguard`](template/chainguard) into your repo as `.chainguard`, and connect the repo to [Chainguard Checks](https://www.chainguard.dev/docs/chainguard/checks). It checks every reversed video in the repo, and passes quietly if there are none. For a fixed version, change `ref: main` to a commit.

Commit whole project folders as normal files, not with Git LFS.

## Evals
```
python skills/pixel-reverse/scripts/run.py --evals
```
They make their own videos, and test the tool from both sides: good videos must match exactly, and 29 kinds of broken project must each give exactly the right error. Every error code must have an eval that triggers it. Quality limits stop the clean background from getting worse.

## Limits
- Only text is lifted out. Logos, people and shapes stay in the footage.
- What was behind the text is a guess, and is softer on detailed backdrops.
- HyperFrames text uses the Inter font. Fades and dissolves are not rebuilt. HDR is refused.
- Videos with a varying frame rate, or in formats editors cannot open, are converted first. The match is then to the converted copy.
- Not tested yet: importing into Premiere Pro and Resolve, and a live Chainguard Checks run. The Chainguard config passes `chainctl checks validate`.

Only reverse videos you made or have the right to edit. Built for [Checkmate: The Chainguard Checks Hackathon](https://www.wemakedevs.org/hackathons/checkmate).
