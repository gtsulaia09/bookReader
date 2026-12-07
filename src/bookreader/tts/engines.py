"""Text-to-speech engines behind one interface.

Silero v5 Russian is the default: automatic stress and homograph handling,
natural prosody for read speech, ~40x faster than real time on the M1 Pro CPU,
~120 MB of RAM. Licence: CC BY-NC 4.0 (fine for personal, non-commercial use).

Piper is the fallback engine (runtime GPL-3.0; voice licences vary per voice:
see docs/DECISIONS.md). Add an engine by implementing ``TTSEngine`` and
registering it in ``ENGINES``.
"""

from __future__ import annotations

import gc
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np


@dataclass
class Voice:
    id: str
    name: str
    gender: str
    engine: str
    description: str = ""
    license: str = ""


class TTSEngine(Protocol):
    name: str
    sample_rate: int

    def voices(self) -> list[Voice]: ...

    def load(self) -> None: ...

    def unload(self) -> None: ...

    def synthesize(self, text: str, voice: str) -> np.ndarray: ...


class SileroEngine:
    name = "silero"
    sample_rate = 48000
    MODEL = "v5_6_ru"
    VOICES = [
        Voice("eugene", "Евгений", "m", "silero", "Calm, warm male narrator voice", "CC BY-NC 4.0"),
        Voice("aidar", "Айдар", "m", "silero", "Clear, slightly brighter male voice", "CC BY-NC 4.0"),
        Voice("baya", "Бая", "f", "silero", "Soft female voice", "CC BY-NC 4.0"),
        Voice("kseniya", "Ксения", "f", "silero", "Even, neutral female voice", "CC BY-NC 4.0"),
        Voice("xenia", "Ксения (2)", "f", "silero", "Expressive female voice", "CC BY-NC 4.0"),
    ]

    def __init__(self, device: str = "cpu", threads: int = 6):
        self.device = device
        self.threads = threads
        self._model = None
        self._lock = threading.Lock()

    def voices(self) -> list[Voice]:
        return list(self.VOICES)

    def load(self) -> None:
        if self._model is not None:
            return
        import torch
        from silero import silero_tts

        torch.set_num_threads(self.threads)
        model, _ = silero_tts(language="ru", speaker=self.MODEL)
        if self.device == "mps" and torch.backends.mps.is_available():
            model.to(torch.device("mps"))
        self._model = model

    def unload(self) -> None:
        self._model = None
        gc.collect()
        try:
            import torch

            if torch.backends.mps.is_available():
                torch.mps.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def synthesize(self, text: str, voice: str) -> np.ndarray:
        self.load()
        with self._lock:
            audio = self._model.apply_tts(text=text, speaker=voice, sample_rate=self.sample_rate,
                                          put_accent=True, put_yo=True, put_stress_homo=True, put_yo_homo=True)
        return audio.detach().cpu().numpy().astype(np.float32)


class PiperEngine:
    """Piper VITS voices (ONNX). Voices are downloaded on first use into the app's voices folder."""

    name = "piper"
    VOICES = [
        Voice("ru_RU-dmitri-medium", "Дмитрий", "m", "piper", "Piper medium-quality male voice", "see voice card"),
        Voice("ru_RU-denis-medium", "Денис", "m", "piper", "Piper medium-quality male voice", "see voice card"),
        Voice("ru_RU-irina-medium", "Ирина", "f", "piper", "Piper medium-quality female voice", "see voice card"),
    ]
    BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU"

    def __init__(self, voices_dir: Path):
        self.dir = voices_dir / "piper"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._voices: dict[str, object] = {}
        self.sample_rate = 22050

    @staticmethod
    def available() -> bool:
        try:
            import piper  # noqa: F401
        except ImportError:
            return False
        return True

    def voices(self) -> list[Voice]:
        return list(self.VOICES) if self.available() else []

    def _ensure(self, voice: str) -> Path:
        import httpx

        name, quality = voice.rsplit("-", 1)[0].split("-", 1)[1], voice.rsplit("-", 1)[1]
        onnx = self.dir / f"{voice}.onnx"
        cfg = self.dir / f"{voice}.onnx.json"
        for path, suffix in ((onnx, ".onnx"), (cfg, ".onnx.json")):
            if not path.exists():
                url = f"{self.BASE}/{name}/{quality}/{voice}{suffix}"
                with httpx.stream("GET", url, follow_redirects=True, timeout=120) as r:
                    r.raise_for_status()
                    tmp = path.with_suffix(path.suffix + ".part")
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_bytes():
                            f.write(chunk)
                    tmp.rename(path)
        return onnx

    def load(self) -> None:
        pass

    def unload(self) -> None:
        self._voices.clear()
        gc.collect()

    def synthesize(self, text: str, voice: str) -> np.ndarray:
        from piper import PiperVoice

        if voice not in self._voices:
            self._voices[voice] = PiperVoice.load(str(self._ensure(voice)))
        v = self._voices[voice]
        self.sample_rate = v.config.sample_rate  # type: ignore[attr-defined]
        chunks = [c.audio_float_array for c in v.synthesize(text)]  # type: ignore[attr-defined]
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)


class EngineRegistry:
    def __init__(self, voices_dir: Path, device: str = "cpu"):
        self._engines: dict[str, TTSEngine] = {"silero": SileroEngine(device=device)}
        if PiperEngine.available():
            self._engines["piper"] = PiperEngine(voices_dir)

    def get(self, name: str) -> TTSEngine:
        if name not in self._engines:
            raise ValueError(f"TTS engine '{name}' is not available. Installed: {', '.join(self._engines)}")
        return self._engines[name]

    def all_voices(self) -> list[Voice]:
        return [v for e in self._engines.values() for v in e.voices()]

    def unload_all(self) -> None:
        for e in self._engines.values():
            e.unload()
