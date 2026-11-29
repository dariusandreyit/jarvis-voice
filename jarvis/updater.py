"""Keeps the installed Jarvis up to date from the GitHub repo's releases.

Every few hours the installed app asks GitHub for the latest release. If it's newer,
he downloads JarvisSetup.exe in the background, waits until you're not talking to
him, not in a game or call and none of his Claude sessions are working, then runs
the installer silently. The installer puts the new version in place and starts
him again. Settings and memory (%APPDATA%\\Jarvis) aren't touched.

Only the installed app updates itself; running from source, use `git pull`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from . import __version__

ASSET = "JarvisSetup.exe"
FIRST_CHECK = 120            # seconds after start
EVERY = 6 * 3600             # then this often
UA = {"User-Agent": "Jarvis-updater", "Accept": "application/vnd.github+json"}


def parse(v: str) -> tuple[int, ...]:
    v = v.strip().lstrip("vV")
    out = []
    for part in v.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def newer(remote: str, local: str = __version__) -> bool:
    return parse(remote) > parse(local)


def latest(repo: str) -> dict | None:
    """The latest release's version and installer, or None if there isn't one."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest", headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            rel = json.load(r)
    except Exception:
        return None
    for a in rel.get("assets", []):
        if a.get("name") == ASSET:
            return {"version": rel.get("tag_name", ""), "url": a["browser_download_url"],
                    "size": a.get("size", 0), "digest": a.get("digest") or "",
                    "notes": (rel.get("body") or "").strip()}
    return None


def download(info: dict) -> Path:
    folder = Path(tempfile.gettempdir()) / "JarvisUpdate"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"JarvisSetup-{info['version']}.exe"
    if dest.exists() and dest.stat().st_size == info["size"] and _digest_ok(dest, info):
        return dest
    part = dest.with_suffix(".part")
    req = urllib.request.Request(info["url"], headers={"User-Agent": UA["User-Agent"]})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as out:
        while chunk := r.read(1 << 20):
            out.write(chunk)
    if info["size"] and part.stat().st_size != info["size"]:
        part.unlink(missing_ok=True)
        raise RuntimeError("the download was incomplete")
    if not _digest_ok(part, info):
        part.unlink(missing_ok=True)
        raise RuntimeError("the download didn't match GitHub's checksum")
    part.replace(dest)
    return dest


def _digest_ok(path: Path, info: dict) -> bool:
    want = info.get("digest", "")
    if not want.startswith("sha256:"):
        return True                       # GitHub didn't give one; size check only
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest() == want.split(":", 1)[1]


def run_installer(setup: Path) -> None:
    """Start the installer detached, a few seconds from now so Jarvis has exited."""
    args = f'"{setup}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS'
    # ping as a 4-second pause: `timeout` refuses to run without a console.
    subprocess.Popen(f'cmd /c ping -n 5 127.0.0.1 >nul & {args}',
                     creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)


class Updater:
    """Background checker. `idle()` says when it's OK to restart; `quit()` closes Jarvis."""

    def __init__(self, repo: str, idle, quit, log=print):
        self.repo, self.idle, self.quit, self.log = repo, idle, quit, log
        self.ready: dict | None = None     # downloaded and waiting for a quiet moment
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="updater").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        next_check = time.time() + FIRST_CHECK
        while not self._stop.wait(15):
            if self.ready:
                if self.idle():
                    self._apply()
                    return
                continue
            if time.time() >= next_check:
                next_check = time.time() + EVERY
                self.check()

    def check(self) -> bool:
        info = latest(self.repo)
        if not info or not newer(info["version"]):
            return False
        self.log(f"Downloading an update (version {info['version'].lstrip('v')}) in the background.")
        try:
            info["path"] = download(info)
        except Exception as e:
            self.log(f"Couldn't download the update ({e}); I'll try again later.")
            return False
        self.ready = info
        self.log("Update ready: I'll install it next time you're not using me.")
        return True

    def _apply(self) -> None:
        self.log(f"Updating to version {self.ready['version'].lstrip('v')}. Back in a minute.")
        run_installer(self.ready["path"])
        self.quit()
