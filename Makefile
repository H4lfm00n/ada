PHONY_M5 := kiosk kiosk-browser kiosk-autostart-status kiosk-voice voice-setup voice-probe wake-train wake-check wake-eval
PHONY_M8 := slack-bot slack-check updates-list updates-audit
PHONY_M3 := kill-on kill-off kill-status admin transcripts-prune m3-probe m3-latency
.PHONY: $(PHONY_M3) $(PHONY_M5) $(PHONY_M8) setup health health-quick bench chat chat-demo ingest ingest-fixtures rag-search rag-probe rag-check rag-check-fixtures rag-diagnose ingest-report prefill-probe chat-lab run test test-gb10 lint format eval eval-lint help

UV ?= uv
PY := $(UV) run python

help:
	@echo "setup        install Python 3.12 (uv-managed) + deps into .venv"
	@echo "health       Ollama up, model tags present, smoke-test each model"
	@echo "health-quick Ollama up + model tags only (no model loading)"
	@echo "bench        first-token latency + tokens/sec (thinking off, real system prompt)"
	@echo "chat         interactive terminal chat through the full pipeline"
	@echo "chat-demo    scripted conversation + latency report (evals/chat_demo.yaml)"
	@echo "ingest       index lab_docs/ for retrieval (re-run after editing any doc)"
	@echo "ingest-fixtures  index the INVENTED eval corpus (evals/fixtures/lab_docs)"
	@echo "rag-search Q=\"...\"  show which doc sections a question retrieves"
	@echo "rag-probe    score golden lab questions against the fixture corpus (calibrates rag_min_score)"
	@echo "rag-check    does the right doc come back for each test question? (evals/retrieval.yaml)"
	@echo "rag-check-fixtures  same, on the eval corpus"
	@echo "ingest-report  ingest + list every section ingested, dropped, or skipped (and why)"
	@echo "rag-diagnose  real-docs questions: top 3 chunks + the bot's answer (evals/real_docs_qa.yaml)"
	@echo "prefill-probe  why lab questions are slow: is the cached system prompt reused when docs change?"
	@echo "chat-lab     ask 10 real lab questions through the full pipeline (evals/chat_lab_docs.yaml)"
	@echo "kill-on REASON=\"...\"  out-of-order mode now (running kiosk/chat included)"
	@echo "kill-off     back in service"
	@echo "kill-status  show the kill switch"
	@echo "admin        localhost admin endpoint (needs ADA_ADMIN_TOKEN)"
	@echo "transcripts-prune  delete transcripts past transcript_retention_days"
	@echo "m3-probe     attack prompts from evals/redteam.yaml: input/output guard decisions"
	@echo "m3-latency   first-word time with both guards on (sequential vs parallel retrieval)"
	@echo "kiosk        the lab screen: web UI + websocket on kiosk_host:kiosk_port (default 127.0.0.1:8080)"
	@echo "kiosk-voice  the kiosk with voice on: TTS, STT, \"Hey Ada\" wake word; logs VOICE + WAKE lines"
	@echo "voice-setup  download Kokoro TTS, Silero VAD, Parakeet STT into data/voice/ (once)"
	@echo "voice-probe  TTS + STT timings on this machine, no mic needed"
	@echo "wake-check   wake-word trainer environment only: GPU, LiveKit credentials, disk"
	@echo "wake-train   train the \"Hey Ada\" wake word from wakeword/hey_ada.yaml -> wakeword/hey_ada.onnx"
	@echo "wake-eval    false accepts per hour + miss rate per threshold; picks wake_threshold (ARGS=--quick)"
	@echo "kiosk-browser  open the kiosk full screen in Chromium kiosk mode (waits for the server)"
	@echo "kiosk-autostart-status  is start-on-boot installed? (install: scripts/kiosk-autostart.sh install)"
	@echo "slack-check  Slack tokens, channel, membership (read-only, posts nothing)"
	@echo "slack-bot    the Slack updates bot (#proj-ada-aistudio); run next to the kiosk"
	@echo "updates-list live staff updates on this machine"
	@echo "updates-audit  last Slack bot events, without message text"
	@echo "eval         golden + red-team + real-docs suites, full pipeline, local judge; exit 1 below the bar"
	@echo "             ARGS=\"--repeat 3\" flags flaky cases; --suite redteam; --ids a,b; --no-judge"
	@echo "eval-lint    check eval files + canned lines (no model needed)"
	@echo "test         unit tests, Ollama mocked"
	@echo "test-gb10    tests that need the real GB10 + Ollama"
	@echo "lint         ruff check + format check"

setup:
	$(UV) python install 3.12
	$(UV) sync

health:
	$(PY) -m app.health

health-quick:
	$(PY) -m app.health --quick

bench:
	$(PY) -m app.bench

test:
	$(UV) run pytest -m "not gb10" -q

test-gb10:
	RUN_GB10=1 $(UV) run pytest -m gb10 -v

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

chat:
	$(PY) -m app.chat

chat-demo:
	$(PY) -m app.chat --demo

FIXTURE_DOCS := evals/fixtures/lab_docs

ingest:
	$(PY) -m app.rag ingest

ingest-fixtures:
	ADA_LAB_DOCS_DIR=$(FIXTURE_DOCS) $(PY) -m app.rag ingest

ingest-report:
	$(PY) -m app.rag ingest -v

rag-diagnose:
	$(PY) -m app.rag diagnose $(ARGS)

prefill-probe:
	$(PY) -m app.prefill_probe

rag-search:
	$(PY) -m app.rag search "$(Q)"

rag-probe:
	ADA_LAB_DOCS_DIR=$(FIXTURE_DOCS) $(PY) -m app.rag probe

rag-check:
	$(PY) -m app.rag check

rag-check-fixtures:
	ADA_LAB_DOCS_DIR=$(FIXTURE_DOCS) $(PY) -m app.rag check

chat-lab:
	$(PY) -m app.chat --script evals/chat_lab_docs.yaml

run: kiosk

kiosk:
	$(PY) -m app.server

kiosk-voice:
	ADA_TTS_ENABLED=1 ADA_STT_ENABLED=1 ADA_WAKE_WORD_ENABLED=1 $(PY) -m app.server

wake-check:
	scripts/train-wakeword.sh check

wake-train:
	scripts/train-wakeword.sh

wake-eval:
	$(UV) run --group wake-eval python -m app.voice.wake_eval $(ARGS)

voice-setup:
	$(PY) -m app.voice.setup $(ARGS)

voice-probe:
	$(PY) -m app.voice.probe

kiosk-browser:
	scripts/kiosk-browser.sh

kiosk-autostart-status:
	scripts/kiosk-autostart.sh status

eval:
	$(PY) -m app.evals run $(ARGS)

eval-lint:
	$(PY) -m app.evals lint

kill-on:
	$(PY) -m app.admin on --reason "$(REASON)"

kill-off:
	$(PY) -m app.admin off

kill-status:
	$(PY) -m app.admin status

admin:
	$(PY) -m app.admin serve

transcripts-prune:
	$(PY) -m app.admin prune-transcripts

m3-probe:
	$(PY) -m app.m3_probe attacks $(ARGS)

m3-latency:
	$(PY) -m app.m3_probe latency $(ARGS)

slack-bot:
	$(PY) -m app.slackbot run

slack-check:
	$(PY) -m app.slackbot check

updates-list:
	$(PY) -m app.slackbot list

updates-audit:
	$(PY) -m app.slackbot audit $(ARGS)
