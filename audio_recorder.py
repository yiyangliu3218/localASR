# -*- coding: utf-8 -*-
"""Microphone recorder that opens the input stream on demand.

The mic stream is only opened while actually recording, so macOS's orange
menu bar recording indicator lights up only while the hotkey is held down
and turns off on release, instead of the mic staying open the whole time.
"""
import threading

import numpy as np
import sounddevice as sd

from config import CHANNELS, MAX_RECORD_SECONDS, SAMPLE_RATE


class AudioRecorder:
    def __init__(self):
        self._frames = []
        self._num_frames = 0
        self._lock = threading.Lock()
        self._recording = False
        self._stream = None
        self._on_chunk = None
        self._max_frames = SAMPLE_RATE * MAX_RECORD_SECONDS
        self.level = 0.0  # RMS of the latest block, for the on-screen level meter

    def _callback(self, indata, frames, time_info, status):
        # Runs on PortAudio's real-time thread: keep it cheap, never block.
        with self._lock:
            if not self._recording:
                return
            room = self._max_frames - self._num_frames
            chunk = indata[:room, 0].copy()  # mono float32, capped at the max length
            if len(chunk):
                self.level = float(np.sqrt(np.mean(np.square(chunk))))
            self._frames.append(chunk)
            self._num_frames += len(chunk)
            if self._num_frames >= self._max_frames:
                self._recording = False
            on_chunk = self._on_chunk
        if on_chunk is not None and len(chunk):
            on_chunk(chunk)

    def start(self, on_chunk=None):
        """on_chunk(np.ndarray) is called from the audio thread for every block."""
        with self._lock:
            if self._recording:
                return
            self._frames = []
            self._num_frames = 0
            self._on_chunk = on_chunk
            self.level = 0.0
            self._recording = True
        try:
            try:
                self._stream = self._open_stream()
            except Exception as exc:
                # PortAudio caches the device list from when it started, so after the
                # default mic changes (AirPods connect / disconnect, a USB mic, ...) it
                # fails with "Internal PortAudio error -9986". Re-scan and try again.
                print(f"[audio] opening the mic failed ({exc}); re-scanning devices", flush=True)
                sd._terminate()
                sd._initialize()
                self._stream = self._open_stream()
        except Exception:
            with self._lock:
                self._recording = False
            self._stream = None
            raise

    def _open_stream(self):
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="float32",
            blocksize=int(SAMPLE_RATE * 0.05),  # 50 ms blocks -> low segmentation lag
            callback=self._callback,
        )
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    def stop(self) -> np.ndarray:
        with self._lock:
            self._recording = False
            frames = self._frames
            self._frames = []
            self._on_chunk = None
            self.level = 0.0
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
        if not frames:
            return np.zeros((0,), dtype=np.float32)
        return np.concatenate(frames)
