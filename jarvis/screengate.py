"""Polite use of your real mouse and keyboard.

Anything Jarvis does through the real mouse/keyboard goes through this gate:

- It waits until you've stopped using the mouse and keyboard for a moment
  (`idle_needed` seconds), up to `wait_max`. If you're still busy, the action
  is refused with a message, so the brain asks "can I borrow the screen?".
- Once in, it holds the screen while steps follow each other, then gives back
  the window you were in and puts the pointer where it was.
- If you touch the mouse or keyboard while he's working, he stops at once and
  leaves the screen to you.
- "Use my screen" grants it outright for a few minutes (no waiting).
"""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes

from . import winfocus


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def last_input_time() -> float:
    """Wall-clock time of the last mouse/keyboard input (anyone's)."""
    li = _LastInput(cbSize=ctypes.sizeof(_LastInput))
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li))
    ago_ms = (ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF
    return time.time() - ago_ms / 1000.0


class ScreenGate:
    HOLD = 4.0               # keep the screen this long between steps before handing back

    def __init__(self, idle_needed: float = 2.0, wait_max: float = 15.0,
                 log=lambda s: None, gaming=lambda: None):
        self.gaming = gaming               # () -> what you're playing, or None
        self.idle_needed = idle_needed
        self.wait_max = wait_max
        self.log = log
        self.granted_until = 0.0
        self._lease: tuple | None = None   # your window + pointer, to give back
        self._keep_focus = False           # the action meant to change windows (open an app)
        self._ours_until = 0.0             # input before this is ours, not yours
        self.last_action = 0.0
        self._task: asyncio.Task | None = None

    # ── you ──
    def user_idle_for(self) -> float:
        t = last_input_time()
        if t <= self._ours_until + 0.25:
            return float("inf")          # the last input was Jarvis's own
        return time.time() - t

    def grant(self, minutes: float) -> None:
        self.granted_until = time.time() + minutes * 60

    @property
    def granted(self) -> bool:
        return time.time() < self.granted_until

    # ── Jarvis ──
    async def acquire(self, what: str = "use the screen") -> str | None:
        """None when Jarvis may act now; otherwise a message for the brain."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._watch())
        if self.granted:                   # "use my screen" beats everything
            if self._lease is None:
                self._lease = winfocus.snapshot()
            return None
        end = time.time() + self.wait_max
        game = self.gaming()
        while game:                        # hard rule: never while you're in a game
            if time.time() > end:
                self._lease = None
                return (f"The user is in a game ({game}), so I didn't {what}: I never touch "
                        "their mouse or keyboard while they play. Tell them you'll need their "
                        "screen for a few seconds once they're out of the game. Only if they "
                        "say to do it now anyway, call use_my_screen and try again.")
            await asyncio.sleep(0.5)
            game = self.gaming()
        if self._lease is not None:
            return None
        while self.user_idle_for() < self.idle_needed:
            if time.time() > end:
                return (f"The user is actively using the mouse/keyboard, so I didn't {what}. "
                        "Ask them: 'I need your screen for a few seconds, OK?' If they say yes, "
                        "call use_my_screen and try again.")
            await asyncio.sleep(0.25)
        self._lease = winfocus.snapshot()
        self._keep_focus = False
        return None

    def done(self, keep_focus: bool = False) -> None:
        """Call right after each real mouse/keyboard action."""
        now = time.time()
        self.last_action = now
        self._ours_until = now
        if keep_focus:
            self._keep_focus = True

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            if self._lease is None:
                continue
            now = time.time()
            if not self.granted and (last_input_time() > self._ours_until + 0.4
                                     or self.gaming()):
                # You grabbed the mouse or keyboard: it's yours, he backs off.
                self._lease = None
                self.log("(you took the screen back; I've stopped)")
                continue
            if now - self.last_action > self.HOLD:
                lease, self._lease = self._lease, None
                if not self._keep_focus:
                    winfocus.restore(lease)
                    self._ours_until = time.time()
                self._keep_focus = False
