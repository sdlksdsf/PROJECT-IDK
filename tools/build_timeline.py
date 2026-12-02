#!/usr/bin/env python3
"""
build_timeline.py — turn videos/NNN/project.json into a frame-accurate edit decision list.

What it does
  1. Probes the real duration of every voiceover clip (never a guess).
  2. Applies the project's tempo so the read lands in the target runtime.
  3. Detects the actual speech onset/offset inside each clip by decoding to PCM and
     reading the energy envelope, so captions are timed to the voice, not to the file.
  4. Splits each beat's runtime across its shots (explicit `dur` wins, otherwise by weight).
  5. Resolves xfade overlaps into absolute start/end times for every shot.
  6. Emits build/timeline.json (machine) and build/captions.ass (word-by-word karaoke
     captions plus impact cards).

Usage:  .venv/bin/python tools/build_timeline.py videos/001/project.json
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

FFMPEG = str(Path(__file__).resolve().parents[1] /
             ".venv/lib/python3.11/site-packages/imageio_ffmpeg/binaries/"
             "ffmpeg-linux-x86_64-v9.0.2")

# xfade transition presets: name -> (xfade transition, seconds)
TRANSITIONS = {
    "cut": ("fade", 0.06),
    "fade": ("fade", 0.10),
    "fade_black": ("fadeblack", 0.26),
    "smoothup": ("smoothup", 0.26),
    "zoomin": ("zoomin", 0.22),
    "whip": ("slideleft", 0.18),
}

AMBER = "&H40B0FF"      # ASS is &HAABBGGRR  ->  R255 G176 B64
WHITE = "&HFFFFFF"
INK = "&H00101820"

SR = 16000  # analysis sample rate


def ffmpeg() -> str:
    return FFMPEG if Path(FFMPEG).exists() else "ffmpeg"


def probe_duration(path: Path) -> float:
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(path)],
                       capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", r.stderr)
    if not m:
        raise RuntimeError(f"cannot read duration of {path}\n{r.stderr[-500:]}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def pcm(path: Path) -> np.ndarray:
    """Decode to mono float32 at SR so we can measure the speech envelope."""
    r = subprocess.run([ffmpeg(), "-v", "error", "-i", str(path), "-ac", "1",
                        "-ar", str(SR), "-f", "s16le", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"decode failed for {path}")
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def speech_bounds(path: Path) -> tuple[float, float]:
    """Return (onset, offset) in seconds of actual speech, ignoring file silence."""
    x = pcm(path)
    if x.size == 0:
        return 0.0, probe_duration(path)
    win = int(SR * 0.01)                      # 10 ms frames
    n = x.size // win
    if n == 0:
        return 0.0, probe_duration(path)
    rms = np.sqrt(np.mean(x[: n * win].reshape(n, win) ** 2, axis=1) + 1e-12)
    peak = float(rms.max())
    if peak <= 0:
        return 0.0, probe_duration(path)
    thr = peak * 0.06
    above = np.flatnonzero(rms > thr)
    onset = float(above[0] * win) / SR
    offset = float((above[-1] + 1) * win) / SR
    dur = x.size / SR
    return max(0.0, onset), min(dur, offset)


def auto_transition(beat_index: int, shot_index: int, beat: dict, shot: dict):
    if "transition_in" in shot:
        return shot["transition_in"]
    if beat_index == 0 and shot_index == 0:
        return None                      # never fade in from black on frame one
    if shot_index == 0 and beat.get("role", "").startswith("point"):
        return "zoomin"                  # punchy transition into each numbered point
    if shot_index == 0 and beat.get("role") == "open_loop":
        return "smoothup"
    return "cut"



def sentence_chunks(words: list[str], max_words: int = 3, max_chars: int = 18):
    """Chunk for captions, but never let a chunk straddle a sentence boundary.

    Mixing the tail of one sentence with the head of the next is the most common
    reason auto-captions read badly: the highlight jumps to a word the viewer has
    already mentally closed. Each sentence starts a fresh chunk.
    """
    sent = []
    sid = 0
    for w in words:
        sent.append(sid)
        if w.endswith((".", "!", "?")):
            sid += 1
    chunks, cur = [], []
    for i, w in enumerate(words):
        if cur:
            joined = " ".join(words[j] for j in cur + [i])
            if (len(cur) >= max_words or len(joined) > max_chars
                    or sent[i] != sent[cur[0]]):
                chunks.append(cur)
                cur = []
        cur.append(i)
    if cur:
        chunks.append(cur)
    return chunks

def chunk_words(words: list[str], max_words: int = 3, max_chars: int = 18):
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or len(" ".join(cur + [w])) > max_chars):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def wrap2(text: str, limit: int = 15) -> str:
    """Break a caption chunk into at most two balanced lines using an explicit \\N."""
    if len(text) <= limit:
        return text
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > limit:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    if len(lines) > 2:                   # rebalance rather than run to three lines
        mid = len(words) // 2
        lines = [" ".join(words[:mid]), " ".join(words[mid:])]
    return "\\N".join(lines)


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


ASS_HEADER = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,74,{WHITE},{WHITE},{INK},&H78000000,-1,0,0,0,100,100,0.4,0,1,6,4,2,70,70,470,1
Style: Card,DejaVu Sans,92,{WHITE},{WHITE},{INK},&H78000000,-1,0,0,0,100,100,1.5,0,1,7,0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def build(project_path: Path) -> dict:
    proj = json.loads(project_path.read_text())
    base = project_path.parent
    fmt = proj["format"]
    tempo = float(proj.get("vo_tempo", 1.0))
    gap = float(proj.get("beat_gap", 0.0))

    shots: list[dict] = []
    beats_out: list[dict] = []
    cursor = 0.0

    for bi, beat in enumerate(proj["beats"]):
        vo_path = base / beat["vo"]
        raw = probe_duration(vo_path)
        dur = raw / tempo
        onset, offset = speech_bounds(vo_path)
        onset, offset = onset / tempo, offset / tempo

        beat_shots = beat["shots"]
        explicit = sum(s["dur"] for s in beat_shots if "dur" in s)
        flex = [s for s in beat_shots if "dur" not in s]
        remaining = max(0.35, dur - explicit)
        total_w = sum(float(s.get("weight", 1.0)) for s in flex) or 1.0

        beat_start = cursor
        for si, shot in enumerate(beat_shots):
            if "dur" in shot:
                d = float(shot["dur"])
            else:
                d = remaining * float(shot.get("weight", 1.0)) / total_w
            d = round(d, 3)
            tr = auto_transition(bi, si, beat, shot)
            shots.append({
                "beat": beat["id"], "index": si,
                "src": shot["src"], "motion": shot.get("motion", "zoom_in"),
                "card": shot.get("card"), "sfx": shot.get("sfx", "none"),
                "dur": d, "transition_in": tr,
            })

        beats_out.append({
            "id": beat["id"], "role": beat.get("role", ""),
            "vo": beat["vo"], "spoken": beat["spoken"],
            "raw_duration": round(raw, 3), "duration": round(dur, 3),
            "onset": round(onset, 3), "offset": round(offset, 3),
            "tempo": tempo,
        })
        cursor += dur + gap

    # resolve xfade overlaps into absolute times
    t = 0.0
    prev_end = 0.0
    for i, s in enumerate(shots):
        if i == 0:
            s["start"] = 0.0
            s["end"] = s["dur"]
            s["xfade"] = None
        else:
            tr = s["transition_in"] or "cut"
            name, xdur = TRANSITIONS.get(tr, TRANSITIONS["cut"])
            s["xfade"] = {"type": name, "dur": xdur}
            s["start"] = round(prev_end - xdur, 3)
            s["end"] = round(s["start"] + s["dur"], 3)
        prev_end = s["end"]
        t = s["end"]

    # beat start = start of its first shot (post-overlap), used to place the VO
    first_shot_of = {}
    for s in shots:
        first_shot_of.setdefault(s["beat"], s["start"])
    for b in beats_out:
        b["start"] = first_shot_of[b["id"]]

    return {
        "project": proj["id"], "format": fmt,
        "total_duration": round(t, 3),
        "shots": shots, "beats": beats_out,
    }



def card_text(text: str, width: int = 920) -> str:
    """Size an impact card to the frame and break it into at most two lines.

    A fixed 92 px card silently overflows 1080 px once the copy passes ~16 characters,
    which is how "IT'S A FEATURE IN YOU" lost its first letter. Width in pixels is
    roughly 0.58 em per character for DejaVu Sans Bold, so pick the largest size that
    still fits the longest line.
    """
    n = len(text)
    fs = 96 if n <= 13 else 82 if n <= 18 else 70 if n <= 24 else 60
    limit = max(11, int(width / (fs * 0.58)))
    words = text.split()
    if len(words) == 1 or len(text) <= limit:
        lines = [text]
    else:
        # split at the point that leaves the two lines closest in length
        best, best_cost = None, None
        for i in range(1, len(words)):
            a, b = " ".join(words[:i]), " ".join(words[i:])
            if len(a) <= limit and len(b) <= limit:
                cost = abs(len(a) - len(b))
                if best_cost is None or cost < best_cost:
                    best, best_cost = (a, b), cost
        lines = list(best) if best else [text]
        if len(lines) == 1 and len(text) > limit:      # one unbreakable long word
            fs = max(44, int(fs * limit / len(text)))
    return f"{{\\fs{fs}}}" + "\\N".join(lines)

def make_ass(tl: dict) -> str:
    events: list[str] = []
    for b in tl["beats"]:
        words = b["spoken"].split()
        # spread the words across the measured speech window, weighted by length
        weights = np.array([max(2, len(w)) for w in words], dtype=float)
        weights /= weights.sum()
        span = max(0.4, b["offset"] - b["onset"])
        t0 = b["start"] + b["onset"]
        bounds, acc = [], 0.0
        for w in weights:
            bounds.append((t0 + acc * span, t0 + (acc + w) * span))
            acc += w

        chunks = sentence_chunks(words)
        wi = 0
        for ch in chunks:
            n = len(ch)
            chunk_bounds = bounds[wi: wi + n]
            text_words = [words[wi + k] for k in range(n)]
            for k in range(n):
                active = text_words[k]
                rendered = []
                for j, w in enumerate(text_words):
                    if j == k:
                        rendered.append("{\\c" + AMBER + "}" + w + "{\\c" + WHITE + "}")
                    else:
                        rendered.append(w)
                line = wrap2(" ".join(rendered))
                st = chunk_bounds[k][0]
                en = chunk_bounds[k][1] if k < n - 1 else chunk_bounds[k][1] + 0.06
                events.append(
                    f"Dialogue: 1,{ass_time(st)},{ass_time(en)},Cap,,0,0,0,,"
                    f"{{\\fad(45,35)}}{line}"
                )
            wi += n

    for s in tl["shots"]:
        if not s.get("card"):
            continue
        hold = min(s["dur"], 2.6)
        st, en = s["start"] + 0.05, s["start"] + hold
        text = card_text(s["card"])
        events.append(
            f"Dialogue: 2,{ass_time(st)},{ass_time(en)},Card,,0,0,0,,"
            f"{{\\an5\\pos(540,690)\\fad(90,140)\\c{AMBER}}}{text}"
        )

    return ASS_HEADER + "\n".join(events) + "\n"


def main(argv: list[str]) -> int:
    project = Path(argv[1] if len(argv) > 1 else "videos/001/project.json")
    out_dir = project.parent / "build"
    out_dir.mkdir(parents=True, exist_ok=True)

    tl = build(project)
    (out_dir / "timeline.json").write_text(json.dumps(tl, indent=2) + "\n")
    ass = make_ass(tl)
    (out_dir / "captions.ass").write_text(ass)

    fmt = tl["format"]
    print(f"project      : {tl['project']}")
    print(f"format       : {fmt['width']}x{fmt['height']} @ {fmt['fps']}fps")
    print(f"total runtime: {tl['total_duration']:.2f}s  ({tl['total_duration']/60:.2f} min)")
    print(f"shots        : {len(tl['shots'])}  (avg {tl['total_duration']/len(tl['shots']):.2f}s each)")
    words = sum(len(b['spoken'].split()) for b in tl['beats'])
    print(f"words        : {words}  ({words/tl['total_duration']*60:.0f} wpm incl. gaps)")
    print("\nbeats:")
    for b in tl["beats"]:
        print(f"  {b['id']:<4} {b['role']:<10} start={b['start']:6.2f}  "
              f"dur={b['duration']:5.2f}  onset={b['onset']:.2f}  '{b['spoken'][:44]}...'")
    print("\nshots:")
    for s in tl["shots"]:
        tr = (s['xfade'] or {}).get('type', '-') if s['xfade'] else 'start'
        print(f"  {s['start']:6.2f}-{s['end']:6.2f} ({s['dur']:4.2f}s) "
              f"{(s['src'].split('/')[-1])[:26]:<26} {s['motion']:<14} "
              f"tr={tr:<10} card={(s.get('card') or '')[:22]}")
    print(f"\nwrote {out_dir/'timeline.json'}")
    print(f"wrote {out_dir/'captions.ass'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
