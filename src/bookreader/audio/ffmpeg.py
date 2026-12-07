"""FFmpeg helpers: loudness normalisation, encoding, M4B assembly, MP4 creation."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    for cand in ("/opt/homebrew/bin/ffmpeg", shutil.which("ffmpeg") or "", "/usr/local/bin/ffmpeg"):
        if cand and Path(cand).exists():
            return cand
    raise FFmpegError("FFmpeg was not found. Install it with: brew install ffmpeg")


def ffprobe_bin() -> str:
    return str(Path(ffmpeg_bin()).with_name("ffprobe"))


def run(args: list[str]) -> str:
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr[-2000:])
    return proc.stderr


def duration(path: Path) -> float:
    out = subprocess.run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError) as e:
        raise FFmpegError(f"Could not read duration of {path}: {out.stderr[-500:]}") from e


def atempo_chain(speed: float) -> list[str]:
    speed = max(0.5, min(2.0, speed))
    return [] if abs(speed - 1.0) < 0.01 else [f"atempo={speed:.3f}"]


def measure_loudness(wav: Path, pre_filters: list[str], target: float) -> dict:
    af = ",".join(pre_filters + [f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json"])
    err = run(["-i", str(wav), "-af", af, "-f", "null", "-"])
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    if not m:
        raise FFmpegError("loudnorm measurement failed")
    return json.loads(m.group(0))


def encode_chapter(wav: Path, out: Path, *, fmt: str, bitrate: str, speed: float, volume_db: float,
                   target_lufs: float, tags: dict[str, str]) -> Path:
    """Two-pass EBU R128 loudness normalisation + true-peak limiting, then encode."""
    pre = atempo_chain(speed)
    if volume_db:
        pre.append(f"volume={volume_db}dB")
    m = measure_loudness(wav, pre, target_lufs)
    loud = (f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
            f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
            "linear=true:print_format=summary")
    af = ",".join(pre + [loud, "alimiter=limit=0.89:level=false", "aresample=44100"])
    codec = ["-c:a", "libmp3lame", "-b:a", bitrate] if fmt == "mp3" else ["-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart"]
    meta: list[str] = []
    for k, v in tags.items():
        meta += ["-metadata", f"{k}={v}"]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    run(["-i", str(wav), "-af", af, "-ac", "1", *codec, *meta, str(tmp)])
    tmp.replace(out)
    return out


def build_m4b(chapters: list[tuple[Path, str]], out: Path, *, title: str, author: str, cover: Path | None,
              bitrate: str = "96k") -> Path:
    """Concatenate chapter files into one M4B audiobook with chapter markers and cover art."""
    out.parent.mkdir(parents=True, exist_ok=True)
    work = out.with_suffix(".work")
    work.mkdir(exist_ok=True)
    listfile = work / "list.txt"
    listfile.write_text("".join(f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
                                for p, _ in chapters), encoding="utf-8")
    meta = [";FFMETADATA1", f"title={_esc(title)}", f"artist={_esc(author)}", f"album={_esc(title)}", "genre=Audiobook"]
    t = 0
    for p, name in chapters:
        d = int(duration(p) * 1000)
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={t}", f"END={t + d}", f"title={_esc(name)}"]
        t += d
    metafile = work / "meta.txt"
    metafile.write_text("\n".join(meta) + "\n", encoding="utf-8")
    args = ["-f", "concat", "-safe", "0", "-i", str(listfile), "-i", str(metafile)]
    maps = ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    if cover and cover.exists():
        args += ["-i", str(cover)]
        maps += ["-map", "2:v", "-c:v", "mjpeg" if cover.suffix.lower() in (".jpg", ".jpeg") else "png",
                 "-disposition:v:0", "attached_pic"]
    tmp = out.with_name(out.stem + ".part.m4b")
    run([*args, *maps, "-c:a", "aac", "-b:a", bitrate, "-ac", "1", "-movflags", "+faststart", "-f", "mp4", str(tmp)])
    tmp.replace(out)
    shutil.rmtree(work, ignore_errors=True)
    return out


def make_video(image: Path, audio: Path, out: Path, audio_bitrate: str = "160k") -> Path:
    """Static-image MP4 for YouTube: 1 fps H.264 still + AAC audio. Small and fast to encode."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4")
    run(["-loop", "1", "-framerate", "1", "-i", str(image), "-i", str(audio),
         "-c:v", "libx264", "-tune", "stillimage", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p",
         "-r", "1", "-g", "300", "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "44100",
         "-shortest", "-movflags", "+faststart", str(tmp)])
    tmp.replace(out)
    return out


def _esc(s: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", s or "")
