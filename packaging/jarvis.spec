# PyInstaller recipe for Jarvis.exe. Build with packaging\build.ps1, not by hand.
# One folder (dist\Jarvis) with Jarvis.exe and no console window. The NVIDIA
# libraries are left out on purpose: the app downloads them on NVIDIA PCs.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "jarvis" / "persona.md"), "jarvis"),
    (str(ROOT / "jarvis.ico"), "."),
]
binaries = []
hiddenimports = collect_submodules("jarvis")

# Packages that carry programs or data files PyInstaller can't see from imports.
for pkg in ("claude_agent_sdk", "faster_whisper", "playwright", "edge_tts", "pycaw",
            "uiautomation", "comtypes", "pynput", "sounddevice", "onnxruntime", "ctranslate2"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
datas += collect_data_files("speech_recognition")

a = Analysis(
    [str(ROOT / "packaging" / "launch.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["nvidia", "pytest", "_pytest", "torch", "matplotlib", "IPython", "jupyter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Jarvis",
    icon=str(ROOT / "jarvis.ico"),
    console=False,              # no black window
    version=str(ROOT / "packaging" / "version.txt"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Jarvis", upx=False)
