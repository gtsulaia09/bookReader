"""Chapter narration: translated paragraphs -> one normalised audio file.

Each paragraph's audio is cached on disk under a hash of (text, engine, voice,
pause settings, pronunciation rules). An interrupted chapter therefore resumes
from the next paragraph, and changing one paragraph re-synthesises only that
paragraph.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import wave
from pathlib import Path
from typing import Callable

import numpy as np

from ..storage import Store
from ..tts.engines import EngineRegistry, TTSEngine
from ..tts.normalize import PronunciationRule, RussianNormalizer, split_sentences_ru
from . import ffmpeg


def trim_silence(a: np.ndarray, sr: int, threshold_db: float = -45, keep_ms: int = 25) -> np.ndarray:
    if a.size == 0:
        return a
    thr = 10 ** (threshold_db / 20)
    win = max(1, sr // 100)
    env = np.convolve(np.abs(a), np.ones(win) / win, mode="same")
    idx = np.where(env > thr)[0]
    if idx.size == 0:
        return np.zeros(0, np.float32)
    keep = int(sr * keep_ms / 1000)
    return a[max(0, idx[0] - keep): min(a.size, idx[-1] + keep)]


def silence(ms: int, sr: int) -> np.ndarray:
    return np.zeros(int(sr * ms / 1000), np.float32)


def write_wav(path: Path, audio: np.ndarray, sr: int) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def safe_filename(s: str, limit: int = 60) -> str:
    s = re.sub(r"[\\/:*?\"<>|\n\r\t]+", " ", s).strip()
    return re.sub(r"\s+", " ", s)[:limit].strip() or "chapter"


class Narrator:
    def __init__(self, store: Store, registry: EngineRegistry):
        self.store = store
        self.registry = registry

    def _normalizer(self, book_id: int | None) -> RussianNormalizer:
        rules = [PronunciationRule(r["pattern"], r["replacement"], bool(r["is_regex"]))
                 for r in self.store.pronunciations(book_id)]
        return RussianNormalizer(rules)

    def speak(self, engine: TTSEngine, voice: str, text: str, normalizer: RussianNormalizer, sentence_pause_ms: int) -> np.ndarray:
        parts: list[np.ndarray] = []
        sr = engine.sample_rate
        for sent in split_sentences_ru(normalizer(text)):
            if not re.search(r"[А-Яа-яЁёA-Za-z]", sent):
                continue
            a = trim_silence(engine.synthesize(sent, voice), engine.sample_rate)
            sr = engine.sample_rate
            if a.size:
                if parts:
                    parts.append(silence(sentence_pause_ms, sr))
                parts.append(a)
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)

    def preview(self, text: str, out: Path, *, engine: str | None = None, voice: str | None = None,
                book_id: int | None = None) -> Path:
        s = self.store.settings()
        eng = self.registry.get(engine or s.tts_engine)
        audio = self.speak(eng, voice or s.tts_voice, text, self._normalizer(book_id), s.sentence_pause_ms)
        wav = out.with_suffix(".wav")
        write_wav(wav, np.concatenate([silence(200, eng.sample_rate), audio, silence(300, eng.sample_rate)]), eng.sample_rate)
        ffmpeg.encode_chapter(wav, out, fmt="mp3", bitrate="128k", speed=s.tts_speed, volume_db=s.volume_db,
                              target_lufs=s.target_lufs, tags={})
        wav.unlink(missing_ok=True)
        return out

    def chapter_signature(self, chapter_id: int) -> str:
        s = self.store.settings()
        ch = self.store.chapter(chapter_id)
        assert ch
        paras = self.store.paragraphs(chapter_id)
        rules = self.store.pronunciations(ch["book_id"])
        h = hashlib.sha256()
        h.update(json.dumps([s.tts_engine, s.tts_voice, s.tts_speed, s.sentence_pause_ms, s.paragraph_pause_ms,
                             s.chapter_lead_in_ms, s.target_lufs, s.volume_db, s.audio_format, s.audio_bitrate,
                             ch["title_ru"], [(r["pattern"], r["replacement"]) for r in rules]]).encode())
        for p in paras:
            h.update(p["translation"].encode())
        return h.hexdigest()[:24]

    def narrate_chapter(self, chapter_id: int, progress: Callable[[float, str], None] = lambda f, m: None,
                        force: bool = False) -> Path:
        s = self.store.settings()
        ch = self.store.chapter(chapter_id)
        assert ch
        book = self.store.book(ch["book_id"])
        assert book
        paras = [p for p in self.store.paragraphs(chapter_id) if p["kind"] != "note"]
        missing = [p for p in paras if not p["translation"].strip()]
        if missing:
            raise RuntimeError(f"{len(missing)} paragraph(s) of this chapter are not translated yet.")
        sig = self.chapter_signature(chapter_id)
        if not force and ch["audio_status"] == "done" and ch["audio_signature"] == sig and Path(ch["audio_path"]).exists():
            return Path(ch["audio_path"])
        self.store.update_chapter(chapter_id, audio_status="running")
        engine = self.registry.get(s.tts_engine)
        normalizer = self._normalizer(ch["book_id"])
        bdir = self.store.book_dir(ch["book_id"])
        work = bdir / "work" / f"ch{ch['idx']:04d}"
        work.mkdir(parents=True, exist_ok=True)
        num = self.store.chapter_number(ch)

        def cached(key: str, text: str) -> np.ndarray:
            h = hashlib.sha256(json.dumps([s.tts_engine, s.tts_voice, s.sentence_pause_ms, text,
                                           [(r.pattern, r.replacement) for r in normalizer.rules]]).encode()).hexdigest()[:16]
            f = work / f"{key}-{h}.npy"
            if f.exists():
                return np.load(f)
            a = self.speak(engine, s.tts_voice, text, normalizer, s.sentence_pause_ms)
            np.save(f, a)
            return a

        progress(0.02, "Loading voice")
        engine.load()
        sr = engine.sample_rate
        title_ru = ch["title_ru"] or ch["title"]
        intro = title_ru  # read the chapter's own title ("Глава 1. Письмо", "Пролог")
        pieces = [silence(s.chapter_lead_in_ms, sr), cached("title", intro), silence(int(s.paragraph_pause_ms * 1.8), sr)]
        for i, p in enumerate(paras):
            progress(0.05 + 0.8 * i / max(1, len(paras)), f"Narrating paragraph {i + 1}/{len(paras)}")
            a = cached(f"p{p['idx']:05d}", p["translation"])
            if not a.size:
                continue
            pieces.append(a)
            pause = s.paragraph_pause_ms * (1.8 if p["kind"] == "h" else 1.0)
            pieces.append(silence(int(pause), sr))
        pieces.append(silence(900, sr))
        wav = work / "chapter.wav"
        write_wav(wav, np.concatenate(pieces), sr)

        progress(0.9, "Normalising loudness and encoding")
        ext = "mp3" if s.audio_format == "mp3" else "m4a"
        out = bdir / "audio" / f"{num:03d} - {safe_filename(title_ru)}.{ext}"
        if ch["audio_path"] and Path(ch["audio_path"]).exists() and Path(ch["audio_path"]) != out:
            Path(ch["audio_path"]).unlink()
        album = book["title_ru"] or book["title"]
        ffmpeg.encode_chapter(wav, out, fmt=ext, bitrate=s.audio_bitrate, speed=s.tts_speed, volume_db=s.volume_db,
                              target_lufs=s.target_lufs,
                              tags={"title": f"{num:02d}. {title_ru}", "artist": book["author_ru"] or book["author"],
                                    "album": album, "track": str(num), "genre": "Audiobook", "language": "rus"})
        wav.unlink(missing_ok=True)
        dur = ffmpeg.duration(out)
        self.store.update_chapter(chapter_id, audio_status="done", audio_path=str(out), audio_duration=dur,
                                  audio_signature=sig, video_status="pending" if ch["video_status"] == "done" else ch["video_status"])
        shutil.rmtree(work, ignore_errors=True)
        progress(1.0, "Chapter audio ready")
        return out
