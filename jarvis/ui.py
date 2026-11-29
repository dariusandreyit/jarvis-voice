"""A small always-on-top status window: what Jarvis is doing, and the log."""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext

COLORS = {
    "listening": "#3b82f6", "hearing": "#22c55e", "transcribing": "#a855f7",
    "thinking": "#f59e0b", "speaking": "#06b6d4", "sleeping": "#6b7280",
    "starting": "#6b7280", "loading speech model": "#6b7280",
}
BG, FG, MUTED = "#0f1115", "#e5e7eb", "#9ca3af"


def run(app) -> None:
    from . import winfocus
    yours = winfocus.snapshot()            # whatever you're in (a game, your editor)
    root = tk.Tk()
    root.after(400, lambda: winfocus.restore(yours))   # don't pull you out of it
    root.title("Jarvis")
    root.geometry("440x360+40+40")
    root.configure(bg=BG)
    root.attributes("-topmost", True)
    try:
        from pathlib import Path
        root.iconbitmap(str(Path(__file__).resolve().parent.parent / "jarvis.ico"))
    except Exception:
        pass

    top = tk.Frame(root, bg=BG)
    top.pack(fill="x", padx=12, pady=(12, 6))
    canvas = tk.Canvas(top, width=34, height=34, bg=BG, highlightthickness=0)
    canvas.pack(side="left")
    dot = canvas.create_oval(5, 5, 29, 29, fill=COLORS["starting"], outline="")
    status = tk.Label(top, text="starting", fg=FG, bg=BG, font=("Segoe UI", 13, "bold"))
    status.pack(side="left", padx=10)
    attached = tk.Label(root, text="", fg=MUTED, bg=BG, font=("Segoe UI", 9), anchor="w")
    attached.pack(fill="x", padx=14)

    buttons = tk.Frame(root, bg=BG)
    buttons.pack(fill="x", padx=12, pady=6)

    def btn(label, cmd):
        b = tk.Button(buttons, text=label, command=cmd, bg="#1f2937", fg=FG, relief="flat",
                      activebackground="#374151", activeforeground=FG, padx=10, pady=3)
        b.pack(side="left", padx=(0, 6))

    btn("Talk", app.hotkey_pressed)
    btn("Stop", app.speaker.stop)

    def toggle_sleep():
        if app.paused:
            app.paused = False
            app.listener.paused.clear()
            app.status = "listening"
        else:
            app.paused = True
            app.listener.paused.set()
            app.status = "sleeping"
    btn("Sleep / Wake", toggle_sleep)

    def toggle_top():
        root.attributes("-topmost", not root.attributes("-topmost"))
    btn("Pin", toggle_top)
    btn("His screen", lambda: open_live_view(root, app))

    log = scrolledtext.ScrolledText(root, bg="#111827", fg=FG, insertbackground=FG,
                                    relief="flat", font=("Consolas", 9), wrap="word")
    log.pack(fill="both", expand=True, padx=12, pady=(0, 12))
    shown = {"n": 0}

    def tick():
        if app.quit_event.is_set():
            root.destroy()
            return
        st = app.status
        canvas.itemconfig(dot, fill=COLORS.get(st, "#6b7280"))
        pulse = min(10, int(app.level * 400)) if st == "hearing" else 0
        canvas.coords(dot, 5 - pulse / 2, 5 - pulse / 2, 29 + pulse / 2, 29 + pulse / 2)
        extra = []
        if app.dictation:
            extra.append("dictation")
        if app.compose is not None:
            extra.append(f"composing ({len(app.compose)} parts)")
        if st in ("listening", "hearing") and not app.paused:
            calls = getattr(app, "calls", None)
            left = app.convo_left() if hasattr(app, "convo_left") else 0
            if calls is not None and calls.in_call:
                extra.append(f"in a call ({calls.app}), say Jarvis")
            elif left > 0:
                extra.append(f"in conversation, {int(left)}s left")
            else:
                extra.append("say Jarvis to start")
        game = app.gaming() if hasattr(app, "gaming") else None
        if game:
            extra.append("you're in a game: hands off your screen")
        if getattr(app, "_hold", None):
            extra.append("waiting for the rest of your sentence")
        if app.pending:
            extra.append(f"waiting for your answer ({app.pending.kind.replace('_', ' ')})")
        status.config(text=st + ("  ·  " + ", ".join(extra) if extra else ""))
        att = app.attached
        attached.config(text=f"Working in: {att.get('name')}  ({att.get('kind')})" if att
                        else "Working in: (no session attached)")
        lines = app.log_lines
        if len(lines) != shown["n"]:
            new = lines[shown["n"]:] if len(lines) > shown["n"] else lines
            if len(lines) < shown["n"]:
                log.delete("1.0", "end")
            for ln in new:
                log.insert("end", ln + "\n")
            log.see("end")
            shown["n"] = len(lines)
        root.after(100, tick)

    root.protocol("WM_DELETE_WINDOW", lambda: (app.quit_event.set(), root.destroy()))
    tick()
    root.mainloop()


def open_live_view(root, app) -> None:
    """A window showing Jarvis's off-screen browser, refreshed live.

    Click in it to click in his browser; type in it to type there. Nothing here
    touches your own mouse pointer or other windows.
    """
    import asyncio
    import io

    from PIL import Image, ImageTk

    win = tk.Toplevel(root)
    win.title("Jarvis's screen")
    win.configure(bg=BG)
    win.geometry("900x620+500+60")
    bar = tk.Frame(win, bg=BG)
    bar.pack(fill="x", padx=8, pady=6)
    info = tk.Label(bar, text="", fg=MUTED, bg=BG, font=("Segoe UI", 9), anchor="w")
    info.pack(side="left", fill="x", expand=True)

    def run(coro, timeout=10):
        return asyncio.run_coroutine_threadsafe(coro, app.loop).result(timeout)

    def on_screen():
        try:
            run(app.browser.show())
        except Exception as e:
            info.config(text=f"couldn't show it: {e}")

    def bring_over():
        try:
            info.config(text=run(app.browser.hand_over()))
        except Exception as e:
            info.config(text=f"couldn't: {e}")

    for label, cmd in (("Put on my screen", on_screen), ("Open tab in my browser", bring_over)):
        tk.Button(bar, text=label, command=cmd, bg="#1f2937", fg=FG, relief="flat",
                  activebackground="#374151", activeforeground=FG, padx=8).pack(side="right", padx=4)
    view = tk.Label(win, bg="#000000", cursor="hand2")
    view.pack(fill="both", expand=True, padx=8, pady=(0, 8))
    state = {"fut": None, "img": None, "scale": 1.0, "alive": True}

    def start_browser():                     # don't freeze the window while Edge starts
        asyncio.run_coroutine_threadsafe(app.browser.ensure(), app.loop)

    if not app.browser.running:
        info.config(text="Starting Jarvis's browser...")
        win.after(50, start_browser)

    async def grab():
        b = app.browser
        if not b.running or b.page is None:
            return None, ""
        shot = await b.screenshot()
        return shot, f"{await b.page.title()}  —  {b.page.url}"

    def tick():
        if not state["alive"]:
            return
        fut = state["fut"]
        if fut is None:
            state["fut"] = asyncio.run_coroutine_threadsafe(grab(), app.loop)
        elif fut.done():
            state["fut"] = None
            try:
                shot, title = fut.result()
            except Exception:
                shot, title = None, ""
            if shot:
                img = Image.open(io.BytesIO(shot))
                w = max(200, view.winfo_width())
                h = max(150, view.winfo_height())
                scale = min(w / img.width, h / img.height)
                state["scale"] = scale
                img = img.resize((int(img.width * scale), int(img.height * scale)))
                state["img"] = ImageTk.PhotoImage(img)
                view.config(image=state["img"])
                info.config(text=title[:120])
            elif not app.browser.running:
                info.config(text="Jarvis's browser isn't open. Ask him to do something on the web.")
        win.after(400, tick)

    def on_click(event):
        if state["img"] is None:
            return
        # The image is centred in the label: convert to page coordinates.
        iw, ih = state["img"].width(), state["img"].height()
        ox = (view.winfo_width() - iw) / 2
        oy = (view.winfo_height() - ih) / 2
        x, y = (event.x - ox) / state["scale"], (event.y - oy) / state["scale"]
        if x >= 0 and y >= 0:
            asyncio.run_coroutine_threadsafe(app.browser.click_at(x, y), app.loop)

    keymap = {"Return": "Enter", "BackSpace": "Backspace", "Tab": "Tab", "Escape": "Escape",
              "Delete": "Delete", "Up": "ArrowUp", "Down": "ArrowDown", "Left": "ArrowLeft",
              "Right": "ArrowRight", "Home": "Home", "End": "End", "Prior": "PageUp",
              "Next": "PageDown"}

    def on_key(event):
        if event.keysym in keymap:
            asyncio.run_coroutine_threadsafe(app.browser.key(keymap[event.keysym]), app.loop)
        elif event.char and event.char.isprintable():
            asyncio.run_coroutine_threadsafe(app.browser.key("", event.char), app.loop)

    def on_wheel(event):
        d = "up" if event.delta > 0 else "down"
        asyncio.run_coroutine_threadsafe(app.browser.scroll(d, 2), app.loop)

    view.bind("<Button-1>", on_click)
    win.bind("<Key>", on_key)
    win.bind("<MouseWheel>", on_wheel)

    def close():
        state["alive"] = False
        win.destroy()
    win.protocol("WM_DELETE_WINDOW", close)
    tick()
