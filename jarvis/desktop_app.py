"""Drive the Claude desktop app's Code tab like your hands would.

The app is Electron/Chromium and exposes a Windows UI Automation tree. Each
open session pane is a document named "<session title> - Claude Code", and
its message box is an Edit control named "Prompt". Sending a prompt is:
bring the window forward, focus that box, paste, press Enter. What Claude
answers is read from the session's transcript file (see sessions.py), which
is far more reliable than reading pixels.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

import pyperclip
import uiautomation as auto

SUFFIX = " - Claude Code"


@contextmanager
def _uia():
    with auto.UIAutomationInitializerInThread(debug=False):
        yield


def _windows():
    root = auto.GetRootControl()
    return [w for w in root.GetChildren()
            if w.ClassName == "Chrome_WidgetWin_1" and (w.Name or "").strip() == "Claude"]


def _walk(ctrl, max_depth=60):
    for c, _depth in auto.WalkControl(ctrl, includeTop=False, maxDepth=max_depth):
        yield c


def _documents(win):
    docs = []
    for c in _walk(win, 20):
        if c.ControlTypeName == "DocumentControl" and (c.Name or "").endswith(SUFFIX):
            docs.append(c)
    return docs


def _title(doc) -> str:
    return (doc.Name or "")[: -len(SUFFIX)].strip()


def _match(title: str, ref: str) -> bool:
    a, b = title.lower(), ref.lower().strip()
    return bool(b) and (b in a or a in b)


def _find_doc(target: str | None):
    for w in _windows():
        docs = _documents(w)
        if not docs:
            continue
        if not target:
            return w, docs[0]
        for d in docs:
            if _match(_title(d), target):
                return w, d
    return None, None


def is_running() -> bool:
    with _uia():
        return bool(_windows())


def open_session_titles() -> list[str]:
    """Titles of the session panes currently showing in the Claude app."""
    with _uia():
        out = []
        for w in _windows():
            out += [_title(d) for d in _documents(w)]
        return out


def _bring_forward(win) -> None:
    try:
        if win.IsMinimize():
            win.ShowWindow(auto.SW.Restore)
        win.SetActive()
        win.SetTopmost(True)
        win.SetTopmost(False)
    except Exception:
        pass


def _prompt_box(doc):
    for c in _walk(doc):
        if c.ControlTypeName == "EditControl" and (c.Name or "") == "Prompt":
            return c
    return None


def _nav_items(ctrl, depth=0, max_depth=60):
    """Clickable items OUTSIDE session transcripts (so we never click inside a chat)."""
    if depth > max_depth:
        return
    try:
        child = ctrl.GetFirstChildControl()
    except Exception:
        return
    while child is not None:
        kind = child.ControlTypeName
        if kind == "DocumentControl":
            pass                                  # a session pane: don't descend
        else:
            if kind in ("ButtonControl", "ListItemControl", "HyperlinkControl",
                        "TreeItemControl", "TabItemControl"):
                yield child
            yield from _nav_items(child, depth + 1, max_depth)
        try:
            child = child.GetNextSiblingControl()
        except Exception:
            return


def switch_to(title: str, allow_mouse: bool = False) -> bool:
    """Open a session by name from the app's sidebar/tabs. Best effort.

    Only clicks navigation items outside the session panes, and only an item whose
    name matches the session; returns False rather than guess. Without allow_mouse
    (the default) it never uses the real mouse: background presses only.
    """
    bad = ("rename", "options", "delete", "archive", "more", "close", "pin")
    with _uia():
        w, d = _find_doc(title)
        if d is not None:
            return True
        for w in _windows():
            def candidates():
                return [c for c in _nav_items(w) if _match(c.Name or "", title)
                        and not any(x in (c.Name or "").lower() for x in bad)]
            found = candidates()
            if not found:
                show = next((c for c in _nav_items(w, max_depth=25)
                             if c.ControlTypeName == "ButtonControl"
                             and (c.Name or "") == "Show sidebar"), None)
                if show and (_press(show) or (allow_mouse and _mouse_click(w, show))):
                    time.sleep(0.6)
                    found = candidates()
            if found:
                if not _press(found[0]):              # no mouse unless allowed
                    if not allow_mouse:
                        return False
                    _mouse_click(w, found[0])
                time.sleep(1.0)
                return _find_doc(title)[1] is not None
        return False


NEEDS_SCREEN = "NEEDS_SCREEN"


def _mouse_click(win, c) -> bool:
    """The real mouse. Only from paths that went through the screen gate."""
    _bring_forward(win)
    c.Click(simulateMove=False)
    return True


def _press(c) -> bool:
    """Press a control without the mouse (UIA patterns). False if it can't be done that way."""
    from .computer import _guarded
    for pid, act in ((auto.PatternId.InvokePattern, lambda p: p.Invoke()),
                     (auto.PatternId.SelectionItemPattern, lambda p: p.Select()),
                     (auto.PatternId.TogglePattern, lambda p: p.Toggle())):
        try:
            pat = c.GetPattern(pid)
        except Exception:
            pat = None
        if pat is None:
            continue
        try:
            _guarded(lambda: act(pat))
            return True
        except Exception:
            continue
    return False


def _box_text(box) -> str:
    try:
        return (box.GetPattern(auto.PatternId.ValuePattern).Value or "").strip()
    except Exception:
        return ""


def send_prompt(text: str, target: str | None = None, use_keyboard: bool = False,
                allow_mouse: bool = False) -> str:
    """Put a prompt into a session's message box and send it.

    First in the background (no mouse, no keyboard, your window untouched): fill the
    box through accessibility and press its Send button. If that can't be done,
    returns NEEDS_SCREEN...; call again with use_keyboard=True once the screen is free.
    Returns "sent to <title>" or a reason it could not.
    """
    if not text.strip():
        return "nothing to send"
    with _uia():
        w, d = _find_doc(target)
    if d is None and target:
        if switch_to(target, allow_mouse=allow_mouse):
            with _uia():
                w, d = _find_doc(target)
    if d is None:
        if not is_running():
            return "the Claude app is not open"
        if target and not allow_mouse:
            # Opening it from the sidebar needs a real click: wait for the screen.
            return f"{NEEDS_SCREEN}: {target!r} has to be opened from the Claude app's sidebar"
        return (f"I couldn't find {target!r} in the Claude app's sidebar; ask the user to open "
                "it, then try again")
    with _uia():
        w, d = _find_doc(_title(d))
        box = _prompt_box(d)
        if box is None:
            return "couldn't find the message box in that session"
        draft = _box_text(box)
        if draft and draft != text.strip():
            return ("the message box already has a half-typed message in it; ask the user "
                    "whether to replace it")
        if not use_keyboard:
            from .computer import _guarded
            try:
                vp = box.GetPattern(auto.PatternId.ValuePattern)
                _guarded(lambda: vp.SetValue(text))
                time.sleep(0.3)
                send = next((c for c in _walk(d) if c.ControlTypeName == "ButtonControl"
                             and (c.Name or "").strip().lower() in ("send", "send message",
                                                                     "submit", "queue")), None)
                if send is not None and _press(send):
                    for _ in range(10):
                        time.sleep(0.2)
                        if not _box_text(box):
                            return f"sent to {_title(d)}"
                vp.SetValue("")                          # didn't go: don't leave it half-done
            except Exception as e:
                print(f"[desktop] background send failed: {e}")
            return f"{NEEDS_SCREEN}: the Claude app needs the real keyboard to send this"
        _bring_forward(w)
        try:
            old_clip = pyperclip.paste()
        except Exception:
            old_clip = None
        try:
            box.Click(simulateMove=False)
            box.SetFocus()
            time.sleep(0.15)
            pyperclip.copy(text)
            auto.SendKeys("{Ctrl}a", waitTime=0.05)
            auto.SendKeys("{Ctrl}v", waitTime=0.25)
            auto.SendKeys("{Enter}", waitTime=0.1)
        finally:
            if old_clip is not None:
                time.sleep(0.3)
                try:
                    pyperclip.copy(old_clip)
                except Exception:
                    pass
        return f"sent to {_title(d)}"


def press_escape(target: str | None = None, use_keyboard: bool = False) -> bool | str:
    """Interrupt Claude in a pane: its Stop button in the background, else Escape."""
    with _uia():
        w, d = _find_doc(target)
        if d is None:
            return False
        stop = next((c for c in _walk(d) if c.ControlTypeName == "ButtonControl"
                     and (c.Name or "").strip().lower() in ("stop", "stop response",
                                                             "interrupt")), None)
        if stop is not None and _press(stop):
            return True
        if not use_keyboard:
            return NEEDS_SCREEN
        box = _prompt_box(d)
        _bring_forward(w)
        if box is not None:
            box.SetFocus()
        auto.SendKeys("{Esc}", waitTime=0.1)
        return True


def visible_buttons(target: str | None = None) -> list[str]:
    """Button labels in a session pane (e.g. a question's options)."""
    with _uia():
        _, d = _find_doc(target)
        if d is None:
            return []
        return [c.Name for c in _walk(d) if c.ControlTypeName == "ButtonControl" and c.Name]


def click_button(label: str, target: str | None = None,
                 allow_mouse: bool = False) -> bool | str:
    """Click a button in a session pane by its label (e.g. a question option).

    In the background when the app allows. Otherwise returns NEEDS_SCREEN unless
    allow_mouse (only pass that from inside the screen gate)."""
    with _uia():
        w, d = _find_doc(target)
        if d is None:
            return False
        buttons = [c for c in _walk(d) if c.ControlTypeName in ("ButtonControl", "RadioButtonControl",
                                                                "ListItemControl", "CheckBoxControl")
                   and c.Name]
        exact = [b for b in buttons if b.Name.strip().lower() == label.strip().lower()]
        loose = [b for b in buttons if label.strip().lower() in b.Name.lower()]
        pick = (exact or loose or [None])[0]
        if pick is None:
            return False
        if _press(pick):                              # in the background if possible
            return True
        if not allow_mouse:
            return NEEDS_SCREEN
        return _mouse_click(w, pick)
