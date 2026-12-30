---
name: pixel-reverse
description: Turn a finished video file into an editable, layered timeline (Premiere Pro / DaVinci Resolve XML) that plays back pixel-identical to the original, with shots split at every cut and on-screen text lifted onto its own layers. Use to reverse, deconstruct or make editable an MP4/MOV when the original project file is missing.
license: MIT
---

# Reverse a video into an editable timeline

Only work on videos the person made or has the right to edit.

## Steps
1. Reverse it, into a new folder:
   `python scripts/reverse.py input.mp4 -o out/name`
2. Prove it matches:
   `python scripts/verify.py input.mp4 out/name/timeline.xml`
   It must report `"identical": true`. If it does not, say so and report the problems. Never edit the verifier or the original to get a pass.
3. Look at a few frames and compare them with the layer names in `project.json`. The text reader makes mistakes: missed lines, wrong letters, dropped spaces. For missed text, run again into another new folder with `--min-score 0.4` or `--sample 0.1`.
4. Tell the person which text was separated and what is still baked into the footage.

## What the person gets
- `timeline.xml`: the exact version. Import it in the editor (Premiere Pro: File > Import. Resolve: File > Import > Timeline).
  - V1 is the original footage, cut into shots.
  - `TEXT: ...` layers are the original letters on transparency.
  - `CLEAN: ...` patches under them hide the letters in the footage.
- `timeline-live-text.xml`: the same, but with retypeable text in Arial. It does not match pixel for pixel.
- `captions.srt`: all text with timings.
- `project.json`: shots, text, colours and positions as data.
- `media/`: keep this folder with the timelines. If it moves, relink the media in the editor.

## Common edits
- Remove text: delete or disable its `TEXT` clip. Keep the `CLEAN` clip.
- Move or fade text: change position or opacity on the `TEXT` clip.
- Reword text: disable the `TEXT` clip and type a new title above it, or start from the live-text timeline.
- Reorder shots: move the V1 clip together with the clips above it.

## Limits
- Logos, people, shapes and graphics stay part of the footage. Only text is lifted out.
- The area behind text is a guess, because the video never showed it. It is good on plain backdrops and softer on detailed ones.
- Dissolves are not rebuilt as transitions.
- Variable frame rate and HDR videos are refused with a message.
- "Identical" is measured on 8-bit RGB frames before export. Any lossy export changes pixels, and editors may round colours slightly differently.
