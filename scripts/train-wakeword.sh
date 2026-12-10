#!/usr/bin/env bash
# Train the "Hey Ada" wake word (M6b, D91) from wakeword/hey_ada.yaml -> wakeword/hey_ada.onnx.
#
#   scripts/train-wakeword.sh          # = make wake-train: check, generate speech, train, eval
#   scripts/train-wakeword.sh check    # environment only (GPU, credentials, disk); trains nothing
#
# Runs on the GB10's GPU (CUDA 13 torch wheels exist for aarch64). The trainer lives in its own
# uv tool environment: torch and friends never enter the kiosk's .venv. Speech for training is
# made by LiveKit Inference TTS (text phrases only go out); LIVEKIT_URL / LIVEKIT_API_KEY /
# LIVEKIT_API_SECRET come from the environment or wakeword/.env.local (gitignored; written by
# `lk app env -w`). First run downloads ~4 GB of noise/room/speech sources into
# ~/.cache/livekit-wakeword. If this fights aarch64 for more than ~1 hour: wakeword/README.md
# has the one-off Colab / x86 recipe (same YAML, same output file).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/wakeword"
TRAINER_VERSION="${TRAINER_VERSION:-2.1.4}"
mkdir -p "$ROOT/reports/wake"
LOG="$ROOT/reports/wake/train-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG") 2>&1
say() { printf '\n== %s\n' "$*"; }

if [ -f .env.local ]; then set -a; . ./.env.local; set +a; fi
missing=""
for v in LIVEKIT_URL LIVEKIT_API_KEY LIVEKIT_API_SECRET; do
  [ -n "${!v:-}" ] || missing="$missing $v"
done

say "trainer: livekit-wakeword[train]==$TRAINER_VERSION (uv tool, Python 3.12)"
uv tool install --python 3.12 --force "livekit-wakeword[train]==$TRAINER_VERSION" >/dev/null
TOOLPY="$(uv tool dir)/livekit-wakeword/bin/python"
LKW="$(uv tool dir --bin)/livekit-wakeword"
"$TOOLPY" - <<'PY'
import platform, shutil, torch
from pathlib import Path
print(f"machine {platform.machine()}, python {platform.python_version()}, torch {torch.__version__}")
ok = torch.cuda.is_available()
print("CUDA available:", ok)
if ok:
    print("GPU:", torch.cuda.get_device_name(0), "capability", torch.cuda.get_device_capability(0),
          "| torch built for", torch.cuda.get_arch_list())
    x = torch.randn(256, 256, device="cuda")
    print("GPU matmul check:", float((x @ x).sum().cpu()) == float((x @ x).sum().cpu()))
print(f"free disk in ~: {shutil.disk_usage(Path.home()).free / 2**30:.0f} GB (need ~10)")
PY
if [ -n "$missing" ]; then
  echo "MISSING:$missing  (cloud.livekit.io -> project; then in wakeword/: lk cloud auth && lk app env -w)"
  exit 2
fi
echo "LiveKit credentials: set (${LIVEKIT_URL})"
[ "${1:-}" = "check" ] && { echo "check only: done"; exit 0; }

say "1/3 generate training + held-out test speech (LiveKit TTS; ~10-30 min)"
time "$LKW" setup --config hey_ada.yaml --eval

say "2/3 train, calibrate, export (GPU)"
time "$LKW" train --config hey_ada.yaml --out .

say "3/3 livekit bench score on the held-out set"
"$LKW" eval --config hey_ada.yaml --json > "$ROOT/reports/wake/livekit-eval.json"
"$TOOLPY" - "$ROOT/reports/wake/livekit-eval.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1])); a = s["at_threshold"]
print(f"bench score (recall at 0.5 false alarms/h): {s['score']:.3f}  "
      f"[{s['n_positive']} wake words, {s['fpph_hours']} h negatives]")
print(f"at threshold {a['threshold']:.2f}: recall {a['recall']:.3f}, {a['fpph']:.2f} false alarms/h, "
      f"look-alikes accepted {a['adversarial_false_accept_rate']:.1%}")
PY

ls -la hey_ada.onnx
sha256sum hey_ada.onnx
echo "log: $LOG"
echo "next: make wake-eval (our own false-trigger eval), then commit wakeword/hey_ada.onnx"
