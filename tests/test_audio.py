"""FFmpeg encoding, loudness, M4B chapters, MP4 video, title card, and real Silero narration."""
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bookreader.audio import ffmpeg
from bookreader.audio.narrate import Narrator, write_wav
from bookreader.audio.video import chapter_video, render_card
from bookreader.tts.engines import EngineRegistry

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None and not Path("/opt/homebrew/bin/ffmpeg").exists(),
                                reason="ffmpeg not installed")


def tone(path: Path, seconds: float, amp: float, sr: int = 48000) -> Path:
    t = np.arange(int(seconds * sr)) / sr
    a = (amp * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t))).astype(np.float32)
    write_wav(path, a, sr)
    return path


def loudness(path: Path) -> dict:
    err = ffmpeg.run(["-i", str(path), "-af", "loudnorm=print_format=json", "-f", "null", "-"])
    return json.loads(err[err.rindex("{"):err.rindex("}") + 1])


def probe(path: Path) -> dict:
    out = subprocess.run([ffmpeg.ffprobe_bin(), "-v", "error", "-show_streams", "-show_chapters", "-show_format",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.parametrize("amp", [0.05, 0.95])  # far too quiet and nearly clipping both end up at the target
def test_encode_normalises_loudness_without_clipping(tmp_path, amp):
    out = ffmpeg.encode_chapter(tone(tmp_path / "in.wav", 20, amp), tmp_path / "out.mp3", fmt="mp3", bitrate="128k",
                                speed=1.0, volume_db=0, target_lufs=-18, tags={"title": "Глава 1", "album": "Книга"})
    m = loudness(out)
    assert abs(float(m["input_i"]) - (-18)) < 1.5
    assert float(m["input_tp"]) <= -0.5
    assert probe(out)["format"]["tags"]["title"] == "Глава 1"


def test_speed_changes_duration(tmp_path):
    out = ffmpeg.encode_chapter(tone(tmp_path / "in.wav", 10, 0.3), tmp_path / "fast.m4a", fmt="m4a", bitrate="96k",
                                speed=1.25, volume_db=0, target_lufs=-18, tags={})
    assert abs(ffmpeg.duration(out) - 8.0) < 0.3


def test_m4b_has_chapter_markers_and_cover(tmp_path):
    parts = []
    for i, secs in enumerate([3, 4, 5]):
        parts.append((ffmpeg.encode_chapter(tone(tmp_path / f"{i}.wav", secs, 0.3), tmp_path / f"{i}.m4a", fmt="m4a",
                                            bitrate="96k", speed=1, volume_db=0, target_lufs=-18, tags={}),
                      f"Глава {i + 1}"))
    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (400, 600), (40, 60, 90)).save(cover)
    out = ffmpeg.build_m4b(parts, tmp_path / "book.m4b", title="Книга", author="Автор", cover=cover)
    info = probe(out)
    assert [c["tags"]["title"] for c in info["chapters"]] == ["Глава 1", "Глава 2", "Глава 3"]
    assert abs(float(info["chapters"][1]["start_time"]) - 3.0) < 0.2
    assert any(s["codec_type"] == "video" for s in info["streams"])  # attached cover
    assert abs(float(info["format"]["duration"]) - 12) < 0.5


def test_title_card_and_video(tmp_path):
    card = render_card(tmp_path / "card.png", cover=None, book_title="Дочь смотрителя маяка", author="Тестовый Автор",
                       chapter_label="02 / 14", chapter_title="Глава 1. Очень длинное название главы, которое " * 3)
    assert Image.open(card).size == (1280, 720)
    audio = ffmpeg.encode_chapter(tone(tmp_path / "a.wav", 6, 0.3), tmp_path / "a.mp3", fmt="mp3", bitrate="128k",
                                  speed=1, volume_db=0, target_lufs=-18, tags={})
    video = ffmpeg.make_video(card, audio, tmp_path / "v.mp4")
    kinds = {s["codec_type"]: s for s in probe(video)["streams"]}
    assert kinds["video"]["codec_name"] == "h264" and kinds["video"]["width"] == 1280
    assert kinds["audio"]["codec_name"] == "aac"
    assert abs(ffmpeg.duration(video) - 6) < 1.5


@pytest.mark.tts
def test_real_silero_narration_of_a_chapter(store, book):
    """Real model inference: narrate a short translated chapter end to end and make its video."""
    ch = store.chapters(book, selected_only=True)[0]
    paras = store.paragraphs(ch["id"])
    text = ["Ветер выл над скалами всю ночь, и смотритель не спал до утра.",
            "— Ты слышишь? — спросила Элинор. — Кто-то стучит в дверь.",
            "В 1887 году маяк горел сорок два дня подряд."]
    for i, p in enumerate(paras):
        store.set_translation(p["id"], text[i % len(text)], "test")
    store.update_chapter(ch["id"], title_ru="Пролог", translation_status="done")
    store.save_settings({"tts_engine": "silero", "tts_voice": "eugene"})
    narrator = Narrator(store, EngineRegistry(store.paths.voices))
    out = narrator.narrate_chapter(ch["id"])
    row = store.chapter(ch["id"])
    assert row["audio_status"] == "done" and Path(row["audio_path"]) == out and out.suffix == ".mp3"
    assert row["audio_duration"] > len(paras) * 2  # actually spoke every paragraph
    m = loudness(out)
    assert abs(float(m["input_i"]) + 18) < 2 and float(m["input_tp"]) <= -0.5
    # unchanged text + settings -> cached, not re-synthesised
    assert narrator.narrate_chapter(ch["id"]) == out
    video = chapter_video(store, ch["id"])
    assert video.exists() and store.chapter(ch["id"])["video_status"] == "done"
    narrator.registry.unload_all()
