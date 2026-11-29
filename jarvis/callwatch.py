"""Is the user in a voice call? Which apps are recording from the microphone right now.

Uses Windows' audio sessions on every active capture device: an app whose
session is "active" is streaming from a mic this moment (Discord in a voice
channel, Teams/Zoom in a meeting...). Checked every couple of seconds in the
background; cheap.
"""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes

CALL_APPS_DEFAULT = ["discord", "teams", "ms-teams", "zoom", "slack", "skype", "whatsapp",
                     "telegram", "signal", "webex", "ciscocollabhost", "guilded", "element",
                     "mumble", "teamspeak", "ts3client"]

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]


def _exe_name(pid: int) -> str:
    h = _k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        _k32.CloseHandle(h)


def apps_recording() -> set[str]:
    """Executable names (lowercase) of apps actively capturing from any microphone."""
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator
    from pycaw.pycaw import IAudioSessionControl2, IAudioSessionManager2

    comtypes.CoInitialize()
    out: set[str] = set()
    me = os.getpid()
    try:
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                         comtypes.CLSCTX_INPROC_SERVER)
        devices = enum.EnumAudioEndpoints(1, 1)            # capture, active
        for i in range(devices.GetCount()):
            mgr = devices.Item(i).Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None) \
                .QueryInterface(IAudioSessionManager2)
            sessions = mgr.GetSessionEnumerator()
            for j in range(sessions.GetCount()):
                ctl = sessions.GetSession(j).QueryInterface(IAudioSessionControl2)
                pid = ctl.GetProcessId()
                if pid and pid != me and ctl.GetState() == 1:   # AudioSessionStateActive
                    name = _exe_name(pid)
                    if name:
                        out.add(name)
    finally:
        comtypes.CoUninitialize()
    return out


class CallWatcher:
    """Keeps `in_call` (and which app) up to date in the background."""

    def __init__(self, call_apps: list[str] | None = None, interval: float = 2.0):
        self.call_apps = [a.lower() for a in (call_apps or CALL_APPS_DEFAULT)]
        self.interval = interval
        self.in_call = False
        self.app = ""
        self._stop = threading.Event()

    def check(self) -> None:
        try:
            names = apps_recording()
        except Exception as e:
            print(f"[callwatch] {e}")
            return
        hit = next((n for n in sorted(names) if any(a in n for a in self.call_apps)), "")
        self.in_call, self.app = bool(hit), hit.removesuffix(".exe")

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check()
            self._stop.wait(self.interval)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="callwatch").start()

    def stop(self) -> None:
        self._stop.set()
