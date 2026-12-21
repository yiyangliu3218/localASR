# -*- coding: utf-8 -*-
import os
import threading
import time

import numpy as np
import pytest

import segmenter as sg
from conftest import MODELS_ROOT


class ListVad:
    """Deterministic fake VAD: every `seg_len` samples form one phrase."""

    window_size = 100

    def __init__(self, seg_len=1000):
        self.seg_len = seg_len
        self.buf = np.zeros(0, dtype=np.float32)
        self.done = []

    def accept_waveform(self, x):
        self.buf = np.concatenate([self.buf, x])
        while len(self.buf) >= self.seg_len:
            self.done.append(self.buf[: self.seg_len])
            self.buf = self.buf[self.seg_len:]

    def flush(self):
        if len(self.buf):
            self.done.append(self.buf)
            self.buf = np.zeros(0, dtype=np.float32)

    def empty(self):
        return not self.done

    def pop_segment(self):
        return self.done.pop(0)


def test_phrases_are_transcribed_while_still_recording():
    started = threading.Event()

    def transcribe(seg):
        started.set()
        return f"p{len(seg)}"

    s = sg.DictationSession(transcribe, vad=ListVad(1000), block_seconds=0)
    for _ in range(12):
        s.feed(np.ones(100, dtype=np.float32))
    assert started.wait(2), "first phrase should be decoded before release"
    for _ in range(5):
        s.feed(np.ones(100, dtype=np.float32))
    assert s.finish(5) == "p1000 p700"  # Latin neighbours get a space


def test_no_vad_fallback_is_one_batch():
    seen = []
    s = sg.DictationSession(lambda a: seen.append(len(a)) or "x", vad=None)
    for _ in range(7):
        s.feed(np.ones(333, dtype=np.float32))
    assert s.finish(5) == "x"
    assert seen == [7 * 333]


def test_on_phrase_called_in_order():
    got = []
    s = sg.DictationSession(lambda a: str(len(a)), vad=ListVad(200), on_phrase=got.append,
                            block_seconds=0)
    s.feed(np.ones(500, dtype=np.float32))
    s.finish(5)
    assert got == ["200", "200", "100"]


def test_segments_are_grouped_into_blocks_for_context():
    seen = []
    # 100 samples/s: blocks of >= 10 s = 1000 samples, gap 0.2 s = 20 samples
    s = sg.DictationSession(lambda a: seen.append(len(a)) or "x", vad=ListVad(400),
                            block_seconds=10, sample_rate=100)
    s.feed(np.ones(2000, dtype=np.float32))
    assert s.finish(5) == "x x"
    # 400+20+400+20+400 = 1240 >= 1000 -> cut at the pause; the rest is the last block
    assert seen == [1240, 400 + 20 + 400]
    assert s.blocks == 2 and s.segments == 5


def test_block_is_glued_with_short_silence():
    got = []
    s = sg.DictationSession(lambda a: got.append(a.copy()) or "x", vad=ListVad(50),
                            block_seconds=10, sample_rate=100)
    s.feed(np.ones(100, dtype=np.float32))
    s.finish(5)
    (block,) = got
    assert len(block) == 50 + 20 + 50
    assert not block[50:70].any() and block[:50].all() and block[70:].all()


def test_block_never_exceeds_twice_the_target():
    seen = []
    s = sg.DictationSession(lambda a: seen.append(len(a)) or "x", vad=ListVad(900),
                            block_seconds=10, sample_rate=100)
    s.feed(np.ones(2700, dtype=np.float32))
    s.finish(5)
    assert max(seen) <= 2000


def test_recordings_kept_only_when_enabled(monkeypatch):
    import config
    s = sg.DictationSession(lambda a: "x", vad=None)
    s.feed(np.ones(10, dtype=np.float32))
    s.finish(5)
    assert s.recorded is None
    monkeypatch.setattr(config, "SAVE_RECORDINGS", True)
    s = sg.DictationSession(lambda a: "x", vad=None)
    s.feed(np.ones(10, dtype=np.float32))
    s.finish(5)
    assert sum(len(c) for c in s.recorded) == 10


def test_errors_surface_from_finish_not_swallowed():
    def boom(_):
        raise RuntimeError("model crashed")

    s = sg.DictationSession(boom, vad=ListVad(100))
    s.feed(np.ones(300, dtype=np.float32))
    with pytest.raises(RuntimeError, match="model crashed"):
        s.finish(5)


def test_feed_never_blocks_on_slow_model():
    s = sg.DictationSession(lambda a: time.sleep(0.2) or "x", vad=ListVad(100))
    t0 = time.perf_counter()
    for _ in range(50):
        s.feed(np.ones(100, dtype=np.float32))
    assert time.perf_counter() - t0 < 0.05  # audio thread must stay real-time
    s.finish(30)


VAD_PATH = os.path.join(MODELS_ROOT, "silero_vad.onnx")


@pytest.mark.skipif(not os.path.exists(VAD_PATH), reason="silero_vad.onnx not downloaded")
def test_real_vad_splits_at_pauses():
    sr = 16000
    tone = (0.3 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)).astype(np.float32)
    noise = np.random.default_rng(0).normal(0, 0.1, sr).astype(np.float32)
    speechlike = tone * (1 + noise)
    vad = sg._SileroVad(VAD_PATH, sr)
    segs = []
    s = sg.DictationSession(lambda a: segs.append(len(a)) or "x", vad=vad)
    audio = np.concatenate([speechlike, np.zeros(sr, np.float32), speechlike])
    for i in range(0, len(audio), 800):
        s.feed(audio[i:i + 800])
    s.finish(10)
    # Silero may or may not consider a synthetic tone speech; the invariant we
    # rely on is: never more phrases than bursts, never audio from the silence.
    assert len(segs) <= 2
    assert sum(segs) <= 2.8 * sr  # speech + pre/post roll + glue gap, never the 1 s pause


@pytest.mark.skipif(not os.path.exists(VAD_PATH), reason="silero_vad.onnx not downloaded")
def test_real_vad_keeps_word_onsets():
    """The VAD fires a little after speech starts; the pre-roll must put that back."""
    sr = 16000
    rng = np.random.default_rng(1)
    t = np.arange(2 * sr) / sr
    voiced = (0.3 * np.sin(2 * np.pi * 180 * t) * (1 + rng.normal(0, 0.1, len(t)))).astype(np.float32)
    audio = np.concatenate([np.zeros(sr, np.float32), voiced, np.zeros(sr, np.float32)])
    got = []
    s = sg.DictationSession(lambda a: got.append(a) or "x", vad=sg._SileroVad(VAD_PATH, sr))
    for i in range(0, len(audio), 1600):
        s.feed(audio[i:i + 1600])
    s.finish(10)
    if got:  # Silero may reject a synthetic tone entirely
        assert len(got[0]) >= len(voiced)
