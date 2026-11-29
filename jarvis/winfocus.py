"""Remember which window you're in and give it back after Jarvis opens something."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def snapshot() -> tuple[int, tuple[int, int]]:
    """The window you're in and where your mouse pointer is."""
    pt = _Point()
    user32.GetCursorPos(ctypes.byref(pt))
    return user32.GetForegroundWindow(), (pt.x, pt.y)


def restore(state: tuple[int, tuple[int, int]] | None) -> bool:
    """Put focus (and the pointer) back the way they were. True if it worked."""
    if not state:
        return False
    hwnd, (x, y) = state
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.GetForegroundWindow() == hwnd:
        return True
    fg = user32.GetForegroundWindow()
    me = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    for t in {fg_thread, target_thread} - {0, me}:
        if user32.AttachThreadInput(me, t, True):
            attached.append(t)
    try:
        _nudge()                       # Windows only lets the last input source switch focus
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        for t in attached:
            user32.AttachThreadInput(me, t, False)
    user32.SetCursorPos(x, y)
    return user32.GetForegroundWindow() == hwnd


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MouseInput), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _nudge() -> None:
    """A zero-distance mouse move: real input from us, invisible to you."""
    inp = _Input(type=0)
    inp.mi = _MouseInput(0, 0, 0, 0x0001, 0, 0)          # MOUSEEVENTF_MOVE, 0,0
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_Input))
