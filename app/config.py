"""Runtime settings: config.yaml, overridden by ADA_* environment variables."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yaml"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class Settings(BaseSettings):
    """All runtime knobs. Values come from config.yaml; ADA_* env vars win."""

    model_config = SettingsConfigDict(env_prefix="ADA_", extra="forbid")

    bot_name: str = "Ada"

    ollama_url: str = "http://localhost:11434"
    request_timeout_s: float = Field(120.0, gt=0)
    keep_alive: str = "30m"

    chat_model: str
    guard_model: str
    embed_model: str

    think: bool = False
    temperature: float = Field(0.7, ge=0, le=2)
    num_ctx: int = Field(8192, gt=0)
    max_reply_tokens: int = Field(256, gt=0)

    session_timeout_s: float = Field(120.0, gt=0)
    max_history_messages: int = Field(20, ge=0)

    # Content files (relative to the repo root unless absolute). Swappable so evals can
    # compare prompt versions without editing the designer's files.
    system_prompt_file: str = "prompts/system_prompt.md"
    lines_file: str = "content/lines.yaml"
    cards_file: str = "content/cards.yaml"  # card catalog (M5b); "" = no cards
    # Typed MVP vs voice (PM decision 8, D69, DES54): which rules fill the prompt's
    # {{output_mode_rules}} slot, and which UI copy the screen gets. screen = written for
    # captions ("LIB 260", public emails shown); spoken = for the ear (from M6a).
    output_mode: Literal["screen", "spoken"] = "screen"
    output_mode_file: str = "prompts/mode_{mode}.md"
    timezone: str = "America/Los_Angeles"

    # Lab knowledge (RAG). The index lives at rag_index_path, one file per docs folder,
    # so the eval fixture corpus can never end up in the real index.
    lab_docs_dir: str = "lab_docs"
    rag_index_dir: str = "data/rag"
    rag_top_k: int = Field(4, ge=1, le=20)
    rag_min_score: float = Field(0.35, ge=-1, le=1)  # gate: the best chunk must reach it
    rag_extra_min_score: float | None = Field(None, ge=-1, le=1)  # floor for chunks 2..k
    rag_max_context_chars: int = Field(3000, gt=0)
    rag_timeout_s: float = Field(5.0, gt=0)
    rag_query_instruction: str = ""
    rag_place_name: str = ""  # replaces "this lab"/"you guys"/"here" in searches (D67)

    # Guardrails (M3). Every message and every reply sentence goes through both guards.
    guard_policy_file: str = "content/guard_policy.yaml"
    guard_blocklist_local_file: str = "data/guard/blocklist.local.txt"  # gitignored
    # Same num_ctx on every guard call, or Ollama reloads the model (and may evict others).
    guard_num_ctx: int = Field(4096, gt=0)
    guard_timeout_s: float = Field(3.0, gt=0)  # per guard-model call; timeout = blocked
    guard_context_messages: int = Field(4, ge=0)  # earlier turns the input guard sees
    guard_parallel_retrieval: bool = False  # embed the question while the input guard runs

    # Kill switch (M3): on if this flag is true OR the state file says so.
    out_of_order: bool = False
    kill_switch_file: str = "data/kill_switch.json"

    # Admin endpoint (M3, for staff tools / the M5.5 Slack bot). Token: ADA_ADMIN_TOKEN env.
    admin_host: str = "127.0.0.1"
    admin_port: int = Field(8765, gt=0, lt=65536)

    # Kiosk server (M5). Loopback by default: the screen's browser runs on this machine.
    kiosk_host: str = "127.0.0.1"
    kiosk_port: int = Field(8080, gt=0, lt=65536)
    kiosk_ui_strings_file: str = "content/ui_strings.yaml"  # designer-owned UI copy (DES37)
    kiosk_warn_before_s: float = Field(30.0, ge=0)  # "Still there?" this long before the reset
    kiosk_reduced_motion: bool = False  # force the static orb (the browser setting also works)
    kiosk_ping_s: float = Field(10.0, gt=0)  # client counts 2 missed pings as connection lost
    kiosk_tick_s: float = Field(0.5, gt=0)  # idle clock + kill-switch check interval
    kiosk_backend_check_s: float = Field(5.0, gt=0)  # Ollama reachability check interval
    kiosk_idle_acts_file: str = "content/idle_acts.yaml"  # designer-owned idle acts (M5a)
    kiosk_idle_enabled: bool = True  # false = breathing only, no idle acts

    # Voice (M6). Audio I/O lives in the kiosk browser (getUserMedia / Web Audio, spec 1.3a);
    # the models run here, on CPU, in memory. Audio is never written to disk.
    # tts_enabled switches the prompt and UI copy to spoken mode (output_mode).
    tts_enabled: bool = False
    tts_engine: Literal["kokoro", "piper"] = "kokoro"
    tts_model_file: str = "data/voice/kokoro-v1.0.onnx"
    tts_voices_file: str = "data/voice/voices-v1.0.bin"
    tts_voice: str = "af_heart"  # TODO(designer): shortlist 3, PM picks by ear (spec 1.5)
    tts_lang: str = "en-us"
    tts_speed: float = Field(1.0, gt=0.5, le=2.0)
    tts_piper_model: str = "data/voice/piper/en_US-lessac-medium.onnx"
    tts_volume: float = Field(0.8, ge=0, le=1)  # cap: the page's gain never goes above this
    tts_threads: int = Field(8, ge=1, le=64)
    # Spoken respellings, applied to the speech text only (captions keep the real words).
    # Kokoro already says "Ada" as AY-duh; add entries only for words it gets wrong.
    tts_pronunciations: dict[str, str] = Field(default_factory=dict)
    # Faster first audio: a reply's first sentence longer than this many words is spoken in
    # two parts, split at its first comma/dash after 4 words. 0 = off.
    tts_first_part_words: int = Field(9, ge=0)
    stt_enabled: bool = False
    stt_engine: Literal["parakeet", "whisper"] = "parakeet"
    stt_model_dir: str = "data/voice/parakeet-tdt-0.6b-v3"
    stt_quantization: str = "int8"  # "" = full precision
    stt_whisper_model: str = "small.en"  # faster-whisper fallback (uv sync --group whisper)
    stt_threads: int = Field(8, ge=1, le=64)
    stt_vad_file: str = "data/voice/silero_vad.onnx"
    stt_vad_threshold: float = Field(0.5, gt=0, lt=1)
    stt_end_silence_ms: int = Field(700, ge=200, le=3000)  # end of turn (spec 1.3.4)
    stt_no_speech_s: float = Field(6.0, gt=0)  # tapped but said nothing: mic closes
    stt_max_utterance_s: float = Field(15.0, gt=1)
    stt_min_speech_ms: int = Field(200, ge=0)  # shorter blips are noise, not a question
    voice_echo_cancellation: bool = True  # browser getUserMedia constraints (spec 1.3a)
    voice_noise_suppression: bool = True
    voice_auto_gain: bool = True
    # Wake word (M6b, D90-D95). On with `make kiosk-voice`; needs stt_enabled. While Ada is
    # idle and silent the page streams the mic; the detector scores each frame and drops it.
    wake_word_enabled: bool = False
    wake_engine: Literal["livekit", "openwakeword"] = "livekit"
    wake_model_file: str = "wakeword/hey_ada.onnx"  # trained from wakeword/hey_ada.yaml
    # Chosen from `make wake-eval` (false accepts per hour vs miss rate). TODO(PM): confirm.
    wake_threshold: float = Field(0.5, gt=0, lt=1)
    wake_cooldown_s: float = Field(2.0, ge=0, le=30)  # no second trigger this soon after one
    # Audio kept from just before the detection, so "Hey Ada, what is this lab?" in one breath
    # keeps its first words. In memory only; the transcript drops "hey Ada" and anything before.
    wake_preroll_s: float = Field(1.0, ge=0, le=3)
    # Voiced frames this soon after the detection are the tail of "Ada", not the question.
    wake_tail_ms: int = Field(250, ge=0, le=1000)
    # The page waits this long after Ada's audio ends before streaming for the wake word
    # again (room echo); the server drops wake frames for this long after the audio it sent.
    wake_resume_s: float = Field(0.6, ge=0, le=5)
    # Extra spellings STT may give for the name in "hey <name>" (bot_name is always included).
    wake_transcript_names: list[str] = Field(
        default_factory=lambda: ["ada", "aida", "ayda", "aide", "ada's", "eda", "ida", "ader"]
    )

    # Transcripts (M3): text only, one JSONL file per visitor, on this machine only.
    transcripts_enabled: bool = True
    transcripts_dir: str = "data/transcripts"
    transcript_retention_days: int = Field(30, ge=1)

    # Slack updates (M8, SLACK-UPDATES-SPEC). Staff post in one private channel; a separate
    # process (`make slack-bot`) checks each post and writes data/updates/ + an updates
    # index; the kiosk re-reads that index when it changes. Tokens are NOT settings: the bot
    # reads them from slack_env_file only (never logged, never in the repo).
    slack_enabled: bool = False  # off = the bot refuses to start and the kiosk ignores updates
    slack_channel_id: str = ""  # usually from slack_env_file (ADA_SLACK_CHANNEL_ID)
    # Spec 0.1 said private; PM 2026-12-09: the channel stays public, entry is vetted (D89).
    # true = the bot refuses to start unless the channel is private.
    slack_require_private: bool = True
    slack_env_file: str = "~/ada/.env"
    slack_audit_file: str = "data/slack/audit.jsonl"  # local only, 0600
    slack_guard_timeout_s: float = Field(15.0, gt=0)  # staff can wait; visitors can't
    updates_dir: str = "data/updates"  # one Markdown file per live update; never in git
    updates_index_file: str = "data/rag/updates.json"
    update_default_ttl_days: int = Field(30, ge=1)
    update_renew_before_days: int = Field(2, ge=0)  # "react to keep it" prompt
    update_renew_reaction: str = "repeat"  # 🔁
    update_score_boost: float = Field(0.05, ge=0, le=0.5)  # ranking only; never opens the gate
    update_max_chars: int = Field(1500, gt=0)
    update_sweep_s: float = Field(3600.0, gt=0)  # expiry + renew prompts (also at start)

    # Eval judge (M4): offline, local only. Never used for visitor replies. Loaded only
    # after the chat model is unloaded, so the guard is never evicted (D45).
    judge_model: str = "qwen3.8:27b"
    judge_think: bool = False
    judge_num_ctx: int = Field(8192, gt=0)

    target_first_token_s: float = Field(1.5, gt=0)
    target_decode_tok_s: float = Field(10.0, gt=0)

    @field_validator("ollama_url")
    @classmethod
    def _loopback_only(cls, v: str) -> str:
        # Brief section 3: no runtime calls off the machine.
        host = urlparse(v).hostname
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"ollama_url must point at this machine (got host {host!r})")
        return v.rstrip("/")

    @field_validator("admin_host")
    @classmethod
    def _admin_loopback(cls, v: str) -> str:
        if v not in LOOPBACK_HOSTS:
            raise ValueError(f"admin_host must be a loopback address (got {v!r})")
        return v

    @field_validator("chat_model", "guard_model", "embed_model")
    @classmethod
    def _non_empty_tag(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("model tag must not be empty")
        return v

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {v!r}") from exc
        return v

    @model_validator(mode="after")
    def _spoken_with_tts(self) -> Settings:
        # DES54: when Ada speaks, the prompt writes for the ear and the UI uses voice copy.
        if self.tts_enabled and self.output_mode != "spoken":
            self.output_mode = "spoken"
        if self.wake_word_enabled and not self.stt_enabled:  # nothing to wake up into
            self.wake_word_enabled = False
        return self

    def content_path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else REPO_ROOT / p

    @property
    def lab_docs_path(self) -> Path:
        return self.content_path(self.lab_docs_dir)

    @property
    def rag_index_path(self) -> Path:
        """data/rag/<docs dir as a slug>.json, e.g. lab_docs.json, evals_fixtures_lab_docs.json."""
        docs = self.lab_docs_path.resolve()
        try:
            rel = docs.relative_to(REPO_ROOT.resolve()).as_posix()
        except ValueError:  # a folder outside the repo: name + short hash of the full path
            rel = f"{docs.name}-{hashlib.sha1(str(docs).encode()).hexdigest()[:8]}"
        slug = re.sub(r"[^A-Za-z0-9]+", "_", rel).strip("_") or "root"
        return self.content_path(self.rag_index_dir) / f"{slug}.json"

    @property
    def updates_path(self) -> Path:
        return self.content_path(self.updates_dir)

    @property
    def updates_index_path(self) -> Path:
        return self.content_path(self.updates_index_file)

    @property
    def model_tags(self) -> dict[str, str]:
        return {"chat": self.chat_model, "guard": self.guard_model, "embed": self.embed_model}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # env beats init: YAML values are passed as init kwargs by load_settings().
        return (env_settings, init_settings)


def load_settings(path: str | Path | None = None) -> Settings:
    """Load settings from YAML (default: $ADA_CONFIG or repo config.yaml) + env overrides."""
    config_path = Path(path or os.environ.get("ADA_CONFIG") or DEFAULT_CONFIG_PATH)
    data: Any = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{config_path} must contain a YAML mapping")
    return Settings(**data)
