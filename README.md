# Short-form video system

A complete, reproducible pipeline for making retention-engineered vertical video
(YouTube Shorts / Reels / TikTok) — research, scripting frameworks, real Blender 3D,
sound design, frame-exact assembly and burned-in karaoke captions.

Built from a study of 106 social-media skills plus published 2025–2026 retention
research. Read [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md) for the craft and
[`docs/CONSTRAINTS.md`](docs/CONSTRAINTS.md) for what this sandbox can and cannot do.

---

## The pipeline

```
refs/*.mp4 ──► tools/analyze_refs.py ──► refs/_analysis/   (frame-by-frame teardown)
                        │
                        ▼
        videos/001/project.json   ← the beat sheet (WATCH framework)
                        │
                        ▼
        tools/build_timeline.py   ← probes real VO durations, resolves xfade
                        │            overlaps, emits word-level captions
        ├─ build/timeline.json
        └─ build/captions.ass
                        │
   tools/3d/render_sting.py ──► assets/3d/title/frame_*.png  (Cycles, headless)
   tools/sfx.py           ──► assets/sfx/*.wav               (original synthesis)
                        │
                        ▼
        tools/render.py  ──► segments → xfade chain → audio bus
                            → captions + grain + grade → H.264
                        │
                        ▼
        videos/001/out/001_dopamine_short.mp4
```

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install numpy pillow opencv-python-headless imageio-ffmpeg bpy

# 1. teardown reference Shorts (drop files into refs/ first)
.venv/bin/python tools/analyze_refs.py refs --out refs/_analysis

# 2. build the timeline from the beat sheet
.venv/bin/python tools/build_timeline.py videos/001/project.json

# 3. sound design (duration comes from the timeline)
.venv/bin/python tools/sfx.py videos/001/assets/sfx --duration 57.09

# 4. 3D hero frames (needs the stub env; see below)
export LD_LIBRARY_PATH=$PWD/tools/3d/libstubs
.venv/bin/python tools/3d/render_sting.py --frames 66 --fps 30 --samples 10 \
    --out videos/001/assets/3d/title

# 5. assemble
.venv/bin/python tools/render.py videos/001
```

## Blender without a Blender binary

`blender` is not installed here and cannot be downloaded, but the `bpy` wheel on PyPI is
Blender 5.0.1 as an importable module. It refuses to load without X11/GL runtime
libraries, and the sandbox is not root. `tools/3d/build_stubs.py` generates ABI-correct
stubs for exactly the absent sonames and symbols:

```bash
.venv/bin/python tools/3d/build_stubs.py
export LD_LIBRARY_PATH=$PWD/tools/3d/libstubs
.venv/bin/python -c "import bpy; print(bpy.app.version_string)"
```

Rendering uses **Cycles on the CPU** with the bundled OpenImageDenoise, so no GL context
is ever created and the stubbed entry points are linked but never called.

## Repo layout

| Path | What it is |
|---|---|
| `docs/PLAYBOOK.md` | The craft: retention math, 11 hook mechanisms, WATCH, writing for the ear, edit system, 2026 signal stack, reverse-engineering method |
| `docs/CONSTRAINTS.md` | Verified environment limits and every quality decision taken under them |
| `tools/analyze_refs.py` | Frame-by-frame reference teardown (cuts, shot lengths, motion, hook window, palette, onsets, cut-to-beat sync) |
| `tools/build_timeline.py` | Beat sheet → frame-exact EDL + karaoke captions |
| `tools/render.py` | Assembly: zoompan segments, xfade chain, audio bus, captions, grade, encode |
| `tools/sfx.py` | Original whoosh / impact / riser / bed synthesis |
| `tools/3d/render_sting.py` | Headless Cycles title sting |
| `tools/3d/build_stubs.py` | Makes `bpy` loadable on a host with no X11/GL |
| `videos/001/` | The first finished Short: beat sheet, assets, EDL, output |

## Notes on storage

Blender frame sequences are reproducible from `tools/3d/render_sting.py` (seeded render)
and are gitignored; the hero frame `frame_0001.png` is kept so the hook frame is always
inspectable. Intermediate render segments are gitignored too. Everything needed to
rebuild the video — beat sheet, plates, voiceover, EDL, captions, SFX, tooling — is kept.

## Honesty rules this repo follows

- No fabricated statistics. Where a widely-repeated stat turned out to be unsourced, the
  playbook says so instead of repeating it.
- No invented frames. An agent cannot watch a video from a link; references are analysed
  from files, and gaps are named.
- No bait-and-switch hooks. The payoff must deliver what the hook sold.
- AI-generated voice and visuals are disclosed as altered content where the platform
  requires it.
