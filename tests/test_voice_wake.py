"""M6b: the "Hey Ada" wake word. Detector, VAD and STT faked; the real model is checked by the
last test when wakeword/hey_ada.onnx exists, and on the GB10 by `make wake-eval`."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.config import Settings
from app.voice.speaker import pack_frame
from app.voice.stt import Capture
from app.voice.wake import WakeListener, strip_wake_phrase, wake_names
from app.voice.wake_eval import (
    Row,
    build_rows,
    count_triggers,
    english_voices,
    librispeech_excluded,
    pick_threshold,
)

from .test_server import fake, kiosk  # noqa: F401  (fixtures)
from .test_voice_stt import FakeStt, LoudVad, feed, pcm

REPO = Path(__file__).resolve().parent.parent
WAKE_AMP = 0.5  # FakeEngine: frames this loud are "Hey Ada"


def s(**over: Any) -> Settings:
    base: dict[str, Any] = {"chat_model": "c", "guard_model": "g", "embed_model": "e"}
    return Settings(**{**base, **over})


class FakeEngine:
    """Scores 0.9 on frames whose peak is ~WAKE_AMP, else 0."""

    def __init__(self) -> None:
        self.resets = 0
        self.scored = 0

    def score(self, audio: np.ndarray) -> float:
        self.scored += 1
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        return 0.9 if abs(peak - WAKE_AMP) < 0.05 else 0.0

    def reset(self) -> None:
        self.resets += 1


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


# -- transcript cleanup -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("heard", "want"),
    [
        ("Hey Ada, what is this lab?", "What is this lab?"),
        ("hey ada what is this lab", "What is this lab"),
        ("Hey, Ada. How do I join?", "How do I join?"),
        ("Hey Aida, where is the lab?", "Where is the lab?"),
        ("Hi Ayda! Are you a robot?", "Are you a robot?"),
        ("so then I said hey Ada, what do you do here?", "What do you do here?"),
        ("Ada, tell me a fact.", "Tell me a fact."),
        ("Hey Ada.", ""),
        ("Hey Ada", ""),
        ("Okay Ada's here?", "Here?"),
        ("What is this lab?", "What is this lab?"),  # no wake phrase heard: kept as is
        ("Hey, how about data science?", "Hey, how about data science?"),
        ("Hey Adam, look", "Hey Adam, look"),  # a different name is not cut
    ],
)
def test_strip_wake_phrase(heard: str, want: str) -> None:
    assert strip_wake_phrase(heard, wake_names(s())) == want


def test_wake_names_follow_bot_name() -> None:
    names = wake_names(s(bot_name="Nova", wake_transcript_names=["noba"]))
    assert names == ["nova", "noba"]
    assert strip_wake_phrase("Hey Nova, hi there", names) == "Hi there"


# -- the listener -----------------------------------------------------------------------------


def test_listener_scores_only_while_armed_and_cools_down() -> None:
    eng, clock = FakeEngine(), Clock()
    w = WakeListener(eng, s(wake_cooldown_s=2.0, wake_preroll_s=1.0), clock)
    assert w.feed(pcm(0.1, WAKE_AMP)) is None and eng.scored == 0  # not armed: dropped
    w.arm()
    assert w.feed(pcm(2.0, 0.1)) is None
    det = w.feed(pcm(0.032, WAKE_AMP))
    assert det is not None and det.score == pytest.approx(0.9)
    assert len(det.preroll) == 16000  # only the last second is kept
    assert not w.armed  # the capture takes over
    w.arm()
    assert w.feed(pcm(0.032, WAKE_AMP)) is None  # cooldown
    clock.t += 2.1
    assert w.feed(pcm(0.032, WAKE_AMP)) is not None


def test_disarm_drops_the_preroll() -> None:
    w = WakeListener(FakeEngine(), s(wake_preroll_s=1.0), Clock())
    w.arm()
    w.feed(pcm(0.5, 0.1))
    assert w.preroll().size == 8000
    w.disarm()
    assert w.preroll().size == 0
    w.arm()
    det = w.feed(pcm(0.032, WAKE_AMP))
    assert det is not None and det.preroll.size == 512  # nothing from before the disarm


# -- a capture primed by the wake word ----------------------------------------------------------


def test_plain_hey_ada_waits_for_the_question() -> None:
    """The wake phrase in the pre-roll and the tail of "Ada" don't count as the question."""
    cap = Capture(LoudVad(), s(stt_no_speech_s=1.0))  # type: ignore[arg-type]
    pre = np.concatenate([np.zeros(8000), np.full(8000, 0.3)]).astype(np.float32)
    cap.prime(pre, tail_ms=250)
    assert feed(cap, pcm(0.2, 0.3)) is None  # end of "Ada": inside the tail
    assert feed(cap, pcm(0.7, 0.0)) is None  # would have been "end" without the priming
    assert feed(cap, pcm(0.2, 0.0)) == "no_speech"


def test_one_breath_question_keeps_the_preroll() -> None:
    cap = Capture(LoudVad(), s(stt_end_silence_ms=700))  # type: ignore[arg-type]
    pre = np.full(16000, 0.3, dtype=np.float32)  # "...Hey Ada, wh-"
    cap.prime(pre, tail_ms=250)
    assert feed(cap, pcm(1.0, 0.3)) is None  # "-at is this lab?"
    assert feed(cap, pcm(0.8, 0.0)) == "end"
    audio = cap.audio()
    assert len(audio) >= 16000 + 16000  # pre-roll + question, nothing trimmed off the front
    assert audio[0] == pytest.approx(0.3)


# -- the kiosk ----------------------------------------------------------------------------------


def _events(ws: Any, until: str, limit: int = 120) -> list[dict]:
    out = []
    for _ in range(limit):
        m = ws.receive()
        if m.get("bytes") is not None:
            continue
        e = json.loads(m["text"])
        if e["type"] == "ping":
            continue
        out.append(e)
        if e["type"] == until:
            return out
    raise AssertionError(f"no {until!r} in {[e['type'] for e in out]}")


def send_pcm(ws: Any, seconds: float, amp: float) -> None:
    data = pcm(seconds, amp)
    for i in range(0, len(data), 1024):  # 512-sample frames, like the page
        ws.send_bytes(data[i : i + 1024])


@pytest.fixture
def wake_kiosk(kiosk: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    stt = FakeStt("Hey Ada, what is this lab?")
    engine = FakeEngine()
    monkeypatch.setattr("app.voice.stt.SileroVad", lambda _p: LoudVad())
    monkeypatch.setattr("app.voice.stt.make_stt", lambda _s: stt)
    monkeypatch.setattr("app.voice.wake.make_wake", lambda _s: engine)

    def start(**over: Any) -> Any:
        opts: dict[str, Any] = {
            "stt_enabled": True,
            "wake_word_enabled": True,
            "output_mode": "spoken",
            "wake_cooldown_s": 0.0,
            "wake_resume_s": 0.0,
            "stt_no_speech_s": 1.0,
            **over,
        }
        tc = kiosk(**opts)
        k = tc.app.state.kiosk
        for _ in range(200):
            if k.wakeword is not None or k.wake_failed or k.stt_failed:
                break
            time.sleep(0.02)
        return tc, stt, engine

    return start


def test_hey_ada_one_breath_goes_through_the_guarded_pipeline(wake_kiosk: Any) -> None:
    tc, stt, _ = wake_kiosk()
    k = tc.app.state.kiosk
    with tc.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["voice"]["wake_word"] is True and hello["voice"]["wake_resume_s"] == 0.0
        assert "mic_wake" in hello["ui_strings"]
        ws.send_json({"type": "wake_listen", "on": True})
        send_pcm(ws, 1.5, 0.0)  # room tone: scored, dropped
        send_pcm(ws, 0.1, WAKE_AMP)  # "Hey Ada"
        ev = _events(ws, "mic")
        assert {"type": "wake", "source": "word"} in ev
        assert ev[-1] == {"type": "mic", "on": True, "via": "word"}
        assert k.capture is not None and k.capture.primed
        send_pcm(ws, 1.0, 0.3)  # "what is this lab?"
        send_pcm(ws, 1.0, 0.0)
        ev = _events(ws, "turn_end")
        assert {"type": "mic", "on": False, "reason": "end"} in ev
        assert {"type": "heard", "text": "What is this lab?"} in ev  # wake phrase stripped
        assert [e for e in ev if e["type"] == "sentence"]
        # the transcribed audio started with the pre-roll (1 s), not at the question
        assert stt.heard and stt.heard[0] >= 1.0 + 0.9


def test_no_wake_unless_the_page_streams_for_it(wake_kiosk: Any) -> None:
    tc, _, engine = wake_kiosk()
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        send_pcm(ws, 0.2, WAKE_AMP)  # mic frames without wake_listen: dropped unscored
        ws.send_json({"type": "message", "text": "hi", "client_msg_id": "m1"})
        assert "wake" not in [e["type"] for e in _events(ws, "turn_end")]
        assert engine.scored == 0
        ws.send_json({"type": "wake_listen", "on": True})
        ws.send_json({"type": "wake_listen", "on": False})
        send_pcm(ws, 0.2, WAKE_AMP)
        ws.send_json({"type": "message", "text": "hi again", "client_msg_id": "m2"})
        assert "wake" not in [e["type"] for e in _events(ws, "turn_end")]


def test_half_duplex_no_wake_while_ada_talks_or_her_audio_plays(wake_kiosk: Any) -> None:
    tc, _, engine = wake_kiosk(wake_resume_s=0.5)
    k = tc.app.state.kiosk
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake_listen", "on": True})
        # audio we just sent to the speakers: 2 s of Ada saying her own name
        k._note_tts_audio(pack_frame({"ref": "t1:0", "sr": 24000}, b"\0\0" * 48000))
        send_pcm(ws, 0.2, WAKE_AMP)
        ws.send_json({"type": "message", "text": "hi", "client_msg_id": "m1"})
        ev = _events(ws, "turn_end")
        assert "wake" not in [e["type"] for e in ev]
        assert engine.scored == 0
        assert not k.wakeword.armed


def test_kill_switch_stops_the_wake_word(wake_kiosk: Any) -> None:
    tc, _, engine = wake_kiosk()
    k = tc.app.state.kiosk
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake_listen", "on": True})
        send_pcm(ws, 0.2, 0.0)
        k.built.kill_switch.set(True, "test", "pytest")
        _events(ws, "out_of_order")
        scored = engine.scored
        send_pcm(ws, 0.2, WAKE_AMP)
        ws.send_json({"type": "message", "text": "you there?", "client_msg_id": "m1"})
        ev = _events(ws, "out_of_order")
        assert "wake" not in [e["type"] for e in ev]
        assert engine.scored == scored and not k.wakeword.armed
        k.built.kill_switch.set(False, "", "pytest")
        _events(ws, "out_of_order")
        send_pcm(ws, 0.1, WAKE_AMP)
        assert _events(ws, "mic")[-1]["via"] == "word"  # back in service


def test_plain_hey_ada_then_nothing_goes_back_to_wake_listening(wake_kiosk: Any) -> None:
    tc, stt, _ = wake_kiosk()
    k = tc.app.state.kiosk
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake_listen", "on": True})
        send_pcm(ws, 0.1, WAKE_AMP)
        _events(ws, "mic")
        send_pcm(ws, 1.2, 0.0)  # silence: no question
        assert _events(ws, "mic")[-1] == {"type": "mic", "on": False, "reason": "no_speech"}
        assert k.capture is None and not stt.heard  # nothing was transcribed
        send_pcm(ws, 0.1, WAKE_AMP)  # the wake word works again (cooldown 0 here)
        assert _events(ws, "mic")[-1]["via"] == "word"


def test_cooldown_after_a_capture(wake_kiosk: Any) -> None:
    tc, _, _ = wake_kiosk(wake_cooldown_s=30.0)
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake_listen", "on": True})
        send_pcm(ws, 0.1, WAKE_AMP)
        _events(ws, "mic")
        send_pcm(ws, 1.2, 0.0)
        _events(ws, "mic")  # no_speech
        send_pcm(ws, 0.2, WAKE_AMP)  # within the cooldown
        ws.send_json({"type": "message", "text": "hi", "client_msg_id": "m1"})
        assert "wake" not in [e["type"] for e in _events(ws, "turn_end")]


def test_tap_still_works_and_uses_no_preroll(wake_kiosk: Any) -> None:
    tc, stt, _ = wake_kiosk()
    stt.text = "how do I join?"
    k = tc.app.state.kiosk
    with tc.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "wake_listen", "on": True})
        send_pcm(ws, 1.0, 0.2)  # someone talking nearby before the tap
        ws.send_json({"type": "mic_start"})
        assert _events(ws, "mic")[-1] == {"type": "mic", "on": True, "via": "tap"}
        assert not k.capture.primed and not k.wakeword.armed
        send_pcm(ws, 1.0, 0.3)
        send_pcm(ws, 1.0, 0.0)
        ev = _events(ws, "turn_end")
        assert {"type": "heard", "text": "how do I join?"} in ev  # not stripped
        assert stt.heard[0] < 1.0 + 0.3 + 0.25 + 0.1  # nothing from before the tap


def test_missing_model_means_tap_only(kiosk: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr("app.voice.stt.SileroVad", lambda _p: LoudVad())
    monkeypatch.setattr("app.voice.stt.make_stt", lambda _s: FakeStt())
    tc = kiosk(stt_enabled=True, wake_word_enabled=True, output_mode="spoken",
               wake_model_file="wakeword/nope.onnx")  # fmt: skip
    k = tc.app.state.kiosk
    for _ in range(200):
        if k.wake_failed:
            break
        time.sleep(0.02)
    assert k.wake_failed and "nope.onnx" in k.wake_failed
    with tc.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["voice"]["wake_word"] is False and hello["voice"]["stt"] is True
    assert tc.get("/healthz").json()["wake_word"] is False


def test_wake_word_needs_stt() -> None:
    assert s(wake_word_enabled=True).wake_word_enabled is False
    assert s(wake_word_enabled=True, stt_enabled=True).wake_word_enabled is True


def test_kiosk_voice_turns_the_wake_word_on() -> None:
    mk = (REPO / "Makefile").read_text()
    line = next(ln for ln in mk.splitlines() if "-m app.server" in ln and "ADA_TTS" in ln)
    assert "ADA_WAKE_WORD_ENABLED=1" in line and "ADA_STT_ENABLED=1" in line


# -- the eval's arithmetic -----------------------------------------------------------------------


def test_count_triggers_respects_the_refractory_period() -> None:
    sc = np.zeros(400, np.float32)
    sc[[10, 11, 12, 40, 200]] = 0.9  # 10-12 one event; 40 is 0.9 s later; 200 is 6 s later
    assert count_triggers(sc, 0.5, refractory_s=2.0) == 2
    assert count_triggers(sc, 0.5, refractory_s=0.0) == 5
    assert count_triggers(sc, 0.95, refractory_s=2.0) == 0


def _row(th: float, fa: float, look: float, pm: float, miss: float) -> Row:
    return Row(th, miss, miss, miss, fa, fa, look, "x", look, pm, 0)


def test_pick_threshold_takes_the_lowest_that_meets_every_bar() -> None:
    rows = [
        _row(0.3, fa=2.0, look=0.01, pm=0.0, miss=0.01),
        _row(0.5, fa=0.4, look=0.06, pm=0.0, miss=0.03),  # too many look-alikes
        _row(0.6, fa=0.3, look=0.04, pm=0.12, miss=0.05),  # one PM word too often
        _row(0.7, fa=0.2, look=0.03, pm=0.05, miss=0.08),
        _row(0.8, fa=0.1, look=0.02, pm=0.0, miss=0.20),
    ]
    picked, why = pick_threshold(rows, 0.5, 0.05, 0.10)
    assert picked is not None and picked.threshold == 0.7 and "fewest misses" in why
    none, why = pick_threshold(rows[:2], 0.1, 0.05, 0.10)
    assert none is None and "NO threshold" in why


def test_build_rows_rates() -> None:
    hit, miss = np.array([0.0, 0.8, 0.2], np.float32), np.array([0.1, 0.2], np.float32)
    rows = build_rows(
        pos_clean=[hit, hit, miss, hit],
        pos_noisy=[hit, miss, miss, miss],
        one_breath_idx=[2, 3],
        pos_speech_end=[0.0, 0.0, 0.0, 0.0],
        look=[("hey data", hit), ("hey data", miss), ("radar", miss), ("hey there", hit)],
        speech=np.r_[np.zeros(100), 0.9, np.zeros(100)].astype(np.float32),
        speech_h=0.5,
        noise=np.zeros(10, np.float32),
        noise_h=1.0,
        own=np.zeros(10, np.float32),
        refractory_s=2.0,
        thresholds=[0.5],
    )
    r = rows[0]
    assert (r.miss_clean, r.miss_noisy, r.miss_one_breath) == (0.25, 0.75, 0.5)
    assert r.fa_h_speech == 2.0 and r.fa_h_noise == 0.0
    assert r.lookalike_rate == 0.5 and r.worst_pm_rate == 0.5
    assert r.latency_s == pytest.approx(2 * 512 / 16000)


def test_eval_helpers(tmp_path: Path) -> None:
    assert english_voices(["af_heart", "jf_alpha", "bm_george", "zf_x"]) == [
        "af_heart",
        "bm_george",
    ]
    d = tmp_path / "LibriSpeech" / "test-clean" / "1" / "2"
    d.mkdir(parents=True)
    (d / "1-2.trans.txt").write_text(
        "1-2-0000 I MET ADA YESTERDAY\n1-2-0001 THE DATA WAS FINE\n1-2-0002 ADA'S BOOK\n"
    )
    assert librispeech_excluded(tmp_path, ["Ada"]) == {"1-2-0000", "1-2-0002"}


def test_training_config_is_valid() -> None:
    import yaml

    cfg = yaml.safe_load((REPO / "wakeword" / "hey_ada.yaml").read_text())
    assert cfg["wakeword"] == "hey ada" and cfg["model_name"] == "hey_ada"
    assert cfg["pronunciations"]["ada"] == "EY1 D AH0"  # AY-duh
    negs = {n.lower() for n in cfg["hard_negatives"]}
    assert {"hey data", "ida", "aida", "canada", "nevada", "radar", "header"} <= negs
    said = [n for n in negs if " hey ada " in " " + " ".join(re.findall(r"\w+", n)) + " "]
    assert not said  # the trainer refuses look-alikes that say the wake word
    allowed = {
        "wakeword", "model_name", "language", "pronunciations", "hard_negatives", "output_dir",
        "data_dir", "plan", "concurrency", "n_positive", "n_confusable", "n_sentence", "steps",
        "micro_steps", "target_fpph",
    }  # fmt: skip
    assert set(cfg) <= allowed  # livekit-wakeword refuses unknown keys
    try:
        from livekit.wakeword_train.config import load_config  # type: ignore[import-not-found]
    except ImportError:
        return
    assert load_config(REPO / "wakeword" / "hey_ada.yaml").name == "hey_ada"


# -- the real model (after `make wake-train`) -------------------------------------------------

MODEL = REPO / "wakeword" / "hey_ada.onnx"
KOKORO = REPO / "data" / "voice" / "kokoro-v1.0.onnx"


@pytest.mark.skipif(not (MODEL.exists() and KOKORO.exists()), reason="model or Kokoro missing")
def test_real_model_hears_hey_ada_and_not_hey_data() -> None:
    from app.voice.probe import resample
    from app.voice.tts import KokoroTts
    from app.voice.wake import LiveKitWake
    from app.voice.wake_eval import pad, stream_scores

    tts = KokoroTts(s(tts_enabled=True))
    eng = LiveKitWake(MODEL)

    def best(text: str) -> float:
        eng.reset()
        return float(stream_scores(eng, pad(resample(tts.synth(text), tts.sample_rate))).max())

    th = s().wake_threshold
    assert best("Hey Ada, what is this lab?") >= th
    assert best("Hey Ada!") >= th
    assert best("Hey data.") < th
    assert best("The lab is open on Tuesdays.") < 0.1
