# -*- coding: utf-8 -*-
"""Accuracy + speed benchmark of recognition pipelines on bench/data.

    .venv/bin/python bench/bench.py                 # all pipelines whose models exist
    .venv/bin/python bench/bench.py qwen3 sv        # just these
    VERBOSE=1 ... / NOISE_SNR=5 ...                 # print every result / add noise
    NOISE_SEED=1 ...                                # a different, repeatable noise

Error rate = edit distance over tokens, where a token is one Chinese character or
one Latin word (lower-cased, punctuation dropped), i.e. CER for Chinese, WER for
English, and a sensible mix of the two for code-switched speech.
"""
import os
import re
import sys
import time
import wave
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config  # noqa: E402
import transcriber  # noqa: E402
from segmenter import DictationSession, make_vad_factory  # noqa: E402

_NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
        "6": "six", "7": "seven", "8": "eight", "9": "nine", "10": "ten"}


def tokens(text):
    text = text.lower().replace("’", "'")
    out = []
    for m in re.finditer(r"[\u4e00-\u9fff]|[a-z0-9']+", text):
        t = m.group(0).strip("'")
        if t:
            out.append(_NUM.get(t, t))
    return out


def edit_distance(a, b):
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(b)]


def load(path):
    with wave.open(path) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    # Real dictation starts and ends with a bit of silence (room noise)
    pad = np.zeros(8000, np.float32)
    audio = np.concatenate([pad, audio, pad])
    snr = os.environ.get("NOISE_SNR")  # e.g. NOISE_SNR=5: add pink-ish noise at 5 dB SNR
    if snr:
        # Same noise on every run and for every engine (hash() is salted per process)
        seed = int(os.environ.get("NOISE_SEED", "0"))
        rng = np.random.default_rng([seed, zlib.crc32(os.path.basename(path).encode())])
        white = rng.normal(0, 1, len(audio) + 64).astype(np.float32)
        noise = np.convolve(white, np.ones(64) / 8, "valid")[: len(audio)]
        sig = np.sqrt(np.mean(audio[audio != 0] ** 2))
        noise *= sig / (np.sqrt(np.mean(noise ** 2)) * 10 ** (float(snr) / 20))
        audio = audio + noise
    return audio.astype(np.float32)


def run_streaming(tr, audio, vad_factory):
    """Feeds the clip through the app's real DictationSession in 100 ms chunks."""
    s = DictationSession(tr.transcribe, vad=vad_factory())
    for i in range(0, len(audio), 1600):
        s.feed(audio[i:i + 1600])
    t0 = time.time()
    text = s.finish()
    return text, time.time() - t0


def main():
    engines = sys.argv[1:] or None
    rows = [line.rstrip("\n").split("\t") for line in open(os.path.join(HERE, "data", "refs.tsv"), encoding="utf-8")]
    clips = [(name, kind, ref, load(os.path.join(HERE, "data", name))) for name, kind, ref in rows]

    configs = {
        # name: (ENGINE, overrides, streaming?)
        # SenseVoice, every 0.35 s pause recognized on its own (the previous default)
        "sv-seg-old": ("sensevoice", {"VAD_MIN_SILENCE": 0.35, "FULL_CONTEXT_SECONDS": 0}, True),
        "sv": ("sensevoice", {}, True),
        "sv2025": ("sensevoice", {"SENSEVOICE_MODEL": "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"}, True),
        "nano": ("funasr-nano", {}, True),
        "qwen3": ("qwen3-asr", {}, True),
    }
    for name, (engine, overrides, streaming) in configs.items():
        if engines and name not in engines:
            continue
        saved = {k: getattr(config, k, None) for k in overrides}
        for k, v in overrides.items():
            setattr(config, k, v)
        try:
            t0 = time.time()
            tr = transcriber.Transcriber(engine)
            load_s = time.time() - t0
        except Exception as exc:
            print(f"{name:12s} unavailable: {exc}")
            continue
        vf = make_vad_factory() if streaming else None
        stats = {}
        lat = []
        for clip, kind, ref, audio in clips:
            if streaming and vf:
                hyp, dt = run_streaming(tr, audio, vf)
            else:
                t1 = time.time()
                hyp = tr.transcribe(audio)
                dt = time.time() - t1
            lat.append(dt)
            r = tokens(ref)
            e = edit_distance(r, tokens(hyp))
            key = kind if kind != "en" else ("en-accent" if "accent" in clip else "en-native")
            s = stats.setdefault(key, [0, 0])
            s[0] += e
            s[1] += len(r)
            if os.environ.get("VERBOSE"):
                print(f"   [{name}] {clip}: {hyp!r}")
        tot_e = sum(v[0] for v in stats.values())
        tot_n = sum(v[1] for v in stats.values())
        per = "  ".join(f"{k} {100 * v[0] / v[1]:5.1f}%" for k, v in sorted(stats.items()))
        print(f"{name:12s} ALL {100 * tot_e / tot_n:5.1f}%  {per}  | load {load_s:.1f}s, "
              f"release->text mean {np.mean(lat):.2f}s max {np.max(lat):.2f}s", flush=True)
        for k, v in saved.items():
            setattr(config, k, v)


if __name__ == "__main__":
    main()
