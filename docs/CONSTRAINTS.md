# Environment truth & constraints

Written so nothing downstream is built on a guess. Every line below was verified by
running a command in this sandbox, not assumed.

## Network egress — the hard blocker

Only these hosts are reachable:

```
github.com   codeload.github.com   api.github.com
registry.npmjs.org   pypi.org   files.pythonhosted.org
```

Verified unreachable: **`youtube.com` → HTTP 000**. Also unreachable: every other host,
which rules out `blender.org` downloads, GitHub *release assets* (served from
`objects.githubusercontent.com`), Hugging Face, and any TTS endpoint.

### Consequence 1 — the 9 reference Shorts cannot be watched from here
There is no path from this sandbox to YouTube. Per the `viral-reverse-engineering`
skill's own sourcing rule ("an agent usually cannot watch a video from a link"), the
correct behaviour is to **analyse observable signal and name the gaps**, never to
invent frames. `tools/analyze_refs.py` is built and waiting: drop the MP4s into `refs/`
and it produces a full frame-by-frame teardown.

### Consequence 2 — `openai-edge-tts` cannot run here
The repo (`research/openai-edge-tts`) wraps Microsoft's Edge neural TTS, which calls
`speech.platform.bing.com`. That host is blocked, so the server cannot fetch audio.
What was taken from it instead: the architecture (OpenAI-compatible `/v1/audio/speech`
surface, voice + rate/pitch parameters, streaming) and its role as the local-TTS tier of
a multi-tier voice stack. Narration for video #1 was produced with the sandbox's own
neural TTS tool instead.

### Consequence 3 — no Blender binary, so Blender was installed as a Python module
`blender` is not on this image and cannot be downloaded. The `bpy` wheel on PyPI *is*
Blender (5.0.1) as an importable module, and PyPI is reachable — so 3D is real Cycles,
not a simulation. Getting it to load required solving a dependency problem:
`bpy/__init__.so` declares `DT_NEEDED` entries for X11/GL libraries that do not exist
here, and the sandbox is not root, so `apt-get install` is unavailable
(`E: Could not open lock file /var/lib/dpkg/lock-frontend`).

`tools/3d/build_stubs.py` resolves it in three steps:
1. Emit a stub shared object for each **genuinely absent** soname (libXrender.so.1,
   libXi.so.6, libxkbcommon.so.0, …) so the loader's dependency walk succeeds.
2. Define, inside each stub, only the symbols its dependents actually import and that
   nothing reachable already defines.
3. Emit a linker **version script** for versioned references such as
   `xkb_state_update_mask@V_0.5.0`, which an unversioned stub cannot satisfy.

Two traps worth recording, because both produced silent breakage:
- **Never stub a soname that exists.** Stubbing `libexpat.so.1` shadowed the real library
  and broke Python itself (`undefined symbol: XML_SetStartElementHandler`).
- **GNU ld version scripts want bare nodes and `;` separators.** `VERSION { … }` wrappers
  and comma-separated symbol lists are both syntax errors.

Headless use is safe because we render **Cycles on the CPU**: no GL context is created, so
the stubbed entry points are linked but never called.

## Machine

| | |
|---|---|
| CPU | 2 cores |
| RAM | 3 GB |
| Disk | 20 GB free |
| Python | 3.11.2 (venv at `.venv`) |
| ffmpeg | **not installed** — obtained as a static binary from the `imageio-ffmpeg` wheel |
| ffprobe | not available — durations are parsed from `ffmpeg -i` |
| Fonts | DejaVu only (`/usr/share/fonts/truetype/dejavu`) |
| GPU | none |

## Measured costs (plan around these)

| Operation | Cost |
|---|---|
| Cycles 1080×1920, 12 spp, simple scene | ~18 s/frame |
| Cycles 1080×1920, 10 spp, title card (push-in) | ~18 s/frame early, ~30 s/frame as the type fills the frame |
| 66-frame 3D title sting | ~20 min wall clock |
| SFX synthesis (57 s bed + 3 one-shots) | ~6 s |
| Timeline build incl. PCM speech-envelope analysis | ~1 s |

## Quality decisions taken under these constraints

- **VO tempo 1.05×.** The read measured 62.3 s across 8 clips; at 1.05× (pitch-preserving)
  the piece lands at 57.1 s, inside the 50–60 s target. A 5% tempo lift is below the
  threshold where listeners perceive it, and it reads as more energetic rather than rushed.
- **Upscale-then-zoompan.** Source plates are 768×1376. Segments upscale to 2160×3840
  before zoompan emits 1080×1920, so the motion sampler always has surplus pixels. This is
  what makes push-ins smooth instead of steppy.
- **3D motion is a true camera move.** The title sting is an animated Cycles render with
  keyframed camera position and eased interpolation, not a still with a zoom applied.
- **Original sound design.** Every transition sound is synthesised with numpy, so nothing
  is unlicensed or unverifiable.

## How to unlock the blocked items

| Blocked | Unlock |
|---|---|
| Reference Shorts | Download them locally and drop the files in `refs/`, then run `tools/analyze_refs.py refs` |
| Edge TTS | Run `research/openai-edge-tts` on any machine with general egress, or allow `speech.platform.bing.com` |
| Blender GUI / EEVEE | Needs a GL runtime: `apt-get install -y libgl1 libxrender1 libxi6 libxkbcommon0` as root |
| System ffmpeg | `apt-get install -y ffmpeg` as root; until then the static binary from `imageio-ffmpeg` is used |
