#!/usr/bin/env python3
"""
sfx.py — procedural sound design for the edit.

These Shorts live or die on transition audio: a whoosh that peaks exactly on the cut,
a sub impact under a title card, a riser that pulls the viewer into the next section.
Rather than shipping stock-library audio we cannot license or verify, every element here
is synthesised from scratch with numpy, so the palette is 100% original and reproducible.

Outputs 48 kHz / 16-bit mono WAV into <assets>/sfx/:
  whoosh.wav  0.45s  band-passed noise sweep, peak at t=0.18
  impact.wav  0.80s  sub drop 110->38 Hz + noise transient
  riser.wav   2.20s  rising filtered noise + rising tone, hard stop at the end
  bed.wav     full   low ambient drone that glues the piece together

Usage: .venv/bin/python tools/sfx.py videos/001/assets/sfx --duration 57.09
"""
from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

import numpy as np

SR = 48000


def write_wav(path: Path, data: np.ndarray, gain: float = 1.0) -> None:
    data = np.nan_to_num(np.asarray(data, dtype=np.float64) * gain,
                         nan=0.0, posinf=0.0, neginf=0.0)
    data = np.clip(data, -8.0, 8.0)
    peak = float(np.max(np.abs(data))) or 1.0
    if peak > 0.999:
        data = data / peak * 0.999
    pcm = (data * 32767.0).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def t_axis(dur: float) -> np.ndarray:
    return np.arange(int(SR * dur)) / SR


def svf_bp(x: np.ndarray, cutoff: np.ndarray, q: float = 0.55) -> np.ndarray:
    """Time-varying state-variable band-pass (cutoff per sample)."""
    y = np.zeros_like(x)
    low = band = 0.0
    for n in range(x.size):
        f = min(2.0 * np.sin(np.pi * min(cutoff[n], SR * 0.20) / SR), 1.0)
        high = x[n] - low - q * band
        band += f * high
        low += f * band
        y[n] = band
    return y


def svf_lp(x: np.ndarray, cutoff: np.ndarray, q: float = 0.80) -> np.ndarray:
    y = np.zeros_like(x)
    low = band = 0.0
    for n in range(x.size):
        f = min(2.0 * np.sin(np.pi * min(cutoff[n], SR * 0.20) / SR), 1.0)
        high = x[n] - low - q * band
        band += f * high
        low += f * band
        y[n] = low
    return y


def make_whoosh(dur: float = 0.45, peak_at: float = 0.18) -> np.ndarray:
    t = t_axis(dur)
    rng = np.random.default_rng(11)
    noise = rng.standard_normal(t.size)
    # cutoff rises into the peak then falls away — the classic air-torn-by-camera sound
    k = np.clip(t / peak_at, 0, 1)
    cutoff = 300 + 2600 * np.sin(np.pi * np.clip(t / dur, 0, 1)) ** 1.4
    body = svf_bp(noise, cutoff, q=0.35)
    env = np.exp(-((t - peak_at) ** 2) / (2 * (dur * 0.22) ** 2))
    return body * env


def make_impact(dur: float = 0.80) -> np.ndarray:
    t = t_axis(dur)
    rng = np.random.default_rng(23)
    f = 112.0 * np.exp(-t * 5.2) + 38.0
    phase = 2 * np.pi * np.cumsum(f) / SR
    sub = np.sin(phase) * np.exp(-t * 3.6)
    click = rng.standard_normal(t.size) * np.exp(-t * 260.0) * 0.55
    body = rng.standard_normal(t.size) * np.exp(-t * 26.0) * 0.22
    body = svf_lp(body, np.full(t.size, 1800.0))
    sig = sub * 0.95 + click + body
    sig[: int(SR * 0.004)] *= np.linspace(0, 1, int(SR * 0.004))   # declick
    return sig


def make_riser(dur: float = 2.20) -> np.ndarray:
    t = t_axis(dur)
    rng = np.random.default_rng(37)
    noise = rng.standard_normal(t.size)
    cutoff = 180 * np.exp(np.log(70) * (t / dur))           # 180 Hz -> ~12.6 kHz
    body = svf_bp(noise, cutoff, q=0.50)
    tone_f = 180 + 720 * (t / dur) ** 1.7
    tone = np.sin(2 * np.pi * np.cumsum(tone_f) / SR) * 0.30
    env = (t / dur) ** 2.1
    sig = (body * 0.9 + tone) * env
    n_tail = int(SR * 0.012)
    sig[-n_tail:] *= np.linspace(1, 0, n_tail)               # hard stop, no click
    return sig


def make_bed(dur: float) -> np.ndarray:
    t = t_axis(dur)
    rng = np.random.default_rng(5)
    drone = (np.sin(2 * np.pi * 55.0 * t) * 0.55
             + np.sin(2 * np.pi * 82.41 * t) * 0.30
             + np.sin(2 * np.pi * 110.0 * t + 0.7) * 0.18)
    lfo = 0.72 + 0.28 * np.sin(2 * np.pi * 0.055 * t)
    air = svf_lp(rng.standard_normal(t.size), np.full(t.size, 520.0)) * 0.20
    fade = np.minimum(1.0, t / 1.2) * np.minimum(1.0, (dur - t) / 1.6)
    sig = (drone * lfo + air) * fade
    return sig * 0.30          # sits well under the voice; loudnorm places it finally


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir")
    ap.add_argument("--duration", type=float, required=True)
    a = ap.parse_args(argv)

    out = Path(a.outdir)
    write_wav(out / "whoosh.wav", make_whoosh())
    write_wav(out / "impact.wav", make_impact())
    write_wav(out / "riser.wav", make_riser())
    write_wav(out / "bed.wav", make_bed(a.duration))

    for f in sorted(out.glob("*.wav")):
        with wave.open(str(f)) as w:
            print(f"  {f.name:<12} {w.getnframes()/w.getframerate():6.2f}s  "
                  f"{w.getnchannels()}ch {w.getframerate()}Hz")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
