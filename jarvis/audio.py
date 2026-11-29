"""Microphone capture and utterance detection.

Audio is read continuously at 16 kHz in 32 ms frames. A small neural voice
detector (Silero, shipped with faster-whisper) scores every frame for human
speech, so game audio, music, fans and keyboard noise don't count as talking
and quiet words in a noisy room still do. A pause of `silence_seconds` ends
an utterance. If the detector can't load, a loudness-based fallback is used.

While Jarvis talks, only speech clearly louder than his own voice in the mic
counts (barge-in); the caller double-checks the words against what he said.
"""

from __future__ import annotations

import collections
import queue
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

RATE = 16000
FRAME = 512                     # 32 ms, what the voice detector expects
FRAME_S = FRAME / RATE


class SpeechDetector:
    """Streaming Silero VAD: speech probability for each 512-sample frame."""

    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self._session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._ctx = np.zeros(64, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = np.concatenate([self._ctx, frame.astype(np.float32)])[None, :]
        out, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._ctx = frame[-64:].astype(np.float32)
        return float(np.asarray(out).reshape(-1)[0])


class Listener:
    def __init__(self, on_utterance: Callable[[np.ndarray, bool, bool, float], None],
                 device=None, silence_seconds: float = 1.3,
                 max_seconds: float = 45.0, sensitivity: float = 2.6,
                 on_level: Callable[[float, bool], None] | None = None,
                 barge_in: bool = True,
                 on_speech_start: Callable[[bool, float], None] | None = None,
                 on_discard: Callable[[], None] | None = None,
                 turn=None, quick_pause: float = 0.45, long_pause: float = 2.4):
        """on_utterance(audio, forced, during_speech, started_at, finished).

        forced: the hotkey was pressed. during_speech: it started while Jarvis
        was talking (it may be his own voice through the speakers; the caller
        checks the words). started_at: when the speech began. finished: Smart
        Turn's chance that you'd finished (None without it).
        on_speech_start(during_speech, t) fires the moment you start talking.

        With a turn detector, a short pause (quick_pause) is enough when you SOUND
        finished; when you sound mid-thought he waits up to long_pause instead.
        Without one, every utterance ends after silence_seconds.
        """
        self.turn = turn
        self.quick_frames = max(1, int(quick_pause / FRAME_S))
        self.long_frames = int(long_pause / FRAME_S)
        self.on_utterance = on_utterance
        self.on_speech_start = on_speech_start or (lambda during, t: None)
        self.on_discard = on_discard or (lambda: None)       # it was only a noise
        self.device = device
        self.silence_frames = int(silence_seconds / FRAME_S)
        self.max_frames = int(max_seconds / FRAME_S)
        self.sensitivity = sensitivity
        self.barge_in = barge_in
        self.on_level = on_level or (lambda lvl, speech: None)
        self.muted = threading.Event()          # set while Jarvis speaks
        self.paused = threading.Event()         # set by "stop listening"
        self._forced = threading.Event()        # hotkey pressed: next utterance is for Jarvis
        self._frames: "queue.Queue[np.ndarray]" = queue.Queue()
        self._noise = 0.004
        self._speak_floor = 0.01                # how loud Jarvis sounds in the mic
        self._stop = threading.Event()
        try:
            self.vad: SpeechDetector | None = SpeechDetector()
        except Exception as e:
            print(f"[audio] voice detector unavailable ({e}); using loudness only")
            self.vad = None

    def force_next(self) -> None:
        self._forced.set()

    def _callback(self, indata, frames, t, status):
        self._frames.put(indata[:, 0].copy())

    def _is_speech(self, frame: np.ndarray, rms: float, speaking: bool, active: bool) -> bool:
        if speaking:
            # His own voice is speech too: only clearly louder speech is you.
            if rms < max(self._speak_floor * 1.8, 0.006):
                return False
        if self.vad is not None:
            p = self.vad(frame)
            # Hysteresis: harder to start an utterance than to stay in one.
            return p > (0.6 if speaking else 0.5 if not active else 0.3) and rms > 0.0015
        return rms > max(self._noise * self.sensitivity, 0.006)

    def _loop(self) -> None:
        pre = collections.deque(maxlen=10)       # ~320 ms of audio before speech starts
        active = False
        buf: list[np.ndarray] = []
        speech_run = quiet_run = voiced = 0
        asked = None                             # Smart Turn's answer for the current pause
        started_at = 0.0
        during = False
        while not self._stop.is_set():
            try:
                frame = self._frames.get(timeout=0.5)
            except queue.Empty:
                continue
            speaking = self.muted.is_set()
            if (speaking and not self.barge_in) or (self.paused.is_set() and not self._forced.is_set()):
                active, buf, speech_run = False, [], 0
                pre.clear()
                continue
            rms = float(np.sqrt(np.mean(frame * frame)) + 1e-9)
            if speaking and not active:
                self._speak_floor = 0.95 * self._speak_floor + 0.05 * rms
            is_speech = self._is_speech(frame, rms, speaking, active)
            self.on_level(rms, active)
            if not active:
                if not speaking and not is_speech:
                    self._noise = 0.97 * self._noise + 0.03 * min(rms, self._noise * 4)
                pre.append(frame)
                speech_run = speech_run + 1 if is_speech else 0
                if speech_run >= (5 if speaking else 3):
                    active, buf, quiet_run, voiced = True, list(pre), 0, speech_run
                    asked = None
                    started_at = time.time() - len(pre) * FRAME_S
                    during = speaking
                    try:
                        self.on_speech_start(during, started_at)
                    except Exception as e:
                        print(f"[audio] speech-start handler failed: {e}")
            else:
                buf.append(frame)
                if is_speech:
                    quiet_run = 0
                    voiced += 1
                    asked = None                 # a new pause gets a fresh look
                else:
                    quiet_run += 1
                done = len(buf) >= self.max_frames
                if self.turn is not None and voiced * FRAME_S >= 0.3:
                    if quiet_run == self.quick_frames and asked is None:
                        try:
                            asked = self.turn.finished(np.concatenate(buf))
                        except Exception as e:
                            print(f"[audio] turn check failed: {e}")
                            asked = 0.5
                    finished = asked
                    done = done or (asked is not None and asked >= 0.5) \
                        or quiet_run >= self.long_frames
                else:
                    finished = None
                    done = done or quiet_run >= self.silence_frames
                if done:
                    audio = np.concatenate(buf)
                    active, buf, speech_run = False, [], 0
                    pre.clear()
                    if self.vad is not None:
                        self.vad.reset()
                    forced = self._forced.is_set()
                    self._forced.clear()
                    if voiced * FRAME_S >= 0.3:
                        threading.Thread(target=self.on_utterance,
                                         args=(audio, forced, during, started_at, finished,
                                               quiet_run * FRAME_S),
                                         daemon=True).start()
                    else:
                        self.on_discard()

    def start(self) -> None:
        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                                      blocksize=FRAME, device=self.device,
                                      callback=self._callback)
        self._stream.start()
        threading.Thread(target=self._loop, daemon=True, name="listener").start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass


def chime(kind: str = "ok") -> None:
    """A tiny sound so you know Jarvis heard you, without talking over you."""
    import winsound
    tones = {"ok": [(880, 70)], "wake": [(660, 60), (990, 80)], "error": [(330, 150)],
             "close": [(740, 70), (520, 110)]}
    def play():
        for f, d in tones.get(kind, tones["ok"]):
            winsound.Beep(f, d)
    threading.Thread(target=play, daemon=True).start()


def start_hotkey(combo: str, callback: Callable[[], None]):
    """Global hotkey (e.g. '<ctrl>+<alt>+j'). Returns the listener or None."""
    try:
        from pynput import keyboard
        h = keyboard.GlobalHotKeys({combo: callback})
        h.daemon = True
        h.start()
        return h
    except Exception as e:
        print(f"[hotkey] couldn't register {combo}: {e}")
        return None
