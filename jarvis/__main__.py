"""python -m jarvis   (or double-click start-jarvis.bat)"""

from __future__ import annotations

import argparse
import os
import sys

from .config import load


def preflight(cfg) -> None:
    if cfg.use_subscription_only:
        # Claude Code prefers an API key over your login when both exist, and
        # would silently bill the key. Hide any key so it uses your subscription.
        for k in list(os.environ):
            if k.startswith("ANTHROPIC_") or k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
                os.environ.pop(k, None)
    ensure_login()


def claude_exe() -> str:
    from pathlib import Path

    import claude_agent_sdk
    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude.exe"
    return str(bundled) if bundled.exists() else "claude"


def ensure_login() -> None:
    """Jarvis's Claude engine needs its own sign-in (the desktop app keeps its own)."""
    import json
    import subprocess
    exe = claude_exe()
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=60)
        logged_in = json.loads(out.stdout or "{}").get("loggedIn", False)
    except Exception as e:
        print(f"! Couldn't check the Claude login ({e}).")
        return
    if logged_in:
        return
    if sys.stdout is None or not sys.stdin or not sys.stdin.isatty():
        # Started from a shortcut with no console. Say what's happening first, then open
        # a sign-in window just this once (Claude's login needs one for its code prompt).
        import ctypes
        ok = ctypes.windll.user32.MessageBoxW(
            None, "Jarvis talks to Claude, so he needs you to sign in to your Claude account "
                  "once.\n\nClick OK, then sign in in the browser that opens. If it asks for a "
                  "code, paste it into the small window.", "Jarvis: one-time sign-in", 0x41)
        if ok != 1:                        # Cancel
            raise SystemExit(0)
        subprocess.run(f'cmd /c "title Jarvis sign-in & "{exe}" auth login & '
                       f'echo. & echo You can close this window now. & timeout /t 8"',
                       creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    print("\nJarvis talks to Claude through Claude Code, which needs a one-time sign-in.\n"
          "A browser window will open: sign in with your Claude account.\n")
    subprocess.run([exe, "auth", "login"])


def no_console_logging() -> None:
    """Under pythonw (shortcuts) there is no console: send output to a log file."""
    if sys.stdout is None or sys.stderr is None:
        from .config import HOME
        HOME.mkdir(parents=True, exist_ok=True)   # first start on a new PC
        log = open(HOME / "jarvis.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def hide_child_consoles() -> None:
    """Jarvis has no console, so every console program he starts (Claude Code's engine,
    the browser driver, PowerShell) would pop up its own black window. Start them hidden.
    Ones that ask for a console on purpose (CREATE_NEW_CONSOLE) still get one."""
    if sys.platform != "win32" or (sys.stdout is not None and sys.stdout.isatty()):
        return
    import subprocess
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        flags = kwargs.get("creationflags", 0) or 0
        if not flags & subprocess.CREATE_NEW_CONSOLE:
            kwargs["creationflags"] = flags | no_window
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = init


def app_identity() -> None:
    """Show as "Jarvis" with his icon in the taskbar, not as Python."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Jarvis.VoiceAssistant")
    except Exception:
        pass


def single_instance() -> bool:
    """False if Jarvis is already running (e.g. started at login, then clicked)."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    global _MUTEX                            # keep the handle alive for the process
    _MUTEX = k32.CreateMutexW(None, False, "Local\\JarvisVoiceAssistant")
    return ctypes.get_last_error() != 183    # ERROR_ALREADY_EXISTS


def main() -> None:
    ap = argparse.ArgumentParser(prog="jarvis")
    ap.add_argument("--no-window", action="store_true", help="console only")
    ap.add_argument("--text", action="store_true",
                    help="type to Jarvis instead of speaking (for testing)")
    ap.add_argument("--list-mics", action="store_true", help="show microphones and exit")
    args = ap.parse_args()

    if args.list_mics:
        import sounddevice as sd
        print(sd.query_devices())
        return

    no_console_logging()
    hide_child_consoles()
    app_identity()
    if not args.list_mics and not single_instance():
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "Jarvis is already running.", "Jarvis", 0x40)
        return
    cfg = load()
    preflight(cfg)
    from .app import App
    app = App(cfg)

    if args.text:
        app.cfg.listen_mode = "always"
        app.stt = None
        threading_start_text_mode(app)
        return

    try:
        if cfg.show_window and not args.no_window:
            import threading
            from . import ui
            threading.Thread(target=app.start, daemon=True, name="startup").start()
            ui.run(app)                      # the window shows while models load
        else:
            app.start()
            app.quit_event.wait()
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()


def threading_start_text_mode(app) -> None:
    """Keyboard in, voice out. Handy for trying Jarvis without a mic."""
    import asyncio
    import threading
    import time

    threading.Thread(target=app._run_loop, daemon=True).start()
    asyncio.run_coroutine_threadsafe(app._startup(), app.loop).result()
    app.watcher.start()
    app.status = "listening"
    print("Text mode. Type what you'd say (Ctrl+C to quit).")
    try:
        while not app.quit_event.is_set():
            line = input("> ").strip()
            if not line:
                continue
            fut = asyncio.run_coroutine_threadsafe(app.handle_text(line, forced=True), app.loop)
            fut.result()
            time.sleep(0.2)
            app.speaker.wait_until_done()
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        app.shutdown()


if __name__ == "__main__":
    sys.exit(main())
