"""Application paths and user settings.

Settings live in the SQLite database (table ``settings``) so they survive
upgrades; this module only defines defaults, typing and the data directory.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any


def default_data_dir() -> Path:
    env = os.environ.get("BOOKREADER_DATA")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Library" / "Application Support" / "BookReader"


@dataclass
class Settings:
    # --- translation -------------------------------------------------------
    llm_backend: str = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    translation_model: str = "gemma4:12b"
    analysis_model: str = ""  # empty = same as translation_model
    chunk_words: int = 320  # target English words per translation request
    context_paragraphs: int = 2  # previously translated paragraphs shown to the model
    llm_context_tokens: int = 8192
    llm_temperature: float = 0.3
    translation_refine: bool = False  # second "editor" pass: 2x slower; in our tests it did not reliably improve gemma4:12b output
    translation_notes: str = ""  # free-form instructions added to every prompt (e.g. "siblings use ты")
    # --- speech -------------------------------------------------------------
    tts_engine: str = "silero"
    tts_voice: str = "aidar"
    tts_speed: float = 1.0  # 0.7 .. 1.4, applied with ffmpeg atempo (pitch-preserving)
    sentence_pause_ms: int = 280
    paragraph_pause_ms: int = 650
    chapter_lead_in_ms: int = 600
    target_lufs: float = -18.0
    volume_db: float = 0.0
    # --- output -------------------------------------------------------------
    audio_format: str = "mp3"  # mp3 | m4a
    audio_bitrate: str = "128k"
    make_m4b: bool = True
    output_dir: str = ""  # empty = <data dir>/books
    # --- resources ------------------------------------------------------------
    memory_limit_gb: float = 12.0  # refuse to load a model that would exceed this
    torch_device: str = "auto"  # auto | cpu | mps
    # --- youtube ------------------------------------------------------------
    youtube_privacy: str = "private"  # only "private" is accepted by the uploader
    youtube_daily_quota: int = 10000
    youtube_upload_cost: int = 1600
    # --- automation -----------------------------------------------------------
    auto_process: bool = False  # after import, queue translate -> audio -> video
    auto_upload: bool = False
    # --- web import -----------------------------------------------------------
    web_max_pages: int = 400
    web_request_timeout_s: float = 25.0
    web_max_bytes: int = 15_000_000
    web_min_interval_s: float = 1.0
    web_respect_robots: bool = True
    web_contact: str = ""  # optional contact (e.g. an email) added to the User-Agent; some sites (Wikimedia) require one
    web_render_timeout_s: float = 30.0
    web_max_scrolls: int = 40

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "Settings":
        known = {f.name: f for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for k, v in data.items():
            if k not in known:
                continue
            default = getattr(cls(), k)
            try:
                if isinstance(default, bool):
                    v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
                elif isinstance(default, int):
                    v = int(v)
                elif isinstance(default, float):
                    v = float(v)
                else:
                    v = str(v)
            except (TypeError, ValueError):
                continue
            kwargs[k] = v
        return cls(**kwargs)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @property
    def effective_analysis_model(self) -> str:
        return self.analysis_model or self.translation_model


@dataclass
class AppPaths:
    root: Path = field(default_factory=default_data_dir)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        for p in (self.root, self.books, self.cache, self.browser_profiles, self.voices):
            p.mkdir(parents=True, exist_ok=True)

    @property
    def db(self) -> Path:
        return self.root / "library.sqlite3"

    @property
    def books(self) -> Path:
        return self.root / "books"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def web_cache(self) -> Path:
        p = self.cache / "web"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def browser_profiles(self) -> Path:
        return self.root / "browser-sessions"

    @property
    def voices(self) -> Path:
        return self.root / "voices"

    @property
    def youtube_client_secret(self) -> Path:
        return self.root / "youtube_client_secret.json"

    def book_dir(self, book_id: int, output_dir: str = "") -> Path:
        base = Path(output_dir).expanduser() if output_dir else self.books
        p = base / f"book-{book_id:05d}"
        p.mkdir(parents=True, exist_ok=True)
        return p
