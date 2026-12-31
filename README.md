<p align="center">
  <a href="https://shreesha345.github.io/pixel-reverse/"><img src="docs/readme/banner.png" alt="Youngs and Chainguard logos. pixel-reverse: turn a video back into an editable project, and prove it matches. Built for Checkmate: The Chainguard Checks Hackathon"></a>
</p>

<p align="center">
  <a href="https://shreesha345.github.io/pixel-reverse/">Website</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#how-we-use-chainguard-checks">Chainguard Checks</a> ·
  <a href="#add-the-check-to-your-own-repo">Add it to your repo</a>
</p>

# pixel-reverse

You have a finished video, but not the project file. Give your AI agent the **link or file**, and it hands back an **editable project**: every shot cut, every piece of text on its own layer, and a clean picture behind it.

AI agents are quick to say "done, it matches". So nothing here is trusted until it is proven. Strict checks rebuild the video from the project and compare **every pixel, frame and sound sample** with the original. **Chainguard Checks** runs them again on every pull request, on a machine the agent cannot touch.

It is free, MIT licensed, and runs on your own computer.

## The hackathon

Built by [Youngs Agency](https://www.youngsagency.in) for **[Checkmate: The Chainguard Checks Hackathon](https://www.wemakedevs.org/hackathons/checkmate)** by WeMakeDevs and Chainguard, for the **Keep Your Agent in Check** track.

| | |
|---|---|
| **The problem** | An agent that rebuilds or edits a video can be wrong in ways nobody sees: a frame late, a colour slightly off, a word left behind |
| **Our Check** | Rebuilds the video from the project and fails the pull request if anything differs |
| **Who it is for** | Anyone who lets an agent work on video projects kept in Git |
| **A real save** | [Pull request #1](https://github.com/shreesha345/pixel-reverse/pull/1). Everything passed on our computer, then Chainguard failed it: all 180 frames were different. ffmpeg converts colours slightly differently on another machine. We wrote our own whole-number conversion, and it passed |

## Quick start

Tell your agent:

> Install the pixel-reverse skill and MCP server from https://github.com/shreesha345/pixel-reverse

Then:

> Use the pixel-reverse skill to reverse this video: https://...

<details>
<summary><b>Install it yourself</b></summary>

These commands work in PowerShell, macOS and Linux shells. You need Node.js, and either [uv](https://docs.astral.sh/uv/) or Python 3.10 to 3.12.

```
npx skills add shreesha345/pixel-reverse -g -a claude-code
python "$HOME/.claude/skills/pixel-reverse/scripts/run.py" --setup
claude mcp add -s user pixel-reverse -- python "$HOME/.claude/skills/pixel-reverse/scripts/run.py" --mcp
```
Restart Claude Code and type `/mcp` to see it. Use `python3` if your computer has no `python` command.

Without an agent: `python skills/pixel-reverse/scripts/run.py "<link or file>"`
</details>

Setup makes a private Python environment, gets ffmpeg if you do not have it, and adds the official [HyperFrames](https://github.com/heygen-com/hyperframes) skills.

### What you get

| File | What it is |
|---|---|
| `timeline.xml` | The exact timeline, in Final Cut Pro 7 XML, a format Premiere Pro and DaVinci Resolve import |
| `timeline-live-text.xml` | The same edit with text you can retype. Not pixel-exact |
| `hyperframes/` | The video without its text, plus every text as live, animated HTML |
| `captions.srt`, `project.json` | Words, timings, colours, positions and cuts as data |

## How it works

<p align="center"><img src="docs/readme/how-it-works.png" alt="Four layers: your agent runs the skill, the video comes apart, it checks its own work, Chainguard Checks decides"></p>

### 1. Your agent runs the skill
[`SKILL.md`](skills/pixel-reverse/SKILL.md) tells the agent what to do, and [`run.py`](skills/pixel-reverse/scripts/run.py) does it in one command: download, convert if an editor could not open the file, reverse, check, report.

### 2. The video comes apart
[`reverse.py`](skills/pixel-reverse/scripts/reverse.py) works in this order:

1. **Find the cuts.** Each frame is compared with the one before it, *after* moving that one to follow the camera. Movement can be explained that way. A new shot cannot, so cuts are found even in a video that never stops moving.
2. **Read the text** with RapidOCR on sample frames, and again where words appear, vanish or move fast.
3. **Join the readings.** "it's", "it's about", "it's abuot how" and "it's about how" are one phrase, so they become one layer with a start, an end and a path.
4. **Find the letters** with OpenCV. Letters are thin strokes in one colour spread along a line. The things behind them are not, so they stay in the picture. Lines that touch are divided letter by letter.
5. **Guess the backdrop**, with a smooth surface where it is plain and inpainting where it is not.
6. **Solve the layers.** Every text layer is worked out so that *original + clean patch + text layer = original*, to the last pixel. Hide the text layer and the clean picture shows.

The bottom track is your original footage. It is not redrawn, and we say so plainly.

### 3. It checks its own work
Before writing anything, the tool hides all the text in memory and **reads the picture again**. Whatever can still be read is lifted harder, or lifted as text it had missed. It starts as gently as possible and goes through five levels, from only the letters to the whole box, so the picture is damaged no more than needed.

### 4. The strict checks decide
Like the Rust compiler: deny by default, no warnings. Every error has a code, a file and a fix. A check that could not run is a failure.

| Check | Fails when |
|---|---|
| `original` | The original video was edited, or swapped in the pull request |
| `pixel-match` | Any pixel, frame or sound sample differs from the original |
| `clean-edit` | Text can still be read once its layer is hidden, or a text layer is really a slab of footage |
| `hyperframes` | The HTML version has different words, shots or timing |
| `safe` | There are secrets, remote scripts, links out of the folder or stray files |

```
error[E0102]: pixels differ from the original
  --> timeline.xml
   |  1 frames differ, first at frame 7, worst channel error 1/255
   = help: Look at the first bad frame. A layer is missing, moved, disabled or changed.
```
One pixel, one colour channel, one step, in one frame is enough to fail.

## How we use Chainguard Checks

A local pass only proves it works on that computer, and an agent with access to a computer could change the checks there. Chainguard runs the same code in a fresh, empty virtual machine for every pull request.

[`.chainguard/ci.yaml`](.chainguard/ci.yaml) has two checks:

| Check | What it does |
|---|---|
| `evals` | Tests the tool itself, on videos it makes on the spot |
| `reversed-videos` | Runs the strict checks on every reversed video in the repository |

- **Fresh machine each time.** Nothing left over from an earlier run can help a bad project pass.
- **Closed network.** Only `pypi.org` and `files.pythonhosted.org` are open, for installing packages.
- **The original is protected.** The check compares it with the base commit, so a pull request cannot swap in an easier video.
- **Errors land on the file.** They are printed as annotations, with the code and what to do.
- **The agent can read them.** `claude mcp add checks -- chainctl checks mcp` gives it the results, so it can fix its own pull request.

## Add the Check to your own repo

1. Connect the repository to [Chainguard Checks](https://www.chainguard.dev/docs/chainguard/checks).
2. Copy the folder [`template/chainguard`](template/chainguard) into your repository and name it `.chainguard`.
3. Commit your reversed video folders as normal files, not with Git LFS.

That is all. It finds every reversed video by itself, and **passes quietly when there are none**.

**What to change:** set `ref: main` to a commit if you want a fixed version, and raise `timeout` for long videos. Nothing else depends on your project.

## The MCP server

One server gives any agent the skill, the tools, the checks and the evals. It runs on your computer, so there is nothing to host.

| Tool | Use |
|---|---|
| `reverse_video` | Reverse a link or file |
| `check_project`, `run_check` | Run all the strict checks, or one |
| `run_evals` | Test the tool itself |
| `explain_errors` | What each error code means and how to fix it |
| `list_skills`, `get_skill` | Read this skill and the HyperFrames skills |

## Evals: who checks the checker?

```
python skills/pixel-reverse/scripts/run.py --evals
```

- **Good videos must pass exactly.** One of them copies what broke the tool on a real reel: a camera that never stops, words fading in, lines that touch and a word in two colours.
- **30 kinds of broken project must fail**, each with exactly the right error code. Every code needs an eval that triggers it.
- **300 random pictures** must come apart and add back up exactly.
- **Quality can only go up.** The error left behind the text has a limit for six kinds of backdrop. The limits may be lowered, never raised.
- **A real MCP client** talks to the server.

### Measured on real videos

Both passed every strict check, on a normal Windows PC without using the graphics card:

| Video | Size | Shots | Text layers | Time, with all checks |
|---|---|---|---|---|
| Fast social reel: constant motion, overlapping and fading text | 714×1260, 15 s | 10 | 96 | 8 min |
| Product film with cards, charts and labels | 1920×1080, 12 s | 1 | 56 | 8 min 36 s |

Passing means every pixel of every frame matches, and no text could be read with its layer hidden. That reading covers four frames a second, plus the start, middle and end of every shot and text. It does not mean the guessed backdrop is always pretty: see [Limits](#limits). These two videos are not in this repository. The one that is, [`late-noodles`](examples/late-noodles), is checked on every pull request.

## What is in this repo

| Path | What it holds |
|---|---|
| [`skills/pixel-reverse/`](skills/pixel-reverse) | Everything that gets installed: the skill, the tool, the checks, the MCP server and the evals |
| [`.chainguard/`](.chainguard) | The checks that run on this repository |
| [`template/chainguard/`](template/chainguard) | The folder to copy into yours |
| [`examples/late-noodles/`](examples/late-noodles) | A real result, checked on every pull request |
| [`docs/`](docs) | The website |

**Built with** Chainguard Checks, OpenCV, NumPy, RapidOCR, ffmpeg, HyperFrames, GSAP and the Model Context Protocol.

## Limits

- Only text is lifted out. Logos, people and shapes stay in the footage.
- What was behind the text is a guess, because the video never showed it. It is softer on detailed backdrops, and large text over a face or an object can leave marks.
- Text in the scenery, such as a sign or a shirt, is lifted too, because it can be read.
- A big shape that looks like a letter can be lifted as text: a standing person was read as "1", and a round button as "D". Keep that layer switched on and nothing changes.
- It is not instant. See the measured times above.
- HyperFrames text uses the Inter font. Fades and dissolves are not rebuilt. HDR is refused.
- Videos with a varying frame rate, or in formats editors cannot open, are converted first. The match is then to the converted copy.
- Importing into Premiere Pro and DaVinci Resolve themselves is not tested yet, only the file format.

Only reverse videos you made or have the right to edit.

## Licence

[MIT](LICENSE). Made by [Youngs Agency](https://www.youngsagency.in). The Chainguard name and logo belong to Chainguard and show what this project is built on. This is an independent hackathon entry, not a Chainguard product.
