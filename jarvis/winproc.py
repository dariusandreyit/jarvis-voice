"""Windows process checks.

Never use os.kill(pid, 0) to test a pid on Windows: there, any signal other
than CTRL_C/CTRL_BREAK calls TerminateProcess, so the "check" kills the
process. This module asks the kernel instead.
"""

from __future__ import annotations

import ctypes
import sys

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform != "win32":
        import os
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        # Access denied still means it exists.
        return ctypes.GetLastError() == 5
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        k32.CloseHandle(h)
