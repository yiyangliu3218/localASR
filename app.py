# -*- coding: utf-8 -*-
"""Menu bar app for local speech-to-text dictation.

Hold the Fn key to speak; speech is transcribed locally (SenseVoice or mlx-whisper)
phrase by phrase while you talk, and on release the text is typed at the cursor. If no editable cursor
is found, fall back to the clipboard.
"""
import fcntl
import os
import threading
import time
import wave

import numpy as np

import rumps
from AppKit import NSApplication, NSApplicationActivationPolicyAccessory, NSEvent
from ApplicationServices import AXIsProcessTrusted, AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
from Foundation import NSDistributedNotificationCenter, NSOperationQueue
from Quartz import CGPreflightListenEventAccess, CGRequestListenEventAccess

import config
from audio_recorder import AudioRecorder
from hotkey_listener import FnHotkeyListener
from segmenter import DictationSession, make_vad_factory
from text_output import output_text
from transcriber import Transcriber

ICON_LOADING = "⏳"
ICON_READY = "🎙"
ICON_RECORDING = "🔴"
ICON_TRANSCRIBING = "⌛"
ICON_ERROR = "⚠️"


def run_on_main(fn):
    NSOperationQueue.mainQueue().addOperationWithBlock_(fn)


def notify(title, subtitle, message):
    print(f"[通知] {subtitle}: {message}", flush=True)
    if config.SHOW_NOTIFICATIONS:
        run_on_main(lambda: rumps.notification(title, subtitle, message))


class DictationApp(rumps.App):
    def __init__(self):
        # Hide the Dock icon; this only lives in the menu bar
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )

        super().__init__("WhisperDictation", title=ICON_LOADING, quit_button="退出")
        self.menu = ["模型加载中…"]
        self.recorder = AudioRecorder()
        self.transcriber = None
        self._vad_factory = None
        self._model_error = None
        self._max_duration_timer = None
        self._session = None
        self._state_lock = threading.Lock()  # guards _session / _max_duration_timer
        # Models are not thread-safe and a second concurrent inference only slows
        # both down: every transcription goes through this lock.
        self._model_lock = threading.Lock()

        self.overlay = None
        if config.SHOW_OVERLAY:
            try:
                from overlay import Overlay

                self.overlay = Overlay()
            except Exception as exc:  # the HUD is cosmetic; never block dictation on it
                print(f"[overlay] disabled: {exc!r}", flush=True)

        self.listener = FnHotkeyListener(self.on_fn_press, self.on_fn_release)
        self._permission_timer = None
        self._permission_state = None
        self._start_listener()
        if not self._listener_complete():
            request_permissions()
            # Pick the permissions up as soon as they're switched on, no restart needed
            self._permission_timer = rumps.Timer(self._on_permission_tick, 2)
            self._permission_timer.start()

        # Opening LocalASR.app again (Launchpad / Spotlight / Dock) while it's running
        # pops this menu up at the mouse: the menu bar icon is easy to lose on a
        # crowded menu bar, especially behind the notch.
        self._reopen_observer = NSDistributedNotificationCenter.defaultCenter() \
            .addObserverForName_object_queue_usingBlock_(
                REOPEN_NOTIFICATION, None, NSOperationQueue.mainQueue(),
                lambda note: self.show_menu_at_mouse())

        threading.Thread(target=self._load_model, daemon=True).start()

    def _listener_complete(self):
        return self.listener.active and (self.listener.intercepting or not config.SUPPRESS_FN_SYSTEM_ACTION)

    def _start_listener(self, alert=True):
        try:
            self.listener.start()
            if self.title == ICON_ERROR and self._model_error is None:
                self.title = ICON_READY if self.transcriber else ICON_LOADING
        except RuntimeError as e:
            self.title = ICON_ERROR
            if alert:
                rumps.alert("需要权限", str(e))

    def _on_permission_tick(self, timer):
        state = (bool(AXIsProcessTrusted()), bool(CGPreflightListenEventAccess()))
        changed, self._permission_state = state != self._permission_state, state
        accessibility, listen = state
        if changed and ((accessibility and not self.listener.intercepting)
                        or (listen and not self.listener.active)):
            print(f"[hotkey] permission granted (accessibility={bool(accessibility)}); "
                  "restarting the Fn listener", flush=True)
            self._start_listener(alert=False)
        if self._listener_complete():
            print("[hotkey] Fn listener fully enabled", flush=True)
            timer.stop()

    def show_menu_at_mouse(self):
        print("[app] reopened: showing the menu at the mouse", flush=True)
        try:
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            self._menu._menu.popUpMenuPositioningItem_atLocation_inView_(
                None, NSEvent.mouseLocation(), None)
        except Exception as exc:
            print(f"[app] could not show the menu: {exc!r}", flush=True)

    def _load_model(self):
        print(f"[app] loading engine {config.ENGINE!r} (models dir: {config.MODELS_DIR})", flush=True)
        try:
            transcriber = Transcriber()
            vad_factory = make_vad_factory() if config.STREAMING else None
        except Exception as exc:
            # Bind the message now: Python deletes `exc` when the except block
            # ends, so a lambda referencing it would raise NameError later.
            message = f"{type(exc).__name__}: {exc}"
            print(f"[app] model failed to load: {message}", flush=True)
            run_on_main(lambda: self._show_model_error(message))
            return

        self._vad_factory = vad_factory
        self.transcriber = transcriber
        print("[app] ready - hold Fn to dictate", flush=True)
        run_on_main(self._show_ready)

    def _show_ready(self):
        if self.title != ICON_ERROR:
            self.title = ICON_READY
        self.menu.clear()
        self.menu.add(rumps.MenuItem("按住 Fn 说话，松开自动输入到光标处"))
        mode = "实时分段" if self._vad_factory else "整段"
        self.menu.add(rumps.MenuItem(f"引擎: {self.transcriber.backend.name} ({mode})"))
        self._add_engine_menu()

    def _add_engine_menu(self):
        if not config.MENU_ENGINES:
            return
        self.menu.add(rumps.separator)
        for key, label in config.MENU_ENGINES.items():
            item = rumps.MenuItem(label, callback=lambda sender, k=key: self._on_pick_engine(k))
            item.state = int(key == config.ENGINE)
            self.menu.add(item)

    def _on_pick_engine(self, engine):
        if engine == config.ENGINE and self.transcriber is not None:
            return
        print(f"[app] switching engine to {engine!r}", flush=True)
        config.save_setting("ENGINE", engine)
        self._on_reload_model(None)

    def _show_model_error(self, message: str):
        self._model_error = message
        self.title = ICON_ERROR
        self.menu.clear()
        self.menu.add(rumps.MenuItem("模型加载失败"))
        self.menu.add(rumps.MenuItem("查看错误", callback=self._on_view_model_error))
        self.menu.add(rumps.MenuItem("重新加载模型", callback=self._on_reload_model))
        self._add_engine_menu()

    def _on_view_model_error(self, sender):
        rumps.alert("模型加载失败", self._model_error or "未知错误")

    def _on_reload_model(self, sender):
        with self._model_lock:  # don't drop a model while it is still decoding
            self.transcriber = None
        self._model_error = None
        self.title = ICON_LOADING
        self.menu.clear()
        self.menu.add(rumps.MenuItem("模型加载中…"))
        threading.Thread(target=self._load_model, daemon=True).start()

    def _hud(self, method, *args):
        """Calls an Overlay method on the main thread; a HUD failure only logs."""
        if self.overlay is None:
            return

        def call():
            try:
                getattr(self.overlay, method)(*args)
            except Exception as exc:
                print(f"[overlay] {method} failed: {exc!r}", flush=True)

        run_on_main(call)

    def _transcribe(self, audio):
        with self._model_lock:
            if self.transcriber is None:  # engine is being switched / reloaded
                return ""
            return self.transcriber.transcribe(audio)

    def _type_phrase_live(self, text):
        output_text(text, auto_type=True, always_copy=False)

    def on_fn_press(self):
        if self.transcriber is None:
            return
        with self._state_lock:
            if self._session is not None:  # still recording (e.g. missed release)
                return
            vad = self._vad_factory() if self._vad_factory else None
            live = self._type_phrase_live if (config.TYPE_WHILE_SPEAKING and config.AUTO_TYPE) else None
            session = DictationSession(self._transcribe, vad=vad, on_phrase=live)
            try:
                self.recorder.start(on_chunk=session.feed)
            except Exception as exc:
                session.finish()
                notify("语音转文字", "无法打开麦克风", str(exc))
                return
            self._session = session
            # Safety net: auto-finish once the max duration is hit instead of
            # waiting forever for the Fn release event (which can occasionally
            # get dropped when the system is busy, leaving the icon stuck)
            self._max_duration_timer = threading.Timer(
                config.MAX_RECORD_SECONDS + 1, self._on_max_duration
            )
            self._max_duration_timer.daemon = True
            self._max_duration_timer.start()
        run_on_main(lambda: setattr(self, "title", ICON_RECORDING))
        self._hud("show_recording", lambda: self.recorder.level)

    def _on_max_duration(self):
        self.on_fn_release(True)

    def on_fn_release(self, valid: bool):
        t_release = time.time()
        with self._state_lock:
            session, self._session = self._session, None
            if self._max_duration_timer is not None:
                self._max_duration_timer.cancel()
                self._max_duration_timer = None
            if session is None:  # already handled (timer + real release race)
                return
            self.recorder.stop()
        if not valid:
            # Too-short tap: let the session wind down in the background, drop the text
            threading.Thread(target=session.finish, daemon=True).start()
            run_on_main(lambda: setattr(self, "title", ICON_READY))
            self._hud("hide")
            return
        run_on_main(lambda: setattr(self, "title", ICON_TRANSCRIBING))
        self._hud("show_transcribing")
        threading.Thread(
            target=self._finish_and_output, args=(session, t_release), daemon=True
        ).start()

    def _finish_and_output(self, session, t_release):
        result = "empty"
        try:
            text = session.finish()
            t1 = time.time()
            if config.TYPE_WHILE_SPEAKING and config.AUTO_TYPE:
                # Phrases were already typed live; only handle the clipboard here
                if text and config.ALWAYS_COPY_TO_CLIPBOARD:
                    output_text(text, auto_type=False)
            else:
                result = output_text(
                    text, auto_type=config.AUTO_TYPE, always_copy=config.ALWAYS_COPY_TO_CLIPBOARD
                )
            print(
                f"[计时] 松开->识别完成: {t1 - t_release:.2f}s, "
                f"松开到出字总计: {time.time() - t_release:.2f}s",
                flush=True,
            )
            print(
                f"[诊断] 录音 {session.samples_fed / config.SAMPLE_RATE:.1f}s, "
                f"峰值音量 {session.peak:.3f}, 语音段 {session.segments}, "
                f"识别块 {session.blocks}, 文字: {text!r}",
                flush=True,
            )
            if session.recorded:
                save_recording(session.recorded, text)
            if not text.strip():
                result = "nothing_heard"
        except Exception as exc:  # never leave the icon stuck on ⌛
            print(f"[错误] 转录失败: {exc!r}", flush=True)
            notify("语音转文字", "转录失败", str(exc))
        finally:
            run_on_main(lambda: setattr(self, "title", ICON_READY))
            self._hud("hide")
        if result == "nothing_heard":
            notify("语音转文字", "没有识别到语音", "请按住 Fn 后再说话，说完再松开")
        elif result == "clipboard_only":
            notify("语音转文字", "未开启自动输入", "已复制到剪贴板，请手动粘贴 (Cmd+V)")
        elif result == "typed_and_clipboard":
            notify("语音转文字", "未找到可编辑光标", "已尝试输入，同时也复制到了剪贴板 (Cmd+V) 备用")


def save_recording(chunks, text, directory=None):
    """Writes one dictation as <timestamp>.wav plus its text to <timestamp>.txt."""
    directory = directory or config.RECORDINGS_DIR
    try:
        os.makedirs(directory, exist_ok=True)
        stem = os.path.join(directory, time.strftime("%Y%m%d-%H%M%S"))
        pcm = (np.clip(np.concatenate(chunks), -1, 1) * 32767).astype(np.int16)
        with wave.open(stem + ".wav", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(config.SAMPLE_RATE)
            w.writeframes(pcm.tobytes())
        with open(stem + ".txt", "w", encoding="utf-8") as f:
            f.write(text + "\n")
        return stem
    except Exception as exc:  # diagnostics only; never break dictation
        print(f"[app] could not save recording: {exc!r}", flush=True)


REOPEN_NOTIFICATION = "local.localasr.reopen"


def request_permissions():
    """Asks macOS for the permissions the Fn listener needs. Each call shows the
    system prompt (only while the permission is missing) and adds LocalASR to the
    list in System Settings, so the user only has to flip the switch."""
    if not AXIsProcessTrusted():
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    if not CGPreflightListenEventAccess():
        CGRequestListenEventAccess()


LOCK_PATH = os.path.expanduser("~/.cache/localasr/app.lock")
_lock_file = None


def acquire_single_instance(path=LOCK_PATH):
    """True if no other LocalASR is running. Two copies would both grab Fn and type
    every dictation twice (e.g. the login item plus a manual launch). The lock is held
    for the life of the process and released by the OS when it exits."""
    global _lock_file
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_file = f
    return True


def main():
    if not acquire_single_instance():
        print("[app] already running; asking it to show its menu", flush=True)
        NSDistributedNotificationCenter.defaultCenter() \
            .postNotificationName_object_userInfo_deliverImmediately_(
                REOPEN_NOTIFICATION, None, None, True)
        return 0
    DictationApp().run()


if __name__ == "__main__":
    main()
