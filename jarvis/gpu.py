"""NVIDIA libraries for fast speech recognition, fetched once for the installed app.

Running from source, `setup.ps1 -Gpu` pip-installs them. The installed Jarvis.exe
leaves them out (they're about 1 GB), so on a PC with an NVIDIA card it downloads
just the DLLs from PyPI into %APPDATA%\\Jarvis\\gpu the first time, in the background.
Until then (and on PCs without NVIDIA) speech recognition runs on the processor.
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from .config import DATA

# Same versions as the source setup, so behaviour matches.
PACKAGES = {"nvidia-cublas-cu12": "12.9.2.10", "nvidia-cudnn-cu12": "9.28.1.4"}
DIR = DATA / "gpu"
DONE = DIR / ".complete"


def has_nvidia() -> bool:
    """An NVIDIA driver is installed (its CUDA driver DLL is in System32)."""
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.exists(os.path.join(sysroot, "System32", "nvcuda.dll"))


def ready() -> bool:
    return DONE.exists()


def add_to_path() -> bool:
    if not ready():
        return False
    os.add_dll_directory(str(DIR))
    os.environ["PATH"] = str(DIR) + os.pathsep + os.environ.get("PATH", "")
    return True


def _wheel_url(pkg: str, version: str) -> str:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{pkg}/{version}/json", timeout=30) as r:
        info = json.load(r)
    for f in info["urls"]:
        if f["filename"].endswith("win_amd64.whl"):
            return f["url"]
    raise RuntimeError(f"no Windows build of {pkg} {version}")


def download(log=print) -> bool:
    """Fetch the DLLs. Returns True when they're in place."""
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        for pkg, version in PACKAGES.items():
            url = _wheel_url(pkg, version)
            log(f"Downloading graphics-card speech library ({pkg.split('-')[1]})...")
            with tempfile.TemporaryDirectory() as tmp:
                wheel = Path(tmp) / "pkg.whl"
                with urllib.request.urlopen(url, timeout=60) as r, open(wheel, "wb") as out:
                    while chunk := r.read(1 << 20):
                        out.write(chunk)
                with zipfile.ZipFile(wheel) as z:
                    for name in z.namelist():
                        parts = name.split("/")
                        if name.lower().endswith(".dll") and "bin" in parts:
                            (DIR / parts[-1]).write_bytes(z.read(name))
        DONE.write_text(json.dumps(PACKAGES), encoding="utf-8")
        return True
    except Exception as e:
        log(f"Couldn't get the graphics-card speech library ({e}). Using the processor.")
        return False
