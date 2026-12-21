# LocalASR

Offline push-to-talk dictation for macOS. **Hold Fn, speak, release** — the text is
typed at your cursor, in any app.

- **Fully local**: speech never leaves your Mac; after the one-time model download it
  works without a network.
- **Accurate Chinese + English**, including accented English and mixed
  (code-switched) speech, with punctuation. Default engine:
  [Qwen3-ASR-0.6B](https://github.com/QwenLM/Qwen3-ASR) via
  [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx); switch to
  [SenseVoice-Small](https://github.com/FunAudioLLM/SenseVoice) from the menu for
  maximum speed.
- **Fast**: text appears ~0.5–1 s after you release Fn (SenseVoice: ~0.1 s). Long
  dictations are recognized in ~10 s blocks while you are still talking, so the wait
  doesn't grow with how long you spoke.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/yiyangliu3218/localASR/main/install.sh | bash
```

That's the whole setup. It installs into `~/localASR`, sets up its own Python 3.13
(via [uv](https://github.com/astral-sh/uv), nothing touches your system Python),
downloads the speech model (~0.9 GB, one time) and adds a `localasr` command.

Requirements: a Mac, ideally Apple Silicon (developed and tested on M-series; the
default engine should also run on Intel Macs but that is untested).

<details>
<summary>Install options</summary>

Set these before `bash`, e.g. `curl -fsSL … | LOCALASR_WHISPER=1 bash`:

| Variable | Effect |
|---|---|
| `LOCALASR_DIR=~/path` | install somewhere other than `~/localASR` |
| `LOCALASR_WHISPER=1` | also install the Whisper engine (~800 MB more, Apple Silicon only) |
| `LOCALASR_SKIP_MODELS=1` | don't download the model now; it downloads on first launch |

From a clone instead: `git clone https://github.com/yiyangliu3218/localASR.git && cd localASR && ./install.sh`.
</details>

## Use

The installer puts **LocalASR.app** in `~/Applications` and starts it at login, so
it's simply there in the menu bar. If you quit it, open it again from Launchpad /
Spotlight (or run `localasr` in a terminal). Only one copy runs at a time.

**The first time**, macOS needs permissions for LocalASR: open **System Settings →
Privacy & Security** and turn on **LocalASR** under both **Accessibility** (to type
text) and **Input Monitoring** (to see the Fn key). If it isn't listed, click **+**
and pick `~/Applications/LocalASR.app`. Allow the microphone when asked. Then quit
LocalASR from its menu bar icon and open it again.

Running `localasr` from a terminal instead uses the terminal's permissions, so in
that case grant them to Terminal / iTerm.

| Icon | Meaning |
|---|---|
| ⏳ | Loading the model |
| 🎙 | Ready — hold Fn to speak |
| 🔴 | Recording |
| ⌛ | Transcribing |
| ⚠️ | Missing permission or model failed to load — open the menu for details / "Reload model" |

If no text field has focus when you release Fn, the text is copied to the clipboard
instead. Quit from the menu bar icon.

LocalASR takes over the Fn key's own press, so macOS no longer pops up the emoji
picker / switches input source when you use it; Fn + other keys (brightness, arrows,
…) still work. To turn that off, set `SUPPRESS_FN_SYSTEM_ACTION = False` in
`config.py`.

## Update / uninstall

```bash
# update: re-run the installer
curl -fsSL https://raw.githubusercontent.com/yiyangliu3218/localASR/main/install.sh | bash

# uninstall
~/localASR/macos/make_app.sh --uninstall   # stops it, removes the app and the login item
rm -rf ~/localASR ~/.cache/localasr ~/.local/bin/localasr
```

## Configuration

Edit `~/localASR/config.py`, then quit and reopen LocalASR. The most useful options:

```python
ENGINE = "qwen3-asr"           # or "sensevoice" (fastest) / "mlx-whisper"; also in the menu
CUSTOM_VOCABULARY = []         # names / jargon that keep getting misrecognized (hotwords)
FULL_CONTEXT_SECONDS = 10      # speech recognized per pass; more context = more accurate
SAVE_RECORDINGS = False        # keep audio + text of each dictation for benchmarking
OUTPUT_CHINESE = "simplified"  # "simplified" / "traditional" / "preserve"
TYPE_WHILE_SPEAKING = False    # True = type each phrase while Fn is still held
AUTO_TYPE = True               # False = only copy to the clipboard
ALWAYS_COPY_TO_CLIPBOARD = False
LANGUAGE = None                # Whisper only: force "zh" or "en"
```

## Troubleshooting

- **Nothing happens when I hold Fn**: check the menu bar icon. ⚠️ means a missing
  permission (see above). Otherwise look at `~/Library/Logs/LocalASR/LocalASR.log` (or the terminal, if
  you started it with `localasr`): every dictation prints a
  `[诊断]` line with the recording length, volume and recognized text. A very short
  press (under ~0.2 s) records nothing — hold Fn while you speak.
- **Model download is slow or fails**: download these two files in a browser and put
  them, unextracted, in `~/.cache/localasr/models/`, then choose "Reload model":
  - `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2`
    (for SenseVoice: `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2`)
  - `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx`

  Or set `LOCALASR_DOWNLOAD_BASE` to a mirror of that release URL. Behind a
  TLS-inspecting proxy, set `SSL_CERT_FILE` to your proxy's CA bundle.
- **Text went into the wrong window**: focus moved before you released Fn. `Cmd+Z`
  to undo; set `AUTO_TYPE = False` for clipboard-only mode.

## Development

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest      # runs on any OS; macOS APIs are faked
```

## Accuracy benchmark

`bench/` compares engines on a small synthetic set (macOS `say`, native and
Chinese-accented English with hesitation pauses, Chinese, mixed):

```bash
.venv/bin/python bench/make_testset.py
.venv/bin/python bench/bench.py               # NOISE_SNR=5 to add noise, VERBOSE=1 for outputs
```

Error rate (CER for Chinese, WER for English) with 5 dB background noise: mean of three
fixed noise seeds (`NOISE_SEED=0`, `1`, `2`), the same noise for every pipeline, with the
range over the seeds in brackets:

| Pipeline | All | Accented English | Mixed | Release → text |
|---|---|---|---|---|
| v0.1: SenseVoice, each pause recognized separately | 4.5% (3.0–5.7) | 3.8% (0.7–7.4) | 12.1% (8.5–14.9) | 0.1 s |
| SenseVoice, ~10 s blocks + onset fix | 2.1% (1.7–2.5) | 1.4% (0.7–2.0) | 12.0% (10.6–14.9) | 0.1 s |
| **Qwen3-ASR, ~10 s blocks + onset fix (default)** | **0.9% (0.2–1.7)** | **0.7% (0.0–1.4)** | **4.9% (2.1–10.6)** | 0.6 s |

The set is small (27 clips, only 3 of them mixed), so read these as a direction, not as
precise figures.

TTS is much cleaner than a real voice, so real-world error rates are higher; with
`SAVE_RECORDINGS = True` you can add your own clips to `bench/data/refs.tsv`.

## License

MIT, see [LICENSE](LICENSE).
