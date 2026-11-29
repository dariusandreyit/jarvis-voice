"""Launching apps without the Start menu, and knowing when you're in a game.

Apps: Windows keeps a list of everything installed (the same list the Start
menu shows) in the shell folder "shell:AppsFolder". We read it once (under a
second), match the name you said, and launch the app directly. No key presses,
no Start menu over your screen. By default the app opens behind whatever
you're in: if it grabs the foreground, your window is put straight back.

Games: Windows itself reports when a full-screen game (Direct3D) or another
full-screen app is running. We also match the foreground window against a list
of game names, so a windowed Minecraft counts too.
"""

from __future__ import annotations

import ctypes
import difflib
import os
import re
import shutil
import threading
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

_cache: dict = {"t": 0.0, "apps": []}
_lock = threading.Lock()
_SKIP = re.compile(r"\b(uninstall|uninstaller|readme|help|documentation|release notes|"
                   r"website|manual|license)\b", re.I)


_ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code",
            "explorer": "file explorer", "files": "file explorer", "calc": "calculator",
            "teams": "microsoft teams", "word": "word", "excel": "excel", "obs": "obs studio",
            "terminal": "terminal", "task manager": "task manager"}


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())


def installed_apps(max_age: float = 600.0) -> list[tuple[str, str]]:
    """(name, launch id) for every app in the Start menu's list. Cached."""
    with _lock:
        if _cache["apps"] and time.time() - _cache["t"] < max_age:
            return _cache["apps"]
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            folder = win32com.client.Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
            apps = []
            for it in folder.Items():
                name, path = (it.Name or "").strip(), (it.Path or "").strip()
                if name and path and not _SKIP.search(name):
                    apps.append((name, path))
        finally:
            pythoncom.CoUninitialize()
        _cache.update(t=time.time(), apps=apps)
        return apps


def find_app(said: str, apps: list[tuple[str, str]] | None = None
             ) -> tuple[tuple[str, str] | None, list[str]]:
    """Best match for what you said, plus a few near misses (names) if none fits."""
    apps = installed_apps() if apps is None else apps
    q = _norm(said)
    q = re.sub(r"^(the|my)\s+", "", q)
    q = re.sub(r"\s+(app|application|program)$", "", q)
    if not q:
        return None, []
    q = _ALIASES.get(q, q)
    raw = said.strip().lower()
    named = [(_norm(n), (n, p)) for n, p in apps]
    exact = [a for a in apps if a[0].lower() == raw] + [a for n, a in named if n == q]
    if exact:
        return exact[0], []
    starts = sorted((a for n, a in named if n.startswith(q + " ")), key=lambda a: len(a[0]))
    if starts:
        return starts[0], []
    words = sorted((a for n, a in named if re.search(rf"\b{re.escape(q)}\b", n)),
                   key=lambda a: len(a[0]))
    if words:
        return words[0], []
    close = difflib.get_close_matches(q, [n for n, _ in named], n=3, cutoff=0.75)
    if close:
        best = next(a for n, a in named if n == close[0])
        if difflib.SequenceMatcher(None, q, close[0]).ratio() >= 0.85:
            return best, []
        return None, [next(a for n, a in named if n == c)[0] for c in close]
    return None, []


def _launch(app_id: str) -> None:
    if os.path.isabs(app_id) and os.path.exists(app_id):
        os.startfile(app_id)
    else:
        os.startfile("shell:AppsFolder\\" + app_id)


def open_app(name: str, bring_to_front: bool = False) -> str:
    """Launch an installed app directly (never the Start menu).

    bring_to_front=False: it opens behind your window; if it grabs focus anyway,
    your window is given back for the next few seconds.
    """
    from . import winfocus
    found, near = find_app(name)
    before = winfocus.snapshot()
    if found is None:
        exe = shutil.which(name.strip())
        if not exe:
            if near:
                return f"no app called {name!r}. Close matches: {', '.join(near)}"
            return f"no installed app called {name!r}"
        label, launch = name.strip(), (lambda: os.startfile(exe))
    else:
        label, launch = found[0], (lambda: _launch(found[1]))
    try:
        launch()
    except OSError as e:
        return f"couldn't open {label}: {e}"
    if not bring_to_front:
        threading.Thread(target=_keep_yours, args=(before,), daemon=True).start()
        return f"opening {label} in the background"
    return f"opening {label}"


def _keep_yours(before, seconds: float = 8.0) -> None:
    """Give your window back if a freshly launched app steals the foreground."""
    from . import winfocus
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(0.2)
        fg = user32.GetForegroundWindow()
        if fg and fg != before[0] and user32.IsWindow(before[0]):
            winfocus.restore(before)     # keep watching: a splash, then the real window


# ── are you in a game? ──

QUNS_BUSY, QUNS_D3D, QUNS_PRESENTATION = 2, 3, 4


def _notification_state() -> int:
    s = ctypes.c_int(0)
    try:
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(s))
    except Exception:
        return 0
    return s.value


def foreground() -> tuple[str, str]:
    """(window title, exe name) of the window you're in."""
    h = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(h, buf, 300)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    exe = ""
    hp = kernel32.OpenProcess(0x1000, False, pid.value)      # QUERY_LIMITED_INFORMATION
    if hp:
        try:
            size = wintypes.DWORD(520)
            path = ctypes.create_unicode_buffer(520)
            if kernel32.QueryFullProcessImageNameW(hp, 0, path, ctypes.byref(size)):
                exe = os.path.basename(path.value).lower()
        finally:
            kernel32.CloseHandle(hp)
    return buf.value, exe


def gaming(games: list[str] | None = None) -> str | None:
    """What you're playing (a short label), or None if you're not in a game."""
    title, exe = foreground()
    low = f"{title} {exe}".lower()
    for g in games or []:
        if g and g.lower() in low:
            return title.split(" - ")[0].strip() or g
    state = _notification_state()
    # D3D full screen is a game. "Busy" is any full-screen app, which only counts if
    # the window you're in really fills the monitor (not Discord on top of it).
    if state == QUNS_D3D or (state == QUNS_BUSY and _fills_monitor()):
        return title.split(" - ")[0].strip() or "a full-screen app"
    return None


class _MonInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def _fills_monitor() -> bool:
    h = user32.GetForegroundWindow()
    if not h:
        return False
    r = wintypes.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    mi = _MonInfo(cbSize=ctypes.sizeof(_MonInfo))
    user32.GetMonitorInfoW(user32.MonitorFromWindow(h, 2), ctypes.byref(mi))
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
