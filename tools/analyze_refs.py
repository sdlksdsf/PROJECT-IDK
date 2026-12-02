#!/usr/bin/env python3
"""
analyze_refs.py — frame-by-frame teardown of reference Shorts.

The sandbox has no route to YouTube, so references arrive as files dropped into
`refs/`. This tool is the "eyes": it measures the things that actually separate a
million-view Short from an average one, instead of describing what it thinks it saw.

Per video it reports
  pacing        hard-cut timestamps, average shot length, shot-length histogram
  motion        per-frame motion energy -> how often the frame visibly changes
  hook window   cuts / motion / luma change inside the first 1s and 3s
  packaging     on-screen text presence over time, safe-zone usage
  grade         dominant palette, luma range, contrast
  audio         RMS envelope, onset density (transients per second)
  sync          share of visual cuts that land within +/-120 ms of an audio onset
                (the single best proxy for "the edit is cut to the beat")

Nothing here is inferred or guessed: every number comes out of the decoded frames.

Usage
  .venv/bin/python tools/analyze_refs.py refs/*.mp4 --out refs/_analysis
  .venv/bin/python tools/analyze_refs.py refs --out refs/_analysis --fps 10
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FFMPEG_CANDIDATE = ROOT / ".venv/lib/python3.11/site-packages/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2"
SR = 22050


def ffmpeg() -> str:
    return str(FFMPEG_CANDIDATE) if FFMPEG_CANDIDATE.exists() else "ffmpeg"


def collect_videos(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    exts = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
    return sorted(p for p in target.iterdir() if p.suffix.lower() in exts)


def read_frames(path: Path, analysis_fps: float):
    """Yield (t_seconds, BGR frame) sampled at analysis_fps, plus native fps/size."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {path}")
    native = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    step = max(1, int(round(native / analysis_fps)))
    i = 0
    try:
        while True:
            ok = cap.grab()
            if not ok:
                break
            if i % step == 0:
                ok, frame = cap.retrieve()
                if not ok:
                    break
                yield i / native, frame
            i += 1
    finally:
        cap.release()
    if total:
        yield_info = {"native_fps": native, "frames": total, "width": w, "height": h}
    else:
        yield_info = {"native_fps": native, "frames": i, "width": w, "height": h}
    return yield_info  # pragma: no cover - generator return value unused


def video_metrics(path: Path, analysis_fps: float) -> dict:
    cap = cv2.VideoCapture(str(path))
    native = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    step = max(1, int(round(native / analysis_fps)))

    times, luma, motion, textness, palette_px = [], [], [], [], []
    prev_small, prev_hist = None, None
    cut_scores: list[tuple[float, float]] = []

    i = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            t = i / native
            small = cv2.resize(frame, (96, 170), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist)

            times.append(t)
            luma.append(float(gray.mean()))
            if prev_small is not None:
                motion.append(float(np.mean(np.abs(gray - prev_small))))
                d = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA))
                cut_scores.append((t, d))
            else:
                motion.append(0.0)
                cut_scores.append((t, 0.0))

            # on-screen text proxy: high-frequency edge density in the middle band
            band = gray[40:140, :]
            edges = cv2.Canny(band.astype(np.uint8), 90, 180)
            textness.append(float(edges.mean() / 255.0))

            if len(palette_px) < 400 and i % (step * 4) == 0:
                palette_px.append(cv2.resize(frame, (64, 114)).reshape(-1, 3))

            prev_small, prev_hist = gray, hist
        i += 1
    cap.release()

    duration = (total / native) if total else (i / native)
    cuts = detect_cuts(cut_scores)
    shots = np.diff(cuts) if len(cuts) > 1 else np.array([duration])

    return {
        "file": path.name,
        "duration": round(duration, 2),
        "native_fps": round(native, 2),
        "resolution": f"{w}x{h}",
        "aspect": round(w / h, 3) if h else 0,
        "times": times, "luma": luma, "motion": motion, "textness": textness,
        "cuts": cuts, "shots": [round(float(s), 2) for s in shots],
        "palette_px": np.array(palette_px) if palette_px else np.zeros((1, 3)),
    }


def detect_cuts(scores: list[tuple[float, float]], floor: float = 0.55) -> list[float]:
    """A cut is a histogram-distance spike well above the local baseline."""
    if not scores:
        return []
    vals = np.array([s for _, s in scores])
    if vals.size < 5:
        return [0.0]
    k = max(3, vals.size // 40)
    baseline = np.convolve(vals, np.ones(k) / k, mode="same")
    thresh = np.maximum(baseline * 2.2 + 0.12, floor)
    cuts = [0.0]
    for idx in range(1, len(scores)):
        t, v = scores[idx]
        if v >= thresh[idx] and v > vals[idx - 1]:
            if not cuts or t - cuts[-1] > 0.12:   # merge double-triggers
                cuts.append(round(t, 2))
    return cuts


def audio_metrics(path: Path) -> dict:
    r = subprocess.run([ffmpeg(), "-v", "error", "-i", str(path), "-ac", "1",
                        "-ar", str(SR), "-f", "s16le", "-"], capture_output=True)
    if r.returncode != 0 or not r.stdout:
        return {"rms": [], "onsets": [], "onset_rate": 0.0}
    x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    win = int(SR * 0.02)
    n = x.size // win
    if n == 0:
        return {"rms": [], "onsets": [], "onset_rate": 0.0}
    frames = x[: n * win].reshape(n, win)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    # spectral-flux style onset detection on the energy envelope
    flux = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    if flux.max() > 0:
        thr = flux.mean() + 1.6 * flux.std()
        peaks = np.flatnonzero((flux > thr) & (flux > np.roll(flux, 1)) & (flux >= np.roll(flux, -1)))
        onsets = [round(float(p * win / SR), 3) for p in peaks]
    else:
        onsets = []
    return {
        "rms": [round(float(v), 5) for v in rms[::5]],
        "onsets": onsets,
        "onset_rate": round(len(onsets) / max(0.1, x.size / SR), 2),
    }


def palette(px: np.ndarray, k: int = 6) -> list[dict]:
    data = np.float32(px)
    if data.size == 0:
        return []
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(data, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.ravel(), minlength=k)
    out = []
    for c, n in sorted(zip(centers, counts), key=lambda z: -z[1]):
        b, g, r = (int(v) for v in c)
        out.append({"hex": f"#{r:02x}{g:02x}{b:02x}", "share": round(float(n / counts.sum()), 3)})
    return out


def summarize(m: dict, a: dict) -> dict:
    times = np.array(m["times"])
    motion = np.array(m["motion"])
    luma = np.array(m["luma"])
    text = np.array(m["textness"])
    dur = m["duration"]
    cuts = np.array(m["cuts"])

    def window(arr, t, key="times"):
        mask = times <= t
        return arr[mask]

    hook1 = {
        "cuts_in_first_1s": int(np.sum(cuts <= 1.0)),
        "motion_energy": round(float(window(motion, 1.0).mean()), 2) if len(motion) else 0.0,
        "luma_delta": round(float(abs(window(luma, 1.0)[-1] - luma[0])), 1) if len(luma) > 1 else 0.0,
        "text_present": round(float(window(text, 1.0).mean()), 3) if len(text) else 0.0,
    }
    hook3 = {
        "cuts_in_first_3s": int(np.sum(cuts <= 3.0)),
        "motion_energy": round(float(window(motion, 3.0).mean()), 2) if len(motion) else 0.0,
        "text_present": round(float(window(text, 3.0).mean()), 3) if len(text) else 0.0,
    }
    shots = np.array(m["shots"]) if m["shots"] else np.array([dur])
    onsets = np.array(a.get("onsets") or [])

    sync = 0.0
    if len(cuts) > 1 and onsets.size:
        hits = sum(1 for c in cuts[1:] if onsets.size and np.min(np.abs(onsets - c)) <= 0.12)
        sync = round(hits / max(1, len(cuts) - 1), 2)

    longest_gap = 0.0
    if len(cuts) > 1:
        longest_gap = round(float(np.max(np.diff(cuts))), 2)

    return {
        "duration_s": dur,
        "total_cuts": int(len(cuts) - 1),
        "avg_shot_length_s": round(float(shots.mean()), 2),
        "median_shot_length_s": round(float(np.median(shots)), 2),
        "shortest_shot_s": round(float(shots.min()), 2),
        "longest_static_hold_s": longest_gap,
        "cuts_per_10s": round(float((len(cuts) - 1) / max(0.1, dur) * 10), 2),
        "motion_energy_mean": round(float(motion.mean()), 2),
        "motion_energy_p90": round(float(np.percentile(motion, 90)), 2),
        "luma_mean": round(float(luma.mean()), 1),
        "luma_range": round(float(luma.max() - luma.min()), 1),
        "on_screen_text_share": round(float((text > 0.06).mean()), 3),
        "audio_onset_rate_per_s": a.get("onset_rate", 0.0),
        "cut_to_onset_sync": sync,
        "palette": palette(m["palette_px"]),
        "hook_1s": hook1,
        "hook_3s": hook3,
        "cuts": [float(c) for c in cuts],
        "shot_lengths": [float(s) for s in shots],
    }


def report(md: dict, summary: dict) -> str:
    p = summary["palette"]
    pal = "  ".join(f"{c['hex']}({c['share']:.0%})" for c in p)
    lines = [
        f"# {md['file']}",
        "",
        f"- length **{summary['duration_s']}s** · {md['resolution']} · {md['native_fps']}fps · aspect {md['aspect']}",
        f"- cuts **{summary['total_cuts']}** ({summary['cuts_per_10s']} per 10s) · "
        f"avg shot **{summary['avg_shot_length_s']}s** · median {summary['median_shot_length_s']}s · "
        f"shortest {summary['shortest_shot_s']}s · longest hold {summary['longest_static_hold_s']}s",
        f"- motion energy mean {summary['motion_energy_mean']} · p90 {summary['motion_energy_p90']}",
        f"- luma mean {summary['luma_mean']} · range {summary['luma_range']} (contrast headroom)",
        f"- on-screen text present in **{summary['on_screen_text_share']:.0%}** of frames",
        f"- audio onsets **{summary['audio_onset_rate_per_s']}/s** · "
        f"cuts landing on an onset **{summary['cut_to_onset_sync']:.0%}**",
        f"- palette: {pal}",
        "",
        "## Hook window",
        f"- first 1s: {summary['hook_1s']['cuts_in_first_1s']} cuts, "
        f"motion {summary['hook_1s']['motion_energy']}, luma delta {summary['hook_1s']['luma_delta']}, "
        f"text {summary['hook_1s']['text_present']}",
        f"- first 3s: {summary['hook_3s']['cuts_in_first_3s']} cuts, "
        f"motion {summary['hook_3s']['motion_energy']}, text {summary['hook_3s']['text_present']}",
        "",
        "## Cut timestamps",
        ", ".join(f"{c:.2f}" for c in summary["cuts"]),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("targets", nargs="+")
    ap.add_argument("--out", default="refs/_analysis")
    ap.add_argument("--fps", type=float, default=10.0, help="analysis sampling rate")
    a = ap.parse_args(argv)

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    videos: list[Path] = []
    for t in a.targets:
        p = Path(t)
        if p.exists():
            videos += collect_videos(p)
        else:
            print(f"  ! not found: {p}")
    videos = sorted(set(videos))
    if not videos:
        print("No reference videos found.")
        print("Drop the Shorts into refs/ (any of .mp4/.mov/.mkv/.webm) and re-run:")
        print("  .venv/bin/python tools/analyze_refs.py refs --out refs/_analysis")
        return 1

    all_reports, all_json = [], []
    for v in videos:
        print(f"  analyzing {v.name} ...", flush=True)
        try:
            m = video_metrics(v, a.fps)
            aud = audio_metrics(v)
        except Exception as exc:
            print(f"    FAILED: {exc}")
            continue
        s = summarize(m, aud)
        md = {k: m[k] for k in ("file", "duration", "native_fps", "resolution", "aspect")}
        all_reports.append(report(md, s))
        all_json.append({"meta": md, "summary": s, "audio": aud})

    (out_dir / "analysis.json").write_text(json.dumps(all_json, indent=2) + "\n")
    (out_dir / "ANALYSIS.md").write_text("\n\n---\n\n".join(all_reports) + "\n")

    if all_json:
        keys = ["duration_s", "total_cuts", "avg_shot_length_s", "cuts_per_10s",
                "motion_energy_mean", "on_screen_text_share", "audio_onset_rate_per_s",
                "cut_to_onset_sync"]
        rows = ["| metric | " + " | ".join(j["meta"]["file"][:18] for j in all_json) + " |",
                "|" + "---|" * (len(all_json) + 1)]
        for k in keys:
            rows.append(f"| {k} | " + " | ".join(str(j["summary"][k]) for j in all_json) + " |")
        (out_dir / "COMPARE.md").write_text("\n".join(rows) + "\n")
        print("\n" + "\n".join(rows))

    print(f"\nwrote {out_dir/'ANALYSIS.md'}, COMPARE.md, analysis.json")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
