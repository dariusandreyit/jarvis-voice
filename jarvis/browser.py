"""Jarvis's own browser: an Edge window he works in without touching your screen.

It's a separate Edge profile (jarvis_home/browser) driven through Playwright,
from inside the page. Clicks and typing go straight into the page, so your
mouse pointer and keyboard are never used. The window lives off-screen until
you ask to see it ("show me your screen"), and the Jarvis window has a live
view of it.

Sign in once to the sites Jarvis uses (claude.ai and so on) when he shows you
the window; the profile remembers it.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import webbrowser
from pathlib import Path

from . import winfocus

OFF = {"left": -32000, "top": -32000}
ON = {"left": 80, "top": 60}
SIZE = {"width": 1280, "height": 860}

# Numbers every visible interactive element and describes it in one line.
_TAG_JS = r"""
(limit) => {
  document.querySelectorAll('[data-jarvis-id]').forEach(e => e.removeAttribute('data-jarvis-id'));
  const sel = 'a[href], button, input, textarea, select, summary, [role=button], [role=link], ' +
    '[role=menuitem], [role=tab], [role=checkbox], [role=radio], [role=option], [role=switch], ' +
    '[role=textbox], [role=combobox], [contenteditable=""], [contenteditable=true], [onclick]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.bottom < -200 || r.top > innerHeight + 1500) continue;
    n += 1;
    el.setAttribute('data-jarvis-id', String(n));
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'input' ? (type || 'text') + ' field'
               : tag === 'textarea' || el.isContentEditable ? 'text box' : tag);
    let name = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder')
             || el.innerText || el.getAttribute('alt') || el.getAttribute('name') || '';
    name = name.replace(/\s+/g, ' ').trim().slice(0, 80);
    let extra = '';
    if (tag === 'input' && type !== 'password' && el.value) extra = ' = "' + String(el.value).slice(0, 40) + '"';
    if (type === 'checkbox' || type === 'radio') extra = el.checked ? ' [checked]' : ' [unchecked]';
    if (el.disabled) extra += ' (disabled)';
    if (r.top > innerHeight || r.bottom < 0) extra += ' (off view)';
    out.push('[' + n + '] ' + role + ' "' + name + '"' + extra);
    if (n >= limit) break;
  }
  return out;
}
"""

_SENSITIVE_JS = r"""
(el) => {
  const t = (el.getAttribute('type') || '').toLowerCase();
  const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
  const nm = ((el.getAttribute('name') || '') + ' ' + (el.id || '')).toLowerCase();
  return t === 'password' || ac.startsWith('cc-') || ac.includes('password')
      || /card.?num|cvc|cvv|security.?code|iban|sort.?code/.test(nm);
}
"""


class JarvisBrowser:
    def __init__(self, profile_dir: Path, channel: str = "msedge"):
        self.profile_dir = Path(profile_dir)
        self.channel = channel
        self._pw = None
        self._ctx = None
        self.page = None
        self.visible = False
        self.notes: list[str] = []            # dialogs/popups since the brain last looked
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._ctx is not None

    # ── lifecycle ──
    async def ensure(self):
        async with self._lock:
            if self._ctx is not None:
                try:
                    _ = self._ctx.pages
                    if self.page is None or self.page.is_closed():
                        self.page = self._ctx.pages[-1] if self._ctx.pages else await self._ctx.new_page()
                    return self.page
                except Exception:
                    await self._shutdown()
            from playwright.async_api import async_playwright
            before = winfocus.snapshot()
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self._pw = await async_playwright().start()
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(self.profile_dir), channel=self.channel, headless=False, viewport=None,
                accept_downloads=False,
                args=[f"--window-position={OFF['left']},{OFF['top']}",
                      f"--window-size={SIZE['width']},{SIZE['height']}",
                      "--disable-backgrounding-occluded-windows",
                      "--disable-renderer-backgrounding",
                      "--disable-features=CalculateNativeWinOcclusion"])
            self._ctx.on("page", self._on_new_page)
            self._ctx.on("close", lambda *_: self._closed())
            self.page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
            self._watch(self.page)
            self.visible = False
            await self._place(OFF)
            winfocus.restore(before)          # never leave you in his window
            return self.page

    def _closed(self) -> None:
        self._ctx = None
        self.page = None

    async def _shutdown(self) -> None:
        try:
            if self._ctx:
                await self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
        self._ctx = self._pw = self.page = None

    async def close(self) -> None:
        async with self._lock:
            await self._shutdown()

    def _on_new_page(self, page) -> None:
        self.page = page                      # links that open a new tab: follow them
        self._watch(page)
        self.notes.append("a new tab opened and is now the current tab")

    def _watch(self, page) -> None:
        async def on_dialog(d):
            self.notes.append(f'the page showed a "{d.type}" box saying "{d.message[:200]}", '
                              "which was dismissed")
            try:
                await d.dismiss()
            except Exception:
                pass
        page.on("dialog", on_dialog)

    # ── window ──
    async def _place(self, where: dict) -> None:
        if self.page is None:
            return
        try:
            cdp = await self._ctx.new_cdp_session(self.page)
            w = await cdp.send("Browser.getWindowForTarget")
            if w["bounds"].get("windowState") != "normal":
                await cdp.send("Browser.setWindowBounds",
                               {"windowId": w["windowId"], "bounds": {"windowState": "normal"}})
            await cdp.send("Browser.setWindowBounds",
                           {"windowId": w["windowId"], "bounds": {**where, **SIZE}})
            await cdp.detach()
        except Exception as e:
            print(f"[browser] couldn't move the window: {e}")

    async def show(self) -> str:
        if not self.visible:
            self._before_show = winfocus.snapshot()
        await self.ensure()
        await self._place(ON)
        self.visible = True
        try:
            await self.page.bring_to_front()
            _focus_title(await self.page.title())
        except Exception:
            pass
        return "Jarvis's browser is on your screen."

    async def hide(self) -> str:
        if not self.running:
            return "Jarvis's browser isn't open."
        await self._place(OFF)
        self.visible = False
        winfocus.restore(getattr(self, "_before_show", None))   # back where you were
        return "Jarvis's browser is back off-screen."

    async def hand_over(self) -> str:
        """Open the current page in YOUR normal browser."""
        if not self.page:
            return "Jarvis's browser has nothing open."
        url = self.page.url
        if not url.startswith("http"):
            return "There's no web page to hand over."
        await asyncio.to_thread(webbrowser.open, url)
        return f"Opened {url} in your browser."

    # ── looking ──
    def _take_notes(self) -> str:
        notes, self.notes = self.notes, []
        return ("Since last look: " + "; ".join(notes) + ".\n") if notes else ""

    async def look(self, limit: int = 150) -> str:
        page = await self.ensure()
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        items = await page.evaluate(_TAG_JS, limit)
        return (self._take_notes() + f"Tab: {await page.title()} ({page.url})\n"
                + ("\n".join(items) if items else "(no interactive elements found)"))

    async def read(self, max_chars: int = 8000) -> str:
        page = await self.ensure()
        text = await page.inner_text("body")
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        return f"Tab: {await page.title()} ({page.url})\n{text[:max_chars]}"

    async def screenshot(self) -> bytes:
        page = await self.ensure()
        return await page.screenshot(type="jpeg", quality=70)

    async def screenshot_b64(self) -> str:
        return base64.b64encode(await self.screenshot()).decode()

    # ── acting ──
    def _el(self, element_id: int):
        return self.page.locator(f'[data-jarvis-id="{int(element_id)}"]').first

    async def open(self, url: str, new_tab: bool = False) -> str:
        page = await self.ensure()
        if not url.startswith(("http://", "https://", "about:", "file:")):
            url = "https://" + url
        if new_tab:
            page = await self._ctx.new_page()
            self.page = page
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return f"Opened {await page.title()} ({page.url})."

    async def click(self, element_id: int) -> str:
        await self.ensure()
        el = self._el(element_id)
        if await el.count() == 0:
            return "No element with that number; call browser_look again (the page changed)."
        await el.scroll_into_view_if_needed(timeout=5000)
        await el.click(timeout=8000)
        await asyncio.sleep(0.4)
        return f"Clicked [{element_id}]. Now on: {await self.page.title()}"

    async def type(self, element_id: int, text: str, submit: bool = False) -> str:
        await self.ensure()
        el = self._el(element_id)
        if await el.count() == 0:
            return "No element with that number; call browser_look again (the page changed)."
        if await el.evaluate(_SENSITIVE_JS):
            return ("Refused: that's a password or payment field. Show the user the browser "
                    "(show_browser) and ask them to fill it in themselves.")
        await el.scroll_into_view_if_needed(timeout=5000)
        try:
            await el.fill(text, timeout=8000)
        except Exception:
            await el.click(timeout=8000)
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.type(text, delay=5)
        if submit:
            await el.press("Enter")
            await asyncio.sleep(0.5)
        return f"Typed into [{element_id}]" + (" and pressed Enter." if submit else ".")

    async def press(self, keys: str) -> str:
        page = await self.ensure()
        combo = "+".join(_KEY.get(k.strip().lower(), k.strip().capitalize() if len(k.strip()) > 1
                                  else k.strip()) for k in keys.replace(" ", "+").split("+") if k.strip())
        await page.keyboard.press(combo)
        return f"Pressed {combo}."

    async def scroll(self, direction: str = "down", amount: int = 5) -> str:
        page = await self.ensure()
        dy = {"down": 1, "up": -1}.get(direction, 0) * 120 * amount
        dx = {"right": 1, "left": -1}.get(direction, 0) * 120 * amount
        await page.mouse.wheel(dx, dy)
        return f"Scrolled {direction}."

    async def back(self) -> str:
        page = await self.ensure()
        await page.go_back(timeout=15000)
        return f"Back to {await page.title()}."

    async def tabs(self) -> str:
        await self.ensure()
        lines = []
        for i, p in enumerate(self._ctx.pages, 1):
            mark = " (current)" if p is self.page else ""
            lines.append(f"{i}. {await p.title()} ({p.url}){mark}")
        return "\n".join(lines)

    async def switch_tab(self, index: int) -> str:
        await self.ensure()
        pages = self._ctx.pages
        if not 1 <= index <= len(pages):
            return f"There are {len(pages)} tabs."
        self.page = pages[index - 1]
        return f"Now on tab {index}: {await self.page.title()}"

    async def close_tab(self, index: int | None = None) -> str:
        await self.ensure()
        pages = self._ctx.pages
        target = pages[index - 1] if index and 1 <= index <= len(pages) else self.page
        if len(pages) == 1:
            await target.goto("about:blank")
            return "Closed it (kept one blank tab)."
        await target.close()
        self.page = self._ctx.pages[-1]
        return f"Closed. Now on: {await self.page.title()}"

    # ── for the live view ──
    async def click_at(self, x: float, y: float) -> None:
        if self.page:
            await self.page.mouse.click(x, y)

    async def key(self, key: str, text: str | None = None) -> None:
        if not self.page:
            return
        if text:
            await self.page.keyboard.type(text)
        else:
            await self.page.keyboard.press(key)

    async def viewport(self) -> tuple[int, int]:
        size = await self.page.evaluate("() => [innerWidth, innerHeight]")
        return int(size[0]), int(size[1])


_KEY = {"ctrl": "Control", "control": "Control", "alt": "Alt", "shift": "Shift", "win": "Meta",
        "enter": "Enter", "return": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab",
        "space": "Space", "backspace": "Backspace", "delete": "Delete", "up": "ArrowUp",
        "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight", "home": "Home",
        "end": "End", "pageup": "PageUp", "pagedown": "PageDown"}


def _focus_title(title: str) -> None:
    """Bring the Edge window whose title starts with the page title to the front."""
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if buf.value.startswith(title[:60]) and "Edge" in buf.value and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    if found:
        winfocus.restore((found[0], winfocus.snapshot()[1]))
