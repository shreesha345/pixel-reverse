<p align="center">
  <a href="https://shreesha345.github.io/pixel-reverse/"><img src="docs/readme/banner.png" alt="Youngs and Chainguard logos. pixel-reverse: copy the style of any video and customize it to your needs. Built for Checkmate: The Chainguard Checks Hackathon"></a>
</p>

<p align="center">
  <a href="https://shreesha345.github.io/pixel-reverse/">Website</a> ·
  <a href="#the-problem">Problem</a> ·
  <a href="#the-solution">Solution</a> ·
  <a href="#why-chainguard">Why Chainguard</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#add-the-check-to-your-own-repo">Add it to your repo</a>
</p>

# pixel-reverse

**Copy the style of any video and customize it to your needs.**

An MCP server for AI agents. Give it a video link or file, and it hands back an **editable project**: every shot cut, every text on its own layer, a clean picture behind it. **Chainguard Checks** then compares every frame with the original, on machines the agent cannot touch.

Free, MIT licensed, and runs on your own computer.

## The problem

**You like a video, but you only have the finished file.** The cuts, the text and the layers are baked into one flat picture. To make your own version you start from nothing, or you ask an AI agent to rebuild it.

**Then the agent says "done, it matches". Does it?** Nobody checks 450 frames by eye. A cut lands one frame late. A colour is slightly off. A word is misspelled, or half of it is still in the background. You find out after you have built on top of it.

## The solution

1. **Take the video apart.** pixel-reverse finds the shots, lifts every text onto its own layer and fills in the picture behind it. Now change the words, colours and shots to make it yours.
2. **Compare every frame.** Each frame is put next to the same frame of the original and scored from 0 to 100. A reversed project must match every pixel. A video redrawn in another tool needs 94 on *every* frame, so one bad frame fails it.
3. **Let Chainguard decide.** The agent calls `chainguard_check`. Chainguard repeats the comparison on its own machines and answers pass, or fail with the exact frame and how to fix it. The agent fixes it and asks again.

```
You:         Reverse this video and prove it: https://...
Agent:       reverse_video     ->  project ready
Agent:       chainguard_check  ->  failed. E0102: 180 frames differ, first at frame 0
Agent:       fixes it, pushes
Agent:       chainguard_check  ->  passed. 180 frames, lowest score 100
```

## Why it is needed

- **Agents mark their own homework.** The one that did the work also says whether it is right, and it wants to be finished.
- **Video mistakes are hard to see.** One wrong frame in a 15-second video is on screen for a thirtieth of a second.
- **"It looks right to me" is not proof** for a client, a brand or a teammate who gets the project next.
- **A test the agent can reach is a test the agent can change.** Lowering a limit is easier than fixing a video.

## Why Chainguard

We could run the same checks only on your computer. We do, first, because it is quick. It is not enough:

| | Checks on your computer | Chainguard Checks |
|---|---|---|
| Can the agent change the checks or the result? | Yes, it has your files and your terminal | Not on their machine. A change to the checks shows up in the commit |
| What is left over from earlier runs? | Anything | Nothing: a new, empty virtual machine every time |
| Can the check reach the internet? | Yes | Only the two addresses we allow |
| Does it work anywhere but here? | Unknown | Proven: another computer, another type of processor |
| Can the original be swapped for an easier one? | Easily | No: it is compared with the base branch |
| Who sees the result? | The agent | Everyone, on the pull request |

It also **runs from inside the agent's work**, through our MCP server, and not only at the end. On the example in this repository a verdict took 34 seconds.

**It has already caught what we missed, three times:**

| | Passed on our computer | What Chainguard found |
|---|---|---|
| [Pull request #1](https://github.com/shreesha345/pixel-reverse/pull/1) | Yes | All 180 frames were different: ffmpeg converts colours slightly differently on another machine. We wrote our own whole-number conversion |
| [Pull request #3](https://github.com/shreesha345/pixel-reverse/pull/3) | Yes | It read "explain" as "ex plai n". One bad reading can no longer add spaces |
| [Pull request #6](https://github.com/shreesha345/pixel-reverse/pull/6) | Yes | The hosted server mixed up pull request settings with a visitor's video |

## The hackathon

Built by [Youngs Agency](https://www.youngsagency.in) for **[Checkmate: The Chainguard Checks Hackathon](https://www.wemakedevs.org/hackathons/checkmate)** by WeMakeDevs and Chainguard, for the **Keep Your Agent in Check** track. Who it is for: anyone who lets an agent work on videos.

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

```mermaid
flowchart TD
    V["Video link or file"] --> A["AI agent runs pixel-reverse"]
    subgraph PC["On your computer"]
        A --> C["Find the cuts"] --> R["Read the text"] --> L["Lift each text onto its own layer"] --> G["Fill in the picture behind it"]
        G --> S{"Can text still be read<br/>with the layers hidden?"}
        S -- "yes: lift harder" --> L
        S -- no --> P["Editable project<br/>timeline.xml, HyperFrames, captions"]
        P --> K{"Strict checks<br/>and frame scores"}
        K -- "error code and fix" --> A
    end
    K -- pass --> PR["Pull request"]
    K -- "pass: chainguard_check" --> F
    subgraph CG["On Chainguard's machines"]
        PR --> E["evals: does the checker<br/>still catch every mistake?"]
        PR --> F["reversed-videos: compare<br/>every frame with the original"]
    end
    E --> D{"Both pass?"}
    F --> D
    D -- "no: the exact frame and why" --> A
    D -- yes --> M["Safe to merge"]
```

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
| `score` | A video rebuilt with any other tool has a frame that scores below 94 |

```
error[E0102]: pixels differ from the original
  --> timeline.xml
   |  1 frames differ, first at frame 7, worst channel error 1/255
   = help: Look at the first bad frame. A layer is missing, moved, disabled or changed.
```
One pixel, one colour channel, one step, in one frame is enough to fail.

### 5. Every frame gets a score

Not every rebuild reuses the original. An agent may draw a video again in HyperFrames, Remotion or an editor, and that can never match to the last pixel. So those are scored, 0 to 100, **one frame against one frame**:

1. Both frames are compared in small areas: are the shapes the same, and are the colours the same?
2. The picture is divided into tiles. Half the score is the whole picture and half is its two worst tiles, so a small mistake cannot hide in a big frame.
3. **The lowest frame is the score.** One bad frame fails the video, whatever the average is.

The pass mark is **94 on every frame**. We measured it on five videos rather than guess it:

| What was done to the video | Lowest frame |
|---|---|
| Nothing, only normal compression | 96.2 or more |
| One small extra word | 89.8 to 92.0 |
| Slightly brighter | 86.9 to 87.5 |
| One small wrong patch | 81.4 to 84.0 |
| Moved by two pixels | 51.8 to 81.7 |
| Red and blue swapped | 0 to 39.2 |

```
python skills/pixel-reverse/scripts/run.py --score original.mp4 rebuilt.mp4 -o rebuilds/my-video
```
`-o` keeps both videos in a folder that Chainguard scores again on the pull request. A reversed project does not get this tolerance: it must still match **every pixel**, which is a score of 100.

## The role of Chainguard

pixel-reverse does the work. **Chainguard decides whether to believe it.** The agent that made the video is the worst judge of it: it wants to be finished, and it could change the checks on its own computer. So the final decision is made on a machine it cannot reach.

```mermaid
sequenceDiagram
    actor You
    participant Agent as AI agent
    participant GitHub
    participant VM as Chainguard Checks
    You->>Agent: Reverse this video
    Agent->>Agent: Build it, then fix it until the local checks pass
    Agent->>GitHub: Open a pull request
    GitHub->>VM: Start a fresh, empty machine
    VM->>VM: Was the original swapped?
    VM->>VM: Rebuild the video and compare every frame
    VM->>VM: Try 38 broken projects, all must be caught
    alt a frame falls short
        VM-->>GitHub: Fail, with the frame, its score and an error code
        GitHub-->>Agent: Read the errors and fix the video
        Agent->>GitHub: Push the fix
    else every frame passes
        VM-->>GitHub: Pass, with a table of scores
        GitHub-->>You: Safe to merge
    end
```

| Part | Who does it |
|---|---|
| Taking the video apart, building the project | pixel-reverse, on your computer |
| Finding and fixing mistakes | The agent, with our error codes |
| **The final decision** | **Chainguard Checks, on its own machines** |
| The base image of the server you can host | [Chainguard's Wolfi](https://images.chainguard.dev/directory/image/wolfi-base/overview) |

**Two ways to ask it.** The agent asks while it works, with the MCP tool `chainguard_check`, and gets the scores and errors back. On a pull request it runs by itself, and that result decides what may be merged.

**Whose account does it use?** Always the owner's. `chainguard_check` uses the Chainguard account you signed in to with `chainctl auth login`, or a token of your own in `CHAINCTL_AUTH_TOKEN`. Our server never asks for it or stores it. Pull requests on this repository run in Youngs Agency's Chainguard organisation, through its connection to GitHub. There is no key in the repository, and none is needed. In your own repository they run in your organisation.

A local pass only proves it works on that computer, and an agent with access to a computer could change the checks there. Chainguard runs the same code in a fresh, empty virtual machine for every pull request.

[`.chainguard/ci.yaml`](.chainguard/ci.yaml) has two checks:

| Check | What it does |
|---|---|
| `evals` | Tests the tool itself, on videos it makes on the spot |
| `reversed-videos` | Runs the strict checks on every reversed video in the repository |

- **Fresh machine each time.** Nothing left over from an earlier run can help a bad project pass.
- **Closed network.** Only `pypi.org` and `files.pythonhosted.org` are open, for installing packages.
- **The original is protected.** The check compares it with the base commit, so a pull request cannot swap in an easier video.
- **Scores on the pull request.** A table shows the lowest and average frame score of every video.
- **Errors land on the file.** They are printed as annotations, with the code and what to do.
- **The agent can read them.** `claude mcp add checks -- chainctl checks mcp` gives it the results, so it can fix its own pull request.

## Add the Check to your own repo

1. Connect the repository to [Chainguard Checks](https://www.chainguard.dev/docs/chainguard/checks).
2. Copy the folder [`template/chainguard`](template/chainguard) into your repository and name it `.chainguard`.
3. Commit your reversed video folders as normal files, not with Git LFS.

That is all. It finds every reversed and every scored video by itself, and **passes quietly when there are none**.

**What to change:** set `ref: main` to a commit if you want a fixed version, and raise `timeout` for long videos. Nothing else depends on your project.

## The MCP server

One server gives your agent the skill, the tools, the checks and the evals. It runs on your computer, so your videos stay there.

| Tool | Use |
|---|---|
| `reverse_video` | Reverse a link or file |
| `check_project`, `run_check` | Run all the strict checks, or one |
| `score_video` | Score every frame of a video you rebuilt with any tool |
| **`chainguard_check`** | **The final verdict: every frame compared on Chainguard's machines** |
| `run_evals` | Test the tool itself |
| `explain_errors` | What each error code means and how to fix it |
| `list_skills`, `get_skill` | Read this skill and the HyperFrames skills |

`chainguard_check` needs three things: [`chainctl`](https://edu.chainguard.dev/chainguard/chainctl-usage/how-to-install-chainctl/) signed in, the [`.chainguard` folder](#add-the-check-to-your-own-repo) in your repository, and your work pushed to GitHub. It refuses to run when something is not pushed, because Chainguard would not see it. Without an agent: `python skills/pixel-reverse/scripts/run.py --chainguard .`

## Host your own server

The hosted version is for people who should get **results only**. It does not hand out the skill, the checks or how they work.

**Use ours. It is free, with no key and no account:**
```
claude mcp add --transport http pixel-reverse-score https://pixel-reverse.vercel.app/mcp
```
It scores a rebuilt video against the original, frame by frame. To reverse videos and get Chainguard's verdict, use the [server on your own computer](#the-mcp-server), or host your own.

```mermaid
flowchart LR
    X["Any AI agent"] -- "video links" --> H["Hosted server"]
    H -- "score of every frame" --> X
    H -- "finished project as a ZIP (Docker only)" --> X
    N["Private address, not a video,<br/>over the limit"] -. refused .-> H
```

**With Docker, everything included.** Needs about 3 GB of memory:
```
docker build -f hosting/Dockerfile -t pixel-reverse .
docker run -p 7860:7860 -e PIXEL_REVERSE_OPEN=1 pixel-reverse
```
Set `PIXEL_REVERSE_URL` to its public address so download links work. Put it behind HTTPS before you share it.

**On Vercel, scoring only.** Its free plan has too little memory and time to reverse videos:
```
python hosting/deploy_vercel.py my-pixel-reverse --open
```

**To keep it to yourself,** set `PIXEL_REVERSE_KEY` to any long random text instead of opening it, and connect with that key:
```
claude mcp add --transport http pixel-reverse https://<your address>/mcp --header "Authorization: Bearer <your key>"
```

| Tool | Use |
|---|---|
| `score_video` | Two links in, a score for every frame out |
| `start_reverse`, `reverse_status` | One link in, an editable project out. Docker only |

- **Your choice who gets in.** Open to all, only with a key, or locked, which it is until you choose.
- **Only public https links to video files.** Private and local addresses are refused, also after a redirect.
- **Limits:** 100 MB, 1080p and 1,800 frames (a minute at 30 fps) per video. An open server takes 900 frames, and about 5 videos an hour from each visitor. Projects are deleted after 24 hours.

## Evals: who checks the checker?

```
python skills/pixel-reverse/scripts/run.py --evals
```

- **Good videos must pass exactly.** One of them copies what broke the tool on a real reel: a camera that never stops, words fading in, lines that touch and a word in two colours.
- **38 kinds of broken project must fail**, each with exactly the right error code. Every code needs an eval that triggers it.
- **300 random pictures** must come apart and add back up exactly.
- **Quality can only go up.** The error left behind the text has a limit for six kinds of backdrop. The limits may be lowered, never raised.
- **Only a clear pass from Chainguard counts.** An error, an unfinished run or a commit without a video is never a pass.
- **A real MCP client** talks to both servers. The hosted one must stay locked until its owner opens it, hold its limits, refuse 16 kinds of bad link and never mention how it works.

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
| [`hosting/`](hosting) | The server you can host yourself |
| [`docs/`](docs) | The website |

**Built with** Chainguard Checks, OpenCV, NumPy, RapidOCR, ffmpeg, HyperFrames, GSAP and the Model Context Protocol.

## Limits

- Only text is lifted out. Logos, people and shapes stay in the footage.
- What was behind the text is a guess, because the video never showed it. It is softer on detailed backdrops, and large text over a face or an object can leave marks.
- Text in the scenery, such as a sign or a shirt, is lifted too, because it can be read.
- A big shape that looks like a letter can be lifted as text: a standing person was read as "1", and a round button as "D". Keep that layer switched on and nothing changes.
- A score says how alike two videos look. It cannot tell whether a rebuilt video was really made from a project: an identical copy is refused, but a compressed copy of the original scores well.
- Sound is compared in reversed projects, not in scored ones.
- Heavily compressed videos can score below 94 even when nothing else changed. Render in good quality.
- It is not instant. See the measured times above.
- HyperFrames text uses the Inter font. Fades and dissolves are not rebuilt. HDR is refused.
- Videos with a varying frame rate, or in formats editors cannot open, are converted first. The match is then to the converted copy.
- Importing into Premiere Pro and DaVinci Resolve themselves is not tested yet, only the file format.

Only reverse videos you made or have the right to edit.

## Licence

[MIT](LICENSE). Made by [Youngs Agency](https://www.youngsagency.in). The Chainguard name and logo belong to Chainguard and show what this project is built on. This is an independent hackathon entry, not a Chainguard product.
