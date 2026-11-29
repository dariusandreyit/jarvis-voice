"""Speech to text.

"whisper": faster-whisper running locally (private, offline after the first
model download, and good with technical words). Uses your NVIDIA GPU when
CUDA libraries are present, otherwise the CPU.
"google": the free Google web recogniser (needs internet, no setup).
"""

from __future__ import annotations

import io
import os
import wave

import numpy as np

from .audio import RATE


def _add_nvidia_dll_dirs() -> None:
    """If the optional nvidia-cublas/cudnn pip packages are installed, let
    CTranslate2 find their DLLs (Windows doesn't search site-packages)."""
    for sp in _site_dirs():
        root = os.path.join(sp, "nvidia")
        if os.path.isdir(root):
            for pkg in os.listdir(root):
                b = os.path.join(root, pkg, "bin")
                if os.path.isdir(b):
                    os.add_dll_directory(b)
                    os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def _site_dirs() -> list[str]:
    try:
        import site
        return site.getsitepackages()
    except Exception:                          # the installed app has no site-packages
        return []


def _cuda_possible() -> bool:
    """An NVIDIA card plus its libraries (pip packages from source, or the downloaded set)."""
    from . import gpu
    if not gpu.has_nvidia():
        return False
    if gpu.ready():
        return True
    return any(os.path.isdir(os.path.join(sp, "nvidia", "cublas")) for sp in _site_dirs())


VOCAB = ("Jarvis, Claude, Claude Code, prompt, repo, GitHub, commit, push, pull request, "
         "React, Next.js, TypeScript, Python, API, npm, localhost, terminal, VS Code, "
         "front end, back end, database, deploy. Mem0, Cowork, Cursor, MCP, CrewAI, "
         "LiveKit, Whisper, Obsidian, NotebookLM, Vercel, Supabase, Stripe, Playwright.")
# Your own names (projects, friends, places) come from the "vocab" setting.

# Words Whisper keeps getting wrong for this user (from the speaking profile).
_CORRECTIONS = [
    (r"\b(alpine|without paint|out paint)\b", "Outpaint"),
    (r"\b(mem zero|mem 0|memo zero)\b", "Mem0"),
    (r"\bjava's system\b", "Jarvis system"),
    (r"\b(brain os|brainos)\b", "Brain OS"),
    (r"\bsole trade\b(?!r)", "sole trader"),
]


def fix_names(text: str) -> str:
    import re
    for pat, rep in _CORRECTIONS:
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)
    return text


class Transcriber:
    def __init__(self, engine: str = "whisper", model: str = "small.en",
                 device: str = "auto", language: str = "en", extra_vocab: str = ""):
        self.engine = engine
        self.language = language
        self.prompt = VOCAB + (" " + extra_vocab if extra_vocab else "")
        self._model = None
        self.model_name = model
        if engine == "whisper":
            try:
                self._model = self._load_whisper(model, device)
            except Exception as e:
                print(f"[stt] whisper unavailable ({e}); falling back to Google")
                self.engine = "google"

    @staticmethod
    def _load_whisper(model: str, device: str):
        _add_nvidia_dll_dirs()
        from . import gpu
        gpu.add_to_path()
        from faster_whisper import WhisperModel
        tries = [("cuda", "float16"), ("cpu", "int8")] if device == "auto" else \
            [(device, "float16" if device == "cuda" else "int8")]
        if device == "auto" and not _cuda_possible():
            tries = [("cpu", "int8")]           # don't download the big model for nothing
        last = None
        for dev, ctype in tries:
            name = model
            if dev == "cpu" and model.startswith(("large", "turbo", "distil-large", "medium")):
                name = "small.en"               # the big model is too slow on the processor
            try:
                m = WhisperModel(name, device=dev, compute_type=ctype)
                # Run the encoder once so a missing CUDA DLL fails here, not mid-sentence.
                noise = (np.random.default_rng(0).standard_normal(RATE) * 0.1).astype(np.float32)
                list(m.transcribe(noise, language="en", vad_filter=False)[0])
                print(f"[stt] whisper {name} on {dev}")
                return m
            except Exception as e:
                last = e
        raise RuntimeError(last)

    def transcribe(self, audio: np.ndarray) -> str:
        if self.engine == "whisper" and self._model is not None:
            try:
                return self._whisper(audio)
            except RuntimeError as e:          # e.g. a CUDA library vanished: drop to CPU
                print(f"[stt] {e}; reloading on CPU")
                self._model = self._load_whisper(self.model_name, "cpu")
                return self._whisper(audio)
        return self._google(audio)

    def _whisper(self, audio: np.ndarray) -> str:
        segments, _ = self._model.transcribe(
            audio, language=self.language, beam_size=5,
            initial_prompt=self.prompt, vad_filter=True,
            condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments).strip()
        return fix_names(_drop_hallucinations(text))

    def _google(self, audio: np.ndarray) -> str:
        import speech_recognition as sr
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
        data = sr.AudioData(pcm, RATE, 2)
        try:
            return sr.Recognizer().recognize_google(data, language=f"{self.language}-GB"
                                                    if self.language == "en" else self.language)
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as e:
            print(f"[stt] google error: {e}")
            return ""


# Whisper invents these from silence and noise.
_HALLUCINATIONS = {"thank you.", "thanks for watching!", "thank you for watching.",
                   "you", "bye.", ".", "", "thanks for watching.", "subtitles by the amara.org community"}


def _drop_hallucinations(text: str) -> str:
    return "" if text.lower().strip() in _HALLUCINATIONS else text


def to_wav_bytes(audio: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()
