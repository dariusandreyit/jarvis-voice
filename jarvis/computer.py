"""Hands: mouse, keyboard, windows, apps, and eyes on the screen.

Two ways to find things to click:
* ui_elements(): reads the foreground window's accessibility tree (names,
  types and positions of buttons, fields, links...). Fast and exact.
* screenshot(): an image Claude can look at, for anything the tree misses.
  Coordinates Claude gives back are in screenshot pixels; we scale them.
"""

from __future__ import annotations

import base64
import io
import os
import re
import time
import webbrowser
from contextlib import contextmanager

import mss
import pyautogui
import pyperclip
import uiautomation as auto
from PIL import Image

pyautogui.FAILSAFE = True          # slam the mouse into a corner to abort
pyautogui.PAUSE = 0.05

_shot = {"scale": 1.0, "left": 0, "top": 0}
_elements: dict[int, tuple] = {}

# Never click these in the Claude app on Claude's own initiative: approving
# Claude's permission prompts must come from you, through the approval flow.
_APPROVAL_WORDS = re.compile(r"\b(allow|approve|always allow|yes,? allow|accept edits|bypass)\b", re.I)


@contextmanager
def _uia():
    with auto.UIAutomationInitializerInThread(debug=False):
        yield


# ── eyes ──

def screenshot(max_width: int = 1280, monitor: int = 1) -> tuple[str, int, int]:
    """Capture a monitor. Returns (base64 JPEG, width, height) at the scaled size.

    JPEG keeps it to a few hundred KB; a full-screen PNG can pass 1 MB, which is
    more than the link to Claude carries in one message.
    """
    with mss.mss() as sct:
        mon = sct.monitors[monitor if monitor < len(sct.monitors) else 1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    scale = min(1.0, max_width / img.width)
    if scale < 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    _shot.update(scale=scale, left=mon["left"], top=mon["top"])
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70, optimize=True)
    return base64.b64encode(buf.getvalue()).decode(), img.width, img.height


def _to_screen(x: float, y: float) -> tuple[int, int]:
    s = _shot["scale"] or 1.0
    return int(_shot["left"] + x / s), int(_shot["top"] + y / s)


# ── mouse ──

def click(x: float | None = None, y: float | None = None, button: str = "left",
          clicks: int = 1, screenshot_coords: bool = True) -> str:
    if x is not None and y is not None:
        sx, sy = _to_screen(x, y) if screenshot_coords else (int(x), int(y))
        pyautogui.click(sx, sy, clicks=clicks, button=button, interval=0.08)
        return f"clicked {button} at {sx},{sy}"
    pyautogui.click(clicks=clicks, button=button, interval=0.08)
    return f"clicked {button}"


def move_mouse(dx: int = 0, dy: int = 0) -> str:
    pyautogui.moveRel(dx, dy, duration=0.15)
    return "moved"


def scroll(direction: str = "down", amount: int = 5) -> str:
    n = max(1, int(amount)) * 120
    if direction in ("up", "down"):
        pyautogui.scroll(n if direction == "up" else -n)
    else:
        pyautogui.hscroll(n if direction == "right" else -n)
    return f"scrolled {direction}"


# ── keyboard ──

_KEY_ALIASES = {
    "control": "ctrl", "windows": "win", "window": "win", "super": "win", "escape": "esc",
    "return": "enter", "delete": "del", "page up": "pageup", "page down": "pagedown",
    "arrow up": "up", "arrow down": "down", "arrow left": "left", "arrow right": "right",
    "spacebar": "space", "option": "alt", "command": "ctrl", "backspace": "backspace",
}


def parse_keys(spec: str) -> list[str]:
    s = spec.lower().strip()
    for k, v in _KEY_ALIASES.items():
        s = re.sub(rf"\b{k}\b", v, s)
    parts = re.split(r"\s*\+\s*|\s+plus\s+|\s+and\s+|\s+", s)
    return [p for p in parts if p]


def press(keys: str, times: int = 1) -> str:
    combo = parse_keys(keys)
    if not combo:
        return "no keys"
    for _ in range(max(1, min(int(times), 50))):
        if len(combo) == 1:
            pyautogui.press(combo[0])
        else:
            pyautogui.hotkey(*combo)
    return "pressed " + "+".join(combo)


def type_text(text: str) -> str:
    """Type into whatever has focus. Pastes, so any character works."""
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)
    time.sleep(0.05)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.25)
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass
    return f"typed {len(text)} characters"


def read_clipboard() -> str:
    try:
        return pyperclip.paste()
    except Exception:
        return ""


# ── apps and windows ──

def open_app(name: str, bring_to_front: bool = False) -> str:
    """Launch an installed app directly from Windows' app list: no Start menu, no
    typing. In the background unless bring_to_front (see apps.py)."""
    from . import apps
    return apps.open_app(name, bring_to_front)


def open_url(url: str) -> str:
    if not re.match(r"^[a-z]+://", url):
        url = "https://" + url
    webbrowser.open(url)
    return f"opened {url}"


def open_path(path: str) -> str:
    p = os.path.expandvars(os.path.expanduser(path))
    if not os.path.exists(p):
        return f"{p} doesn't exist"
    os.startfile(p)
    return f"opened {p}"


def list_windows() -> list[str]:
    with _uia():
        return [w.Name for w in auto.GetRootControl().GetChildren()
                if w.Name and w.ControlTypeName == "WindowControl" and not w.IsOffscreen]


def focus_window(title: str) -> str:
    t = title.lower()
    with _uia():
        for w in auto.GetRootControl().GetChildren():
            if w.Name and t in w.Name.lower():
                try:
                    if w.IsMinimize():
                        w.ShowWindow(auto.SW.Restore)
                    w.SetActive()
                    w.SetFocus()
                except Exception:
                    pass
                return f"focused {w.Name}"
    return f"no window matching {title!r}"


def active_window() -> str:
    with _uia():
        w = auto.GetForegroundControl()
        top = w.GetTopLevelControl() if w else None
        return (top.Name if top else "") or ""


_INTERACTIVE = {"ButtonControl", "EditControl", "HyperlinkControl", "MenuItemControl",
                "ListItemControl", "TabItemControl", "CheckBoxControl", "ComboBoxControl",
                "TreeItemControl", "RadioButtonControl", "SplitButtonControl", "DocumentControl"}


# All accessibility work runs on ONE thread, so the controls found by ui_elements
# can be used later by click_element (COM objects belong to the thread that made them).
def _uia_thread_init():
    import threading
    t = threading.current_thread()
    t._uia_init = auto.UIAutomationInitializerInThread()      # kept alive with the thread


UIA_POOL = __import__("concurrent.futures").futures.ThreadPoolExecutor(
    1, thread_name_prefix="uia", initializer=_uia_thread_init)

NEEDS_SCREEN = "NEEDS_SCREEN"   # the action can only be done with the real mouse/keyboard


def _find_window(title: str | None):
    if title:
        t = title.lower()
        for w in auto.GetRootControl().GetChildren():
            if w.Name and t in w.Name.lower():
                return w
        return None
    fg = auto.GetForegroundControl()
    return fg.GetTopLevelControl() if fg else None


def ui_elements(window: str | None = None, limit: int = 180) -> tuple[str, list[str]]:
    """Interactive elements of a window (the foreground one if none named), numbered.

    The window can be in the background: nothing is clicked or focused to read it.
    """
    _elements.clear()
    out = []
    win = _find_window(window)
    if win is None:
        return "", [f"(no window matching {window!r})"] if window else []
    title = win.Name or ""
    n = 0
    for c, _d in auto.WalkControl(win, includeTop=False, maxDepth=60):
        if c.ControlTypeName not in _INTERACTIVE:
            continue
        name = (c.Name or "").strip().replace("\n", " ")
        if not name and c.ControlTypeName not in ("EditControl",):
            continue
        try:
            if c.IsOffscreen:
                continue
            r = c.BoundingRectangle
            if r.width() <= 1 or r.height() <= 1:
                continue
        except Exception:
            continue
        n += 1
        _elements[n] = (title, name, c.ControlTypeName, c)
        out.append(f"{n}. [{c.ControlTypeName.replace('Control', '')}] {name[:80]}")
        if n >= limit:
            break
    return title, out


def _pattern(c, pid):
    try:
        return c.GetPattern(pid)
    except Exception:
        return None


def click_element(element_id: int, double: bool = False) -> str:
    """Press an element WITHOUT the mouse where the app allows it (works in background
    windows). Returns NEEDS_SCREEN... when only a real click would do."""
    el = _elements.get(int(element_id))
    if not el:
        return "unknown element id; call ui_elements again"
    title, name, ctype, c = el
    if title.strip() == "Claude" and _APPROVAL_WORDS.search(name):
        return ("refused: approving Claude's permission prompts is only done when the user "
                "says yes out loud; ask them instead")
    label = name or ctype
    if not double:
        P = auto.PatternId
        tries = [
            (P.InvokePattern, lambda p: p.Invoke()),
            (P.TogglePattern, lambda p: p.Toggle()),
            (P.SelectionItemPattern, lambda p: p.Select()),
            (P.ExpandCollapsePattern,
             lambda p: p.Collapse() if p.ExpandCollapseState == 1 else p.Expand()),
            (P.LegacyIAccessiblePattern, lambda p: p.DoDefaultAction()),
        ]
        for pid, act in tries:
            pat = _pattern(c, pid)
            if pat is None:
                continue
            try:
                _guarded(lambda: act(pat))
                return f"pressed {label} (in the background, no mouse)"
            except Exception:
                continue
    return f"{NEEDS_SCREEN}: {label} can only be clicked with the real mouse"


def _guarded(action) -> None:
    """Run a background action; if the app grabbed focus anyway (some older apps fake
    a real click), put the user's window straight back."""
    from . import winfocus
    before = winfocus.snapshot()
    action()
    if winfocus.user32.GetForegroundWindow() != before[0]:
        winfocus.restore(before)


def click_element_with_mouse(element_id: int, double: bool = False) -> str:
    el = _elements.get(int(element_id))
    if not el:
        return "unknown element id; call ui_elements again"
    _t, name, ctype, c = el
    r = c.BoundingRectangle
    pyautogui.click(r.xcenter(), r.ycenter(), clicks=2 if double else 1, interval=0.08)
    return f"clicked {name or ctype}"


def set_element_text(element_id: int, text: str, submit: bool = False) -> str:
    """Fill a field WITHOUT the keyboard where the app allows it."""
    el = _elements.get(int(element_id))
    if not el:
        return "unknown element id; call ui_elements again"
    _t, name, _ctype, c = el
    try:
        if c.IsPassword:
            return "refused: that's a password field; ask the user to type it themselves"
    except Exception:
        pass
    pat = _pattern(c, auto.PatternId.ValuePattern)
    if pat is not None and not submit:
        try:
            if not pat.IsReadOnly:
                _guarded(lambda: pat.SetValue(text))
                return f"filled {name or 'the field'} (in the background, no keyboard)"
        except Exception:
            pass
    return f"{NEEDS_SCREEN}: {name or 'that field'} needs the real keyboard"


def set_element_text_with_keyboard(element_id: int, text: str, submit: bool = False) -> str:
    el = _elements.get(int(element_id))
    if not el:
        return "unknown element id; call ui_elements again"
    _t, name, _ctype, c = el
    r = c.BoundingRectangle
    pyautogui.click(r.xcenter(), r.ycenter())
    time.sleep(0.1)
    pyautogui.hotkey("ctrl", "a")
    type_text(text)
    if submit:
        pyautogui.press("enter")
    return f"typed into {name or 'the field'}"
