"""Wake word (M6b): "Hey Ada" (AY-duh) scored on the streamed mic audio, in memory only.

While Ada is idle and not speaking, the kiosk page streams 16 kHz int16 mono frames. A
`WakeListener` scores every frame with a small streaming model (livekit-wakeword, ONNX on one
CPU thread, ~15 ms of CPU per second of audio) and throws the audio away. The only audio it
holds is a rolling pre-roll of `wake_preroll_s` (1 s), so "Hey Ada, what is this lab?" said in
one breath keeps the words the detector was still deciding on. There is no speech-to-text
before a detection, and nothing is written to disk (PHASE2-SPEC 1.4).

On a detection the server opens a normal STT capture primed with that pre-roll (the same path
as a tap, `Kiosk.wake("word")`), and `strip_wake_phrase` removes "hey Ada" (and anything said
before it) from the transcript.

Engines: `livekit` (default; model trained from wakeword/hey_ada.yaml) or `openwakeword`
(fallback, `pip install openwakeword --no-deps`). Heavy imports happen only when one is built.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from app.config import Settings

log = logging.getLogger("app.voice.wake")

SR = 16000
Clock = Callable[[], float]


class WakeEngine(Protocol):
    def score(self, audio: np.ndarray) -> float:
        """float32 mono 16 kHz, any length. Highest score of the model steps it completed."""
        ...

    def reset(self) -> None:
        """Forget everything heard (start of a new listening period)."""
        ...


class LiveKitWake:
    """livekit-wakeword v2 streaming model (one .onnx, 80 ms per step)."""

    def __init__(self, path: Path) -> None:
        from livekit.wakeword import WakeWordModel
        from onnxruntime import SessionOptions

        if not path.exists():
            raise FileNotFoundError(f"{path} missing: train it (wakeword/README.md)")
        opts = SessionOptions()  # the library turns off the arm64 KleidiAI kernels itself
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self.model = WakeWordModel(models=[path], sess_options=opts)
        self.name = self.model.model_names[0]

    def score(self, audio: np.ndarray) -> float:
        return float(self.model.predict(audio).get(self.name, 0.0))

    def reset(self) -> None:
        self.model.reset()


class OpenWakeWordWake:
    """Fallback (spec 1.2): an openWakeWord .onnx model. Fed in 80 ms chunks of int16."""

    CHUNK = 1280

    def __init__(self, path: Path) -> None:
        from openwakeword.model import Model  # type: ignore[import-not-found]

        if not path.exists():
            raise FileNotFoundError(f"{path} missing")
        self.model = Model(wakeword_models=[str(path)], inference_framework="onnx")
        self.name = next(iter(self.model.models))
        self.pending = np.zeros(0, dtype=np.int16)

    def score(self, audio: np.ndarray) -> float:
        x = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        self.pending = np.concatenate([self.pending, x])
        best = 0.0
        while self.pending.size >= self.CHUNK:
            chunk, self.pending = self.pending[: self.CHUNK], self.pending[self.CHUNK :]
            best = max(best, float(self.model.predict(chunk).get(self.name, 0.0)))
        return best

    def reset(self) -> None:
        self.model.reset()
        self.pending = np.zeros(0, dtype=np.int16)


def make_wake(s: Settings) -> WakeEngine:
    t0 = time.perf_counter()
    path = s.content_path(s.wake_model_file)
    engine: WakeEngine = LiveKitWake(path) if s.wake_engine == "livekit" else OpenWakeWordWake(path)
    engine.score(np.zeros(SR // 2, dtype=np.float32))  # warm-up
    engine.reset()
    log.info("wake word %s (%s) ready in %.2fs, threshold %.2f", path.name, s.wake_engine,
             time.perf_counter() - t0, s.wake_threshold)  # fmt: skip
    return engine


@dataclass(frozen=True, slots=True)
class Detection:
    score: float
    preroll: np.ndarray  # float32, the last `wake_preroll_s` of audio up to the detection


class WakeListener:
    """Scores frames while armed; keeps only the pre-roll; a cooldown after each detection.

    Not armed = frames are dropped unscored. The server arms it when the page says it is
    streaming for the wake word (Ada idle, not speaking) and disarms it for every capture,
    turn, and the kill switch. Disarming also drops the pre-roll.
    """

    def __init__(self, engine: WakeEngine, s: Settings, clock: Clock = time.monotonic) -> None:
        self.engine = engine
        self.clock = clock
        self.threshold = s.wake_threshold
        self.cooldown_s = s.wake_cooldown_s
        self.preroll_n = int(s.wake_preroll_s * SR)
        self.armed = False
        self.cooldown_until = 0.0
        self.peak = 0.0  # highest score since armed (staff debug panel)
        self._ring: deque[np.ndarray] = deque()
        self._ring_n = 0

    def arm(self) -> None:
        if self.armed:
            return
        self.engine.reset()
        self._drop_ring()
        self.peak = 0.0
        self.armed = True

    def disarm(self) -> None:
        self.armed = False
        self._drop_ring()

    def cool(self) -> None:
        """Start the cooldown now (also used after a capture ends)."""
        self.cooldown_until = self.clock() + self.cooldown_s

    def _drop_ring(self) -> None:
        self._ring.clear()
        self._ring_n = 0

    def _push(self, x: np.ndarray) -> None:
        if self.preroll_n <= 0:
            return
        self._ring.append(x)
        self._ring_n += x.size
        while self._ring and self._ring_n - self._ring[0].size >= self.preroll_n:
            self._ring_n -= self._ring.popleft().size

    def preroll(self) -> np.ndarray:
        if not self._ring:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(list(self._ring))[-self.preroll_n :]

    def feed(self, pcm16: bytes) -> Detection | None:
        if not self.armed:
            return None
        if len(pcm16) % 2:
            pcm16 = pcm16[:-1]
        x = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        if not x.size:
            return None
        self._push(x)
        sc = self.engine.score(x)
        self.peak = max(self.peak, sc)
        if sc < self.threshold or self.clock() < self.cooldown_until:
            return None
        det = Detection(sc, self.preroll())
        self.cool()
        self.engine.reset()
        self.disarm()
        return det


# -- transcript cleanup -----------------------------------------------------------------------

GREETING = r"(?:hey|hay|hi|hey there|okay|ok|o\.?k\.?|yo)"


def wake_names(s: Settings) -> list[str]:
    names = [s.bot_name, *s.wake_transcript_names]
    return list(dict.fromkeys(n.strip().lower() for n in names if n.strip()))


def _names_re(names: Iterable[str]) -> str:
    alts = sorted((re.escape(n).replace(r"\ ", r"[\s-]*") for n in names), key=len, reverse=True)
    return "(?:" + "|".join(alts) + ")"


def strip_wake_phrase(text: str, names: Iterable[str]) -> str:
    """Drop "hey Ada" and everything heard before it; keep the question after it.

    The capture's pre-roll can hold a word or two said before the wake phrase, and STT may spell
    the name a few ways ("Ada", "Aida", "Ayda"). The first greeting + name ends the cut; a bare
    name at the very start is cut too. No match = the text as heard (it still gets guarded).
    """
    n = _names_re(names)
    tail = r"(?:'s)?\b[\s,.!?;:\-…]*"
    m = re.search(rf"\b{GREETING}[\s,.!?\-]*{n}{tail}", text, flags=re.IGNORECASE)
    if m is None:
        m = re.match(rf"\W*{n}{tail}", text, flags=re.IGNORECASE)
    if m is None:
        return text.strip()
    rest = text[m.end() :].strip()
    return rest[:1].upper() + rest[1:] if rest else ""
