#!/usr/bin/env python3
"""
render.py — assemble the finished vertical Short from build/timeline.json.

Pipeline
  1. SEGMENTS  every shot is rendered on its own: source image upscaled 2x and moved
               with zoompan (Ken Burns / push / pan), or the Blender PNG sequence.
               Upscaling before zoompan is what keeps the motion smooth instead of
               steppy — the sampler always has more pixels than it needs.
  2. COMPOSE   segments are joined with an xfade chain. Offsets come straight from the
               timeline, which already resolved the overlap, so cuts land frame-exact.
  3. AUDIO     each voiceover clip is placed at its beat's absolute start, transition
               SFX are placed so their transient lands exactly on the cut, the ambient
               bed runs underneath, and the whole bus is loudness-normalised.
  4. FINAL     karaoke captions (libass), film grain, vignette and a single unifying
               grade, then H.264 High / AAC with +faststart for upload.

Usage: .venv/bin/python tools/render.py videos/001 [--stage all|segments|compose|audio|final]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FFMPEG_CANDIDATE = ROOT / ".venv/lib/python3.11/site-packages/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2"

CX = "iw/2-(iw/zoom/2)"
CY = "ih/2-(ih/zoom/2)"

# motion -> (zoom expression, x expression, y expression); {D} is the frame count
MOTIONS = {
    "none":         ("1", CX, CY),
    "zoom_in":      ("1+0.20*on/{D}", CX, CY),
    "zoom_in_slow": ("1+0.11*on/{D}", CX, CY),
    "zoom_in_hard": ("1+0.34*on/{D}", CX, CY),
    "zoom_out":     ("1.22-0.22*on/{D}", CX, CY),
    "pan_up":       ("1.18", CX, "(ih-ih/zoom)*(1-on/{D})"),
    "pan_down":     ("1.18", CX, "(ih-ih/zoom)*(on/{D})"),
    "pan_left":     ("1.18", "(iw-iw/zoom)*(1-on/{D})", CY),
    "pan_right":    ("1.18", "(iw-iw/zoom)*(on/{D})", CY),
}

# how far before the cut each SFX type has to start so its transient lands ON the cut
SFX_LEAD = {"whoosh": 0.18, "impact": 0.0, "riser": 2.05}
SFX_GAIN = {"whoosh": 0.30, "impact": 0.55, "riser": 0.30, "bed": 0.22}


def ffmpeg() -> str:
    return str(FFMPEG_CANDIDATE) if FFMPEG_CANDIDATE.exists() else "ffmpeg"


def run(cmd: list[str], label: str | None = None, quiet: bool = False) -> None:
    if label:
        print(f"  {label}", flush=True)
    if not quiet:
        pass
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(" ".join(cmd) + "\n\n" + r.stderr[-3000:] + "\n")
        raise RuntimeError(f"ffmpeg failed: {label or cmd[0]}")


def resolve_src(spec: str, base: Path) -> tuple[str, Path]:
    kind, _, rel = spec.partition(":")
    path = (base / rel).resolve()
    if kind == "3dseq":
        if not list(path.glob("frame_*.png")):
            raise FileNotFoundError(f"no rendered frames in {path}")
        return "seq", path
    if kind == "3dstill":
        still = path / "frame_0001.png"
        if not still.exists():
            raise FileNotFoundError(f"missing {still}")
        return "img", still
    if kind == "img":
        if not path.exists():
            raise FileNotFoundError(f"missing image {path}")
        return "img", path
    raise ValueError(f"unknown source kind '{kind}' in {spec}")


def segment_cmd(shot: dict, fps: int, size: tuple[int, int], out: Path,
                base: Path) -> list[str]:
    w, h = size
    frames = max(1, int(round(shot["dur"] * fps)))
    kind, path = resolve_src(shot["src"], base)
    motion = shot.get("motion", "zoom_in")
    z, x, y = MOTIONS.get(motion, MOTIONS["zoom_in"])
    z, x, y = z.replace("{D}", str(frames)), x.replace("{D}", str(frames)), y.replace("{D}", str(frames))

    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
           "-pix_fmt", "yuv420p", "-r", str(fps), "-video_track_timescale", "90000",
           "-an"]

    if kind == "seq":
        vf = (f"scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p")
        return [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(fps), "-start_number", "1",
                "-i", str(path / "frame_%04d.png"),
                "-vf", vf, "-frames:v", str(frames), *enc, str(out)]

    # Images: upscale 2x so zoompan always samples more pixels than it emits.
    up_w, up_h = w * 2, h * 2
    vf = (
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={up_w}:{up_h},"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={w}x{h}:fps={fps},"
        f"setsar=1,format=yuv420p"
    )
    return [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(path), "-vf", vf, "-frames:v", str(frames), *enc, str(out)]


def do_segments(tl: dict, base: Path, build: Path) -> list[Path]:
    fmt = tl["format"]
    size = (fmt["width"], fmt["height"])
    segs = []
    for i, shot in enumerate(tl["shots"]):
        out = build / f"seg_{i:02d}.mp4"
        print(f"  [{i+1:02d}/{len(tl['shots'])}] {shot['dur']:4.2f}s "
              f"{Path(shot['src'].split(':')[-1]).name:<24} {shot['motion']}")
        run(segment_cmd(shot, fmt["fps"], size, out, base), quiet=True)
        segs.append(out)
    return segs


def do_compose(tl: dict, segs: list[Path], build: Path) -> Path:
    out = build / "video_silent.mp4"
    cmd = [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"]
    for s in segs:
        cmd += ["-i", str(s)]

    fc, prev = [], "0:v"
    for i in range(1, len(segs)):
        tr = tl["shots"][i].get("xfade") or {"type": "fade", "dur": 0.06}
        label = f"v{i}"
        fc.append(
            f"[{prev}][{i}:v]xfade=transition={tr['type']}:"
            f"duration={tr['dur']}:offset={tl['shots'][i]['start']}[{label}]"
        )
        prev = label
    if not fc:
        fc = ["[0:v]copy[vout]"]
        prev = "vout"

    cmd += ["-filter_complex", ";".join(fc),
            "-map", f"[{prev}]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "17",
            "-pix_fmt", "yuv420p", "-r", str(tl["format"]["fps"]),
            "-video_track_timescale", "90000", str(out)]
    run(cmd, "compose: xfade chain")
    return out


def do_audio(tl: dict, base: Path, build: Path, sfx_dir: Path) -> Path:
    out = build / "audio.wav"
    tempo = tl["beats"][0]["tempo"]
    cmd = [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"]

    n_vo = len(tl["beats"])
    for b in tl["beats"]:
        cmd += ["-i", str((base / b["vo"]).resolve())]

    events = []          # (sfx_name, absolute_start_seconds)
    for s in tl["shots"]:
        name = s.get("sfx") or "none"
        if name in SFX_LEAD:
            start = max(0.0, s["start"] - SFX_LEAD[name])
            events.append((name, start))

    for name, _ in events:
        cmd += ["-i", str(sfx_dir / f"{name}.wav")]
    cmd += ["-i", str(sfx_dir / "bed.wav")]
    bed_idx = n_vo + len(events)

    fc = []
    for i, b in enumerate(tl["beats"]):
        ms = int(round(b["start"] * 1000))
        fc.append(f"[{i}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                  f"atempo={tempo},volume=1.0,adelay={ms}|{ms}[vo{i}]")
    for j, (name, start) in enumerate(events):
        ms = int(round(start * 1000))
        idx = n_vo + j
        fc.append(f"[{idx}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                  f"volume={SFX_GAIN[name]},adelay={ms}|{ms}[fx{j}]")
    fc.append(f"[{bed_idx}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
              f"volume={SFX_GAIN['bed']}[bed]")

    labels = [f"[vo{i}]" for i in range(n_vo)] + [f"[fx{j}]" for j in range(len(events))] + ["[bed]"]
    fc.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:normalize=0:duration=longest,"
        + f"atrim=0:{tl['total_duration']},asetpts=N/SR/TB,"
        + "loudnorm=I=-14:TP=-1.5:LRA=11,"
        + "aresample=48000[aout]"
    )

    cmd += ["-filter_complex", ";".join(fc), "-map", "[aout]",
            "-c:a", "pcm_s16le", "-ar", "48000", str(out)]
    run(cmd, f"audio: {n_vo} VO clips + {len(events)} SFX + bed")
    return out


def do_final(tl: dict, video: Path, audio: Path, ass: Path, build: Path, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    fmt = tl["format"]
    vf = (
        f"ass={ass},"
        "noise=alls=4:allf=t+u,"
        "vignette=PI/4.6,"
        "eq=contrast=1.05:saturation=1.07:gamma=0.99,"
        "colorbalance=rs=-0.020:gs=0.015:bs=0.030:rh=0.025:bh=-0.020,"
        "format=yuv420p"
    )
    cmd = [ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(video), "-i", str(audio),
           "-vf", vf,
           "-c:v", "libx264", "-preset", "slow", "-crf", "18",
           "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p",
           "-r", str(fmt["fps"]), "-g", str(fmt["fps"] * 2),
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-movflags", "+faststart", "-shortest", str(out)]
    run(cmd, "final: captions + grain + grade + encode")
    return out


def qc(out: Path, build: Path) -> None:
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(out)], capture_output=True, text=True)
    info = [l.strip() for l in r.stderr.splitlines()
            if "Duration:" in l or "Stream #" in l]
    print("\n  output:")
    for l in info:
        print(f"    {l}")
    print(f"    size: {out.stat().st_size/1e6:.2f} MB")

    sheet = build / "contact_sheet.png"
    run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(out),
         "-vf", "fps=1/2.4,scale=216:384,tile=6x4", "-frames:v", "1", str(sheet)], quiet=True)
    print(f"    contact sheet: {sheet}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project_dir")
    ap.add_argument("--stage", default="all",
                    choices=["all", "segments", "compose", "audio", "final"])
    a = ap.parse_args(argv)

    base = Path(a.project_dir).resolve()
    build = base / "build"
    build.mkdir(parents=True, exist_ok=True)
    tl = json.loads((build / "timeline.json").read_text())
    fmt = tl["format"]

    print(f"rendering {tl['project']}: {tl['total_duration']:.2f}s, "
          f"{len(tl['shots'])} shots, {fmt['width']}x{fmt['height']}@{fmt['fps']}")

    stage = a.stage
    segs: list[Path] = [build / f"seg_{i:02d}.mp4" for i in range(len(tl["shots"]))]

    if stage in ("all", "segments"):
        segs = do_segments(tl, base, build)

    # Only the stages that touch video need the segments on disk; --stage audio
    # must work on its own so the mix can be validated before any frames are rendered.
    video = build / "video_silent.mp4"
    if stage in ("all", "compose"):
        missing = [s for s in segs if not s.exists()]
        if missing:
            raise FileNotFoundError(f"missing segments: {missing[:3]}")
        video = do_compose(tl, segs, build)

    audio = build / "audio.wav"
    if stage in ("all", "audio"):
        audio = do_audio(tl, base, build, base / "assets" / "sfx")

    out = base / "out" / f"{tl['project']}_dopamine_short.mp4"
    if stage in ("all", "final"):
        out = do_final(tl, video, audio, build / "captions.ass", build, out)

    if out.exists():
        qc(out, build)
    else:
        print(f"  (no final output yet — {out.name} is produced by --stage final)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
