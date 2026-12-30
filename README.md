# pixel-reverse

Turn a finished video back into an **editable timeline** that plays back pixel-identical to the original.
An AI agent skill, with the evals that prove the match.

Being built for [Checkmate: The Chainguard Checks Hackathon](https://www.wemakedevs.org/hackathons/checkmate). Early version.

## What you get
| File | What it is |
|---|---|
| `timeline.xml` | Exact timeline (Final Cut Pro 7 XML, a format Premiere Pro and DaVinci Resolve import) |
| `timeline-live-text.xml` | Same edit with retypeable text. Not pixel-exact |
| `captions.srt` | All on-screen text with timings |
| `project.json` | Cuts, text, colours and positions as data |

Inside the timeline, the footage is split at every cut. Each piece of text sits on its own transparent layer, over a clean patch that hides it in the footage. Move, delete or retime the text and the picture underneath stays clean.

**How it is exact:** the bottom track is your original footage, not a redraw. The layers above are solved so that together they add back up to the same pixels.

## Use it
Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and ffmpeg.

```
uv venv --python 3.12 .venv
uv pip install -r requirements.txt
uv pip install --no-deps rapidocr-onnxruntime==1.4.4
```

Then, with the environment active:

```
python skill/scripts/reverse.py input.mp4 -o out/my-video
python skill/scripts/verify.py input.mp4 out/my-video/timeline.xml
```

`verify.py` rebuilds the video from the timeline alone and exits with an error if any pixel, the frame rate, the length or the audio differs.

To use it as an agent skill, copy the `skill` folder into your agent's skills folder as `pixel-reverse`.

## Evals
```
python tests/test_reverse.py
```

The evals generate their own videos. They check that good timelines pass, that deliberately broken ones fail, and that hiding the text leaves a clean picture. `.chainguard/ci.yaml` is meant to run them on every pull request with Chainguard Checks.

## Limits
- Only text is lifted out. Logos, people and shapes stay in the footage.
- The area behind removed text is a guess, and is softer on detailed backgrounds.
- Dissolves are not rebuilt. Variable frame rate and HDR videos are refused.
- Tested on generated videos so far. Import into Premiere Pro and Resolve, and the Chainguard Checks run, are not tested yet.

Only reverse videos you made or have the right to edit.

## Licence
MIT
