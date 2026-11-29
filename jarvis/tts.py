"""Jarvis's voice.

Default: Microsoft Edge neural voices through edge-tts (free, online, natural;
en-GB-RyanNeural is the British butler). Fallback: Windows' built-in SAPI
voice, fully offline. Text is split into sentences; the next sentence is
synthesised while the current one plays, and stop() cuts it off instantly.
"""

from __future__ import annotations

import asyncio
import ctypes
import itertools
import os
import queue
import re
import tempfile
import threading
import time
from typing import Callable

_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def clean_for_speech(text: str) -> str:
    """Strip markdown and code so it sounds like speech, not punctuation."""
    text = re.sub(r"```.*?```", " (code omitted) ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)       # [label](url)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"^[#>\-*+\s]+", "", text, flags=re.M)        # headings, bullets
    text = re.sub(r"[*_#|]+", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def split_sentences(text: str) -> list[str]:
    text = clean_for_speech(text)
    if not text:
        return []
    parts = [p.strip() for p in _SENT_RE.split(text) if p.strip()]
    # Merge very short fragments so the voice doesn't stutter.
    merged: list[str] = []
    for p in parts:
        if merged and len(merged[-1]) < 25:
            merged[-1] += " " + p
        else:
            merged.append(p)
    return merged


# ── playback through Windows MCI (plays mp3 with no extra dependencies) ──

_winmm = ctypes.windll.winmm if os.name == "nt" else None
_alias_ids = itertools.count(1)


def _mci(cmd: str) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _winmm.mciSendStringW(cmd, buf, 255, 0)
    return buf.value


class Speaker:
    def __init__(self, engine: str = "edge", voice: str = "en-GB-RyanNeural",
                 rate: str = "+8%", sapi_rate: int = 185,
                 on_start: Callable[[], None] | None = None,
                 on_end: Callable[[], None] | None = None):
        self.engine = engine
        self.voice = voice
        self.rate = rate
        self.sapi_rate = sapi_rate
        self.on_start = on_start or (lambda: None)
        self.on_end = on_end or (lambda: None)
        self._q: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self._generation = 0
        self._speaking = threading.Event()
        self._current_alias: str | None = None
        self._lock = threading.Lock()
        self._sapi = None
        self.last_spoken = ""
        self._recent: list[tuple[float, str]] = []   # (time, sentence) for echo checks
        threading.Thread(target=self._worker, daemon=True, name="tts").start()

    # ── public ──
    @property
    def speaking(self) -> bool:
        return self._speaking.is_set() or not self._q.empty()

    @property
    def recent(self) -> list[str]:
        """Sentences spoken (or queued) in the last 8 seconds."""
        cutoff = time.time() - 8
        self._recent = [r for r in self._recent if r[0] > cutoff]
        return [t for _, t in self._recent]

    def say(self, text: str) -> None:
        gen = self._generation
        for s in split_sentences(text):
            self._q.put((gen, s))

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            while not self._q.empty():
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
            if self._current_alias:
                _mci(f"stop {self._current_alias}")
            if self._sapi is not None:
                try:
                    self._sapi.Speak("", 3)        # async | purge
                except Exception:
                    pass

    def wait_until_done(self, timeout: float = 120) -> None:
        end = time.time() + timeout
        while self.speaking and time.time() < end:
            time.sleep(0.05)

    # ── internals ──
    def _synth_edge(self, text: str) -> str | None:
        import edge_tts

        async def run() -> bytes:
            data = bytearray()
            async for chunk in edge_tts.Communicate(text, self.voice, rate=self.rate).stream():
                if chunk.get("type") == "audio":
                    data += chunk["data"]
            return bytes(data)

        try:
            audio = asyncio.run(run())
        except Exception as e:
            print(f"[tts] edge voice failed ({e}); using the offline voice")
            self.engine = "sapi"
            return None
        if not audio:
            return None
        fd, path = tempfile.mkstemp(suffix=".mp3", prefix="jarvis_")
        with os.fdopen(fd, "wb") as f:
            f.write(audio)
        return path

    def _play_file(self, path: str, gen: int) -> None:
        alias = f"jv{next(_alias_ids)}"
        _mci(f'open "{path}" type mpegvideo alias {alias}')
        self._current_alias = alias
        _mci(f"play {alias}")
        time.sleep(0.05)
        while gen == self._generation:
            mode = _mci(f"status {alias} mode")
            if mode != "playing":
                break
            time.sleep(0.03)
        _mci(f"close {alias}")
        self._current_alias = None
        try:
            os.remove(path)
        except OSError:
            pass

    def _speak_sapi(self, text: str, gen: int) -> None:
        if self._sapi is None:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            self._sapi = win32com.client.Dispatch("SAPI.SpVoice")
            # SAPI rate is -10..10; map words-per-minute-ish to it.
            self._sapi.Rate = max(-10, min(10, int((self.sapi_rate - 170) / 15)))
        self._sapi.Speak(text, 1)                  # async
        while gen == self._generation and not self._sapi.WaitUntilDone(30):
            pass

    def _worker(self) -> None:
        pending: tuple[int, str, str | None] | None = None   # pre-synthesised next
        while True:
            if pending is None:
                gen, text = self._q.get()
                path = self._synth_edge(text) if self.engine == "edge" else None
            else:
                gen, text, path = pending
                pending = None
            if gen != self._generation:
                if path:
                    os.remove(path)
                continue
            if not self._speaking.is_set():
                self._speaking.set()
                self.on_start()
            self.last_spoken = text
            self._recent.append((time.time() + 3, text))   # stays "recent" while it plays
            print(f"[jarvis] {text}")
            if path:
                # Synthesise the next sentence while this one plays.
                nxt: dict = {}
                if not self._q.empty() and self.engine == "edge":
                    def ahead():
                        try:
                            g2, t2 = self._q.get_nowait()
                            nxt["v"] = (g2, t2, self._synth_edge(t2))
                        except queue.Empty:
                            pass
                    th = threading.Thread(target=ahead, daemon=True)
                    th.start()
                else:
                    th = None
                self._play_file(path, gen)
                if th:
                    th.join()
                    pending = nxt.get("v")
            else:
                try:
                    self._speak_sapi(text, gen)
                except Exception as e:
                    print(f"[tts] offline voice failed: {e}")
            if pending is None and self._q.empty():
                time.sleep(0.15)                   # let the room go quiet first
                if self._q.empty():
                    self._speaking.clear()
                    self.on_end()
