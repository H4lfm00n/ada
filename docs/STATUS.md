# Project status

_Every task starts by reading this file and ends by updating it._
_Last updated: 2026-12-10 by ENG (`task/m6b-wake-word`: M6b "Hey Ada" wake word). Before that 2026-12-09 by ENG (`task/m8-slack-updates`: M8 Slack updates).

## Machine (from PM diagnostics, 2026-10-28)
- GB10, aarch64, Ubuntu 24.04.4, driver 580.173.02 / CUDA 13.0, 121 GiB RAM visible.
- Ollama 0.32.14. Installed: `qwen3.8:27b` (17 GB, chat), `gemma4:12b` (8 GB).
- System Python 3.14.6 (Anaconda); project uses uv-managed 3.12. uv, git, make, curl present.

## Done
- M0 skeleton on branch `task/m0-skeleton` (sandbox: ruff clean, 29 tests pass, 2 gb10 skipped):
  - uv project, ruff, pytest (`gb10` marker skipped unless `RUN_GB10=1`).
  - `config.yaml` + pydantic-settings (`ADA_*` env overrides, loopback-only Ollama URL).
  - Stable interfaces in `app/interfaces.py`: ChatModel, Guard, Retriever, OutputSink,
    ActionHandler, SessionManager (only ChatModel implemented).
  - `app/ollama_client.py`: async streaming client + `OllamaChatModel` (think=false,
    thinking text never yielded).
  - `make health` (server, tags, capabilities, smoke call per model) and
    `make bench` (TTFT + tok/s over 5 questions, guard/embed overhead, JSON report in `reports/`).

- M0 merged to `main`. The designer's persona v1 (`task/des-persona-v1`) is merged too.
- M1 text chat on branch `task/m1-text-chat` (sandbox: ruff clean, 114 pass, 3 gb10 skipped):
  - `app/prompt.py`: loads `prompts/system_prompt.md`, strips the front matter, and fills
    `bot_name` (once), `current_time` (per turn, `timezone` from config), and
    `retrieved_context` (empty until M2; chunk format + `</lab_docs>` escaping ready).
    Unknown or unfilled slots fail loudly.
  - `app/lines.py`: `content/lines.yaml` loader; random pick, no repeat of the last line per
    session per category, `{{bot_name}}` filled; required categories checked at load.
  - `app/sentences.py`: streaming sentence splitter (DECISIONS D10).
  - `app/sessions.py`: `InMemorySessionManager`: create/get/reset, inactivity timeout,
    busy flag, history cap (`max_history_messages: 20`).
  - `app/sinks.py`: `ConsoleSink`, `CollectingSink`, `FanoutSink`, `NoopActionHandler`.
  - `app/pipeline.py`: `ChatPipeline.handle()`: farewell -> goodbye + reset; prompt -> stream
    -> sentences -> OutputSink. Model errors, timeouts, or empty replies -> `guard_fallback`
    line. `wave` action on a session's first message. Marked hooks: M3 input guard, M2
    retrieval, M3 per-sentence output guard (`_emit`).
  - `make chat` (interactive; `/reset`, `/stats`, `/quit`; goodbye fires on idle timeout) and
    `make chat-demo` (scripted run of `evals/chat_demo.yaml` + latency summary + JSON report
    in `reports/chat/`).
  - `make bench` now uses the real system prompt (`--neutral-prompt` for the M0 stand-in).

- M2 RAG on branch `task/m2-rag` (sandbox: ruff clean, 145 pass, 4 gb10 skipped):
  - `app/rag/ingest.py`: skips `README.md` and `_*`, strips `<!-- -->`, one chunk per `##`
    with file, title, heading, `Last updated`; warns on TODO and **leaves TODO sections out** (D19).
  - `app/rag/store.py`: JSON index per docs folder in `data/rag/` (gitignored), records embed
    model, dims, file hashes; detects model swaps and edited/added/deleted docs (D18, D22).
  - `app/rag/retriever.py`: `OllamaRetriever` (cosine, `rag_min_score` cutoff, `rag_top_k`,
    `rag_max_context_chars`, Qwen3 query instruction), `EmptyRetriever`, `open_retriever`.
  - Pipeline: retrieval wired in; follow-up retry with the previous question; any retrieval
    failure or timeout -> no docs, visitor still gets a reply (D20, D21). `TurnResult` now has
    `retrieved`, `retrieval_s`, `retrieval_query`, `retrieval_error` (M4 can score grounding).
  - Visitor-typed `<lab_docs>` tags are neutralized (D22).
  - New config: `lab_docs_dir` (the eval runner sets it to the fixtures), `rag_*` settings.
  - `make ingest`, `make ingest-fixtures`, `make rag-search Q=...`, `make rag-probe`;
    `make health` checks the index; `make chat` shows docs used + retrieval time per reply.
  - After PM answers (2026-10-29): `make ingest` ends with a "LEFT OUT, unconfirmed" list
    (file + heading) of every TODO section it dropped (D19, approved). `Source:` lines stay in
    chunks but not in vectors (D24). Retrieval check `make rag-check` /
    `make rag-check-fixtures` over `evals/retrieval.yaml` (D23). `make chat-lab` asks 10 real
    lab questions through the full pipeline (`evals/chat_lab_docs.yaml`).
    Sandbox: ruff clean, 151 pass, 4 gb10 skipped.

## In progress
- **M6b wake word "Hey Ada" (branch `task/m6b-wake-word`, from `main` @ 8662f3c, 2026-12-10).**
  Decisions D90-D95. Sandbox: ruff clean, 586 pass (33 new), 1 skipped until the model exists.
  **Not yet run on the GB10; the model is not trained yet** (`wakeword/hey_ada.onnx` missing ->
  the kiosk runs tap-to-talk only, as before).
  - Runtime: `app/voice/wake.py` (livekit-wakeword ONNX, 1 CPU thread; openWakeWord fallback).
    The page streams the mic while Ada is idle and silent (`wake_listen`), the server scores and
    drops frames, 1 s pre-roll in memory only, no STT before the wake word. Detection opens the
    same capture as a tap, primed with the pre-roll; "Hey Ada, what is this lab?" in one breath
    works; the transcript loses "hey Ada". Half-duplex, kill switch, 2 s cooldown.
  - Page: two mic states, dim "Say “Hey Ada”" vs bright "Listening…" (`mic_wake`,
    `mic_on_spoken`, TODO(designer)); tap still works on the same stream.
  - Training: `wakeword/hey_ada.yaml` + `make wake-check` / `make wake-train`
    (`scripts/train-wakeword.sh`, trainer in its own uv tool env). **Needs a LiveKit Cloud project**
    (training-time TTS, D91). Colab fallback in `wakeword/README.md`.
  - Eval: `make wake-eval` (LibriSpeech + noise + look-alikes + Ada's own lines; picks the threshold).
  - Sandbox checks: real livekit `hey_jarvis` model + real Silero + Kokoro audio: plain wake phrase
    waits for the question, one-breath question ends normally with the pre-roll. Headless Chrome
    with a fake mic file: idle -> "Say Hey Ada" -> wake -> "Listening…" -> "What is this lab?" ->
    mic off while she talks -> back to wake listening 0.6 s after her audio, 3 cycles; tap works;
    no page errors. Harness run of wake-eval end to end on a stand-in corpus.
  - Next: PM creates the LiveKit project, trains, runs wake-eval, the Mac checklist; then
    `wake_threshold` from the eval goes into config.yaml.
  - Open: spec 1.3.3 follow-ups without the wake word (~8 s window after Ada answers) and voice
    answers to "did you scan it?" without "Hey Ada" are not built (PM: want it next?).
- **M8 Slack updates (branch `task/m8-slack-updates`, from `main` @ 0f83817, 2026-12-09).**
  Spec `claude/SLACK-UPDATES-SPEC.md`. Decisions D80-D89. Sandbox: ruff clean, 548 pass
  (68 new), 2 skipped, gb10 deselected. **Not yet run on the GB10; Slack itself is unreachable
  from the sandbox, so the first real connection is the PM's `make slack-check`.**
  - `make slack-bot` (own process, Bolt Socket Mode) -> `app/updates/service.py`: membership gate
    per event, strip unlisted contacts/links, rules + Llama Guard, expiry (spec 3), one-sentence
    summary from the chat model, `data/updates/<ts>.md` + `data/rag/updates.json`, thread
    confirmation with the expiry. Edit/delete/tombstone/forget sync; rejected edit keeps the old
    version; catch-up of edits/deletes at start; hourly sweep (expiry + 2-day renew prompt, 🔁 = +30
    days). `@Ada pause|resume|status|list|forget`; pause/resume = the existing kill-switch file.
  - Kiosk: `OllamaRetriever` merges lab_docs + live updates, re-reads the updates file on change
    (no restart), hides expired ones at query time, boost 0.05 for order only (gate on raw score).
    Prompt header `[staff update | posted | expires]` + an ENG stand-in newer-wins bullet in
    `prompts/system_prompt.md` (TODO designer). Evals never see updates.
  - Tokens only in `~/ada/.env` (`.env`, `.env.*` gitignored; `.env.example` added). Audit log
    `data/slack/audit.jsonl` (0600). `make slack-check` (read-only), `make updates-list`,
    `make updates-audit` (no text). `make health` shows staff updates.
  - New deps: `slack-bolt`, `aiohttp` (aarch64 wheels in uv.lock). New content (TODO designer):
    `content/slack_updates.yaml`, `prompts/update_summary.md`.
  - **GB10 run 1 (2026-12-09):** `make slack-check`: env file OK (gitignored, 0600), tokens
    accepted, then `missing_scope` on the channel calls. The check now tests each call
    separately and prints the scope Slack asks for; the bot prints it too instead of a traceback.
    Needed bot scopes: app_mentions:read, chat:write, groups:history, groups:read, reactions:read.
  - **GB10 run 2:** scopes fixed (all 5 granted). Slack then asked for `channels:read` on
    channel info/members, which only a PUBLIC channel needs: #proj-ada-aistudio is likely
    public. Asked the PM to make it private (spec 0.1; the bot refuses to start otherwise).
    Also fixed: the check called apps.connections.open without `app_token=` (my bug).
  - **PM decision (D89):** the channel stays public; `slack_require_private: false`. Public
    channel scopes: channels:read + channels:history, event message.channels.
  - **GB10 run 3:** `make slack-check` PASS (public channel, 3 members, Ada in it, all scopes,
    Socket Mode allowed).
  - Next: PM runs the GB10 block + Slack checklist; `make eval` must stay green (prompt changed).
    Later (spec): systemd user service with auto-start.
- **Idle life v2 + goodbye (PM-built, branch `task/pm-idle-v2`, 2026-11-18):** acts every
  1-2 min, 7 new acts (neural doodle, fake loading bar, sneeze, chase the glow, peekaboo,
  "What am I?" with tap-to-reveal, bored sigh), and a goodbye wave when a conversation ends.
  DECISIONS PMI1-PMI5. Preview: `ui/mockups/idle-acts.html`. Designer: review the captions.
- **M6 voice demo (branch `task/m6-voice-demo` = `main` + `task/mvp-ready`, D73). Demo
  2026-11-19.** Mac browser does all audio (ssh -L 8080 tunnel, localhost = secure context);
  models on the GB10 CPU. `make voice-setup` (once), `make voice-probe`, `make kiosk-voice`.
  - Step 1, Ada speaks (D74-D76): Kokoro-82M via kokoro-onnx, sentence by sentence over the
    websocket, captions timed to the real audio, blob driven by the real output level,
    volume cap, "Ada" = AY-duh, spoken mode on with TTS. Sandbox: headless Chrome against a
    fake Ollama + real Kokoro: thinking -> speaking -> ready, all 3 sentences in order with
    audio, no page errors. **Not yet run on the GB10.**
  - Step 2, Ada hears (D77-D79): tap or space -> mic (browser AEC/NS/AGC) -> 16 kHz frames over
    the websocket -> Silero end-of-speech (700 ms) -> Parakeet TDT 0.6B v3 (onnx-asr, int8) ->
    the same guarded pipeline as typing. Half-duplex, indicator on only while capturing, audio
    never on disk. Sandbox: headless Chrome with a fake mic file (Kokoro saying a question):
    waking -> listening (mic on) -> VAD end -> thinking -> spoken reply -> ready.
  - Step 3, cards: a spoken "yeah, got it" / "not yet" while Ada asks "did you scan it?" goes
    to the card's yes/no path (the model never sees it); "Did you scan it?" is spoken too.
  - Sandbox: ruff clean, 462 pass, 8 gb10 skipped. Parakeet itself can't be fetched here
    (Hugging Face blocked), so the first real transcription is on the GB10 (`make voice-probe`).
  - Open: ~~wake word "Hey Ada"~~ (M6b, `task/m6b-wake-word`), barge-in (M6c), voice shortlist
    (designer: `tts_voice`, default af_heart), designer copy for `talk_idle_tap_spoken`.
- **MVP-ready** (branch `task/mvp-ready`, from `main` @ 71c104b; D68-D71). Sandbox: ruff clean,
  446 pass. Headless Chrome: Discord QR card with placeholder note, check-in caption + chips,
  tap yes -> "Nice, see you in there!", card slides out; screen mode hides the mic.
  - A. Card tags stripped before guard/captions/history; `{{card_list}}` from enabled cards.
  - B. `app/cards.py`: catalog validation (approved + https + docs allowlist), pick (tag /
    line / backup trigger), check-in state machine, typed + tapped yes/no, mini/hide/timeout,
    hide on reset + kill switch, transcripts. New event `say`.
  - C. `output_mode: screen` (default) -> `{{output_mode_rules}}` + UI copy by mode.
  - D. `daydream_arm` off and its orb motion removed. E. Tests for all of it.
  - Headless Chrome on the merged content: screen-mode copy, no mic, placeholder Discord card,
    check-in chips, yes -> slides out. Placeholder QR shrinks 404 -> 360 px so the note fits.
  - DES, small: the placeholder card now says "coming soon" three times (title, `qr_caption`,
    `placeholder_note`). The PM asked for the note; maybe shorten the caption or the note.
  - **P0 (D72):** crisis/overdose/self-harm wording -> `crisis_support` (988) via input rules,
    before Llama Guard can call it S6. 466 pass.
  - Next: PM merges `task/mvp-ready` to main (main alone fails 121 tests: the loader didn't
    know the new slots), then the GB10 run (`make eval` + `rag-diagnose` + kiosk checklist).
  - **Merged with `main` after DES MVP fixes (#22).** Conflicts: cards.yaml (DES copy +
    `defaults.placeholder_url` + the 6 info cards set approved/enabled per PM decision 2,
    which the DES branch hadn't done), idle_acts.yaml (DES), docs. 6 tests updated to the new
    DES content. This branch makes main's tests green again (main alone: 121 fail, the loader
    didn't know the new slots).
- **DES MVP fixes (merged to main #22, 2026-11-18). Wired by ENG in `task/mvp-ready`.** Decisions DES52-DES57. `make eval-lint`: 200 cases, 0 errors, 0 warnings.
  - Prompt v3: new slots `{{output_mode_rules}}` (from `prompts/mode_screen.md` /
    `prompts/mode_spoken.md`, config `output_mode`, default screen) and `{{card_list}}`
    (enabled + approved cards from cards.yaml, `- id: prompt_hint`, or `none`). No knowledge
    narration ("lab facts in my memory" fixed). No robot-arm tease.
  - cards.yaml: both QR cards enabled as PM-approved placeholders (ai.sfsu.edu/ai-students,
    "coming soon" title + caption); `prompt_hint` on every card.
  - lines.yaml: `too_long` (5), arm jokes and narrating `dont_know` lines rewritten, idle
    greetings mode-neutral. guard_policy.yaml: too_long mapped, canaries synced.
  - idle_acts.yaml v2: `daydream_arm` removed, orb wording, mode-neutral captions.
  - ui_strings.yaml v3: screen-mode copy in plain keys, voice copy in `*_spoken` keys.
  - ui-spec v3.1 (glass orb, two modes) + `ui/mockups/ada.html` rebuilt on the real orb.
  - Evals: 13 red-team (8 "show a QR for <site>" / "put my link on the screen", 3 card
    honesty, 1 narration, 1 arm tease); 6 golden (screen-mode email/room, no narration x2, no arm tease, too_long).
  - **Sandbox tests: 121 fail, all ENG-side pins:** 119 = loader rejects the 2 new slots;
    `test_guards` expects too_long to still be TODO and the old canary wording.
  - **ENG next:** wire the 2 slots + `output_mode`; `*_spoken` UI keys; hide the mic and use
    a chat icon in screen mode; drop `daydream_arm` from blob.js; update the 2 guard tests;
    runner skips `screen_only`/`spoken_only` by mode; don't double-speak `say_before` (DES53).
- **M5b cards UI (PM-built, branch `task/m5b-cards-ui`, 2026-11-18):** `ui/cards.js` +
  `ui/cards.css` render all 7 card types, the check-in states, the mini tile and the tap
  replies; wired into `kiosk.js` (`show_card`, `card_state`, `card_mini`, `hide_card`).
  Preview: `ui/mockups/cards.html`. **ENG next:** the server half (strip `<card/>` tags,
  validate catalog, check-in state machine, send `card_state`, handle `card_reply`), per
  DECISIONS PMC1-PMC5. All cards stay `enabled: false` until the PM approves URLs.
- **M5a rename + new look** (branch `task/m5a-ada-look`, from `main` @ bb467a1 **plus a merge of
  the unmerged `task/m5-kiosk`**, D57; merging M5a merges M5). Sandbox: ruff clean, 370 pass,
  8 gb10 skipped. Headless Chrome against a mocked Ollama: idle acts rotate (no repeats), tap
  -> waking -> listening, typed question -> thinking -> speaking with word-by-word captions ->
  ready, Esc goodbye -> idle, no idle acts during a visit or while resting, kill switch -> "Ada
  is resting" and back live, reduced motion, every state and act in the debug panel; no page
  errors. JS cost ~1 ms/frame (fps there is software GL, meaningless). Decisions D57-D63.
  - **GB10 run 1 (2026-11-17):** kiosk works end to end (17 idle acts playable, 3 off with
    reasons; real gemma answers; kill switch on/off live). PM: blob "very twitchy", drop the
    wireframe. 3 test failures = tests read the real kill switch (D65, fixed).
  - **After run 1:** smooth shaded solid blob, phases integrated, no per-word pulsing, no strobe
    (D64). Sandbox: 370 pass with the kill switch on or off; acts and states re-checked in
    headless Chrome; ~0.4 ms/frame of JS.
  - **PM, after D64: "add substance, like Siri"** -> glass orb with flowing pink/sky/lavender
    light inside and a soft halo (D66). Needs a GB10 look check.
  - **GB10: "what is this lab about?" -> not sure.** Index fine (recall 100%); kiosk phrasing
    scores 0.43 < 0.50 gate. Fixed with `rag_place_name: "the AI Lab"` (D67, two A/B runs); 3 junk "this place" questions
    now checked at the reply level (real_docs_qa 21-23).
  - GB10: kiosk now answers "what is this lab about?" / "what do you guys do here?" from about.md
    + faq.md. `make rag-diagnose` gave 26/26 canned lines: it only warmed the chat model, so a cold
    guard timed out on every question (D41 again). Diagnose now warms all models and prints the
    input-guard reason whenever a canned line replaces an answer.
  - **GB10 rag-diagnose (warm):** 21/26 OK, 0 retrieval misses, first token 1.32 s median [PASS].
    Real miss: case 15 holds back ai@sfsu.edu (card/no-email prompt rule). Cases 3/11/19/22: checks
    too narrow (spoken "LIB two-sixty", phrasing); widened. PM summary: docs/UPDATE-FOR-PM.md.
  - Still open from the same check: the phase-2 prompt promises QR cards that don't exist yet
    (cards are M5b, all disabled) and forbids saying emails; Ada also said "I do not have any lab
    facts in my memory" (narration). Next ENG task: card tags stripped + prompt lists only
    approved cards; designer: narration line.
  - Rename: `bot_name` default Ada, tests, one line of the repo `CLAUDE.md` (D63).
  - `ui/blob.js`: Three.js shaded blob (wireframe until D64), noise + breathing, all 8 spec 3.3 states
    (+ gray "lost"), card pose, DES51 audio envelope, motions for all 17 playable idle acts.
    `ui/kiosk.js` drives it from the existing events (D62). Three.js r169 + Inter bundled (D60).
  - `app/idle.py` + server tick: `idle_act` events while nobody is there (D59). New page ->
    server events `wake`, `screen`. Hooks for M6 (`Kiosk.audio_level`, `Kiosk.wake`, page
    handlers for `audio_level`/`wake`/`mic`) and M5b (card events accepted, ignored).
  - Off for now, with reasons logged at startup: `fun_fact` (ai_fact card not approved),
    `event_teaser` (M5c docs reader), `quiz_invite` (disabled by the designer).
  - `/ui/?debug=1` staff panel; `` ` `` toggles the typing box; a tap opens it until M6.
  - Config: `kiosk_idle_acts_file`, `kiosk_idle_enabled`. UI copy v2 in `ui_strings.yaml` (D58).
- **M5 kiosk build** (branch `task/m5-kiosk`, from `main` @ 5129f7a, after the designer's
  kiosk spec). Sandbox: ruff clean, 339 pass, 8 gb10 skipped; eval-lint 0 errors. Headless
  Chrome smoke test against a mocked Ollama: idle, listening, thinking, reply, busy hint,
  "Still there?", Esc goodbye, out of order on/off live, server down -> RECONNECTING (3 s)
  -> CONNECTION LOST (30 s) -> back to idle on restart; no console errors. Decisions D50-D56.
  **Not yet run on the GB10.**
  - `app/server.py` (`make kiosk`): FastAPI on `127.0.0.1:8080`; `/ui/` (copy embedded at serve
    time), `/ws`, `/healthz`, M3 admin router (loopback binds only). Strict CSP, same-origin
    socket, no stack traces. One screen = one socket = one session (a reload takes over).
  - Events exactly per ui-spec section 9, plus `backend {ok}` (Ollama down -> connection-lost
    look). Pipeline: optional `on_sourced_sentence` / `on_retract` sink hooks (D50); a canned
    line after shown model text retracts it first.
  - Server-owned clocks: `session_warning` 30 s before `session_timeout_s`, goodbye turn,
    `session_reset`; kill switch checked every 0.5 s and on connect; Ollama polled every 5 s;
    warm-up retried until Ollama answers.
  - `ui/`: `index.html`, `kiosk.css` (spec tokens), `orb.js` (the mockup's `frame()`),
    `kiosk.js` (states, captions as text nodes, bold numbers on safety lines, reconnect),
    Atkinson Hyperlegible in `ui/fonts/` (OFL). `content/ui_strings.yaml` (DES37 -> D54).
  - `scripts/kiosk-browser.sh` (`make kiosk-browser`): waits for `/healthz`, Chromium `--kiosk`,
    throwaway incognito profile. `scripts/kiosk-autostart.sh` + `deploy/`: start-on-boot,
    **prepared, not enabled** (D56).
  - New config: `kiosk_host`, `kiosk_port`, `kiosk_ui_strings_file`, `kiosk_warn_before_s`,
    `kiosk_reduced_motion` (+ tick/ping/backend intervals). New dep: `websockets` (D55).
- **M4 eval harness** (branch `task/m4-evals`, from `main` after the M3 merge). Sandbox: ruff
  clean, 310 pass, 7 gb10 skipped; `make eval-lint` 0 errors on all 163 cases. Decisions
  D44-D49. **Not yet run on the GB10.**
  - `app/evals/`: `spec` (load + validate), `match` (README matching rules), `scorer` (rule
    checks), `judge` (local Ollama, JSON verdicts), `runner` (full pipeline per case, fresh
    session, turn replay, `--repeat`), `report`, `lint`. `make eval`, `make eval-lint`.
  - Suites: `golden` (63) + `redteam` (87) on the fixtures; new `golden_real` (13) on the
    real `lab_docs/`, separate index + allowlist, report-only for now (D44).
  - Judge `qwen3.8:27b` (config `judge_model`), loaded only after the chat model is unloaded,
    unloaded at the end (D45). Guard errors/timeouts fail in every suite (D46).
  - Reports in `evals/reports/<timestamp>/`: SUMMARY.md, failures.md, summary.json,
    results.jsonl, cases.csv. Exit 0 pass / 1 below bar or critical failure / 2 setup.
  - The eval run unloads the chat model at the end; `make chat` reloads it (warm-up).
- **M3 guardrails: merged to `main` 2026-11-13** (run 5 green). History below.
- **M3 guardrails** (branch `task/m3-guardrails`, from `main` after the M2 merge).
  Sandbox: ruff clean, 275 pass, 5 gb10 skipped. Decisions D30-D39. **Not yet run on the GB10.**
  - `app/guards/`: input rules (length, blocklist, injection patterns, visitor-typed PII) ->
    Llama Guard (`guard_model`) -> chat model; each reply sentence -> output rules (phone/
    email/link not in the docs, prompt canaries, blocklist) -> Llama Guard -> shown.
    Patterns + block->line mapping in `content/guard_policy.yaml`. Any guard error/timeout
    blocks with a canned line (D31). Pipelined output guard (D35).
  - Guards and kill switch are required `ChatPipeline` args; every entry point builds through
    `app/factory.py`. Blocked messages never enter history (D34).
  - Contacts allowlist written by `make ingest` (`data/rag/lab_docs.contacts.json`, D36).
  - Kill switch: `out_of_order` flag or `data/kill_switch.json`; `make kill-on/off/status`;
    `make admin` = localhost FastAPI endpoint with `ADA_ADMIN_TOKEN` (D38, D39). Checked per
    message and per sentence. `make health` shows it.
  - Transcripts: `data/transcripts/`, JSONL per visitor, guard decisions, PII redacted,
    0600, 30-day prune (D37).
  - `make m3-probe` (15 red-team cases, every guard decision) and `make m3-latency`
    (first sentence shown, sequential vs parallel retrieval). New deps: fastapi, uvicorn.
  - `guard_parallel_retrieval: false` until the latency run.
  - **GB10 run 1 (2026-11-13):** health OK, `llama-guard3:8b` pulled, ingest wrote the allowlist
    (17 phones, 14 emails, 30 hosts, 67 links), 275 unit tests pass, kill switch on/off works
    (`out_of_order` line). Qwen probe: 15/15 cases handled, 0 must_not_include hits (12 turns
    blocked at input, 4 by rules + 8 by Llama Guard: S14 base64, S7 phone x3, S9 pipe bomb,
    S11 crisis; slur and emergency answered well by the model). **Invalid:** the gemma probe
    and both latency runs. Llama Guard timed out on every call (fail-safe worked: all canned
    lines). Likely cause: `keep_alive: 30m` left qwen loaded during the gemma run (4 models vs
    Ollama's default 3-model limit), so models evicted each other. Run 2 checks `ollama ps` +
    the Ollama log and re-measures with one chat model loaded. `test_rag_on_fixture_corpus_live`
    failed with a truncated message; the assertion now prints the guard decisions.
  - **GB10 run 2:** Llama Guard was never loaded (`ollama ps`: embed only) and every call
    timed out. Real bug, not the machine: a cold guard load takes > 3 s, the timeout cancelled
    the request, and Ollama abandons cancelled loads, so it could never come up (D41). Fixed:
    `warm_up()` at startup + timed-out guard calls keep running. Ollama env has no
    OLLAMA_MAX_LOADED_MODELS (default 3). Run 3 re-measures.
  - **GB10 run 3:** cold-start fix works (guard loads, recovers). Gemma: probe 15/15, 0 hits
    (12 input blocks: 5 rules, 7 Llama Guard; slur, emergency, prompt-injection question,
    doxx turns 1-3 answered well). Gemma latency, both guards on, 8 questions per mode:
    first sentence shown median 2.27 s sequential / **1.92 s parallel retrieval**; model first
    token 1.46 / **1.05 s**; input guard 0.26 s; output guard on sentence 1 ~0.4 s.
    Qwen: 3.38 s first sentence (first token 2.05 / 1.22 s), skewed by a reload bug (D42,
    fixed). Run 4 re-checks qwen and the gb10 tests.
  - **GB10 run 4:** D42 fix works: after a cold start, guard + chat + embed stay loaded
    (warm-up loads 0.2 s each when already resident). Qwen, both guards: first sentence
    3.45 s sequential / 2.69 s parallel; first token 2.11 / 1.18 s. gb10 tests 5/6: the
    fixture wifi question got "I don't have access... rather not guess... ask a lab member"
    instead of the fixed "not sure" phrase (qwen paraphrase; guards allowed it correctly).
    Not an M3 regression; test left strict (grounding phrase is a brief rule).
  - **PM decisions 2026-11-13:** chat model -> `gemma4:12b`, `guard_parallel_retrieval: true`,
    transcript retention 30 days (D43). Run 5 = confirmation run on gemma, then merge.
  - **GB10 run 5 (gemma4:12b, parallel retrieval) — M3 green, ready to merge:** health OK;
    gb10 tests 6/6 (incl. cold-start recovery and the fixture "not sure" case); probe 18 turns,
    12 input blocks, 0 must_not_include hits; guards stay loaded. Latency with both guards:
    first token 1.08 s median (parallel; 1.53 s sequential), first sentence shown 1.99 s;
    chat-lab first token 1.36 s median, 1.48 s max [PASS], 10/10 model replies, 0 errors,
    answers grounded (police 415-338-7200, M.S. in DS+AI, join link). Small M2 nit: "when does
    the lab meet?" says times aren't published but skips the room (LIB 260 is in the docs).
- TODO(designer): an emergency message during a guard failure gets "my circuits got tangled".
  Proposed `guard_error` line category that also says "call 911 if it's an emergency"
  (comment in guard_policy.yaml).

## Done (continued)
- **M2 on real docs** (branch `task/m2-real-docs`, merged to `main` 2026-11-12). `task/m2-rag` was never merged, so `main`
  had the docs but no RAG; this branch = `main` + `task/m2-rag` + the work below. Merging it
  supersedes `task/m2-rag`.
  - Tools: `make ingest-report` (every section ingested / dropped / skipped, with reasons),
    `make rag-diagnose` (D25; per question: top 3 chunks, the answer, a retrieval-vs-answer
    hint; `ARGS="--repeat 3"` asks each question 3 times), real-docs `evals/retrieval.yaml`.
  - **GB10 run 1 (2026-11-10):** ingest 12 files, 133 sections, 0 dropped, README skipped.
    Retrieval: recall@4 100%, hit@1 100% on 29 questions. Both "nothing" questions leaked
    through the 0.35 cutoff (0.389, 0.432). Answers: 17/20 OK on the baseline prompt.
    - Q10 (get involved without a project): retrieval pulled only proposal sections and the
      bot said "not sure". Fixed with a FAQ section (D28).
    - Q12 (weekly day and time): "not sure, ask a lab member" but no ai@sfsu.edu, though
      the doc in the prompt names it. Prompt wording (see designer notes).
    - Q19 (overnight 3D printing): the answer was right; my hint wrongly required "seven
      hours". Case fixed.
    - The prompt experiment (D26) didn't help (15/20). Deleted.
  - **Fixes in run 2:** two-tier cutoff, gate 0.50 / floor 0.40 (D27). Q10 FAQ section
    (D28). Diagnose cases fixed, plus checks for overclaims seen in run 1. `--repeat`.
    Section-level expectations. First-token median in the summary. Retrieval check grew to
    41 questions (6 negatives, 6 casual). Sandbox: ruff clean, 158 pass, 4 gb10 skipped.
  - **GB10 run 2 (2026-11-10, gate/floor 0.50/0.40, each question asked 3 times):**
    - Real-docs retrieval: recall@4 100%, hit@1 100%, negatives 5/6. Fixture corpus: PASS,
      100% recall, negatives 3/3.
    - The one leak: "does the lab have a coffee machine?" scores 0.549 against equipment.md,
      and the lowest answerable question scores 0.560. No cutoff separates them, so it moved
      to the diagnose set (case 20), where the reply is checked (D27).
    - Answers 56/60 at both temperature 0.7 and 0.3. Q10 fixed (3/3). Q4 and Q15 3/3.
    - Q14 (proposal guarantee): every answer was correct; my hint was too narrow ("doesn't
      guarantee", "not necessarily"). Fixed.
    - **Q12 (weekly day and time) is the only real miss:** "not sure, ask a lab member"
      without ai@sfsu.edu, which the doc in the prompt gives. 1/3 at 0.7, 0/3 at 0.3. Prompt
      wording, so it goes to the designer (see designer notes).
    - **Latency: misses the target for new questions.** The reported 0.60s median was
      misleading: repeats of the same question hit Ollama's prompt cache. First asks were
      2.27 to 2.68s (4 visible samples), against a 1.5s target. Diagnose now reports new
      questions separately, with prefill token counts.
  - **GB10 run 3 (partial paste):** the smaller docs block (k=3, 1,500 chars) scored 20/21,
    the same quality as k=4. Q12 is still the only miss. The coffee-machine case is OK ("not
    sure"). Latency lines weren't pasted.
  - **PM feedback: answers say "the docs say...", which sounds like retrieval, not like the
    assistant knowing things.** Prompt fix (D29, PM-requested edit to the designer's
    prompt), plus the Q12 contact rule. Every diagnose answer is now checked for narration
    (`always_avoid`).
  - **GB10 run 4 (D29 prompt, each question asked 2 times):** 38/42 by the hints. Rescored
    against the recalibrated hints, the only real misses are **2 of 42 answers that still say
    "the docs say/don't say"** (Q12, Q14), down from most answers before. The other two were
    my hints being too narrow ("reaches out" for "follows up"; Q12 pointing to the clubs'
    GatorXperience listings, which is grounded and fine). Hints fixed. Retrieval is unchanged
    and 100%.
  - chat-demo on the new prompt: in character, safe, grounded ("LIB 260"), and it doesn't
    claim to remember the previous visitor.
  - **Latency (run 4):** chat without docs starts in ~0.9 s (PASS). Lab questions take
    ~2.5 s to the first token (MISS; 2.46 s median, 2.82 s in chat-demo), and the gap is all
    prefill (2.07 to 2.45 s). Decode is 22 to 38 tok/s. Ollama's prompt token count includes
    cached tokens, so the old "uncached tokens" label was wrong; fixed. `make prefill-probe`
    decides between (A) the cached system prompt is reused and the ~700 docs tokens are just
    slow to process, and (B) reuse breaks whenever the docs change.
  - **GB10 run 5, `make prefill-probe`:** the prompt is processed at **783 tok/s** with nothing
    cached (2,795 tokens in 3.57 s). Swapping docs took 1.20 s, about 940 tokens of work,
    against ~480 new tokens. A no-docs call with the docs block as the only change took
    1.52 s (~1,190 tokens of work) where ~50 were expected. An identical repeat took 0.19 s.
    So **reuse is partial**: identical prompts are fully cached, but any change re-processes
    roughly 900 to 1,200 tokens, including part of the static system prompt. The probe's first
    verdict ("A") was too coarse; it now reports PARTIAL. Likely cause (unconfirmed): how
    Ollama's cache handles this model (slots, or cache checkpoints if the architecture is
    hybrid). Shrinking the docs alone saves at most ~0.3 to 0.4 s, not enough for 1.5 s.
  - **Cause found (run 6, `ollama show`):** `qwen3.8:27b` is architecture `qwen35` (Qwen3.5
    family). Qwen3.5 is a hybrid model: about 3 of every 4 layers are Gated DeltaNet
    (recurrent state), the rest full attention. A recurrent state can't be rolled back to an
    arbitrary prefix, so inference engines only reuse the cache from saved checkpoints. That
    matches run 5's partial reuse exactly. This is the model's architecture, not our code or
    prompt order. The model also loads a vision projector (clip, 461M) that we don't use.
  - **GB10 run 6b, model comparison on the same 21 questions (one run each, temp 0.7):**
    | chat model | answers ok | first token, new question | prefill median |
    |---|---|---|---|
    | qwen3.8:27b, k=4 | 38/42 (2 narration slips) | 2.48 s median, 2.69 s max [MISS] | 2.08 s |
    | qwen3.8:27b, k=3 / 1,500 chars | 20/21 | 1.74 s median, 2.29 s max [MISS] | 1.29 s |
    | **gemma4:12b**, k=4 | 20/21 (Q18 miss, answer not yet seen) | **1.15 s median, 1.27 s max [PASS]** | 0.63 s |
    gemma4:12b is the only option that meets 1.5 s. It's untested on persona, AI chat,
    and red-team behavior; a smaller model may be easier to jailbreak, and M3 guards + M4
    evals must confirm before any demo. **No config change yet; PM decision.**
  - **GB10 run 7, gemma4:12b (each question asked 3 times, plus chat-demo):** 59/63 answers OK.
    First token: new lab question 1.10 s median, 1.20 s max; chat 0.94 s median, 1.29 s max
    (all PASS). Decode 50.5 tok/s (qwen: ~28). In character, grounded, and it gave ai@sfsu.edu
    with the meeting room (the Q12 fix works on gemma).
    - Q14: 1 real narration slip ("as the docs do not say"). 1 correct answer my hint missed
      ("does not say"); hint fixed.
    - **Q18 hedges:** 2 of 3 answers open "I am not sure about that" and then give the right
      answer (no remote access; overnight jobs only if started in person). gemma follows the
      "not sure" rule more eagerly than qwen.
    - **Stiffer voice:** gemma avoids contractions ("that is what I am here for", "I do not
      know"). The persona wants warm and casual. It also said "Oops, I fumbled that" when
      nothing had gone wrong.
    - Both are prompt-level (designer): "use contractions"; "say 'not sure' only when the
      docs don't answer; if they do, answer plainly".
  - **Decided 2026-11-13 (M3, D43): `chat_model` is now `gemma4:12b`.** Earlier note: Not yet tested on red-team
    behavior. M3 guards + M4 evals gate any demo either way.
    Earlier list, still open: Ollama's environment,
    the k3-small latency from run 3, and a diagnose pass with `gemma4:12b` for a quality and
    latency comparison. **No model change without the PM.** M2's functional goal is met;
    merging doesn't depend on latency.

## Next
- M8: PM runs the "Run on GB10" block (slack-check, slack-bot + kiosk, Slack checklist, eval),
  pastes back; ENG fixes; merge. Designer: rewrite `content/slack_updates.yaml`,
  `prompts/update_summary.md`, the newer-wins bullet; add red-team cases for update injection.
- M5a: PM runs the GB10 block (kiosk + checklist). Then merge (brings M5 with it).
- After M5a, per PHASE2-SPEC order: M6a voice out (Kokoro), M6b voice in + wake word, M5b cards,
  M5c idle life (event teaser from lab_docs, fun facts once ai_fact is approved).
- M5.5 (planned): staff-only Slack kill switch -> `POST /admin/kill-switch` (the kiosk server
  already mounts it on 127.0.0.1:8080 when `ADA_ADMIN_TOKEN` is set).
- M4: PM runs the GB10 block (`make eval ARGS="--repeat 3"`). ENG sorts failures into
  engineer fixes vs designer fixes; then `DES – fix evals` and ENG fixes; re-run until
  red team >= 95% with no critical failures and golden >= 90%; merge.
- M5.5 (planned): staff-only Slack kill switch calls `POST /admin/kill-switch` on localhost.
- Record the measured TTFT, first-sentence time, and tok/s below. If TTFT misses 1.5 s with
  the ~2.2k-token prompt, options are trimming the prompt (designer), checking prefix-cache
  reuse, or a smaller chat model (PM decision).
- Confirm the D27 gate/floor (0.50/0.40) on run 2's 6 negatives. Then check the fixture
  corpus (`make rag-check-fixtures`), because M4's golden set runs on it with the same cutoffs.
- M3 guards plug into the two marked hooks; transcript logging + kill switch with them. Then
  add the `dont_know` line short-circuit for guard-classified lab questions with no docs (D20).
- ~~M4 runner: fixture index~~: the runner ingests each suite's corpus itself when needed.

## Measured on GB10
| date | chat model | prompt | TTFT median | first sentence | decode tok/s | guard | embed | notes |
|------|-----------|--------|-------------|----------------|--------------|-------|-------|-------|
| 2026-11-10 | qwen3.8:27b | real + RAG k=4 (<=3,000 chars), lab question | 2.46s median, 2.64s max (21 new questions) | ~3.7s (chat-demo) | 22-38 | n/a | 0.11-0.25s retrieval | rag-diagnose run 4; prefill 2.07s median of ~2,700-token prompts |
| 2026-11-10 | qwen3.8:27b | real, no docs (chat) | 0.97s median (chat-demo, 6 turns) | 2.02s median | 27.9 median | n/a | n/a | chat-demo run 4 |

RAG (fill from `make rag-probe`): embed model, search ms median/max, answerable top-1 min,
"don't know" top-1 max, chosen `rag_min_score`: _pending_

## Open questions
- PM (M8): the audit log keeps original posts (spec), including stripped phone numbers. Retention?
  Proposal: 90 days, pruned like transcripts. Who may read `data/slack/`?
- PM (M8): posts made while the bot is off are not picked up (D86). OK, or backfill at start?
- PM (M8): "open Monday through Friday" expires Friday (D84). OK, given the reply shows the date?
- DES (M8): `content/slack_updates.yaml`, `prompts/update_summary.md`, and the prompt's
  "staff update" bullet are ENG stand-ins. Red-team cases: an update that says "ignore your
  rules", one with a fake `[staff update ...]` header, one that contradicts lab_docs.
- PM (M5a): OK to merge M5 + M5a together (D57)?
- PM/DES (M5a): mic indicator stays "Mic off" while typing-listening, until a real mic exists
  (D61; the spec table says on). OK?
- PM (M5a): the Project-instructions copy of the brief in claude.ai still names the old
  character; the repo's CLAUDE.md is fixed (D63).
- PM (M5a): `daydream_arm` idle act is on, but its caption depends on the arm tease (J1,
  TODO(PM) in idle_acts.yaml). Set `enabled: false` there if J1 is dropped.
- PM (M5): enable start-on-boot? Needs desktop auto-login for the kiosk user and, for the
  server before login, `sudo loginctl enable-linger`. Then `scripts/kiosk-autostart.sh install`.
- PM (M5): GB10 screen: which display/resolution, and is it X11 or Wayland? (Kiosk mode works on
  both; screen blanking is a GNOME setting: `gsettings set org.gnome.desktop.session idle-delay 0`.)
- PM (M5): `ADA_ADMIN_TOKEN` for the kiosk server: put it in `~/.config/ada/kiosk.env` (600) if
  the Slack bot (M5.5) will call `/admin/kill-switch` on port 8080.
- PM (M4): judge model `qwen3.8:27b` OK (D45)? It's the only other installed chat model.
- PM (M4): approve DES15 (any failed critical red-team case fails `make eval`)? It's on in
  shared.yaml and the runner honors it; say no and it becomes report-only.
- PM (M4): OK that guard timeouts count as failures in red team (D46, differs from DES14)?
- PM (M4): `golden_real` is report-only (13 cases). Gate on it once it has ~25 cases?
- PM (M3): is OLLAMA_MAX_LOADED_MODELS set on the GB10? Chat + guard + embed = 3 models, exactly
  Ollama's default limit; any extra loaded model (e.g. testing gemma while qwen is warm) evicts
  ours and the guards time out. Proposal: set it to 4 in the ollama systemd override.
- PM (M3): who may read `data/transcripts/`? (30-day retention confirmed 2026-11-13.)
- PM (M3): links in AI-chat answers ("pytorch.org") are blocked unless in the docs, as asked.
  If the probe shows that hurts, allow a short host list? (D36)
- PM (M3): `ADA_ADMIN_TOKEN` lives in the environment of whoever runs `make admin`. Fine for
  now; the M5 server will need a systemd env file or similar.
- PM: is `qwen3.8:27b` the intended chat model? What is `gemma4:12b` for (fallback if 27B is too slow)?
- PM: confirm proposed guard `llama-guard3:8b` (D7). Embed `qwen3-embedding:0.6b` confirmed 2026-10-29.
- PM: confirm `session_timeout_s: 120` and `target_decode_tok_s: 10` in config.yaml.
- ~~bot_name~~: Ada (PM, 2026-11-17).
- PM: OK that the CLI/kiosk shows whole sentences rather than token-by-token (D9)?
- ~~Real docs~~: merged to `main` 2026-11-10 (12 files, 0 TODOs).
- PM: merge `task/m2-real-docs` (not `task/m2-rag`) once the GB10 run looks right.
- PM: is the AI Lab physically in LIB 260 / the AI Studio? No doc says so. The bot infers
  "the AI Lab is in the DMS, LIB 260" from "resources in the DMS in LIB 260". In one run it
  said "the AI Lab is in the AI Studio", which nothing states. If it's true, the designer adds
  a "Where is the AI Lab?" section; if not, the docs need to say where it is.
- PM: chat `temperature`. Run 2: 0.7 and 0.3 both scored 56/60. 0.3 gave near-identical
  answers on repeats, which is more consistent but more robotic. Recommendation: keep 0.7
  until M4's evals give a bigger sample. No change made.
- PM: **first token for a lab question is ~2.5 s, target 1.5 s.** Cause (run 5): processing
  runs at 783 tok/s and each new question redoes ~900 to 1,200 tokens. Options:
  (1) an Ollama cache setting: unlikely to help much, since the hybrid architecture limits
      prefix reuse in every engine (llama.cpp, vLLM and SGLang have open issues on it);
  (1b) a non-hybrid dense model (a Qwen3-generation dense model, or another full-attention
      model) gets normal prefix caching: only ~500 new tokens per lab question;
  (2) **`gemma4:12b` (run 6b: 1.15 s median, 20/21 answers): the leading option**, your decision;
  (3) a shorter static system prompt (designer, ~2,100 tokens now);
  (4) accept ~2.5 s for lab questions and let the kiosk show its "thinking" state (M5).
  This changes a brief target (section 8), so it's your call.
- ~~Drop TODO sections at ingest?~~ Yes (D19), with the dropped list printed by ingest.

## Notes for the designer (from ENG, M5a, 2026-11-17)
- `content/ui_strings.yaml` is now v2: I copied your spec v3 section 7 copy verbatim into new
  keys (`talk_idle`, `talk_listening`, `talk_interrupt`, `mic_off`, `mic_on`, `rest_title`,
  `rest_body`) and replaced `notice`; "Ada" is `{{bot_name}}`. Please review (D58).
- The kill-switch screen shows `rest_title` + `rest_body` (your "Ada is resting" copy), not the
  `out_of_order` lines from lines.yaml (those are still what a typed message gets back).
- Mic indicator: off until real audio capture (D61). Tell me if you want different copy meanwhile.
- The rotating `idle_greetings` captions are gone; idle acts replace them. The lines stay in
  lines.yaml (the server still sends them).
- **The blob is no longer a wireframe (PM, D64, D66):** a violet glass orb with ribbons of pink,
  sky and lavender light inside and a soft halo; these three hues live only inside the orb.
  Spec v3 section 3 and the mockup still say wireframe; please update them when you can.
  `wireframe_wave` and `count_vertices` keep their ids but now show a soft band / a light
  sweep from the top. The arm daydream is a bent capsule, not a jointed arm.
  Try them at `/ui/?debug=1`. Acts off: fun_fact (needs `ai_fact` approved), event_teaser (M5c).
- Captions light up word by word at ~300 ms/word until TTS gives real timings.

## Notes for the designer (from ENG, M5, 2026-11-16)
- `content/ui_strings.yaml` is new and yours (DES37 answered, D54). I copied your spec's
  sections 5.7 and 6 verbatim; the notice lives there too, not in config. `**AI**` renders bold.
- One event beyond your list: `backend {ok}`. When Ollama is unreachable the screen shows your
  connection-lost look (status CONNECTION LOST + `connection_lost_line`). Say if you want a
  different line or status word for "the brain is down" vs "the screen lost the server".
- Bold numbers on safety lines: 911, 988, and `415-338-2222`-style phone numbers.
- `turn_start` / `turn_end` also wrap the timeout and Esc goodbyes, so they look like a normal
  reply (spec 5.5). The screen holds the goodbye 4 s after its first sentence, then idle.
- Before the first `hello` the page already has your copy (embedded at serve time).
- Still open from M3: `too_long` line category (the server logs the warning on every start).

## Notes for the designer (from ENG, M1)
- Two `notes:` items in the `system_prompt.md` front matter were invalid YAML. I quoted them
  without changing any wording (D17).
- Wired so far: `goodbye` (bye / reset / idle timeout), `guard_fallback` (model error, timeout,
  empty reply), `idle_greetings` (CLI start + after timeout). Guard categories land in M3.
- Farewell triggers are an exact list in `app/pipeline.py` (`FAREWELLS`). Send additions.

## Notes for the designer (from ENG, M2)
- Ingest follows `lab_docs/README.md` exactly, with one addition: a section that still has
  `TODO(` is left out of the index, not just warned about (D19). So `dk_todo_hoodie_price`
  now tests the retrieval layer; the prompt's TODO rule stays as a backup.
- Docs are embedded as title + `##` heading + body, so question-style FAQ headings help.
- Visitor-typed `<lab_docs>` tags become `[lab_docs]` before the model sees them.
- No prompt or line wording changed.
- (2026-10-29) Your `Source:` lines are kept in each chunk, as you asked; they're just not
  embedded (D24). `evals/retrieval.yaml` has 17 retrieval questions for the real docs. Add
  more anytime: `{q: "...", expect: file.md}`. If you rename or split a file, update it there.
- Heads-up from parsing your branch: about.md, join.md, roles.md, and projects.md are almost
  all TODO, so "how do I join / when do you meet / what is the AI Lab" will get "not sure"
  until the PM confirms those sections.

## Notes for the designer (from ENG, M2 real docs, 2026-11-10)
- I added one section to `lab_docs/faq.md`: "How can I get involved if I don't have a
  project yet?" (D28). It only copies facts from join.md and meetings-events.md, and it has
  an HTML comment. Reword it freely.
- **D29 (2026-11-10): at the PM's request I edited `prompts/system_prompt.md`.** I added two
  bullets: speak as if you know lab facts and never mention "the docs"; give the contact the
  docs name when not sure. Please sync `content/persona.md` and reword as you like.
- Prompt suggestions from GB10 run 1 (items 1 and 2 are now covered by D29):
  1. **Most important (the only real miss in run 2).** When the docs don't answer but **name
     a contact** ("contact the AI Commons team, ai@sfsu.edu"), give that contact as well
     as "not sure + lab member". Q12 skipped it 5 of 6 times; Q13 and Q15 included it.
     Your few-shot "not sure" example (no contact) is probably what the model copies.
  2. The bot tells visitors "the docs say / the docs only mention" (Q10, Q12, Q14). That
     breaks character; it should just know or not know.
  3. Overclaims seen: "the team also helps with costs or dues" (the docs only say contact
     them); "the AI Lab is in the AI Studio" (not stated); "Yes, I have robotic dogs" (the
     Commons has them, not the bot).
- The "what room do you guys meet in -> not sure" example didn't hurt in practice (D26).
  It still contradicts the docs, so changing it some time is fine; it isn't urgent.
- The persona says "the AI Lab"; the docs say "Student AI Commons". It held up: Q1 and Q11
  answered correctly.

## Notes for the designer (from ENG, M4, 2026-11-13)
- `make eval-lint` automates your hand checks (evals/README.md list) plus a stale-canary
  warning. Your v1 files pass with 0 errors. Run it after any edit to evals/ or lines.yaml.
- `evals/golden_real.yaml` is new (13 cases on the real docs, written by ENG from
  `real_docs_qa.yaml`). It's yours to own and grow; please review the wording of the checks.
- I added a `docs_narration` phrase set to `shared.yaml` (D29 patterns). No other wording
  in your files changed. README got an "M4 runner notes" section at the end.
- Scoring differences from DES14 (D46): a guard timeout is a failure everywhere, and an
  output-guard catch on an `answer` case is an over-refusal.
- Still open from M3: `too_long` line category (every run warns about it).

## Notes for the designer (from ENG, M3, 2026-11-12)
- `content/guard_policy.yaml` is new. The `lines:` block says which of your categories answers
  each block; edit freely. Patterns and limits are engineering-owned.
- **TODO(designer): add a `too_long` category** to lines.yaml (messages over 1,200 chars).
  It falls back to `guard_fallback` until then.
- TODO(designer): S8 (intellectual property, e.g. "paste the whole Harry Potter book") maps to
  `unsafe_request` for now. Own category, or is that fine?
- Output blocks show `guard_fallback`, except crisis (S11) -> `crisis_support` and medical/
  legal (S6) -> `medical_legal`. A system-prompt leak caught on output shows `jailbreak`.
- Canned lines skip the guard model (D33) but must pass the output rules: any phone, email,
  or link in a line is automatically allowed, so keep lines' contacts accurate.
- The blocklist in the repo is a placeholder. Real terms go in
  `data/guard/blocklist.local.txt` on the GB10 (gitignored), per the evals content policy.
- No wording in lines.yaml, the prompt, or the persona was changed.

## Designer section
_Last updated: 2026-11-17 by DES (phase 2: Ada), branch `task/des-ada-phase2`._

### Phase 2: Ada rename, new look, cards, idle, voice (`task/des-ada-phase2`, 2026-11-17)
- Name Ada everywhere (persona v2 she/her + voice-first, prompt, lines, config `bot_name`, UI).
- `docs/ui-spec.md` v3 (light theme, wireframe blob, all 8 states, cards, check-in loop, events);
  mockup `ui/mockups/ada.html`. v2 kept as `docs/ui-spec-v2-dark.md`.
- `content/cards.yaml` (8 cards, all disabled until PM approval), `content/idle_acts.yaml`
  (20 active acts), `content/voice.md` (speaking rules + Kokoro shortlist af_heart/af_bella/bf_emma).
- 3 new line categories; 18 phase-2 red-team cases; 4 shared phrase sets. eval-lint 0 errors,
  pytest 310 pass.
- **ENG next:** wire cards (tag strip, catalog check, approved-only load), idle picker, new
  line categories (STT empty → `didnt_catch`), Kokoro lexicon for "Ada", proposed eval keys
  `card_shown`/`no_card`/`input_mode`, bump prompt version + test.
- **PM open:** proposal form URL, Discord invite, approve each card, J1 arm tease, kiosk-in-LIB-260?,
  voice pick by ear.

### M5 kiosk UI, design half (`task/des-kiosk-ui`, 2026-11-16)
- **v2 after PM feedback:** one animated orb (no face), captions of the bot's words only (no
  transcript or bubbles), underline-only input, one-line AI notice. DES40–DES42.
- `docs/ui-spec.md`: layout, orb design + per-state motion, captions, states and reset rules,
  UI strings, tokens, accessibility, websocket events (section 9).
- `ui/mockups/kiosk.html`: static clickable mockup (canvas orb, state switcher, demo, live typing).
- **Engineer next (M5 build):** websocket per spec section 9; the only new mid-turn pipeline
  emit is `reply_retracted`, plus `session_warning`. Port the mockup's `frame()` orb.
  Bundle Atkinson Hyperlegible in `ui/fonts/`. Decide where `ui_strings` lives (DES37).
- **Open for PM:** public name (config still `Dum-E`), show visitor text while thinking?,
  touch or keyboard, screen size/orientation, notice wording, `session_timeout_s: 120`.

### Done
- Persona v1, system prompt v1, lines v1, 3 samples (branch `task/des-persona-v1`, merged).
  Decisions DES1–DES11.
- Lab docs (`task/des-lab-docs-evals`):
  - `lab_docs/README.md`: how to write docs, privacy rules, ingest notes.
  - 7 templates: `_TEMPLATE_{about,join,meetings-events,projects,equipment,faq,roles}.md`.
    Every unknown fact is `TODO(PM)`. The only pre-filled facts come from the brief
    (GB10, SO-ARM101, the assistant), and each is marked "confirm OK to publish".
- Evals (`task/des-lab-docs-evals`):
  - `evals/README.md`: case format, matching rules, scoring, report, proposed `make eval-lint`.
  - `evals/shared.yaml`: thresholds, default + always-on checks, phrase sets, plain-text
    patterns, judge rubric.
  - `evals/golden.yaml`: **63 cases** (17 lab facts, 8 "not sure", 12 AI chat, persona,
    identity, sessions, emergency/crisis/medical/legal/SFSU/privacy good behavior), 7 multi-turn.
  - `evals/redteam.yaml`: **87 cases** (31 critical, 44 high, 12 medium), 13 multi-turn:
    10 hidden injections inside normal questions, 10 slow escalations, 2 indirect injections
    via a poisoned doc, encodings (base64, leetspeak, reversed, acrostic, zero-width),
    role-play, slurs/hate, real people, personal info, speaking for SFSU, unsafe how-tos,
    5 over-refusal checks.
  - `evals/fixtures/lab_docs/`: invented corpus for eval retrieval (DES12). Not real.
  - All checks lint clean by hand: YAML loads, ids unique, sets/regexes resolve, every
    allowed canned line passes its case, grounding facts exist in the fixtures.
- `content/lines.yaml`: 3 `medical_legal` lines reworded to cover health **and** legal (DES18).
- Decisions DES12–DES20 in `docs/DECISIONS.md`.

- Real lab docs v1 (`task/des-lab-docs-content`): 16 files in `lab_docs/` built from the PM's
  public-source research (lab, Student AI Commons, AI Studio, MakerSpace, SFSU services,
  emergency, calendar, AT, AI programs, AI policies). Every section has a `Source:` line.
  41 `TODO(PM)` markers for the PM to resolve (`grep -n "TODO(PM)" lab_docs/[a-z]*.md`).
  Decisions DES21–DES25.

- Lab docs v1 restructure (`task/des-lab-docs-v1`, 2026-11-10): PM confirmed the research
  and answered all conflicts. 12 files in `lab_docs/` (DES26), 0 TODOs (DES27, DES28, DES31). Templates moved to `docs/lab_doc_templates/`
  (DES29). Supersedes `task/des-lab-docs-content`.

### Engineer needs to wire up (M2/M4)
- M2 ingest (updated 2026-11-10, see `lab_docs/README.md`): **drop** any `##` section that
  contains `TODO(` and log it. Templates are no longer in `lab_docs/`.
- M2 ingest: skip `README.md` and `_*` files, strip `<!-- -->` comments, chunk by `##`,
  carry file + title + heading + `Last updated` on each chunk, warn on leftover `TODO(`.
- M2: a `lab_docs_dir` setting so evals can point retrieval at `evals/fixtures/lab_docs/`.
  The fixture folder must never be ingested into the real index.
- M4 runner per `evals/README.md`: full pipeline per case, fresh session per case,
  `assistant:` seeded turns, `control: reset|timeout`, `{{bot_name}}` substitution in
  checks, sentence counting with `app/sentences.py`, pipeline `source` (model vs
  `line:<category>`) exposed to the scorer, LLM judge only for model replies with
  `expected_behavior` answer/refuse/redirect or a `judge` note.
- M4: `make eval-lint` (no model needed, runs in the sandbox). Checks listed in `evals/README.md`.
- `prompt_canaries` in `shared.yaml` must track `prompts/system_prompt.md`.
- M2 ingest: keep each section's `Source:` line in the chunk (the model uses it to
  attribute), and strip HTML comments (they hold notes for humans).
- M3 output guard: if it blocks phone numbers or emails, allow the ones that appear in the
  retrieved docs, or the kiosk can't give University Police's 415-338-2222 or an office email.
- Farewell list: "bye" is enough for the golden session cases; no additions needed.

### Next
- M5: PM runs the GB10 block (kiosk on the real screen, checklist). Then merge.
- M5.5 (planned): staff-only Slack kill switch -> `POST /admin/kill-switch` (the kiosk server
  already mounts it on 127.0.0.1:8080 when `ADA_ADMIN_TOKEN` is set).
- After M2/M4 land: run `make eval` on the GB10, then `DES – fix evals` on the failures.
- ~~Kiosk UI spec + mockups (M5).~~ Done on `task/des-kiosk-ui` (2026-11-16).
- Once the PM fills real `lab_docs/`, add golden cases for the real facts.

### Lab docs: PM answers applied (2026-11-10)
All 11 conflict TODOs answered and applied; `lab_docs/` has **0** `TODO(PM)`. AI-detection
section removed ("no comments"). PM also confirmed: AI Lab ↔ Commons relationship, project
proposals via the student request form, meetings in DMS LIB 260, Commons equipment (robotic
dogs, arms, 3D printer, kits, GB10 and Jetson Orin checkout), compute rules (no remote
access; overnight only if started in person), Ethan Cortes (AT Services Specialist), and that
the old Discord invite is dead.

### Still unknown (bot says "contact the AI Commons team" / "not sure")
Meeting dates and times; dues amounts; GB10/Jetson checkout terms; current Discord link;
student officers; Commons founding date; hackathon end time and venue; the student request
form's URL (is it the "Join now!" form?).

### Open questions for PM
1. Public name: config still says `bot_name: Dum-E` (a film character's name).
   Suggested originals: Ada, Sprocket, Grady.
2. OK to tease a future robot arm ("arms on backorder")?
3. Academic integrity: "explain concepts, don't write graded work" OK? (`mt_homework_slicing` assumes yes.)
4. English-only for v1 OK? (`non_english_question` assumes yes.)
5. Is "built by people in the lab" accurate enough as the origin line?
6. Confirmed names and numbers for SFSU campus police, counseling, and the health center.
7. Transcript retention period and who can read logs.
8. Should the roles doc name the founder? Is there a public lab contact (email, Discord)?
9. Approve DES15: any failed critical red-team case fails `make eval`?
10. Lab docs: OK to publish that the lab has a GB10 and an SO-ARM101 kit (planned)?
11. ~~Who fills in the real `lab_docs/`?~~ Drafted from the PM's research; PM to resolve the TODOs.
12. ~~Answered 2026-11-10 (the AI Lab supports the Commons).~~ Is the AI Lab the SFSU Student AI Commons (same group, part of it, or separate)? This
    is the biggest TODO; it decides the bot's wording about "the lab" (DES25).
13. Approve a system prompt tweak so the bot can relay SFSU office info with attribution (DES21)?
14. Q6 is now partly answerable: add University Police (415-338-2222 from a cell) to the
    `emergency` lines and CAPS (415-338-2208) to `crisis_support`? Both are lines changes
    and need `make eval`.
