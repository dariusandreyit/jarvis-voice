"""Have you finished talking? Smart Turn (pipecat-ai/smart-turn, BSD licence).

Silence alone can't tell "so, uh..." (thinking) from "open Spotify." (done).
Smart Turn listens to HOW you said it, intonation and rhythm included, and
gives the chance that you've finished. It's a small model (8 MB) that runs on
the processor in a few milliseconds.

Used by the listener: after a short pause it asks Smart Turn; if you sound
finished, your words go off at once, and if not, it keeps listening a while longer.
"""

from __future__ import annotations

import threading

import numpy as np

from .config import HOME

MODEL = HOME / "models" / "smart-turn-v3.2-cpu.onnx"
URL = "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx"
RATE = 16000
WINDOW = 8 * RATE


class TurnDetector:
    def __init__(self, model_path=MODEL):
        import onnxruntime as ort
        from faster_whisper.feature_extractor import FeatureExtractor
        so = ort.SessionOptions()
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.inter_op_num_threads = 1
        so.intra_op_num_threads = 2
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(str(model_path), sess_options=so,
                                             providers=["CPUExecutionProvider"])
        self._fe = FeatureExtractor(chunk_length=8)
        self._lock = threading.Lock()

    def features(self, audio: np.ndarray) -> np.ndarray:
        """Whisper log-mel features of the last 8 s, padded at the START (as trained)."""
        a = np.asarray(audio, dtype=np.float32).reshape(-1)
        if a.dtype != np.float32 or (a.size and np.abs(a).max() > 1.5):
            a = a / 32768.0                              # int16 range -> float
        a = a[-WINDOW:]
        if a.size < WINDOW:
            a = np.concatenate([np.zeros(WINDOW - a.size, np.float32), a])
        a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)     # Whisper's do_normalize
        mel = self._fe(a, padding=0)[:, :800]            # 80 x 800
        if mel.shape[1] < 800:
            mel = np.pad(mel, ((0, 0), (0, 800 - mel.shape[1])), constant_values=mel.min())
        return mel[None].astype(np.float32)

    def finished(self, audio: np.ndarray) -> float:
        """Chance (0 to 1) that you've finished your turn."""
        x = self.features(audio)
        with self._lock:
            out = self._session.run(None, {"input_features": x})
        return float(np.asarray(out[0]).reshape(-1)[0])


def ensure_model() -> bool:
    """Download the model once (8 MB). False if it isn't there and can't be fetched."""
    if MODEL.exists() and MODEL.stat().st_size > 1_000_000:
        return True
    try:
        import urllib.request
        MODEL.parent.mkdir(parents=True, exist_ok=True)
        tmp = MODEL.with_suffix(".part")
        urllib.request.urlretrieve(URL, tmp)
        tmp.replace(MODEL)
        return True
    except Exception as e:
        print(f"[turn] couldn't download Smart Turn ({e}); using silence timing only")
        return False


def load() -> TurnDetector | None:
    if not ensure_model():
        return None
    try:
        return TurnDetector()
    except Exception as e:
        print(f"[turn] Smart Turn didn't load ({e}); using silence timing only")
        return None
