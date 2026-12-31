---
name: pixel-reverse
description: Turn a video link or file into an editable project - a Premiere Pro / DaVinci Resolve timeline that matches the original pixel for pixel, and a HyperFrames project with the on-screen text as live HTML. Sets itself up, then proves the result with strict checks. Use when someone gives a video link or file and wants to reverse, recreate, deconstruct or edit it without the original project file.
license: MIT
---

# Reverse a video into an editable project

The person gives a link or a file. You do everything else. It is free and runs on their computer.
Only work on videos the person made or has the right to edit. If that is unclear, ask once.

`<SKILL>` below is the folder that holds this file. Use `python3` where `python` is not available.

## 1. Set up (first time only)
`python <SKILL>/scripts/run.py --setup`
It builds a private Python environment, fetches ffmpeg if it is missing, and installs the official HyperFrames skills if they are missing. Tell the person that before you run it.

## 2. Reverse
`python <SKILL>/scripts/run.py "<link or file>"`
A video full of text takes about 45 seconds of work per second of video, checks included. Simple videos are faster. Say how long it may take before you start, and run it in the background if you can. The result goes to a new folder, `reversed/<name>`, and the last thing printed is a JSON report.

## 3. Get to zero errors
The work is done only when the report says `"passed": true`. The checks are strict: there are no warnings, and a check that could not run is a failure. Each error has a code, a file and a `help` line.
- `E0201` (text still readable): run again with `--sample 0.1` or `--min-score 0.45`.
- `E0202` (a layer is not letters): a shape was read as text. Run again with `--min-score 0.8`.
- Anything else: follow its `help` line.

Never edit the checks, `project.json` or the original video to get a pass. If two more tries do not fix it, show the person the errors.

## 4. Look, then hand over
Compare the words in the report with a few frames. The reader can miss text or misspell it. Then tell the person:
- which text was separated, and what is still part of the footage
- whether the video had to be converted first (`converted` in the report), because the match is then to the converted copy
- where the files are

| File | Use |
|---|---|
| `timeline.xml` | Exact timeline. Premiere Pro: File > Import. Resolve: File > Import > Timeline |
| `timeline-live-text.xml` | Same edit with retypeable text. Not pixel-exact |
| `hyperframes/` | Live HTML version, for editing with an agent |
| `captions.srt`, `project.json` | Text, timings, colours and cuts as data |

## 5. Make edits
**In an editor:** work in a copy of `timeline.xml`. `TEXT` clips are the letters, and the `CLEAN` clip under each one hides the letters in the footage. To remove text, delete the `TEXT` clip and keep the `CLEAN` clip. If the folder moved, relink to its `media/` folder.

**With HyperFrames:** copy the `hyperframes/` folder and edit the copy, so the original project keeps passing.
1. Read the installed `/hyperframes` skill first. It holds the rules for editing and the way to run its command line. `/hyperframes-cli` covers the commands, `/hyperframes-registry` ready-made effects, `/media-use` images, sound and voice.
2. Words and colours are variables at the top of `index.html` (`text1`, `color1`, ...). Each shot is a `<video>`, each text a `<div class="clip text">`, and movement is on the GSAP timeline.
3. Run its `check`, then `preview`. Render locally with `render`.

Stay free: do not use HyperFrames `reverse`, cloud rendering or anything that needs a paid plan unless the person asks.

## 6. Score a video you rebuilt yourself
If you redraw a video in HyperFrames or any other tool, it cannot match to the last pixel, so it is scored instead:
`python <SKILL>/scripts/run.py --score original.mp4 rebuilt.mp4 -o rebuilds/<name>`
Every frame gets 0 to 100, and **every single frame must reach the pass mark, 94**. Work through `frames_below`, look at `picture` (original, rebuilt, difference at the worst frame), fix, render again, and repeat until `"passed": true`. Never score a copy or a compressed version of the original: that proves nothing. Commit the `-o` folder, and Chainguard Checks scores it again on the pull request.

## 7. Let Chainguard decide
Passing here only proves it on this computer. Chainguard Checks repeats the comparison on its own machines, frame by frame, where neither you nor the person can change the checks.
1. The repository needs a `.chainguard` folder (copy `template/chainguard` from github.com/shreesha345/pixel-reverse) and a connection to Chainguard Checks. The person must be signed in to `chainctl`. Signing in is for them to do.
2. Ask the person before you commit or push. Chainguard only sees what is on GitHub.
3. Call the MCP tool `chainguard_check`, or run `python <SKILL>/scripts/run.py --chainguard <repo>`. It uses the person's own Chainguard account.
4. If `passed` is false, fix what `errors` says, push again and ask again. Only then tell the person it is proven.

## MCP server
`python <SKILL>/scripts/run.py --mcp` serves this skill, the installed HyperFrames skills, the checks and the evals to any agent. Run `--setup` once before adding it:
`claude mcp add pixel-reverse -- python <SKILL>/scripts/run.py --mcp`

Tools: `list_skills`, `get_skill`, `reverse_video`, `check_project`, `run_check`, `score_video`, `chainguard_check`, `run_evals`, `explain_errors`.

Chainguard Checks runs the same checks on pull requests. To read those results, add Chainguard's own server: `claude mcp add checks -- chainctl checks mcp`

## Limits
- Only text is lifted out. Logos, people and shapes stay in the footage, and so does very short or heavily blurred text the reader is unsure about.
- The area behind text is a guess, because the video never showed it. It is softer on detailed backdrops, and large text over a face or an object can leave marks. Look at `hyperframes/assets/clean.mp4` and tell the person where.
- HyperFrames text uses the Inter font, so its letter shapes differ from the original.
- Dissolves and text fades are not rebuilt as effects. HDR is refused.
- A big shape that looks like a letter, such as a standing person read as "1" or a button read as "D", is lifted as text too. Tell the person, so they keep that `TEXT` layer switched on.
- Links that need a login do not work. Ask for the file instead.
