# -*- coding: utf-8 -*-
"""Global configuration.

Edit this file, then quit and reopen LocalASR. The engine picked in the menu bar
menu is remembered in ~/.cache/localasr/settings.json and wins over ENGINE below.
"""
import json
import os

# ---- Recognition engine ----
# "qwen3-asr"   : Qwen3-ASR-0.6B via sherpa-onnx (default). The most accurate option,
#                 by far the best on English, accented English and zh/en mixed speech.
#                 ~0.5-1 s from release to text on Apple Silicon. ~900 MB download.
# "sensevoice"  : SenseVoice-Small via sherpa-onnx. ~0.1 s, very good Chinese, but
#                 noticeably weaker English. Runs on any Mac (Intel too).
# "funasr-nano" : Fun-ASR-Nano via sherpa-onnx. Similar accuracy to Qwen3-ASR, slower.
# "mlx-whisper" : whisper-large-v3-turbo on the Apple Silicon GPU (install with
#                 LOCALASR_WHISPER=1).
ENGINE = "qwen3-asr"
# Shown in the menu bar menu for switching at runtime
MENU_ENGINES = {"qwen3-asr": "Qwen3-ASR（准确，推荐）", "sensevoice": "SenseVoice（最快）"}
# Where sherpa-onnx models are downloaded (from GitHub releases, free, once)
MODELS_DIR = os.path.expanduser("~/.cache/localasr/models")
NUM_THREADS = 4  # CPU threads for sherpa-onnx (more doesn't help on M-series)

# ---- Whisper model (mlx-whisper, only used when ENGINE == "mlx-whisper") ----
MODEL_REPO = "mlx-community/whisper-large-v3-turbo"
# None = auto-detect language (recommended for mixed Chinese/English speech);
# can also force "zh" or "en"
LANGUAGE = None
# SenseVoice language hint. "auto" also allows Japanese / Korean / Cantonese and turns
# short phrases into kana ("Okay" -> "オッケー", "哎" -> "はい"). "zh" keeps output to
# Chinese + English: English sentences and mixed speech come out unchanged, only a
# lone short English word may be written in Chinese ("Hi" -> "嗨").
SENSEVOICE_LANGUAGE = "zh"
SENSEVOICE_MODEL = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
QWEN3_ASR_MODEL = "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
FUNASR_NANO_MODEL = "sherpa-onnx-funasr-nano-fp16-2025-12-30"
# Decoding "prompt" that nudges Whisper toward punctuated, code-switched output.
# Kept bilingual on purpose: a purely Chinese prompt biases English speech toward
# being transcribed (or even translated) as Chinese.
INITIAL_PROMPT = "以下是普通话和 English 混合的句子，带有标点符号。今天我们 review 一下这个 PR 吧。"
# Drop hesitation sounds (呃 / 嗯 / um / uh ...) from the transcript
REMOVE_FILLERS = True
# Chinese output normalization: "simplified" / "traditional" / "preserve" (leave model output as-is)
OUTPUT_CHINESE = "simplified"
# Custom vocabulary: add jargon, names, or project names you say often that keep getting
# misrecognized (order doesn't matter). Whisper uses it as a prompt; SenseVoice has no
# prompt, so for SenseVoice it is used for case-insensitive spelling correction of
# Latin-script terms (e.g. "kubernetes" -> "Kubernetes").
CUSTOM_VOCABULARY = [
    # "Kubernetes",
    # "faster-whisper",
]

# ---- Real-time segmentation ----
# True: a voice-activity detector finds your speech and drops the silence; long
# dictations are recognized block by block in the background *while you are still
# talking*, so on release at most one block is left to recognize.
STREAMING = True
# How much speech is recognized in one pass: speech is gathered until this many seconds,
# then cut at the next pause. More context = better accuracy (especially English); it
# only adds latency for dictations longer than this (Qwen3-ASR: ~1 s per 10 s block).
# 0 = recognize every pause-delimited phrase on its own (the old, much less accurate mode).
FULL_CONTEXT_SECONDS = 10
# Pause (seconds) that ends a VAD speech segment. Within a block segments are glued
# back together, so this mostly decides how much silence gets trimmed.
VAD_MIN_SILENCE = 0.5
# True: type each phrase as soon as it is recognized, while Fn is still held.
# Off by default: text appears while you speak, which some apps handle poorly.
TYPE_WHILE_SPEAKING = False

# ---- Recording ----
# True: keep every dictation's audio + recognized text in RECORDINGS_DIR (local only).
# Handy for collecting misrecognized samples: add them to bench/data/refs.tsv with the
# correct text and run bench/bench.py to compare engines on your own voice.
SAVE_RECORDINGS = False
RECORDINGS_DIR = os.path.expanduser("~/.cache/localasr/recordings")
SAMPLE_RATE = 16000
CHANNELS = 1
MAX_RECORD_SECONDS = 300  # caps recording length in case Fn release is ever missed

# ---- Output ----
AUTO_TYPE = True  # True: always try to type directly at the cursor
# False: normally just types, without touching the clipboard; only falls back to
#        also copying to the clipboard when no editable cursor is found
# True: always copies to the clipboard as well, regardless of whether a cursor was found
ALWAYS_COPY_TO_CLIPBOARD = False

# ---- Hotkey ----
SHOW_OVERLAY = True  # small floating level meter at the bottom of the screen while dictating
SHOW_NOTIFICATIONS = False  # macOS pop-ups ("nothing heard", "copied to clipboard", errors); everything is also in the log
MIN_PRESS_MS = 150  # Fn presses shorter than this are ignored, to filter out accidental taps
# Swallow the Fn key's own press/release so macOS doesn't also run its globe-key
# action (emoji picker / input source switch / system dictation), which steals focus.
# Other keys and Fn+key combos are untouched. Needs Accessibility permission.
SUPPRESS_FN_SYSTEM_ACTION = True

# ---- Settings changed from the menu (persisted) ----
SETTINGS_PATH = os.path.expanduser("~/.cache/localasr/settings.json")
_PERSISTED = ("ENGINE",)


def _load_settings():
    if os.environ.get("LOCALASR_NO_SETTINGS"):
        return
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    for key in _PERSISTED:
        if key in data:
            globals()[key] = data[key]


def save_setting(key, value):
    globals()[key] = value
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[key] = value
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


_load_settings()
