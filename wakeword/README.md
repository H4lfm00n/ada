# "Hey Ada" wake word (M6b)

| File | What |
|---|---|
| `hey_ada.yaml` | Training config (livekit-wakeword v2): phrase, AY-duh pronunciation, look-alikes, clip counts |
| `hey_ada.onnx` | The trained model the kiosk loads (`wake_model_file`). ~7 MB, committed. Made by `make wake-train` |
| `.env.local` | LiveKit Cloud credentials for training only. **Gitignored.** Written by `lk app env -w` |

Runtime is local and needs nothing but this `.onnx` (numpy + onnxruntime, already in the
project). Training needs a GPU and a LiveKit Cloud project, because livekit-wakeword makes its
training speech with LiveKit Inference TTS. Only text phrases go out ("hey ada", the
look-alikes, generic sentences); nothing from visitors, no lab audio.

## Train on the GB10 (first choice)

```bash
cd ~/ada
# once: LiveKit CLI + credentials (cloud.livekit.io -> create a project first)
curl -sSL https://get.livekit.io/cli | bash
cd wakeword && lk cloud auth && lk app env -w && cd ..
make wake-check      # GPU, credentials, disk: trains nothing
make wake-train      # ~4 GB download once, speech generation, GPU training, bench score
make wake-eval       # our false-trigger eval: picks wake_threshold
```

The trainer is installed as a `uv tool` (its own environment, Python 3.12, torch with CUDA 13
from PyPI, which has aarch64 wheels). The kiosk's `.venv` never gets torch. Logs go to
`reports/wake/train-*.log`.

## Fallback: one-off Colab or any x86 + CUDA machine

Use this if the GB10 install fights aarch64 for more than about an hour (PM, 2026-12-10). Same
YAML, same output file.

```bash
pip install uv
uv tool install --python 3.12 "livekit-wakeword[train]==2.1.4"
export LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=...   # from wakeword/.env.local
# upload wakeword/hey_ada.yaml, then in the same folder:
livekit-wakeword setup --config hey_ada.yaml --eval
livekit-wakeword train --config hey_ada.yaml --out .
livekit-wakeword eval  --config hey_ada.yaml
```

Copy `hey_ada.onnx` back to `~/ada/wakeword/hey_ada.onnx` on the GB10, then run `make wake-eval`
there (the eval needs the kiosk's own environment, not the trainer's).

## If livekit-wakeword is a dead end

openWakeWord is wired as `wake_engine: openwakeword` (checked in the sandbox with its stock
`hey_jarvis` model: 0.999 on "Hey Jarvis!", 0.03 on "Hey data"). Install it into the kiosk's
environment without its tflite dependency, fetch its two feature models once, and point
`wake_model_file` at the `.onnx`:

```bash
uv pip install openwakeword --no-deps requests tqdm scipy scikit-learn
uv run python -c "from openwakeword.utils import download_models; download_models(model_names=[])"
```

Its training recipe is separate (Piper TTS, fully local, slower) and is not scripted here yet.

## Changing the phrase or the look-alikes

Edit `hey_ada.yaml` (the trainer refuses unknown keys and any look-alike that contains the
phrase itself), re-run `make wake-train` and `make wake-eval`, commit the new `.onnx`, and put
the eval's threshold in `config.yaml`. If `bot_name` ever changes, this model must be retrained.
