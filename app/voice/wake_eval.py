"""False-trigger eval for the "Hey Ada" wake word (M6b): `make wake-eval`.

Streams audio through the real detector in the same 512-sample frames the kiosk uses and
reports, for every threshold from 0.05 to 0.95:

  - miss rate on "Hey Ada" said by Kokoro voices (held out: training used LiveKit TTS voices),
    clean and with lab-like babble mixed in at 10 dB SNR, plus "Hey Ada, <question>" in one breath
  - false accepts on look-alikes ("hey data", "Ida", "Aida", "Canada", "Nevada", "radar",
    "header", ...): the share of clips that would wake her, per phrase
  - false accepts per hour on ~10 h of read speech (LibriSpeech test-clean + test-other; any
    utterance whose transcript says "Ada" is left out) and on 1 h of babble / noise
  - false accepts on Ada's own voice saying every canned line (the echo risk, D93)

and picks the threshold: the lowest one (fewest misses) where speech and noise each stay under
`--max-fa-per-hour` (0.5) and look-alikes under `--max-lookalike` (5 % overall, 10 % for any
phrase the PM listed). Paste the summary back; the threshold goes into config.yaml.

    python -m app.voice.wake_eval              # = make wake-eval (downloads LibriSpeech once)
    python -m app.voice.wake_eval --quick      # fewer clips, 1 h of speech: a smoke run
    python -m app.voice.wake_eval --model wakeword/other.onnx --speech-dir /some/corpus

Everything here is synthetic or a public corpus; no audio from the lab, nothing recorded.
Cached sets live in data/wake_eval/ (gitignored); reports in reports/wake/<time>/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import tarfile
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from app.config import REPO_ROOT, Settings, load_settings

SR = 16000
FRAME = 512  # what the page sends (32 ms)
FRAME_S = FRAME / SR
EVAL_DIR = "data/wake_eval"
LIBRISPEECH = ("test-clean", "test-other")
OPENSLR_MIRRORS = (
    "https://www.openslr.org/resources/12/",
    "https://us.openslr.org/resources/12/",
    "https://openslr.elda.org/resources/12/",
)

POSITIVE_TEXTS = (
    "Hey Ada.",
    "Hey Ada!",
    "Hey, Ada?",
    "Hey Ada, what is this lab?",
    "Hey Ada, how do I join the lab?",
)
ONE_BREATH = ("Hey Ada, what is this lab?", "Hey Ada, how do I join the lab?")
# The PM's list (spec 8.2 + this task) first: each must stay under --max-pm-lookalike.
PM_LOOKALIKES = ("hey data", "Ida", "Aida", "Canada", "Nevada", "radar", "header")
MORE_LOOKALIKES = (
    "hey Ida",
    "hey Aida",
    "Ada",
    "I'm Ada",
    "ask Ada",
    "hey Ava",
    "hey Aidan",
    "hey Adam",
    "hey Hayden",
    "hey Jada",
    "hey there",
    "heyday",
    "hey, they did a",
    "hey, a data set",
    "eight a day",
    "Hey, I'd agree.",
)
SPEEDS = (0.85, 1.0, 1.15)
THRESHOLDS = tuple(round(t, 2) for t in np.arange(0.05, 0.96, 0.05))


# -- scoring ----------------------------------------------------------------------------------


def stream_scores(engine: Any, audio: np.ndarray) -> np.ndarray:
    """The detector's score after each 512-sample frame, exactly as the kiosk feeds it."""
    n = len(audio) // FRAME
    out = np.zeros(n, dtype=np.float32)
    for i in range(n):
        out[i] = engine.score(audio[i * FRAME : (i + 1) * FRAME])
    return out


def count_triggers(scores: np.ndarray, threshold: float, refractory_s: float) -> int:
    """Detections in a score stream: a crossing, then nothing for `refractory_s` (the kiosk's
    cooldown + engine reset after each detection)."""
    hits = np.flatnonzero(scores >= threshold)
    if not hits.size:
        return 0
    gap = max(1, round(refractory_s / FRAME_S))
    n, nxt = 0, -1
    for i in hits:
        if i >= nxt:
            n += 1
            nxt = i + gap
    return n


def first_cross_s(scores: np.ndarray, threshold: float) -> float | None:
    hits = np.flatnonzero(scores >= threshold)
    return None if not hits.size else float((hits[0] + 1) * FRAME_S)


# -- audio sets -------------------------------------------------------------------------------


@dataclass
class Clip:
    text: str
    voice: str
    speed: float
    audio: np.ndarray  # float32 16 kHz, unpadded


@dataclass
class Sets:
    positives: list[Clip]
    lookalikes: list[Clip]
    ada_lines: list[Clip]
    babble: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))


def _resample(a: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return a.astype(np.float32)
    n = int(len(a) * SR / sr)
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)


def english_voices(names: Iterable[str]) -> list[str]:
    return sorted(v for v in names if v[:3] in ("af_", "am_", "bf_", "bm_"))


def ada_lines(s: Settings) -> list[str]:
    """Every canned line Ada can say (content/lines.yaml), name filled, plus her intro."""
    data = yaml.safe_load(s.content_path(s.lines_file).read_text(encoding="utf-8")) or {}
    out = [f"Hi! I'm {s.bot_name}.", f"I'm {s.bot_name}, the lab's AI."]
    for cat in (data.get("categories") or {}).values():
        for line in (cat or {}).get("lines") or []:
            if isinstance(line, str):
                out.append(line.replace("{{bot_name}}", s.bot_name))
    return list(dict.fromkeys(out))


def _cache_key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]


def synth_sets(s: Settings, cache: Path, quick: bool, log: Any = print) -> Sets:
    """Kokoro clips (cached as .npz): positives, look-alikes, and Ada's own lines."""
    from kokoro_onnx import Kokoro

    kok = Kokoro(str(s.content_path(s.tts_model_file)), str(s.content_path(s.tts_voices_file)))
    voices = english_voices(kok.get_voices())
    if quick:
        voices = voices[::4]
    lines = ada_lines(s)

    def make(name: str, items: list[tuple[str, str, float]]) -> list[Clip]:
        path = cache / f"{name}-{_cache_key(items)}.npz"
        if path.exists():
            z = np.load(path, allow_pickle=False)
            return [Clip(t, v, float(sp), z[f"a{i}"]) for i, (t, v, sp) in enumerate(items)]
        t0 = time.perf_counter()
        clips = []
        for text, voice, speed in items:
            a, sr = kok.create(text, voice=voice, speed=speed, lang=s.tts_lang)
            clips.append(Clip(text, voice, speed, _resample(np.asarray(a), int(sr))))
        cache.mkdir(parents=True, exist_ok=True)
        np.savez(path, **{f"a{i}": c.audio for i, c in enumerate(clips)})
        log(f"  {name}: {len(clips)} clips in {time.perf_counter() - t0:.0f}s")
        return clips

    speeds = (1.0,) if quick else SPEEDS
    pos = make("positives", [(t, v, sp) for t in POSITIVE_TEXTS for v in voices for sp in speeds])
    texts = PM_LOOKALIKES + MORE_LOOKALIKES
    look = make("lookalikes", [(t, v, 1.0) for t in texts for v in voices])
    own = make("ada_lines", [(t, s.tts_voice, s.tts_speed) for t in lines])
    return Sets(pos, look, own)


def find_audio(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in (".flac", ".wav"))


def librispeech_excluded(root: Path, words: Iterable[str]) -> set[str]:
    """Utterance ids whose transcript says the name (a real "Ada" is not a false accept)."""
    bad = {w.upper() for w in words}
    out = set()
    for t in root.rglob("*.trans.txt"):
        for line in t.read_text(encoding="utf-8").splitlines():
            uid, _, text = line.partition(" ")
            if bad & {w.strip(".,'!?").removesuffix("'S") for w in text.split()}:
                out.add(uid)
    return out


def read_audio(path: Path) -> np.ndarray:
    import soundfile as sf

    a, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return _resample(a.mean(axis=1), int(sr))


def fetch_librispeech(dest: Path, log: Any = print) -> Path:
    import httpx

    root = dest / "LibriSpeech"
    for part in LIBRISPEECH:
        if (root / part).exists():
            log(f"  ok      {root / part}")
            continue
        dest.mkdir(parents=True, exist_ok=True)
        tgz = dest / f"{part}.tar.gz"
        for base in OPENSLR_MIRRORS:
            try:
                log(f"  get     {base}{part}.tar.gz")
                with httpx.stream("GET", base + f"{part}.tar.gz", follow_redirects=True,
                                  timeout=60) as r:  # fmt: skip
                    r.raise_for_status()
                    with tgz.open("wb") as f:
                        for chunk in r.iter_bytes(1 << 20):
                            f.write(chunk)
                break
            except Exception as exc:  # next mirror
                log(f"          failed: {exc}")
        else:
            raise RuntimeError(f"could not download LibriSpeech {part}")
        with tarfile.open(tgz) as tf:
            tf.extractall(dest, filter="data")
        tgz.unlink()
        log(f"  saved   {root / part}")
    return root


def make_babble(speech: list[np.ndarray], seconds: float, rng: np.random.Generator) -> np.ndarray:
    """Lab noise stand-in: 4-6 overlapping talkers (a crowded room), pink and brown noise."""
    n = int(seconds * SR)
    third = n // 3
    bab = np.zeros(third, np.float32)
    if speech:
        pool = np.concatenate(speech)
        for _ in range(int(rng.integers(4, 7))):
            start = int(rng.integers(0, max(1, len(pool) - third)))
            seg = pool[start : start + third]
            bab[: len(seg)] += seg
    bab /= max(1e-6, float(np.abs(bab).max())) / 0.3

    def colored(k: int, power: float) -> np.ndarray:
        f = np.fft.rfft(rng.standard_normal(k))
        f /= np.maximum(1, np.arange(len(f))) ** (power / 2)
        x = np.fft.irfft(f, k).astype(np.float32)
        return x / max(1e-6, float(np.abs(x).max())) * 0.2

    return np.concatenate([bab, colored(third, 1.0), colored(n - 2 * third, 2.0)])


def mix_snr(
    clean: np.ndarray, noise: np.ndarray, snr_db: float, rng: np.random.Generator
) -> np.ndarray:
    start = int(rng.integers(0, max(1, len(noise) - len(clean))))
    nz = noise[start : start + len(clean)]
    nz = np.pad(nz, (0, len(clean) - len(nz)))
    ps = float(np.mean(clean**2)) + 1e-12
    pn = float(np.mean(nz**2)) + 1e-12
    return (clean + nz * np.sqrt(ps / (pn * 10 ** (snr_db / 10)))).astype(np.float32)


def speech_end_s(a: np.ndarray) -> float:
    """End of the last loud 32 ms frame (TTS clips end with silence)."""
    n = len(a) // FRAME
    if not n:
        return len(a) / SR
    rms = np.sqrt(np.mean(a[: n * FRAME].reshape(n, FRAME) ** 2, axis=1))
    loud = np.flatnonzero(rms > 0.05 * float(rms.max()))
    return float((loud[-1] + 1) * FRAME_S) if loud.size else len(a) / SR


def pad(a: np.ndarray, before_s: float = 1.0, after_s: float = 0.8, seed: int = 0) -> np.ndarray:
    """Room tone (very quiet noise) around a clip, so the detector starts from 'nothing said'."""
    r = np.random.default_rng(seed)
    pre = r.standard_normal(int(before_s * SR)).astype(np.float32) * 3e-4
    post = r.standard_normal(int(after_s * SR)).astype(np.float32) * 3e-4
    return np.concatenate([pre, a.astype(np.float32), post])


# -- workers (one detector per process) ---------------------------------------------------------

_ENGINE: Any = None


def _engine(engine_name: str, model: Path) -> Any:
    from app.voice.wake import LiveKitWake, OpenWakeWordWake

    return LiveKitWake(model) if engine_name == "livekit" else OpenWakeWordWake(model)


def _init_worker(engine_name: str, model: str) -> None:
    global _ENGINE
    _ENGINE = _engine(engine_name, Path(model))


def _score_clips(clips: list[np.ndarray]) -> list[np.ndarray]:
    out = []
    for a in clips:
        _ENGINE.reset()
        out.append(stream_scores(_ENGINE, a))
    return out


def _score_files(job: tuple[list[str], set[str]]) -> tuple[np.ndarray, float, int]:
    """One continuous stream through a list of files (no reset between them, like the kiosk)."""
    paths, skip = job
    _ENGINE.reset()
    parts, secs, skipped = [], 0.0, 0
    for p in paths:
        if Path(p).stem in skip:
            skipped += 1
            continue
        a = read_audio(Path(p))
        secs += len(a) / SR
        parts.append(stream_scores(_ENGINE, a))
    return (np.concatenate(parts) if parts else np.zeros(0, np.float32)), secs, skipped


def _score_stream(audio: np.ndarray) -> np.ndarray:
    _ENGINE.reset()
    return stream_scores(_ENGINE, audio)


def _chunks(xs: Sequence[Any], n: int) -> list[list[Any]]:
    n = max(1, min(n, len(xs)))
    return [list(xs[i::n]) for i in range(n)]


# -- report -----------------------------------------------------------------------------------


@dataclass
class Row:
    threshold: float
    miss_clean: float
    miss_noisy: float
    miss_one_breath: float
    fa_h_speech: float
    fa_h_noise: float
    lookalike_rate: float
    worst_lookalike: str
    worst_lookalike_rate: float
    worst_pm_rate: float
    ada_self_fa: int
    latency_s: float | None = None


def pick_threshold(
    rows: list[Row], max_fa_h: float, max_lookalike: float, max_pm_lookalike: float
) -> tuple[Row | None, str]:
    ok = [
        r
        for r in rows
        if r.fa_h_speech <= max_fa_h
        and r.fa_h_noise <= max_fa_h
        and r.lookalike_rate <= max_lookalike
        and r.worst_pm_rate <= max_pm_lookalike
    ]
    if ok:
        best = min(ok, key=lambda r: (r.miss_clean + r.miss_noisy, r.threshold))
        return best, "meets every bar with the fewest misses"
    if not rows:
        return None, "no data"
    fallback = min(rows, key=lambda r: (r.fa_h_speech + r.fa_h_noise, r.lookalike_rate))
    return None, (
        f"NO threshold meets the bar; the quietest is {fallback.threshold:.2f} "
        f"(retrain with more look-alikes/clips, or accept more false accepts)"
    )


def _rate(xs: list[bool]) -> float:
    return float(np.mean(xs)) if xs else 0.0


def build_rows(
    pos_clean: list[np.ndarray],
    pos_noisy: list[np.ndarray],
    one_breath_idx: list[int],
    pos_speech_end: list[float],
    look: list[tuple[str, np.ndarray]],
    speech: np.ndarray,
    speech_h: float,
    noise: np.ndarray,
    noise_h: float,
    own: np.ndarray,
    refractory_s: float,
    thresholds: Iterable[float] = THRESHOLDS,
) -> list[Row]:
    pos_max = np.array([float(x.max()) if x.size else 0.0 for x in pos_clean])
    noisy_max = np.array([float(x.max()) if x.size else 0.0 for x in pos_noisy])
    look_max = [(t, float(x.max()) if x.size else 0.0) for t, x in look]
    rows = []
    for th in thresholds:
        per: dict[str, list[bool]] = {}
        for t, m in look_max:
            per.setdefault(t, []).append(m >= th)
        rates = {t: _rate(v) for t, v in per.items()}
        worst = max(rates, key=lambda t: rates[t]) if rates else ""
        lat = [
            c - e
            for x, e in zip(pos_clean, pos_speech_end, strict=True)
            if (c := first_cross_s(x, th)) is not None
        ]
        rows.append(
            Row(
                threshold=float(th),
                miss_clean=float(np.mean(pos_max < th)) if pos_max.size else 0.0,
                miss_noisy=float(np.mean(noisy_max < th)) if noisy_max.size else 0.0,
                miss_one_breath=float(np.mean(pos_max[one_breath_idx] < th))
                if one_breath_idx
                else 0.0,
                fa_h_speech=count_triggers(speech, th, refractory_s) / max(speech_h, 1e-9),
                fa_h_noise=count_triggers(noise, th, refractory_s) / max(noise_h, 1e-9),
                lookalike_rate=_rate([m >= th for _, m in look_max]),
                worst_lookalike=worst,
                worst_lookalike_rate=rates.get(worst, 0.0),
                worst_pm_rate=max((rates.get(t, 0.0) for t in PM_LOOKALIKES), default=0.0),
                ada_self_fa=count_triggers(own, th, refractory_s),
                latency_s=float(np.median(lat)) if lat else None,
            )
        )
    return rows


def format_table(rows: list[Row], picked: Row | None) -> str:
    head = (
        "thresh  miss   miss@10dB  miss 1-breath  FA/h speech  FA/h noise  look-alikes  "
        "worst look-alike        Ada's own lines  fires after"
    )
    out = [head, "-" * len(head)]
    for r in rows:
        mark = "  <== pick" if picked is not None and r.threshold == picked.threshold else ""
        lat = f"{r.latency_s:+.2f}s" if r.latency_s is not None else "  -  "
        out.append(
            f"{r.threshold:5.2f}  {r.miss_clean:5.1%}  {r.miss_noisy:8.1%}  "
            f"{r.miss_one_breath:12.1%}  {r.fa_h_speech:11.2f}  {r.fa_h_noise:10.2f}  "
            f"{r.lookalike_rate:10.1%}  "
            f"{r.worst_lookalike[:16]:16} {r.worst_lookalike_rate:5.1%}  {r.ada_self_fa:15d}"
            f"  {lat:>11}{mark}"
        )
    return "\n".join(out)


# -- main -------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", help="wake model (default: config wake_model_file)")
    ap.add_argument("--speech-dir", help="negatives: folder of .flac/.wav (default LibriSpeech)")
    ap.add_argument("--quick", action="store_true", help="fewer voices, ~1 h of speech")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-fa-per-hour", type=float, default=0.5)
    ap.add_argument("--max-lookalike", type=float, default=0.05)
    ap.add_argument("--max-pm-lookalike", type=float, default=0.10)
    ap.add_argument("--snr-db", type=float, default=10.0)
    args = ap.parse_args(argv)

    s = load_settings()
    model = Path(args.model) if args.model else s.content_path(s.wake_model_file)
    if not model.exists():
        print(f"{model} missing: run `make wake-train` first (or --model PATH)")
        return 2
    cache = s.content_path(EVAL_DIR)
    rng = np.random.default_rng(1234)
    t_start = time.perf_counter()
    print(f"wake-eval: {model} ({s.wake_engine}), cooldown {s.wake_cooldown_s}s, "
          f"{args.workers} workers{' QUICK' if args.quick else ''}")  # fmt: skip

    print("1/4 synthetic sets (Kokoro voices, cached)")
    sets = synth_sets(s, cache / "synth", args.quick)

    print("2/4 speech corpus")
    root = Path(args.speech_dir) if args.speech_dir else fetch_librispeech(cache)
    files = find_audio(root)
    if not files:
        print(f"no .flac/.wav under {root}")
        return 2
    skip = librispeech_excluded(root, [s.bot_name, *s.wake_transcript_names])
    random.Random(7).shuffle(files)
    if args.quick:
        files = files[: max(1, len(files) // 10)]
    print(f"  {len(files)} files, {len(skip)} utterances left out (they say the name)")
    babble_src = [read_audio(p) for p in files[:40]]
    noise = make_babble(babble_src, 1200 if args.quick else 3600, rng)

    pos_clean = [pad(c.audio, seed=i) for i, c in enumerate(sets.positives)]
    pos_noisy = [mix_snr(x, noise, args.snr_db, rng) for x in pos_clean]
    pos_end = [1.0 + speech_end_s(c.audio) for c in sets.positives]
    one_breath = [i for i, c in enumerate(sets.positives) if c.text in ONE_BREATH]
    look = [pad(c.audio, seed=i) for i, c in enumerate(sets.lookalikes)]
    own = np.concatenate([np.concatenate([c.audio, np.zeros(SR // 2, np.float32)])
                          for c in sets.ada_lines])  # fmt: skip
    print(f"  {len(pos_clean)} wake clips, {len(look)} look-alike clips, "
          f"{len(sets.ada_lines)} of Ada's lines ({len(own) / SR / 60:.1f} min)")  # fmt: skip

    print("3/4 scoring (same 512-sample frames as the kiosk)")
    t0 = time.perf_counter()
    with ProcessPoolExecutor(
        args.workers, initializer=_init_worker, initargs=(s.wake_engine, str(model))
    ) as ex:

        def clips(xs: list[np.ndarray]) -> list[np.ndarray]:
            return [y for part in ex.map(_score_clips, _chunks(xs, args.workers)) for y in part]

        f_speech = list(ex.map(_score_files, [(c, skip) for c in _chunks(
            [str(p) for p in files], args.workers)]))  # fmt: skip
        sc_pos, sc_noisy, sc_look = clips(pos_clean), clips(pos_noisy), clips(look)
        noise_parts = np.array_split(noise, args.workers)
        sc_noise = np.concatenate(list(ex.map(_score_stream, noise_parts)))
        sc_own = _score_stream_local(s, model, own)
    speech = np.concatenate([f[0] for f in f_speech]) if f_speech else np.zeros(0)
    speech_h = sum(f[1] for f in f_speech) / 3600
    noise_h = len(noise) / SR / 3600
    print(f"  {speech_h:.2f} h speech, {noise_h:.2f} h noise scored in "
          f"{time.perf_counter() - t0:.0f}s")  # fmt: skip

    print("4/4 sweep")
    rows = build_rows(
        sc_pos, sc_noisy, one_breath, pos_end,
        [(c.text, x) for c, x in zip(sets.lookalikes, sc_look, strict=True)],
        speech, speech_h, sc_noise, noise_h, sc_own, s.wake_cooldown_s,
    )  # fmt: skip
    picked, why = pick_threshold(rows, args.max_fa_per_hour, args.max_lookalike,
                                 args.max_pm_lookalike)  # fmt: skip
    table = format_table(rows, picked)
    look_at = picked or min(rows, key=lambda r: abs(r.threshold - s.wake_threshold))
    per_phrase = _per_phrase(sets.lookalikes, sc_look, look_at.threshold)
    worst_own = _worst_lines(sets.ada_lines, s, model)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = s.content_path(f"reports/wake/{stamp}")
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "model": str(model),
        "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
        "bars": {
            "max_fa_per_hour": args.max_fa_per_hour,
            "max_lookalike": args.max_lookalike,
            "max_pm_lookalike": args.max_pm_lookalike,
        },
        "speech_hours": round(speech_h, 2),
        "noise_hours": round(noise_h, 2),
        "n_positive": len(pos_clean),
        "n_lookalike": len(look),
        "picked": None if picked is None else picked.threshold,
        "why": why,
        "rows": [r.__dict__ for r in rows],
        "lookalikes_at_pick": per_phrase,
        "quick": args.quick,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    lines = [
        f"WAKE EVAL {stamp}: {model.name} sha256 {summary['model_sha256'][:12]}",
        f"positives {len(pos_clean)} (Kokoro, held-out voices; noisy = babble at "
        f"{args.snr_db:.0f} dB), look-alikes {len(look)}, speech {speech_h:.1f} h, "
        f"noise {noise_h:.1f} h, Ada's own lines {len(sets.ada_lines)}",
        f"bars: FA/h <= {args.max_fa_per_hour} (speech and noise), look-alikes <= "
        f"{args.max_lookalike:.0%} overall and <= {args.max_pm_lookalike:.0%} per PM word",
        "",
        table,
        "",
        f"look-alikes at {look_at.threshold:.2f} (share of clips that would wake her):",
        *[
            f"  {t:18} {r:6.1%}{'  (PM list)' if t in PM_LOOKALIKES else ''}"
            for t, r in per_phrase.items()
        ],
        "",
        "fires after = median time from the end of the spoken phrase to the detection "
        "(the pre-roll, wake_preroll_s, must cover it plus the phrase).",
        "",
        "Ada's own lines, highest scores (echo risk if half-duplex ever leaks):",
        *[f"  {sc:.2f}  {t[:80]}" for t, sc in worst_own],
        "",
        (
            f"PICK: wake_threshold: {picked.threshold:.2f}  ({why}); miss {picked.miss_clean:.1%} "
            f"clean / {picked.miss_noisy:.1%} noisy, {picked.fa_h_speech:.2f} FA/h speech, "
            f"{picked.fa_h_noise:.2f} FA/h noise"
        )
        if picked
        else f"PICK: none. {why}",
        f"report: {out}  ({time.perf_counter() - t_start:.0f}s)",
    ]
    text = "\n".join(lines)
    (out / "SUMMARY.md").write_text(text + "\n")
    print()
    print(text)
    return 0


def _per_phrase(clips: list[Clip], scores: list[np.ndarray], th: float) -> dict[str, float]:
    per: dict[str, list[bool]] = {}
    for c, x in zip(clips, scores, strict=True):
        per.setdefault(c.text, []).append(bool(x.size) and float(x.max()) >= th)
    return dict(sorted(((t, _rate(v)) for t, v in per.items()), key=lambda kv: -kv[1]))


def _score_stream_local(s: Settings, model: Path, audio: np.ndarray) -> np.ndarray:
    return stream_scores(_engine(s.wake_engine, model), audio)


def _worst_lines(
    lines: list[Clip], s: Settings, model: Path, n: int = 5
) -> list[tuple[str, float]]:
    eng = _engine(s.wake_engine, model)
    out = []
    for c in lines:
        eng.reset()
        sc = stream_scores(eng, pad(c.audio))
        out.append((c.text, float(sc.max()) if sc.size else 0.0))
    return sorted(out, key=lambda kv: -kv[1])[:n]


if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT))
    raise SystemExit(main())
