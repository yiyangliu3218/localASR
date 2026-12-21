# -*- coding: utf-8 -*-
"""Real-time segmentation.

While Fn is held, microphone chunks are pushed into a ``DictationSession``. A
Silero VAD (via sherpa-onnx) finds the speech and drops the silence between it.

Speech segments are then grouped into *blocks* of about ``FULL_CONTEXT_SECONDS``
(cut at a pause once that much speech has gathered) and each block is recognized
in one pass. Recognizing every short phrase on its
own (cut at each 0.35 s pause, as earlier versions did) is fast but costs a lot of
accuracy, above all for English: the model loses the sentence context, ends every
fragment with a full stop ("I do not have. Level of score 8, but.") and often
writes a lone English fragment in Chinese characters. Long dictations still
overlap with speaking: once a block is full it is recognized in the background,
so on release only the last block (usually under ``FULL_CONTEXT_SECONDS``) is left.
"""
import queue
import threading

import numpy as np

import config
from transcriber import join_segments

_STOP = object()


class _NoVad:
    """Fallback when VAD is unavailable: buffer everything, one segment at the end."""

    window_size = 512

    def __init__(self):
        self._buf = []
        self._done = []

    def accept_waveform(self, x):
        self._buf.append(np.asarray(x, dtype=np.float32))

    def flush(self):
        if self._buf:
            self._done.append(np.concatenate(self._buf))
            self._buf = []

    def empty(self):
        return not self._done

    def pop_segment(self):
        return self._done.pop(0)


class _SileroVad:
    # Silero reports a segment only once it is sure speech started, which clips the
    # onset of the first word ("My English..." -> "English..."). Segments are widened
    # with this much of the surrounding audio.
    PRE_ROLL = 0.3
    POST_ROLL = 0.15

    def __init__(self, model_path, sample_rate):
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = model_path
        cfg.silero_vad.threshold = 0.5
        cfg.silero_vad.min_silence_duration = config.VAD_MIN_SILENCE  # pause that ends a segment
        cfg.silero_vad.min_speech_duration = 0.2
        cfg.silero_vad.max_speech_duration = 20  # force a cut in very long run-on speech
        cfg.sample_rate = sample_rate
        cfg.num_threads = 1
        self.window_size = cfg.silero_vad.window_size
        self._vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self._pre = int(self.PRE_ROLL * sample_rate)
        self._post = int(self.POST_ROLL * sample_rate)
        self._raw = []  # every sample fed, to widen segments with
        self._raw_len = 0
        self._last_end = 0  # end of the previous segment: never overlap it

    def accept_waveform(self, x):
        self._raw.append(np.asarray(x, dtype=np.float32))
        self._raw_len += len(x)
        self._vad.accept_waveform(x)

    def flush(self):
        self._vad.flush()

    def empty(self):
        return self._vad.empty()

    def pop_segment(self):
        front = self._vad.front
        samples = np.array(front.samples, dtype=np.float32)  # copy before pop() frees it
        start, n = int(front.start), len(samples)
        self._vad.pop()
        if len(self._raw) > 1:
            self._raw = [np.concatenate(self._raw)]
        raw = self._raw[0] if self._raw else np.zeros(0, dtype=np.float32)
        lo = max(self._last_end, start - self._pre, 0)
        hi = min(start + n + self._post, self._raw_len)
        if hi - lo < n:  # bookkeeping mismatch: fall back to what the VAD gave us
            return samples
        self._last_end = hi
        return raw[lo:hi].copy()


def make_vad_factory():
    """Returns a zero-arg callable creating a fresh VAD per dictation, or None."""
    try:
        from model_download import SILERO_VAD, ensure_file

        path = ensure_file(config.MODELS_DIR, SILERO_VAD)
        _SileroVad(path, config.SAMPLE_RATE)  # validate once
        return lambda: _SileroVad(path, config.SAMPLE_RATE)
    except Exception as exc:  # sherpa-onnx missing, offline on first run, ...
        print(f"[segmenter] VAD unavailable, falling back to batch mode: {exc}", flush=True)
        return None


class DictationSession:
    """One press-to-release dictation.

    feed() is called from the audio thread and never blocks on the model.
    finish() blocks until all speech has been transcribed and returns the text.
    on_phrase(text) (optional) is called on the worker thread for each recognized block.
    block_seconds: how much speech to recognize in one pass (default
    config.FULL_CONTEXT_SECONDS); 0 recognizes every VAD segment on its own.
    """

    # Silence put back between two speech segments of one block, so the model still
    # hears a short pause there (and can place a comma) without the dead air.
    GAP_SECONDS = 0.2

    def __init__(self, transcribe, vad=None, on_phrase=None, block_seconds=None,
                 sample_rate=None):
        self._transcribe = transcribe
        self._vad = vad if vad is not None else _NoVad()
        self._on_phrase = on_phrase
        sr = sample_rate or config.SAMPLE_RATE
        if block_seconds is None:
            block_seconds = config.FULL_CONTEXT_SECONDS
        self._block_max = int(block_seconds * sr)
        self._gap = np.zeros(int(self.GAP_SECONDS * sr), dtype=np.float32)
        self._block = []
        self._block_len = 0
        self._q = queue.Queue()
        self._parts = []
        self._error = None
        self._pending = np.zeros(0, dtype=np.float32)
        self.samples_fed = 0  # diagnostics: how much audio reached the session
        self.peak = 0.0
        self.segments = 0  # how many speech segments the VAD produced
        self.blocks = 0  # how many recognition passes were run
        self.recorded = [] if config.SAVE_RECORDINGS else None  # raw audio, opt-in
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def feed(self, chunk: np.ndarray):
        chunk = np.asarray(chunk, dtype=np.float32).reshape(-1)
        self.samples_fed += len(chunk)
        if self.recorded is not None:
            self.recorded.append(chunk)
        if len(chunk):
            self.peak = max(self.peak, float(np.abs(chunk).max()))
        self._q.put(chunk)

    def finish(self, timeout: float = None) -> str:
        self._q.put(_STOP)
        self._worker.join(timeout)
        if self._error is not None:
            raise self._error
        return join_segments(self._parts)

    def _drain_segments(self):
        while not self._vad.empty():
            self.segments += 1
            seg = self._vad.pop_segment()
            # Hard cap at twice the target so one pass never gets too long for the model
            if self._block and self._block_len + len(self._gap) + len(seg) > 2 * self._block_max:
                self._flush_block()
            self._block.append(seg)
            self._block_len += len(seg) + (len(self._gap) if len(self._block) > 1 else 0)
            # Segments end at pauses, so a full block is always cut between phrases
            if self._block_len >= self._block_max:
                self._flush_block()

    def _flush_block(self):
        if not self._block:
            return
        pieces = []
        for seg in self._block:
            if pieces:
                pieces.append(self._gap)
            pieces.append(seg)
        self._block, self._block_len = [], 0
        self.blocks += 1
        text = self._transcribe(pieces[0] if len(pieces) == 1 else np.concatenate(pieces))
        if text:
            self._parts.append(text)
            if self._on_phrase is not None:
                self._on_phrase(text)

    def _run(self):
        win = self._vad.window_size
        try:
            while True:
                item = self._q.get()
                if item is _STOP:
                    break
                self._pending = np.concatenate([self._pending, item])
                n = (len(self._pending) // win) * win
                for i in range(0, n, win):
                    self._vad.accept_waveform(self._pending[i:i + win])
                self._pending = self._pending[n:]
                self._drain_segments()
            if len(self._pending):
                self._vad.accept_waveform(self._pending)
            self._vad.flush()
            self._drain_segments()
            self._flush_block()
        except Exception as exc:  # surfaced to the caller of finish()
            self._error = exc
