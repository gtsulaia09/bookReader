"""Compare Russian TTS voices objectively: synthesize the same text, transcribe it back with Whisper,
and report word error rate (intelligibility) and speed. Lower WER = clearer speech.

    uv sync --extra eval --extra piper
    uv run python scripts/eval_tts.py                      # uses the built-in sample text
    uv run python scripts/eval_tts.py --text my_chapter.txt

WER also includes Whisper's own mistakes (names especially), so compare voices against each other,
not against zero. Listening is still the final judge; samples are written to samples/tts/.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np

from bookreader.audio import ffmpeg
from bookreader.audio.narrate import silence, trim_silence, write_wav
from bookreader.tts.engines import PiperEngine, SileroEngine
from bookreader.tts.normalize import RussianNormalizer, split_sentences_ru

SAMPLE = (
    "На девятую ночь с северо-востока пришёл шторм, и старая башня заскрипела, точно корабль.\n\n"
    "— Ни пуха ни пера, — прошептала Элеонора, как всегда говорила мать перед чем-то пугающим.\n\n"
    "Письмо пришло 3 марта 1887 года; его доставил мистер Пруитт, почтальон, который жаловался на колени.\n\n"
    "Замок на двери замка давно заржавел, и все, кто стоял у стен, молчали."
)


def _norm(s: str) -> str:
    s = s.lower().replace("ё", "е").replace("+", "")
    s = re.sub(r"[^\w\s-]", " ", s).replace("-", " ")
    return " ".join(s.split())


def _to16k(a: np.ndarray, sr: int, tmp: Path) -> np.ndarray:
    write_wav(tmp, a, sr)
    raw = subprocess.run([ffmpeg.ffmpeg_bin(), "-v", "error", "-i", str(tmp), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", type=Path, help="UTF-8 Russian text; paragraphs separated by blank lines")
    ap.add_argument("--whisper", default="small", help="faster-whisper model size (small, medium, …)")
    ap.add_argument("--out", type=Path, default=Path("samples/tts"))
    args = ap.parse_args()

    import jiwer
    from faster_whisper import WhisperModel

    text = args.text.read_text(encoding="utf-8") if args.text else SAMPLE
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    n = RussianNormalizer()
    reference = _norm(" ".join(n(p) for p in paras))
    asr = WhisperModel(args.whisper, device="cpu", compute_type="int8")
    args.out.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp())

    engines: list[tuple[object, str]] = [(SileroEngine(), v.id) for v in SileroEngine.VOICES]
    if PiperEngine.available():
        engines += [(PiperEngine(tmpdir / "voices"), v.id) for v in PiperEngine.VOICES]
    print(f"{'engine':7} {'voice':22} {'audio':>7} {'RTF':>6} {'WER':>6}")
    for eng, voice in engines:
        eng.synthesize("Тест.", voice)  # warm-up / download
        t = time.time()
        parts: list[np.ndarray] = []
        for p in paras:
            for s in split_sentences_ru(n(p)):
                parts += [trim_silence(eng.synthesize(s, voice), eng.sample_rate), silence(300, eng.sample_rate)]
        audio = np.concatenate(parts)
        secs = len(audio) / eng.sample_rate
        rtf = (time.time() - t) / secs
        segs, _ = asr.transcribe(_to16k(audio, eng.sample_rate, tmpdir / "x.wav"), language="ru", beam_size=5)
        wer = jiwer.wer(reference, _norm(" ".join(s.text for s in segs)))
        wav = args.out / f"{eng.name}-{voice}.wav"
        write_wav(wav, audio, eng.sample_rate)
        ffmpeg.encode_chapter(wav, wav.with_suffix(".mp3"), fmt="mp3", bitrate="128k", speed=1, volume_db=0,
                              target_lufs=-18, tags={})
        wav.unlink()
        print(f"{eng.name:7} {voice:22} {secs:6.1f}s {rtf:6.3f} {wer:6.3f}", flush=True)


if __name__ == "__main__":
    main()
